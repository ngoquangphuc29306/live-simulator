using System.Text.Json;
using AgentApiService.Application;

namespace AgentApiService.Infrastructure.Clients;

public sealed class LivestreamInternalClient(HttpClient http, InternalJwt jwt) : PlatformHttp(http, jwt), ILivestreamInternalClient
{
    public async Task<Live> GetLive(Guid account, Guid live, CancellationToken ct)
    {
        var data = await Get(account, $"/api/livestreams/{live}", ct);
        var start = data.Either("startedAt", "actualStartTime").OptionalDate();
        var end = data.Either("endedAt", "actualEndTime").OptionalDate();
        var status = data.Field("status").Text() ?? (data.Field("status").As<bool>() ? "live" :
            end is null ? "scheduled" : "ended");
        if (status is not ("live" or "scheduled" or "ended"))
            throw ApiException.Unavailable();
        return new(live, data.Field("shopId").As<Guid>(), data.Field("shopName").Text() ?? "",
            data.Field("title").As<string>(), status, start, end);
    }

    public async Task<LiveProduct[]> GetProducts(Guid account, Guid live, CancellationToken ct) =>
        (await Get(account, $"/api/livestream-products/livestream/{live}", ct))
        .List("items", x => ReadProduct(x, live, requireVersion: true));

    public async Task<LiveProduct> GetProduct(Guid account, Guid live, Guid liveProduct, CancellationToken ct) =>
        ReadProduct(await Get(account, $"/api/livestream-products/{liveProduct}/detail", ct), live, requireVersion: false);

    public async Task<Comment> Comment(Guid account, Guid live, string text, string displayName, CancellationToken ct)
    {
        var data = await Send(account, HttpMethod.Post, "/internal/livestream-chat/agent-message",
            new { livestreamId = live, senderId = account, displayName, text }, ct);
        return new(data.Either("commentId", "messageId").As<Guid>(), data.Either("sentAt", "timestamp").As<DateTime>(),
            displayName);
    }

    public async Task Kick(Guid account, string identity, CancellationToken ct) =>
        await Send(account, HttpMethod.Post, "/internal/livestreams/kick-agent", new { identity }, ct);

    public async Task<MediaToken> Listen(Guid account, Guid live, string identity, CancellationToken ct) =>
        (await Get(account, $"/internal/livestreams/{live}/listen-token?identity={Uri.EscapeDataString(identity)}", ct))
        .As<MediaToken>();

    // shortcut: the planned REST cart wrapper is not in the worktree; verify these paths with P1 before stack acceptance.
    private static string CartPath(Guid live) => $"/internal/livestreams/{live}/cart";

    public async Task<CartEntry[]> GetMyCart(Guid account, Guid live, CancellationToken ct) =>
        (await Get(account, CartPath(live), ct)).List("items", x => x.As<CartEntry>());

    public async Task<CartAddition> AddToCart(Guid account, Guid live, OrderItem item, CancellationToken ct) =>
        (await Send(account, HttpMethod.Post, $"{CartPath(live)}/items", item, ct)).As<CartAddition>();

    public async Task<bool> RemoveFromCart(Guid account, Guid live, Guid item, CancellationToken ct) =>
        (await Send(account, HttpMethod.Delete, $"{CartPath(live)}/items/{item}", null, ct)).Field("removed").As<bool>();

    private static LiveProduct ReadProduct(JsonElement data, Guid live, bool requireVersion)
    {
        if (data.Either("livestreamId", "liveId").As<Guid>() != live)
            throw ApiException.NotFound();
        var version = requireVersion ? data.Field("version").As<long>() : 0;
        // LivestreamService writes "" for no variant. Only here: elsewhere an empty id must not read as "no owner".
        var variantId = data.Field("variantId");
        Guid? variant = variantId.Text() == "" ? null : variantId.OptionalGuid();
        return new(data.Either("liveProductId", "id").As<Guid>(), data.Field("productId").As<Guid>(),
            variant, data.Either("name", "productName").Text(),
            data.Field("price").Vnd(), data.Field("originalPrice").Vnd(), data.Field("stock").As<int>(),
            data.Either("isPinned", "isPin").As<bool>(), version);
    }
}
