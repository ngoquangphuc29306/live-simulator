using LivestreamService.Domain.Entities;
using Xunit;

public class LivestreamProductVersionTests
{
    private static LivestreamProduct Product() => new(Guid.NewGuid(), "p1", "", 100_000m, 120_000m, 5);

    [Fact]
    public void UpdatePrice_IncrementsVersion() { var p = Product(); p.UpdatePrice(90_000m, "s"); Assert.Equal(1, p.Version); }

    [Fact]
    public void UpdateStock_IncrementsVersion() { var p = Product(); p.UpdateStock(4, "s"); Assert.Equal(1, p.Version); }

    [Fact]
    public void SetPin_IncrementsVersion() { var p = Product(); p.SetPin(true, "s"); Assert.Equal(1, p.Version); }

    [Fact]
    public void UpdateOriginalPrice_IncrementsVersion() { var p = Product(); p.UpdateOriginalPrice(130_000m, "s"); Assert.Equal(1, p.Version); }

    [Fact]
    public void Unchanged_value_keeps_version()
    {
        var p = Product();
        p.UpdatePrice(100_000m, "s"); p.UpdateStock(5, "s"); p.SetPin(false, "s");
        Assert.Equal(0, p.Version);
    }
}
