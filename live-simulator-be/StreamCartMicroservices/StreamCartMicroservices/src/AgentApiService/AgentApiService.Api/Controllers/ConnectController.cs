using System.Net.Http.Headers;
using AgentApiService.Application;
using AgentApiService.Infrastructure;
using AgentApiService.Infrastructure.Events;
using Microsoft.AspNetCore.Authorization;
using Microsoft.AspNetCore.Mvc;
using Microsoft.AspNetCore.WebUtilities;
using Microsoft.EntityFrameworkCore;

namespace AgentApiService.Api.Controllers;

[ApiController]
[Route("agent-api/v1")]
public abstract class AgentController : ControllerBase
{
    protected GrantContext Grant => (GrantContext)HttpContext.Items[typeof(GrantContext)]!;
    protected IActionResult Result(object data) => WireJson.Result(Envelope.Ok(data), 200);
}

public sealed class ConnectController(AgentApiContext db, SqliteWriteGate writes, TimeProvider clock,
    GrantChannels channels, ILivestreamInternalClient livestream) : AgentController
{
    private static readonly string[] Scopes = ["live.read", "live.comment", "cart.write", "order", "voucher.claim"];

    [Authorize(Roles = "Customer")]
    [HttpPost("connect/authorize")]
    public async Task<IActionResult> Authorize(AuthorizeRequest request, CancellationToken ct)
    {
        var account = CustomerId();
        if (request.AppId.Length > 128 || request.State.Length > 1024 || string.IsNullOrWhiteSpace(request.State) ||
            request.Scopes.Any(s => !Scopes.Contains(s)) || !Valid(request.Limits))
            throw ApiException.InvalidRequest();

        var app = await db.Apps.AsNoTracking().SingleOrDefaultAsync(a => a.Id == request.AppId && a.IsActive, ct)
            ?? throw ApiException.NotFound();
        var code = Credentials.NewSecret();
        db.ConnectCodes.Add(new()
        {
            CodeHash = Credentials.Hash(code), AppId = app.Id, AccountId = account,
            Scopes = request.Scopes.Distinct().ToArray(), Limits = request.Limits,
            ExpiresAt = clock.GetUtcNow().AddMinutes(5).UtcDateTime
        });
        await writes.Run(db, () => db.SaveChangesAsync(ct), ct);
        return Result(new
        {
            redirectUrl = QueryHelpers.AddQueryString(app.RedirectUri,
                new Dictionary<string, string?> { ["code"] = code, ["state"] = request.State })
        });
    }

    [HttpPost("grants/exchange")]
    public async Task<IActionResult> Exchange(ExchangeRequest request, CancellationToken ct)
    {
        var appId = Request.Headers["X-Agent-Client"].ToString();
        if (appId.Length is 0 or > 128 || request.Code.Length > 256 || request.ClientSecret.Length > 4096)
            throw InvalidCode();
        var app = await db.Apps.AsNoTracking().SingleOrDefaultAsync(a => a.Id == appId && a.IsActive, ct);
        if (app is null || !Credentials.Matches(Credentials.Hash(request.ClientSecret), app.ClientSecretHash))
            throw InvalidCode();
        var hash = Credentials.Hash(request.Code);
        return await writes.Run(db, async () =>
        {
            await using var transaction = await db.Database.BeginTransactionAsync(ct);
            var code = await db.ConnectCodes.AsNoTracking().SingleOrDefaultAsync(c => c.CodeHash == hash, ct);
            if (code is null || !Credentials.Matches(hash, code.CodeHash))
                throw InvalidCode();
            var now = clock.GetUtcNow().UtcDateTime;
            var claimed = await db.ConnectCodes.Where(c => c.CodeHash == hash && c.AppId == appId &&
                    c.UsedAt == null && c.ExpiresAt > now)
                .ExecuteUpdateAsync(s => s.SetProperty(c => c.UsedAt, now), ct);
            if (claimed == 0)
                throw InvalidCode();

            var token = $"gt_{Credentials.NewSecret()}";
            var tokenHash = Credentials.Hash(token);
            AgentGrant grant;
            var rotating = Request.Headers.ContainsKey("Authorization");
            if (rotating)
            {
                if (!AuthenticationHeaderValue.TryParse(Request.Headers.Authorization, out var auth) ||
                    !auth.Scheme.Equals("Bearer", StringComparison.OrdinalIgnoreCase) ||
                    string.IsNullOrEmpty(auth.Parameter) || auth.Parameter.Length > 256)
                    throw InvalidCode();
                var previousHash = Credentials.Hash(auth.Parameter);
                var owned = db.Grants.Where(g => g.AppId == appId && g.AccountId == code.AccountId &&
                    g.TokenHash == previousHash && g.RevokedAt == null && g.ExpiresAt > now);
                grant = await owned.SingleOrDefaultAsync(ct) ?? throw InvalidCode();
                if (!Credentials.Matches(previousHash, grant.TokenHash))
                    throw InvalidCode();
                // Compare-and-swap also locks the grant against a concurrent exchange or revocation.
                if (await owned.ExecuteUpdateAsync(s => s.SetProperty(g => g.TokenHash, tokenHash), ct) != 1)
                    throw InvalidCode();
            }
            else
            {
                grant = new AgentGrant { Id = Guid.NewGuid(), AccountId = code.AccountId, AppId = appId, CreatedAt = now };
                db.Grants.Add(grant);
            }
            grant.TokenHash = tokenHash;
            grant.Scopes = code.Scopes;
            grant.MaxOrderTotalVnd = code.Limits.MaxOrderTotalVnd;
            grant.MaxOrdersPerDay = code.Limits.MaxOrdersPerDay;
            grant.AllowedPaymentMethods = code.Limits.AllowedPaymentMethods;
            grant.MaxCommentsPerLivePerMinute = code.Limits.MaxCommentsPerLivePerMinute;
            grant.ExpiresAt = now.AddDays(7);
            await db.SaveChangesAsync(ct);
            // Keep the previous credentials usable for a retry if the media service is unavailable.
            if (rotating)
                await livestream.Kick(grant.AccountId, $"agent-{grant.Id}", ct);
            await transaction.CommitAsync(ct);
            if (rotating)
                channels.Revoke(grant.Id, now);
            return Result(new { grantToken = token, grant.AccountId, grant.Scopes, code.Limits, grant.ExpiresAt });
        }, ct);
    }

    [Authorize(Roles = "Customer")]
    [HttpGet("connect/grants")]
    public async Task<IActionResult> List(CancellationToken ct)
    {
        var account = CustomerId();
        var grants = await (from g in db.Grants
                            join a in db.Apps on g.AppId equals a.Id
                            where g.AccountId == account
                            orderby g.CreatedAt descending
                            select new { grantId = g.Id, g.AppId, appName = a.Name, g.Scopes, g.CreatedAt, g.ExpiresAt, g.RevokedAt })
            .ToArrayAsync(ct);
        return Result(new { grants });
    }

    [Authorize(Roles = "Customer")]
    [HttpDelete("connect/grants/{grantId:guid}")]
    public async Task<IActionResult> Revoke(Guid grantId, CancellationToken ct)
    {
        var account = CustomerId();
        var now = clock.GetUtcNow().UtcDateTime;
        var owned = db.Grants.AsNoTracking().Where(g => g.Id == grantId && g.AccountId == account);
        await writes.Run(db, () => owned.Where(g => g.RevokedAt == null)
            .ExecuteUpdateAsync(s => s.SetProperty(g => g.RevokedAt, now), ct), ct);
        var grant = await owned.SingleOrDefaultAsync(CancellationToken.None) ?? throw ApiException.NotFound();
        channels.Revoke(grantId, grant.RevokedAt!.Value);
        // Finish the kick even if the customer closes the request after revocation was persisted.
        await livestream.Kick(account, $"agent-{grantId}", CancellationToken.None);
        return Result(new { grantId, grant.RevokedAt });
    }

    private Guid CustomerId() => !User.HasClaim("agent", "true") &&
        Guid.TryParse(User.FindFirst("id")?.Value, out var id) && id != Guid.Empty
            ? id : throw new ApiException(403, "SCOPE_MISSING", "Customer authentication required");

    private static bool Valid(Limits limits) => limits.MaxOrderTotalVnd >= 0 && limits.MaxOrdersPerDay >= 0 &&
        limits.MaxCommentsPerLivePerMinute >= 0 &&
        limits.AllowedPaymentMethods is not null && limits.AllowedPaymentMethods.All(m => m is "COD" or "BankTransfer" or "MoMo");

    private static ApiException InvalidCode() => new(400, "INVALID_CODE", "Connection code is invalid or already used");
}
