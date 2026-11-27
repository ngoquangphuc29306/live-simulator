using LivestreamService.Infrastructure.Data;
using Microsoft.AspNetCore.Authorization;
using Microsoft.AspNetCore.Mvc;
using Microsoft.EntityFrameworkCore;

namespace LivestreamService.Api.Controllers
{
    // Under /internal so the gateway never routes it.
    [ApiController]
    [Route("internal/livestreams")]
    [Authorize(Policy = "Internal")]
    public class InternalSaleController : ControllerBase
    {
        private readonly LivestreamDbContext _db;

        public InternalSaleController(LivestreamDbContext db) => _db = db;

        /// <summary>Whether the live is on air, and the price, stock and version checkout must use.</summary>
        [HttpGet("{id:guid}/sale")]
        public async Task<IActionResult> Sale(Guid id)
        {
            var live = await _db.Livestreams.AsNoTracking().FirstOrDefaultAsync(l => l.Id == id && !l.IsDeleted);
            if (live == null) return NotFound(new { code = "NOT_FOUND" });

            var products = await _db.LivestreamProducts.AsNoTracking()
                .Where(p => p.LivestreamId == id && !p.IsDeleted)
                .ToListAsync();

            return Ok(new
            {
                livestreamId = live.Id,
                shopId = live.ShopId,
                isLive = live.Status && live.ActualEndTime == null,
                products = products.Where(p => Guid.TryParse(p.ProductId, out _)).Select(p => new
                {
                    id = p.Id,
                    productId = Guid.Parse(p.ProductId),
                    variantId = Guid.TryParse(p.VariantId, out var variant) ? variant : (Guid?)null,
                    price = p.Price,
                    stock = p.Stock,
                    version = p.Version
                })
            });
        }
    }
}
