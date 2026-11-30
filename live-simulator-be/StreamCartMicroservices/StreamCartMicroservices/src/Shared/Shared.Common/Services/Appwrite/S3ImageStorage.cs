using System.Text.RegularExpressions;
using Amazon.S3;
using Amazon.S3.Model;
using Microsoft.AspNetCore.Http;

namespace Shared.Common.Services.Appwrite
{
    // Images in a private S3 bucket, served back by the platform at /api/image/file/{name}.
    // shortcut: keeps the IAppwriteService name so callers stay as they are; rename after the contest.
    public class S3ImageStorage : IAppwriteService
    {
        private const long MaxBytes = 5 * 1024 * 1024;

        private static readonly Dictionary<string, string> Extensions = new(StringComparer.OrdinalIgnoreCase)
        {
            ["image/jpeg"] = "jpg", ["image/png"] = "png", ["image/webp"] = "webp", ["image/gif"] = "gif"
        };

        private readonly IAmazonS3 _s3;
        private readonly string _bucket;
        private readonly string _publicBaseUrl;

        public S3ImageStorage(IAmazonS3 s3, string bucket, string publicBaseUrl)
        {
            _s3 = s3;
            _bucket = bucket;
            _publicBaseUrl = publicBaseUrl.TrimEnd('/');
        }

        public static bool IsImageName(string name) => Regex.IsMatch(name, @"\A[0-9a-f]{32}\.(jpg|png|webp|gif)\z");

        public async Task<string> UploadImage(IFormFile image)
        {
            if (image == null || image.Length == 0 || image.Length > MaxBytes ||
                !Extensions.TryGetValue(image.ContentType ?? "", out var extension))
                throw new ArgumentException("Only JPEG, PNG, WebP or GIF images up to 5 MB are accepted");

            // The visitor's file name is never used: it could be anything.
            var name = $"{Guid.NewGuid():N}.{extension}";
            using var stream = image.OpenReadStream();
            await _s3.PutObjectAsync(new PutObjectRequest
            {
                BucketName = _bucket, Key = name, InputStream = stream, ContentType = image.ContentType
            }, default);
            return $"{_publicBaseUrl}/api/image/file/{name}";
        }

        /// <summary>The stored picture and its content type, or null when there is none by that name.</summary>
        public async Task<(Stream Content, string ContentType)?> Read(string name, CancellationToken ct)
        {
            if (!IsImageName(name)) return null;
            try
            {
                var found = await _s3.GetObjectAsync(_bucket, name, ct);
                return (found.ResponseStream, found.Headers.ContentType);
            }
            catch (AmazonS3Exception e) when (e.StatusCode == System.Net.HttpStatusCode.NotFound)
            {
                return null;
            }
        }
    }
}
