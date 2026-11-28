namespace ShopService.Domain.Entities
{
    // One voucher use per order operation; (OperationId, VoucherId) is the key.
    public class VoucherUsage
    {
        public string OperationId { get; set; } = string.Empty;
        public Guid VoucherId { get; set; }
        public DateTime UsedAt { get; set; }
        public Guid? AccountId { get; set; }
    }
}
