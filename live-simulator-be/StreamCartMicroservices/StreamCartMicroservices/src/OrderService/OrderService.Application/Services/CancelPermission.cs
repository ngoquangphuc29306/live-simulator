using OrderService.Domain.Entities;

namespace OrderService.Application.Services
{
    public static class CancelPermission
    {
        /// <summary>The buyer, the shop's own seller, or an admin.</summary>
        public static bool Allows(Orders order, Guid userId, string? shopId, bool isSeller, bool isAdmin) =>
            isAdmin
            || order.AccountId == userId
            || (isSeller && Guid.TryParse(shopId, out var shop) && shop == order.ShopId);
    }
}
