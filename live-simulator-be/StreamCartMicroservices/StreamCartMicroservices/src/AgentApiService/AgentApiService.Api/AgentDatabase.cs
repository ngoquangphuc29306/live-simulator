using AgentApiService.Infrastructure;
using Microsoft.EntityFrameworkCore;
using Microsoft.EntityFrameworkCore.Design;

namespace AgentApiService.Api;

public sealed class AgentApiContextFactory : IDesignTimeDbContextFactory<AgentApiContext>
{
    public AgentApiContext CreateDbContext(string[] args)
    {
        var options = new DbContextOptionsBuilder<AgentApiContext>();
        AgentDatabase.Configure(options, new ConfigurationBuilder().AddEnvironmentVariables().Build());
        return new(options.Options);
    }
}

internal static class AgentDatabase
{
    public static void Configure(DbContextOptionsBuilder options, IConfiguration config) =>
        options.UseNpgsql(config.GetConnectionString("PostgreSQL"),
            npgsql => npgsql.MigrationsHistoryTable("__EFMigrationsHistory", AgentApiContext.Schema));

    public static async Task Initialize(IServiceProvider services)
    {
        await using var scope = services.CreateAsyncScope();
        var db = scope.ServiceProvider.GetRequiredService<AgentApiContext>();
        var config = scope.ServiceProvider.GetRequiredService<IConfiguration>();
        if (db.UsesPostgres)
            await db.Database.MigrateAsync();
        else
            await db.Database.EnsureCreatedAsync();

        var id = config["AGENT_APP_ID"];
        var hash = config["AGENT_APP_SECRET_HASH"]?.ToLowerInvariant();
        var redirect = config["AGENT_APP_REDIRECT_URI"];
        if (id is null && hash is null && redirect is null)
            return;
        if (string.IsNullOrWhiteSpace(id) || id.Length > 128 ||
            !Uri.TryCreate(redirect, UriKind.Absolute, out var uri) ||
            uri.Scheme is not ("http" or "https") || uri.Fragment.Length != 0 || uri.UserInfo.Length != 0)
            throw new InvalidOperationException("Configure AGENT_APP_ID and an absolute HTTP(S) AGENT_APP_REDIRECT_URI.");

        if (hash is null || (hash != "change-me" && (hash.Length != 64 || !hash.All(Uri.IsHexDigit))))
            throw new InvalidOperationException("AGENT_APP_SECRET_HASH must be a SHA-256 hex digest.");

        var app = await db.Apps.FindAsync(id);
        if (app is null)
        {
            app = new AgentApp { Id = id, Name = id };
            db.Apps.Add(app);
        }
        if (id == "livedeal") app.Name = "Mo:Live";
        app.ClientSecretHash = hash;
        app.RedirectUri = uri.AbsoluteUri;
        app.IsActive = hash != "change-me";
        await db.SaveChangesAsync();
    }
}
