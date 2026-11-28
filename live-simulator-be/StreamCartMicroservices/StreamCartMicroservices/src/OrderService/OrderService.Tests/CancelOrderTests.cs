using OrderService.Application.DTOs;
using OrderService.Application.Services;
using OrderService.Domain.Entities;
using OrderService.Domain.Enums;
using Xunit;

public class CancelOrderTests
{
    private readonly FakeSales _sales = new();
    private readonly FakeOrders _orders = new();
    private readonly Guid _buyer = Guid.NewGuid();

    private LiveCheckoutService Service() => new(_sales, new LiveOrderPricing(_sales), _orders);

    private async Task<Orders> Placed() => (await Service().CheckoutAsync(new LiveCheckoutRequest(
        "order:t:1", _buyer, FakeSales.Live, new[] { new LiveQuoteItem(FakeSales.Fryer, 1) }, null, "COD", null))).Order;

    [Fact]
    public async Task Only_the_buyer_the_shop_or_an_admin_may_cancel()
    {
        var order = await Placed();
        var shop = order.ShopId.ToString();
        var other = Guid.NewGuid();

        Assert.True(CancelPermission.Allows(order, _buyer, "", isSeller: false, isAdmin: false));
        Assert.True(CancelPermission.Allows(order, other, shop, isSeller: true, isAdmin: false));
        Assert.True(CancelPermission.Allows(order, other, "", isSeller: false, isAdmin: true));
        Assert.False(CancelPermission.Allows(order, other, "", isSeller: false, isAdmin: false));
        Assert.False(CancelPermission.Allows(order, other, Guid.NewGuid().ToString(), isSeller: true, isAdmin: false));
        // A shop claim without the seller role is not enough.
        Assert.False(CancelPermission.Allows(order, other, shop, isSeller: false, isAdmin: false));
    }

    [Theory]
    [InlineData(OrderStatus.Waiting, true)]
    [InlineData(OrderStatus.Pending, true)]
    [InlineData(OrderStatus.Processing, true)]
    [InlineData(OrderStatus.Shipped, false)]
    [InlineData(OrderStatus.OnDelivere, false)]
    [InlineData(OrderStatus.Delivered, false)]
    [InlineData(OrderStatus.Completed, false)]
    [InlineData(OrderStatus.Returning, false)]
    [InlineData(OrderStatus.Refunded, false)]
    public void Only_orders_not_yet_sent_can_be_cancelled(OrderStatus status, bool allowed) =>
        Assert.Equal(allowed, CancelPermission.StatusAllows(status));

    [Fact]
    public async Task Cancelled_live_order_gives_back_what_its_operation_held()
    {
        var order = await Placed();
        await Service().ReleaseCancelledAsync(order);
        Assert.Empty(_sales.Released);

        order.OrderStatus = OrderStatus.Cancelled;
        await Service().ReleaseCancelledAsync(order);
        Assert.Equal(new[] { "order:t:1" }, _sales.Released);

        order.OperationId = null; // an ordinary (non-live) order holds nothing here
        await Service().ReleaseCancelledAsync(order);
        Assert.Single(_sales.Released);
    }
}
