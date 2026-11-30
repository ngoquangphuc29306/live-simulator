using System.ComponentModel.DataAnnotations;
using System.Security.Claims;
using LivestreamService.Application.Interfaces;
using LivestreamService.Domain.Entities;
using LivestreamService.Infrastructure.Data;
using Microsoft.AspNetCore.Authorization;
using Microsoft.AspNetCore.Mvc;
using Microsoft.EntityFrameworkCore;

namespace LivestreamService.Api.Controllers
{
    public record InternalCartItemRequest(Guid LiveProductId, [Range(1, 99)] int Quantity);

    // The buyer's live cart for AgentApiService. Under /internal so the gateway never routes it.
    // The web page loads the cart once, so a line added here shows after a reload.
    [ApiController]
    [Route("internal/livestreams/{id:guid}/cart")]
    [Authorize(Policy = "Internal")]
    public class InternalCartController : ControllerBase
    {
        private readonly LivestreamDbContext _db;

        public InternalCartController(LivestreamDbContext db) => _db = db;

        private Guid Buyer => Guid.Parse(User.FindFirstValue("id")!);

        [HttpGet]
        public async Task<IActionResult> Get(Guid id)
        {
            if (!await _db.Livestreams.AnyAsync(l => l.Id == id && !l.IsDeleted))
                return NotFound(new { code = "NOT_FOUND" });
            var buyer = Buyer;
            var items = await _db.LivestreamCartItems.AsNoTracking()
                .Where(i => !i.IsDeleted && i.LivestreamId == id && i.LivestreamCart!.ViewerId == buyer)
                .Select(i => new { cartItemId = i.Id, liveProductId = i.LivestreamProductId, quantity = i.Quantity })
                .ToListAsync();
            return Ok(new { items });
        }

        // A product already in the cart is left as it is: the agent must not change what the buyer chose.
        [HttpPost("items")]
        public async Task<IActionResult> Add(Guid id, InternalCartItemRequest request,
            [FromServices] IProductServiceClient products)
        {
            var live = await _db.Livestreams.AsNoTracking().FirstOrDefaultAsync(l => l.Id == id && !l.IsDeleted);
            var product = await _db.LivestreamProducts.AsNoTracking()
                .FirstOrDefaultAsync(p => p.Id == request.LiveProductId && p.LivestreamId == id && !p.IsDeleted);
            if (live == null || product == null) return NotFound(new { code = "NOT_FOUND" });
            if (live.ActualEndTime != null) return Conflict(new { code = "LIVE_ENDED" });
            if (!live.Status) return Conflict(new { code = "LIVE_NOT_STARTED" });

            var buyer = Buyer;
            // The cleanup job switches old carts off; one the buyer shops from again is switched back on.
            await _db.LivestreamCarts.Where(c => c.LivestreamId == id && c.ViewerId == buyer && !c.IsActive)
                .ExecuteUpdateAsync(set => set.SetProperty(c => c.IsActive, true));
            if (await Find(id, buyer, product.Id) is { } existing) return Answer(false, existing);
            if (request.Quantity > product.Stock) return Conflict(new { code = "OUT_OF_STOCK" });

            var info = await products.GetProductByIdAsync(product.ProductId);
            var actor = buyer.ToString();
            // Two tries: a concurrent add may create the cart or the line first (unique indexes).
            for (var attempt = 0; ; attempt++)
            {
                try
                {
                    var cart = await _db.LivestreamCarts.FirstOrDefaultAsync(c => c.LivestreamId == id && c.ViewerId == buyer);
                    if (cart == null)
                    {
                        cart = new LivestreamCart(id, buyer, actor);
                        cart.SetExpiration(live.ScheduledStartTime.AddHours(2), actor);
                        _db.LivestreamCarts.Add(cart);
                    }


                    var item = new LivestreamCartItem(cart.Id, id, product.Id, product.ProductId, product.VariantId ?? "",
                        Trim(info?.ProductName, 255, "Sản phẩm"), live.ShopId, Trim(info?.ShopName, 255, "Shop"),
                        product.Price, product.OriginalPrice, product.Stock, request.Quantity,
                        Trim(info?.PrimaryImageUrl ?? info?.ImageUrl, 500, ""), createdBy: actor);
                    _db.LivestreamCartItems.Add(item);
                    await _db.SaveChangesAsync();
                    return Answer(true, item);
                }
                catch (DbUpdateException) when (attempt < 2)
                {
                    _db.ChangeTracker.Clear();
                    if (await Find(id, buyer, product.Id) is { } added) return Answer(false, added);
                }
            }
        }

        // Removing a line that is not the buyer's, or already gone, changes nothing.
        [HttpDelete("items/{itemId:guid}")]
        public async Task<IActionResult> Remove(Guid id, Guid itemId)
        {
            var buyer = Buyer;
            var removed = await _db.LivestreamCartItems
                .Where(i => i.Id == itemId && i.LivestreamId == id && i.LivestreamCart!.ViewerId == buyer)
                .ExecuteDeleteAsync();
            return Ok(new { removed = removed > 0 });
        }

        private Task<LivestreamCartItem?> Find(Guid live, Guid buyer, Guid liveProduct) =>
            _db.LivestreamCartItems.AsNoTracking().FirstOrDefaultAsync(i =>
                !i.IsDeleted && i.LivestreamId == live && i.LivestreamProductId == liveProduct &&
                i.LivestreamCart!.ViewerId == buyer);

        private IActionResult Answer(bool added, LivestreamCartItem item) =>
            Ok(new { added, cartItemId = item.Id, quantity = item.Quantity });

        private static string Trim(string? value, int max, string fallback)
        {
            var text = string.IsNullOrWhiteSpace(value) ? fallback : value.Trim();
            return text.Length > max ? text[..max] : text;
        }
    }
}
