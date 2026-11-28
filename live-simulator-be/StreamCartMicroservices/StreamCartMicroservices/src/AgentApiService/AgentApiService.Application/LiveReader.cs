namespace AgentApiService.Application;

public sealed class LiveReader(ILivestreamInternalClient livestream, IProductInternalClient product,
    IShopInternalClient shop)
{
    public async Task<CartItem[]> Items(Guid account, Guid live, CancellationToken ct)
    {
        var items = await livestream.GetProducts(account, live, ct);
        return await Task.WhenAll(items.Select(async item =>
        {
            var info = await product.GetProductInfo(account, item.ProductId, item.VariantId, ct);
            return new CartItem(item.LiveProductId, item.ProductId, item.VariantId, item.Name ?? info.Name,
                info.Category, info.Attributes, item.Price, item.OriginalPrice, item.Stock, item.IsPinned, item.Version);
        }));
    }

    public async Task<ProductDetails> Details(Guid account, Guid live, Guid itemId, CancellationToken ct)
    {
        var item = await livestream.GetProduct(account, live, itemId, ct);
        var info = await product.GetProductInfo(account, item.ProductId, item.VariantId, ct);
        return new(itemId, item.Name ?? info.Name, info.Category, info.Attributes, info.Description, info.ImageUrls);
    }

    public async Task<Voucher[]> Vouchers(Guid account, Live live, CancellationToken ct) =>
        (await shop.LiveVouchers(account, live.ShopId, live.LiveId, ct))
        .Where(v => v.TargetAccountId is null || v.TargetAccountId == account)
        .Where(v => v.LivestreamId is null || v.LivestreamId == live.LiveId)
        .Select(v => v with { InWallet = v.InWallet ?? false }).ToArray();
}

public sealed class CommentLimiter(TimeProvider clock)
{
    private readonly Dictionary<(Guid, Guid), Queue<DateTimeOffset>> windows = new();
    private DateTimeOffset sweepAt;

    public void Reserve(GrantContext grant, Guid live)
    {
        var max = grant.Limits.MaxCommentsPerLivePerMinute;
        lock (windows)
        {
            var now = clock.GetUtcNow();
            var cutoff = now.AddMinutes(-1);
            if (now >= sweepAt)
            {
                foreach (var pair in windows.Where(x => x.Value.Count == 0 || x.Value.Last() <= cutoff).ToArray())
                    windows.Remove(pair.Key);
                sweepAt = now.AddMinutes(1);
            }
            var key = (grant.AccountId, live);
            if (!windows.TryGetValue(key, out var times))
                times = new();
            while (times.TryPeek(out var t) && t <= cutoff)
                times.Dequeue();
            if (times.Count >= max)
            {
                var until = times.TryPeek(out var first) ? first.AddMinutes(1) : now.AddMinutes(1);
                throw new ApiException(429, "RATE_LIMITED", "Too many comments per minute",
                    new { retryAfterSeconds = (int)Math.Ceiling((until - now).TotalSeconds) });
            }
            times.Enqueue(now);
            windows[key] = times;
        }
    }
}
