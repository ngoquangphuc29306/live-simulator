using LivestreamService.Domain.Entities;
using LivestreamService.Infrastructure.Data;
using LivestreamService.Infrastructure.Services;
using Microsoft.EntityFrameworkCore;
using Xunit;

// Needs a throwaway PostgreSQL (never the dev database):
// docker run -d --name ls-test-pg -e POSTGRES_PASSWORD=test -p 127.0.0.1:55432:5432 postgres:16-alpine
public class StockReservationTests : IAsyncLifetime
{
    private static readonly string Connection =
        $"Host=127.0.0.1;Port=55432;Username=postgres;Password=test;Database=ls_{Guid.NewGuid():N}";

    private static LivestreamDbContext Db() =>
        new(new DbContextOptionsBuilder<LivestreamDbContext>().UseNpgsql(Connection).Options);

    public async Task InitializeAsync() { await using var db = Db(); await db.Database.EnsureCreatedAsync(); }
    public async Task DisposeAsync() { await using var db = Db(); await db.Database.EnsureDeletedAsync(); }

    private static async Task<Guid> Seed(int stock)
    {
        await using var db = Db();
        var livestream = new Livestream("t", "d", Guid.NewGuid(), Guid.NewGuid(), Guid.NewGuid(), DateTime.UtcNow, "room", "key", "tester");
        livestream.Start("tester", livestream.LivestreamHostId);
        var product = new LivestreamProduct(livestream.Id, "p", "", 100_000m, 100_000m, stock);
        db.AddRange(livestream, product);
        // Columns the constructor leaves null but the table requires.
        foreach (var p in db.Entry(livestream).Properties.Where(x => x.CurrentValue == null && !x.Metadata.IsNullable && x.Metadata.ClrType == typeof(string)))
            p.CurrentValue = "";
        await db.SaveChangesAsync();
        return product.Id;
    }

    private static async Task<ReserveResult> Reserve(Guid id, string op, int quantity, int version)
    {
        await using var db = Db();
        return await new StockReservationService(db).ReserveAsync(id, op, quantity, version);
    }

    private static async Task<int> Release(string op)
    {
        await using var db = Db();
        return (await new StockReservationService(db).ReleaseAsync(op)).Count;
    }

    private static async Task<(int Stock, int Version)> Read(Guid id)
    {
        await using var db = Db();
        var p = await db.LivestreamProducts.AsNoTracking().SingleAsync(x => x.Id == id);
        return (p.Stock, p.Version);
    }

    [Fact]
    public async Task Two_parallel_reserves_on_last_item_give_one_winner()
    {
        for (var round = 0; round < 5; round++)
        {
            var id = await Seed(1);
            var results = await Task.WhenAll(Reserve(id, $"a{round}", 1, 0), Reserve(id, $"b{round}", 1, 0));
            Assert.Single(results, ReserveResult.Reserved);
            Assert.Single(results, ReserveResult.OutOfStock);
            Assert.Equal((0, 1), await Read(id));
        }
    }

    [Fact]
    public async Task Same_operation_reserves_once_even_in_parallel()
    {
        var id = await Seed(5);
        var results = await Task.WhenAll(Reserve(id, "op", 2, 0), Reserve(id, "op", 2, 0));
        Assert.All(results, r => Assert.Equal(ReserveResult.Reserved, r));
        Assert.Equal(ReserveResult.Reserved, await Reserve(id, "op", 2, 0));
        Assert.Equal((3, 1), await Read(id));
    }

    [Fact]
    public async Task Release_returns_stock_once_for_every_line_of_the_operation()
    {
        var first = await Seed(5);
        var second = await Seed(5);
        await Reserve(first, "op", 2, 0);
        await Reserve(second, "op", 1, 0);

        Assert.Equal(2, await Release("op"));
        Assert.Equal(0, await Release("op"));

        Assert.Equal((5, 2), await Read(first));
        Assert.Equal((5, 2), await Read(second));
        // A released operation holds nothing, so it must not report success again.
        Assert.Equal(ReserveResult.Released, await Reserve(first, "op", 2, 2));
    }

    [Fact]
    public async Task An_ended_live_reserves_nothing_but_still_releases()
    {
        var id = await Seed(5);
        await Reserve(id, "before", 1, 0);
        await using (var db = Db())
        {
            var live = await db.Livestreams.SingleAsync(l => db.LivestreamProducts.Any(p => p.Id == id && p.LivestreamId == l.Id));
            live.End("seller");
            await db.SaveChangesAsync();
        }

        Assert.Equal(ReserveResult.LiveEnded, await Reserve(id, "after", 1, 1));
        Assert.Equal((4, 1), await Read(id));
        Assert.Equal(1, await Release("before"));
    }

    [Fact]
    public async Task Stale_version_is_price_changed_and_short_stock_is_out_of_stock()
    {
        var id = await Seed(5);
        Assert.Equal(ReserveResult.PriceChanged, await Reserve(id, "stale", 1, 7));
        Assert.Equal(ReserveResult.OutOfStock, await Reserve(id, "big", 6, 0));
        Assert.Equal(ReserveResult.NotFound, await Reserve(Guid.NewGuid(), "none", 1, 0));
        Assert.Equal((5, 0), await Read(id));
    }
}
