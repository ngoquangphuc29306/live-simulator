namespace OrderService.Application.DTOs
{
    public record LiveQuoteItem(Guid LivestreamProductId, int Quantity);

    // Money is whole VND; names follow the Quote schema of the agent contract.
    public record LiveQuoteResult(
        long Subtotal,
        long Discount,
        long ShippingFee,
        long Total,
        string? VoucherApplied,
        List<string> Reasons,
        DateTime ExpiresAt,
        List<LiveQuoteLine> Lines)
    {
        [System.Text.Json.Serialization.JsonIgnore]
        public Guid ShopId { get; init; }
        [System.Text.Json.Serialization.JsonIgnore]
        public Guid? VoucherId { get; init; }
    }

    public record LiveQuoteLine(
        Guid LiveProductId,
        Guid ProductId,
        Guid? VariantId,
        Guid ShopId,
        long UnitPrice,
        int Quantity,
        int Stock,
        int Version);
}
