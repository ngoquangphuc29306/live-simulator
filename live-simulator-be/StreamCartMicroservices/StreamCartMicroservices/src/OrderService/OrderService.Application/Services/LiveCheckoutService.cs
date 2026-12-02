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
        Guid? CreatedFromCommentId = null,
        string? PaymentTransactionId = null);

    public record WebCartLine(Guid ProductId, Guid? VariantId, int Quantity);

    /// <param name="Created">False when the operation had already succeeded.</param>
    public record LiveCheckoutResult(Orders Order, bool Created);

    public class LiveCheckoutService
    {
        // The web client never sends a real carrier for the simulated shipping.
        private static readonly Guid SimulatedShippingProvider = new("00000000-0000-0000-0000-00000000005e");

        // shortcut: one OrderService instance; use a database lock before scaling it out.
        // A fixed set: two operations sharing a stripe only wait for each other.
        private static readonly SemaphoreSlim[] Locks = Enumerable.Range(0, 64).Select(_ => new SemaphoreSlim(1, 1)).ToArray();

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
            var gate = Locks[(uint)request.OperationId.GetHashCode() % (uint)Locks.Length];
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

        // The web cart knows products, not live line ids.
        private async Task<List<LiveQuoteItem>> ToLiveLinesAsync(Guid livestreamId, IReadOnlyList<WebCartLine> cart)
        {
            var sale = await _sales.GetSaleAsync(livestreamId) ?? throw new LiveCheckoutException("NOT_FOUND", 404);
            return cart.Select(line => new LiveQuoteItem(
                sale.Products.FirstOrDefault(p => p.ProductId == line.ProductId && p.VariantId == line.VariantId)?.Id
                    ?? throw new LiveCheckoutException("NOT_FOUND", 404),
                line.Quantity)).ToList();
        }

        /// <summary>The price the web page shows before the buyer places the order.</summary>
        public async Task<LiveQuoteResult> QuoteCartAsync(Guid accountId, Guid livestreamId, IReadOnlyList<WebCartLine> cart,
            string? voucherCode) =>
            await _pricing.QuoteAsync(livestreamId, await ToLiveLinesAsync(livestreamId, cart), voucherCode, accountId);

        /// <summary>
        /// Checkout for the web, which cannot resend: anything unfinished is released.
        /// </summary>
        public async Task<Orders> CheckoutCartAsync(Guid accountId, Guid livestreamId, IReadOnlyList<WebCartLine> cart,
            string? voucherCode, string paymentMethod, Guid deliveryAddressId, string? notes = null, Guid? commentId = null,
            long? expectedTotal = null)
        {
            var items = await ToLiveLinesAsync(livestreamId, cart);

            var operationId = $"web:{Guid.NewGuid():N}";
            try
            {
                var result = await CheckoutAsync(new LiveCheckoutRequest(operationId, accountId, livestreamId, items,
                    voucherCode, paymentMethod, expectedTotal, deliveryAddressId, notes, commentId));
                return result.Order;
            }
            catch (Exception e) when (e is not LiveCheckoutException)
            {
                try { await AbandonAsync(operationId); }
                catch (Exception release) { throw new AggregateException($"Could not release {operationId}", e, release); }
                throw;
            }
        }

        /// <summary>
        /// Returns the live stock and voucher use a cancelled order holds. Safe to repeat, so a cancel that failed
        /// here can simply be sent again.
        /// </summary>
        public async Task ReleaseCancelledAsync(Orders order)
        {
            if (order.OrderStatus == OrderStatus.Cancelled && order.OperationId != null)
                await _sales.ReleaseAsync(order.OperationId);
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
            if (!string.IsNullOrWhiteSpace(request.PaymentTransactionId))
                text += $"|{request.PaymentTransactionId.Trim()}";
            return Convert.ToHexString(SHA256.HashData(Encoding.UTF8.GetBytes(text)));
        }

        // Any exception that is not a definitive rejection leaves the Draft in place so a resend can finish it.
        private async Task<LiveCheckoutResult> RunAsync(LiveCheckoutRequest request)
        {
            if (string.Equals(request.PaymentMethod, "MoMo", StringComparison.OrdinalIgnoreCase)
                && (Environment.GetEnvironmentVariable("DEMO_MODE") != "true" ||
                    string.IsNullOrWhiteSpace(request.PaymentTransactionId)))
                throw new LiveCheckoutException("PAYMENT_NOT_ALLOWED", 403);
            var order = await _orders.FindByOperationIdAsync(request.OperationId);
            if (order != null)
            {
                // Someone else's operation id is answered like one that does not exist.
                if (order.AccountId != request.AccountId)
                    throw new LiveCheckoutException("NOT_FOUND", 404);
                if (order.LivestreamId != request.LivestreamId || order.RequestHash != Fingerprint(request))
                    throw new LiveCheckoutException("IDEMPOTENCY_KEY_REUSED", 422);
                if (order.OrderStatus == OrderStatus.Failed)
                {
                    var code = order.CheckoutError ?? "CHECKOUT_FAILED";
                    // PRICE_CHANGED and VOUCHER_INVALID answers carry a current quote.
                    var latest = code is "PRICE_CHANGED" or "VOUCHER_INVALID" ? await TryQuoteAsync(request) : null;
                    throw new LiveCheckoutException(code, LiveCheckoutException.StatusFor(code), latest);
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

            LiveQuoteResult quote;
            try
            {
                quote = await _pricing.QuoteAsync(request.LivestreamId, request.Items, request.VoucherCode,
                    request.AccountId, request.OperationId);
            }
            catch (LiveCheckoutException e)
            {
                // A line the seller removed cannot be priced any more; for the buyer it is out of stock.
                var code = e.Code == "NOT_FOUND" ? "OUT_OF_STOCK" : e.Code;
                await _sales.ReleaseAsync(request.OperationId);
                await FailAsync(order, code);
                throw new LiveCheckoutException(code, LiveCheckoutException.StatusFor(code));
            }

            // A resumed Draft may already hold stock, so every rejection releases by operation id.
            if (!string.IsNullOrWhiteSpace(request.VoucherCode) && quote.VoucherApplied == null)
                throw await RejectAsync(order,
                    quote.Reasons.Contains("VOUCHER_INVALID:EXHAUSTED") ? "VOUCHER_EXHAUSTED" : "VOUCHER_INVALID", quote);
            if (request.ExpectedTotal is { } expected && quote.Total != expected)
                throw await RejectAsync(order, "PRICE_CHANGED", quote);

            foreach (var line in quote.Lines)
            {
                var error = await _sales.ReserveAsync(line.LiveProductId, request.OperationId, line.Quantity, line.Version);
                if (error != null)
                {
                    var code = error switch
                    {
                        "OUT_OF_STOCK" or "NOT_FOUND" => "OUT_OF_STOCK",
                        "LIVE_ENDED" => "LIVE_ENDED",
                        _ => "PRICE_CHANGED"
                    };
                    // Release first: pricing again can fail, and must not leave earlier lines held.
                    await _sales.ReleaseAsync(request.OperationId);
                    // Price again so the caller is not handed the quote that just lost.
                    var fresh = code == "LIVE_ENDED" ? null : await TryQuoteAsync(request);
                    throw await FailAsync(order, code, fresh);
                }
            }

            if (quote.VoucherId is { } voucherId && !await _sales.UseVoucherAsync(voucherId, request.OperationId, request.AccountId))
                throw await RejectAsync(order, "VOUCHER_EXHAUSTED", quote);

            var by = request.AccountId.ToString();
            // As the ordinary order flow does: cash waits for the shop (unpaid COD),
            // confirmed demo/sandbox MoMo payment marks paid immediately, other online methods wait for money.
            var isPaidMoMo = string.Equals(request.PaymentMethod, "MoMo", StringComparison.OrdinalIgnoreCase)
                && !string.IsNullOrWhiteSpace(request.PaymentTransactionId);
            order.OrderStatus = (request.PaymentMethod == "COD" || isPaidMoMo)
                ? OrderStatus.Pending
                : OrderStatus.Waiting;
            if (isPaidMoMo && order.PaymentStatus == PaymentStatus.Pending)
                order.MarkAsPaid(by);
            order.AddItems(quote.Lines.Select(l =>
                new OrderItem(order.Id, l.ProductId, l.Quantity, l.UnitPrice, 0, "", l.VariantId)).ToList());
            order.SetShippingFee(quote.ShippingFee, by);
            order.ApplyDiscount(quote.Discount, by);
            order.VoucherCode = quote.VoucherApplied;
            await _orders.SaveAsync(order);
            return new LiveCheckoutResult(order, true);
        }

        // For an error answer only: null when the lines can no longer be priced.
        private async Task<LiveQuoteResult?> TryQuoteAsync(LiveCheckoutRequest request)
        {
            try
            {
                return await _pricing.QuoteAsync(request.LivestreamId, request.Items, request.VoucherCode, request.AccountId);
            }
            catch (LiveCheckoutException)
            {
                return null;
            }
        }

        private async Task<Orders> CreateDraftAsync(LiveCheckoutRequest request)
        {
            var sale = await _sales.GetSaleAsync(request.LivestreamId) ?? throw new LiveCheckoutException("NOT_FOUND", 404);
            if (!sale.IsLive) throw new LiveCheckoutException("LIVE_ENDED");

            var to = await _sales.GetDeliveryAddressAsync(request.AccountId, request.DeliveryAddressId)
                ?? throw new LiveCheckoutException("NO_DEFAULT_ADDRESS");
            var from = await _sales.GetShopAddressAsync(sale.ShopId)
                ?? throw new LiveCheckoutException("NOT_FOUND", 404);

            var notes = request.CustomerNotes ?? "";
            if (!string.IsNullOrWhiteSpace(request.PaymentTransactionId))
            {
                var marker = $"[payment_tx:{request.PaymentTransactionId.Trim()}]";
                notes = string.IsNullOrWhiteSpace(notes) ? marker : $"{notes} {marker}";
            }
            var order = new Orders(request.AccountId, sale.ShopId,
                to.Name, to.Phone, to.Street, to.Ward, to.District, to.Province, to.PostalCode,
                from.Street, from.Ward, from.District, from.Province, from.PostalCode, from.Name, from.Phone,
                SimulatedShippingProvider, notes, request.LivestreamId,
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
