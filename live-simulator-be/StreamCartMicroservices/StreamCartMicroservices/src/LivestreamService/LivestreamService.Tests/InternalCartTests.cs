using System.IdentityModel.Tokens.Jwt;
using System.Net;
using System.Net.Http.Headers;
using System.Net.Http.Json;
using System.Security.Claims;
using System.Text;
using System.Text.Json;
using LivestreamService.Api.Controllers;
using LivestreamService.Application.DTOs;
using LivestreamService.Application.Interfaces;
using LivestreamService.Domain.Entities;
using LivestreamService.Infrastructure.Data;
using Microsoft.AspNetCore.Builder;
using Microsoft.AspNetCore.Hosting;
using Microsoft.EntityFrameworkCore;
using Microsoft.Extensions.Configuration;
using Microsoft.Extensions.DependencyInjection;
using Microsoft.IdentityModel.Tokens;
using Moq;
using Shared.Common.Extensions;
using Xunit;

// The buyer's live cart as AgentApiService calls it: real HTTP pipeline and the throwaway PostgreSQL.
public class InternalCartTests : IAsyncLifetime
{
    private const string Key = "test-only-signing-key-0123456789-0123456789";
    private static readonly string Connection =
        $"Host=127.0.0.1;Port=55432;Username=postgres;Password=test;Database=ls_{Guid.NewGuid():N}";
    private static readonly Guid Buyer = Guid.NewGuid();

    private WebApplication _app = null!;
    private HttpClient _client = null!;

    public async Task InitializeAsync()
    {
        var builder = WebApplication.CreateBuilder();
        builder.Configuration.AddInMemoryCollection(new Dictionary<string, string?>
        {
            ["JwtSettings:SecretKey"] = Key,
            ["JwtSettings:Issuer"] = "test",
            ["JwtSettings:Audience"] = "test"
        });
        builder.WebHost.UseUrls("http://127.0.0.1:0");
        builder.Services.AddJwtAuthentication(builder.Configuration);
        builder.Services.AddControllers().AddApplicationPart(typeof(InternalCartController).Assembly);
        builder.Services.AddDbContext<LivestreamDbContext>(o => o.UseNpgsql(Connection));
        var products = new Mock<IProductServiceClient>();
        products.Setup(p => p.GetProductByIdAsync(It.IsAny<string>()))
            .ReturnsAsync(new ProductDTO { ProductName = "Noi chien", ShopName = "Shop A" });
        builder.Services.AddSingleton(products.Object);
        _app = builder.Build();
        _app.UseAuthentication();
        _app.UseAuthorization();
        _app.MapControllers();
        await _app.StartAsync();
        _client = new HttpClient { BaseAddress = new Uri(_app.Urls.First()) };
        await using var db = Db();
        await db.Database.EnsureCreatedAsync();
    }

    public async Task DisposeAsync()
    {
        await using (var db = Db()) await db.Database.EnsureDeletedAsync();
        _client.Dispose();
        await _app.DisposeAsync();
    }

    private static LivestreamDbContext Db() =>
        new(new DbContextOptionsBuilder<LivestreamDbContext>().UseNpgsql(Connection).Options);

    private static async Task<LivestreamProduct> Seed(int stock = 3, bool started = true, bool ended = false)
    {
        await using var db = Db();
        var live = new Livestream("t", "d", Guid.NewGuid(), Guid.NewGuid(), Guid.NewGuid(), DateTime.UtcNow, "room");
        if (started) live.Start("tester", live.LivestreamHostId);
        if (ended) live.End("tester");
        var product = new LivestreamProduct(live.Id, Guid.NewGuid().ToString(), "", 1000m, 1200m, stock);
        db.AddRange(live, product);
        foreach (var p in db.Entry(live).Properties.Where(x => x.CurrentValue == null && !x.Metadata.IsNullable && x.Metadata.ClrType == typeof(string)))
            p.CurrentValue = "";
        await db.SaveChangesAsync();
        return product;
    }

    // agent: null = no token, false = ordinary user token, true = internal token
    private async Task<(HttpStatusCode Status, JsonElement Body)> Send(HttpMethod method, string path, object? body = null,
        bool? agent = true, Guid? account = null)
    {
        var request = new HttpRequestMessage(method, path);
        if (body != null) request.Content = JsonContent.Create(body);
        if (agent != null)
        {
            var claims = new List<Claim> { new("id", (account ?? Buyer).ToString()), new(ClaimTypes.Role, "Customer") };
            if (agent.Value) claims.Add(new Claim("agent", "true"));
            var token = new JwtSecurityToken("test", "test", claims, expires: DateTime.UtcNow.AddMinutes(5),
                signingCredentials: new SigningCredentials(new SymmetricSecurityKey(Encoding.UTF8.GetBytes(Key)), SecurityAlgorithms.HmacSha256));
            request.Headers.Authorization = new AuthenticationHeaderValue("Bearer", new JwtSecurityTokenHandler().WriteToken(token));
        }
        var response = await _client.SendAsync(request);
        var text = await response.Content.ReadAsStringAsync();
        return (response.StatusCode, text.StartsWith('{') ? JsonDocument.Parse(text).RootElement : default);
    }

    private static string Cart(Guid live) => $"/internal/livestreams/{live}/cart";

    private Task<(HttpStatusCode Status, JsonElement Body)> Add(LivestreamProduct p, int quantity = 1, Guid? account = null) =>
        Send(HttpMethod.Post, $"{Cart(p.LivestreamId)}/items", new { liveProductId = p.Id, quantity }, account: account);

    private async Task<JsonElement[]> Items(Guid live, Guid? account = null) =>
        (await Send(HttpMethod.Get, Cart(live), account: account)).Body.GetProperty("items").EnumerateArray().ToArray();

    [Fact]
    public async Task Only_the_internal_token_reaches_the_cart()
    {
        var product = await Seed();
        Assert.Equal(HttpStatusCode.Unauthorized, (await Send(HttpMethod.Get, Cart(product.LivestreamId), agent: null)).Status);
        Assert.Equal(HttpStatusCode.Forbidden, (await Send(HttpMethod.Get, Cart(product.LivestreamId), agent: false)).Status);
        Assert.Empty(await Items(product.LivestreamId));
    }

    [Fact]
    public async Task Adding_twice_keeps_the_first_quantity()
    {
        var product = await Seed();

        var first = (await Add(product, 1)).Body;
        var second = (await Add(product, 3)).Body;

        Assert.True(first.GetProperty("added").GetBoolean());
        Assert.False(second.GetProperty("added").GetBoolean());
        Assert.Equal(1, second.GetProperty("quantity").GetInt32());
        Assert.Equal(first.GetProperty("cartItemId").GetGuid(), second.GetProperty("cartItemId").GetGuid());
        var item = Assert.Single(await Items(product.LivestreamId));
        Assert.Equal(product.Id, item.GetProperty("liveProductId").GetGuid());
    }

    [Fact]
    public async Task Two_adds_at_once_leave_one_line()
    {
        var product = await Seed();
        var answers = await Task.WhenAll(Enumerable.Range(0, 6).Select(_ => Add(product)));
        Assert.All(answers, a => Assert.Equal(HttpStatusCode.OK, a.Status));
        Assert.Single(answers, a => a.Body.GetProperty("added").GetBoolean());
        Assert.Single(await Items(product.LivestreamId));
    }

    [Theory]
    [InlineData(1, true, false, 2, "OUT_OF_STOCK")]
    [InlineData(3, true, true, 1, "LIVE_ENDED")]
    [InlineData(3, false, false, 1, "LIVE_NOT_STARTED")]
    public async Task Refusals_use_the_codes_the_agent_api_knows(int stock, bool started, bool ended, int quantity, string code)
    {
        var product = await Seed(stock, started, ended);
        var (status, body) = await Add(product, quantity);
        Assert.Equal(HttpStatusCode.Conflict, status);
        Assert.Equal(code, body.GetProperty("code").GetString());
    }

    [Fact]
    public async Task Unknown_live_foreign_product_and_zero_quantity_are_refused()
    {
        var product = await Seed();
        var other = await Seed();
        Assert.Equal(HttpStatusCode.NotFound, (await Send(HttpMethod.Get, Cart(Guid.NewGuid()))).Status);
        var foreign = await Send(HttpMethod.Post, $"{Cart(product.LivestreamId)}/items", new { liveProductId = other.Id, quantity = 1 });
        Assert.Equal(HttpStatusCode.NotFound, foreign.Status);
        Assert.Equal(HttpStatusCode.BadRequest, (await Add(product, 0)).Status);
    }

    [Fact]
    public async Task A_buyer_sees_and_removes_only_their_own_lines()
    {
        var product = await Seed();
        var id = (await Add(product)).Body.GetProperty("cartItemId").GetGuid();
        var stranger = Guid.NewGuid();
        var path = $"{Cart(product.LivestreamId)}/items/{id}";

        Assert.Empty(await Items(product.LivestreamId, stranger));
        Assert.False((await Send(HttpMethod.Delete, path, account: stranger)).Body.GetProperty("removed").GetBoolean());
        Assert.Single(await Items(product.LivestreamId));

        Assert.True((await Send(HttpMethod.Delete, path)).Body.GetProperty("removed").GetBoolean());
        Assert.False((await Send(HttpMethod.Delete, path)).Body.GetProperty("removed").GetBoolean());
        Assert.Empty(await Items(product.LivestreamId));
        Assert.True((await Add(product)).Body.GetProperty("added").GetBoolean());
    }

    [Fact]
    public async Task An_expired_cart_is_reopened_instead_of_duplicated()
    {
        var product = await Seed();
        await Add(product);
        await using (var db = Db())
            await db.LivestreamCarts.ExecuteUpdateAsync(s => s.SetProperty(c => c.IsActive, false));

        var again = await Add(product);

        Assert.Equal(HttpStatusCode.OK, again.Status);
        await using var check = Db();
        Assert.True((await check.LivestreamCarts.SingleAsync(c => c.LivestreamId == product.LivestreamId)).IsActive);
    }
}
