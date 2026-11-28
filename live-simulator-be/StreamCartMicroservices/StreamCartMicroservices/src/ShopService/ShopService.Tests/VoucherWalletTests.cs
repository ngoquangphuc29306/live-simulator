using Microsoft.EntityFrameworkCore;
using ShopService.Domain.Entities;
using ShopService.Domain.Enums;
using ShopService.Infrastructure.Data;
using ShopService.Infrastructure.Services;
using Xunit;

// Same throwaway PostgreSQL as VoucherUsageTests.
public class VoucherWalletTests : IAsyncLifetime
{
    private readonly string _connection =
        $"Host=127.0.0.1;Port=55432;Username=postgres;Password=test;Database=shop_{Guid.NewGuid():N}";
    private readonly Guid _live = Guid.NewGuid();
    private readonly Guid _me = Guid.NewGuid();
    private readonly Guid _other = Guid.NewGuid();
    private Guid _shop;

    private ShopContext Db() => new(new DbContextOptionsBuilder<ShopContext>().UseNpgsql(_connection).Options);

    public async Task InitializeAsync()
    {
        await using var db = Db();
        // Migrate, not EnsureCreated: the hand-written migration is what production runs.
        await db.Database.MigrateAsync();
        var shop = new Shop("Shop test");
        db.Add(shop);
        await Save(db);
        _shop = shop.Id;
    }

    public async Task DisposeAsync() { await using var db = Db(); await db.Database.EnsureDeletedAsync(); }

    private static async Task Save(ShopContext db)
    {
        // Columns the constructors leave null but the tables require.
        foreach (var entry in db.ChangeTracker.Entries())
            foreach (var p in entry.Properties.Where(p => p.CurrentValue == null && !p.Metadata.IsNullable && p.Metadata.ClrType == typeof(string)))
                p.CurrentValue = "";
        await db.SaveChangesAsync();
    }

    private async Task<Guid> Seed(string code, Guid? target = null, int days = 1)
    {
        await using var db = Db();
        var voucher = new ShopVoucher(_shop, code, "d", VoucherType.FixedAmount, 200_000m, 0m,
            DateTime.UtcNow.AddDays(-2), DateTime.UtcNow.AddDays(days), 5, targetAccountId: target);
        db.Add(voucher);
        await Save(db);
        return voucher.Id;
    }

    private async Task<T> Wallet<T>(Func<VoucherWalletService, Task<T>> call)
    {
        await using var db = Db();
        return await call(new VoucherWalletService(db));
    }

    private async Task<string[]> LiveCodes(Guid? account) =>
        (await Wallet(s => s.ForLiveAsync(_live, account))).Select(v => v.Code).Order().ToArray();

    private async Task<string[]> WalletCodes(Guid account) =>
        (await Wallet(s => s.WalletAsync(account))).Select(v => v.Code).Order().ToArray();

    [Fact]
    public async Task Migrations_match_the_model()
    {
        await using var db = Db();
        Assert.False(db.Database.HasPendingModelChanges());
    }

    [Fact]
    public async Task Launched_voucher_is_listed_for_its_live_only()
    {
        var voucher = await Seed("LIVE200K");
        Assert.Empty(await LiveCodes(_me));

        Assert.Equal(LaunchResult.Ok, await Wallet(s => s.LaunchAsync(voucher, _shop, _live)));

        Assert.Equal(["LIVE200K"], await LiveCodes(null));
        Assert.Empty(await Wallet(s => s.ForLiveAsync(Guid.NewGuid(), _me)));
    }

    [Fact]
    public async Task Another_shop_cannot_launch_the_voucher()
    {
        var voucher = await Seed("LIVE200K");
        Assert.Equal(LaunchResult.NotFound, await Wallet(s => s.LaunchAsync(voucher, Guid.NewGuid(), _live)));
        Assert.Empty(await LiveCodes(_me));
    }

    [Fact]
    public async Task Expired_voucher_cannot_be_launched_or_claimed()
    {
        var voucher = await Seed("OLD", days: -1);
        Assert.Equal(LaunchResult.Expired, await Wallet(s => s.LaunchAsync(voucher, _shop, _live)));
        Assert.Equal(ClaimResult.Unavailable, await Wallet(s => s.ClaimAsync(voucher, _me)));
    }

    [Fact]
    public async Task Private_code_reaches_only_its_account()
    {
        var voucher = await Seed("VIP", target: _me);
        await Wallet(s => s.LaunchAsync(voucher, _shop, _live));

        Assert.Equal(["VIP"], await LiveCodes(_me));
        Assert.Empty(await LiveCodes(_other));
        Assert.Empty(await LiveCodes(null));
        // Launching puts it in the owner's wallet without a claim.
        Assert.Equal(["VIP"], await WalletCodes(_me));
        Assert.Equal(ClaimResult.NotTargeted, await Wallet(s => s.ClaimAsync(voucher, _other)));
        Assert.Empty(await WalletCodes(_other));
    }

    [Fact]
    public async Task Used_voucher_leaves_the_wallet_until_the_order_is_released()
    {
        var voucher = await Seed("SHOP5");
        await Wallet(s => s.ClaimAsync(voucher, _me));

        await using (var db = Db()) Assert.True(await new VoucherUsageService(db).UseAsync(voucher, "op1", _me));
        await using (var db = Db()) Assert.True(await new VoucherUsageService(db).UseAsync(voucher, "op2", _me));
        Assert.Empty(await WalletCodes(_me));

        await using (var db = Db()) await new VoucherUsageService(db).ReleaseAsync("op1");
        // The other order still holds a use.
        Assert.Empty(await WalletCodes(_me));
        await using (var db = Db()) await new VoucherUsageService(db).ReleaseAsync("op2");
        Assert.Equal(["SHOP5"], await WalletCodes(_me));
    }

    [Fact]
    public async Task Only_the_owning_shop_owns_the_voucher()
    {
        var voucher = await Seed("MINE");
        Assert.True(await Wallet(s => s.OwnsAsync(voucher, _shop)));
        Assert.False(await Wallet(s => s.OwnsAsync(voucher, Guid.NewGuid())));
        Assert.False(await Wallet(s => s.OwnsAsync(Guid.NewGuid(), _shop)));
    }

    [Fact]
    public async Task Releasing_one_order_while_another_takes_the_voucher_keeps_it_used()
    {
        var voucher = await Seed("SHOP5");
        await Wallet(s => s.ClaimAsync(voucher, _me));

        for (var round = 0; round < 20; round++)
        {
            await using (var db = Db()) Assert.True(await new VoucherUsageService(db).UseAsync(voucher, $"a{round}", _me));
            await Task.WhenAll(
                Task.Run(async () => { await using var db = Db(); await new VoucherUsageService(db).UseAsync(voucher, $"b{round}", _me); }),
                Task.Run(async () => { await using var db = Db(); await new VoucherUsageService(db).ReleaseAsync($"a{round}"); }));
            Assert.Empty(await WalletCodes(_me));
            await using (var db = Db()) await new VoucherUsageService(db).ReleaseAsync($"b{round}");
        }
        Assert.Equal(["SHOP5"], await WalletCodes(_me));
    }

    [Fact]
    public async Task Claiming_twice_keeps_one_wallet_entry()
    {
        var voucher = await Seed("SHOP5");
        var results = await Task.WhenAll(Enumerable.Range(0, 4).Select(_ => Wallet(s => s.ClaimAsync(voucher, _me))));

        Assert.All(results, r => Assert.Equal(ClaimResult.Ok, r));
        Assert.Equal(["SHOP5"], await WalletCodes(_me));
        Assert.Equal(ClaimResult.NotFound, await Wallet(s => s.ClaimAsync(Guid.NewGuid(), _me)));
    }
}
