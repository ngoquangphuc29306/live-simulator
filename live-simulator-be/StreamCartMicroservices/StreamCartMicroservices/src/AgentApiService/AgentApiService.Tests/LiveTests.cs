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

    [Fact]
    public async Task ListLives_FiltersByStatusHostAndQuery()
    {
        using var api = new TestPlatform();
        var agent = await api.Connect();

        var both = await TestPlatform.Data(await agent.GetAsync("lives?status=live,scheduled"));
        var lives = both.GetProperty("lives").EnumerateArray().ToArray();
        Assert.Equal(2, lives.Length);
        Assert.Equal("live", lives[0].GetProperty("status").GetString());
        Assert.Equal("scheduled", lives[1].GetProperty("status").GetString());
        Assert.Equal(TestPlatform.HostId, lives[0].GetProperty("hostId").GetGuid());
        Assert.Equal("Lan Bếp KOC", lives[0].GetProperty("hostName").GetString());

        var upcoming = await TestPlatform.Data(await agent.GetAsync("lives?status=scheduled&q=flash"));
        var upcomingItem = Assert.Single(upcoming.GetProperty("lives").EnumerateArray());
        Assert.Equal(TestPlatform.UpcomingLiveId, upcomingItem.GetProperty("liveId").GetGuid());

        await TestPlatform.Error(await agent.GetAsync("lives?status=invalid"), HttpStatusCode.BadRequest, "INVALID_REQUEST");
    }

    [Fact]
    public async Task ListCreators_AggregatesHostsAndRequiresLiveReadScope()
    {
        using var api = new TestPlatform();
        var agent = await api.Connect();
        var data = await TestPlatform.Data(await agent.GetAsync("creators?q=Lan"));
        var creator = Assert.Single(data.GetProperty("creators").EnumerateArray());
        Assert.Equal(TestPlatform.HostId, creator.GetProperty("creatorId").GetGuid());
        Assert.Equal("host", creator.GetProperty("kind").GetString());
        Assert.Equal(1, creator.GetProperty("activeLiveCount").GetInt32());
        Assert.Equal(1, creator.GetProperty("upcomingLiveCount").GetInt32());

        var noRead = await api.Connect(["order"]);
        await TestPlatform.Error(await noRead.GetAsync("creators"), HttpStatusCode.Forbidden, "SCOPE_MISSING");
        await TestPlatform.Error(await noRead.GetAsync("lives"), HttpStatusCode.Forbidden, "SCOPE_MISSING");
        await TestPlatform.Error(await noRead.GetAsync("categories"), HttpStatusCode.Forbidden, "SCOPE_MISSING");
    }

    [Fact]
    public async Task ListCategories_ReturnsPlatformCategoriesAndFiltersByQuery()
    {
        using var api = new TestPlatform();
        var agent = await api.Connect();

        var allData = await TestPlatform.Data(await agent.GetAsync("categories"));
        var all = allData.GetProperty("categories").EnumerateArray().ToArray();
        Assert.Equal(3, all.Length);

        var filteredData = await TestPlatform.Data(await agent.GetAsync("categories?q=son"));
        var match = Assert.Single(filteredData.GetProperty("categories").EnumerateArray());
        Assert.Equal("Son môi", match.GetProperty("name").GetString());
        Assert.Equal("son-moi", match.GetProperty("slug").GetString());
    }
}
