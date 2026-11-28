using System.IdentityModel.Tokens.Jwt;
using System.Security.Claims;
using System.Text;
using Microsoft.Extensions.Configuration;
using Microsoft.IdentityModel.Tokens;

namespace OrderService.Infrastructure.Services
{
    public static class ServiceToken
    {
        // Short-lived; the agent=true claim is what the "Internal" policy requires.
        public static string Internal(IConfiguration configuration, Guid accountId)
        {
            var key = new SymmetricSecurityKey(Encoding.UTF8.GetBytes(configuration["JwtSettings:SecretKey"]!));
            var token = new JwtSecurityToken(
                configuration["JwtSettings:Issuer"],
                configuration["JwtSettings:Audience"],
                new[] { new Claim("id", accountId.ToString()), new Claim(ClaimTypes.Role, "Customer"), new Claim("agent", "true") },
                expires: DateTime.UtcNow.AddMinutes(5),
                signingCredentials: new SigningCredentials(key, SecurityAlgorithms.HmacSha256));
            return new JwtSecurityTokenHandler().WriteToken(token);
        }
    }
}
