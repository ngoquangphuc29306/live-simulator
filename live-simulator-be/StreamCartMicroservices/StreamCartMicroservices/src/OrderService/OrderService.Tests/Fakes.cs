using OrderService.Application.Services;
using OrderService.Domain.Entities;
using OrderService.Domain.Enums;

// In-memory stand-ins for the livestream, shop and account services and for the order table.
public class FakeSales : ILiveSalesGateway
{
    public static readonly Guid Live = Guid.NewGuid();
    public static readonly Guid Shop = Guid.NewGuid();
    public static readonly Guid Fryer = Guid.NewGuid();

    public readonly Guid ProductId = Guid.NewGuid();
    public bool IsLive = true;
    public bool Removed;
    public decimal Price = 1_590_000m;
    public int Stock = 5;
    public decimal ShippingFee = 20_000m;
    public VoucherRule? Voucher;
    public bool HasAddress = true;
    public string? ReserveError;
    public bool VoucherAvailable = true;
    public Exception? ReserveThrows;
    public Action? OnReserve;
    public readonly List<string> Reserved = new();
    public readonly List<string> Released = new();
    public readonly List<string> VoucherUses = new();

    public Task<LiveSale?> GetSaleAsync(Guid livestreamId) => Task.FromResult<LiveSale?>(
        livestreamId == Live
            ? new LiveSale(Live, Shop, IsLive, Removed ? Array.Empty<LiveProduct>() : new[] { new LiveProduct(Fryer, ProductId, null, Price, Stock, 4) })
            : null);

    public Task<ShopPricing> GetShopPricingAsync(Guid shopId, string? voucherCode, string? operationId) =>
        Task.FromResult(new ShopPricing(ShippingFee, voucherCode != null && Voucher?.Code == voucherCode ? Voucher : null));

    public Task<string?> ReserveAsync(Guid liveProductId, string operationId, int quantity, int expectedVersion)
    {
        if (ReserveThrows != null) throw ReserveThrows;
        OnReserve?.Invoke();
        if (ReserveError == null) Reserved.Add(operationId);
        return Task.FromResult(ReserveError);
    }

    public Exception? ReleaseThrows;
    public string? BrokenOperation;
    public Task ReleaseAsync(string operationId)
    {
        if (ReleaseThrows != null) throw ReleaseThrows;
        if (operationId == BrokenOperation) throw new HttpRequestException("always");
        Released.Add(operationId);
        return Task.CompletedTask;
    }

    public Task<bool> UseVoucherAsync(Guid voucherId, string operationId, Guid accountId)
    {
        if (VoucherAvailable) VoucherUses.Add(operationId);
        return Task.FromResult(VoucherAvailable);
    }

    public Task<ParcelAddress?> GetDeliveryAddressAsync(Guid accountId, Guid? addressId) =>
        Task.FromResult(HasAddress ? new ParcelAddress("An", "0900000000", "1 Test", "W", "D", "HCM", "70000") : null);

    public Task<ParcelAddress?> GetShopAddressAsync(Guid shopId) =>
        Task.FromResult<ParcelAddress?>(new ParcelAddress("Shop", "0911111111", "2 Test", "W", "D", "HCM", "70000"));

    public static VoucherRule Fixed200k(string code = "LIVE200K") => new(Guid.NewGuid(), code, Shop, false, 200_000m, null, 1_000_000m,
        DateTime.UtcNow.AddDays(-1), DateTime.UtcNow.AddDays(1), 20, true);
}

public class FakeOrders : ILiveOrderStore
{
    public readonly Dictionary<string, Orders> ByOperation = new();

    public Task<Orders?> FindByOperationIdAsync(string operationId) =>
        Task.FromResult(ByOperation.GetValueOrDefault(operationId));

    public Task<bool> TryInsertDraftAsync(Orders order) => Task.FromResult(ByOperation.TryAdd(order.OperationId!, order));

    public Task SaveAsync(Orders order) => Task.CompletedTask;

    public int Placed => ByOperation.Values.Count(o => o.OrderStatus is not (OrderStatus.Draft or OrderStatus.Failed));
}
