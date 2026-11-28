using System.Net;
using System.Text.Json;
using AgentApiService.Application;
using AgentApiService.Infrastructure.Events;
using Microsoft.Extensions.DependencyInjection;
using Xunit;

namespace AgentApiService.Tests;

public class EventTests
{
    [Fact]
    public async Task Replay_FromCursor_SendsOnlyNewer()
    {
        using var api = new TestPlatform();
        var agent = await api.Connect();
        await Cursor(agent);
        ChangePrice(api, 300_000, 2);
        var cursor = await Cursor(agent);
        ChangePrice(api, 320_000, 3);
        var newest = await Cursor(agent);
        using var stream = await Open(agent, cursor);
        var evt = await stream.Read();
        Assert.Equal(newest, evt.GetProperty("cursor").GetString());
        Assert.Equal(320_000, evt.GetProperty("payload").GetProperty("item").GetProperty("price").GetInt64());
    }

    [Fact]
    public async Task CursorFromOtherEpoch_Is410()
    {
        using var api = new TestPlatform();
        var agent = await api.Connect();
        var cursor = await Cursor(agent);
        var old = cursor[0] == 'a' ? "bbbbbb:0" : "aaaaaa:0";
        await TestPlatform.Error(await agent.GetAsync($"{TestPlatform.LivePath}/events?cursor={old}"),
            HttpStatusCode.Gone, "CURSOR_EXPIRED");
    }

    [Fact]
    public async Task Snapshot_IsPollerBaseline_NoChangeLostBeforeFirstPoll()
    {
        using var api = new TestPlatform();
        var agent = await api.Connect();
        var cursor = await Cursor(agent);
        ChangePrice(api, 300_000, 2);
        using var stream = await Open(agent, cursor);
        await Poll(api);
        var evt = await stream.Read();
        Assert.Equal("LIVE_PRODUCT_CHANGED", evt.GetProperty("type").GetString());
        Assert.Equal("price", evt.GetProperty("payload").GetProperty("changed")[0].GetString());
    }

    [Fact]
    public async Task PinMovesFromAToB_IsTwoEvents()
    {
        using var api = new TestPlatform();
        var agent = await api.Connect();
        using var stream = await Open(agent, await Cursor(agent));
        api.Downstream.Items = api.Downstream.Items.Select(p => p with { IsPinned = !p.IsPinned, Version = 2 }).ToArray();
        await Poll(api);
        var first = await stream.Read();
        var second = await stream.Read();
        Assert.Equal(TestPlatform.ProductId, AssertPinChange(first, false));
        Assert.Equal(TestPlatform.ProductId2, AssertPinChange(second, true));
    }

    [Fact]
    public async Task GrantEvent_NotSentToOtherGrant()
    {
        using var api = new TestPlatform();
        var owner = await api.Connect();
        var other = await api.Connect();
        await TestPlatform.Data(await OrderTests.Place(owner));
        using var stream = await Open(owner, await Cursor(owner));
        using var otherStream = await Open(other, await Cursor(other));
        await Poll(api);
        api.Downstream.Orders[OrderTests.Op()] = api.Downstream.Orders[OrderTests.Op()] with { Status = "Cancelled" };
        await Poll(api);
        var evt = await stream.Read();
        Assert.Equal("ORDER_STATUS_CHANGED", evt.GetProperty("type").GetString());
        Assert.Equal("Pending", evt.GetProperty("payload").GetProperty("oldStatus").GetString());
        Assert.Equal("Cancelled", evt.GetProperty("payload").GetProperty("newStatus").GetString());
        ChangePrice(api, 310_000, 2);
        await Poll(api);
        Assert.Equal("LIVE_PRODUCT_CHANGED", (await otherStream.Read()).GetProperty("type").GetString());
    }

    [Fact]
    public async Task TargetedVoucher_NotInLiveLog()
    {
        using var api = new TestPlatform();
        var owner = await api.Connect();
        var reader = await api.Connect(user: api.User(account: Guid.NewGuid()));
        var baseline = await Cursor(owner);
        using var ownerStream = await Open(owner, baseline);
        using var readerStream = await Open(reader, baseline);
        api.Downstream.Vouchers = [Voucher(TestPlatform.AccountId), Voucher(null, Guid.NewGuid())];
        await Poll(api);
        var publicEvent = await ownerStream.Read();
        Assert.Null(publicEvent.GetProperty("payload").GetProperty("voucher").GetProperty("inWallet").GetString());
        var privateEvent = await ownerStream.Read();
        Assert.Equal("LIVE_VOUCHER_STARTED", privateEvent.GetProperty("type").GetString());
        Assert.Null(privateEvent.GetProperty("cursor").GetString());
        Assert.True(privateEvent.GetProperty("payload").GetProperty("voucher").GetProperty("inWallet").GetBoolean());
        Assert.Equal(publicEvent.GetRawText(), (await readerStream.Read()).GetRawText());
        var other = await TestPlatform.Data(await reader.GetAsync($"{TestPlatform.LivePath}/snapshot"));
        Assert.Null(Assert.Single(other.GetProperty("vouchers").EnumerateArray()).GetProperty("targetAccountId").GetString());

        api.Downstream.Vouchers = api.Downstream.Vouchers.Where(v => v.TargetAccountId is null).ToArray();
        await Poll(api);
        var ended = await ownerStream.Read();
        Assert.Equal("LIVE_VOUCHER_ENDED", ended.GetProperty("type").GetString());
        Assert.Equal(TestPlatform.VoucherId, ended.GetProperty("payload").GetProperty("voucherId").GetGuid());
        Assert.True(ended.GetProperty("payload").GetProperty("voucher").GetProperty("inWallet").GetBoolean());
        Assert.Equal(publicEvent.GetProperty("cursor").GetString(), await Cursor(reader));
    }

    [Fact]
    public async Task GrantEvent_NotReplayed()
    {
        using var api = new TestPlatform();
        var agent = await api.Connect();
        var cursor = await Cursor(agent);
        using (var stream = await Open(agent, cursor))
        {
            api.Downstream.Vouchers = [Voucher(TestPlatform.AccountId)];
            await Poll(api);
            Assert.Equal("LIVE_VOUCHER_STARTED", (await stream.Read()).GetProperty("type").GetString());
        }
        ChangePrice(api, 310_000, 2);
        await Cursor(agent);
        using var next = await Open(agent, cursor);
        Assert.Equal("LIVE_PRODUCT_CHANGED", (await next.Read()).GetProperty("type").GetString());
        api.Downstream.Vouchers = [];
        await Poll(api);
        Assert.Equal("LIVE_VOUCHER_ENDED", (await next.Read()).GetProperty("type").GetString());
    }

    [Fact]
    public async Task Revoke_DuringStream_EmitsGrantRevokedAndCloses()
    {
        using var api = new TestPlatform();
        var agent = await api.Connect();
        var grant = await api.GrantId();
        using var stream = await Open(agent, await Cursor(agent));
        await TestPlatform.Data(await api.Customer.DeleteAsync($"connect/grants/{grant}"));
        var evt = await stream.Read();
        Assert.Equal("GRANT_REVOKED", evt.GetProperty("type").GetString());
        Assert.Equal(grant, evt.GetProperty("payload").GetProperty("grantId").GetGuid());
        Assert.Null(await stream.ReadLine());
    }

    [Fact]
    public async Task MediaToken_UsesGrantIdentityAndPublicUrl()
    {
        using var api = new TestPlatform();
        var agent = await api.Connect();
        var grant = await api.GrantId();
        var token = await TestPlatform.Data(await agent.GetAsync($"{TestPlatform.LivePath}/media-token"));
        Assert.Equal($"agent-{grant}", api.Downstream.ListenIdentity);
        Assert.Equal($"agent-{grant}", token.GetProperty("identity").GetString());
        Assert.Equal("wss://public.test", token.GetProperty("url").GetString());
        Assert.Equal(TestPlatform.Start.AddMinutes(10), token.GetProperty("expiresAt").GetDateTime());
    }

    [Fact]
    public async Task MediaToken_LiveNotStarted_Is409()
    {
        using var api = new TestPlatform();
        var agent = await api.Connect();
        api.Downstream.ListenError = new(409, "LIVE_NOT_STARTED", "Live not started");
        await TestPlatform.Error(await agent.GetAsync($"{TestPlatform.LivePath}/media-token"), HttpStatusCode.Conflict, "LIVE_NOT_STARTED");
    }

    internal static void ChangePrice(TestPlatform api, long price, long version) =>
        api.Downstream.Items = [api.Downstream.Items[0] with { Price = price, Version = version }, api.Downstream.Items[1]];

    internal static Voucher Voucher(Guid? account, Guid? voucherId = null) =>
        new(voucherId ?? TestPlatform.VoucherId, "TEST100", "FixedAmount", 100_000, null, 0,
            TestPlatform.Start, TestPlatform.Start.AddHours(1), 10, TestPlatform.LiveId, account, true);

    internal static async Task<string> Cursor(HttpClient agent) =>
        (await TestPlatform.Data(await agent.GetAsync($"{TestPlatform.LivePath}/snapshot"))).GetProperty("cursor").GetString()!;

    internal static Task Poll(TestPlatform api) => api.Services.GetRequiredService<LivePoller>().PollOnce(TestPlatform.LiveId, default);

    internal static async Task<EventStream> Open(HttpClient agent, string cursor)
    {
        using var deadline = new CancellationTokenSource(TimeSpan.FromSeconds(8));
        var response = await agent.GetAsync($"{TestPlatform.LivePath}/events?cursor={cursor}",
            HttpCompletionOption.ResponseHeadersRead, deadline.Token);
        Assert.Equal(HttpStatusCode.OK, response.StatusCode);
        Assert.Equal("text/event-stream", response.Content.Headers.ContentType?.MediaType);
        return new(response, new StreamReader(await response.Content.ReadAsStreamAsync(deadline.Token)));
    }

    private static Guid AssertPinChange(JsonElement evt, bool pinned)
    {
        Assert.Equal("LIVE_PRODUCT_CHANGED", evt.GetProperty("type").GetString());
        var payload = evt.GetProperty("payload");
        Assert.Equal("isPinned", Assert.Single(payload.GetProperty("changed").EnumerateArray()).GetString());
        Assert.Equal(pinned, payload.GetProperty("item").GetProperty("isPinned").GetBoolean());
        return payload.GetProperty("item").GetProperty("liveProductId").GetGuid();
    }

    internal sealed class EventStream(HttpResponseMessage response, StreamReader reader) : IDisposable
    {
        public async Task<string?> ReadLine() => await reader.ReadLineAsync().WaitAsync(TimeSpan.FromSeconds(8));

        public async Task<JsonElement> Read()
        {
            string? line;
            do { line = await ReadLine(); }
            while (line is not null && !line.StartsWith("data: ", StringComparison.Ordinal));
            Assert.NotNull(line);
            Assert.Equal("", await ReadLine());
            return JsonSerializer.Deserialize<JsonElement>(line[6..]);
        }

        public void Dispose()
        {
            reader.Dispose();
            response.Dispose();
        }
    }
}
