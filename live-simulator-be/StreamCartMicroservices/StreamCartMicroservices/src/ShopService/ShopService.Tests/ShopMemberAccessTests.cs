using System.Reflection;
using Moq;
using ShopService.Application.Interfaces;
using ShopService.Application.Services;
using ShopService.Application.DTOs.Account;
using ShopService.Domain.Entities;
using Microsoft.AspNetCore.Authorization;
using ShopService.Api.Controllers;
using Xunit;

public class ShopMemberAccessTests
{
    [Theory]
    [InlineData(true, true, true, "Owner,Manager", true)]
    [InlineData(false, true, true, "Owner", false)]
    [InlineData(true, false, true, "Owner", false)]
    [InlineData(true, true, false, "Owner", false)]
    [InlineData(true, true, true, "Manager", false)]
    public async Task Permission_requires_active_membership_and_the_requested_shop_role(
        bool isCreator, bool sameShop, bool active, string roles, bool expected)
    {
        var id = Guid.NewGuid();
        var shop = new Shop("Test shop");
        shop.SetCreator((isCreator ? id : Guid.NewGuid()).ToString());
        var shops = new Mock<IShopRepository>();
        shops.Setup(s => s.GetByIdAsync(shop.Id.ToString())).ReturnsAsync(shop);
        var accounts = new Mock<IAccountServiceClient>();
        accounts.Setup(a => a.GetAccountByAccountIdAsync(id)).ReturnsAsync(new AccountDetailDTO
        { Id = id, ShopId = (sameShop ? shop.Id : Guid.NewGuid()).ToString(), IsActive = active });
        var service = new ShopManagementService(shops.Object, accounts.Object, null!, null!, null!, null!);
        Assert.Equal(expected, await service.HasShopPermissionAsync(shop.Id, id, roles));
    }

    // These set any account's ShopId without checking the target, and no web page calls them.
    [Theory]
    [InlineData("AddShopMember")]
    [InlineData("RemoveShopMember")]
    public void Changing_members_is_not_open_to_sellers(string action) =>
        Assert.Equal("ITAdmin", typeof(ShopController).GetMethod(action)!.GetCustomAttribute<AuthorizeAttribute>()?.Roles);
}
