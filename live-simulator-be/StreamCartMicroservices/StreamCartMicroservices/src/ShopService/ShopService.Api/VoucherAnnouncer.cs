using MassTransit;
using Shared.Messaging.Event.LivestreamEvents;
using ShopService.Infrastructure.Services;

namespace ShopService.Api
{
    /// <summary>Publishes that a live voucher started or ended, for the viewers' screens.</summary>
    public class VoucherAnnouncer
    {
        private readonly VoucherWalletService _vouchers;
        private readonly IPublishEndpoint _publisher;
        private readonly ILogger<VoucherAnnouncer> _logger;

        public VoucherAnnouncer(VoucherWalletService vouchers, IPublishEndpoint publisher, ILogger<VoucherAnnouncer> logger)
        {
            _vouchers = vouchers;
            _publisher = publisher;
            _logger = logger;
        }

        public async Task AnnounceAsync(Guid voucherId, bool started)
        {
            var voucher = await _vouchers.FindAsync(voucherId);
            if (voucher?.LivestreamId is not { } livestreamId) return;
            try
            {
                // The change is already saved: a broker that is down must not fail or hang the seller's request.
                using var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(3));
                await _publisher.Publish(new LivestreamVoucherChangedEvent
                {
                    VoucherId = voucher.Id,
                    LivestreamId = livestreamId,
                    Started = started,
                    Code = voucher.Code,
                    Type = (int)voucher.Type,
                    Value = voucher.Value,
                    MaxValue = voucher.MaxValue,
                    MinOrderAmount = voucher.MinOrderAmount,
                    EndsAt = voucher.EndDate,
                    TargetAccountId = voucher.TargetAccountId
                }, timeout.Token);
            }
            catch (Exception e)
            {
                _logger.LogError(e, "Could not announce voucher {VoucherId}", voucherId);
            }
        }
    }
}
