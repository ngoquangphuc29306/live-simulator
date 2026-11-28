using AgentApiService.Application;
using Microsoft.AspNetCore.Mvc;

namespace AgentApiService.Api.Controllers;

public sealed class LinksController(ILivestreamInternalClient livestream, IShopInternalClient shops) : AgentController
{
    [RequireScope("live.read")]
    [HttpPost("links/resolve")]
    public async Task<IActionResult> Resolve(LinkRequest request, CancellationToken ct)
    {
        var value = request.Url.Trim();
        if (Guid.TryParse(value, out var id))
        {
            try { return await LiveLink(id, ct); }
            catch (ApiException ex) when (ex.Status == 404) { return await ShopLink(id, ct); }
        }

        var path = value.StartsWith('/') && !value.StartsWith("//", StringComparison.Ordinal)
            ? value.Split('?', '#')[0]
            : Uri.TryCreate(value, UriKind.Absolute, out var url) && url.Scheme is "http" or "https"
                ? url.AbsolutePath : "";
        var parts = path.TrimEnd('/').Split('/');
        if (parts.Length != 3 || !Guid.TryParseExact(parts[2], "D", out id))
            throw Unsupported();
        return parts[1] switch
        {
            "live" => await LiveLink(id, ct),
            "store" => await ShopLink(id, ct),
            _ => throw Unsupported()
        };
    }

    private async Task<IActionResult> LiveLink(Guid id, CancellationToken ct)
    {
        var live = await livestream.GetLive(Grant.AccountId, id, ct);
        return Result(new { type = "live", live.LiveId, live.ShopId, live.Status });
    }

    private async Task<IActionResult> ShopLink(Guid id, CancellationToken ct)
    {
        await shops.EnsureShopExists(Grant.AccountId, id, ct);
        return Result(new { type = "shop", liveId = (Guid?)null, shopId = id, status = (string?)null });
    }

    private static ApiException Unsupported() => new(400, "UNSUPPORTED_LINK", "Unsupported live or store link");
}
