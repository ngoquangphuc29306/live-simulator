using System.Reflection;
using AccountService.Api.Controllers;
using AccountService.Application.Commands;
using AccountService.Application.Interfaces;
using AccountService.Application.Services;
using AccountService.Domain.Enums;
using Microsoft.AspNetCore.Authorization;
using Moq;
using Xunit;

public class AccountAccessTests
{
    private static readonly Guid Caller = Guid.NewGuid();
    private static readonly Guid Other = Guid.NewGuid();

    private static UpdateAccountCommand Everything(Guid target) => new()
    {
        Id = target, Fullname = "A", Role = RoleType.ITAdmin, ShopId = Guid.NewGuid(),
        IsActive = false, IsVerified = true, CompleteRate = 0.5m
    };

    private static IAccountManagementService Manages(bool manages)
    {
        var mock = new Mock<IAccountManagementService>();
        mock.Setup(s => s.CanManageAccountStatusAsync(Caller, Other)).ReturnsAsync(manages);
        return mock.Object;
    }

    [Fact]
    public async Task Editing_yourself_changes_profile_fields_only()
    {
        var command = Everything(Caller);
        Assert.True(await AccountUpdateAccess.RestrictAsync(Manages(false), command, Caller, isItAdmin: false));
        Assert.Equal("A", command.Fullname);
        Assert.Null(command.Role);
        Assert.Null(command.ShopId);
        Assert.Null(command.IsActive);
        Assert.Null(command.IsVerified);
        Assert.Null(command.CompleteRate);
    }

    [Fact]
    public async Task Editing_a_stranger_is_refused()
        => Assert.False(await AccountUpdateAccess.RestrictAsync(Manages(false), Everything(Other), Caller, isItAdmin: false));

    [Fact]
    public async Task A_seller_edits_their_moderator_including_active_but_not_role_or_shop()
    {
        var command = Everything(Other);
        Assert.True(await AccountUpdateAccess.RestrictAsync(Manages(true), command, Caller, isItAdmin: false));
        Assert.False(command.IsActive);
        Assert.Null(command.Role);
        Assert.Null(command.ShopId);
    }

    [Fact]
    public async Task It_admin_keeps_every_field()
    {
        var command = Everything(Other);
        Assert.True(await AccountUpdateAccess.RestrictAsync(Manages(false), command, Caller, isItAdmin: true));
        Assert.Equal(RoleType.ITAdmin, command.Role);
        Assert.NotNull(command.ShopId);
    }

    // Anyone able to set ShopId would pass every shop ownership check on the platform.
    [Fact]
    public void Assigning_a_shop_accepts_the_internal_service_token_only()
    {
        var method = typeof(AccountController).GetMethod("UpdateAccountShopInfo")!;
        Assert.Equal("Internal", method.GetCustomAttribute<AuthorizeAttribute>()?.Policy);
        Assert.Null(method.GetCustomAttribute<AllowAnonymousAttribute>());
    }
}
