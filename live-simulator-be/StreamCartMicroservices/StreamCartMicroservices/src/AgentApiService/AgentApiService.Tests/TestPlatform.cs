using System.Collections.Concurrent;
using System.IdentityModel.Tokens.Jwt;
using System.Net;
using System.Net.Http.Headers;
using System.Net.Http.Json;
using System.Security.Claims;
using System.Text;
using System.Text.Json;
using AgentApiService.Application;
using AgentApiService.Infrastructure;
using AgentApiService.Infrastructure.Events;
using Microsoft.AspNetCore.Hosting;
using Microsoft.AspNetCore.Mvc.Testing;
using Microsoft.AspNetCore.WebUtilities;
using Microsoft.Data.Sqlite;
using Microsoft.EntityFrameworkCore;
using Microsoft.EntityFrameworkCore.Infrastructure;
using Microsoft.Extensions.Configuration;
using Microsoft.Extensions.DependencyInjection;
using Microsoft.Extensions.DependencyInjection.Extensions;
using Microsoft.Extensions.Hosting;
using Microsoft.IdentityModel.Tokens;
using Npgsql;
using Xunit;
using ProductInfo = AgentApiService.Application.ProductInfo;

namespace AgentApiService.Tests;

internal sealed class TestPlatform : WebApplicationFactory<Program>
{
    public const string Redirect = "https://agent.test/api/connect/callback";
    public const string Secret = "fake-client-secret";
    private const string JwtKey = "fake-jwt-key-for-agent-api-test-only";
    public static readonly Guid AccountId = new("1b9d6bcd-bbfd-4b2d-9b5d-ab8dfbbd4bed");
    public static readonly Guid LiveId = new("3f2a9c4e-7b1d-4e8a-9f60-1c2d3e4f5a6b");
    public static readonly Guid UpcomingLiveId = new("3f2a9c4e-7b1d-4e8a-9f60-1c2d3e4f5a6c");
    public static readonly Guid ShopId = new("9b1c7d2e-4f3a-4b5c-8d6e-7f8a9b0c1d2e");
    public static readonly Guid HostId = new("4c2e1f7a-9b3d-4e6f-8a1c-2d3e4f5a6b7c");
    public static readonly Guid ProductId = new("a1000000-0000-4000-8000-000000000001");
    public static readonly Guid ProductId2 = new("a1000000-0000-4000-8000-000000000002");
    public static readonly Guid OrderId = new("f1000000-0000-4000-8000-000000000001");
    public static readonly Guid VoucherId = new("d1000000-0000-4000-8000-000000000001");
    public static readonly DateTime Start = new(2026, 11, 27, 9, 0, 0, DateTimeKind.Utc);
    public static readonly string[] AllScopes = ["live.read", "live.comment", "cart.write", "order", "voucher.claim"];
    private readonly SqliteConnection? keepAlive;
    private readonly string? postgres;

    // The .NET 10 runtime's JSON input formatter needs the stream path with the .NET 8 TestServer.
    static TestPlatform() => AppContext.SetSwitch("Microsoft.AspNetCore.UseStreamBasedJsonParsing", true);

    public TestPlatform()
    {
        if (int.TryParse(Environment.GetEnvironmentVariable("AGENT_API_TEST_POSTGRES_PORT"), out var port))
        {
            var config = new NpgsqlConnectionStringBuilder
            {
                Host = "127.0.0.1", Port = port, Username = "p2_tests", Database = "postgres", Pooling = false
            };
            using var admin = new NpgsqlConnection(config.ConnectionString);
            admin.Open();
            config.Database = $"agent_api_test_{Guid.NewGuid():N}";
            using var create = new NpgsqlCommand($"CREATE DATABASE \"{config.Database}\"", admin);
            create.ExecuteNonQuery();
            postgres = config.ConnectionString;
        }
        else
        {
            keepAlive = new($"Data Source={Guid.NewGuid():N};Mode=Memory;Cache=Shared;Default Timeout=5");
            keepAlive.Open();
        }
    }
    public FakeClock Clock { get; } = new();
    public FakeDownstream Downstream { get; } = new();
    public HttpClient Customer => User();
    public static string LivePath => $"lives/{LiveId}";

    protected override void ConfigureWebHost(IWebHostBuilder builder)
    {
        builder.UseEnvironment("Testing");
        builder.ConfigureAppConfiguration((_, config) => config.AddInMemoryCollection(new Dictionary<string, string?>
        {
            ["JwtSettings:SecretKey"] = JwtKey, ["JwtSettings:Issuer"] = "test", ["JwtSettings:Audience"] = "test",
            ["AGENT_APP_ID"] = "livedeal", ["AGENT_APP_SECRET_HASH"] = Credentials.Hash(Secret),
            ["AGENT_APP_REDIRECT_URI"] = Redirect, ["LIVEKIT_PUBLIC_URL"] = "wss://public.test",
            ["ConnectionStrings:PostgreSQL"] = postgres, ["Logging:LogLevel:Default"] = "Warning"
        }));
        builder.ConfigureServices(services =>
        {
            var worker = services.Single(d => d.ServiceType == typeof(IHostedService) && d.ImplementationFactory is not null);
            services.Remove(worker);
            if (keepAlive is not null)
            {
                services.RemoveAll<IDbContextOptionsConfiguration<AgentApiContext>>();
                services.AddDbContext<AgentApiContext>(o => o.UseSqlite(keepAlive.ConnectionString));
            }
            services.AddSingleton<TimeProvider>(Clock);
            Replace<ILivestreamInternalClient>();
            Replace<IProductInternalClient>();
            Replace<IShopInternalClient>();
            Replace<IAccountInternalClient>();
            Replace<IOrderInternalClient>();
            void Replace<T>() where T : class
            {
                services.RemoveAll<T>();
                services.AddSingleton((T)(object)Downstream);
            }
        });
    }

    public HttpClient User(string role = "Customer", Guid? account = null)
    {
        var client = NewClient();
        var jwt = new JwtSecurityToken("test", "test",
            [new("id", (account ?? AccountId).ToString()), new(ClaimTypes.Role, role)],
            expires: DateTime.UtcNow.AddMinutes(5),
            signingCredentials: new(new SymmetricSecurityKey(Encoding.UTF8.GetBytes(JwtKey)), SecurityAlgorithms.HmacSha256));
        client.DefaultRequestHeaders.Authorization = new("Bearer", new JwtSecurityTokenHandler().WriteToken(jwt));
        return client;
    }

    public Task<HttpResponseMessage> AuthorizeResponse(HttpClient? user = null, string[]? scopes = null,
        int orderLimit = 5, string[]? paymentMethods = null) => (user ?? Customer).PostAsJsonAsync("connect/authorize", new
    {
        appId = "livedeal", scopes = scopes ?? AllScopes,
        limits = new Limits(2_000_000, orderLimit, paymentMethods ?? ["COD"], 2), state = "a&b", redirectUri = "https://not-registered.test"
    });

    public async Task<string> Authorize(HttpClient? user = null, string[]? scopes = null, int orderLimit = 5, string[]? paymentMethods = null)
    {
        var data = await Data(await AuthorizeResponse(user, scopes, orderLimit, paymentMethods));
        var uri = new Uri(data.GetProperty("redirectUrl").GetString()!);
        return QueryHelpers.ParseQuery(uri.Query)["code"].ToString();
    }

    public async Task<HttpResponseMessage> Exchange(string code, string app = "livedeal")
    {
        using var request = new HttpRequestMessage(HttpMethod.Post, "grants/exchange")
        {
            Content = JsonContent.Create(new { code, clientSecret = Secret })
        };
        request.Headers.Add("X-Agent-Client", app);
        return await NewClient().SendAsync(request);
    }

    public async Task<HttpClient> Connect(string[]? scopes = null, int orderLimit = 5, HttpClient? user = null, string[]? paymentMethods = null) =>
        AgentClient((await Data(await Exchange(await Authorize(user, scopes, orderLimit, paymentMethods))))
            .GetProperty("grantToken").GetString()!);

    public HttpClient AgentClient(string token)
    {
        var client = NewClient();
        client.DefaultRequestHeaders.Authorization = new AuthenticationHeaderValue("Bearer", token);
        client.DefaultRequestHeaders.Add("X-Agent-Client", "livedeal");
        return client;
    }

    public async Task<Guid> GrantId(HttpClient? customer = null) => (await Data(await (customer ?? Customer).GetAsync("connect/grants")))
        .GetProperty("grants").EnumerateArray().Single().GetProperty("grantId").GetGuid();

    public Task RegisterOtherApp() => WithDatabase(async db =>
    {
        db.Apps.Add(new() { Id = "other", Name = "Other", IsActive = true, ClientSecretHash = Credentials.Hash(Secret), RedirectUri = Redirect });
        await db.SaveChangesAsync();
    });

    public async Task WithDatabase(Func<AgentApiContext, Task> action)
    {
        await using var scope = Services.CreateAsyncScope();
        await action(scope.ServiceProvider.GetRequiredService<AgentApiContext>());
    }

    public Task<HttpResponseMessage> Comment(HttpClient agent, string? key, string text = "Is it in stock?") =>
        Send(agent, HttpMethod.Post, $"{LivePath}/comments", new { text }, key);

    public static async Task<HttpResponseMessage> Send(HttpClient agent, HttpMethod method, string path, object? body, string? key = null)
    {
        using var message = new HttpRequestMessage(method, path);
        if (body is not null)
            message.Content = JsonContent.Create(body);
        if (key is not null)
            message.Headers.Add("Idempotency-Key", key);
        return await agent.SendAsync(message);
    }

    public static async Task<JsonElement> Data(HttpResponseMessage response)
    {
        var body = await response.Content.ReadAsStringAsync();
        Assert.True(response.IsSuccessStatusCode, $"{(int)response.StatusCode} {body}");
        return JsonSerializer.Deserialize<JsonElement>(body).GetProperty("data");
    }

    public static async Task Error(HttpResponseMessage response, HttpStatusCode status, string code)
    {
        var body = await response.Content.ReadAsStringAsync();
        Assert.True(response.StatusCode == status, $"Expected {status}, got {response.StatusCode}: {body}");
        var json = JsonSerializer.Deserialize<JsonElement>(body);
        Assert.False(json.GetProperty("success").GetBoolean());
        Assert.Equal(code, json.GetProperty("error").GetProperty("code").GetString());
    }

    private HttpClient NewClient() => CreateClient(new() { BaseAddress = new Uri("http://localhost/agent-api/v1/") });

    protected override void Dispose(bool disposing)
    {
        base.Dispose(disposing);
        if (disposing)
            keepAlive?.Dispose();
    }
}

internal sealed class FakeClock : TimeProvider
{
    private long ticks = TestPlatform.Start.Ticks;
    public override DateTimeOffset GetUtcNow() => new(Interlocked.Read(ref ticks), TimeSpan.Zero);
    public void Advance(TimeSpan time) => Interlocked.Add(ref ticks, time.Ticks);
}

internal sealed class FakeDownstream : ILivestreamInternalClient, IAccountInternalClient, IProductInternalClient,
    IShopInternalClient, IOrderInternalClient
{
    public Live State { get; set; } = new(
        TestPlatform.LiveId, TestPlatform.ShopId, "Bếp Nhà Lan", TestPlatform.HostId, "Lan Bếp KOC",
        "Sale đồ bếp cuối tuần", "live", TestPlatform.Start, TestPlatform.Start, null,
        "https://cdn.test/live.jpg", ["gia-dung", "noi-chien"]);
    public Live[] UpcomingLives { get; set; } =
    [
        new(TestPlatform.UpcomingLiveId, TestPlatform.ShopId, "Bếp Nhà Lan", TestPlatform.HostId, "Lan Bếp KOC",
            "Flash sale tối thứ 6", "scheduled", TestPlatform.Start.AddHours(4), null, null,
            "https://cdn.test/live-flash.jpg", ["flash-sale", "gia-dung"])
    ];
    public ShopSummary[] Shops { get; set; } =
    [
        new(TestPlatform.ShopId, "Bếp Nhà Lan", "https://cdn.test/shop.jpg", 4.8m)
    ];
    public CategorySummary[] Categories { get; set; } =
    [
        new("cat-1", "Nồi chiên không dầu", "noi-chien-khong-dau", null),
        new("cat-2", "Son môi", "son-moi", null),
        new("cat-3", "Áo khoác", "ao-khoac", null)
    ];
    public LiveProduct[] Items { get; set; } =
    [
        new(TestPlatform.ProductId, Guid.NewGuid(), null, "Kettle", 290_000, 350_000, 5, true, 1),
        new(TestPlatform.ProductId2, Guid.NewGuid(), null, "Fryer", 1_590_000, 1_790_000, 5, false, 1)
    ];
    public Voucher[] Vouchers { get; set; } = [];
    public ConcurrentQueue<(string Text, string DisplayName)> Comments { get; } = new();
    public string? KickedIdentity { get; private set; }
    public string? ListenIdentity { get; private set; }
    public ConcurrentDictionary<string, Order> Orders { get; } = new();
    public ConcurrentDictionary<Guid, CartEntry> Cart { get; } = new();
    public Func<PlaceOrderRequest, CancellationToken, Task<CheckoutReceipt>>? CheckoutOverride { get; set; }
    public DefaultAddress DefaultAddress { get; set; } = new(true, "City", "District");
    public ApiException? ListenError { get; set; }
    public int CheckoutCalls;
    public ConcurrentQueue<(Guid Order, string Reason)> Cancelled { get; } = new();
    public ApiException? CancelError { get; set; }
    public Task<string> Cancel(Guid account, Guid order, string reason, CancellationToken ct)
    {
        if (CancelError is not null)
            throw CancelError;
        Cancelled.Enqueue((order, reason));
        return Task.FromResult("Cancelled");
    }

    public Task<Live> GetLive(Guid account, Guid live, CancellationToken ct)
    {
        if (live == State.LiveId) return Task.FromResult(State);
        var up = UpcomingLives.FirstOrDefault(l => l.LiveId == live);
        return up is not null ? Task.FromResult(up) : throw ApiException.NotFound();
    }
    public Task<Live[]> GetActiveLives(Guid account, CancellationToken ct) =>
        Task.FromResult(State.Status == "live" ? new[] { State } : Array.Empty<Live>());
    public Task<Live[]> GetUpcomingLives(Guid account, CancellationToken ct) =>
        Task.FromResult(UpcomingLives);
    public Task<Live[]> GetShopLives(Guid account, Guid shop, CancellationToken ct) =>
        Task.FromResult(new[] { State }.Concat(UpcomingLives).Where(l => l.ShopId == shop).ToArray());
    public Task<LiveProduct[]> GetProducts(Guid account, Guid live, CancellationToken ct) => Task.FromResult(Items);
    public Task<LiveProduct> GetProduct(Guid account, Guid live, Guid liveProduct, CancellationToken ct) =>
        Task.FromResult(Items.SingleOrDefault(p => p.LiveProductId == liveProduct) ?? throw ApiException.NotFound());
    public Task<ProductInfo> GetProductInfo(Guid account, Guid product, Guid? variant, CancellationToken ct) =>
        Task.FromResult(new ProductInfo("Kettle", "kettle", new Dictionary<string, JsonElement>
        {
            ["capacity_liter"] = JsonSerializer.SerializeToElement(1.7)
        }, "Description", ["https://cdn.test/image.jpg"]));
    public Task<CategorySummary[]> ListCategories(Guid account, CancellationToken ct) => Task.FromResult(Categories);
    public Task<string> DisplayName(Guid account, CancellationToken ct) => Task.FromResult("Buyer");
    public Task<DefaultAddress> Address(Guid account, CancellationToken ct) => Task.FromResult(DefaultAddress);
    public Task EnsureShopExists(Guid account, Guid shop, CancellationToken ct) =>
        shop == TestPlatform.ShopId ? Task.CompletedTask : throw ApiException.NotFound();
    public Task<ShopSummary[]> ListShops(Guid account, string? search, int limit, CancellationToken ct) =>
        Task.FromResult(Shops.Where(s => string.IsNullOrWhiteSpace(search) || s.ShopName.Contains(search, StringComparison.OrdinalIgnoreCase)).Take(limit).ToArray());
    public Task<Voucher[]> LiveVouchers(Guid account, Guid shop, Guid live, CancellationToken ct) => Task.FromResult(Vouchers);
    public Task<Voucher[]> Wallet(Guid account, CancellationToken ct) =>
        Task.FromResult(Vouchers.Where(v => v.InWallet == true).ToArray());
    public Task Claim(Guid account, Guid voucher, CancellationToken ct) => Task.CompletedTask;
    public Task<Comment> Comment(Guid account, Guid live, string text, string displayName, CancellationToken ct)
    {
        Comments.Enqueue((text, displayName));
        return Task.FromResult(new Comment(Guid.NewGuid(), TestPlatform.Start, displayName));
    }
    public Task Kick(Guid account, string identity, CancellationToken ct)
    {
        KickedIdentity = identity;
        return Task.CompletedTask;
    }
    public Task<MediaToken> Listen(Guid account, Guid live, string identity, CancellationToken ct)
    {
        if (ListenError is not null)
            throw ListenError;
        ListenIdentity = identity;
        return Task.FromResult(new MediaToken("ws://livekit:7880", "fake-listen-token", identity, Guid.NewGuid().ToString(),
            TestPlatform.Start.AddMinutes(10)));
    }
    public Task<CartEntry[]> GetMyCart(Guid account, Guid live, CancellationToken ct) => Task.FromResult(Cart.Values.ToArray());
    public Task<CartAddition> AddToCart(Guid account, Guid live, OrderItem item, CancellationToken ct)
    {
        var newItem = new CartEntry(Guid.NewGuid(), item.LiveProductId, item.Quantity);
        var stored = Cart.GetOrAdd(item.LiveProductId, newItem);
        return Task.FromResult(new CartAddition(stored == newItem, stored.CartItemId, stored.Quantity));
    }
    public Task<bool> RemoveFromCart(Guid account, Guid live, Guid item, CancellationToken ct) =>
        Task.FromResult(Cart.TryRemove(Cart.Single(pair => pair.Value.CartItemId == item).Key, out _));
    public Task<Quote> Quote(Guid account, Guid live, QuoteRequest request, CancellationToken ct) =>
        Task.FromResult(new Quote(290_000, 0, 20_000, 310_000, null, [], TestPlatform.Start.AddMinutes(5),
            [new(TestPlatform.ProductId, 290_000, 1, 5, 1)]));
    public Task<CheckoutReceipt> Checkout(Guid account, Guid live, PlaceOrderRequest request, CancellationToken ct)
    {
        Interlocked.Increment(ref CheckoutCalls);
        if (CheckoutOverride is not null)
            return CheckoutOverride(request, ct);
        return Task.FromResult(Place(request));
    }
    public CheckoutReceipt Place(PlaceOrderRequest request)
    {
        var paymentStatus = string.Equals(request.PaymentMethod, "MoMo", StringComparison.OrdinalIgnoreCase)
            && !string.IsNullOrWhiteSpace(request.PaymentTransactionId)
            ? "Paid"
            : "Pending";
        var order = Orders.GetOrAdd(request.OperationId, operation =>
            new(Guid.NewGuid(), "SC-123", operation, "Pending", request.ExpectedTotal, TestPlatform.Start,
                request.PaymentMethod, paymentStatus, request.PaymentTransactionId));
        return new(order.OrderId, order.Status, order.Total);
    }
    public Task<Order> ByOperation(Guid account, string operation, CancellationToken ct) =>
        Orders.TryGetValue(operation, out var order) ? Task.FromResult(order) : throw ApiException.NotFound();
    public Task<Order> GetOrder(Guid account, Guid order, string operation, CancellationToken ct) =>
        ByOperation(account, operation, ct);
}
