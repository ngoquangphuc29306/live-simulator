using System.Text;
using AgentApiService.Application;
using AgentApiService.Application.Idempotency;
using Microsoft.AspNetCore.Mvc;

namespace AgentApiService.Api.Controllers;

public sealed class LivesController(ILivestreamInternalClient livestream, LiveReader reader,
    IAccountInternalClient accounts, IShopInternalClient shops, IProductInternalClient products, CommentLimiter limiter) : AgentController
{
    private static readonly HashSet<string> ValidStatuses = new(StringComparer.OrdinalIgnoreCase) { "live", "scheduled", "ended" };

    [RequireScope("live.read")]
    [HttpGet("lives")]
    public async Task<IActionResult> ListLives(
        [FromQuery] string? status = "live,scheduled",
        [FromQuery] Guid? shopId = null,
        [FromQuery] Guid? hostId = null,
        [FromQuery] string? q = null,
        [FromQuery] int limit = 20,
        CancellationToken ct = default)
    {
        var requested = string.IsNullOrWhiteSpace(status)
            ? new HashSet<string>(new[] { "live", "scheduled" }, StringComparer.OrdinalIgnoreCase)
            : status.Split(',', StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries)
                .Select(s => s.ToLowerInvariant()).ToHashSet(StringComparer.OrdinalIgnoreCase);
        if (requested.Count == 0 || requested.Any(s => !ValidStatuses.Contains(s)))
            throw ApiException.InvalidRequest();

        List<Live> all = [];
        if (shopId is { } sid)
        {
            all.AddRange(await livestream.GetShopLives(Grant.AccountId, sid, ct));
        }
        else
        {
            var tasks = new List<Task<Live[]>>();
            if (requested.Contains("live"))
                tasks.Add(livestream.GetActiveLives(Grant.AccountId, ct));
            if (requested.Contains("scheduled"))
                tasks.Add(livestream.GetUpcomingLives(Grant.AccountId, ct));
            if (tasks.Count > 0)
            {
                var batches = await Task.WhenAll(tasks);
                foreach (var batch in batches)
                    all.AddRange(batch);
            }
        }

        var term = q?.Trim();
        var filtered = all
            .DistinctBy(l => l.LiveId)
            .Where(l => requested.Contains(l.Status))
            .Where(l => hostId is null || l.HostId == hostId)
            .Where(l => string.IsNullOrEmpty(term) || Matches(l, term))
            .OrderBy(l => l.Status switch { "live" => 0, "scheduled" => 1, _ => 2 })
            .ThenByDescending(l => l.Status == "live" ? l.StartedAt ?? DateTime.MinValue : DateTime.MinValue)
            .ThenBy(l => l.Status == "scheduled" ? l.ScheduledStartTime ?? DateTime.MaxValue : DateTime.MaxValue)
            .Take(Math.Clamp(limit, 1, 50))
            .ToArray();

        return Result(new { lives = filtered });
    }

    [RequireScope("live.read")]
    [HttpGet("creators")]
    public async Task<IActionResult> ListCreators(
        [FromQuery] string? q = null,
        [FromQuery] int limit = 20,
        CancellationToken ct = default)
    {
        var activeTask = livestream.GetActiveLives(Grant.AccountId, ct);
        var upcomingTask = livestream.GetUpcomingLives(Grant.AccountId, ct);
        var shopsTask = shops.ListShops(Grant.AccountId, null, 50, ct);
        await Task.WhenAll(activeTask, upcomingTask, shopsTask);

        var lives = (await activeTask).Concat(await upcomingTask).DistinctBy(l => l.LiveId).ToArray();
        var shopMap = (await shopsTask).ToDictionary(s => s.ShopId);
        var creators = new List<Creator>();

        foreach (var group in lives.Where(l => l.HostId is not null).GroupBy(l => (HostId: l.HostId!.Value, l.ShopId)))
        {
            var first = group.First();
            shopMap.TryGetValue(group.Key.ShopId, out var shop);
            var tags = group.SelectMany(l => l.Tags).Distinct(StringComparer.OrdinalIgnoreCase).ToArray();
            creators.Add(new(
                group.Key.HostId, "host", first.HostName ?? first.ShopName,
                group.Key.ShopId, first.ShopName, shop?.LogoUrl, shop?.RatingAverage,
                group.Count(l => l.Status == "live"), group.Count(l => l.Status == "scheduled"), tags));
        }

        var shopsWithHost = creators.Select(c => c.ShopId).ToHashSet();
        foreach (var shop in shopMap.Values)
        {
            if (shopsWithHost.Contains(shop.ShopId))
                continue;
            var shopLives = lives.Where(l => l.ShopId == shop.ShopId).ToArray();
            var tags = shopLives.SelectMany(l => l.Tags).Distinct(StringComparer.OrdinalIgnoreCase).ToArray();
            creators.Add(new(
                shop.ShopId, "shop", shop.ShopName,
                shop.ShopId, shop.ShopName, shop.LogoUrl, shop.RatingAverage,
                shopLives.Count(l => l.Status == "live"), shopLives.Count(l => l.Status == "scheduled"), tags));
        }

        var term = q?.Trim();
        var filtered = creators
            .Where(c => string.IsNullOrEmpty(term) || Matches(c, term))
            .OrderByDescending(c => c.ActiveLiveCount)
            .ThenByDescending(c => c.UpcomingLiveCount)
            .ThenByDescending(c => c.Rating ?? 0m)
            .ThenBy(c => c.Name, StringComparer.OrdinalIgnoreCase)
            .Take(Math.Clamp(limit, 1, 50))
            .ToArray();

        return Result(new { creators = filtered });
    }

    [RequireScope("live.read")]
    [HttpGet("categories")]
    public async Task<IActionResult> ListCategories(
        [FromQuery] string? q = null,
        [FromQuery] int limit = 100,
        CancellationToken ct = default)
    {
        var all = await products.ListCategories(Grant.AccountId, ct);
        var term = q?.Trim();
        var filtered = all
            .Where(c => string.IsNullOrEmpty(term) ||
                        c.Name.Contains(term, StringComparison.OrdinalIgnoreCase) ||
                        c.Slug.Contains(term, StringComparison.OrdinalIgnoreCase))
            .OrderBy(c => c.Name, StringComparer.OrdinalIgnoreCase)
            .Take(Math.Clamp(limit, 1, 200))
            .ToArray();
        return Result(new { categories = filtered });
    }

    private static bool Matches(Live l, string term) =>
        l.Title.Contains(term, StringComparison.OrdinalIgnoreCase) ||
        l.ShopName.Contains(term, StringComparison.OrdinalIgnoreCase) ||
        (l.HostName?.Contains(term, StringComparison.OrdinalIgnoreCase) ?? false) ||
        l.Tags.Any(t => t.Contains(term, StringComparison.OrdinalIgnoreCase));

    private static bool Matches(Creator c, string term) =>
        c.Name.Contains(term, StringComparison.OrdinalIgnoreCase) ||
        c.ShopName.Contains(term, StringComparison.OrdinalIgnoreCase) ||
        c.Tags.Any(t => t.Contains(term, StringComparison.OrdinalIgnoreCase));

    [RequireScope("live.read")]
    [HttpGet("lives/{liveId:guid}")]
    public async Task<IActionResult> Live(Guid liveId, CancellationToken ct) =>
        Result(await livestream.GetLive(Grant.AccountId, liveId, ct));

    [RequireScope("live.read")]
    [HttpGet("lives/{liveId:guid}/cart")]
    public async Task<IActionResult> Cart(Guid liveId, CancellationToken ct) =>
        Result(new { items = await reader.Items(Grant.AccountId, liveId, ct) });

    [RequireScope("live.read")]
    [HttpGet("lives/{liveId:guid}/products/{liveProductId:guid}")]
    public async Task<IActionResult> Product(Guid liveId, Guid liveProductId, CancellationToken ct) =>
        Result(await reader.Details(Grant.AccountId, liveId, liveProductId, ct));

    [RequireScope("live.read")]
    [HttpGet("lives/{liveId:guid}/vouchers")]
    public async Task<IActionResult> Vouchers(Guid liveId, CancellationToken ct)
    {
        var live = await livestream.GetLive(Grant.AccountId, liveId, ct);
        return Result(new { vouchers = await reader.Vouchers(Grant.AccountId, live, ct) });
    }

    [RequireScope("live.comment"), Idempotent]
    [HttpPost("lives/{liveId:guid}/comments")]
    public async Task<IActionResult> Comment(Guid liveId, CommentRequest request, CancellationToken ct)
    {
        if (string.IsNullOrWhiteSpace(request.Text))
            throw ApiException.InvalidRequest();
        limiter.Reserve(Grant, liveId);
        var name = $"\U0001F916 {await accounts.DisplayName(Grant.AccountId, ct)} (Agent)";
        var text = string.Concat(request.Text.EnumerateRunes().Take(300).Select(r => r.ToString()));
        var comment = await livestream.Comment(Grant.AccountId, liveId, text, name, ct);
        return Result(comment with { DisplayName = name });
    }
}
