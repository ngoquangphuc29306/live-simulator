using Microsoft.EntityFrameworkCore;
using OrderService.Application.DTOs;
using OrderService.Application.Services;
using OrderService.Domain.Enums;
using OrderService.Infrastructure.Data;
using OrderService.Infrastructure.Repositories;
using OrderService.Infrastructure.Services;
using Xunit;

// A cancel and a shop confirmation that read the same order must not both win.
// Needs the throwaway PostgreSQL, like LiveOrderStoreTests.
public class OrderStatusRaceTests : IAsyncLifetime
{
    private static readonly string Connection =
        $"Host=127.0.0.1;Port=55432;Username=postgres;Password=test;Database=ord_{Guid.NewGuid():N}";

    private static OrderContext Db() => new(new DbContextOptionsBuilder<OrderContext>().UseNpgsql(Connection).Options);

    public async Task InitializeAsync() { await using var db = Db(); await db.Database.EnsureCreatedAsync(); }
    public async Task DisposeAsync() { await using var db = Db(); await db.Database.EnsureDeletedAsync(); }

    [Theory]
    [InlineData(OrderStatus.Cancelled, OrderStatus.Processing)]
    [InlineData(OrderStatus.Processing, OrderStatus.Cancelled)]
    public async Task The_second_writer_is_refused(OrderStatus first, OrderStatus second)
    {
        var sales = new FakeSales();
        await using (var db = Db())
            await new LiveCheckoutService(sales, new LiveOrderPricing(sales), new LiveOrderStore(db)).CheckoutAsync(
                new LiveCheckoutRequest("op-race", Guid.NewGuid(), FakeSales.Live,
                    new[] { new LiveQuoteItem(FakeSales.Fryer, 1) }, null, "COD", null));

        // both read the order while it is still Pending, as two requests at the same moment would
        await using var one = Db();
        await using var other = Db();
        var mine = await one.Orders.SingleAsync();
        var theirs = await other.Orders.SingleAsync();

        mine.UpdateStatus(first, "buyer");
        await one.SaveChangesAsync();
        theirs.UpdateStatus(second, "shop");

        await Assert.ThrowsAsync<InvalidOperationException>(() => other.SaveChangesAsync());
        // the refused change is dropped, so a job that carries on with its next order can still save
        Assert.Empty(other.ChangeTracker.Entries());
        await other.SaveChangesAsync();
        await using var check = Db();
        Assert.Equal(first, (await check.Orders.SingleAsync()).OrderStatus);
    }
}
