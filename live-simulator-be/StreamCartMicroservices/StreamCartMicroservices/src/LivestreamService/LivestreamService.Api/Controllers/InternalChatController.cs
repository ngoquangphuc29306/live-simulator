using System.ComponentModel.DataAnnotations;
using LivestreamService.Infrastructure.Hubs;
using Microsoft.AspNetCore.Authorization;
using Microsoft.AspNetCore.Mvc;
using Microsoft.AspNetCore.SignalR;

namespace LivestreamService.Api.Controllers
{
    public record AgentMessageRequest(
        Guid LivestreamId,
        Guid SenderId,
        [Required, StringLength(100)] string DisplayName,
        [Required, StringLength(500)] string Text);

    // Under /internal so the gateway never routes it.
    [ApiController]
    [Route("internal/livestream-chat")]
    [Authorize(Policy = "Internal")]
    public class InternalChatController : ControllerBase
    {
        private readonly IHubContext<SignalRChatHub> _hub;

        public InternalChatController(IHubContext<SignalRChatHub> hub) => _hub = hub;

        [HttpPost("agent-message")]
        public async Task<IActionResult> AgentMessage([FromBody] AgentMessageRequest request)
        {
            var commentId = Guid.NewGuid();
            var sentAt = DateTime.UtcNow;
            await _hub.Clients.Group($"livestream_{request.LivestreamId}")
                .SendAsync("ReceiveLivestreamMessage", new
                {
                    MessageId = commentId,
                    request.SenderId,
                    SenderName = request.DisplayName,
                    Message = request.Text,
                    Timestamp = sentAt,
                    IsAgent = true
                });
            return Ok(new { commentId, sentAt });
        }
    }
}
