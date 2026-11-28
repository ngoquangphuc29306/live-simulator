using Microsoft.AspNetCore.Authorization;
using Microsoft.AspNetCore.Mvc;
using Shared.Common.Models;
using Shared.Common.Services.User;
using ShopService.Application.DTOs.Voucher;
using ShopService.Application.Interfaces;
using ShopService.Domain.Entities;
using ShopService.Infrastructure.Services;

namespace ShopService.Api.Controllers
{
    public record LaunchVoucherRequest(Guid LivestreamId);

    [ApiController]
    [Route("api/vouchers")]
    public class VoucherWalletController : ControllerBase
    {
        private readonly VoucherWalletService _wallet;
        private readonly ILivestreamServiceClient _livestreams;
        private readonly ICurrentUserService _currentUser;
        private readonly VoucherAnnouncer _announcer;

        public VoucherWalletController(VoucherWalletService wallet, ILivestreamServiceClient livestreams, ICurrentUserService currentUser,
            VoucherAnnouncer announcer)
        {
            _announcer = announcer;
            _wallet = wallet;
            _livestreams = livestreams;
            _currentUser = currentUser;
        }

        [HttpGet("wallet")]
        [Authorize(Roles = "Customer")]
        public async Task<IActionResult> Wallet() => Vouchers(await _wallet.WalletAsync(_currentUser.GetUserId()));

        [HttpGet("livestream/{livestreamId:guid}")]
        [AllowAnonymous]
        public async Task<IActionResult> ForLive(Guid livestreamId) =>
            Vouchers(await _wallet.ForLiveAsync(livestreamId,
                User.Identity?.IsAuthenticated == true ? _currentUser.GetUserId() : null));

        [HttpPost("{id:guid}/claim")]
        [Authorize(Roles = "Customer")]
        public async Task<IActionResult> Claim(Guid id) => await _wallet.ClaimAsync(id, _currentUser.GetUserId()) switch
        {
            ClaimResult.Ok => Ok(ApiResponse<object>.SuccessResult(new { voucherId = id }, "Đã lưu voucher")),
            ClaimResult.NotFound => NotFound(ApiResponse<object>.ErrorResult("Không tìm thấy voucher")),
            ClaimResult.NotTargeted => StatusCode(403, ApiResponse<object>.ErrorResult("Voucher này không dành cho bạn")),
            _ => BadRequest(ApiResponse<object>.ErrorResult("Voucher không còn hiệu lực"))
        };

        /// <summary>The seller releases one of their vouchers in their running live.</summary>
        [HttpPost("{id:guid}/launch")]
        [Authorize(Roles = "Seller")]
        public async Task<IActionResult> Launch(Guid id, [FromBody] LaunchVoucherRequest request)
        {
            if (!Guid.TryParse(_currentUser.GetShopId(), out var shopId) ||
                await _livestreams.GetRunningShopIdAsync(request.LivestreamId) != shopId)
                return StatusCode(403, ApiResponse<object>.ErrorResult("Livestream không thuộc shop của bạn hoặc không đang phát"));

            var result = await _wallet.LaunchAsync(id, shopId, request.LivestreamId);
            if (result == LaunchResult.Ok) await _announcer.AnnounceAsync(id, started: true);
            return result switch
            {
                LaunchResult.Ok => Ok(ApiResponse<object>.SuccessResult(new { voucherId = id }, "Đã tung mã")),
                LaunchResult.Expired => BadRequest(ApiResponse<object>.ErrorResult("Voucher đã hết hạn")),
                _ => NotFound(ApiResponse<object>.ErrorResult("Không tìm thấy voucher"))
            };
        }

        private OkObjectResult Vouchers(List<ShopVoucher> vouchers) =>
            Ok(ApiResponse<List<ShopVoucherDto>>.SuccessResult(vouchers.Select(v => new ShopVoucherDto
            {
                Id = v.Id,
                ShopId = v.ShopId,
                LivestreamId = v.LivestreamId,
                TargetAccountId = v.TargetAccountId,
                Code = v.Code,
                Description = v.Description,
                Type = v.Type,
                Value = v.Value,
                MaxValue = v.MaxValue,
                MinOrderAmount = v.MinOrderAmount,
                StartDate = v.StartDate,
                EndDate = v.EndDate,
                AvailableQuantity = v.AvailableQuantity,
                UsedQuantity = v.UsedQuantity,
                IsActive = v.IsActive,
                IsValid = v.IsVoucherValid(),
                ShopName = v.Shop?.ShopName
            }).ToList(), "OK"));
    }
}
