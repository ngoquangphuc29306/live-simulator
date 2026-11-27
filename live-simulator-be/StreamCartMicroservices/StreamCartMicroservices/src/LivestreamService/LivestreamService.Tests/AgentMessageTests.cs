using System.Security.Claims;
using System.Text.Json;
using LivestreamService.Api.Controllers;
using LivestreamService.Infrastructure.Hubs;
using Microsoft.AspNetCore.Authorization;
using Microsoft.AspNetCore.Mvc;
using Microsoft.AspNetCore.SignalR;
using Microsoft.Extensions.Configuration;
using Microsoft.Extensions.DependencyInjection;
using Moq;
using Shared.Common.Extensions;
using Xunit;

public class AgentMessageTests
{
    private static readonly Guid Live = Guid.NewGuid();

    [Fact]
    public async Task Broadcasts_to_live_group_with_isAgent()
    {
        var proxy = new Mock<IClientProxy>();
        object?[]? sent = null;
        proxy.Setup(p => p.SendCoreAsync("ReceiveLivestreamMessage", It.IsAny<object?[]>(), It.IsAny<CancellationToken>()))
            .Callback<string, object?[], CancellationToken>((_, args, _) => sent = args)
            .Returns(Task.CompletedTask);
        var hub = new Mock<IHubContext<SignalRChatHub>>();
        hub.Setup(h => h.Clients.Group($"livestream_{Live}")).Returns(proxy.Object);
        var sender = Guid.NewGuid();

        var result = await new InternalChatController(hub.Object)
            .AgentMessage(new AgentMessageRequest(Live, sender, "An (Agent)", "Dung tích bao nhiêu ạ?"));

        Assert.IsType<OkObjectResult>(result);
        var json = JsonSerializer.SerializeToElement(sent![0], new JsonSerializerOptions(JsonSerializerDefaults.Web));
        Assert.True(json.GetProperty("isAgent").GetBoolean());
        Assert.Equal(sender, json.GetProperty("senderId").GetGuid());
        Assert.Equal("An (Agent)", json.GetProperty("senderName").GetString());
        Assert.Equal("Dung tích bao nhiêu ạ?", json.GetProperty("message").GetString());
        Assert.True(json.TryGetProperty("timestamp", out _));
    }

    [Theory]
    [InlineData("true", true)]
    [InlineData("false", false)]
    [InlineData(null, false)]
    public async Task Internal_policy_requires_agent_claim(string? claim, bool allowed)
    {
        var services = new ServiceCollection().AddLogging();
        services.AddJwtAuthentication(new ConfigurationBuilder().Build());
        var auth = services.BuildServiceProvider().GetRequiredService<IAuthorizationService>();
        var identity = new ClaimsIdentity(new[] { new Claim(ClaimTypes.Role, "Customer") }, "Bearer");
        if (claim != null) identity.AddClaim(new Claim("agent", claim));

        var result = await auth.AuthorizeAsync(new ClaimsPrincipal(identity), null, "Internal");

        Assert.Equal(allowed, result.Succeeded);
    }

    [Fact]
    public void Endpoint_is_internal_only()
    {
        var type = typeof(InternalChatController);
        Assert.Equal("Internal", type.GetCustomAttributes(typeof(AuthorizeAttribute), false).Cast<AuthorizeAttribute>().Single().Policy);
        Assert.Equal("internal/livestream-chat", type.GetCustomAttributes(typeof(RouteAttribute), false).Cast<RouteAttribute>().Single().Template);
    }
}
