using System.Net;
using System.Net.Http.Json;
using System.Text.Json;
using AgentApiService.Application;
using Xunit;

namespace AgentApiService.Tests;

public class ContractTests
{
    [Fact]
    public async Task ContractShape_MatchesExamples()
    {
        using var api = new TestPlatform();
        using var contract = JsonDocument.Parse(await File.ReadAllTextAsync(Path.Combine(AppContext.BaseDirectory, "agent-api-examples.json")));
        var root = contract.RootElement;
        Assert.Equal("1.4.0", root.GetProperty("meta").GetProperty("version").GetString());
        var connect = root.GetProperty("connect");
        var endpoints = root.GetProperty("endpoints");
        var events = root.GetProperty("events");
        var examples = events.GetProperty("liveExamples").EnumerateArray().Concat(events.GetProperty("grantExamples").EnumerateArray())
            .Append(events.GetProperty("liveStartedExample")).ToArray();
        var live = TestPlatform.LivePath;
        var liveProduct = TestPlatform.ProductId;
        var voucher = TestPlatform.VoucherId;

        await Check(connect, "POST /connect/authorize", api.AuthorizeResponse());
        var code = await api.Authorize();
        var grant = await Check(endpoints, "POST /grants/exchange", api.Exchange(code));
        var agent = api.AgentClient(grant.GetProperty("grantToken").GetString()!);
        await Check(endpoints, "POST /grants/exchange", api.Exchange(code), "errorExample");
        await Check(connect, "GET /connect/grants", api.Customer.GetAsync("connect/grants"));
        await Check(endpoints, "GET /me", agent.GetAsync("me"));
        await Check(endpoints, "POST /links/resolve", agent.PostAsJsonAsync("links/resolve", new { url = $"/live/{TestPlatform.LiveId}" }));
        await Check(endpoints, "POST /links/resolve", agent.PostAsJsonAsync("links/resolve", new { url = $"/store/{TestPlatform.ShopId}" }), "shopLinkResponse");
        await Check(endpoints, "GET /lives", agent.GetAsync("lives?status=live,scheduled"));
        await Check(endpoints, "GET /creators", agent.GetAsync("creators"));
        await Check(endpoints, "GET /lives/{liveId}", agent.GetAsync(live));
        var publicVoucher = EventTests.Voucher(null) with { InWallet = false };
        api.Downstream.Vouchers = [publicVoucher];
        await Check(endpoints, "GET /lives/{liveId}/snapshot", agent.GetAsync($"{live}/snapshot"));
        await Check(endpoints, "GET /lives/{liveId}/cart", agent.GetAsync($"{live}/cart"));
        await Check(endpoints, "GET /lives/{liveId}/products/{liveProductId}", agent.GetAsync($"{live}/products/{liveProduct}"));
        await Check(endpoints, "GET /lives/{liveId}/media-token", agent.GetAsync($"{live}/media-token"));
        await Check(endpoints, "POST /lives/{liveId}/comments", api.Comment(agent, "ask:1"));
        await Check(endpoints, "GET /lives/{liveId}/vouchers", agent.GetAsync($"{live}/vouchers"));
        api.Downstream.Vouchers = [publicVoucher, EventTests.Voucher(TestPlatform.AccountId, Guid.NewGuid())];
        await Check(endpoints, "GET /me/vouchers", agent.GetAsync("me/vouchers"));
        await Check(endpoints, "POST /me/vouchers/{voucherId}/claim",
            TestPlatform.Send(agent, HttpMethod.Post, $"me/vouchers/{voucher}/claim", null, "claim:1"));
        await Check(endpoints, "GET /me/addresses/default", agent.GetAsync("me/addresses/default"));
        api.Downstream.DefaultAddress = new(false, null, null);
        await Check(endpoints, "GET /me/addresses/default", agent.GetAsync("me/addresses/default"), "noAddressResponse");
        var added = await Check(endpoints, "POST /lives/{liveId}/my-cart/items",
            TestPlatform.Send(agent, HttpMethod.Post, $"{live}/my-cart/items", new OrderItem(liveProduct, 1), "cart:1"));
        var unchanged = await Check(endpoints, "POST /lives/{liveId}/my-cart/items",
            TestPlatform.Send(agent, HttpMethod.Post, $"{live}/my-cart/items", new OrderItem(liveProduct, 3), "cart:2"),
            "alreadyInCartResponse");
        Assert.False(unchanged.GetProperty("added").GetBoolean());
        Assert.Equal(1, unchanged.GetProperty("quantity").GetInt32());
        await Check(endpoints, "GET /lives/{liveId}/my-cart", agent.GetAsync($"{live}/my-cart"));
        await Check(endpoints, "DELETE /lives/{liveId}/my-cart/items/{itemId}",
            TestPlatform.Send(agent, HttpMethod.Delete, $"{live}/my-cart/items/{added.GetProperty("cartItemId").GetGuid()}", null, "uncart:1"));
        await Check(endpoints, "POST /lives/{liveId}/quote", agent.PostAsJsonAsync($"{live}/quote",
            new QuoteRequest([new(liveProduct, 1)], null)));
        var order = await Check(endpoints, "POST /lives/{liveId}/orders", OrderTests.Place(agent));
        await Check(endpoints, "GET /orders/by-operation/{operationId}", OrderTests.ByOperation(agent));
        await Check(endpoints, "GET /orders/by-operation/{operationId}", OrderTests.ByOperation(agent, 99), "notFoundExample");
        await Check(endpoints, "GET /orders/{orderId}", agent.GetAsync($"orders/{order.GetProperty("orderId").GetGuid()}"));
        await Check(endpoints, "POST /lives/{liveId}/orders", OrderTests.Place(agent, 2, total: 2_000_001), "limitExample");

        var expired = await agent.GetAsync($"{live}/events?cursor=expired:0");
        Assert.Equal(HttpStatusCode.Gone, expired.StatusCode);
        SameShape(events.GetProperty("cursorExpired").GetProperty("body"), await Json(expired));

        api.Downstream.State = api.Downstream.State with { Status = "scheduled", StartedAt = null };
        api.Downstream.Vouchers = [];
        using var stream = await EventTests.Open(agent, await EventTests.Cursor(agent));
        api.Downstream.State = api.Downstream.State with { Status = "live", StartedAt = TestPlatform.Start };
        await PollAndCheck("LIVE_STARTED");
        var originalItems = api.Downstream.Items;
        api.Downstream.Items = [.. originalItems, originalItems[0] with { LiveProductId = Guid.NewGuid() }];
        await PollAndCheck("LIVE_PRODUCT_ADDED");
        api.Downstream.Items = originalItems;
        await PollAndCheck("LIVE_PRODUCT_REMOVED");
        EventTests.ChangePrice(api, 300_000, 2);
        await PollAndCheck("LIVE_PRODUCT_CHANGED");
        api.Downstream.Vouchers = [publicVoucher];
        await PollAndCheck("LIVE_VOUCHER_STARTED");
        api.Downstream.Vouchers = [];
        await PollAndCheck("LIVE_VOUCHER_ENDED");
        api.Downstream.Vouchers = [EventTests.Voucher(TestPlatform.AccountId)];
        await PollAndCheck("LIVE_VOUCHER_STARTED", isPrivate: true);
        api.Downstream.Orders[OrderTests.Op()] = api.Downstream.Orders[OrderTests.Op()] with { Status = "Cancelled" };
        await PollAndCheck("ORDER_STATUS_CHANGED", isPrivate: true);
        api.Downstream.State = api.Downstream.State with { Status = "ended", EndedAt = TestPlatform.Start.AddMinutes(1) };
        await PollAndCheck("LIVE_ENDED");
        var grantId = await api.GrantId();
        await Check(connect, "DELETE /connect/grants/{grantId}", api.Customer.DeleteAsync($"connect/grants/{grantId}"));
        await CheckEvent("GRANT_REVOKED", true);
        return;

        async Task PollAndCheck(string type, bool isPrivate = false)
        {
            await EventTests.Poll(api);
            await CheckEvent(type, isPrivate);
        }

        async Task CheckEvent(string type, bool isPrivate)
        {
            var evt = await stream.Read();
            var example = examples.First(e => e.GetProperty("type").GetString() == type &&
                (e.GetProperty("seq").ValueKind == JsonValueKind.Null) == isPrivate);
            SameShape(example, evt, ignoreRootNote: true);
            Assert.Equal(type, evt.GetProperty("type").GetString());
            Assert.Equal("1", evt.GetProperty("schemaVersion").GetString());
            Assert.Equal(TestPlatform.LiveId, evt.GetProperty("liveId").GetGuid());
        }
    }

    private static async Task<JsonElement> Check(JsonElement examples, string endpoint, Task<HttpResponseMessage> response,
        string variant = "response")
    {
        using var message = await response;
        var example = examples.GetProperty(endpoint).GetProperty(variant);
        var body = await Json(message);
        Assert.Equal(example.GetProperty("success").GetBoolean(), message.IsSuccessStatusCode);
        SameShape(example, body);
        return body.GetProperty("data");
    }

    private static async Task<JsonElement> Json(HttpResponseMessage response) =>
        JsonSerializer.Deserialize<JsonElement>(await response.Content.ReadAsStringAsync());

    private static void SameShape(JsonElement expected, JsonElement actual, string path = "$", bool ignoreRootNote = false)
    {
        if (expected.ValueKind is JsonValueKind.True or JsonValueKind.False &&
            actual.ValueKind is JsonValueKind.True or JsonValueKind.False)
            return;
        if (expected.ValueKind != actual.ValueKind)
        {
            var nullable = new Dictionary<string, JsonValueKind>
            {
                ["variantId"] = JsonValueKind.String, ["livestreamId"] = JsonValueKind.String,
                ["targetAccountId"] = JsonValueKind.String, ["voucherApplied"] = JsonValueKind.String,
                ["maxValue"] = JsonValueKind.Number, ["hostId"] = JsonValueKind.String,
                ["hostName"] = JsonValueKind.String, ["scheduledStartTime"] = JsonValueKind.String,
                ["startedAt"] = JsonValueKind.String, ["endedAt"] = JsonValueKind.String,
                ["thumbnailUrl"] = JsonValueKind.String, ["avatarUrl"] = JsonValueKind.String,
                ["rating"] = JsonValueKind.Number, ["paymentTransactionId"] = JsonValueKind.String
            };
            var field = path.Split('.').Last();
            Assert.True(nullable.TryGetValue(field, out var valueType) &&
                        ((expected.ValueKind == JsonValueKind.Null && actual.ValueKind == valueType) ||
                         (actual.ValueKind == JsonValueKind.Null && expected.ValueKind == valueType)),
                $"{path}: expected {expected.ValueKind}, got {actual.ValueKind}");
            return;
        }

        switch (actual.ValueKind)
        {
            case JsonValueKind.Object when path.EndsWith(".attributes", StringComparison.Ordinal):
                Assert.All(actual.EnumerateObject(), p => Assert.Contains(p.Value.ValueKind, new[] { JsonValueKind.Number, JsonValueKind.String }));
                break;
            case JsonValueKind.Object:
                var properties = expected.EnumerateObject().Where(p => !ignoreRootNote || p.Name != "note").ToArray();
                Assert.Equal(properties.Select(p => p.Name).Order(), actual.EnumerateObject().Select(p => p.Name).Order());
                foreach (var p in properties)
                    SameShape(p.Value, actual.GetProperty(p.Name), $"{path}.{p.Name}");
                break;
            case JsonValueKind.Array:
                var items = expected.EnumerateArray().ToArray();
                if (items.Length > 0)
                {
                    Assert.NotEmpty(actual.EnumerateArray());
                    foreach (var item in actual.EnumerateArray())
                        SameShape(items[0], item, $"{path}[]");
                }
                else
                    Assert.Empty(actual.EnumerateArray());
                break;
            case JsonValueKind.String when expected.TryGetGuid(out _):
                Assert.True(actual.TryGetGuid(out _), $"{path} is not a UUID");
                break;
            case JsonValueKind.String when expected.TryGetDateTime(out _):
                Assert.True(actual.TryGetDateTime(out _) && actual.GetString()!.EndsWith('Z'), $"{path} is not UTC ISO-8601");
                break;
            case JsonValueKind.Number when expected.TryGetInt64(out _):
                Assert.True(actual.TryGetInt64(out _), $"{path} is not an integer");
                break;
        }
    }
}
