using OrderService.Application.DTOs;
using OrderService.Domain.Entities;

namespace OrderService.Application.Services
{
    public record LiveProduct(Guid Id, Guid ProductId, Guid? VariantId, decimal Price, int Stock, int Version);

    public record LiveSale(Guid LivestreamId, Guid ShopId, bool IsLive, IReadOnlyList<LiveProduct> Products);

    public record VoucherRule(Guid Id, string Code, Guid ShopId, bool IsPercentage, decimal Value, decimal? MaxValue,
        decimal MinOrderAmount, DateTime StartDate, DateTime EndDate, int Remaining, bool IsActive,
        Guid? LivestreamId = null, Guid? TargetAccountId = null);

    public record ShopPricing(decimal SimulatedShippingFee, VoucherRule? Voucher);

    public record ParcelAddress(string Name, string Phone, string Street, string Ward, string District, string Province, string PostalCode);

    /// <summary>What checkout needs from the livestream, shop and account services.</summary>
    public interface ILiveSalesGateway
    {
        Task<LiveSale?> GetSaleAsync(Guid livestreamId);
        Task<ShopPricing> GetShopPricingAsync(Guid shopId, string? voucherCode, string? operationId);
        /// <summary>Null when the stock is held, otherwise the error code.</summary>
        Task<string?> ReserveAsync(Guid liveProductId, string operationId, int quantity, int expectedVersion);
        Task ReleaseAsync(string operationId);
        Task<bool> UseVoucherAsync(Guid voucherId, string operationId, Guid accountId);
        /// <summary>The account's default shipping address, or the given address if the account owns it.</summary>
        Task<ParcelAddress?> GetDeliveryAddressAsync(Guid accountId, Guid? addressId);
        Task<ParcelAddress?> GetShopAddressAsync(Guid shopId);
    }

    public interface ILiveOrderStore
    {
        /// <summary>Includes Draft and Failed orders.</summary>
        Task<Orders?> FindByOperationIdAsync(string operationId);
        /// <summary>False when another order already has this operation id.</summary>
        Task<bool> TryInsertDraftAsync(Orders order);
        Task SaveAsync(Orders order);
    }

    public class LiveCheckoutException : Exception
    {
        public LiveCheckoutException(string code, int status = 409, LiveQuoteResult? quote = null) : base(code)
        {
            Code = code;
            Status = status;
            Quote = quote;
        }

        public string Code { get; }
        public int Status { get; }
        public LiveQuoteResult? Quote { get; }
        /// <summary>Why a voucher was refused (the contract's data.reason).</summary>
        public string? Reason => Code == "VOUCHER_INVALID"
            ? Quote?.Reasons.FirstOrDefault()?.Split(':').Last()
            : null;

        // Codes and statuses are the ones in docs/contract/agent-api-examples.json.
        public static int StatusFor(string code) => code switch
        {
            "VOUCHER_INVALID" or "INVALID_ITEMS" => 400,
            "NOT_FOUND" => 404,
            "IDEMPOTENCY_KEY_REUSED" => 422,
            _ => 409
        };
    }
}
