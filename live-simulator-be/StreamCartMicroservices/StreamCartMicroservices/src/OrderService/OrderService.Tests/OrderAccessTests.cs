using System.Reflection;
using Microsoft.AspNetCore.Authorization;
using OrderService.Api.Controllers;
using OrderService.Application.DTOs.OrderDTOs;
using OrderService.Application.Services;
using OrderService.Domain.Enums;
using Xunit;

public class OrderAccessTests
{
    private static readonly Guid Buyer = Guid.NewGuid();
    private static readonly Guid Shop = Guid.NewGuid();

    private static OrderCaller Customer(Guid id) => OrderCaller.From(id, "", isShopStaff: false, isAdmin: false);
    private static OrderCaller Staff(Guid shop) => OrderCaller.From(Guid.NewGuid(), shop.ToString(), isShopStaff: true, isAdmin: false);
    private static readonly OrderCaller Admin = OrderCaller.From(Guid.NewGuid(), "", isShopStaff: false, isAdmin: true);

    [Fact]
    public void An_order_is_read_by_its_buyer_its_shop_or_an_admin()
    {
        Assert.True(Customer(Buyer).CanRead(Buyer, Shop));
        Assert.True(Staff(Shop).CanRead(Buyer, Shop));
        Assert.True(Admin.CanRead(Buyer, Shop));
        Assert.False(Customer(Guid.NewGuid()).CanRead(Buyer, Shop));
        Assert.False(Staff(Guid.NewGuid()).CanRead(Buyer, Shop));
        // A shop claim without a shop role is not enough.
        Assert.False(OrderCaller.From(Guid.NewGuid(), Shop.ToString(), false, false).CanRead(Buyer, Shop));
    }

    [Theory]
    [InlineData(OrderStatus.Completed, true)]
    [InlineData(OrderStatus.Cancelled, true)]
    [InlineData(OrderStatus.Processing, false)]
    [InlineData(OrderStatus.Delivered, false)]
    public void A_buyer_may_only_complete_or_cancel(OrderStatus status, bool allowed) =>
        Assert.Equal(allowed, Customer(Buyer).MaySetStatus(status, Buyer, Shop));

    [Fact]
    public void The_shop_moves_its_own_orders_and_nobody_else_does()
    {
        Assert.True(Staff(Shop).MaySetStatus(OrderStatus.Processing, Buyer, Shop));
        Assert.False(Staff(Guid.NewGuid()).MaySetStatus(OrderStatus.Processing, Buyer, Shop));
        Assert.False(Customer(Guid.NewGuid()).MaySetStatus(OrderStatus.Completed, Buyer, Shop));
    }

    [Fact]
    public void Search_is_narrowed_to_what_the_caller_owns()
    {
        var other = Guid.NewGuid();

        var customer = new OrderSearchParamsDto { AccountId = other, ShopId = Shop };
        Customer(Buyer).Narrow(customer);
        Assert.Equal(Buyer, customer.AccountId);

        var staff = new OrderSearchParamsDto { ShopId = other };
        Staff(Shop).Narrow(staff);
        Assert.Equal(Shop, staff.ShopId);

        var own = new OrderSearchParamsDto { AccountId = Buyer };
        Customer(Buyer).Narrow(own);
        Assert.Null(own.ShopId);

        var admin = new OrderSearchParamsDto { ShopId = other };
        Admin.Narrow(admin);
        Assert.Equal(other, admin.ShopId);
        Assert.Null(admin.AccountId);
    }

    [Fact]
    public void Every_order_endpoint_requires_login_and_payment_status_is_admin_only()
    {
        Assert.NotNull(typeof(OrderController).GetCustomAttribute<AuthorizeAttribute>());
        Assert.Empty(typeof(OrderController).GetMethods().Where(m => m.GetCustomAttribute<AllowAnonymousAttribute>() != null));
        // Cash on delivery only: no payment provider callback is trusted.
        Assert.Equal("Admin,OperationManager",
            typeof(OrderController).GetMethod("UpdatePaymentStatus")!.GetCustomAttribute<AuthorizeAttribute>()?.Roles);
    }
}
