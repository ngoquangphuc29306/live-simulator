using System.Net.Http.Headers;
using System.Net.Http.Json;
using System.Text.Json;
using AgentApiService.Application;
using Microsoft.Extensions.Configuration;
using Microsoft.Extensions.DependencyInjection;

namespace AgentApiService.Infrastructure.Clients;

public static class PlatformRegistration
{
    public static void AddAgentPlatformClients(this IServiceCollection services)
    {
        Add<ILivestreamInternalClient, LivestreamInternalClient>("Livestream", "livestream-service");
        Add<IProductInternalClient, ProductInternalClient>("Product", "product-service");
        Add<IShopInternalClient, ShopInternalClient>("Shop", "shop-service");
        Add<IOrderInternalClient, OrderInternalClient>("Order", "order-service");
        Add<IAccountInternalClient, AccountInternalClient>("Account", "account-service");

        void Add<TContract, TClient>(string name, string host)
            where TContract : class where TClient : class, TContract
        {
            services.AddHttpClient<TContract, TClient>((sp, client) =>
            {
                var config = sp.GetRequiredService<IConfiguration>();
                client.BaseAddress = new Uri(config[$"Platform:{name}"] ?? $"http://{host}");
                client.Timeout = TimeSpan.FromSeconds(10);
            }).ConfigurePrimaryHttpMessageHandler(() => new HttpClientHandler { AllowAutoRedirect = false });
        }
    }
}

public abstract class PlatformHttp(HttpClient http, InternalJwt jwt)
{
    private static readonly Dictionary<string, int> ErrorStatuses = new()
    {
        ["NOT_FOUND"] = 404, ["PRICE_CHANGED"] = 409, ["OUT_OF_STOCK"] = 409,
        ["LIVE_ENDED"] = 409, ["LIVE_NOT_STARTED"] = 409, ["NO_DEFAULT_ADDRESS"] = 409,
        ["VOUCHER_INVALID"] = 400, ["VOUCHER_EXHAUSTED"] = 409, ["IN_PROGRESS"] = 409,
        ["RATE_LIMITED"] = 429, ["ORDER_NOT_CANCELLABLE"] = 409
    };

    protected Task<JsonElement> Get(Guid account, string path, CancellationToken ct) =>
        Send(account, HttpMethod.Get, path, null, ct);

    protected async Task<JsonElement> Send(Guid account, HttpMethod method, string path, object? body, CancellationToken ct)
    {
        try
        {
            using var request = new HttpRequestMessage(method, path);
            request.Headers.Authorization = new AuthenticationHeaderValue("Bearer", jwt.ForAccount(account));
            if (body is not null)
                request.Content = JsonContent.Create(body, options: WireJson.Options);
            using var result = await http.SendAsync(request, ct);
            var json = result.StatusCode == System.Net.HttpStatusCode.NoContent
                ? default : await result.Content.ReadFromJsonAsync<JsonElement>(WireJson.Options, ct);
            var status = (int)result.StatusCode;
            if (result.IsSuccessStatusCode && json.Field("success").ValueKind != JsonValueKind.False)
                return json.Field("data").ValueKind == JsonValueKind.Undefined ? json : json.Field("data");

            var code = json.Field("error").Field("code").Text() ?? json.Field("code").Text();
            if (code is not null && ErrorStatuses.TryGetValue(code, out var expected) && status == expected)
            {
                var data = json.Field("data").ValueKind == JsonValueKind.Object ? json.Field("data") : json;
                var details = code switch
                {
                    "PRICE_CHANGED" => new { quote = OrderInternalClient.ReadQuote(data.Field("quote")) },
                    "VOUCHER_INVALID" when data.Field("reason").Text() is { } reason => (object)new { reason },
                    "RATE_LIMITED" when data.Field("retryAfterSeconds").TryInt(out var seconds) => new { retryAfterSeconds = seconds },
                    _ => null
                };
                throw new ApiException(status, code, code.Replace('_', ' '), details);
            }
            if (status == 404 && json.Field("success").ValueKind == JsonValueKind.False)
                throw ApiException.NotFound();
            throw ApiException.Unavailable();
        }
        catch (Exception ex) when (ex is HttpRequestException or JsonException or NotSupportedException ||
                                   ex is OperationCanceledException && !ct.IsCancellationRequested)
        {
            throw ApiException.Unavailable();
        }
    }
}

internal static class PlatformJson
{
    public static JsonElement Field(this JsonElement json, string name) =>
        json.ValueKind == JsonValueKind.Object && json.TryGetProperty(name, out var value) ? value : default;

    public static JsonElement Either(this JsonElement json, string first, string second) =>
        json.Field(first) is { ValueKind: not JsonValueKind.Undefined } value ? value : json.Field(second);

    public static T As<T>(this JsonElement json)
    {
        if (json.ValueKind is JsonValueKind.Undefined or JsonValueKind.Null)
            throw ApiException.Unavailable();
        try { return json.Deserialize<T>(WireJson.Options) ?? throw ApiException.Unavailable(); }
        catch (JsonException) { throw ApiException.Unavailable(); }
    }

    public static string? Text(this JsonElement json) => json.ValueKind == JsonValueKind.String ? json.GetString() : null;
    public static Guid? OptionalGuid(this JsonElement json) =>
        json.ValueKind is JsonValueKind.Undefined or JsonValueKind.Null ? null : json.As<Guid>();
    public static DateTime? OptionalDate(this JsonElement json) => json.ValueKind == JsonValueKind.String ? json.As<DateTime>() : null;
    public static bool TryInt(this JsonElement json, out int value)
    {
        value = 0;
        return json.ValueKind == JsonValueKind.Number && json.TryGetInt32(out value);
    }

    public static long Vnd(this JsonElement json)
    {
        var amount = json.As<decimal>();
        if (amount != decimal.Truncate(amount) || amount < 0 || amount > long.MaxValue)
            throw ApiException.Unavailable();
        return (long)amount;
    }

    public static T[] List<T>(this JsonElement json, string field, Func<JsonElement, T> map)
    {
        if (json.ValueKind == JsonValueKind.Object)
            json = json.Field(field);
        if (json.ValueKind != JsonValueKind.Array)
            throw ApiException.Unavailable();
        return json.EnumerateArray().Select(map).ToArray();
    }
}
