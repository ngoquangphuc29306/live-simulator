using Amazon.S3;
using Amazon.S3.Model;
using Microsoft.AspNetCore.Http;
using Moq;
using Shared.Common.Services.Appwrite;
using Xunit;

// Images live in a private bucket and are read back through the platform, under a name we make up.
public class S3ImageStorageTests
{
    private readonly Mock<IAmazonS3> _s3 = new();
    private PutObjectRequest? _put;

    public S3ImageStorageTests() =>
        _s3.Setup(s => s.PutObjectAsync(It.IsAny<PutObjectRequest>(), default))
            .Callback<PutObjectRequest, CancellationToken>((r, _) => _put = r)
            .ReturnsAsync(new PutObjectResponse());

    private S3ImageStorage Storage() => new(_s3.Object, "bucket-x", "https://shop.test/");

    private static IFormFile File(string type, int bytes = 10, string name = "../../evil.sh") =>
        new FormFile(new MemoryStream(new byte[bytes]), 0, bytes, "Image", name)
        { Headers = new HeaderDictionary(), ContentType = type };

    [Theory]
    [InlineData("image/jpeg", "jpg")]
    [InlineData("image/png", "png")]
    [InlineData("image/webp", "webp")]
    [InlineData("image/gif", "gif")]
    public async Task Stores_under_a_new_name_and_returns_the_platform_address(string type, string extension)
    {
        var url = await Storage().UploadImage(File(type));

        Assert.Equal("bucket-x", _put!.BucketName);
        Assert.Matches($"^[0-9a-f]{{32}}\\.{extension}$", _put.Key);
        Assert.Equal(type, _put.ContentType);
        Assert.Equal($"https://shop.test/api/image/file/{_put.Key}", url);
        Assert.True(S3ImageStorage.IsImageName(_put.Key));
    }

    [Theory]
    [InlineData("text/html", 10)]
    [InlineData("image/svg+xml", 10)]
    [InlineData("image/png", 0)]
    [InlineData("image/png", 5 * 1024 * 1024 + 1)]
    public async Task Refuses_what_is_not_a_small_picture(string type, int bytes)
    {
        await Assert.ThrowsAsync<ArgumentException>(() => Storage().UploadImage(File(type, bytes)));
        Assert.Null(_put);
    }

    [Theory]
    [InlineData("../secret")]
    [InlineData("a.png")]
    [InlineData("0123456789abcdef0123456789abcdef.svg")]
    [InlineData("0123456789abcdef0123456789abcdef.png\n")]
    public void Only_names_it_made_up_can_be_read(string name) => Assert.False(S3ImageStorage.IsImageName(name));
}
