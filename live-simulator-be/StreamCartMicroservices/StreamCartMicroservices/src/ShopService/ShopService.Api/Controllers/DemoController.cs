using MediatR;
using Microsoft.AspNetCore.Authorization;
using Microsoft.AspNetCore.Mvc;
using Shared.Common;
using Shared.Common.Services.User;
using ShopService.Application.Commands.Voucher;
using ShopService.Application.DTOs;
using ShopService.Application.Interfaces;
using ShopService.Domain.Enums;
using System.Net.Http.Json;
using System.Security.Cryptography;
using System.Text.Json;

namespace ShopService.Api.Controllers
{
    [ApiController]
    [Route("api/demo")]
    public class DemoController : ControllerBase
    {
        // AccountService binds enums as integers (no string-enum converter): AccountService.Domain.Enums.RoleType / AddressType
        private const int RoleCustomer = 1;
        private const int RoleSeller = 2;
        private const int AddressTypeShipping = 2;

        private const string LiveVoucherCode = "LIVE200K";
        private const string ShopVoucherCode = "SHOP5";

        private readonly IHttpClientFactory _httpClientFactory;
        private readonly IConfiguration _configuration;
        private readonly IShopManagementService _shopManagementService;
        private readonly IShopVoucherRepository _voucherRepository;
        private readonly IProductServiceClient _productServiceClient;
        private readonly IMediator _mediator;
        private readonly ICurrentUserService _currentUserService;
        private readonly ILogger<DemoController> _logger;

        public DemoController(
            IHttpClientFactory httpClientFactory,
            IConfiguration configuration,
            IShopManagementService shopManagementService,
            IShopVoucherRepository voucherRepository,
            IProductServiceClient productServiceClient,
            IMediator mediator,
            ICurrentUserService currentUserService,
            ILogger<DemoController> logger)
        {
            _httpClientFactory = httpClientFactory;
            _configuration = configuration;
            _shopManagementService = shopManagementService;
            _voucherRepository = voucherRepository;
            _productServiceClient = productServiceClient;
            _mediator = mediator;
            _currentUserService = currentUserService;
            _logger = logger;
        }

        private string AccountUrl => (_configuration["ServiceUrls:AccountService"] ?? "http://account-service").TrimEnd('/');
        private string ProductUrl => (_configuration["ServiceUrls:ProductService"] ?? "http://product-service").TrimEnd('/');

        [HttpPost("sample-catalog")]
        [Authorize(Roles = "Seller")]
        public async Task<IActionResult> CreateSampleCatalog()
        {
            if (!DemoMode.IsOn) return DemoDisabled();

            var accountId = _currentUserService.GetUserId();
            var shopId = await ResolveShopIdAsync(accountId);
            if (shopId == null)
                return BadRequest(Error("SHOP_NOT_FOUND", "Tài khoản chưa có shop."));

            try
            {
                var bearer = HttpContext.Request.Headers["Authorization"].ToString().Replace("Bearer ", "");
                var seeded = await SeedSampleCatalogAsync(shopId.Value, accountId, bearer);
                if (seeded == null)
                    return Conflict(Error("ALREADY_SEEDED", "Catalog mẫu đã được tạo cho shop này."));

                return Ok(new
                {
                    success = true,
                    data = new { shopId = shopId.Value, productsCreated = seeded.Value.Products, vouchersCreated = seeded.Value.Vouchers },
                    error = (object?)null
                });
            }
            catch (Exception ex)
            {
                _logger.LogError(ex, "Sample catalog seeding failed for shop {ShopId}", shopId);
                return StatusCode(502, Error("SEED_FAILED", "Không tạo được catalog mẫu."));
            }
        }

        [HttpPost("kit")]
        [AllowAnonymous]
        public async Task<IActionResult> CreateKit()
        {
            if (!DemoMode.IsOn) return DemoDisabled();

            var tag = RandomNumberGenerator.GetHexString(6).ToLowerInvariant();
            var seller = (Username: $"demoseller{tag}", Password: RandomPassword());
            var buyer = (Username: $"demobuyer{tag}", Password: RandomPassword());

            try
            {
                await RegisterAsync(seller.Username, seller.Password, "Demo Seller", RoleSeller);
                await RegisterAsync(buyer.Username, buyer.Password, "Demo Buyer", RoleCustomer);
                var (sellerId, sellerToken) = await LoginAsync(seller.Username, seller.Password);
                var (_, buyerToken) = await LoginAsync(buyer.Username, buyer.Password);

                var shop = await _shopManagementService.CreateShopAsync(new CreateShopDto
                {
                    ShopName = $"Shop Demo {tag}",
                    Description = "Shop dùng để trình diễn LiveDeal.",
                    Street = "12 Nguyễn Huệ",
                    Ward = "Bến Nghé",
                    District = "Quận 1",
                    City = "TP. Hồ Chí Minh",
                    Country = "Việt Nam",
                    PostalCode = "700000",
                    PhoneNumber = RandomPhone(),
                    BankName = "Demo Bank",
                    BankNumber = "0000000000",
                    Tax = "0000000000"
                }, sellerId, sellerToken);

                await SeedSampleCatalogAsync(shop.Id, sellerId, sellerToken);

                await SendAsync(HttpMethod.Post, $"{AccountUrl}/api/addresses", new
                {
                    recipientName = "Demo Buyer",
                    street = "34 Lê Lợi",
                    ward = "Bến Thành",
                    district = "Quận 1",
                    city = "TP. Hồ Chí Minh",
                    country = "Việt Nam",
                    postalCode = "700000",
                    phoneNumber = RandomPhone(),
                    isDefaultShipping = true,
                    type = AddressTypeShipping
                }, buyerToken);

                return Ok(new
                {
                    success = true,
                    data = new
                    {
                        seller = new { username = seller.Username, password = seller.Password, shopId = shop.Id },
                        buyer = new { username = buyer.Username, password = buyer.Password }
                    },
                    error = (object?)null
                });
            }
            catch (Exception ex)
            {
                _logger.LogError(ex, "Demo kit creation failed");
                return StatusCode(502, Error("KIT_FAILED", "Không tạo được bộ demo."));
            }
        }

        private async Task<Guid?> ResolveShopIdAsync(Guid accountId)
        {
            if (Guid.TryParse(_currentUserService.GetShopId(), out var claimShopId)) return claimShopId;
            var shops = await _shopManagementService.GetShopsByAccountIdAsync(accountId);
            return shops.FirstOrDefault()?.Id;
        }

        private async Task<(int Products, int Vouchers)?> SeedSampleCatalogAsync(Guid shopId, Guid accountId, string bearer)
        {
            var existingVouchers = await _voucherRepository.GetVouchersByShopAsync(shopId);
            if (await _productServiceClient.GetProductCountByShopIdAsync(shopId, activeOnly: false) > 0
                || existingVouchers.Any(v => v.Code.StartsWith(LiveVoucherCode, StringComparison.OrdinalIgnoreCase)))
                return null;

            var tag = shopId.ToString("N")[..8].ToUpperInvariant();
            var products = SampleProducts(shopId, tag);
            foreach (var product in products)
                await SendAsync(HttpMethod.Post, $"{ProductUrl}/api/products/complete", product, bearer);

            var vouchers = 0;
            var now = DateTime.UtcNow;
            var createdBy = accountId.ToString();

            var live = await CreateVoucherAsync(new CreateShopVoucherCommand
            {
                ShopId = shopId,
                Code = LiveVoucherCode,
                Description = "Giảm 200.000đ cho đơn từ 1.000.000đ (tung trong live)",
                Type = VoucherType.FixedAmount,
                Value = 200_000,
                MinOrderAmount = 1_000_000,
                StartDate = now.AddMinutes(-1),
                EndDate = now.AddYears(1),
                AvailableQuantity = 20,
                CreatedBy = createdBy
            }, tag);
            await _mediator.Send(new DeactivateVoucherCommand { Id = live, ModifiedBy = createdBy });
            vouchers++;

            await CreateVoucherAsync(new CreateShopVoucherCommand
            {
                ShopId = shopId,
                Code = ShopVoucherCode,
                Description = "Giảm 5% tối đa 50.000đ",
                Type = VoucherType.Percentage,
                Value = 5,
                MaxValue = 50_000,
                MinOrderAmount = 0,
                StartDate = now.AddMinutes(-1),
                EndDate = now.AddYears(1),
                AvailableQuantity = 1000,
                CreatedBy = createdBy
            }, tag);
            vouchers++;

            return (products.Length, vouchers);
        }

        // shortcut: voucher codes are globally unique (ShopContext index), so a second demo shop gets a suffixed code; lift when codes become per-shop (P1 migration)
        private async Task<Guid> CreateVoucherAsync(CreateShopVoucherCommand command, string tag)
        {
            if (!await _voucherRepository.IsCodeUniqueAsync(command.Code))
                command.Code = $"{command.Code}-{tag[..4]}";
            return (await _mediator.Send(command)).Id;
        }

        private static object[] SampleProducts(Guid shopId, string tag)
        {
            object Product(string name, string code, decimal price, int stock, params (string Name, string Value)[][] variants)
            {
                var hasVariant = variants.Length > 0;
                return new
                {
                    productName = name,
                    description = $"{name} - hàng mẫu cho bản demo.",
                    sku = $"DEMO-{code}-{tag}",
                    basePrice = price,
                    stockQuantity = stock,
                    weight = 500m,
                    length = 20m,
                    width = 20m,
                    height = 20m,
                    hasVariant,
                    shopId,
                    attributes = variants.SelectMany(v => v).GroupBy(a => a.Name)
                        .Select(g => new { name = g.Key, values = g.Select(a => a.Value).Distinct().ToArray() }).ToArray(),
                    variants = variants.Select((v, i) => new
                    {
                        sku = $"DEMO-{code}-{tag}-V{i + 1}",
                        price,
                        stock,
                        attributes = v.Select(a => new { attributeName = a.Name, attributeValue = a.Value }).ToArray()
                    }).ToArray()
                };
            }

            return new[]
            {
                Product("Nồi chiên không dầu AF-500", "AF500", 1_590_000, 5),
                Product("Nồi chiên AF-700", "AF700", 1_890_000, 20,
                    new[] { ("capacity_liter", "7"), ("warranty_months", "24") }),
                Product("Ấm siêu tốc K1", "K1", 290_000, 20,
                    new[] { ("capacity_liter", "1.7") }),
                Product("Tai nghe ANC H2", "H2", 749_000, 20,
                    new[] { ("color", "Đen") }, new[] { ("color", "Trắng") }),
                Product("Máy xay sinh tố BE3", "BE3", 890_000, 20,
                    new[] { ("warranty_months", "12") })
            };
        }

        private Task RegisterAsync(string username, string password, string fullname, int role) =>
            SendAsync(HttpMethod.Post, $"{AccountUrl}/api/auth/register", new
            {
                username,
                email = $"{username}@demo.livedeal.test",
                password,
                phoneNumber = RandomPhone(),
                fullname,
                role
            }, null);

        private async Task<(Guid AccountId, string Token)> LoginAsync(string username, string password)
        {
            var response = await SendAsync(HttpMethod.Post, $"{AccountUrl}/api/auth/login", new { username, password }, null);
            var data = Prop(response, "data");
            return (Guid.Parse(Prop(Prop(data, "account"), "id").GetString()!), Prop(data, "token").GetString()!);
        }

        private async Task<JsonElement> SendAsync(HttpMethod method, string url, object body, string? bearer)
        {
            using var request = new HttpRequestMessage(method, url) { Content = JsonContent.Create(body) };
            if (bearer != null) request.Headers.Authorization = new System.Net.Http.Headers.AuthenticationHeaderValue("Bearer", bearer);

            using var response = await _httpClientFactory.CreateClient().SendAsync(request);
            var text = await response.Content.ReadAsStringAsync();
            if (!response.IsSuccessStatusCode)
                throw new InvalidOperationException($"Downstream {method} {new Uri(url).AbsolutePath} failed with status {(int)response.StatusCode}");

            using var doc = JsonDocument.Parse(text);
            return doc.RootElement.Clone();
        }

        private static JsonElement Prop(JsonElement element, string name) =>
            element.EnumerateObject().First(p => string.Equals(p.Name, name, StringComparison.OrdinalIgnoreCase)).Value;

        private static string RandomPassword()
        {
            const string upper = "ABCDEFGHJKLMNPQRSTUVWXYZ", lower = "abcdefghijkmnopqrstuvwxyz", digits = "23456789", symbols = "!@#$%";
            var groups = new[] { upper, lower, digits, symbols, upper + lower + digits };
            var chars = groups.Concat(Enumerable.Repeat(upper + lower + digits, 7))
                .Select(g => g[RandomNumberGenerator.GetInt32(g.Length)]).ToArray();
            RandomNumberGenerator.Shuffle(chars.AsSpan());
            return new string(chars);
        }

        private static string RandomPhone() => "09" + RandomNumberGenerator.GetInt32(0, 100_000_000).ToString("D8");

        private IActionResult DemoDisabled() =>
            NotFound(Error("DEMO_MODE_DISABLED", "Demo mode is disabled"));

        private static object Error(string code, string message) =>
            new { success = false, data = (object?)null, error = new { code, message } };
    }
}
