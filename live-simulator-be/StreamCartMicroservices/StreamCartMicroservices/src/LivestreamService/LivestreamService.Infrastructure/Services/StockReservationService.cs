using LivestreamService.Domain.Entities;
using LivestreamService.Infrastructure.Data;
using Microsoft.EntityFrameworkCore;
using Npgsql;

namespace LivestreamService.Infrastructure.Services
{
    public enum ReserveResult { Reserved, NotFound, OutOfStock, PriceChanged, Released, LiveEnded }

    public class StockReservationService
    {
        private readonly LivestreamDbContext _db;

        public StockReservationService(LivestreamDbContext db) => _db = db;

        public async Task<ReserveResult> ReserveAsync(Guid productId, string operationId, int quantity, int expectedVersion)
        {
            if (await ExistingAsync(productId, operationId) is { } done) return done;

            await using var transaction = await _db.Database.BeginTransactionAsync();
            var now = DateTime.UtcNow;
            var updated = await _db.LivestreamProducts
                .Where(p => p.Id == productId && !p.IsDeleted && p.Stock >= quantity && p.Version == expectedVersion
                    // Checkout looked at the live earlier; the seller may have ended it since.
                    && _db.Livestreams.Any(l => l.Id == p.LivestreamId && l.Status && l.ActualEndTime == null))
                .ExecuteUpdateAsync(set => set
                    .SetProperty(p => p.Stock, p => p.Stock - quantity)
                    .SetProperty(p => p.Version, p => p.Version + 1)
                    .SetProperty(p => p.LastModifiedAt, now));

            if (updated == 1)
            {
                _db.StockReservations.Add(new StockReservation { OperationId = operationId, LivestreamProductId = productId, Quantity = quantity });
                try
                {
                    await _db.SaveChangesAsync();
                    await transaction.CommitAsync();
                    return ReserveResult.Reserved;
                }
                catch (DbUpdateException e) when (e.InnerException is PostgresException { SqlState: PostgresErrorCodes.UniqueViolation })
                {
                    // The same operation won the race; the rollback undoes this decrement.
                }
            }

            await transaction.RollbackAsync();
            _db.ChangeTracker.Clear();
            // A parallel call of the same operation may have committed while we waited on the row.
            if (await ExistingAsync(productId, operationId) is { } raced) return raced;

            var current = await _db.LivestreamProducts.AsNoTracking().FirstOrDefaultAsync(p => p.Id == productId && !p.IsDeleted);
            if (current == null) return ReserveResult.NotFound;
            if (!await _db.Livestreams.AnyAsync(l => l.Id == current.LivestreamId && l.Status && l.ActualEndTime == null))
                return ReserveResult.LiveEnded;
            return current.Stock < quantity ? ReserveResult.OutOfStock : ReserveResult.PriceChanged;
        }

        /// <summary>Returns the products whose stock this call gave back (empty when already released).</summary>
        public async Task<List<LivestreamProduct>> ReleaseAsync(string operationId)
        {
            await using var transaction = await _db.Database.BeginTransactionAsync();
            // One statement decides who releases, so a repeated call adds nothing.
            var released = await _db.Database.SqlQuery<ReleasedLine>($"""
                UPDATE "StockReservations" SET "ReleasedAt" = now()
                WHERE "OperationId" = {operationId} AND "ReleasedAt" IS NULL
                RETURNING "LivestreamProductId", "Quantity"
                """).ToListAsync();

            var now = DateTime.UtcNow;
            // Fixed order so two releases cannot deadlock each other.
            foreach (var line in released.OrderBy(l => l.LivestreamProductId))
            {
                await _db.LivestreamProducts
                    .Where(p => p.Id == line.LivestreamProductId)
                    .ExecuteUpdateAsync(set => set
                        .SetProperty(p => p.Stock, p => p.Stock + line.Quantity)
                        .SetProperty(p => p.Version, p => p.Version + 1)
                        .SetProperty(p => p.LastModifiedAt, now));
            }
            await transaction.CommitAsync();

            var ids = released.Select(l => l.LivestreamProductId).ToList();
            return await _db.LivestreamProducts.AsNoTracking().Where(p => ids.Contains(p.Id)).ToListAsync();
        }

        private async Task<ReserveResult?> ExistingAsync(Guid productId, string operationId)
        {
            var existing = await _db.StockReservations.AsNoTracking()
                .FirstOrDefaultAsync(r => r.OperationId == operationId && r.LivestreamProductId == productId);
            if (existing == null) return null;
            return existing.ReleasedAt == null ? ReserveResult.Reserved : ReserveResult.Released;
        }

        private record ReleasedLine(Guid LivestreamProductId, int Quantity);
    }
}
