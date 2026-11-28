using OrderService.Domain.Entities;
using OrderService.Domain.Enums;

namespace OrderService.Application.Services
{
    public static class CancelPermission
    {
        /// <summary>Once the parcel has left, stock and voucher are no longer the shop's to take back.</summary>
        public static bool StatusAllows(OrderStatus status) =>
            status is OrderStatus.Waiting or OrderStatus.Pending or OrderStatus.Processing;

        /// <summary>The buyer, the shop's own seller, or an admin.</summary>
        public static bool Allows(Orders order, Guid userId, string? shopId, bool isSeller, bool isAdmin) =>
            isAdmin
            || order.AccountId == userId
            || (isSeller && Guid.TryParse(shopId, out var shop) && shop == order.ShopId);
    }
}
