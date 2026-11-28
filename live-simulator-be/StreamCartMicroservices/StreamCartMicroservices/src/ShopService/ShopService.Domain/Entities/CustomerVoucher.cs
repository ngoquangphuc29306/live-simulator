namespace ShopService.Domain.Entities
{
    // A voucher saved in a buyer's wallet; (AccountId, VoucherId) is unique.
    public class CustomerVoucher
    {
        public Guid Id { get; set; } = Guid.NewGuid();
        public Guid AccountId { get; set; }
        public Guid VoucherId { get; set; }
        public DateTime ClaimedAt { get; set; }
        public DateTime? UsedAt { get; set; }
        public Guid? OrderId { get; set; }
    }
}
