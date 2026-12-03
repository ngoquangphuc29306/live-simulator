using LivestreamService.Infrastructure.Hubs;
using LivestreamService.Infrastructure.Consumers;
using MassTransit;
using Microsoft.AspNetCore.SignalR;
using Microsoft.Extensions.Logging.Abstractions;
using Moq;
using Shared.Messaging.Event.LivestreamEvents;
using System.Text.Json;
using Xunit;

public class HubBroadcastAccessTests
{
    [Fact]
    public async Task Stats_broadcast_carries_the_observed_batch_without_inventing_session_totals()
    {
        var batch = new LivestreamOrderStatsUpdatedEvent
        {
            LivestreamId = Guid.NewGuid(), NewOrderCount = 2, NewRevenue = 125000, NewItemCount = 4,
            Timestamp = DateTime.UtcNow.AddMinutes(-3), OrderIds = [Guid.NewGuid(), Guid.NewGuid()]
        };
        var client = new Mock<IClientProxy>();
        object? payload = null;
        client.Setup(c => c.SendCoreAsync("LivestreamOrderStatsUpdated", It.IsAny<object?[]>(), It.IsAny<CancellationToken>()))
            .Callback<string, object?[], CancellationToken>((_, args, _) => payload = args.Single())
            .Returns(Task.CompletedTask);
        var hub = new Mock<IHubContext<SignalRChatHub>>();
        hub.Setup(h => h.Clients.Group($"livestream_viewers_{batch.LivestreamId}")).Returns(client.Object);
        var ctx = new Mock<ConsumeContext<LivestreamOrderStatsUpdatedEvent>>();
        ctx.SetupGet(c => c.Message).Returns(batch);
        await new LivestreamOrderStatsUpdatedConsumer(hub.Object,
            NullLogger<LivestreamOrderStatsUpdatedConsumer>.Instance).Consume(ctx.Object);
        var json = JsonSerializer.SerializeToElement(payload);
        Assert.Equal(batch.NewOrderCount, json.GetProperty("NewOrderCount").GetInt32());
        Assert.Equal(batch.NewRevenue, json.GetProperty("NewRevenue").GetDecimal());
        Assert.Equal(batch.Timestamp, json.GetProperty("Timestamp").GetDateTime());
        Assert.Equal(batch.OrderIds, json.GetProperty("OrderIds").Deserialize<List<Guid>>());
        foreach (var name in new[] { "OrdersLastHour", "TotalOrderCount", "TotalRevenue", "TopProducts", "RecentOrders" })
            Assert.False(json.TryGetProperty(name, out _));
    }

    // A public hub method can be invoked by any connected client, so these would let anyone fake what viewers see.
    [Theory]
    [InlineData("BroadcastStockChange")]
    [InlineData("BroadcastLivestreamOrderStats")]
    [InlineData("BroadcastNewOrderCelebration")]
    [InlineData("BroadcastProductSalesUpdate")]
    public void Clients_cannot_broadcast_shop_data(string method) =>
        Assert.Null(typeof(SignalRChatHub).GetMethod(method));
}
