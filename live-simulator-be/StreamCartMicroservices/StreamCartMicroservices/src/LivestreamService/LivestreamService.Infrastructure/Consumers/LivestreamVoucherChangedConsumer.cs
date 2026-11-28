using LivestreamService.Infrastructure.Hubs;
using MassTransit;
using Microsoft.AspNetCore.SignalR;
using Shared.Messaging.Event.LivestreamEvents;

namespace LivestreamService.Infrastructure.Consumers
{
    /// <summary>Tells the people watching that a voucher started or ended.</summary>
    public class LivestreamVoucherChangedConsumer : IConsumer<LivestreamVoucherChangedEvent>
    {
        private readonly IHubContext<SignalRChatHub> _hub;

        public LivestreamVoucherChangedConsumer(IHubContext<SignalRChatHub> hub) => _hub = hub;

        public Task Consume(ConsumeContext<LivestreamVoucherChangedEvent> context)
        {
            var voucher = context.Message;
            // A private code is read from its owner's wallet; broadcasting it would leak it to other viewers.
            if (voucher.TargetAccountId != null) return Task.CompletedTask;

            return _hub.Clients
                .Groups($"livestream_{voucher.LivestreamId}", $"livestream_viewers_{voucher.LivestreamId}")
                .SendAsync(voucher.Started ? "LivestreamVoucherStarted" : "LivestreamVoucherEnded", new
                {
                    voucher.VoucherId,
                    voucher.LivestreamId,
                    voucher.Code,
                    voucher.Type,
                    voucher.Value,
                    voucher.MaxValue,
                    voucher.MinOrderAmount,
                    voucher.EndsAt
                });
        }
    }
}
