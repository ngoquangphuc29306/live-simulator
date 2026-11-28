namespace LivestreamService.Domain.Entities
{
    // Stock held for one order operation; (OperationId, LivestreamProductId) is the key.
    public class StockReservation
    {
        public string OperationId { get; set; } = string.Empty;
        public Guid LivestreamProductId { get; set; }
        public int Quantity { get; set; }
        public DateTime? ReleasedAt { get; set; }
    }
}
