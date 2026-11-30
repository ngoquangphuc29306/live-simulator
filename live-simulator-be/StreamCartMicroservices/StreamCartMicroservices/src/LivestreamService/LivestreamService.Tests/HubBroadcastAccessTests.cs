using LivestreamService.Infrastructure.Hubs;
using Xunit;

public class HubBroadcastAccessTests
{
    // A public hub method can be invoked by any connected client, so these would let anyone fake what viewers see.
    [Theory]
    [InlineData("BroadcastStockChange")]
    [InlineData("BroadcastLivestreamOrderStats")]
    [InlineData("BroadcastNewOrderCelebration")]
    [InlineData("BroadcastProductSalesUpdate")]
    public void Clients_cannot_broadcast_shop_data(string method) =>
        Assert.Null(typeof(SignalRChatHub).GetMethod(method));
}
