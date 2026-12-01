using AutoMapper;
using MassTransit;
using MediatR;
using Microsoft.Extensions.Logging.Abstractions;
using Moq;
using OrderService.Application.DTOs.OrderDTOs;
using OrderService.Application.DTOs.WalletDTOs;
using OrderService.Application.Interfaces;
using OrderService.Application.Interfaces.IRepositories;
using OrderService.Application.Interfaces.IServices;
using OrderService.Domain.Entities;
using OrderService.Domain.Enums;
using OrderService.Infrastructure.Services;
using Shared.Common.Services.User;
using Xunit;

// A Completed order can never change again, so it may only become Completed once the shop is paid.
public class CompletePaymentTests
{
    [Fact]
    public async Task A_failed_payment_leaves_the_order_open_for_another_try()
    {
        var order = (Orders)Activator.CreateInstance(typeof(Orders), nonPublic: true)!;
        typeof(Orders).GetProperty(nameof(Orders.OrderStatus))!.SetValue(order, OrderStatus.Delivered);
        var orders = new Mock<IOrderRepository>();
        orders.Setup(r => r.GetByIdAsync(It.IsAny<string>())).ReturnsAsync(order);
        var items = new Mock<IOrderItemRepository>();
        items.Setup(r => r.GetByOrderIdAsync(It.IsAny<Guid>())).ReturnsAsync(new List<OrderItem>());
        var wallet = new Mock<IWalletServiceClient>();
        wallet.Setup(w => w.ProcessShopPaymentAsync(It.IsAny<ShopPaymentRequest>())).ThrowsAsync(new HttpRequestException("down"));

        var service = new OrderManagementService(Mock.Of<IMediator>(), orders.Object,
            NullLogger<OrderManagementService>.Instance, Mock.Of<IAccountServiceClient>(), Mock.Of<IShopServiceClient>(),
            Mock.Of<ICurrentUserService>(), Mock.Of<IMapper>(), wallet.Object, Mock.Of<IProductServiceClient>(),
            Mock.Of<IDeliveryClient>(), Mock.Of<IPublishEndpoint>(), items.Object);

        await Assert.ThrowsAnyAsync<Exception>(() => service.UpdateOrderStatus(
            new UpdateOrderStatusDto { OrderId = order.Id, NewStatus = OrderStatus.Completed, ModifiedBy = "shop" }));

        orders.Verify(r => r.ReplaceAsync(It.IsAny<string>(), It.IsAny<Orders>()), Times.Never);
    }
}
