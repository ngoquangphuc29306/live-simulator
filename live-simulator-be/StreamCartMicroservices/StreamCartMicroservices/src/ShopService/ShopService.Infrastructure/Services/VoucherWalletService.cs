using Microsoft.EntityFrameworkCore;
using Npgsql;
using ShopService.Domain.Entities;
using ShopService.Infrastructure.Data;

namespace ShopService.Infrastructure.Services
{
    public enum LaunchResult { Ok, NotFound, Expired }

    public enum ClaimResult { Ok, NotFound, NotTargeted, Unavailable }

    /// <summary>Vouchers released in a live and the buyer's wallet.</summary>
    public class VoucherWalletService
    {
        private readonly ShopContext _db;

        public VoucherWalletService(ShopContext db) => _db = db;

        /// <summary>The live's running vouchers: public ones, plus the caller's own private codes.</summary>
        public Task<List<ShopVoucher>> ForLiveAsync(Guid livestreamId, Guid? accountId) =>
            Running()
                .Where(v => v.LivestreamId == livestreamId)
                .Where(v => v.TargetAccountId == null || v.TargetAccountId == accountId)
                .ToListAsync();

        public Task<List<ShopVoucher>> WalletAsync(Guid accountId) =>
            Running()
                .Where(v => _db.CustomerVouchers.Any(c => c.VoucherId == v.Id && c.AccountId == accountId && c.UsedAt == null))
                .ToListAsync();

        public async Task<ClaimResult> ClaimAsync(Guid voucherId, Guid accountId)
        {
            var voucher = await _db.ShopVouchers.AsNoTracking().FirstOrDefaultAsync(v => v.Id == voucherId && !v.IsDeleted);
            if (voucher == null) return ClaimResult.NotFound;
            if (voucher.TargetAccountId is { } target && target != accountId) return ClaimResult.NotTargeted;
            if (!voucher.IsVoucherValid()) return ClaimResult.Unavailable;
            await SaveToWalletAsync(accountId, voucherId);
            return ClaimResult.Ok;
        }

        public Task<ShopVoucher?> FindAsync(Guid voucherId) =>
            _db.ShopVouchers.AsNoTracking().FirstOrDefaultAsync(v => v.Id == voucherId && !v.IsDeleted);

        public Task<bool> OwnsAsync(Guid voucherId, Guid shopId) =>
            _db.ShopVouchers.AnyAsync(v => v.Id == voucherId && v.ShopId == shopId && !v.IsDeleted);

        /// <summary>The caller must already have checked that the live belongs to this shop.</summary>
        public async Task<LaunchResult> LaunchAsync(Guid voucherId, Guid shopId, Guid livestreamId)
        {
            var voucher = await _db.ShopVouchers.FirstOrDefaultAsync(v => v.Id == voucherId && v.ShopId == shopId && !v.IsDeleted);
            if (voucher == null) return LaunchResult.NotFound;
            if (voucher.EndDate <= DateTime.UtcNow) return LaunchResult.Expired;

            voucher.Launch(livestreamId, shopId.ToString());
            await _db.SaveChangesAsync();
            if (voucher.TargetAccountId is { } target)
                await SaveToWalletAsync(target, voucherId);
            return LaunchResult.Ok;
        }

        private IQueryable<ShopVoucher> Running()
        {
            var now = DateTime.UtcNow;
            return _db.ShopVouchers.AsNoTracking().Include(v => v.Shop)
                .Where(v => !v.IsDeleted && v.IsActive && v.StartDate <= now && v.EndDate > now && v.UsedQuantity < v.AvailableQuantity)
                .OrderBy(v => v.EndDate);
        }

        private async Task SaveToWalletAsync(Guid accountId, Guid voucherId)
        {
            if (await _db.CustomerVouchers.AnyAsync(c => c.AccountId == accountId && c.VoucherId == voucherId)) return;
            var entry = _db.CustomerVouchers.Add(new CustomerVoucher { AccountId = accountId, VoucherId = voucherId, ClaimedAt = DateTime.UtcNow });
            try
            {
                await _db.SaveChangesAsync();
            }
            catch (DbUpdateException e) when (e.InnerException is PostgresException { SqlState: PostgresErrorCodes.UniqueViolation })
            {
                // Another request saved it first.
                entry.State = EntityState.Detached;
            }
        }
    }
}
