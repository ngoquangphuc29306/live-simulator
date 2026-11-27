using Microsoft.EntityFrameworkCore;
using OrderService.Application.DTOs;
using OrderService.Application.Services;
using OrderService.Domain.Enums;
using OrderService.Infrastructure.Data;
using OrderService.Infrastructure.Services;
using Xunit;

// Needs a throwaway PostgreSQL (never the dev database):
// docker run -d --name ls-test-pg -e POSTGRES_PASSWORD=test -p 127.0.0.1:55432:5432 postgres:16-alpine
public class LiveOrderStoreTests : IAsyncLifetime
{
    private static readonly string Connection =
        $"Host=127.0.0.1;Port=55432;Username=postgres;Password=test;Database=ord_{Guid.NewGuid():N}";

    private static OrderContext Db() => new(new DbContextOptionsBuilder<OrderContext>().UseNpgsql(Connection).Options);

    public async Task InitializeAsync() { await using var db = Db(); await db.Database.EnsureCreatedAsync(); }
    public async Task DisposeAsync() { await using var db = Db(); await db.Database.EnsureDeletedAsync(); }

    private static async Task<LiveCheckoutResult> Checkout(FakeSales sales, string op, Guid buyer)
    {
        await using var db = Db();
        return await new LiveCheckoutService(sales, new LiveOrderPricing(sales), new LiveOrderStore(db)).CheckoutAsync(
            new LiveCheckoutRequest(op, buyer, FakeSales.Live, new[] { new LiveQuoteItem(FakeSales.Fryer, 2) }, null, "COD", null));
    }

    [Fact]
    public async Task Order_and_items_are_saved_once_and_drafts_stay_hidden()
    {
        var sales = new FakeSales();
        var buyer = Guid.NewGuid();
        var first = await Checkout(sales, "op-ok", buyer);
        var again = await Checkout(sales, "op-ok", buyer);
        Assert.False(again.Created);
        Assert.Equal(first.Order.Id, again.Order.Id);

        sales.ReserveError = "OUT_OF_STOCK";
        await Assert.ThrowsAsync<LiveCheckoutException>(() => Checkout(sales, "op-failed", buyer));

        await using var db = Db();
        var visible = await db.Orders.Include(o => o.Items).SingleAsync();
        Assert.Equal((OrderStatus.Pending, 3_200_000m), (visible.OrderStatus, visible.FinalAmount));
        Assert.Equal(2, Assert.Single(visible.Items).Quantity);
        Assert.Equal(2, await db.Orders.IgnoreQueryFilters().CountAsync());
    }

    [Fact]
    public async Task Second_draft_with_the_same_operation_is_refused()
    {
        var sales = new FakeSales { ReserveThrows = new HttpRequestException("timeout") };
        await Assert.ThrowsAsync<HttpRequestException>(() => Checkout(sales, "op", Guid.NewGuid()));

        await using var db = Db();
        var draft = (await new LiveOrderStore(db).FindByOperationIdAsync("op"))!;
        await using var other = Db();
        var copy = (await new LiveOrderStore(other).FindByOperationIdAsync("op"))!;
        other.Entry(copy).State = EntityState.Detached;
        copy.GetType().GetProperty("Id")!.SetValue(copy, Guid.NewGuid());
        foreach (var item in copy.Items) other.Entry(item).State = EntityState.Detached;

        await using var third = Db();
        Assert.False(await new LiveOrderStore(third).TryInsertDraftAsync(copy));
        Assert.Equal(OrderStatus.Draft, draft.OrderStatus);
    }
}
