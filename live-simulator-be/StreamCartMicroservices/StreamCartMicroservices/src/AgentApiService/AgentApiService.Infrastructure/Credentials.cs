using System.IdentityModel.Tokens.Jwt;
using System.Security.Claims;
using System.Security.Cryptography;
using System.Text;
using Microsoft.AspNetCore.WebUtilities;
using Microsoft.Extensions.Configuration;
using Microsoft.IdentityModel.Tokens;
using Shared.Common.Settings;

namespace AgentApiService.Infrastructure;

public static class Credentials
{
    public static string Hash(string value) =>
        Convert.ToHexString(SHA256.HashData(Encoding.UTF8.GetBytes(value))).ToLowerInvariant();

    public static bool Matches(string computed, string stored) =>
        CryptographicOperations.FixedTimeEquals(Encoding.ASCII.GetBytes(computed), Encoding.ASCII.GetBytes(stored));

    public static string NewSecret() => WebEncoders.Base64UrlEncode(RandomNumberGenerator.GetBytes(32));
}

public sealed class InternalJwt(IConfiguration config, TimeProvider clock)
{
    public string ForAccount(Guid accountId)
    {
        var settings = config.GetSection("JwtSettings").Get<JwtSettings>() ?? new();
        var key = new SymmetricSecurityKey(Encoding.UTF8.GetBytes(settings.SecretKey));
        var token = new JwtSecurityToken(settings.Issuer, settings.Audience,
            [new("id", accountId.ToString()), new(ClaimTypes.Role, "Customer"), new("agent", "true")],
            expires: clock.GetUtcNow().AddMinutes(5).UtcDateTime,
            signingCredentials: new(key, SecurityAlgorithms.HmacSha256));
        return new JwtSecurityTokenHandler().WriteToken(token);
    }
}

// PostgreSQL coordinates through the database; SQLite's in-memory tests serialize short writes.
public sealed class SqliteWriteGate
{
    private readonly SemaphoreSlim gate = new(1);

    public async Task<T> Run<T>(AgentApiContext db, Func<Task<T>> write, CancellationToken ct)
    {
        if (db.UsesPostgres)
            return await write();

        await gate.WaitAsync(ct);
        try { return await write(); }
        finally { gate.Release(); }
    }
}
