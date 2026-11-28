using System.IdentityModel.Tokens.Jwt;
using System.Net;
using System.Net.Http.Headers;
using System.Net.Http.Json;
using System.Security.Claims;
using System.Text;
using System.Text.Json;
using Microsoft.Extensions.Configuration;
using Microsoft.IdentityModel.Tokens;
using OrderService.Application.Interfaces;
using OrderService.Application.Services;

namespace OrderService.Infrastructure.Services
{
    // Calls the other services directly (not through the gateway, which never routes /internal).
    public class LiveSalesGateway : ILiveSalesGateway
    {
        private static readonly JsonSerializerOptions Json = new(JsonSerializerDefaults.Web);

        private readonly HttpClient _http;
        private readonly IConfiguration _configuration;
        private readonly IShopServiceClient _shops;

        public LiveSalesGateway(HttpClient http, IConfiguration configuration, IShopServiceClient shops)
        {
            _http = http;
            _configuration = configuration;
            _shops = shops;
        }

        private string Url(string service, string path) =>
            $"{(_configuration[$"ServiceUrls:{service}"] ?? throw new InvalidOperationException($"ServiceUrls:{service} is not set")).TrimEnd('/')}/{path}";

        private Task<HttpResponseMessage> SendAsync(HttpMethod method, string url, Guid accountId, object? body = null)
        {
            var request = new HttpRequestMessage(method, url);
            if (body != null) request.Content = JsonContent.Create(body, options: Json);
            request.Headers.Authorization = new AuthenticationHeaderValue("Bearer", InternalToken(accountId));
            return _http.SendAsync(request);
        }

        // Short-lived service token; the agent=true claim is what /internal endpoints require.
        private string InternalToken(Guid accountId)
        {
            var key = new SymmetricSecurityKey(Encoding.UTF8.GetBytes(_configuration["JwtSettings:SecretKey"]!));
            var token = new JwtSecurityToken(
                _configuration["JwtSettings:Issuer"],
                _configuration["JwtSettings:Audience"],
                new[] { new Claim("id", accountId.ToString()), new Claim(ClaimTypes.Role, "Customer"), new Claim("agent", "true") },
                expires: DateTime.UtcNow.AddMinutes(5),
                signingCredentials: new SigningCredentials(key, SecurityAlgorithms.HmacSha256));
            return new JwtSecurityTokenHandler().WriteToken(token);
        }

        private static async Task<T> ReadAsync<T>(HttpResponseMessage response)
        {
            response.EnsureSuccessStatusCode();
            return (await response.Content.ReadFromJsonAsync<T>(Json))!;
        }

        public async Task<LiveSale?> GetSaleAsync(Guid livestreamId)
        {
            var response = await SendAsync(HttpMethod.Get, Url("LivestreamService", $"internal/livestreams/{livestreamId}/sale"), Guid.Empty);
            return response.StatusCode == HttpStatusCode.NotFound ? null : await ReadAsync<LiveSale>(response);
        }

        public async Task<ShopPricing> GetShopPricingAsync(Guid shopId, string? voucherCode, string? operationId)
        {
            var query = $"voucherCode={Uri.EscapeDataString(voucherCode ?? "")}&operationId={Uri.EscapeDataString(operationId ?? "")}";
            return await ReadAsync<ShopPricing>(await SendAsync(HttpMethod.Get, Url("ShopService", $"internal/shops/{shopId}/pricing?{query}"), Guid.Empty));
        }

        public async Task<string?> ReserveAsync(Guid liveProductId, string operationId, int quantity, int expectedVersion)
        {
            var response = await SendAsync(HttpMethod.Post, Url("LivestreamService", $"internal/livestream-products/{liveProductId}/reserve"),
                Guid.Empty, new { operationId, quantity, expectedVersion });
            if (response.StatusCode is HttpStatusCode.Conflict or HttpStatusCode.NotFound)
                return (await response.Content.ReadFromJsonAsync<ErrorBody>(Json))?.Code ?? "PRICE_CHANGED";
            response.EnsureSuccessStatusCode();
            return null;
        }

        // Stock and voucher use live in different services; both releases are safe to repeat.
        public async Task ReleaseAsync(string operationId)
        {
            (await SendAsync(HttpMethod.Post, Url("LivestreamService", "internal/livestream-products/release"), Guid.Empty, new { operationId }))
                .EnsureSuccessStatusCode();
            (await SendAsync(HttpMethod.Post, Url("ShopService", "internal/vouchers/release"), Guid.Empty, new { operationId }))
                .EnsureSuccessStatusCode();
        }

        public async Task<bool> UseVoucherAsync(Guid voucherId, string operationId, Guid accountId)
        {
            var response = await SendAsync(HttpMethod.Post, Url("ShopService", $"internal/vouchers/{voucherId}/use"), Guid.Empty, new { operationId, accountId });
            if (response.StatusCode == HttpStatusCode.Conflict) return false;
            response.EnsureSuccessStatusCode();
            return true;
        }

        public async Task<ParcelAddress?> GetDeliveryAddressAsync(Guid accountId, Guid? addressId)
        {
            var path = addressId == null ? "api/addresses/default-shipping" : $"api/addresses/{addressId}";
            var response = await SendAsync(HttpMethod.Get, Url("AccountService", path), accountId);
            if (response.StatusCode == HttpStatusCode.NotFound) return null;
            var address = (await ReadAsync<AddressEnvelope>(response)).Data;
            // The by-id endpoint does not check ownership itself.
            if (address == null || address.AccountId != accountId) return null;
            return new ParcelAddress(address.RecipientName ?? "", address.PhoneNumber ?? "", address.Street ?? "",
                address.Ward ?? "", address.District ?? "", address.City ?? "", address.PostalCode ?? "");
        }

        public async Task<ParcelAddress?> GetShopAddressAsync(Guid shopId)
        {
            var address = await _shops.GetShopAddressAsync(shopId);
            return address == null ? null : new ParcelAddress(address.RecipientName ?? "", address.PhoneNumber ?? "", address.Street ?? "",
                address.Ward ?? "", address.District ?? "", address.City ?? "", address.PostalCode ?? "");
        }

        private record ErrorBody(string? Code);
        private record AddressEnvelope(AddressBody? Data);
        private record AddressBody(Guid AccountId, string? RecipientName, string? PhoneNumber, string? Street,
            string? Ward, string? District, string? City, string? PostalCode);
    }
}
