using System.Text.Json;
using AgentApiService.Application;
using AgentApiService.Application.Idempotency;
using Microsoft.EntityFrameworkCore;

namespace AgentApiService.Infrastructure;

public sealed class IdempotencyStore(AgentApiContext db, SqliteWriteGate writes, TimeProvider clock) : IIdempotencyStore
{
    public Task<IdempotencyLease> Acquire(Guid grant, string key, string requestHash, CancellationToken ct) =>
        writes.Run(db, async () =>
        {
            var table = db.UsesPostgres ? "agent_api.idempotency_keys" : "idempotency_keys";
            var row = db.IdempotencyKeys.AsNoTracking().Where(x => x.GrantId == grant && x.Key == key);
            while (true)
            {
                // Lease timestamps are also compare-and-swap tokens. Match PostgreSQL's microsecond precision.
                var utc = clock.GetUtcNow().UtcDateTime;
                var now = utc.AddTicks(-(utc.Ticks % 10));
                var inserted = await db.Database.ExecuteSqlRawAsync(
                    $"INSERT INTO {table} (grant_id, key, request_hash, status, created_at) " +
                    "VALUES ({0}, {1}, {2}, 'in_progress', {3}) ON CONFLICT (grant_id, key) DO NOTHING",
                    [grant, key, requestHash, now], ct);
                if (inserted == 1)
                    return new IdempotencyLease(grant, key, now);

                var current = await row.SingleOrDefaultAsync(ct);
                if (current is null)
                    continue;
                var sameLease = row.Where(x => x.CreatedAt == current.CreatedAt);
                var age = now - current.CreatedAt;
                if (age >= TimeSpan.FromHours(24))
                {
                    await sameLease.ExecuteDeleteAsync(ct);
                    continue;
                }
                if (!string.Equals(current.RequestHash, requestHash, StringComparison.Ordinal))
                    throw new ApiException(422, "IDEMPOTENCY_KEY_REUSED", "Key was used for a different request");
                if (current.Status == "done")
                    return new(grant, key, current.CreatedAt,
                        JsonSerializer.Deserialize<CachedResponse>(current.Response!, WireJson.Options));
                if (age < TimeSpan.FromSeconds(60))
                    throw new ApiException(409, "IN_PROGRESS", "Request is already being processed");
                if (await sameLease.Where(x => x.Status == "in_progress")
                        .ExecuteUpdateAsync(s => s.SetProperty(x => x.CreatedAt, now), ct) == 1)
                    return new(grant, key, now);
            }
        }, ct);

    public Task Finish(IdempotencyLease lease, CachedResponse? response) => writes.Run(db, () =>
    {
        var owned = db.IdempotencyKeys.Where(x => x.GrantId == lease.GrantId && x.Key == lease.Key &&
            x.CreatedAt == lease.CreatedAt && x.Status == "in_progress");
        return response is null
            ? owned.ExecuteDeleteAsync()
            : owned.ExecuteUpdateAsync(s => s.SetProperty(x => x.Status, "done")
                .SetProperty(x => x.Response, JsonSerializer.Serialize(response, WireJson.Options)));
    }, CancellationToken.None);
}
