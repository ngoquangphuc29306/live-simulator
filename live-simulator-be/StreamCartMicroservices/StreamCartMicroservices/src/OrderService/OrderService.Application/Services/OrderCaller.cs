using OrderService.Application.DTOs.OrderDTOs;
using OrderService.Domain.Enums;

namespace OrderService.Application.Services
{
    /// <summary>Who is asking, reduced to what decides access to an order.</summary>
    public sealed record OrderCaller(Guid Id, Guid? ShopId, bool IsAdmin)
    {
        public static OrderCaller From(Guid id, string? shopClaim, bool isShopStaff, bool isAdmin) =>
            new(id, isShopStaff && Guid.TryParse(shopClaim, out var shop) ? shop : null, isAdmin);

        public bool CanManageShop(Guid shopId) => IsAdmin || ShopId == shopId;

        public bool CanRead(Guid buyerId, Guid shopId) => Id == buyerId || CanManageShop(shopId);

        // A buyer closes their own order: "received" or "cancel". Every other step is the shop's.
        public bool MaySetStatus(OrderStatus status, Guid buyerId, Guid shopId) =>
            CanManageShop(shopId)
            || (Id == buyerId && status is OrderStatus.Completed or OrderStatus.Cancelled);

        public void Narrow(OrderSearchParamsDto search)
        {
            if (IsAdmin || search.AccountId == Id) return;
            if (ShopId is { } shop) search.ShopId = shop;
            else search.AccountId = Id;
        }
    }
}
