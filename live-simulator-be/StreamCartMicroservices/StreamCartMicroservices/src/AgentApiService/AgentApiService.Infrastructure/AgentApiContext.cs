using System.Text.Json;
using AgentApiService.Application;
using Microsoft.EntityFrameworkCore;
using Microsoft.EntityFrameworkCore.Metadata;
using Microsoft.EntityFrameworkCore.Storage.ValueConversion;

namespace AgentApiService.Infrastructure;

public sealed class AgentApp
{
    public string Id { get; set; } = "";
    public string Name { get; set; } = "";
    public string ClientSecretHash { get; set; } = "";
    public string RedirectUri { get; set; } = "";
    public bool IsActive { get; set; }
}

public sealed class AgentGrant
{
    public Guid Id { get; set; }
    public string AppId { get; set; } = "";
    public Guid AccountId { get; set; }
    public string TokenHash { get; set; } = "";
    public string[] Scopes { get; set; } = [];
    public long MaxOrderTotalVnd { get; set; }
    public int MaxOrdersPerDay { get; set; }
    public string[] AllowedPaymentMethods { get; set; } = [];
    public int MaxCommentsPerLivePerMinute { get; set; }
    public DateTime CreatedAt { get; set; }
    public DateTime ExpiresAt { get; set; }
    public DateTime? RevokedAt { get; set; }

    public GrantContext ToContext() => new(Id, AppId, AccountId, Scopes,
        new(MaxOrderTotalVnd, MaxOrdersPerDay, AllowedPaymentMethods, MaxCommentsPerLivePerMinute));
}

public sealed class ConnectCode
{
    public string CodeHash { get; set; } = "";
    public string AppId { get; set; } = "";
    public Guid AccountId { get; set; }
    public string[] Scopes { get; set; } = [];
    public Limits Limits { get; set; } = null!;
    public DateTime ExpiresAt { get; set; }
    public DateTime? UsedAt { get; set; }
}

public sealed class IdempotencyKey
{
    public Guid GrantId { get; set; }
    public string Key { get; set; } = "";
    public string RequestHash { get; set; } = "";
    public string Status { get; set; } = "in_progress";
    public string? Response { get; set; }
    public DateTime CreatedAt { get; set; }
}

public sealed class GrantOrder
{
    public string OperationId { get; set; } = "";
    public Guid GrantId { get; set; }
    public Guid LiveId { get; set; }
    public Guid? OrderId { get; set; }
    public string Status { get; set; } = "placing";
    public DateTime CreatedAt { get; set; }
}

public sealed class AgentApiContext(DbContextOptions<AgentApiContext> options) : DbContext(options)
{
    public const string Schema = "agent_api";
    public DbSet<AgentApp> Apps => Set<AgentApp>();
    public DbSet<AgentGrant> Grants => Set<AgentGrant>();
    public DbSet<ConnectCode> ConnectCodes => Set<ConnectCode>();
    public DbSet<IdempotencyKey> IdempotencyKeys => Set<IdempotencyKey>();
    public DbSet<GrantOrder> Orders => Set<GrantOrder>();
    public bool UsesPostgres => Database.IsNpgsql();

    protected override void OnModelCreating(ModelBuilder model)
    {
        if (UsesPostgres)
            model.HasDefaultSchema(Schema);

        var apps = model.Entity<AgentApp>().ToTable("agent_apps");
        apps.Property(x => x.Id).HasMaxLength(128);
        apps.Property(x => x.ClientSecretHash).HasMaxLength(64);

        var grants = model.Entity<AgentGrant>().ToTable("agent_grants");
        grants.Property(x => x.TokenHash).HasMaxLength(64);
        grants.HasIndex(x => x.TokenHash).IsUnique();
        grants.HasIndex(x => x.AccountId);
        grants.HasOne<AgentApp>().WithMany().HasForeignKey(x => x.AppId);

        var codes = model.Entity<ConnectCode>().ToTable("connect_codes");
        codes.HasKey(x => x.CodeHash);
        codes.Property(x => x.CodeHash).HasMaxLength(64);
        codes.HasOne<AgentApp>().WithMany().HasForeignKey(x => x.AppId);
        codes.Property(x => x.Limits).HasConversion(
            x => JsonSerializer.Serialize(x, WireJson.Options),
            x => JsonSerializer.Deserialize<Limits>(x, WireJson.Options)!);
        if (UsesPostgres)
            codes.Property(x => x.Limits).HasColumnType("jsonb");

        var idem = model.Entity<IdempotencyKey>().ToTable("idempotency_keys");
        idem.HasKey(x => new { x.GrantId, x.Key });
        idem.Property(x => x.Key).HasMaxLength(256);
        idem.Property(x => x.RequestHash).HasMaxLength(64);
        idem.HasIndex(x => x.CreatedAt);
        idem.HasOne<AgentGrant>().WithMany().HasForeignKey(x => x.GrantId);

        var orders = model.Entity<GrantOrder>().ToTable("grant_orders");
        orders.HasKey(x => x.OperationId);
        orders.Property(x => x.OperationId).HasMaxLength(256);
        orders.HasIndex(x => new { x.GrantId, x.CreatedAt });
        orders.HasIndex(x => new { x.GrantId, x.OrderId });
        orders.HasOne<AgentGrant>().WithMany().HasForeignKey(x => x.GrantId);

        foreach (var property in model.Model.GetEntityTypes().SelectMany(t => t.GetProperties()))
        {
            property.SetColumnName(string.Concat(property.Name.Select((c, i) =>
                char.IsUpper(c) && i > 0 ? $"_{char.ToLowerInvariant(c)}" : char.ToLowerInvariant(c).ToString())));
            if (!UsesPostgres && (property.ClrType == typeof(DateTime) || property.ClrType == typeof(DateTime?)))
                property.SetValueConverter(new ValueConverter<DateTime, DateTime>(x => x,
                    x => DateTime.SpecifyKind(x, DateTimeKind.Utc)));
        }
    }
}
