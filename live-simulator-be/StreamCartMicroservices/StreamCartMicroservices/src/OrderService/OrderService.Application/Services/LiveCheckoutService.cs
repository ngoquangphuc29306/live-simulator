using System.Collections.Concurrent;
using System.Security.Cryptography;
using System.Text;
using OrderService.Application.DTOs;
using OrderService.Domain.Entities;
using OrderService.Domain.Enums;

namespace OrderService.Application.Services
{
    /// <param name="ExpectedTotal">Null only for the web checkout, which has no earlier quote to hold the server to.</param>
    /// <param name="DeliveryAddressId">Null means the account's default address.</param>
    public record LiveCheckoutRequest(
        string OperationId,
        Guid AccountId,
        Guid LivestreamId,
        IReadOnlyList<LiveQuoteItem> Items,
        string? VoucherCode,
        string PaymentMethod,
        long? ExpectedTotal,
        Guid? DeliveryAddressId = null,
        string? CustomerNotes = null,
        Guid? CreatedFromCommentId = null);

    /// <param name="Created">False when the operation had already succeeded.</param>
    public record LiveCheckoutResult(Orders Order, bool Created);

    public class LiveCheckoutService
    {
        // The web client never sends a real carrier for the simulated shipping.
        private static readonly Guid SimulatedShippingProvider = new("00000000-0000-0000-0000-00000000005e");

        // shortcut: one OrderService instance; use a database lock before scaling it out.
        private static readonly ConcurrentDictionary<string, SemaphoreSlim> Locks = new();

        private readonly ILiveSalesGateway _sales;
        private readonly LiveOrderPricing _pricing;
        private readonly ILiveOrderStore _orders;

        public LiveCheckoutService(ILiveSalesGateway sales, LiveOrderPricing pricing, ILiveOrderStore orders)
        {
            _sales = sales;
            _pricing = pricing;
            _orders = orders;
        }

        public async Task<LiveCheckoutResult> CheckoutAsync(LiveCheckoutRequest request)
        {
            // Two calls of one operation must not run together: one could release what the other holds.
            var gate = Locks.GetOrAdd(request.OperationId, _ => new SemaphoreSlim(1, 1));
            await gate.WaitAsync();
            try
            {
                return await RunAsync(request);
            }
            finally
            {
                gate.Release();
            }
        }

        /// <summary>Gives up an operation nobody will resend: releases what a Draft holds and fails it.</summary>
        public async Task AbandonAsync(string operationId)
        {
            var order = await _orders.FindByOperationIdAsync(operationId);
            if (order?.OrderStatus != OrderStatus.Draft) return;
            await _sales.ReleaseAsync(operationId);
            await FailAsync(order, "CHECKOUT_FAILED");
        }

        // One operation id means one request: reservations are keyed by it and never re-check the quantity.
        private static string Fingerprint(LiveCheckoutRequest request)
        {
            var items = string.Join(",", request.Items.GroupBy(i => i.LivestreamProductId).OrderBy(g => g.Key)
                .Select(g => $"{g.Key}x{g.Sum(i => i.Quantity)}"));
            var text = $"{items}|{request.VoucherCode?.Trim().ToUpperInvariant()}|{request.PaymentMethod}|{request.ExpectedTotal}";
            return Convert.ToHexString(SHA256.HashData(Encoding.UTF8.GetBytes(text)));
        }

        // Any exception that is not a definitive rejection leaves the Draft in place so a resend can finish it.
        private async Task<LiveCheckoutResult> RunAsync(LiveCheckoutRequest request)
        {
            var order = await _orders.FindByOperationIdAsync(request.OperationId);
            if (order != null)
            {
                if (order.AccountId != request.AccountId || order.LivestreamId != request.LivestreamId
                    || order.RequestHash != Fingerprint(request))
                    throw new LiveCheckoutException("OPERATION_CONFLICT");
                if (order.OrderStatus == OrderStatus.Failed)
                {
                    var code = order.CheckoutError ?? "CHECKOUT_FAILED";
                    throw new LiveCheckoutException(code, LiveCheckoutException.StatusFor(code));
                }
                if (order.OrderStatus != OrderStatus.Draft)
                    return new LiveCheckoutResult(order, false);

                var current = await _sales.GetSaleAsync(request.LivestreamId);
                if (current is not { IsLive: true })
                {
                    await _sales.ReleaseAsync(request.OperationId);
                    throw await FailAsync(order, "LIVE_ENDED");
                }
            }
            else
            {
                order = await CreateDraftAsync(request);
            }

            var quote = await _pricing.QuoteAsync(request.LivestreamId, request.Items, request.VoucherCode,
                request.AccountId, request.OperationId);

            // A resumed Draft may already hold stock, so every rejection releases by operation id.
            if (!string.IsNullOrWhiteSpace(request.VoucherCode) && quote.VoucherApplied == null)
                throw await RejectAsync(order, "VOUCHER_INVALID", quote);
            if (request.ExpectedTotal is { } expected && quote.Total != expected)
                throw await RejectAsync(order, "PRICE_CHANGED", quote);

            foreach (var line in quote.Lines)
            {
                var error = await _sales.ReserveAsync(line.LiveProductId, request.OperationId, line.Quantity, line.Version);
                if (error != null)
                {
                    // Price again so the caller is not handed the quote that just lost.
                    var fresh = await _pricing.QuoteAsync(request.LivestreamId, request.Items, request.VoucherCode,
                        request.AccountId, request.OperationId);
                    throw await RejectAsync(order, error == "OUT_OF_STOCK" ? "OUT_OF_STOCK" : "PRICE_CHANGED", fresh);
                }
            }

            if (quote.VoucherId is { } voucherId && !await _sales.UseVoucherAsync(voucherId, request.OperationId))
                throw await RejectAsync(order, "VOUCHER_EXHAUSTED", quote);

            var by = request.AccountId.ToString();
            order.OrderStatus = OrderStatus.Pending;
            order.AddItems(quote.Lines.Select(l =>
                new OrderItem(order.Id, l.ProductId, l.Quantity, l.UnitPrice, 0, "", l.VariantId)).ToList());
            order.SetShippingFee(quote.ShippingFee, by);
            order.ApplyDiscount(quote.Discount, by);
            order.VoucherCode = quote.VoucherApplied;
            await _orders.SaveAsync(order);
            return new LiveCheckoutResult(order, true);
        }

        private async Task<Orders> CreateDraftAsync(LiveCheckoutRequest request)
        {
            var sale = await _sales.GetSaleAsync(request.LivestreamId) ?? throw new LiveCheckoutException("NOT_FOUND", 404);
            if (!sale.IsLive) throw new LiveCheckoutException("LIVE_ENDED");

            var to = await _sales.GetDeliveryAddressAsync(request.AccountId, request.DeliveryAddressId)
                ?? throw new LiveCheckoutException("NO_DEFAULT_ADDRESS");
            var from = await _sales.GetShopAddressAsync(sale.ShopId)
                ?? throw new LiveCheckoutException("NOT_FOUND", 404);

            var order = new Orders(request.AccountId, sale.ShopId,
                to.Name, to.Phone, to.Street, to.Ward, to.District, to.Province, to.PostalCode,
                from.Street, from.Ward, from.District, from.Province, from.PostalCode, from.Name, from.Phone,
                SimulatedShippingProvider, request.CustomerNotes ?? "", request.LivestreamId,
                request.CreatedFromCommentId, request.PaymentMethod)
            {
                OperationId = request.OperationId,
                RequestHash = Fingerprint(request),
                OrderStatus = OrderStatus.Draft
            };
            order.SetCreator(request.AccountId.ToString());

            if (!await _orders.TryInsertDraftAsync(order))
                throw new LiveCheckoutException("IN_PROGRESS");
            return order;
        }

        private async Task<LiveCheckoutException> RejectAsync(Orders order, string code, LiveQuoteResult quote)
        {
            await _sales.ReleaseAsync(order.OperationId!);
            return await FailAsync(order, code, quote);
        }

        private async Task<LiveCheckoutException> FailAsync(Orders order, string code, LiveQuoteResult? quote = null)
        {
            order.OrderStatus = OrderStatus.Failed;
            order.CheckoutError = code;
            await _orders.SaveAsync(order);
            return new LiveCheckoutException(code, LiveCheckoutException.StatusFor(code), quote);
        }
    }
}
