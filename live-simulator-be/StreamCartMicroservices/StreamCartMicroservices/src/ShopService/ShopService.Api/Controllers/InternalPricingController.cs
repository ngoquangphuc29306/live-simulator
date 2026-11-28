using System.ComponentModel.DataAnnotations;
using Microsoft.AspNetCore.Authorization;
using Microsoft.AspNetCore.Mvc;
using ShopService.Infrastructure.Services;

namespace ShopService.Api.Controllers
{
    public record UseVoucherRequest([Required, StringLength(200)] string OperationId, Guid? AccountId = null);

    // Under /internal so the gateway never routes it.
    [ApiController]
    [Route("internal")]
    [Authorize(Policy = "Internal")]
    public class InternalPricingController : ControllerBase
    {
        private readonly VoucherUsageService _vouchers;

        public InternalPricingController(VoucherUsageService vouchers) => _vouchers = vouchers;

        [HttpGet("shops/{shopId:guid}/pricing")]
        public async Task<IActionResult> Pricing(Guid shopId, [FromQuery] string? voucherCode, [FromQuery] string? operationId)
        {
            var pricing = await _vouchers.GetPricingAsync(shopId, voucherCode, operationId);
            return pricing == null ? NotFound(new { code = "NOT_FOUND" }) : Ok(pricing);
        }

        [HttpPost("vouchers/release")]
        public async Task<IActionResult> Release([FromBody] UseVoucherRequest request)
        {
            await _vouchers.ReleaseAsync(request.OperationId);
            return Ok();
        }

        [HttpPost("vouchers/{voucherId:guid}/use")]
        public async Task<IActionResult> Use(Guid voucherId, [FromBody] UseVoucherRequest request) =>
            await _vouchers.UseAsync(voucherId, request.OperationId, request.AccountId) ? Ok() : Conflict(new { code = "VOUCHER_EXHAUSTED" });
    }
}
