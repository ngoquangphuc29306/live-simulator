using System.ComponentModel.DataAnnotations;
using MediatR;
using Microsoft.AspNetCore.Authorization;
using Microsoft.AspNetCore.Mvc;
using OrderService.Application.DTOs;
using OrderService.Application.Services;
using OrderService.Domain.Entities;
using OrderService.Domain.Enums;
using Shared.Common.Services.User;

namespace OrderService.Api.Controllers
{
    public record InternalCheckoutRequest(
        [Required, StringLength(200)] string OperationId,
        Guid AccountId,
        [Required] List<LiveQuoteItem> Items,
        string? VoucherCode,
        [Required] string PaymentMethod,
        long ExpectedTotal,
        string? PaymentTransactionId = null);

    // Under /internal so the gateway never routes it.
    [ApiController]
    [Route("internal/orders")]
    [Authorize(Policy = "Internal")]
    public class InternalCheckoutController : ControllerBase
    {
        private readonly ICurrentUserService _user;

        public InternalCheckoutController(ICurrentUserService user) => _user = user;

        [HttpPost("livestream/{livestreamId:guid}/checkout")]
        public async Task<IActionResult> Checkout(Guid livestreamId, [FromBody] InternalCheckoutRequest request,
            [FromServices] LiveCheckoutService checkout, [FromServices] IMediator mediator)
        {
            // The token names the buyer; a body for someone else is refused.
            if (request.AccountId != _user.GetUserId()) return Forbid();
            try
            {
                var result = await checkout.CheckoutAsync(new LiveCheckoutRequest(request.OperationId, request.AccountId,
                    livestreamId, request.Items, request.VoucherCode, request.PaymentMethod, request.ExpectedTotal,
                    PaymentTransactionId: request.PaymentTransactionId));
                if (result.Created) await mediator.Publish(new Application.Events.LiveOrderPlaced(result.Order));
                return Ok(Describe(result.Order));
            }
            catch (LiveCheckoutException e)
            {
                return StatusCode(e.Status, new { code = e.Code, reason = e.Reason, quote = e.Quote });
            }
        }

        [HttpGet("by-operation/{operationId}")]
        public async Task<IActionResult> ByOperation(string operationId, [FromServices] ILiveOrderStore orders)
        {
            var order = await orders.FindByOperationIdAsync(operationId);
            if (order == null || order.AccountId != _user.GetUserId() ||
                order.OrderStatus is OrderStatus.Draft or OrderStatus.Failed)
                return NotFound(new { code = "NOT_FOUND" });
            return Ok(Describe(order));
        }

        private static object Describe(Orders order) => new
        {
            orderId = order.Id,
            order.OrderCode,
            order.OperationId,
            status = order.OrderStatus.ToString(),
            total = (long)order.FinalAmount,
            paymentMethod = string.IsNullOrWhiteSpace(order.PaymentMethod) ? "COD" : order.PaymentMethod,
            paymentStatus = order.PaymentStatus.ToString(),
            paymentTransactionId = ExtractPaymentTxId(order.CustomerNotes),
            createdAt = order.OrderDate
        };

        private static string? ExtractPaymentTxId(string? notes)
        {
            if (string.IsNullOrWhiteSpace(notes)) return null;
            const string prefix = "[payment_tx:";
            var start = notes.IndexOf(prefix, StringComparison.Ordinal);
            if (start < 0) return null;
            var valStart = start + prefix.Length;
            var end = notes.IndexOf(']', valStart);
            return end > valStart ? notes[valStart..end].Trim() : null;
        }
    }
}
