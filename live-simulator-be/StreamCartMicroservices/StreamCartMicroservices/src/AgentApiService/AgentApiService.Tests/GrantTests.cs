using System.Net;
using System.Text.Json;
using Xunit;

namespace AgentApiService.Tests;

public class GrantTests
{
    [Fact]
    public async Task Exchange_CodeUsedTwice_SecondIs400()
    {
        using var api = new TestPlatform();
        var code = await api.Authorize();
        var grant = await api.Exchange(code);
        Assert.Equal(api.Clock.GetUtcNow().AddDays(7).UtcDateTime,
            (await TestPlatform.Data(grant)).GetProperty("expiresAt").GetDateTime());
        await TestPlatform.Error(await api.Exchange(code), HttpStatusCode.BadRequest, "INVALID_CODE");
    }

    [Fact]
    public async Task Exchange_SameCodeInParallel_OnlyOneSucceeds()
    {
        using var api = new TestPlatform();
        var code = await api.Authorize();
        var responses = await Task.WhenAll(api.Exchange(code), api.Exchange(code));
        Assert.Single(responses, r => r.IsSuccessStatusCode);
        await TestPlatform.Error(Assert.Single(responses, r => !r.IsSuccessStatusCode),
            HttpStatusCode.BadRequest, "INVALID_CODE");
    }

    [Fact]
    public async Task Exchange_ExpiredAfter5Minutes_Is400()
    {
        using var api = new TestPlatform();
        var code = await api.Authorize();
        api.Clock.Advance(TimeSpan.FromMinutes(5));
        await TestPlatform.Error(await api.Exchange(code), HttpStatusCode.BadRequest, "INVALID_CODE");
    }

    [Fact]
    public async Task Exchange_WrongApp_Is400()
    {
        using var api = new TestPlatform();
        var code = await api.Authorize();
        await api.RegisterOtherApp();
        await TestPlatform.Error(await api.Exchange(code, "other"), HttpStatusCode.BadRequest, "INVALID_CODE");
        Assert.True((await api.Exchange(code)).IsSuccessStatusCode);
    }

    [Fact]
    public async Task Authorize_RedirectsOnlyToRegisteredUri()
    {
        using var api = new TestPlatform();
        var result = await TestPlatform.Data(await api.AuthorizeResponse());
        var redirect = new Uri(result.GetProperty("redirectUrl").GetString()!);
        Assert.Equal(TestPlatform.Redirect, redirect.GetLeftPart(UriPartial.Path));
        Assert.Contains("&state=a%26b", redirect.Query);
    }

    [Fact]
    public async Task Revoked_Grant_Is401_GRANT_REVOKED()
    {
        using var api = new TestPlatform();
        var agent = await api.Connect();
        Assert.True((await agent.GetAsync("me")).IsSuccessStatusCode);
        var grant = await api.GrantId();
        Assert.True((await api.Customer.DeleteAsync($"connect/grants/{grant}")).IsSuccessStatusCode);
        Assert.Equal($"agent-{grant}", api.Downstream.KickedIdentity);
        await TestPlatform.Error(await agent.GetAsync("me"), HttpStatusCode.Unauthorized, "GRANT_REVOKED");
    }

    [Fact]
    public async Task MissingScope_Is403()
    {
        using var api = new TestPlatform();
        var agent = await api.Connect(["live.read"]);
        await TestPlatform.Error(await agent.GetAsync("me/addresses/default"), HttpStatusCode.Forbidden, "SCOPE_MISSING");
    }

    [Fact]
    public async Task Authorize_NonCustomer_Is403()
    {
        using var api = new TestPlatform();
        Assert.Equal(HttpStatusCode.Forbidden, (await api.AuthorizeResponse(api.User("Seller"))).StatusCode);
    }

    [Fact]
    public async Task Expired_Grant_Is401_GRANT_EXPIRED()
    {
        using var api = new TestPlatform();
        var agent = await api.Connect();
        api.Clock.Advance(TimeSpan.FromDays(7));
        await TestPlatform.Error(await agent.GetAsync("me"), HttpStatusCode.Unauthorized, "GRANT_EXPIRED");
    }
}
