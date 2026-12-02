using System.IdentityModel.Tokens.Jwt;
using System.Net;
using System.Net.Http.Json;
using System.Security.Claims;
using System.Text.Json;
using AgentApiService.Application;
using AgentApiService.Infrastructure;
using AgentApiService.Infrastructure.Clients;
using Microsoft.Extensions.Configuration;
using Xunit;

namespace AgentApiService.Tests;

public class PlatformClientTests
{
    [Fact]
    public async Task Cancel_SendsTheReasonAndReadsTheRefusalCode()
    {
        var order = Guid.NewGuid();
        var refuse = false;
        using var http = Client(async request =>
        {
            Assert.Equal(HttpMethod.Post, request.Method);
            Assert.Equal($"/api/orders/{order}/cancel", request.RequestUri!.AbsolutePath);
            var body = await request.Content!.ReadFromJsonAsync<JsonElement>();
            Assert.Equal("Buyer cancelled", body.GetProperty("cancelReason").GetString());
            return refuse
                ? Reply(HttpStatusCode.Conflict, new { code = "ORDER_NOT_CANCELLABLE", message = "Shipped" })
                : Reply(HttpStatusCode.OK, new { id = order, orderStatus = 5 });
        });
        var client = new OrderInternalClient(http, Jwt());

        Assert.Equal("Cancelled", await client.Cancel(TestPlatform.AccountId, order, "Buyer cancelled", default));
        refuse = true;
        var error = await Assert.ThrowsAsync<ApiException>(() =>
            client.Cancel(TestPlatform.AccountId, order, "Buyer cancelled", default));
        Assert.Equal((409, "ORDER_NOT_CANCELLABLE"), (error.Status, error.Body.Error!.Code));
    }

    [Fact]
    public async Task Checkout_UsesInternalClaimsAndEnrichesFromRealOrderFields()
    {
        var account = TestPlatform.AccountId;
        var operation = OrderTests.Op();
        var orderId = TestPlatform.OrderId;
        using var http = Client(async request =>
        {
            var token = new JwtSecurityTokenHandler().ReadJwtToken(request.Headers.Authorization?.Parameter);
            Assert.Equal("Bearer", request.Headers.Authorization?.Scheme);
            Assert.Contains(token.Claims, c => c.Type == "id" && c.Value == account.ToString());
            Assert.Contains(token.Claims, c => c.Type == ClaimTypes.Role && c.Value == "Customer");
            Assert.Contains(token.Claims, c => c.Type == "agent" && c.Value == "true");
            Assert.Equal(TestPlatform.Start.AddMinutes(5), token.ValidTo);

            var path = request.RequestUri!.AbsolutePath;
            if (path == $"/internal/orders/livestream/{TestPlatform.LiveId}/checkout")
            {
                var body = await request.Content!.ReadFromJsonAsync<JsonElement>();
                Assert.Equal(HttpMethod.Post, request.Method);
                Assert.Equal(account, body.GetProperty("accountId").GetGuid());
                Assert.False(body.TryGetProperty("addressId", out _));
                Assert.Equal(TestPlatform.ProductId, body.GetProperty("items")[0].GetProperty("livestreamProductId").GetGuid());
                return Reply(HttpStatusCode.OK, Envelope.Ok(new { orderId, status = "Pending", total = 310_000.00m }));
            }
            if (Uri.UnescapeDataString(path) == $"/internal/orders/by-operation/{operation}")
                return Reply(HttpStatusCode.OK, Envelope.Ok(new { orderId, status = "Pending", total = 310_000 }));
            Assert.Equal($"/api/orders/{orderId}", path);
            return Reply(HttpStatusCode.OK, Envelope.Ok(new
            {
                id = orderId, accountId = account, orderCode = "SC-42", orderDate = TestPlatform.Start, orderStatus = 1,
                finalAmount = 310_000.00m, street = "address must not escape"
            }));
        });
        var orders = new OrderInternalClient(http, Jwt());
        var receipt = await orders.Checkout(account, TestPlatform.LiveId, OrderTests.Request(), default);
        Assert.Null(receipt.Order);
        Assert.Equal(310_000, receipt.Total);
        var order = await orders.ByOperation(account, operation, default);
        Assert.Equal(new Order(orderId, "SC-42", operation, "Pending", 310_000, TestPlatform.Start), order);
    }

    [Fact]
    public async Task Checkout_PriceChanged_PreservesConflictAndProjectsQuote()
    {
        using var http = Client(_ => Task.FromResult(Reply(HttpStatusCode.Conflict,
            Envelope.Fail("PRICE_CHANGED", "Seller changed the price", new
            {
                quote = new
                {
                    subtotal = 310_000.00m, discount = 0m, shippingFee = 20_000m, total = 330_000m,
                    voucherApplied = (string?)null, reasons = Array.Empty<string>(), expiresAt = TestPlatform.Start,
                    lines = new[] { new { livestreamProductId = TestPlatform.ProductId, unitPrice = 310_000m, quantity = 1,
                        stock = 3, version = 4, shopId = TestPlatform.ShopId } }
                }
            }))));
        var orders = new OrderInternalClient(http, Jwt());
        var error = await Assert.ThrowsAsync<ApiException>(
            () => orders.Checkout(TestPlatform.AccountId, TestPlatform.LiveId, OrderTests.Request(), default));
        Assert.Equal(409, error.Status);
        Assert.Equal("PRICE_CHANGED", error.Body.Error?.Code);
        var quote = JsonSerializer.SerializeToElement(error.Body.Data, WireJson.Options).GetProperty("quote");
        Assert.Equal(330_000, quote.GetProperty("total").GetInt64());
        Assert.False(quote.GetProperty("lines")[0].TryGetProperty("shopId", out _));
    }

    [Theory]
    [InlineData("{}")]
    [InlineData("{\"targetAccountId\":\"not-a-uuid\"}")]
    public async Task Voucher_UnknownVisibility_FailsClosed(string upstream)
    {
        var response = JsonSerializer.Deserialize<JsonElement>(upstream);
        using var http = Client(_ => Task.FromResult(Reply(HttpStatusCode.OK, Envelope.Ok(new[] { response }))));
        var shop = new ShopInternalClient(http, Jwt(), new FakeClock());
        var error = await Assert.ThrowsAsync<ApiException>(() => shop.Wallet(TestPlatform.AccountId, default));
        Assert.Equal(502, error.Status);
    }

    [Fact]
    public async Task Products_EmptyVariantIdMeansNoVariant()
    {
        // LivestreamService writes "" (not null) for a product without a variant.
        using var http = Client(_ => Task.FromResult(Reply(HttpStatusCode.OK, Envelope.Ok(new[]
        {
            new
            {
                id = TestPlatform.ProductId, livestreamId = TestPlatform.LiveId, productId = TestPlatform.OrderId,
                variantId = "", isPin = true, originalPrice = 1_590_000.00m, price = 1_590_000.00m, stock = 5,
                version = 1, productName = "AF-500"
            }
        }))));
        var livestream = new LivestreamInternalClient(http, Jwt());
        var product = Assert.Single(await livestream.GetProducts(TestPlatform.AccountId, TestPlatform.LiveId, default));
        Assert.Null(product.VariantId);
    }

    [Theory]
    [InlineData(null, "Demo buyer")]
    [InlineData("Chi Lan", "Chi Lan")]
    public async Task DisplayName_FallsBackToFullNameWhenNull(string? displayName, string expected)
    {
        using var http = Client(_ => Task.FromResult(Reply(HttpStatusCode.OK,
            new { success = true, data = new { displayName, fullname = "Demo buyer", username = "demo01" } })));
        var accounts = new AccountInternalClient(http, Jwt());
        Assert.Equal(expected, await accounts.DisplayName(TestPlatform.AccountId, default));
    }

    [Fact]
    public async Task ListCategories_FlattensSubCategoriesSkipsDeletedAndHandles404()
    {
        var return404 = false;
        using var http = Client(request =>
        {
            Assert.Equal("/api/categorys", request.RequestUri!.AbsolutePath);
            if (return404)
                return Task.FromResult(Reply(HttpStatusCode.NotFound, new { success = false, data = (object?)null }));
            return Task.FromResult(Reply(HttpStatusCode.OK, new
            {
                success = true,
                data = new
                {
                    totalItem = 2,
                    categories = new object[]
                    {
                        new
                        {
                            categoryId = "cat-root",
                            categoryName = "Gia dụng",
                            slug = "gia-dung",
                            isDeleted = false,
                            subCategories = new object[]
                            {
                                new { categoryId = "cat-fryer", categoryName = "Nồi chiên không dầu", slug = "noi-chien-khong-dau", isDeleted = false },
                                new { categoryId = "cat-del", categoryName = "Đã xóa", slug = "da-xoa", isDeleted = true }
                            }
                        },
                        new { categoryId = "cat-beauty", categoryName = "Son môi", slug = "son-moi", isDeleted = false }
                    }
                }
            }));
        });
        var products = new ProductInternalClient(http, Jwt());
        var list = await products.ListCategories(TestPlatform.AccountId, default);
        Assert.Equal(3, list.Length);
        Assert.Contains(list, c => c.CategoryId == "cat-fryer" && c.ParentCategoryId == "cat-root" && c.Slug == "noi-chien-khong-dau");
        Assert.Contains(list, c => c.CategoryId == "cat-beauty" && c.Name == "Son môi");
        Assert.DoesNotContain(list, c => c.CategoryId == "cat-del");

        return404 = true;
        Assert.Empty(await products.ListCategories(TestPlatform.AccountId, default));
    }

    private static InternalJwt Jwt() => new(new ConfigurationBuilder().AddInMemoryCollection(new Dictionary<string, string?>
    {
        ["JwtSettings:SecretKey"] = "fake-internal-key-for-unit-tests",
        ["JwtSettings:Issuer"] = "test",
        ["JwtSettings:Audience"] = "test"
    }).Build(), new FakeClock());

    private static HttpResponseMessage Reply(HttpStatusCode status, object body) =>
        new(status) { Content = JsonContent.Create(body, options: WireJson.Options) };

    private static HttpClient Client(Func<HttpRequestMessage, Task<HttpResponseMessage>> send) =>
        new(new StubHandler(send)) { BaseAddress = new Uri("http://platform.test") };

    private sealed class StubHandler(Func<HttpRequestMessage, Task<HttpResponseMessage>> send) : HttpMessageHandler
    {
        protected override Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken cancellationToken) =>
            send(request);
    }
}
