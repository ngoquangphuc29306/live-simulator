using System.Text.Json;
using AgentApiService.Application;

namespace AgentApiService.Infrastructure.Clients;

public sealed class ProductInternalClient(HttpClient http, InternalJwt jwt) : PlatformHttp(http, jwt), IProductInternalClient
{
    public async Task<ProductInfo> GetProductInfo(Guid account, Guid product, Guid? variant, CancellationToken ct)
    {
        var data = await Get(account, $"/api/products/{product}/detail", ct);
        var attributes = new Dictionary<string, JsonElement>();
        var fields = data.Field("attributes");
        if (fields.ValueKind == JsonValueKind.Object)
        {
            foreach (var field in fields.EnumerateObject())
                if (field.Value.ValueKind is JsonValueKind.String or JsonValueKind.Number)
                    attributes[field.Name] = field.Value;
        }
        else if (fields.ValueKind == JsonValueKind.Array)
        {
            foreach (var field in fields.EnumerateArray())
            {
                var values = field.Field("valueImagePairs");
                if (field.Field("attributeName").Text() is { } key && values.ValueKind == JsonValueKind.Array &&
                    values.GetArrayLength() == 1 && values[0].Field("value") is { ValueKind: JsonValueKind.String } value)
                    attributes[key] = value;
            }
        }

        var images = data.Either("imageUrls", "primaryImage").ValueKind == JsonValueKind.Array
            ? data.Either("imageUrls", "primaryImage").As<string[]>() : [];
        var variants = data.Field("variants");
        if (variant is not null && variants.ValueKind == JsonValueKind.Array)
        {
            foreach (var selected in variants.EnumerateArray().Where(v => v.Field("variantId").OptionalGuid() == variant))
            {
                var values = selected.Field("attributeValues");
                if (values.ValueKind == JsonValueKind.Object)
                    foreach (var field in values.EnumerateObject())
                        if (field.Value.ValueKind is JsonValueKind.String or JsonValueKind.Number)
                            attributes[field.Name] = field.Value;
                if (selected.Field("variantImage").Field("url").Text() is { Length: > 0 } url)
                    images = images.Prepend(url).Distinct().ToArray();
            }
        }
        return new(data.Either("name", "productName").As<string>(), data.Either("category", "categoryName").Text(),
            attributes, data.Field("description").Text(), images);
    }

    public async Task<CategorySummary[]> ListCategories(Guid account, CancellationToken ct)
    {
        JsonElement data;
        try
        {
            data = await Get(account, "/api/categorys?PageIndex=1&PageSize=100&IsDeleted=false", ct);
        }
        catch (ApiException ex) when (ex.Status == 404)
        {
            return [];
        }

        var listEl = data.ValueKind == JsonValueKind.Array
            ? data
            : data.Either("categories", "items");
        if (listEl.ValueKind != JsonValueKind.Array)
            return [];

        var results = new List<CategorySummary>();
        var seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);

        void Collect(JsonElement node, string? parentId)
        {
            if (node.ValueKind != JsonValueKind.Object) return;
            if (node.Field("isDeleted").ValueKind == JsonValueKind.True) return;
            var id = node.Either("categoryId", "id").Text() ?? "";
            var name = (node.Either("categoryName", "name").Text() ?? "").Trim();
            var slug = (node.Field("slug").Text() ?? "").Trim();
            if (!string.IsNullOrEmpty(name))
            {
                var key = !string.IsNullOrEmpty(id) ? id : (!string.IsNullOrEmpty(slug) ? slug : name);
                if (seen.Add(key))
                    results.Add(new CategorySummary(id, name, string.IsNullOrEmpty(slug) ? name : slug, parentId));
            }
            var subs = node.Field("subCategories");
            if (subs.ValueKind == JsonValueKind.Array)
                foreach (var child in subs.EnumerateArray())
                    Collect(child, string.IsNullOrEmpty(id) ? parentId : id);
        }

        foreach (var item in listEl.EnumerateArray())
            Collect(item, null);

        return results.ToArray();
    }
}

public sealed class ShopInternalClient(HttpClient http, InternalJwt jwt, TimeProvider clock) :
    PlatformHttp(http, jwt), IShopInternalClient
{
    public async Task EnsureShopExists(Guid account, Guid shop, CancellationToken ct) =>
        await Get(account, $"/api/shops/{shop}", ct);

    public async Task<ShopSummary[]> ListShops(Guid account, string? search, int limit, CancellationToken ct)
    {
        var size = Math.Clamp(limit, 1, 50);
        var query = $"/api/shops?pageNumber=1&pageSize={size}&status=Active";
        if (!string.IsNullOrWhiteSpace(search))
            query += $"&searchTerm={Uri.EscapeDataString(search.Trim())}";
        var data = await Get(account, query, ct);
        return data.List("items", s =>
        {
            var logo = s.Either("logoUrl", "logoURL").Text();
            if (string.IsNullOrWhiteSpace(logo)) logo = null;
            decimal? rating = s.Field("ratingAverage").ValueKind == JsonValueKind.Number
                ? s.Field("ratingAverage").GetDecimal() : null;
            return new ShopSummary(s.Field("id").As<Guid>(), s.Field("shopName").Text() ?? "", logo, rating);
        });
    }

    public async Task<Voucher[]> LiveVouchers(Guid account, Guid shop, Guid live, CancellationToken ct)
    {
        var shopVouchers = Get(account, $"/api/vouchers/shop/{shop}", ct);
        var liveVouchers = Get(account, $"/api/vouchers/livestream/{live}", ct);
        var wallet = Wallet(account, ct);
        await Task.WhenAll(shopVouchers, liveVouchers, wallet);
        var inWallet = (await wallet).Select(v => v.VoucherId).ToHashSet();
        var now = clock.GetUtcNow().UtcDateTime;
        return ReadVouchers(await liveVouchers).Concat(ReadVouchers(await shopVouchers))
            .Where(v => v.StartsAt <= now && v.EndsAt > now && v.Remaining > 0)
            .Where(v => v.TargetAccountId is null || v.TargetAccountId == account)
            .Where(v => v.LivestreamId is null || v.LivestreamId == live)
            .DistinctBy(v => v.VoucherId)
            .Select(v => v with { InWallet = inWallet.Contains(v.VoucherId) }).ToArray();
    }

    public async Task<Voucher[]> Wallet(Guid account, CancellationToken ct) =>
        ReadVouchers(await Get(account, "/api/vouchers/wallet", ct))
        .Where(v => v.TargetAccountId is null || v.TargetAccountId == account)
        .Select(v => v with { InWallet = true }).ToArray();

    public async Task Claim(Guid account, Guid voucher, CancellationToken ct) =>
        await Send(account, HttpMethod.Post, $"/api/vouchers/{voucher}/claim", null, ct);

    private static Voucher[] ReadVouchers(JsonElement data) => data.List("vouchers", v => v)
        .Where(v => v.Field("isActive").ValueKind != JsonValueKind.False)
        .Select(ReadVoucher).ToArray();

    private static Voucher ReadVoucher(JsonElement v)
    {
        var target = v.Field("targetAccountId");
        // Do not infer that a voucher is public when the downstream omits its visibility field.
        if (target.ValueKind == JsonValueKind.Undefined)
            throw ApiException.Unavailable();
        var type = v.Field("type").Text() ?? v.Field("type").As<int>() switch
        {
            1 => "Percentage",
            2 => "FixedAmount",
            _ => throw ApiException.Unavailable()
        };
        if (type is not ("Percentage" or "FixedAmount"))
            throw ApiException.Unavailable();
        return new(v.Either("voucherId", "id").As<Guid>(), v.Field("code").As<string>(), type,
            v.Field("value").Vnd(), v.Field("maxValue").ValueKind == JsonValueKind.Number ? v.Field("maxValue").Vnd() : null,
            v.Field("minOrderAmount").Vnd(), v.Either("startsAt", "startDate").As<DateTime>(),
            v.Either("endsAt", "endDate").As<DateTime>(), v.Either("remaining", "remainingQuantity").As<int>(),
            v.Field("livestreamId").OptionalGuid(), target.OptionalGuid(), null);
    }
}

public sealed class AccountInternalClient(HttpClient http, InternalJwt jwt) : PlatformHttp(http, jwt), IAccountInternalClient
{
    public async Task<string> DisplayName(Guid account, CancellationToken ct)
    {
        var data = await Get(account, $"/api/accounts/{account}", ct);
        var name = data.Field("displayName").Text() ?? data.Field("fullname").Text();
        return string.IsNullOrWhiteSpace(name) ? data.Field("username").As<string>() : name;
    }

    public async Task<DefaultAddress> Address(Guid account, CancellationToken ct)
    {
        try
        {
            var address = await Get(account, "/api/addresses/default-shipping", ct);
            return new(true, address.Either("province", "city").Text(), address.Field("district").Text());
        }
        catch (ApiException ex) when (ex.Status == 404) { return new(false, null, null); }
    }
}
