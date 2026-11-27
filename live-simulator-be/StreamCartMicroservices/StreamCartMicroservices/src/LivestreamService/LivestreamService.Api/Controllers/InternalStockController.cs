using System.ComponentModel.DataAnnotations;
using LivestreamService.Domain.Entities;
using LivestreamService.Infrastructure.Data;
using LivestreamService.Infrastructure.Hubs;
using LivestreamService.Infrastructure.Services;
using Microsoft.AspNetCore.Authorization;
using Microsoft.AspNetCore.Mvc;
using Microsoft.AspNetCore.SignalR;
using Microsoft.EntityFrameworkCore;

namespace LivestreamService.Api.Controllers
{
    public record ReserveStockRequest(
        [Required, StringLength(200)] string OperationId,
        [Range(1, int.MaxValue)] int Quantity,
        int ExpectedVersion);

    public record ReleaseStockRequest([Required, StringLength(200)] string OperationId);

    // Under /internal so the gateway never routes it.
    [ApiController]
    [Route("internal/livestream-products")]
    [Authorize(Policy = "Internal")]
    public class InternalStockController : ControllerBase
    {
        private readonly StockReservationService _reservations;
        private readonly LivestreamDbContext _db;
        private readonly IHubContext<SignalRChatHub> _hub;

        public InternalStockController(StockReservationService reservations, LivestreamDbContext db, IHubContext<SignalRChatHub> hub)
        {
            _reservations = reservations;
            _db = db;
            _hub = hub;
        }

        [HttpPost("{id:guid}/reserve")]
        public async Task<IActionResult> Reserve(Guid id, [FromBody] ReserveStockRequest request)
        {
            var result = await _reservations.ReserveAsync(id, request.OperationId, request.Quantity, request.ExpectedVersion);
            switch (result)
            {
                case ReserveResult.NotFound:
                    return NotFound(new { code = "NOT_FOUND" });
                case ReserveResult.OutOfStock:
                    return Conflict(new { code = "OUT_OF_STOCK" });
                case ReserveResult.PriceChanged:
                    return Conflict(new { code = "PRICE_CHANGED" });
                case ReserveResult.LiveEnded:
                    return Conflict(new { code = "LIVE_ENDED" });
                case ReserveResult.Released:
                    return Conflict(new { code = "RESERVATION_RELEASED" });
            }

            var product = await _db.LivestreamProducts.AsNoTracking().FirstAsync(p => p.Id == id);
            await PublishStock(product);
            return Ok(new { stock = product.Stock, version = product.Version });
        }

        [HttpPost("release")]
        public async Task<IActionResult> Release([FromBody] ReleaseStockRequest request)
        {
            var products = await _reservations.ReleaseAsync(request.OperationId);
            foreach (var product in products) await PublishStock(product);
            return Ok(new { released = products.Count });
        }

        private Task PublishStock(LivestreamProduct product) =>
            _hub.Clients.Groups($"livestream_{product.LivestreamId}", $"livestream_viewers_{product.LivestreamId}")
                .SendAsync("LivestreamProductStockUpdated", new
                {
                    product.Id,
                    product.LivestreamId,
                    product.ProductId,
                    product.VariantId,
                    NewStock = product.Stock,
                    product.Price,
                    product.OriginalPrice,
                    product.Version,
                    Timestamp = DateTime.UtcNow
                });
    }
}
