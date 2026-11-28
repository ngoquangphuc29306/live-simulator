using System.Text;
using AgentApiService.Application;
using AgentApiService.Application.Idempotency;
using Microsoft.AspNetCore.Mvc;

namespace AgentApiService.Api.Controllers;

public sealed class LivesController(ILivestreamInternalClient livestream, LiveReader reader,
    IAccountInternalClient accounts, CommentLimiter limiter) : AgentController
{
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
