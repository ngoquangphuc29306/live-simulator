using Microsoft.EntityFrameworkCore;
using Npgsql;
using OrderService.Application.Services;
using OrderService.Domain.Entities;
using OrderService.Infrastructure.Data;

namespace OrderService.Infrastructure.Services
{
    public class LiveOrderStore : ILiveOrderStore
    {
        private readonly OrderContext _db;

        public LiveOrderStore(OrderContext db) => _db = db;

        public Task<Orders?> FindByOperationIdAsync(string operationId) =>
            _db.Orders.IgnoreQueryFilters().Include(o => o.Items).FirstOrDefaultAsync(o => o.OperationId == operationId);

        public async Task<bool> TryInsertDraftAsync(Orders order)
        {
            _db.Orders.Add(order);
            try
            {
                await _db.SaveChangesAsync();
                return true;
            }
            catch (DbUpdateException e) when (e.InnerException is PostgresException { SqlState: PostgresErrorCodes.UniqueViolation })
            {
                _db.ChangeTracker.Clear();
                return false;
            }
        }

        public async Task SaveAsync(Orders order)
        {
            // Items carry their own ids, so EF would mistake new ones for existing rows without an explicit Add.
            if (order.Items.Count > 0 && !await _db.OrderItems.AsNoTracking().AnyAsync(i => i.OrderId == order.Id))
                _db.OrderItems.AddRange(order.Items);
            await _db.SaveChangesAsync();
        }
    }
}
