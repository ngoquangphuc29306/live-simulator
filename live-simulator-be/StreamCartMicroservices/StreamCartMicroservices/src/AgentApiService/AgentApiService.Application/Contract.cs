using System.ComponentModel.DataAnnotations;
using System.Text.Json;
using System.Text.Json.Serialization;
using Microsoft.AspNetCore.Http;
using Microsoft.AspNetCore.Mvc;

namespace AgentApiService.Application;

public sealed record ApiError(string Code, string Message);
public sealed record Envelope(bool Success, object? Data, ApiError? Error)
{
    public static Envelope Ok(object data) => new(true, data, null);
    public static Envelope Fail(string code, string message, object? data = null) => new(false, data, new(code, message));
}

public sealed class ApiException(int status, string code, string message, object? data = null) : Exception(message)
{
    public int Status { get; } = status;
    public Envelope Body { get; } = Envelope.Fail(code, message, data);
    public static ApiException NotFound() => new(404, "NOT_FOUND", "Resource not found");
    public static ApiException InvalidRequest() => new(400, "INVALID_REQUEST", "Invalid request");
    public static ApiException Unavailable() => new(502, "DOWNSTREAM_UNAVAILABLE", "Platform service unavailable");
}

public static class WireJson
{
    public static JsonSerializerOptions Options { get; } = new(JsonSerializerDefaults.Web)
    {
        Converters = { new UtcDateTimeConverter() }
    };

    public static ContentResult Result(Envelope body, int status) => new()
    {
        Content = JsonSerializer.Serialize(body, Options),
        ContentType = "application/json; charset=utf-8",
        StatusCode = status
    };

    public static Task Write(HttpResponse response, Envelope body, CancellationToken ct = default)
    {
        response.ContentType = "application/json; charset=utf-8";
        return response.WriteAsync(JsonSerializer.Serialize(body, Options), ct);
    }
}

public sealed class UtcDateTimeConverter : JsonConverter<DateTime>
{
    public override DateTime Read(ref Utf8JsonReader reader, Type type, JsonSerializerOptions options) =>
        AsUtc(reader.GetDateTime());

    public override void Write(Utf8JsonWriter writer, DateTime value, JsonSerializerOptions options) =>
        writer.WriteStringValue(AsUtc(value));

    private static DateTime AsUtc(DateTime date) => date.Kind == DateTimeKind.Unspecified
        ? DateTime.SpecifyKind(date, DateTimeKind.Utc)
        : date.ToUniversalTime();
}

public sealed record Limits(long MaxOrderTotalVnd, int MaxOrdersPerDay, string[] AllowedPaymentMethods,
    int MaxCommentsPerLivePerMinute);
public sealed record GrantContext(Guid GrantId, string AppId, Guid AccountId, string[] Scopes, Limits Limits);
public sealed record AuthorizeRequest(string AppId, string[] Scopes, Limits Limits, string State);
public sealed record ExchangeRequest(string Code, string ClientSecret);
public sealed record LinkRequest(string Url);
public sealed record Live(
    Guid LiveId, Guid ShopId, string ShopName, Guid? HostId, string? HostName,
    string Title, string Status, DateTime? ScheduledStartTime, DateTime? StartedAt, DateTime? EndedAt,
    string? ThumbnailUrl, string[] Tags);
public sealed record Creator(
    Guid CreatorId, string Kind, string Name, Guid ShopId, string ShopName,
    string? AvatarUrl, decimal? Rating, int ActiveLiveCount, int UpcomingLiveCount, string[] Tags);
public sealed record ShopSummary(Guid ShopId, string ShopName, string? LogoUrl, decimal? RatingAverage);
public sealed record CategorySummary(string CategoryId, string Name, string Slug, string? ParentCategoryId);
public sealed record CartItem(Guid LiveProductId, Guid ProductId, Guid? VariantId, string Name, string? Category,
    IReadOnlyDictionary<string, JsonElement> Attributes, long Price, long OriginalPrice, int Stock, bool IsPinned,
    long Version);
public sealed record ProductDetails(Guid LiveProductId, string Name, string? Category,
    IReadOnlyDictionary<string, JsonElement> Attributes, string? Description, string[] ImageUrls);
public sealed record ProductInfo(string Name, string? Category, IReadOnlyDictionary<string, JsonElement> Attributes,
    string? Description, string[] ImageUrls);
public sealed record LiveProduct(Guid LiveProductId, Guid ProductId, Guid? VariantId, string? Name,
    long Price, long OriginalPrice, int Stock, bool IsPinned, long Version);
public sealed record Voucher(Guid VoucherId, string Code, string Type, long Value, long? MaxValue, long MinOrderAmount,
    DateTime StartsAt, DateTime EndsAt, int Remaining, Guid? LivestreamId, Guid? TargetAccountId, bool? InWallet);
public sealed record Snapshot(string Cursor, Live Live, CartItem[] Items, Voucher[] Vouchers);
public sealed record CommentRequest(string Text);
public sealed record Comment(Guid CommentId, DateTime SentAt, string DisplayName);
public sealed record MediaToken(string Url, string Token, string Identity, string HostIdentity, DateTime ExpiresAt);
public sealed record CartEntry(Guid CartItemId, Guid LiveProductId, int Quantity);
public sealed record CartAddition(bool Added, Guid CartItemId, int Quantity);
public sealed record OrderItem(Guid LiveProductId, [Range(1, int.MaxValue)] int Quantity);
public sealed record QuoteRequest([Required, MinLength(1)] OrderItem[] Items, string? VoucherCode);
public sealed record QuoteLine(Guid LiveProductId, long UnitPrice, int Quantity, int Stock, long Version);
public sealed record Quote(long Subtotal, long Discount, long ShippingFee, long Total, string? VoucherApplied,
    string[] Reasons, DateTime ExpiresAt, QuoteLine[] Lines);
public sealed record PlaceOrderRequest([Required, MaxLength(256)] string OperationId,
    [Required, MinLength(1)] OrderItem[] Items, string? VoucherCode, string PaymentMethod, long ExpectedTotal,
    [MaxLength(128)] string? PaymentTransactionId = null);
public sealed record CancelRequest([MaxLength(500)] string? Reason);
public sealed record Order(Guid OrderId, string OrderCode, string OperationId, string Status, long Total, DateTime CreatedAt,
    string PaymentMethod = "COD", string PaymentStatus = "Pending", string? PaymentTransactionId = null);
public sealed record CheckoutReceipt(Guid OrderId, string Status, long Total, Order? Order = null);
public sealed record DefaultAddress(bool HasDefault, string? Province, string? District);
