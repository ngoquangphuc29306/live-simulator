using System.Reflection;
using Microsoft.AspNetCore.Authorization;
using ShopService.Api.Controllers;
using Xunit;

public class ShopMemberAccessTests
{
    // These set any account's ShopId without checking the target, and no web page calls them.
    [Theory]
    [InlineData("AddShopMember")]
    [InlineData("RemoveShopMember")]
    public void Changing_members_is_not_open_to_sellers(string action) =>
        Assert.Equal("ITAdmin", typeof(ShopController).GetMethod(action)!.GetCustomAttribute<AuthorizeAttribute>()?.Roles);
}
