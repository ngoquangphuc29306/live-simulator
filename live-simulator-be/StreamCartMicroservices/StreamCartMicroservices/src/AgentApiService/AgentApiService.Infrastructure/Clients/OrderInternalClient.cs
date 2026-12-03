using System.Text.Json;
using AgentApiService.Application;

namespace AgentApiService.Infrastructure.Clients;

public sealed class OrderInternalClient(HttpClient http, InternalJwt jwt) : PlatformHttp(http, jwt), IOrderInternalClient
{
    private static readonly string[] Statuses =
        ["Waiting", "Pending", "Processing", "Shipped", "Delivered", "Cancelled", "Packed", "OnDelivere", "Returning", "Refunded", "Completed"];

    private static readonly string[] PaymentStatuses =
        ["Pending", "Paid", "Failed", "Refunded", "PartiallyRefunded"];

    public async Task<Quote> Quote(Guid account, Guid live, QuoteRequest request, CancellationToken ct) =>
        ReadQuote(await Send(account, HttpMethod.Post, $"/api/orders/livestream/{live}/quote",
            new { items = MapItems(request.Items), request.VoucherCode }, ct));

    public async Task<CheckoutReceipt> Checkout(Guid account, Guid live, PlaceOrderRequest request, CancellationToken ct)
    {
        var data = await Send(account, HttpMethod.Post, $"/internal/orders/livestream/{live}/checkout",
            new { request.OperationId, accountId = account, items = MapItems(request.Items), request.VoucherCode,
                request.PaymentMethod, request.ExpectedTotal, request.PaymentTransactionId }, ct);
        VerifyAccount(data, account);
        var id = data.Either("orderId", "id").As<Guid>();
        var status = ReadStatus(data);
        var total = data.Either("total", "finalAmount").Vnd();
        return new(id, status, total, IsComplete(data) ? ReadOrder(data, request.OperationId) : null);
    }

    public async Task<Order> ByOperation(Guid account, string operation, CancellationToken ct)
    {
        var data = await Get(account, $"/internal/orders/by-operation/{Uri.EscapeDataString(operation)}", ct);
        VerifyAccount(data, account);
        return IsComplete(data) ? ReadOrder(data, operation)
            : await GetOrder(account, data.Either("orderId", "id").As<Guid>(), operation, ct);
    }

    public async Task<Order> GetOrder(Guid account, Guid order, string operation, CancellationToken ct)
    {
        var data = await Get(account, $"/api/orders/{order}", ct);
        VerifyAccount(data, account);
        return ReadOrder(data, operation);
    }

    // OrderService checks the caller owns the order and refuses one already shipped.
    public async Task<string> Cancel(Guid account, Guid order, string reason, CancellationToken ct) =>
        ReadStatus(await Send(account, HttpMethod.Post, $"/api/orders/{order}/cancel", new { cancelReason = reason }, ct));

    private static void VerifyAccount(JsonElement data, Guid account)
    {
        if (data.Field("accountId").OptionalGuid() is { } owner && owner != account)
            throw ApiException.NotFound();
    }

    private static object[] MapItems(OrderItem[] items) =>
        items.Select(i => (object)new { livestreamProductId = i.LiveProductId, i.Quantity }).ToArray();

    internal static Quote ReadQuote(JsonElement data) => new(data.Field("subtotal").Vnd(), data.Field("discount").Vnd(),
        data.Field("shippingFee").Vnd(), data.Field("total").Vnd(), data.Field("voucherApplied").Text(),
        data.Field("reasons").As<string[]>(), data.Field("expiresAt").As<DateTime>(),
        data.Field("lines").List("lines", line =>
            new QuoteLine(line.Either("liveProductId", "livestreamProductId").As<Guid>(), line.Field("unitPrice").Vnd(),
                line.Field("quantity").As<int>(), line.Field("stock").As<int>(), line.Field("version").As<long>())));

    private static Order ReadOrder(JsonElement data, string operation)
    {
        var code = data.Field("orderCode").Text();
        var created = data.Either("createdAt", "orderDate").OptionalDate();
        if (string.IsNullOrWhiteSpace(code) || created is null ||
            (data.Field("operationId").Text() is { } supplied && supplied != operation))
            throw ApiException.Unavailable();
        var paymentMethod = data.Field("paymentMethod").Text() is { Length: > 0 } pm ? pm : "COD";
        var paymentStatus = ReadPaymentStatus(data);
        var paymentTx = data.Field("paymentTransactionId").Text() ?? ExtractPaymentTxId(data.Field("customerNotes").Text());
        return new(data.Either("orderId", "id").As<Guid>(), code, operation, ReadStatus(data),
            data.Either("total", "finalAmount").Vnd(), created.Value, paymentMethod, paymentStatus, paymentTx);
    }

    private static string ReadPaymentStatus(JsonElement data)
    {
        var raw = data.Field("paymentStatus");
        if (raw.Text() is { Length: > 0 } text && PaymentStatuses.Contains(text))
            return text;
        if (raw.TryInt(out var number) && number >= 0 && number < PaymentStatuses.Length)
            return PaymentStatuses[number];
        return "Pending";
    }

    private static string? ExtractPaymentTxId(string? notes)
    {
        if (string.IsNullOrWhiteSpace(notes)) return null;
        const string prefix = "[payment_tx:";
        var start = notes.IndexOf(prefix, StringComparison.Ordinal);
        if (start < 0) return null;
        var valStart = start + prefix.Length;
        var end = notes.IndexOf(']', valStart);
        return end > valStart ? notes[valStart..end].Trim() : null;
    }

    private static bool IsComplete(JsonElement data) => data.Field("orderCode").Text() is { Length: > 0 } &&
        data.Either("createdAt", "orderDate").ValueKind == JsonValueKind.String;

    private static string ReadStatus(JsonElement data)
    {
        var status = data.Either("status", "orderStatus");
        if (status.Text() is { } text && Statuses.Contains(text))
            return text;
        if (status.TryInt(out var number) && number >= 0 && number < Statuses.Length)
            return Statuses[number];
        throw ApiException.Unavailable();
    }
}
