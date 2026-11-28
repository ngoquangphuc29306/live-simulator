using System.IdentityModel.Tokens.Jwt;
using System.Net;
using System.Net.Http.Headers;
using System.Net.Http.Json;
using System.Security.Claims;
using System.Text;
using LivestreamService.Api.Controllers;
using LivestreamService.Domain.Entities;
using LivestreamService.Infrastructure.Data;
using LivestreamService.Infrastructure.Hubs;
using LivestreamService.Infrastructure.Services;
using Microsoft.AspNetCore.Builder;
using Microsoft.AspNetCore.Hosting;
using Microsoft.AspNetCore.SignalR;
using Microsoft.EntityFrameworkCore;
using Microsoft.Extensions.Configuration;
using Microsoft.Extensions.DependencyInjection;
using Microsoft.IdentityModel.Tokens;
using Moq;
using LivestreamService.Application.Interfaces;
using Shared.Common.Extensions;
using Xunit;

// Real HTTP pipeline (JWT, policy, validation) with a test-only signing key and the throwaway PostgreSQL.
public class InternalEndpointsHttpTests : IAsyncLifetime
{
    private const string Key = "test-only-signing-key-0123456789-0123456789";
    private static readonly string Connection =
        $"Host=127.0.0.1;Port=55432;Username=postgres;Password=test;Database=ls_{Guid.NewGuid():N}";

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
        builder.Services.AddControllers().AddApplicationPart(typeof(InternalChatController).Assembly);
        builder.Services.AddDbContext<LivestreamDbContext>(o => o.UseNpgsql(Connection));
        builder.Services.AddScoped<StockReservationService>();
        var hub = new Mock<IHubContext<SignalRChatHub>> { DefaultValue = DefaultValue.Mock };
        builder.Services.AddSingleton(hub.Object);
        builder.Services.AddSingleton(new Mock<ILivestreamChatRepository>().Object);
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

    // A product on a live that is on air, which a reservation requires.
    private static async Task<LivestreamProduct> SeedOnAir(int stock)
    {
        await using var db = Db();
        var live = new Livestream("t", "d", Guid.NewGuid(), Guid.NewGuid(), Guid.NewGuid(), DateTime.UtcNow, "room");
        live.Start("tester", live.LivestreamHostId);
        var product = new LivestreamProduct(live.Id, "p", "", 1000m, 1000m, stock);
        db.AddRange(live, product);
        foreach (var p in db.Entry(live).Properties.Where(x => x.CurrentValue == null && !x.Metadata.IsNullable && x.Metadata.ClrType == typeof(string)))
            p.CurrentValue = "";
        await db.SaveChangesAsync();
        return product;
    }

    // agent: null = no token, false = ordinary user token, true = internal token
    private async Task<HttpStatusCode> Post(string path, object body, bool? agent)
    {
        var request = new HttpRequestMessage(HttpMethod.Post, path) { Content = JsonContent.Create(body) };
        if (agent != null)
        {
            var claims = new List<Claim> { new("id", Guid.NewGuid().ToString()), new(ClaimTypes.Role, "Customer") };
            if (agent.Value) claims.Add(new Claim("agent", "true"));
            var token = new JwtSecurityToken("test", "test", claims, expires: DateTime.UtcNow.AddMinutes(5),
                signingCredentials: new SigningCredentials(new SymmetricSecurityKey(Encoding.UTF8.GetBytes(Key)), SecurityAlgorithms.HmacSha256));
            request.Headers.Authorization = new AuthenticationHeaderValue("Bearer", new JwtSecurityTokenHandler().WriteToken(token));
        }
        return (await _client.SendAsync(request)).StatusCode;
    }

    [Fact]
    public async Task Agent_message_status_codes()
    {
        const string path = "/internal/livestream-chat/agent-message";
        var live = Guid.NewGuid();
        var body = new { livestreamId = live, senderId = live, displayName = "An (Agent)", text = "hoi" };

        Assert.Equal(HttpStatusCode.Unauthorized, await Post(path, body, null));
        Assert.Equal(HttpStatusCode.Forbidden, await Post(path, body, false));
        Assert.Equal(HttpStatusCode.OK, await Post(path, body, true));
        Assert.Equal(HttpStatusCode.BadRequest, await Post(path, new { livestreamId = live, senderId = live, displayName = "A", text = "" }, true));
    }

    [Fact]
    public async Task Reserve_and_release_status_codes()
    {
        var product = await SeedOnAir(1);
        var reserve = $"/internal/livestream-products/{product.Id}/reserve";

        Assert.Equal(HttpStatusCode.Forbidden, await Post(reserve, new { operationId = "a", quantity = 1, expectedVersion = 0 }, false));
        Assert.Equal(HttpStatusCode.BadRequest, await Post(reserve, new { operationId = "a", quantity = 0, expectedVersion = 0 }, true));
        Assert.Equal(HttpStatusCode.OK, await Post(reserve, new { operationId = "a", quantity = 1, expectedVersion = 0 }, true));
        Assert.Equal(HttpStatusCode.Conflict, await Post(reserve, new { operationId = "b", quantity = 1, expectedVersion = 1 }, true));
        Assert.Equal(HttpStatusCode.OK, await Post("/internal/livestream-products/release", new { operationId = "a" }, true));
    }

    // The seller's own update path (load, change, replace) must keep working with the concurrency token,
    // and must refuse to overwrite a reservation made after it loaded the product.
    [Fact]
    public async Task Seller_update_saves_but_cannot_overwrite_a_newer_reservation()
    {
        var product = await SeedOnAir(5);

        await using var seller = Db();
        var loaded = (await seller.LivestreamProducts.FindAsync(product.Id))!;
        loaded.UpdateStock(4, "s");
        seller.LivestreamProducts.Update(loaded);
        await seller.SaveChangesAsync();

        await using (var db = Db()) await new StockReservationService(db).ReserveAsync(product.Id, "op", 1, 1);

        loaded.UpdatePrice(900m, "s");
        seller.LivestreamProducts.Update(loaded);
        await Assert.ThrowsAsync<DbUpdateConcurrencyException>(() => seller.SaveChangesAsync());
    }
}
