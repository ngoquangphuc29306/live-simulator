using OrderService.Application.DTOs;

namespace OrderService.Application.Services
{
    /// <summary>The only place a live order is priced; quote and checkout both use it.</summary>
    public class LiveOrderPricing
    {
        private readonly ILiveSalesGateway _sales;

        public LiveOrderPricing(ILiveSalesGateway sales) => _sales = sales;

        public async Task<LiveQuoteResult> QuoteAsync(Guid livestreamId, IReadOnlyList<LiveQuoteItem> items,
            string? voucherCode, Guid accountId, string? operationId = null)
        {
            if (items == null || items.Count == 0 || items.Any(i => i.Quantity <= 0 || i.Quantity > 999))
                throw new LiveCheckoutException("INVALID_ITEMS", 400);

            var sale = await _sales.GetSaleAsync(livestreamId) ?? throw new LiveCheckoutException("NOT_FOUND", 404);

            var lines = items
                .GroupBy(i => i.LivestreamProductId)
                .Select(group =>
                {
                    var product = sale.Products.FirstOrDefault(p => p.Id == group.Key)
                        ?? throw new LiveCheckoutException("NOT_FOUND", 404);
                    return new LiveQuoteLine(product.Id, product.ProductId, product.VariantId, sale.ShopId,
                        (long)Math.Floor(product.Price), group.Sum(i => i.Quantity), product.Stock, product.Version);
                })
                .ToList();

            var code = string.IsNullOrWhiteSpace(voucherCode) ? null : voucherCode.Trim().ToUpperInvariant();
            var pricing = await _sales.GetShopPricingAsync(sale.ShopId, code, operationId);

            var subtotal = lines.Sum(l => l.UnitPrice * l.Quantity);
            var shipping = (long)Math.Floor(pricing.SimulatedShippingFee);
            var now = DateTime.UtcNow;
            var expiresAt = now.AddMinutes(5);
            var discount = 0L;
            var reasons = new List<string>();
            string? applied = null;
            Guid? voucherId = null;

            if (code != null)
            {
                var voucher = pricing.Voucher;
                var problem = Check(voucher, sale.ShopId, livestreamId, accountId, subtotal, now);
                if (problem != null)
                {
                    reasons.Add($"VOUCHER_INVALID:{problem}");
                }
                else
                {
                    var raw = voucher!.IsPercentage ? subtotal * voucher.Value / 100m : voucher.Value;
                    if (voucher.MaxValue is { } max && max > 0) raw = Math.Min(raw, max);
                    discount = Math.Min((long)Math.Floor(raw), subtotal);
                    applied = voucher.Code;
                    voucherId = voucher.Id;
                    if (voucher.EndDate < expiresAt) expiresAt = voucher.EndDate;
                }
            }

            return new LiveQuoteResult(subtotal, discount, shipping, subtotal - discount + shipping, applied, reasons, expiresAt, lines)
            {
                ShopId = sale.ShopId,
                VoucherId = voucherId
            };
        }

        private static string? Check(VoucherRule? voucher, Guid shopId, Guid livestreamId, Guid accountId, long subtotal, DateTime now)
        {
            if (voucher == null) return "NOT_FOUND";
            if (voucher.ShopId != shopId) return "WRONG_SHOP";
            // Before the checks below, which would otherwise describe a code that is not the caller's.
            if (voucher.TargetAccountId is { } target && target != accountId) return "NOT_TARGETED";
            if (voucher.LivestreamId is { } live && live != livestreamId) return "WRONG_LIVESTREAM";
            if (!voucher.IsActive || voucher.StartDate > now) return "INACTIVE";
            if (voucher.EndDate <= now) return "EXPIRED";
            if (voucher.Remaining <= 0) return "EXHAUSTED";
            return subtotal < voucher.MinOrderAmount ? "MIN_ORDER" : null;
        }
    }
}
