using System.Net;
using System.Text.Json;
using AgentApiService.Application;
using Xunit;

namespace AgentApiService.Tests;

public class OrderTests
{
    internal static string Op(int i = 1) => $"order:task-{i}:1";
    internal static PlaceOrderRequest Request(int i = 1, long total = 310_000, string payment = "COD", string? paymentTxId = null) =>
        new(Op(i), [new(TestPlatform.ProductId, 1)], null, payment, total, paymentTxId);
    internal static Task<HttpResponseMessage> Place(HttpClient agent, int i = 1, long total = 310_000, string payment = "COD", string? paymentTxId = null) =>
        TestPlatform.Send(agent, HttpMethod.Post, $"{TestPlatform.LivePath}/orders", Request(i, total, payment, paymentTxId), Op(i));
    internal static Task<HttpResponseMessage> ByOperation(HttpClient agent, int i = 1) =>
        agent.GetAsync($"orders/by-operation/{Op(i)}");

    [Fact]
    public async Task Order_SameOperationIdTwice_OneOrder()
    {
        using var api = new TestPlatform();
        var agent = await api.Connect();
        var first = await TestPlatform.Data(await Place(agent));
        var second = await TestPlatform.Data(await Place(agent));
        Assert.Equal(first.GetRawText(), second.GetRawText());
        Assert.Equal(1, api.Downstream.CheckoutCalls);
        Assert.Single(api.Downstream.Orders);
        Assert.Equal("SC-123", first.GetProperty("orderCode").GetString());
        Assert.Equal(TestPlatform.Start, first.GetProperty("createdAt").GetDateTime());
    }

    [Fact]
    public async Task Order_ExistingOperationReusesOrderAtDailyLimit()
    {
        using var api = new TestPlatform();
        var agent = await api.Connect(orderLimit: 1);
        var first = await TestPlatform.Data(await Place(agent));
        var second = await TestPlatform.Data(await TestPlatform.Send(agent, HttpMethod.Post,
            $"{TestPlatform.LivePath}/orders", Request(), "alternate-key"));
        Assert.Equal(first.GetProperty("orderId").GetGuid(), second.GetProperty("orderId").GetGuid());
        Assert.Equal(1, api.Downstream.CheckoutCalls);
    }

    [Fact]
    public async Task Order_StaleInProgressKey_IsReprocessed()
    {
        using var api = new TestPlatform();
        var agent = await api.Connect();
        var entered = NewSignal();
        var finish = NewSignal();
        api.Downstream.CheckoutOverride = async (request, ct) =>
        {
            if (entered.TrySetResult())
            {
                await finish.Task.WaitAsync(TimeSpan.FromSeconds(5), ct);
                throw ApiException.Unavailable();
            }
            return api.Downstream.Place(request);
        };
        var first = Place(agent);
        await entered.Task.WaitAsync(TimeSpan.FromSeconds(5));
        try
        {
            api.Clock.Advance(TimeSpan.FromSeconds(60));
            Assert.True((await Place(agent)).IsSuccessStatusCode);
        }
        finally { finish.TrySetResult(); }
        Assert.Equal(HttpStatusCode.BadGateway, (await first).StatusCode);
        Assert.True((await Place(agent)).IsSuccessStatusCode);
        Assert.Equal(2, api.Downstream.CheckoutCalls);
        Assert.Single(api.Downstream.Orders);
    }

    [Fact]
    public async Task RateLimitedComment_IsNotStored_RetrySends()
    {
        using var api = new TestPlatform();
        var agent = await api.Connect();
        await TestPlatform.Data(await api.Comment(agent, "ask:1"));
        await TestPlatform.Data(await api.Comment(agent, "ask:2"));
        await TestPlatform.Error(await api.Comment(agent, "ask:3"), HttpStatusCode.TooManyRequests, "RATE_LIMITED");
        api.Clock.Advance(TimeSpan.FromMinutes(1));
        var retried = await TestPlatform.Data(await api.Comment(agent, "ask:3"));
        Assert.Equal(retried.GetRawText(), (await TestPlatform.Data(await api.Comment(agent, "ask:3"))).GetRawText());
        Assert.Equal(3, api.Downstream.Comments.Count);
    }

    [Fact]
    public async Task ByOperation_RecoversMissingOrderId()
    {
        using var api = new TestPlatform();
        var agent = await api.Connect();
        api.Downstream.CheckoutOverride = (request, _) =>
        {
            api.Downstream.Place(request);
            throw ApiException.Unavailable();
        };
        await TestPlatform.Error(await Place(agent), HttpStatusCode.BadGateway, "DOWNSTREAM_UNAVAILABLE");
        var recovered = await TestPlatform.Data(await ByOperation(agent));
        var order = await TestPlatform.Data(await agent.GetAsync($"orders/{recovered.GetProperty("orderId").GetGuid()}"));
        Assert.Equal(Op(), order.GetProperty("operationId").GetString());
    }

    [Fact]
    public async Task Order_PlacingCountsTowardDailyLimit()
    {
        using var api = new TestPlatform();
        var agent = await api.Connect(orderLimit: 1);
        var entered = NewSignal();
        var finish = NewSignal();
        api.Downstream.CheckoutOverride = async (request, ct) =>
        {
            entered.TrySetResult();
            await finish.Task.WaitAsync(TimeSpan.FromSeconds(5), ct);
            return api.Downstream.Place(request);
        };
        var first = Place(agent);
        await entered.Task.WaitAsync(TimeSpan.FromSeconds(5));
        try
        {
            await TestPlatform.Error(await Place(agent, 2), HttpStatusCode.Forbidden, "LIMIT_EXCEEDED");
            Assert.Equal(1, (await TestPlatform.Data(await agent.GetAsync("me"))).GetProperty("ordersToday").GetInt32());
        }
        finally { finish.TrySetResult(); }
        Assert.True((await first).IsSuccessStatusCode);
    }

    [Fact]
    public async Task ByOperation_OtherGrant_Is404()
    {
        using var api = new TestPlatform();
        var first = await api.Connect();
        var other = await api.Connect();
        var order = await TestPlatform.Data(await Place(first));
        await TestPlatform.Error(await ByOperation(other), HttpStatusCode.NotFound, "NOT_FOUND");
        await TestPlatform.Error(await other.GetAsync($"orders/{order.GetProperty("orderId").GetGuid()}"),
            HttpStatusCode.NotFound, "NOT_FOUND");
    }

    [Fact]
    public async Task Order_LiveEnded_Is409()
    {
        using var api = new TestPlatform();
        var agent = await api.Connect();
        api.Downstream.CheckoutOverride = (_, _) => throw new ApiException(409, "LIVE_ENDED", "Live ended");
        await TestPlatform.Error(await Place(agent), HttpStatusCode.Conflict, "LIVE_ENDED");
        await TestPlatform.Error(await Place(agent), HttpStatusCode.Conflict, "LIVE_ENDED");
        Assert.Equal(1, api.Downstream.CheckoutCalls);
        Assert.Equal(0, (await TestPlatform.Data(await agent.GetAsync("me"))).GetProperty("ordersToday").GetInt32());
    }

    [Fact]
    public async Task Order_RejectedOperationCannotBypassDailyLimit()
    {
        using var api = new TestPlatform();
        var agent = await api.Connect(orderLimit: 1);
        api.Downstream.CheckoutOverride = (_, _) => throw new ApiException(409, "NO_DEFAULT_ADDRESS", "No default address");
        await TestPlatform.Error(await Place(agent), HttpStatusCode.Conflict, "NO_DEFAULT_ADDRESS");
        api.Downstream.CheckoutOverride = null;
        await TestPlatform.Data(await Place(agent, 2));
        await TestPlatform.Error(await TestPlatform.Send(agent, HttpMethod.Post, $"{TestPlatform.LivePath}/orders",
            Request(), "alternate-key"), HttpStatusCode.NotFound, "NOT_FOUND");
        Assert.Single(api.Downstream.Orders);
    }

    [Fact]
    public async Task Order_SameIdempotencyKeyInParallel_SecondIs409InProgress()
    {
        using var api = new TestPlatform();
        var agent = await api.Connect();
        var entered = NewSignal();
        var finish = NewSignal();
        api.Downstream.CheckoutOverride = async (request, ct) =>
        {
            entered.TrySetResult();
            await finish.Task.WaitAsync(TimeSpan.FromSeconds(5), ct);
            return api.Downstream.Place(request);
        };
        var first = Place(agent);
        await entered.Task.WaitAsync(TimeSpan.FromSeconds(5));
        try { await TestPlatform.Error(await Place(agent), HttpStatusCode.Conflict, "IN_PROGRESS"); }
        finally { finish.TrySetResult(); }
        Assert.True((await first).IsSuccessStatusCode);
        Assert.Equal(1, api.Downstream.CheckoutCalls);
    }

    [Fact]
    public async Task Order_OverGrantMax_Is403()
    {
        using var api = new TestPlatform();
        var agent = await api.Connect();
        await TestPlatform.Error(await Place(agent, total: 2_000_001), HttpStatusCode.Forbidden, "LIMIT_EXCEEDED");
        Assert.Equal(0, api.Downstream.CheckoutCalls);
    }

    [Fact]
    public async Task Order_SixthOfDay_Is403()
    {
        using var api = new TestPlatform();
        var agent = await api.Connect();
        for (var i = 1; i <= 5; i++)
            await TestPlatform.Data(await Place(agent, i, total: 2_000_000));
        await TestPlatform.Error(await Place(agent, 6), HttpStatusCode.Forbidden, "LIMIT_EXCEEDED");
        api.Clock.Advance(TimeSpan.FromHours(15));
        Assert.Equal(0, (await TestPlatform.Data(await agent.GetAsync("me"))).GetProperty("ordersToday").GetInt32());
        Assert.True((await Place(agent, 7)).IsSuccessStatusCode);
    }

    [Fact]
    public async Task Order_NotCOD_Is403()
    {
        using var api = new TestPlatform();
        var agent = await api.Connect();
        await TestPlatform.Error(await Place(agent, payment: "BankTransfer"), HttpStatusCode.Forbidden, "PAYMENT_NOT_ALLOWED");
        await TestPlatform.Error(await Place(agent, i: 2, payment: "MoMo"), HttpStatusCode.Forbidden, "PAYMENT_NOT_ALLOWED");
        Assert.Equal(0, api.Downstream.CheckoutCalls);
    }

    [Fact]
    public async Task Order_MoMoDemoAllowed_PersistsMoMoAndPaidStatus()
    {
        using var api = new TestPlatform();
        var agent = await api.Connect(paymentMethods: ["COD", "MoMo"]);
        var data = await TestPlatform.Data(await Place(agent, payment: "MoMo", paymentTxId: "MOMO-DEMO-001"));
        Assert.Equal("MoMo", data.GetProperty("paymentMethod").GetString());
        Assert.Equal("Paid", data.GetProperty("paymentStatus").GetString());
        Assert.Equal("MOMO-DEMO-001", data.GetProperty("paymentTransactionId").GetString());
        var fetched = await TestPlatform.Data(await ByOperation(agent));
        Assert.Equal("MoMo", fetched.GetProperty("paymentMethod").GetString());
        Assert.Equal("Paid", fetched.GetProperty("paymentStatus").GetString());
    }

    [Fact]
    public async Task Order_RequestWithAddressId_IsIgnored()
    {
        using var api = new TestPlatform();
        var agent = await api.Connect();
        api.Downstream.CheckoutOverride = (request, _) =>
        {
            Assert.DoesNotContain("address", JsonSerializer.Serialize(request, WireJson.Options), StringComparison.OrdinalIgnoreCase);
            return Task.FromResult(api.Downstream.Place(request));
        };
        var order = Request();
        var body = new { order.OperationId, order.Items, order.VoucherCode, order.PaymentMethod, order.ExpectedTotal, addressId = Guid.NewGuid() };
        Assert.True((await TestPlatform.Send(agent, HttpMethod.Post, $"{TestPlatform.LivePath}/orders", body, Op())).IsSuccessStatusCode);
        Assert.Equal(1, api.Downstream.CheckoutCalls);
    }

    private static Task<HttpResponseMessage> Cancel(HttpClient agent, Guid order, string? key = "cancel:1") =>
        TestPlatform.Send(agent, HttpMethod.Post, $"orders/{order}/cancel", new { reason = "Buyer cancelled" }, key);

    private static async Task<Guid> Placed(HttpClient agent) =>
        (await TestPlatform.Data(await Place(agent))).GetProperty("orderId").GetGuid();

    [Fact]
    public async Task Cancel_OwnOrder_ReturnsCancelledOnce()
    {
        using var api = new TestPlatform();
        var agent = await api.Connect();
        var id = await Placed(agent);

        var first = await TestPlatform.Data(await Cancel(agent, id));
        var replay = await TestPlatform.Data(await Cancel(agent, id));

        Assert.Equal(id, first.GetProperty("orderId").GetGuid());
        Assert.Equal("Cancelled", first.GetProperty("status").GetString());
        Assert.Equal("Cancelled", replay.GetProperty("status").GetString());
        Assert.Equal((id, "Buyer cancelled"), Assert.Single(api.Downstream.Cancelled));
    }

    [Fact]
    public async Task Cancel_AnotherGrantsOrder_Is404AndNothingIsCancelled()
    {
        using var api = new TestPlatform();
        var first = await api.Connect();
        var other = await api.Connect();
        var id = await Placed(first);

        await TestPlatform.Error(await Cancel(other, id), HttpStatusCode.NotFound, "NOT_FOUND");
        await TestPlatform.Error(await Cancel(first, Guid.NewGuid(), "cancel:2"), HttpStatusCode.NotFound, "NOT_FOUND");
        Assert.Empty(api.Downstream.Cancelled);
    }

    [Fact]
    public async Task Cancel_ShippedOrder_Is409()
    {
        using var api = new TestPlatform();
        var agent = await api.Connect();
        var id = await Placed(agent);
        api.Downstream.CancelError = new ApiException(409, "ORDER_NOT_CANCELLABLE", "Shipped");

        await TestPlatform.Error(await Cancel(agent, id), HttpStatusCode.Conflict, "ORDER_NOT_CANCELLABLE");
    }

    [Fact]
    public async Task Cancel_NeedsTheOrderScopeAndAKey()
    {
        using var api = new TestPlatform();
        var agent = await api.Connect();
        var id = await Placed(agent);
        var readOnly = await api.Connect(["live.read"]);

        await TestPlatform.Error(await Cancel(readOnly, id), HttpStatusCode.Forbidden, "SCOPE_MISSING");
        await TestPlatform.Error(await Cancel(agent, id, null), HttpStatusCode.BadRequest, "IDEMPOTENCY_KEY_REQUIRED");
        Assert.Empty(api.Downstream.Cancelled);
    }

    [Fact]
    public async Task Idempotency_KeyWithDifferentBody_Is422()
    {
        using var api = new TestPlatform();
        var agent = await api.Connect();
        await TestPlatform.Data(await api.Comment(agent, "ask:1", "one"));
        await TestPlatform.Error(await api.Comment(agent, "ask:1", "two"),
            HttpStatusCode.UnprocessableEntity, "IDEMPOTENCY_KEY_REUSED");
        Assert.Single(api.Downstream.Comments);
    }

    [Fact]
    public async Task Idempotency_MissingKey_Is400()
    {
        using var api = new TestPlatform();
        var agent = await api.Connect();
        await TestPlatform.Error(await api.Comment(agent, null), HttpStatusCode.BadRequest, "IDEMPOTENCY_KEY_REQUIRED");
        Assert.Empty(api.Downstream.Comments);
    }

    private static TaskCompletionSource NewSignal() => new(TaskCreationOptions.RunContinuationsAsynchronously);
}
