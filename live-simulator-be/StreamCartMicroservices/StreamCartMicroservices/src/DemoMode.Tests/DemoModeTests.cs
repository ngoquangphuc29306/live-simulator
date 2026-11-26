using AccountService.Application.Commands;
using AccountService.Application.Handlers;
using AccountService.Domain.Entities;
using AccountService.Domain.Enums;
using AccountService.Infrastructure.Interfaces;
using LivestreamService.Application.Commands;
using LivestreamService.Application.Handlers;
using LivestreamService.Application.Interfaces;
using MassTransit;
using MediatR;
using Microsoft.Extensions.Logging.Abstractions;
using Moq;
using Shared.Common;
using Shared.Common.Models;
using Shared.Common.Services.Email;
using ShopService.Application.Commands;
using ShopService.Application.DTOs.Address;
using Xunit;
using Shops = ShopService.Application;

namespace DemoModeTests;

// One class on purpose: the tests change a process-wide environment variable, so they must not run in parallel.
public class DemoModeTests : IDisposable
{
    private static void SetDemo(string? value) => Environment.SetEnvironmentVariable("DEMO_MODE", value);

    public void Dispose() => SetDemo(null);

    [Theory]
    [InlineData("true", true)]
    [InlineData("false", false)]
    [InlineData("", false)]
    [InlineData(null, false)]
    public void IsOn_only_for_true(string? value, bool expected)
    {
        SetDemo(value);
        Assert.Equal(expected, DemoMode.IsOn);
    }

    [Theory]
    [InlineData("true", true, 0)]
    [InlineData(null, false, 1)]
    public async Task New_account_is_verified_without_an_email_only_in_demo_mode(string? demo, bool verified, int otpSent)
    {
        SetDemo(demo);
        var mediator = new Mock<IMediator>();
        var handler = new CreateAccountCommandHandler(
            Mock.Of<IAccountRepository>(), mediator.Object, Mock.Of<IEmailService>());

        var account = await handler.Handle(new CreateAccountCommand
        {
            Username = "judge", Password = "Passw0rd!", Email = "judge@example.test", PhoneNumber = "0900000000",
            Fullname = "Judge", AvatarURL = "", Role = RoleType.Customer, IsActive = true
        }, default);

        Assert.Equal(verified, account.IsVerified);
        mediator.Verify(m => m.Send(It.IsAny<GenerateOTPCommand>(), It.IsAny<CancellationToken>()), Times.Exactly(otpSent));
    }

    [Theory]
    [InlineData("true", "Approved")]
    [InlineData(null, "Pending")]
    public async Task New_shop_is_approved_only_in_demo_mode(string? demo, string status)
    {
        SetDemo(demo);
        var shops = new Mock<Shops.Interfaces.IShopRepository>();
        shops.Setup(r => r.IsNameUniqueAsync(It.IsAny<string>(), It.IsAny<Guid?>())).ReturnsAsync(true);
        var addresses = new Mock<Shops.Interfaces.IAddressServiceClient>();
        addresses.Setup(a => a.CreateAddressAsync(It.IsAny<CreateAddressDto>(), It.IsAny<string>()))
            .ReturnsAsync(new ApiResponse<AddressDto> { Success = true });
        var handler = new Shops.Handlers.CreateShopCommandHandler(
            shops.Object, Mock.Of<IPublishEndpoint>(), Mock.Of<Shops.Interfaces.IAccountServiceClient>(),
            addresses.Object, Mock.Of<Shops.Interfaces.IWalletRepository>());

        var shop = await handler.Handle(new CreateShopCommand
        {
            ShopName = "Bep Nha Lan", Description = "", AccountId = Guid.NewGuid(), CreatedBy = "judge"
        }, default);

        Assert.Equal(status, shop.ApprovalStatus);
    }

    [Theory]
    [InlineData("true", true)]
    [InlineData(null, false)]
    public async Task New_livestream_content_is_approved_only_in_demo_mode(string? demo, bool approved)
    {
        SetDemo(demo);
        var shopId = Guid.NewGuid();
        var shopClient = new Mock<IShopServiceClient> { DefaultValue = DefaultValue.Mock };
        var accounts = new Mock<IAccountServiceClient>();
        accounts.Setup(a => a.GetAccountByIdAsync(It.IsAny<Guid>()))
            .ReturnsAsync(() => new LivestreamService.Application.Interfaces.AccountDTO { ShopId = shopId });
        shopClient.Setup(s => s.GetShopByIdAsync(shopId))
            .ReturnsAsync(() => new LivestreamService.Application.DTOs.ShopDTO { Id = shopId });
        var livekit = new Mock<ILivekitService>();
        livekit.Setup(l => l.CreateRoomAsync(It.IsAny<string>())).ReturnsAsync("room-1");
        var handler = new CreateLivestreamCommandHandler(
            Mock.Of<ILivestreamRepository>(), Mock.Of<ILivestreamProductRepository>(), livekit.Object,
            shopClient.Object, accounts.Object, Mock.Of<IProductServiceClient>(),
            NullLogger<CreateLivestreamCommandHandler>.Instance);

        var live = await handler.Handle(new CreateLivestreamCommand
        {
            Title = "Live thu", Description = "", ShopId = shopId, SellerId = Guid.NewGuid(),
            LivestreamHostId = Guid.NewGuid(), ScheduledStartTime = DateTime.UtcNow, ThumbnailUrl = "", Tags = ""
        }, default);

        Assert.Equal(approved, live.ApprovalStatusContent);
    }

    [Fact]
    public async Task A_brand_new_shop_can_go_live_in_demo_mode()
    {
        SetDemo("true");
        var service = new LivestreamService.Application.Services.LivestreamMembershipService(
            Mock.Of<IShopServiceClient>(), NullLogger<LivestreamService.Application.Services.LivestreamMembershipService>.Instance);

        var result = await service.ValidateRemainingLivestreamTimeAsync(Guid.NewGuid());

        Assert.True(result.IsValid);
        Assert.True(result.RemainingMinutes > 0);
    }

    [Fact]
    public async Task Without_demo_mode_a_shop_without_membership_still_cannot_go_live()
    {
        SetDemo(null);
        var service = new LivestreamService.Application.Services.LivestreamMembershipService(
            Mock.Of<IShopServiceClient>(), NullLogger<LivestreamService.Application.Services.LivestreamMembershipService>.Instance);

        var result = await service.ValidateRemainingLivestreamTimeAsync(Guid.NewGuid());

        Assert.False(result.IsValid);
    }
}
