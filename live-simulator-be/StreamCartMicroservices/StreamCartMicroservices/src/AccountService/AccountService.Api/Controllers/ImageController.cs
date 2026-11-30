using AccountService.Application.Commands.ImageCommand;
using MediatR;
using Microsoft.AspNetCore.Authorization;
using Microsoft.Extensions.DependencyInjection;
using Shared.Common.Services.Appwrite;
using Microsoft.AspNetCore.Http;
using Microsoft.AspNetCore.Mvc;

namespace AccountService.Api.Controllers
{
    [Route("api/image")]
    [ApiController]
    public class ImageController : ControllerBase
    {
        private readonly IMediator _mediator;
        public ImageController(IMediator mediator)
        {
            _mediator = mediator;
        }


        [Authorize]
        [HttpPost("upload")]
        [RequestSizeLimit(6 * 1024 * 1024)]
        public async Task<IActionResult> Upload([FromForm] UploadImageCommand file)
        {
            if (file.Image == null || file.Image.Length == 0)
                return BadRequest("No file provided.");

            
            try
            {
                var url = await _mediator.Send(file);
                return Ok(new { imageUrl = url });
            }
            catch (ArgumentException e)
            {
                return BadRequest(e.Message);
            }
        }

        [AllowAnonymous]
        [HttpGet("file/{name}")]
        public async Task<IActionResult> Read(string name, CancellationToken ct)
        {
            var storage = HttpContext.RequestServices.GetService<S3ImageStorage>();
            var image = storage == null ? null : await storage.Read(name, ct);
            if (image == null) return NotFound();
            // A name is never reused, so browsers may keep the picture.
            Response.Headers.CacheControl = "public, max-age=31536000, immutable";
            Response.Headers.XContentTypeOptions = "nosniff";
            return File(image.Value.Content, image.Value.ContentType);
        }
    }
}