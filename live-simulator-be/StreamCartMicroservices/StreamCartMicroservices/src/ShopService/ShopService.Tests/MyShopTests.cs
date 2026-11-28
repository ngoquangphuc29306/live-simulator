using Moq;
using ShopService.Application.DTOs.Account;
using ShopService.Application.Handlers;
using ShopService.Application.Interfaces;
using ShopService.Application.Queries;
using ShopService.Domain.Entities;
using Xunit;

// Accounts live in AccountService's database; the shop of an account has to be asked for, not joined.
public class MyShopTests
{
    [Theory]
    [InlineData(true)]
    [InlineData(false)]
    public async Task The_shop_comes_from_the_account_service(bool hasShop)
    {
        var shop = new Shop("Shop test");
        var account = Guid.NewGuid();
        var accounts = new Mock<IAccountServiceClient>();
        accounts.Setup(a => a.GetAccountByAccountIdAsync(account))
            .ReturnsAsync(new AccountDetailDTO { Id = account, ShopId = hasShop ? shop.Id.ToString() : null });
        var shops = new Mock<IShopRepository>();
        shops.Setup(r => r.GetByIdAsync(shop.Id.ToString())).ReturnsAsync(shop);

        var found = await new GetShopsByOwnerIdQueryHandler(shops.Object, accounts.Object)
            .Handle(new GetShopsByOwnerIdQuery { AccountId = account }, default);

        Assert.Equal(hasShop ? [shop.Id] : [], found.Select(s => s.Id));
    }
}
