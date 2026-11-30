using System.IdentityModel.Tokens.Jwt;
using System.Net;
using Microsoft.Extensions.Configuration;
using ShopService.Application.Services;
using Xunit;

public class AccountClientTokenTests
{
    private sealed class Capture : HttpMessageHandler
    {
        public HttpRequestMessage? Request;
        protected override Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken ct)
        {
            Request = request;
            return Task.FromResult(new HttpResponseMessage(HttpStatusCode.OK));
        }
    }

    // Includes the RabbitMQ consumer, which has no user request to forward a token from.
    [Fact]
    public async Task Assigning_a_shop_sends_a_service_token()
    {
        var config = new ConfigurationBuilder().AddInMemoryCollection(new Dictionary<string, string?>
        {
            ["ServiceUrls:AccountService"] = "http://accounts",
            ["JwtSettings:SecretKey"] = new string('k', 64),
            ["JwtSettings:Issuer"] = "i",
            ["JwtSettings:Audience"] = "a"
        }).Build();
        var capture = new Capture();
        var accountId = Guid.NewGuid();

        await new AccountServiceClient(new HttpClient(capture), config).UpdateAccountShopInfoAsync(accountId, Guid.NewGuid());

        var token = new JwtSecurityTokenHandler().ReadJwtToken(capture.Request!.Headers.Authorization!.Parameter);
        Assert.Equal("true", token.Claims.Single(c => c.Type == "agent").Value);
        Assert.Equal(accountId.ToString(), token.Claims.Single(c => c.Type == "id").Value);
    }
}
