using System.Security.Claims;
using LivestreamService.Application.Interfaces;
using LivestreamService.Domain.Entities;
using LivestreamService.Infrastructure.Hubs;
using MediatR;
using Microsoft.AspNetCore.SignalR;
using Microsoft.Extensions.Logging.Abstractions;
using Moq;
using Shared.Common.Services.User;
using Xunit;

// A private chat is between one buyer and one shop; anyone else who knows its id gets nothing.
public class PrivateChatAccessTests
{
    private static readonly Guid Buyer = Guid.NewGuid();
    private static readonly Guid Shop = Guid.NewGuid();
    private static readonly Guid Room = Guid.NewGuid();

    private readonly Mock<IGroupManager> _groups = new();
    private readonly Mock<IHubCallerClients> _clients = new();
    private readonly Mock<IClientProxy> _room = new();
    private readonly Mock<ISingleClientProxy> _caller = new();

    private SignalRChatHub Hub(Guid user, Guid? userShop = null)
    {
        var rooms = new Mock<IChatRoomRepository>();
        rooms.Setup(r => r.GetByIdAsync(Room.ToString())).ReturnsAsync(new ChatRoom { Id = Room, UserId = Buyer, ShopId = Shop });
        var accounts = new Mock<IAccountServiceClient>();
        accounts.Setup(a => a.GetAccountByIdAsync(user)).ReturnsAsync(new AccountDTO { ShopId = userShop });

        var context = new Mock<HubCallerContext>();
        context.Setup(c => c.ConnectionId).Returns("conn");
        context.Setup(c => c.User).Returns(new ClaimsPrincipal(new ClaimsIdentity([new Claim("id", user.ToString())], "test")));
        _clients.Setup(c => c.Group(It.IsAny<string>())).Returns(_room.Object);
        _clients.Setup(c => c.OthersInGroup(It.IsAny<string>())).Returns(_room.Object);
        _clients.Setup(c => c.Caller).Returns(_caller.Object);

        return new SignalRChatHub(NullLogger<SignalRChatHub>.Instance, new Mock<ICurrentUserService>().Object,
            new Mock<IStreamViewRepository>().Object, new Mock<ILivestreamRepository>().Object, accounts.Object,
            new Mock<IMediator>().Object, new Mock<ILivestreamProductRepository>().Object, rooms.Object)
        { Context = context.Object, Groups = _groups.Object, Clients = _clients.Object };
    }

    private static async Task UseEveryRoomMethod(SignalRChatHub hub, string room)
    {
        await hub.JoinDirectChatRoom(room);
        await hub.SendMessageToChatRoom(room, "hi");
        await hub.SetTypingStatus(room, true);
        await hub.LeaveDirectChatRoom(room);
    }

    [Fact]
    public async Task A_stranger_can_neither_listen_nor_speak()
    {
        await UseEveryRoomMethod(Hub(Guid.NewGuid(), userShop: Guid.NewGuid()), Room.ToString());
        await UseEveryRoomMethod(Hub(Guid.NewGuid()), Guid.NewGuid().ToString());
        await UseEveryRoomMethod(Hub(Buyer), "not-a-guid");

        Assert.Empty(_groups.Invocations);
        Assert.Empty(_room.Invocations);
    }

    [Theory]
    [InlineData(true)]
    [InlineData(false)]
    public async Task The_buyer_and_the_shops_people_can(bool asBuyer)
    {
        var hub = asBuyer ? Hub(Buyer) : Hub(Guid.NewGuid(), userShop: Shop);

        await UseEveryRoomMethod(hub, Room.ToString());

        _groups.Verify(g => g.AddToGroupAsync("conn", $"chatroom_{Room}", default), Times.Once);
        Assert.Contains(_room.Invocations, i => (string)i.Arguments[0] == "ReceiveChatMessage");
    }

    // Access tokens arrive in the query string and headers of the hub connection.
    [Fact]
    public void Connection_headers_and_query_are_never_logged()
    {
        var root = Path.GetFullPath(Path.Combine(AppContext.BaseDirectory, "../../../.."));
        var sources = Directory.GetFiles(root, "*.cs", SearchOption.AllDirectories)
            .Where(p => !p.Contains("Tests") && !p.Contains($"{Path.DirectorySeparatorChar}obj{Path.DirectorySeparatorChar}"));
        var logging = new System.Text.RegularExpressions.Regex(
            @"Request\.(Headers|Query)\.Select|Request\.QueryString\b[^;]*\)\s*;|Log\w*\([^;]*Request\.(Headers|Query)",
            System.Text.RegularExpressions.RegexOptions.Singleline);
        Assert.DoesNotContain(sources, p => logging.IsMatch(File.ReadAllText(p)));
    }
}
