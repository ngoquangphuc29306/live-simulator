using System.Reflection;
using System.Security.Claims;
using MediatR;
using Microsoft.AspNetCore.Authorization;
using Microsoft.AspNetCore.Http;
using Microsoft.AspNetCore.Mvc;
using Microsoft.AspNetCore.Mvc.Routing;
using Microsoft.Extensions.Logging.Abstractions;
using Moq;
using Shared.Common.Services.User;
using ShopService.Api.Controllers;
using ShopService.Application.Commands.WalletTransaction;
using ShopService.Application.DTOs;
using ShopService.Application.DTOs.Wallet;
using ShopService.Application.DTOs.WalletTransaction;
using ShopService.Application.Interfaces;
using ShopService.Application.Queries.WalletTransaction;
using ShopService.Domain.Entities;
using ShopService.Domain.Enums;
using Xunit;

// Money and another shop's data must not be writable, and bank details not readable, by just anyone.
public class MoneyAndShopAccessTests
{
    private static readonly Guid Shop = Guid.NewGuid();
    private static readonly Guid Owner = Guid.NewGuid();

    private readonly Mock<IShopManagementService> _shops = new();
    private readonly Mock<ICurrentUserService> _user = new();

    private static ControllerContext As(string? role) => new()
    {
        HttpContext = new DefaultHttpContext
        {
            User = role == null
                ? new ClaimsPrincipal(new ClaimsIdentity())
                : new ClaimsPrincipal(new ClaimsIdentity([new Claim(ClaimTypes.Role, role)], "test"))
        }
    };

    private ShopController Controller(Guid account, string? role)
    {
        _user.Setup(u => u.GetUserId()).Returns(account);
        _user.Setup(u => u.GetShopId()).Returns(account == Owner ? Shop.ToString() : Guid.NewGuid().ToString());
        _shops.Setup(s => s.GetShopByIdAsync(Shop)).ReturnsAsync(() => new ShopDto
        {
            Id = Shop, AccountId = Owner, ShopName = "A", BankAccountNumber = "123", BankName = "VCB",
            TaxNumber = "999", BusinessLicenseImageURL = "https://x/license.png"
        });
        return new ShopController(_shops.Object, NullLogger<ShopController>.Instance, _user.Object)
        { ControllerContext = As(role) };
    }

    [Theory]
    [InlineData(false, null)]
    [InlineData(false, "Customer")]
    [InlineData(false, "Seller")]
    public async Task Strangers_get_the_shop_without_its_bank_and_tax_details(bool isOwner, string? role)
    {
        var result = await Controller(isOwner ? Owner : Guid.NewGuid(), role).GetShopById(Shop);
        var shop = Assert.IsType<ShopDto>(Assert.IsType<OkObjectResult>(result.Result).Value);
        Assert.Equal("A", shop.ShopName);
        Assert.Equal(("", "", "", ""), (shop.BankAccountNumber, shop.BankName, shop.TaxNumber, shop.BusinessLicenseImageURL));
    }

    [Theory]
    [InlineData(true, "Seller")]
    [InlineData(false, "OperationManager")]
    public async Task The_owner_and_staff_still_see_them(bool isOwner, string role)
    {
        var result = await Controller(isOwner ? Owner : Guid.NewGuid(), role).GetShopById(Shop);
        var shop = Assert.IsType<ShopDto>(Assert.IsType<OkObjectResult>(result.Result).Value);
        Assert.Equal("123", shop.BankAccountNumber);
    }

    [Fact]
    public async Task Another_seller_cannot_change_the_shop()
    {
        var controller = Controller(Guid.NewGuid(), "Seller");

        Assert.IsType<ForbidResult>((await controller.UpdateShop(Shop, new UpdateShopDto { ShopName = "stolen" })).Result);
        Assert.IsType<ForbidResult>((await controller.UpdateBankingInfo(Shop, new UpdateBankingInfoDto())).Result);
        Assert.IsType<ForbidResult>(await controller.DeleteShop(Shop));
        Assert.IsType<ForbidResult>((await controller.UpdateStatus(Shop, false)).Result);

        Assert.DoesNotContain(_shops.Invocations, i => i.Method.Name != nameof(IShopManagementService.GetShopByIdAsync));
    }

    // A moderator of the shop may come back as ShopDto.AccountId; that must not make them its owner.
    [Fact]
    public async Task A_moderator_listed_as_the_shops_account_is_not_the_owner()
    {
        var controller = Controller(Owner, "Moderator");

        var shop = Assert.IsType<ShopDto>(Assert.IsType<OkObjectResult>((await controller.GetShopById(Shop)).Result).Value);
        Assert.Equal("", shop.BankAccountNumber);
        Assert.IsType<ForbidResult>((await controller.UpdateBankingInfo(Shop, new UpdateBankingInfoDto())).Result);
    }

    private static readonly Guid ShopWalletId = Guid.NewGuid();

    private ShopDto Listed() => new() { Id = Shop, AccountId = Guid.NewGuid(), ShopName = "A", BankAccountNumber = "123" };

    [Fact]
    public async Task Rating_and_product_count_answers_carry_no_bank_details()
    {
        _shops.Setup(s => s.UpdateShopRatingAsync(Shop, It.IsAny<decimal>(), It.IsAny<string>())).ReturnsAsync(Listed());
        _shops.Setup(s => s.SyncProductCountFromProductServiceAsync(Shop)).ReturnsAsync(Listed());

        var rated = await Controller(Guid.NewGuid(), null).UpdateShopRating(Shop, new UpdateShopRatingDto { Rating = 5 });
        var synced = await Controller(Guid.NewGuid(), "Seller").SyncProductCount(Shop);

        var fromRating = Assert.IsType<ShopService.Application.DTOs.ApiResponse<ShopDto>>(Assert.IsType<OkObjectResult>(rated).Value);
        var fromSync = Assert.IsType<ShopDto>(Assert.IsType<OkObjectResult>(synced.Result).Value);
        Assert.Equal("", fromRating.Data!.BankAccountNumber);
        Assert.Equal("", fromSync.BankAccountNumber);
    }

    [Theory]
    [InlineData(true, "Seller", true)]
    [InlineData(false, "Seller", false)]
    [InlineData(false, "Customer", false)]
    [InlineData(false, "OperationManager", true)]
    public async Task A_transaction_is_read_by_its_shop_or_staff(bool ownShop, string role, bool allowed)
    {
        var (controller, mediator) = Wallet(ownShop ? Shop.ToString() : Guid.NewGuid().ToString());
        controller.ControllerContext = As(role);
        mediator.Setup(m => m.Send(It.IsAny<DetailWalletTransactionDTO>(), default))
            .ReturnsAsync(new Shared.Common.Models.ApiResponse<WalletTransaction>
            { Success = true, Data = new WalletTransaction { WalletId = ShopWalletId } });

        var result = await controller.GetWalletTransactionById("t1");

        Assert.Equal(allowed ? typeof(OkObjectResult) : typeof(ForbidResult), result.GetType());
    }

    private static (ShopWalletController Controller, Mock<IMediator> Mediator) Wallet(string? shopClaim)
    {
        var mediator = new Mock<IMediator>();
        var user = new Mock<ICurrentUserService>();
        user.Setup(u => u.GetUserId()).Returns(Owner);
        user.Setup(u => u.GetShopId()).Returns(shopClaim!);
        var wallets = new Mock<IWalletService>();
        wallets.Setup(w => w.GetWalletByShopIdAsync(Shop)).ReturnsAsync(new WalletDTO { Id = ShopWalletId });
        var controller = new ShopWalletController(mediator.Object, user.Object,
            NullLogger<ShopWalletController>.Instance, wallets.Object)
        { ControllerContext = As("Seller") };
        controller.Request.Headers["X-Shop-Id"] = Guid.NewGuid().ToString();
        return (controller, mediator);
    }

    [Theory]
    [InlineData(WalletTransactionType.Deposit)]
    [InlineData(WalletTransactionType.System)]
    public async Task A_seller_can_only_ask_to_withdraw(WalletTransactionType type)
    {
        var (controller, mediator) = Wallet(Shop.ToString());

        var result = await controller.CreateWalletTransaction(new CreateWalletTransactionDTO { Type = type, Amount = 1_000_000 });

        Assert.IsType<BadRequestObjectResult>(result);
        Assert.Empty(mediator.Invocations);
    }

    [Fact]
    public async Task A_withdrawal_is_pending_and_for_the_sellers_own_shop()
    {
        var (controller, mediator) = Wallet(Shop.ToString());
        CreateWalletTraansactionCommand? sent = null;
        mediator.Setup(m => m.Send(It.IsAny<CreateWalletTraansactionCommand>(), default))
            .Callback<object, CancellationToken>((c, _) => sent = (CreateWalletTraansactionCommand)c);

        await controller.CreateWalletTransaction(new CreateWalletTransactionDTO
        {
            Type = WalletTransactionType.Withdraw, Amount = 100_000, Status = WalletTransactionStatus.Success,
            TransactionId = "fake"
        });

        Assert.NotNull(sent);
        Assert.Equal(Shop.ToString(), sent!.ShopId);
        Assert.Equal(WalletTransactionStatus.Pending, sent.CreateWalletTransactionDTO.Status);
        Assert.Null(sent.CreateWalletTransactionDTO.TransactionId);
    }

    [Theory]
    [InlineData(typeof(ShopWalletController), "UpdateWalletTransaction", "Admin,OperationManager,ITAdmin")]
    [InlineData(typeof(ShopWalletController), "UpdateWalletBalance", "Admin,OperationManager,ITAdmin")]
    [InlineData(typeof(ShopWalletController), "CreateWalletTransaction", "Seller")]
    public void Writing_money_needs_the_right_role(Type controller, string action, string roles) =>
        Assert.Equal(roles, controller.GetMethod(action)!.GetCustomAttribute<AuthorizeAttribute>()?.Roles);

    [Theory]
    [InlineData(typeof(ShopWalletController), "FilterWalletTransaction")]
    [InlineData(typeof(ShopWalletController), "GetWalletTransactionById")]
    [InlineData(typeof(WalletController), "GetWallet")]
    [InlineData(typeof(WalletController), "GetWalletByShopId")]
    [InlineData(typeof(WalletController), "UpdateShopWalletBankingInfo")]
    public void Wallet_data_needs_a_login(Type controller, string action) =>
        Assert.NotNull(controller.GetMethod(action)!.GetCustomAttribute<AuthorizeAttribute>());

    // Only OrderService credits a shop, over the container network; the gateway never routes /internal.
    [Fact]
    public void Paying_a_shop_is_only_reachable_inside_the_server() =>
        Assert.Equal("~/internal/wallets/shop-payment",
            typeof(WalletController).GetMethod("ProcessShopPayment")!.GetCustomAttribute<HttpMethodAttribute>()?.Template);

    [Fact]
    public async Task Another_seller_cannot_read_or_change_a_shops_wallet()
    {
        var wallets = new Mock<IWalletService>();
        var user = new Mock<ICurrentUserService>();
        user.Setup(u => u.GetShopId()).Returns(Guid.NewGuid().ToString());
        var controller = new WalletController(wallets.Object, NullLogger<WalletController>.Instance, user.Object)
        { ControllerContext = As("Seller") };

        Assert.IsType<ForbidResult>((await controller.GetWalletByShopId(Shop)).Result);
        Assert.IsType<ForbidResult>((await controller.UpdateShopWalletBankingInfo(Shop, new UpdateWalletDTO())).Result);
        Assert.Empty(wallets.Invocations);
    }
}
