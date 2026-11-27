using Microsoft.EntityFrameworkCore;
using Microsoft.Extensions.Logging;
using OrderService.Application.Services;
using OrderService.Domain.Enums;
using OrderService.Infrastructure.Data;

namespace OrderService.Infrastructure.Services
{
    /// <summary>
    /// Orders are cancelled from many places (buyer, seller, deadline jobs, consumers). This gives back what any
    /// cancelled live order still holds, and retries until it succeeds.
    /// </summary>
    public class LiveReleaseSweep
    {
        private readonly OrderContext _db;
        private readonly ILiveSalesGateway _sales;
        private readonly ILogger<LiveReleaseSweep> _logger;

        public LiveReleaseSweep(OrderContext db, ILiveSalesGateway sales, ILogger<LiveReleaseSweep> logger)
        {
            _db = db;
            _sales = sales;
            _logger = logger;
        }

        public async Task RunAsync()
        {
            var pending = await _db.Orders
                .Where(o => o.OrderStatus == OrderStatus.Cancelled && o.OperationId != null && o.ReleasedAt == null)
                // Random order and a small batch: rows that keep failing cannot starve the rest.
                .OrderBy(o => EF.Functions.Random())
                .Select(o => new { o.Id, o.OperationId })
                .Take(20)
                .ToListAsync();

            var failures = 0;

            foreach (var order in pending)
            {
                try
                {
                    // Safe to repeat, so a cancel that already released only gets marked here.
                    await _sales.ReleaseAsync(order.OperationId!);
                    await _db.Orders.Where(o => o.Id == order.Id)
                        .ExecuteUpdateAsync(set => set.SetProperty(o => o.ReleasedAt, DateTime.UtcNow));
                }
                catch (Exception e)
                {
                    _logger.LogWarning(e, "Release of {OperationId} failed; will retry", order.OperationId);
                    // Several failures in one run mean a service is down; do not wait out a timeout per row.
                    if (++failures >= 3) break;
                }
            }
        }
    }
}
