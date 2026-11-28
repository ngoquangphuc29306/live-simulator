using LivestreamService.Infrastructure.Consumers;
using LivestreamService.Infrastructure.Hubs;
using MassTransit;
using Microsoft.AspNetCore.SignalR;
using Moq;
using Shared.Messaging.Event.LivestreamEvents;
using Xunit;

public class VoucherBroadcastTests
{
    private readonly Mock<IClientProxy> _viewers = new();
    private readonly Mock<IHubClients> _clients = new();
    private IReadOnlyList<string>? _groups;

    private async Task Consume(LivestreamVoucherChangedEvent message)
    {
        _clients.Setup(c => c.Groups(It.IsAny<IReadOnlyList<string>>()))
            .Callback<IReadOnlyList<string>>(groups => _groups = groups)
            .Returns(_viewers.Object);
        var hub = new Mock<IHubContext<SignalRChatHub>>();
        hub.Setup(h => h.Clients).Returns(_clients.Object);
        var context = Mock.Of<ConsumeContext<LivestreamVoucherChangedEvent>>(c => c.Message == message);

        await new LivestreamVoucherChangedConsumer(hub.Object).Consume(context);
    }

    private static LivestreamVoucherChangedEvent Voucher(bool started, Guid? target = null) => new()
    {
        VoucherId = Guid.NewGuid(), LivestreamId = Guid.NewGuid(), Started = started, Code = "LIVE200K",
        Type = 2, Value = 200_000m, EndsAt = DateTime.UtcNow.AddHours(1), TargetAccountId = target
    };

    [Theory]
    [InlineData(true, "LivestreamVoucherStarted")]
    [InlineData(false, "LivestreamVoucherEnded")]
    public async Task Public_voucher_reaches_both_viewer_groups(bool started, string method)
    {
        var message = Voucher(started);
        await Consume(message);

        Assert.Equal([$"livestream_{message.LivestreamId}", $"livestream_viewers_{message.LivestreamId}"], _groups);
        _viewers.Verify(v => v.SendCoreAsync(method, It.IsAny<object?[]>(), It.IsAny<CancellationToken>()), Times.Once);
    }

    [Fact]
    public async Task Private_code_is_never_broadcast()
    {
        await Consume(Voucher(true, target: Guid.NewGuid()));

        _clients.VerifyNoOtherCalls();
        _viewers.VerifyNoOtherCalls();
    }
}
