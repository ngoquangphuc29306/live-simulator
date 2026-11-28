using Microsoft.EntityFrameworkCore;
using Npgsql;
using ShopService.Domain.Entities;
using ShopService.Domain.Enums;
using ShopService.Infrastructure.Data;

namespace ShopService.Infrastructure.Services
{
    public record VoucherRule(Guid Id, string Code, Guid ShopId, bool IsPercentage, decimal Value, decimal? MaxValue,
        decimal MinOrderAmount, DateTime StartDate, DateTime EndDate, int Remaining, bool IsActive,
        Guid? LivestreamId, Guid? TargetAccountId);

    public record ShopPricing(decimal SimulatedShippingFee, VoucherRule? Voucher);

    public class VoucherUsageService
    {
        private readonly ShopContext _db;

        public VoucherUsageService(ShopContext db) => _db = db;

        public async Task<ShopPricing?> GetPricingAsync(Guid shopId, string? voucherCode, string? operationId)
        {
            var fee = await _db.Shops.AsNoTracking().Where(s => s.Id == shopId)
                .Select(s => (decimal?)s.SimulatedShippingFee).FirstOrDefaultAsync();
            if (fee == null) return null;
            if (string.IsNullOrWhiteSpace(voucherCode)) return new ShopPricing(fee.Value, null);

            var code = voucherCode.Trim().ToUpperInvariant();
            // This shop's voucher first; another shop's is returned only so the caller can say "wrong shop".
            var voucher = await _db.ShopVouchers.AsNoTracking()
                .Where(v => v.Code == code && !v.IsDeleted)
                .OrderByDescending(v => v.ShopId == shopId)
                .FirstOrDefaultAsync();
            if (voucher == null) return new ShopPricing(fee.Value, null);

            // An operation that already took its use must not see the voucher as exhausted by itself.
            var mine = !string.IsNullOrEmpty(operationId) &&
                await _db.VoucherUsages.AnyAsync(u => u.OperationId == operationId && u.VoucherId == voucher.Id);

            return new ShopPricing(fee.Value, new VoucherRule(voucher.Id, voucher.Code, voucher.ShopId,
                voucher.Type == VoucherType.Percentage, voucher.Value, voucher.MaxValue, voucher.MinOrderAmount,
                voucher.StartDate, voucher.EndDate,
                voucher.AvailableQuantity - voucher.UsedQuantity + (mine ? 1 : 0), voucher.IsActive,
                voucher.LivestreamId, voucher.TargetAccountId));
        }

        /// <summary>True when the operation holds a use, including when it took it earlier.</summary>
        public async Task<bool> UseAsync(Guid voucherId, string operationId, Guid? accountId = null)
        {
            if (await UsedAsync(voucherId, operationId)) return true;

            await using var transaction = await _db.Database.BeginTransactionAsync();
            var now = DateTime.UtcNow;
            var updated = await _db.ShopVouchers
                .Where(v => v.Id == voucherId && !v.IsDeleted && v.IsActive && v.EndDate > now && v.UsedQuantity < v.AvailableQuantity)
                .ExecuteUpdateAsync(set => set.SetProperty(v => v.UsedQuantity, v => v.UsedQuantity + 1));

            if (updated == 1)
            {
                _db.VoucherUsages.Add(new VoucherUsage { OperationId = operationId, VoucherId = voucherId, UsedAt = now, AccountId = accountId });
                try
                {
                    await _db.SaveChangesAsync();
                    await _db.CustomerVouchers
                        .Where(c => c.VoucherId == voucherId && c.AccountId == accountId && c.UsedAt == null)
                        .ExecuteUpdateAsync(set => set.SetProperty(c => c.UsedAt, (DateTime?)now));
                    await transaction.CommitAsync();
                    return true;
                }
                catch (DbUpdateException e) when (e.InnerException is PostgresException { SqlState: PostgresErrorCodes.UniqueViolation })
                {
                    // The same operation won the race; the rollback undoes this increment.
                }
            }

            await transaction.RollbackAsync();
            _db.ChangeTracker.Clear();
            return await UsedAsync(voucherId, operationId);
        }

        /// <summary>Gives back every use the operation took; a repeated call finds nothing.</summary>
        public async Task ReleaseAsync(string operationId)
        {
            await using var transaction = await _db.Database.BeginTransactionAsync();
            // Deleting first decides who releases, so the count goes down once.
            var released = await _db.Database.SqlQuery<ReleasedUse>($"""
                DELETE FROM voucher_usages WHERE "OperationId" = {operationId} RETURNING "VoucherId", "AccountId"
                """).ToListAsync();
            foreach (var (voucherId, accountId) in released.OrderBy(r => r.VoucherId).Select(r => (r.VoucherId, r.AccountId)))
            {
                await _db.ShopVouchers.Where(v => v.Id == voucherId && v.UsedQuantity > 0)
                    .ExecuteUpdateAsync(set => set.SetProperty(v => v.UsedQuantity, v => v.UsedQuantity - 1));

                // Back in the wallet, unless another of the account's orders still holds a use. After the decrement:
                // it waits for a concurrent use of this voucher to commit, so that use is visible here.
                if (accountId != null && !await _db.VoucherUsages.AnyAsync(u => u.VoucherId == voucherId && u.AccountId == accountId))
                    await _db.CustomerVouchers.Where(c => c.VoucherId == voucherId && c.AccountId == accountId)
                        .ExecuteUpdateAsync(set => set.SetProperty(c => c.UsedAt, (DateTime?)null));
            }
            await transaction.CommitAsync();
        }

        private sealed record ReleasedUse(Guid VoucherId, Guid? AccountId);

        private Task<bool> UsedAsync(Guid voucherId, string operationId) =>
            _db.VoucherUsages.AnyAsync(u => u.OperationId == operationId && u.VoucherId == voucherId);
    }
}
