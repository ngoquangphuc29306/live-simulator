using LivestreamService.Application.Interfaces;
using LivestreamService.Domain.Entities;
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

        private readonly ILivestreamChatRepository _chats;
        private readonly ILogger<InternalChatController> _logger;

        public InternalChatController(IHubContext<SignalRChatHub> hub, ILivestreamChatRepository chats,
            ILogger<InternalChatController> logger)
        {
            _hub = hub;
            _chats = chats;
            _logger = logger;
        }

        [HttpPost("agent-message")]
        public async Task<IActionResult> AgentMessage([FromBody] AgentMessageRequest request)
        {
            var chat = new LivestreamChat(request.LivestreamId, request.SenderId, request.DisplayName, "Agent",
                request.Text, createdBy: request.SenderId.ToString());
            var commentId = chat.Id;
            var sentAt = chat.SentAt;
            try
            {
                await _chats.InsertAsync(chat);
            }
            catch (Exception e)
            {
                // The question still has to reach the seller.
                _logger.LogError(e, "Could not keep the agent message of livestream {LivestreamId}", request.LivestreamId);
            }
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
