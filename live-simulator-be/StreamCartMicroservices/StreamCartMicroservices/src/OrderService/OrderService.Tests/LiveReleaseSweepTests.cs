using Microsoft.EntityFrameworkCore;
using Microsoft.Extensions.Logging.Abstractions;
using OrderService.Application.DTOs;
using OrderService.Application.Services;
using OrderService.Domain.Enums;
using OrderService.Infrastructure.Data;
using OrderService.Infrastructure.Services;
using Xunit;

// Needs the throwaway PostgreSQL (see LiveOrderStoreTests).
public class LiveReleaseSweepTests : IAsyncLifetime
{
    private static readonly string Connection =
        $"Host=127.0.0.1;Port=55432;Username=postgres;Password=test;Database=sweep_{Guid.NewGuid():N}";

    private static OrderContext Db() => new(new DbContextOptionsBuilder<OrderContext>().UseNpgsql(Connection).Options);

    public async Task InitializeAsync() { await using var db = Db(); await db.Database.EnsureCreatedAsync(); }
    public async Task DisposeAsync() { await using var db = Db(); await db.Database.EnsureDeletedAsync(); }

    private static async Task<Guid> Place(FakeSales sales, string op)
    {
        await using var db = Db();
        return (await new LiveCheckoutService(sales, new LiveOrderPricing(sales), new LiveOrderStore(db)).CheckoutAsync(
            new LiveCheckoutRequest(op, Guid.NewGuid(), FakeSales.Live, new[] { new LiveQuoteItem(FakeSales.Fryer, 1) }, null, "COD", null))).Order.Id;
    }

    private static async Task Cancel(Guid id)
    {
        await using var db = Db();
        // Whatever cancelled it (a job, a timeout, a consumer) only changed the status.
        (await db.Orders.SingleAsync(o => o.Id == id)).OrderStatus = OrderStatus.Cancelled;
        await db.SaveChangesAsync();
    }

    private static async Task Sweep(FakeSales sales)
    {
        await using var db = Db();
        await new LiveReleaseSweep(db, sales, NullLogger<LiveReleaseSweep>.Instance).RunAsync();
    }

    [Fact]
    public async Task Cancelled_live_orders_are_released_once_and_others_are_left_alone()
    {
        var sales = new FakeSales();
        var cancelled = await Place(sales, "op-cancelled");
        await Place(sales, "op-active");
        await Cancel(cancelled);

        await Sweep(sales);
        await Sweep(sales);

        Assert.Equal(new[] { "op-cancelled" }, sales.Released);
    }

    [Fact]
    public async Task One_order_that_always_fails_does_not_hold_back_the_others()
    {
        var sales = new FakeSales { BrokenOperation = "op-broken" };
        // More failing-or-good rows than one run takes, so a fixed order could never reach the later ones.
        await Cancel(await Place(sales, "op-broken"));
        for (var n = 0; n < 25; n++) await Cancel(await Place(sales, $"op-{n}"));

        for (var run = 0; run < 6; run++) await Sweep(sales);

        Assert.Equal(25, sales.Released.Distinct().Count());
    }

    [Fact]
    public async Task A_failed_release_is_tried_again_next_time()
    {
        var sales = new FakeSales();
        await Cancel(await Place(sales, "op"));

        sales.ReleaseThrows = new HttpRequestException("down");
        await Sweep(sales);
        Assert.Empty(sales.Released);

        sales.ReleaseThrows = null;
        await Sweep(sales);
        Assert.Equal(new[] { "op" }, sales.Released);
    }
}
