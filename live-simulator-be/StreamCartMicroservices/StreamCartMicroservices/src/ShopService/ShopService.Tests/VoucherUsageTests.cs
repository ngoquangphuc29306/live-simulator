using Microsoft.EntityFrameworkCore;
using ShopService.Domain.Entities;
using ShopService.Domain.Enums;
using ShopService.Infrastructure.Data;
using ShopService.Infrastructure.Services;
using Xunit;

// Needs a throwaway PostgreSQL (never the dev database):
// docker run -d --name ls-test-pg -e POSTGRES_PASSWORD=test -p 127.0.0.1:55432:5432 postgres:16-alpine
public class VoucherUsageTests : IAsyncLifetime
{
    private static readonly string Connection =
        $"Host=127.0.0.1;Port=55432;Username=postgres;Password=test;Database=shop_{Guid.NewGuid():N}";

    private static ShopContext Db() => new(new DbContextOptionsBuilder<ShopContext>().UseNpgsql(Connection).Options);

    public async Task InitializeAsync() { await using var db = Db(); await db.Database.EnsureCreatedAsync(); }
    public async Task DisposeAsync() { await using var db = Db(); await db.Database.EnsureDeletedAsync(); }

    private static async Task<(Guid Shop, Guid Voucher)> Seed(int quantity, string code = "LIVE200K")
    {
        await using var db = Db();
        var shop = new Shop("Shop test");
        var voucher = new ShopVoucher(shop.Id, code, "d", VoucherType.FixedAmount, 200_000m, 1_000_000m,
            DateTime.UtcNow.AddDays(-1), DateTime.UtcNow.AddDays(1), quantity);
        db.Add(shop);
        db.Add(voucher);
        // Columns the constructors leave null but the tables require.
        foreach (var entry in db.ChangeTracker.Entries())
            foreach (var p in entry.Properties.Where(p => p.CurrentValue == null && !p.Metadata.IsNullable && p.Metadata.ClrType == typeof(string)))
                p.CurrentValue = "";
        await db.SaveChangesAsync();
        return (shop.Id, voucher.Id);
    }

    private static async Task<bool> Use(Guid voucher, string op)
    {
        await using var db = Db();
        return await new VoucherUsageService(db).UseAsync(voucher, op);
    }

    private static async Task<ShopPricing?> Pricing(Guid shop, string? code, string? op)
    {
        await using var db = Db();
        return await new VoucherUsageService(db).GetPricingAsync(shop, code, op);
    }

    [Fact]
    public async Task Last_use_goes_to_one_operation_only()
    {
        for (var round = 0; round < 5; round++)
        {
            var (shop, voucher) = await Seed(1, $"LIVE{round}");
            var results = await Task.WhenAll(Use(voucher, $"a{round}"), Use(voucher, $"b{round}"));
            Assert.Single(results, true);
            Assert.Equal(0, (await Pricing(shop, $"live{round}", null))!.Voucher!.Remaining);
        }
    }

    [Fact]
    public async Task Same_operation_uses_once_and_still_sees_its_own_use_as_available()
    {
        var (shop, voucher) = await Seed(1);
        var results = await Task.WhenAll(Use(voucher, "op"), Use(voucher, "op"));
        Assert.All(results, Assert.True);
        Assert.True(await Use(voucher, "op"));

        Assert.Equal(1, (await Pricing(shop, "live200k", "op"))!.Voucher!.Remaining);
        Assert.Equal(0, (await Pricing(shop, "live200k", "other"))!.Voucher!.Remaining);
        await using var db = Db();
        Assert.Equal(1, (await db.ShopVouchers.AsNoTracking().SingleAsync(v => v.Id == voucher)).UsedQuantity);
    }

    [Fact]
    public async Task Release_gives_the_use_back_once()
    {
        var (_, voucher) = await Seed(1);
        await Use(voucher, "op");

        async Task Release() { await using var db = Db(); await new VoucherUsageService(db).ReleaseAsync("op"); }
        await Task.WhenAll(Release(), Release());
        await Release();

        await using var read = Db();
        Assert.Equal(0, (await read.ShopVouchers.AsNoTracking().SingleAsync(v => v.Id == voucher)).UsedQuantity);
        Assert.True(await Use(voucher, "next"));
    }

    [Fact]
    public async Task Pricing_returns_default_fee_and_flags_another_shops_voucher()
    {
        var (shop, _) = await Seed(5);
        var (other, _) = await Seed(5, "OTHER");

        Assert.Equal(20_000m, (await Pricing(shop, null, null))!.SimulatedShippingFee);
        Assert.Equal(shop, (await Pricing(shop, "LIVE200K", null))!.Voucher!.ShopId);
        // Codes are unique across shops; another shop sees whose voucher it is.
        Assert.Equal(shop, (await Pricing(other, "LIVE200K", null))!.Voucher!.ShopId);
        Assert.Null((await Pricing(shop, "NOPE", null))!.Voucher);
        Assert.Null(await Pricing(Guid.NewGuid(), null, null));
    }
}
