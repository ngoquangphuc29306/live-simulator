using AgentApiService.Application;
using AgentApiService.Application.Orders;
using Microsoft.EntityFrameworkCore;

namespace AgentApiService.Infrastructure;

public sealed class OrderReservations(AgentApiContext db, SqliteWriteGate writes, TimeProvider clock) : IOrderReservations
{
    public Task<OrderReservation> Reserve(GrantContext grant, Guid live, PlaceOrderRequest request, CancellationToken ct) =>
        writes.Run(db, async () =>
        {
            await using var tx = await db.Database.BeginTransactionAsync(ct);
            var now = clock.GetUtcNow().UtcDateTime;
            var row = db.UsesPostgres
                ? (await db.Grants.FromSqlInterpolated($"SELECT * FROM agent_api.agent_grants WHERE id = {grant.GrantId} FOR UPDATE")
                    .AsNoTracking().ToListAsync(ct)).SingleOrDefault()
                : await db.Grants.AsNoTracking().SingleOrDefaultAsync(g => g.Id == grant.GrantId, ct);
            if (row is null)
                throw new ApiException(401, "GRANT_INVALID", "Grant invalid");
            if (row.RevokedAt is not null)
                throw new ApiException(401, "GRANT_REVOKED", "Grant revoked");
            if (row.ExpiresAt <= now)
                throw new ApiException(401, "GRANT_EXPIRED", "Grant expired");

            var query = db.Orders.AsNoTracking().Where(x => x.OperationId == request.OperationId);
            var reservation = await query.SingleOrDefaultAsync(ct);
            if (reservation is not null && (reservation.GrantId != grant.GrantId || reservation.LiveId != live))
                throw ApiException.NotFound();
            if (reservation is null && await CountToday(grant.GrantId, ct) >= grant.Limits.MaxOrdersPerDay)
                throw Limit("maxOrdersPerDay", grant.Limits.MaxOrdersPerDay);
            if (request.ExpectedTotal > grant.Limits.MaxOrderTotalVnd)
                throw Limit("maxOrderTotalVnd", grant.Limits.MaxOrderTotalVnd);

            if (reservation is null)
            {
                var table = db.UsesPostgres ? "agent_api.grant_orders" : "grant_orders";
                await db.Database.ExecuteSqlRawAsync(
                    $"INSERT INTO {table} (operation_id, grant_id, live_id, status, created_at) " +
                    "VALUES ({0}, {1}, {2}, 'placing', {3}) ON CONFLICT (operation_id) DO NOTHING",
                    [request.OperationId, grant.GrantId, live, now], ct);
                reservation = await query.SingleAsync(ct);
                if (reservation.GrantId != grant.GrantId || reservation.LiveId != live)
                    throw ApiException.NotFound();
            }
            await tx.CommitAsync(ct);
            return new OrderReservation(reservation.OperationId, reservation.OrderId, reservation.Status);
        }, ct);

    public Task<int> CountToday(Guid grant, CancellationToken ct)
    {
        var day = clock.GetUtcNow().UtcDateTime.Date;
        var tomorrow = day.AddDays(1);
        return db.Orders.CountAsync(x => x.GrantId == grant && x.CreatedAt >= day && x.CreatedAt < tomorrow &&
                                        (x.Status == "placing" || x.Status == "placed"), ct);
    }

    public Task<OrderReservation> Find(Guid grant, string operation, CancellationToken ct) =>
        Find(db.Orders.Where(o => o.GrantId == grant && o.OperationId == operation), ct);

    public Task<OrderReservation> Find(Guid grant, Guid order, CancellationToken ct) =>
        Find(db.Orders.Where(o => o.GrantId == grant && o.OrderId == order), ct);

    private static async Task<OrderReservation> Find(IQueryable<GrantOrder> query, CancellationToken ct) =>
        await query.Select(o => new OrderReservation(o.OperationId, o.OrderId, o.Status)).FirstOrDefaultAsync(ct)
        ?? throw ApiException.NotFound();

    public Task MarkPlaced(Guid grant, string operation, Guid order) => writes.Run(db, () =>
        db.Orders.Where(o => o.GrantId == grant && o.OperationId == operation && o.OrderId == null)
            .ExecuteUpdateAsync(s => s.SetProperty(o => o.OrderId, order).SetProperty(o => o.Status, "placed")),
        CancellationToken.None);

    public Task Reject(Guid grant, string operation) => writes.Run(db, () =>
        db.Orders.Where(o => o.GrantId == grant && o.OperationId == operation && o.Status == "placing")
            .ExecuteUpdateAsync(s => s.SetProperty(o => o.Status, "rejected")), CancellationToken.None);

    private static ApiException Limit(string limit, long value) =>
        new(403, "LIMIT_EXCEEDED", "Order exceeds grant limits", new { limit, value });
}
