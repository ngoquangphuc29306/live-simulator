using System.Diagnostics;
using System.Net.Http.Headers;
using AgentApiService.Application;
using AgentApiService.Infrastructure;
using Microsoft.EntityFrameworkCore;

namespace AgentApiService.Api;

[AttributeUsage(AttributeTargets.Class | AttributeTargets.Method)]
public sealed class RequireScopeAttribute(string? scope = null) : Attribute
{
    public string? Scope { get; } = scope;
}

public sealed class GrantAuth(RequestDelegate next, TimeProvider clock)
{
    public async Task InvokeAsync(HttpContext http, AgentApiContext db)
    {
        var requirement = http.GetEndpoint()?.Metadata.GetMetadata<RequireScopeAttribute>();
        if (requirement is null)
        {
            await next(http);
            return;
        }

        var appId = http.Request.Headers["X-Agent-Client"].ToString();
        if (appId.Length is 0 or > 128 ||
            !AuthenticationHeaderValue.TryParse(http.Request.Headers.Authorization, out var auth) ||
            !auth.Scheme.Equals("Bearer", StringComparison.OrdinalIgnoreCase) ||
            string.IsNullOrEmpty(auth.Parameter) || auth.Parameter.Length > 256)
            throw Invalid();

        var hash = Credentials.Hash(auth.Parameter);
        var grant = await db.Grants.AsNoTracking().SingleOrDefaultAsync(g => g.TokenHash == hash && g.AppId == appId &&
            db.Apps.Any(a => a.Id == g.AppId && a.IsActive), http.RequestAborted);
        if (grant is null || !Credentials.Matches(hash, grant.TokenHash))
            throw Invalid();
        http.Items[typeof(GrantContext)] = grant.ToContext();
        if (grant.RevokedAt is not null)
            throw new ApiException(401, "GRANT_REVOKED", "Grant revoked");
        if (grant.ExpiresAt <= clock.GetUtcNow().UtcDateTime)
            throw new ApiException(401, "GRANT_EXPIRED", "Grant expired");
        if (requirement.Scope is not null && !grant.Scopes.Contains(requirement.Scope))
            throw new ApiException(403, "SCOPE_MISSING", "Grant does not allow this operation");
        await next(http);
    }

    private static ApiException Invalid() => new(401, "GRANT_INVALID", "Grant is invalid");
}

public sealed class ApiErrors(RequestDelegate next, ILogger<ApiErrors> logger)
{
    public async Task InvokeAsync(HttpContext http)
    {
        var elapsed = Stopwatch.StartNew();
        try { await next(http); }
        catch (OperationCanceledException) when (http.RequestAborted.IsCancellationRequested) { }
        catch (ApiException error) when (!http.Response.HasStarted)
        {
            http.Response.StatusCode = error.Status;
            await WireJson.Write(http.Response, error.Body);
        }
        catch (Exception error) when (!http.Response.HasStarted)
        {
            logger.LogError("Agent API request failed ({ErrorType})", error.GetType().Name);
            http.Response.StatusCode = 500;
            await WireJson.Write(http.Response, Envelope.Fail("INTERNAL_ERROR", "Unexpected server error"));
        }
        finally
        {
            var grant = http.Items[typeof(GrantContext)] as GrantContext;
            logger.LogInformation("Agent API {Method} {Endpoint}: {StatusCode} app={AppId} grant={GrantId} elapsedMs={Elapsed}",
                http.Request.Method, (http.GetEndpoint() as RouteEndpoint)?.RoutePattern.RawText,
                http.Response.StatusCode, grant?.AppId, grant?.GrantId, elapsed.ElapsedMilliseconds);
        }
    }
}
