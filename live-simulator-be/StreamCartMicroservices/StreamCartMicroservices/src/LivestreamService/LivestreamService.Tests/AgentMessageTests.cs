using System.Security.Claims;
using System.Text.Json;
using LivestreamService.Api.Controllers;
using LivestreamService.Application.Interfaces;
using LivestreamService.Domain.Entities;
using Microsoft.Extensions.Logging.Abstractions;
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

        LivestreamChat? stored = null;
        var chats = new Mock<ILivestreamChatRepository>();
        chats.Setup(c => c.InsertAsync(It.IsAny<LivestreamChat>())).Callback<LivestreamChat>(m => stored = m)
            .Returns(Task.CompletedTask);

        var result = await new InternalChatController(hub.Object, chats.Object, NullLogger<InternalChatController>.Instance)
            .AgentMessage(new AgentMessageRequest(Live, sender, "An (Agent)", "Dung tích bao nhiêu ạ?"));

        // Kept in the history, so someone opening the page later still sees the question.
        Assert.Equal(("Agent", "An (Agent)", "Dung tích bao nhiêu ạ?", Live, sender),
            (stored!.SenderType, stored.SenderName, stored.Message, stored.LivestreamId, stored.SenderId));

        Assert.IsType<OkObjectResult>(result);
        var json = JsonSerializer.SerializeToElement(sent![0], new JsonSerializerOptions(JsonSerializerDefaults.Web));
        Assert.True(json.GetProperty("isAgent").GetBoolean());
        Assert.Equal(sender, json.GetProperty("senderId").GetGuid());
        Assert.Equal("An (Agent)", json.GetProperty("senderName").GetString());
        Assert.Equal("Dung tích bao nhiêu ạ?", json.GetProperty("message").GetString());
        Assert.True(json.TryGetProperty("timestamp", out _));
    }

    [Fact]
    public async Task A_history_that_cannot_be_written_does_not_stop_the_question()
    {
        var proxy = new Mock<IClientProxy>();
        var hub = new Mock<IHubContext<SignalRChatHub>>();
        hub.Setup(h => h.Clients.Group($"livestream_{Live}")).Returns(proxy.Object);
        var chats = new Mock<ILivestreamChatRepository>();
        chats.Setup(c => c.InsertAsync(It.IsAny<LivestreamChat>())).ThrowsAsync(new TimeoutException());

        var result = await new InternalChatController(hub.Object, chats.Object, NullLogger<InternalChatController>.Instance)
            .AgentMessage(new AgentMessageRequest(Live, Guid.NewGuid(), "An (Agent)", "Còn hàng không ạ?"));

        Assert.IsType<OkObjectResult>(result);
        proxy.Verify(p => p.SendCoreAsync("ReceiveLivestreamMessage", It.IsAny<object?[]>(), It.IsAny<CancellationToken>()));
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
