using System;

namespace Shared.Messaging.Event.LivestreamEvents
{
    /// <summary>A voucher of a livestream started or stopped being offered.</summary>
    public class LivestreamVoucherChangedEvent
    {
        public Guid VoucherId { get; set; }
        public Guid LivestreamId { get; set; }
        public bool Started { get; set; }
        public string Code { get; set; } = string.Empty;
        public int Type { get; set; }
        public decimal Value { get; set; }
        public decimal? MaxValue { get; set; }
        public decimal MinOrderAmount { get; set; }
        public DateTime EndsAt { get; set; }
        /// <summary>Set for a private code, which must never be broadcast to the live.</summary>
        public Guid? TargetAccountId { get; set; }
    }
}
