using MassTransit;
using Microsoft.Extensions.Logging;
using LivestreamService.Infrastructure.Hubs;
using Microsoft.AspNetCore.SignalR;
using Shared.Messaging.Event.LivestreamEvents;
using System.Threading.Tasks;

namespace LivestreamService.Infrastructure.Consumers
{
    /// <summary>
    /// Consumer để nhận và xử lý event cập nhật thống kê đơn hàng livestream
    /// </summary>
    public class LivestreamOrderStatsUpdatedConsumer : IConsumer<LivestreamOrderStatsUpdatedEvent>
    {
        private readonly IHubContext<SignalRChatHub> _hubContext;
        private readonly ILogger<LivestreamOrderStatsUpdatedConsumer> _logger;

        public LivestreamOrderStatsUpdatedConsumer(
            IHubContext<SignalRChatHub> hubContext,
            ILogger<LivestreamOrderStatsUpdatedConsumer> logger)
        {
            _hubContext = hubContext;
            _logger = logger;
        }

        public async Task Consume(ConsumeContext<LivestreamOrderStatsUpdatedEvent> context)
        {
            var message = context.Message;

            try
            {
                _logger.LogInformation("📊 Processing livestream order stats update for {LivestreamId}: {NewOrderCount} orders, {NewRevenue:N0}đ",
                    message.LivestreamId, message.NewOrderCount, message.NewRevenue);

                await BroadcastLivestreamOrderStatsAsync(message);

                // 3. ✅ Broadcast thông báo đơn hàng mới cho viewers
                await BroadcastNewOrderNotificationAsync(message.LivestreamId, message);

                _logger.LogInformation("✅ Successfully processed livestream stats update for {LivestreamId}", message.LivestreamId);
            }
            catch (Exception ex)
            {
                _logger.LogError(ex, "❌ Error processing livestream order stats update for {LivestreamId}", message.LivestreamId);
                throw; // Re-throw để MassTransit retry nếu cần
            }
        }

        /// <summary>
        /// Broadcast order statistics update to all livestream viewers
        /// </summary>
        private Task BroadcastLivestreamOrderStatsAsync(LivestreamOrderStatsUpdatedEvent batch)
        {
            // The event describes one checkout batch. Session totals belong to the seller's revenue endpoint.
            return _hubContext.Clients.Group($"livestream_viewers_{batch.LivestreamId}")
                .SendAsync("LivestreamOrderStatsUpdated", new
                {
                    batch.LivestreamId,
                    batch.NewOrderCount,
                    batch.NewRevenue,
                    batch.NewItemCount,
                    batch.OrderIds,
                    batch.ProductsSold,
                    batch.Timestamp,
                    Message = $"{batch.NewOrderCount} đơn hàng mới, giá trị {batch.NewRevenue:N0}đ"
                });
        }

        /// <summary>
        /// Broadcast new order notification with celebratory effect
        /// </summary>
        private async Task BroadcastNewOrderNotificationAsync(Guid livestreamId, LivestreamOrderStatsUpdatedEvent message)
        {
            try
            {
                var groupName = $"livestream_viewers_{livestreamId}";

                // ✅ Gửi notification về đơn hàng mới với hiệu ứng
                await _hubContext.Clients.Group(groupName).SendAsync("NewLivestreamOrder", new
                {
                    LivestreamId = livestreamId,
                    OrderCount = message.NewOrderCount,
                    Revenue = message.NewRevenue,
                    ItemCount = message.NewItemCount,
                    OrderIds = message.OrderIds,
                    ProductsSold = message.ProductsSold.Select(p => new
                    {
                        ProductId = p.ProductId,
                        QuantitySold = p.QuantitySold,
                        Revenue = p.Revenue
                    }),
                    Timestamp = message.Timestamp,
                    // ✅ Celebration effect data
                    CelebrationEffect = new
                    {
                        Type = message.NewOrderCount >= 5 ? "FIREWORKS" : "CONFETTI",
                        Duration = 3000,
                        Intensity = Math.Min(message.NewOrderCount, 10)
                    },
                    Message = GenerateOrderMessage(message.NewOrderCount, message.NewRevenue),
                    ShowAnimation = true
                });

                _logger.LogInformation("🎉 Broadcasted new order notification for {LivestreamId}: {OrderCount} orders",
                    livestreamId, message.NewOrderCount);
            }
            catch (Exception ex)
            {
                _logger.LogError(ex, "❌ Error broadcasting new order notification for {LivestreamId}", livestreamId);
            }
        }

        /// <summary>
        /// Generate order celebration message
        /// </summary>
        private string GenerateOrderMessage(int orderCount, decimal revenue)
        {
            return orderCount switch
            {
                1 => $"🎉 Có đơn hàng mới! +{revenue:N0}đ",
                >= 2 and <= 4 => $"🔥 {orderCount} đơn hàng liên tiếp! +{revenue:N0}đ",
                >= 5 and <= 9 => $"💥 BOOM! {orderCount} đơn hàng cùng lúc! +{revenue:N0}đ",
                >= 10 => $"🚀 SIÊU HOT! {orderCount} đơn hàng trong 1 lần! +{revenue:N0}đ",
                _ => $"✅ +{orderCount} đơn hàng, +{revenue:N0}đ"
            };
        }
    }
}
