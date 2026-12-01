using Microsoft.EntityFrameworkCore;
using Microsoft.Extensions.Logging.Abstractions;
using Moq;
using ShopService.Application.DTOs.Wallet;
using ShopService.Application.Interfaces;
using ShopService.Application.Services;
using ShopService.Domain.Entities;
using ShopService.Infrastructure.Data;
using ShopService.Infrastructure.Repositories;
using Xunit;

// Asking to pay the same order again, even at the same moment, must not pay twice.
// Needs the throwaway PostgreSQL, like VoucherUsageTests.
public class ShopPaymentOnceTests : IAsyncLifetime
{
    private static readonly string Connection =
        $"Host=127.0.0.1;Port=55432;Username=postgres;Password=test;Database=pay_{Guid.NewGuid():N}";
    private static readonly Shop Seller = new("Shop test");

    private static ShopContext Db() => new(new DbContextOptionsBuilder<ShopContext>().UseNpgsql(Connection).Options);

    public async Task InitializeAsync() { await using var db = Db(); await db.Database.EnsureCreatedAsync(); }
    public async Task DisposeAsync() { await using var db = Db(); await db.Database.EnsureDeletedAsync(); }

    private static async Task<bool> Pay(string orderId)
    {
        var shops = new Mock<IShopRepository>();
        shops.Setup(s => s.GetByIdAsync(Seller.Id.ToString()))
            .ReturnsAsync(new Shop("Shop test"));
        await using var db = Db();
        var service = new WalletService(new WalletRepository(db, NullLogger<WalletRepository>.Instance), shops.Object,
            new WalletTransactionRepository(db), NullLogger<WalletService>.Instance);
        return await service.ProcessShopPaymentAsync(new ShopPaymentDTO { ShopId = Seller.Id, OrderId = orderId, Amount = 100 });
    }

    [Fact]
    public async Task One_order_is_paid_once()
    {
        await using (var db = Db())
        {
            db.Add(Seller);
            var wallet = new Wallet { ShopId = Seller.Id, OwnerType = "Shop", BankName = "VCB", BankAccountNumber = "1" };
            wallet.SetCreator("test");
            db.Wallets.Add(wallet);
            await db.SaveChangesAsync();
        }

        await Task.WhenAll(Enumerable.Range(0, 5).Select(_ => Pay("order-1")));
        Assert.True(await Pay("order-1"));
        await Pay("order-2");

        await using var check = Db();
        Assert.Equal(200, (await check.Wallets.SingleAsync()).Balance);
        Assert.Equal(2, await check.WalletTransactions.CountAsync());
    }
}
