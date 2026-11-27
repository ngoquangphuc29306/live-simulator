using System.Text;
using AgentApiService.Api;
using AgentApiService.Api.Controllers;
using AgentApiService.Application;
using AgentApiService.Infrastructure;
using AgentApiService.Infrastructure.Clients;
using Microsoft.AspNetCore.Authentication.JwtBearer;
using Microsoft.AspNetCore.Mvc;
using Microsoft.IdentityModel.Tokens;
using Shared.Common.Settings;

var builder = WebApplication.CreateBuilder(args);
builder.Services.AddAuthentication(JwtBearerDefaults.AuthenticationScheme).AddJwtBearer();
builder.Services.AddOptions<JwtBearerOptions>(JwtBearerDefaults.AuthenticationScheme).Configure<IConfiguration>((o, config) =>
{
    var jwt = config.GetRequiredSection("JwtSettings").Get<JwtSettings>()!;
    o.TokenValidationParameters = new TokenValidationParameters
    {
        ValidateIssuer = true, ValidIssuer = jwt.Issuer,
        ValidateAudience = true, ValidAudience = jwt.Audience,
        ValidateLifetime = true, ValidateIssuerSigningKey = true,
        IssuerSigningKey = new SymmetricSecurityKey(Encoding.UTF8.GetBytes(jwt.SecretKey))
    };
});
builder.Services.AddAuthorization();
builder.Services.AddControllers().AddJsonOptions(o => o.JsonSerializerOptions.Converters.Add(new UtcDateTimeConverter()));
builder.Services.Configure<ApiBehaviorOptions>(o =>
{
    o.SuppressMapClientErrors = true;
    o.InvalidModelStateResponseFactory = _ => WireJson.Result(ApiException.InvalidRequest().Body, 400);
});
builder.Services.AddDbContext<AgentApiContext>((sp, options) =>
    AgentDatabase.Configure(options, sp.GetRequiredService<IConfiguration>()));
builder.Services.AddSingleton(TimeProvider.System);
builder.Services.AddSingleton<SqliteWriteGate>();
builder.Services.AddSingleton<InternalJwt>();
builder.Services.AddSingleton<CommentLimiter>();
builder.Services.AddScoped<LiveReader>();
builder.Services.AddAgentPlatformClients();
builder.Services.AddAgentEvents();
builder.Services.AddAgentCommerce();

var app = builder.Build();
await AgentDatabase.Initialize(app.Services);
app.UseMiddleware<ApiErrors>();
app.UseStatusCodePages(async status =>
{
    var response = status.HttpContext.Response;
    var error = response.StatusCode switch
    {
        401 => Envelope.Fail("GRANT_INVALID", "Authentication required"),
        403 => Envelope.Fail("SCOPE_MISSING", "Access forbidden"),
        404 => ApiException.NotFound().Body,
        _ => Envelope.Fail("INVALID_REQUEST", "Request could not be processed")
    };
    await WireJson.Write(response, error, status.HttpContext.RequestAborted);
});
app.UseRouting();
app.UseAuthentication();
app.UseMiddleware<GrantAuth>();
app.UseAuthorization();
app.MapControllers();
app.Run();

public partial class Program;
