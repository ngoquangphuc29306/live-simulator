using LivestreamService.Application.Interfaces;
using LivestreamService.Infrastructure.Services;
using Microsoft.AspNetCore.Authorization;
using Microsoft.AspNetCore.Mvc;

namespace LivestreamService.Api.Controllers
{
    [ApiController]
    [Authorize]
    [Route("internal/livestreams")]
    public class InternalLivekitController : ControllerBase
    {
        private readonly ILivestreamRepository _livestreamRepository;
        private readonly LivekitService _livekitService;
        private readonly IConfiguration _configuration;

        public InternalLivekitController(
            ILivestreamRepository livestreamRepository,
            ILivekitService livekitService,
            IConfiguration configuration)
        {
            _livestreamRepository = livestreamRepository;
            _livekitService = (LivekitService)livekitService;
            _configuration = configuration;
        }

        public class KickAgentRequest
        {
            public string Identity { get; set; } = string.Empty;
        }

        [HttpGet("{id:guid}/listen-token")]
        public async Task<IActionResult> GetListenToken(Guid id, [FromQuery] string? identity)
        {
            if (!User.HasClaim("agent", "true")) return Forbid();
            if (string.IsNullOrWhiteSpace(identity))
                return BadRequest(Error("VALIDATION_ERROR", "identity is required"));

            var livestream = await _livestreamRepository.GetByIdAsync(id.ToString());
            if (livestream == null)
                return NotFound(Error("NOT_FOUND", "Livestream not found"));
            if (!livestream.Status || string.IsNullOrWhiteSpace(livestream.LivekitRoomId))
                return Conflict(Error("LIVE_NOT_STARTED", "Livestream has not started"));

            var (token, expiresAt) = await _livekitService.GenerateListenOnlyTokenAsync(livestream.LivekitRoomId, identity);
            var hostIdentity = await _livekitService.FindHostIdentityAsync(livestream.LivekitRoomId, livestream.LivestreamHostId)
                               ?? livestream.LivestreamHostId.ToString();

            return Ok(new
            {
                success = true,
                data = new
                {
                    url = _configuration["LIVEKIT_PUBLIC_URL"] ?? _livekitService.LivekitUrl,
                    token,
                    identity,
                    hostIdentity,
                    expiresAt = expiresAt.ToString("O")
                },
                error = (object?)null
            });
        }

        [HttpPost("kick-agent")]
        public async Task<IActionResult> KickAgent([FromBody] KickAgentRequest request)
        {
            if (!User.HasClaim("agent", "true")) return Forbid();
            if (string.IsNullOrWhiteSpace(request?.Identity))
                return BadRequest(Error("VALIDATION_ERROR", "identity is required"));

            var active = await _livestreamRepository.GetActiveLivestreamsAsync();
            var kicked = await _livekitService.KickParticipantFromRoomsAsync(active.Select(l => l.LivekitRoomId), request.Identity);

            return Ok(new
            {
                success = true,
                data = new { identity = request.Identity, kickedRooms = kicked },
                error = (object?)null
            });
        }

        private static object Error(string code, string message) =>
            new { success = false, data = (object?)null, error = new { code, message } };
    }
}
