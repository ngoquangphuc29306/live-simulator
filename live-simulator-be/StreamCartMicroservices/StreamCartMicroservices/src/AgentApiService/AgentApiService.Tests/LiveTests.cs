using System.Net;
using System.Net.Http.Json;
using Xunit;

namespace AgentApiService.Tests;

public class LiveTests
{
    [Fact]
    public async Task Resolve_LiveUrl()
    {
        using var api = new TestPlatform();
        var agent = await api.Connect();
        var data = await TestPlatform.Data(await agent.PostAsJsonAsync("links/resolve",
            new { url = $"https://platform.test/live/{TestPlatform.LiveId}?test=1" }));
        Assert.Equal("live", data.GetProperty("type").GetString());
        Assert.Equal(TestPlatform.LiveId, data.GetProperty("liveId").GetGuid());
        Assert.Equal(TestPlatform.ShopId, data.GetProperty("shopId").GetGuid());
    }

    [Fact]
    public async Task Resolve_StoreUrl()
    {
        using var api = new TestPlatform();
        var agent = await api.Connect();
        var data = await TestPlatform.Data(await agent.PostAsJsonAsync("links/resolve",
            new { url = $"/store/{TestPlatform.ShopId}" }));
        Assert.Equal("shop", data.GetProperty("type").GetString());
        Assert.Equal(TestPlatform.ShopId, data.GetProperty("shopId").GetGuid());
        Assert.Null(data.GetProperty("liveId").GetString());
        Assert.Null(data.GetProperty("status").GetString());
    }

    [Fact]
    public async Task Resolve_Garbage_Is400()
    {
        using var api = new TestPlatform();
        var agent = await api.Connect();
        await TestPlatform.Error(await agent.PostAsJsonAsync("links/resolve", new { url = "not-a-link" }),
            HttpStatusCode.BadRequest, "UNSUPPORTED_LINK");
    }

    [Fact]
    public async Task Comment_TruncatedTo300()
    {
        using var api = new TestPlatform();
        var agent = await api.Connect();
        var data = await TestPlatform.Data(await api.Comment(agent, "ask:1", new string('a', 299) + "\U0001F916tail"));
        Assert.Equal(new string('a', 299) + "\U0001F916", Assert.Single(api.Downstream.Comments).Text);
        Assert.Equal("\U0001F916 Buyer (Agent)", data.GetProperty("displayName").GetString());
    }

    [Fact]
    public async Task Comment_ThirdInAMinute_Is429()
    {
        using var api = new TestPlatform();
        var agent = await api.Connect();
        var secondGrant = await api.Connect();
        Assert.True((await api.Comment(agent, "ask:1")).IsSuccessStatusCode);
        Assert.True((await api.Comment(agent, "ask:2")).IsSuccessStatusCode);
        await TestPlatform.Error(await api.Comment(secondGrant, "ask:3"), HttpStatusCode.TooManyRequests, "RATE_LIMITED");
        Assert.Equal(2, api.Downstream.Comments.Count);
    }
}
