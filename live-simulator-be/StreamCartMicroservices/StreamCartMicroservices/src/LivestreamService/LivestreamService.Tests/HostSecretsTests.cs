using LivestreamService.Application.DTOs;
using Xunit;

// The host token lets its holder speak as the seller, and the Agent treats the seller's words as proof.
public class HostSecretsTests
{
    private static readonly Guid Seller = Guid.NewGuid();
    private static readonly Guid Host = Guid.NewGuid();

    private static LivestreamDTO Live() => new() { SellerId = Seller, LivestreamHostId = Host, JoinToken = "jwt", StreamKey = "key" };

    [Theory]
    [InlineData(false)]
    [InlineData(true)]
    public void Strangers_and_anonymous_callers_get_no_host_token(bool signedIn)
    {
        var live = Live().HideHostSecretsFrom(signedIn ? Guid.NewGuid() : null);
        Assert.Null(live.JoinToken);
        Assert.Null(live.StreamKey);
    }

    [Fact]
    public void The_seller_and_the_host_keep_it()
    {
        foreach (var caller in new[] { Seller, Host })
            Assert.Equal(("jwt", "key"), (Live().HideHostSecretsFrom(caller).JoinToken, Live().HideHostSecretsFrom(caller).StreamKey));
    }
}
