using System.Collections.Concurrent;
using System.Text.Json;
using AgentApiService.Application;
using Microsoft.EntityFrameworkCore;
using Microsoft.Extensions.DependencyInjection;
using Microsoft.Extensions.Hosting;
using Microsoft.Extensions.Logging;

namespace AgentApiService.Infrastructure.Events;

public sealed class LivePoller(IServiceScopeFactory scopes, LiveEventLog log, GrantChannels channels,
    TimeProvider clock, ILogger<LivePoller> logger) : BackgroundService
{
    private readonly ConcurrentDictionary<Guid, LiveState> lives = new();

    public async Task<Snapshot> Snapshot(Guid live, GrantContext grant, CancellationToken ct)
    {
        var state = lives.GetOrAdd(live, _ => new());
        await state.Gate.WaitAsync(ct);
        try
        {
            await using var scope = scopes.CreateAsyncScope();
            var sample = await Read(scope.ServiceProvider, grant.AccountId, live, ct);
            PublicChanges(state, sample, live);
            if (channels.ActiveGrants(live).Any(g => g.GrantId == grant.GrantId))
                PrivateVoucherChanges(state, grant, live, sample.Vouchers);
            return new(log.Cursor(live), sample.Live, sample.Items, sample.Vouchers);
        }
        finally { state.Gate.Release(); }
    }

    public async Task<(LiveEvent[] Replay, GrantChannels.Subscription Stream)> Subscribe(Guid live, GrantContext grant,
        string cursor, CancellationToken ct)
    {
        if (!lives.TryGetValue(live, out var state))
            throw new ApiException(410, "CURSOR_EXPIRED", "Take a snapshot before opening the event stream");
        await state.Gate.WaitAsync(ct);
        try
        {
            if (state.Public is null)
                throw new ApiException(410, "CURSOR_EXPIRED", "Take a snapshot before opening the event stream");
            var replay = log.Since(live, cursor);
            var active = channels.ActiveGrants(live);
            Prune(state, active);
            if (!active.Any(g => g.GrantId == grant.GrantId))
            {
                await using var scope = scopes.CreateAsyncScope();
                var services = scope.ServiceProvider;
                var current = await services.GetRequiredService<LiveReader>()
                    .Vouchers(grant.AccountId, state.Public.Live, ct);
                state.PrivateVouchers[grant.GrantId] = Targeted(current);
                await PollOrders(services, state, grant, live, ct);
            }
            return (replay, channels.Subscribe(live, grant));
        }
        finally { state.Gate.Release(); }
    }

    public async Task PollOnce(Guid live, CancellationToken ct)
    {
        if (!lives.TryGetValue(live, out var state))
            return;
        await state.Gate.WaitAsync(ct);
        try
        {
            var active = channels.ActiveGrants(live);
            Prune(state, active);
            if (active.Length == 0)
                return;

            await using var scope = scopes.CreateAsyncScope();
            var services = scope.ServiceProvider;
            var sample = await Read(services, active[0].AccountId, live, ct);
            PublicChanges(state, sample, live);
            var reader = services.GetRequiredService<LiveReader>();
            foreach (var grant in active)
            {
                try
                {
                    var vouchers = grant.AccountId == active[0].AccountId
                        ? sample.Vouchers : await reader.Vouchers(grant.AccountId, sample.Live, ct);
                    PrivateVoucherChanges(state, grant, live, vouchers);
                    await PollOrders(services, state, grant, live, ct);
                }
                catch (ApiException error)
                {
                    logger.LogWarning("Private poll failed for grant {GrantId}: {Code}", grant.GrantId, error.Body.Error?.Code);
                }
            }
        }
        finally { state.Gate.Release(); }
    }

    protected override async Task ExecuteAsync(CancellationToken stoppingToken)
    {
        using var interval = new PeriodicTimer(TimeSpan.FromSeconds(1.5));
        var sweepAt = DateTime.MinValue;
        while (await interval.WaitForNextTickAsync(stoppingToken))
        {
            await Task.WhenAll(channels.ActiveLives().Select(live => Tick(live, stoppingToken)));
            var now = clock.GetUtcNow().UtcDateTime;
            if (now < sweepAt)
                continue;
            sweepAt = now.AddHours(1);
            try
            {
                await using var scope = scopes.CreateAsyncScope();
                var db = scope.ServiceProvider.GetRequiredService<AgentApiContext>();
                await db.IdempotencyKeys.Where(k => k.CreatedAt <= now.AddHours(-24)).ExecuteDeleteAsync(stoppingToken);
                await db.ConnectCodes.Where(c => c.ExpiresAt <= now).ExecuteDeleteAsync(stoppingToken);
            }
            catch (Exception error) when (!stoppingToken.IsCancellationRequested)
            {
                logger.LogWarning("Agent API cleanup failed ({ErrorType})", error.GetType().Name);
            }
        }
    }

    private async Task Tick(Guid live, CancellationToken ct)
    {
        try { await PollOnce(live, ct); }
        catch (Exception error) when (!ct.IsCancellationRequested)
        {
            logger.LogWarning("Live poll failed for {LiveId} ({ErrorType})", live, error.GetType().Name);
        }
    }

    private static async Task<LiveSample> Read(IServiceProvider services, Guid account, Guid liveId, CancellationToken ct)
    {
        var reader = services.GetRequiredService<LiveReader>();
        var live = await services.GetRequiredService<ILivestreamInternalClient>().GetLive(account, liveId, ct);
        var items = reader.Items(account, liveId, ct);
        var vouchers = reader.Vouchers(account, live, ct);
        await Task.WhenAll(items, vouchers);
        return new(live, await items, await vouchers);
    }

    private void PublicChanges(LiveState state, LiveSample sample, Guid live)
    {
        var current = sample with
        {
            Vouchers = sample.Vouchers.Where(v => v.TargetAccountId is null)
                .Select(v => v with { InWallet = null }).ToArray()
        };
        if (state.Public is { } previous)
        {
            void Emit(string type, object payload, long? version = null) =>
                channels.PublishLive(log.Append(live, type, payload, version));
            if (previous.Live.Status != current.Live.Status)
            {
                if (current.Live.Status == "live")
                    Emit("LIVE_STARTED", new { current.Live.StartedAt });
                if (current.Live.Status == "ended")
                    Emit("LIVE_ENDED", new { current.Live.EndedAt });
            }
            var oldItems = previous.Items.ToDictionary(i => i.LiveProductId);
            foreach (var item in current.Items)
            {
                if (!oldItems.Remove(item.LiveProductId, out var old))
                    Emit("LIVE_PRODUCT_ADDED", new { item }, item.Version);
                else
                {
                    var changed = Changed(old, item);
                    if (changed.Count > 0)
                        Emit("LIVE_PRODUCT_CHANGED", new { changed, item }, item.Version);
                }
            }
            foreach (var item in oldItems.Values)
                Emit("LIVE_PRODUCT_REMOVED", new { item.LiveProductId });

            var oldVouchers = previous.Vouchers.Select(v => v.VoucherId).ToHashSet();
            foreach (var voucher in current.Vouchers)
                if (!oldVouchers.Remove(voucher.VoucherId))
                    Emit("LIVE_VOUCHER_STARTED", new { voucher });
            foreach (var voucher in previous.Vouchers.Where(v => oldVouchers.Contains(v.VoucherId)))
                Emit("LIVE_VOUCHER_ENDED", new { voucher.VoucherId, voucher.Code });
        }
        state.Public = current;
    }

    private void PrivateVoucherChanges(LiveState state, GrantContext grant, Guid live, Voucher[] vouchers)
    {
        var current = Targeted(vouchers);
        if (state.PrivateVouchers.TryGetValue(grant.GrantId, out var previous))
        {
            foreach (var voucher in current)
                if (!previous.Any(v => v.VoucherId == voucher.VoucherId))
                    Private(grant, live, "LIVE_VOUCHER_STARTED", new { voucher });
            foreach (var voucher in previous)
                if (!current.Any(v => v.VoucherId == voucher.VoucherId))
                    Private(grant, live, "LIVE_VOUCHER_ENDED", new { voucher.VoucherId, voucher.Code, voucher });
        }
        state.PrivateVouchers[grant.GrantId] = current;
    }

    private async Task PollOrders(IServiceProvider services, LiveState state, GrantContext grant, Guid live, CancellationToken ct)
    {
        if (!grant.Scopes.Contains("order"))
            return;
        var db = services.GetRequiredService<AgentApiContext>();
        var stored = await db.Orders.AsNoTracking()
            .Where(o => o.GrantId == grant.GrantId && o.LiveId == live && o.OrderId != null)
            .Select(o => new { Id = o.OrderId!.Value, o.OperationId }).ToArrayAsync(ct);
        var orders = services.GetRequiredService<IOrderInternalClient>();
        if (!state.OrderStatuses.TryGetValue(grant.GrantId, out var seen))
            state.OrderStatuses[grant.GrantId] = seen = new();

        foreach (var entry in stored)
        {
            try
            {
                var order = await orders.GetOrder(grant.AccountId, entry.Id, entry.OperationId, ct);
                if (order.OrderId != entry.Id || order.OperationId != entry.OperationId)
                    throw ApiException.Unavailable();
                if (seen.TryGetValue(entry.Id, out var oldStatus) && oldStatus != order.Status)
                    Private(grant, live, "ORDER_STATUS_CHANGED", new
                    {
                        order.OrderId, order.OperationId, oldStatus, newStatus = order.Status
                    });
                seen[entry.Id] = order.Status;
            }
            catch (ApiException error)
            {
                logger.LogWarning("Order status poll failed for {OrderId}: {Code}", entry.Id, error.Body.Error?.Code);
            }
        }
    }

    private void Private(GrantContext grant, Guid live, string type, object payload) =>
        channels.PublishGrant(grant.GrantId, LiveEvent.Private(live, type, clock.GetUtcNow().UtcDateTime, payload));

    private static Voucher[] Targeted(Voucher[] values) => values.Where(v => v.TargetAccountId != null).ToArray();

    private static void Prune(LiveState state, GrantContext[] active)
    {
        var grants = active.Select(g => g.GrantId).ToHashSet();
        foreach (var id in state.PrivateVouchers.Keys.Where(id => !grants.Contains(id)).ToArray())
            state.PrivateVouchers.Remove(id);
        foreach (var id in state.OrderStatuses.Keys.Where(id => !grants.Contains(id)).ToArray())
            state.OrderStatuses.Remove(id);
    }

    private static List<string> Changed(CartItem old, CartItem item)
    {
        var fields = new List<string>();
        if (old.ProductId != item.ProductId) fields.Add("productId");
        if (old.VariantId != item.VariantId) fields.Add("variantId");
        if (old.Name != item.Name) fields.Add("name");
        if (old.Category != item.Category) fields.Add("category");
        if (old.Attributes.Count != item.Attributes.Count ||
            old.Attributes.Any(p => !item.Attributes.TryGetValue(p.Key, out var current) || !SameValue(p.Value, current)))
            fields.Add("attributes");
        if (old.Price != item.Price) fields.Add("price");
        if (old.OriginalPrice != item.OriginalPrice) fields.Add("originalPrice");
        if (old.Stock != item.Stock) fields.Add("stock");
        if (old.IsPinned != item.IsPinned) fields.Add("isPinned");
        if (fields.Count == 0 && old.Version != item.Version) fields.Add("version");
        return fields;
    }

    private static bool SameValue(JsonElement a, JsonElement b) => a.ValueKind == b.ValueKind && (a.ValueKind switch
    {
        JsonValueKind.String => a.GetString() == b.GetString(),
        JsonValueKind.Number when a.TryGetDecimal(out var left) && b.TryGetDecimal(out var right) => left == right,
        _ => a.GetRawText() == b.GetRawText()
    });

    private sealed record LiveSample(Live Live, CartItem[] Items, Voucher[] Vouchers);

    private sealed class LiveState
    {
        public SemaphoreSlim Gate { get; } = new(1);
        public LiveSample? Public { get; set; }
        public Dictionary<Guid, Voucher[]> PrivateVouchers { get; } = new();
        public Dictionary<Guid, Dictionary<Guid, string>> OrderStatuses { get; } = new();
    }
}
