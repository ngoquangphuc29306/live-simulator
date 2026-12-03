using System.Net;
using System.Net.Http.Json;
using Xunit;

namespace AgentApiService.Tests;

public class ReauthorizationTests
{
    [Fact]
    public async Task ConsentRotatesOnlyThePresentedGrantAndKeepsItsOrderIdentity()
    {
        using var api = new TestPlatform();
        using var original = await api.Connect();
        var grantId = await api.GrantId();
        using var independent = await api.Connect();
        var code = await api.Authorize(scopes: ["live.read"], orderLimit: 1);
        var data = await TestPlatform.Data(await original.PostAsJsonAsync("grants/exchange",
            new { code, clientSecret = TestPlatform.Secret }));
        using var replacement = api.AgentClient(data.GetProperty("grantToken").GetString()!);
        await TestPlatform.Error(await original.GetAsync("me"), HttpStatusCode.Unauthorized, "GRANT_INVALID");
        Assert.True((await independent.GetAsync("me")).IsSuccessStatusCode);
        var me = await TestPlatform.Data(await replacement.GetAsync("me"));
        Assert.Equal(1, me.GetProperty("limits").GetProperty("maxOrdersPerDay").GetInt32());
        Assert.Single(me.GetProperty("scopes").EnumerateArray());
        var grants = await TestPlatform.Data(await api.Customer.GetAsync("connect/grants"));
        Assert.Equal(2, grants.GetProperty("grants").GetArrayLength());
        Assert.Contains(grants.GetProperty("grants").EnumerateArray(), g =>
            g.GetProperty("grantId").GetGuid() == grantId && g.GetProperty("scopes").GetArrayLength() == 1);
    }

    [Fact]
    public async Task ConsentFromAnotherAccountCannotReplaceOrCreateAGrant()
    {
        using var api = new TestPlatform();
        using var original = await api.Connect();
        using var other = api.User(account: Guid.NewGuid());
        var code = await api.Authorize(other);
        await TestPlatform.Error(await original.PostAsJsonAsync("grants/exchange",
            new { code, clientSecret = TestPlatform.Secret }), HttpStatusCode.BadRequest, "INVALID_CODE");
        Assert.True((await original.GetAsync("me")).IsSuccessStatusCode);
        var grants = await TestPlatform.Data(await other.GetAsync("connect/grants"));
        Assert.Empty(grants.GetProperty("grants").EnumerateArray());
    }

    [Fact]
    public async Task ConcurrentConsentFormsCannotBothReplaceTheSameCredentials()
    {
        using var api = new TestPlatform();
        using var original = await api.Connect();
        var first = await api.Authorize();
        var second = await api.Authorize();
        var results = await Task.WhenAll(new[] { first, second }.Select(code =>
            original.PostAsJsonAsync("grants/exchange", new { code, clientSecret = TestPlatform.Secret })));
        Assert.Single(results, r => r.IsSuccessStatusCode);
        await TestPlatform.Error(Assert.Single(results, r => !r.IsSuccessStatusCode),
            HttpStatusCode.BadRequest, "INVALID_CODE");
        Assert.NotEqual(Guid.Empty, await api.GrantId());
    }

    [Fact]
    public async Task RevocationDuringConsentCannotReviveTheGrant()
    {
        using var api = new TestPlatform();
        using var original = await api.Connect();
        var code = await api.Authorize();
        var grant = await api.GrantId();
        Assert.True((await api.Customer.DeleteAsync($"connect/grants/{grant}")).IsSuccessStatusCode);
        await TestPlatform.Error(await original.PostAsJsonAsync("grants/exchange",
            new { code, clientSecret = TestPlatform.Secret }), HttpStatusCode.BadRequest, "INVALID_CODE");
        await TestPlatform.Error(await original.GetAsync("me"), HttpStatusCode.Unauthorized, "GRANT_REVOKED");
        Assert.Equal(grant, await api.GrantId());
    }
}
