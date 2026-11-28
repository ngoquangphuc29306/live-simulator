using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using Microsoft.AspNetCore.Http;
using Microsoft.AspNetCore.Mvc;
using Microsoft.AspNetCore.Mvc.Filters;

namespace AgentApiService.Application.Idempotency;

public sealed record CachedResponse(int Status, string Json);
public sealed record IdempotencyLease(Guid GrantId, string Key, DateTime CreatedAt,
    CachedResponse? Cached = null);

public interface IIdempotencyStore
{
    Task<IdempotencyLease> Acquire(Guid grant, string key, string requestHash, CancellationToken ct);
    Task Finish(IdempotencyLease lease, CachedResponse? response);
}

public sealed class IdempotentAttribute() : ServiceFilterAttribute(typeof(IdempotencyFilter));

public sealed class IdempotencyFilter(IIdempotencyStore store) : IAsyncResourceFilter
{
    public async Task OnResourceExecutionAsync(ResourceExecutingContext context, ResourceExecutionDelegate next)
    {
        var http = context.HttpContext;
        var ct = http.RequestAborted;
        var keys = http.Request.Headers["Idempotency-Key"];
        if (keys.Count != 1 || string.IsNullOrWhiteSpace(keys[0]) || keys[0]!.Length > 256)
            throw new ApiException(400, "IDEMPOTENCY_KEY_REQUIRED", "A valid Idempotency-Key is required");

        var grant = (GrantContext)http.Items[typeof(GrantContext)]!;
        var lease = await store.Acquire(grant.GrantId, keys[0]!, await Hash(http.Request, ct), ct);
        if (lease.Cached is { } cached)
        {
            context.Result = new ContentResult { StatusCode = cached.Status, ContentType = "application/json", Content = cached.Json };
            return;
        }

        var response = http.Response;
        var original = response.Body;
        await using var buffer = new MemoryStream();
        response.Body = buffer;
        CachedResponse? final = null;
        try
        {
            var executed = await next();
            if (executed.Exception is ApiException error && !executed.ExceptionHandled)
            {
                executed.ExceptionHandled = true;
                response.StatusCode = error.Status;
                await WireJson.Write(response, error.Body);
            }
            else if (executed.Exception is not null && !executed.ExceptionHandled)
                return;

            var status = response.StatusCode;
            if (buffer.Length > 0 && (status is >= 200 and < 300 or 400 or 403 or 404 or 409 or 410 or 422))
            {
                var json = Encoding.UTF8.GetString(buffer.GetBuffer(), 0, checked((int)buffer.Length));
                if (status != 409 || JsonSerializer.Deserialize<Envelope>(json, WireJson.Options)?.Error?.Code != "IN_PROGRESS")
                    final = new(status, json);
            }
        }
        finally
        {
            response.Body = original;
            await store.Finish(lease, final);
        }
        buffer.Position = 0;
        await buffer.CopyToAsync(original, ct);
    }

    private static async Task<string> Hash(HttpRequest request, CancellationToken ct)
    {
        request.EnableBuffering();
        using var hash = IncrementalHash.CreateHash(HashAlgorithmName.SHA256);
        hash.AppendData(Encoding.UTF8.GetBytes($"{request.Method}\n{request.Path}{request.QueryString}\n"));
        var chunk = new byte[8192];
        int read;
        while ((read = await request.Body.ReadAsync(chunk, ct)) > 0)
            hash.AppendData(chunk.AsSpan(0, read));
        request.Body.Position = 0;
        return Convert.ToHexString(hash.GetHashAndReset());
    }
}
