using System.Text.Json;
using AgentApiService.Application;
using AgentApiService.Infrastructure;
using AgentApiService.Infrastructure.Events;
using Microsoft.AspNetCore.Http.Features;
using Microsoft.AspNetCore.Mvc;
using Microsoft.EntityFrameworkCore;

namespace AgentApiService.Api.Controllers;

[RequireScope("live.read")]
public sealed class EventsController(LivePoller poller, AgentApiContext db, TimeProvider clock,
    IHostApplicationLifetime lifetime) : AgentController
{
    [HttpGet("lives/{liveId:guid}/events")]
    public async Task Stream(Guid liveId, [FromQuery] string? cursor, CancellationToken requestAborted)
    {
        using var stopping = CancellationTokenSource.CreateLinkedTokenSource(requestAborted, lifetime.ApplicationStopping);
        var ct = stopping.Token;
        try { await StreamCore(liveId, cursor, ct); }
        catch (OperationCanceledException) when (ct.IsCancellationRequested) { }
    }

    private async Task StreamCore(Guid liveId, string? cursor, CancellationToken ct)
    {
        var session = await poller.Subscribe(liveId, Grant, cursor ?? "", ct);
        using var stream = session.Stream;
        var initial = await CheckGrant(ct);
        if (initial is null)
            throw new ApiException(401, "GRANT_INVALID", "Grant is invalid");
        if (initial.RevokedAt is not null)
            throw new ApiException(401, "GRANT_REVOKED", "Grant revoked");
        if (initial.ExpiresAt <= clock.GetUtcNow().UtcDateTime)
            throw new ApiException(401, "GRANT_EXPIRED", "Grant expired");

        Response.ContentType = "text/event-stream";
        Response.Headers.CacheControl = "no-cache, no-transform";
        Response.Headers["X-Accel-Buffering"] = "no";
        HttpContext.Features.Get<IHttpResponseBodyFeature>()?.DisableBuffering();
        await Write(": ping\n\n", ct);
        foreach (var evt in session.Replay)
        {
            if (stream.Revocation.IsCompleted)
                break;
            await Event(evt, ct);
        }

        using var heartbeat = new PeriodicTimer(TimeSpan.FromSeconds(15));
        using var grantCheck = new PeriodicTimer(TimeSpan.FromSeconds(10));
        var ping = heartbeat.WaitForNextTickAsync(ct).AsTask();
        var check = grantCheck.WaitForNextTickAsync(ct).AsTask();
        var ready = stream.Reader.WaitToReadAsync(ct).AsTask();
        while (!ct.IsCancellationRequested)
        {
            await Task.WhenAny(ready, ping, check, stream.Revocation);
            if (stream.Revocation.IsCompleted)
            {
                await Event(await stream.Revocation, ct);
                return;
            }
            if (check.IsCompleted)
            {
                if (!await check)
                    return;
                var current = await CheckGrant(ct);
                if (current?.RevokedAt is { } revokedAt)
                {
                    await Event(LiveEvent.Private(liveId, "GRANT_REVOKED", revokedAt, new { Grant.GrantId }), ct);
                    return;
                }
                if (current is null || current.ExpiresAt <= clock.GetUtcNow().UtcDateTime)
                    return;
                check = grantCheck.WaitForNextTickAsync(ct).AsTask();
            }
            if (ping.IsCompleted)
            {
                if (!await ping)
                    return;
                await Write(": ping\n\n", ct);
                ping = heartbeat.WaitForNextTickAsync(ct).AsTask();
            }
            if (ready.IsCompleted)
            {
                if (!await ready)
                    return;
                if (stream.Reader.TryRead(out var evt))
                    await Event(evt, ct);
                ready = stream.Reader.WaitToReadAsync(ct).AsTask();
            }
        }
    }

    private Task<AgentGrant?> CheckGrant(CancellationToken ct) =>
        db.Grants.AsNoTracking().SingleOrDefaultAsync(g => g.Id == Grant.GrantId &&
            db.Apps.Any(a => a.Id == g.AppId && a.IsActive), ct);

    private Task Event(LiveEvent evt, CancellationToken ct) =>
        Write($"data: {JsonSerializer.Serialize(evt, WireJson.Options)}\n\n", ct);

    private async Task Write(string line, CancellationToken ct)
    {
        await Response.WriteAsync(line, ct);
        await Response.Body.FlushAsync(ct);
    }
}

[RequireScope("live.read")]
public sealed class SnapshotController(LivePoller poller) : AgentController
{
    [HttpGet("lives/{liveId:guid}/snapshot")]
    public async Task<IActionResult> Get(Guid liveId, CancellationToken ct) =>
        Result(await poller.Snapshot(liveId, Grant, ct));
}

[RequireScope("live.read")]
public sealed class MediaController(ILivestreamInternalClient livestream, IConfiguration config) : AgentController
{
    [HttpGet("lives/{liveId:guid}/media-token")]
    public async Task<IActionResult> Get(Guid liveId, CancellationToken ct)
    {
        var identity = $"agent-{Grant.GrantId}";
        var token = await livestream.Listen(Grant.AccountId, liveId, identity, ct);
        if (token.Identity != identity || string.IsNullOrWhiteSpace(token.Token) ||
            string.IsNullOrWhiteSpace(token.HostIdentity) || token.ExpiresAt == default)
            throw ApiException.Unavailable();
        var url = config["LIVEKIT_PUBLIC_URL"];
        return Result(token with { Url = string.IsNullOrWhiteSpace(url) ? token.Url : url });
    }
}

internal static class EventRegistration
{
    public static void AddAgentEvents(this IServiceCollection services)
    {
        services.AddSingleton<LiveEventLog>();
        services.AddSingleton<GrantChannels>();
        services.AddSingleton<LivePoller>();
        services.AddHostedService<LivePoller>(sp => sp.GetRequiredService<LivePoller>());
    }
}
