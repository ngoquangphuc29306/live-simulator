using OrderService.Application.DTOs;
using OrderService.Application.Services;
using Xunit;

public class LiveOrderPricingTests
{
    private readonly FakeSales _sales = new();

    private Task<LiveQuoteResult> Quote(string? voucher = null, int quantity = 1) =>
        new LiveOrderPricing(_sales).QuoteAsync(FakeSales.Live, new[] { new LiveQuoteItem(FakeSales.Fryer, quantity) }, voucher, Guid.NewGuid());

    private void Percent(decimal value, decimal? max) =>
        _sales.Voucher = FakeSales.Fixed200k("P") with { IsPercentage = true, Value = value, MaxValue = max, MinOrderAmount = 0 };

    [Fact]
    public async Task Quote_Basic()
    {
        var quote = await Quote();
        Assert.Equal(1_610_000, quote.Total);
        Assert.Equal((1_590_000L, 20_000L, 0L), (quote.Subtotal, quote.ShippingFee, quote.Discount));
        var line = Assert.Single(quote.Lines);
        Assert.Equal((FakeSales.Fryer, 4, 5), (line.LiveProductId, line.Version, line.Stock));
    }

    [Fact]
    public async Task Quote_VoucherOtherLive()
    {
        _sales.Voucher = FakeSales.Fixed200k() with { LivestreamId = Guid.NewGuid() };
        var quote = await Quote("LIVE200K");
        Assert.Equal((0L, 1_610_000L), (quote.Discount, quote.Total));
        Assert.Equal(["VOUCHER_INVALID:WRONG_LIVESTREAM"], quote.Reasons);
    }

    [Fact]
    public async Task Quote_VoucherOtherAccount()
    {
        _sales.Voucher = FakeSales.Fixed200k() with { TargetAccountId = Guid.NewGuid() };
        Assert.Equal(["VOUCHER_INVALID:NOT_TARGETED"], (await Quote("LIVE200K")).Reasons);
    }

    [Fact]
    public async Task Quote_OtherAccountsCodeRevealsNothingAboutIt()
    {
        // Spent and below the minimum order too: the answer must still only say it is not theirs.
        _sales.Voucher = FakeSales.Fixed200k() with { TargetAccountId = Guid.NewGuid(), Remaining = 0, MinOrderAmount = 99_000_000m };
        Assert.Equal(["VOUCHER_INVALID:NOT_TARGETED"], (await Quote("LIVE200K")).Reasons);
    }

    [Fact]
    public async Task Quote_VoucherOfThisLiveAndAccount()
    {
        var me = Guid.NewGuid();
        _sales.Voucher = FakeSales.Fixed200k() with { LivestreamId = FakeSales.Live, TargetAccountId = me };
        var quote = await new LiveOrderPricing(_sales).QuoteAsync(
            FakeSales.Live, new[] { new LiveQuoteItem(FakeSales.Fryer, 1) }, "LIVE200K", me);
        Assert.Equal(200_000, quote.Discount);
    }

    [Fact]
    public async Task Quote_Voucher200k()
    {
        _sales.Voucher = FakeSales.Fixed200k();
        var quote = await Quote("LIVE200K");
        Assert.Equal((200_000L, 1_410_000L, "LIVE200K"), (quote.Discount, quote.Total, quote.VoucherApplied));
    }

    [Fact]
    public async Task Quote_PercentCapped()
    {
        Percent(10, 100_000m);
        Assert.Equal(100_000, (await Quote("P")).Discount);
    }

    [Fact]
    public async Task Quote_MaxValueZeroMeansNoCap()
    {
        // The voucher edit dialog saves "no cap" as 0, like ShopVoucher.CalculateDiscount reads it.
        Percent(10, 0m);
        Assert.Equal(159_000, (await Quote("P")).Discount);
    }

    [Fact]
    public async Task Quote_PercentRoundsDown()
    {
        _sales.Price = 1_234_567m;
        Percent(7, null);
        Assert.Equal(86_419, (await Quote("P")).Discount);
    }

    [Fact]
    public async Task Quote_BelowMinOrder()
    {
        _sales.Price = 290_000m;
        _sales.Voucher = FakeSales.Fixed200k();
        var quote = await Quote("LIVE200K");
        Assert.Contains("VOUCHER_INVALID:MIN_ORDER", quote.Reasons);
        Assert.Null(quote.VoucherApplied);
        Assert.Equal(310_000, quote.Total);
    }

    [Fact]
    public async Task Quote_DiscountAboveSubtotal()
    {
        _sales.Price = 100_000m;
        _sales.Voucher = FakeSales.Fixed200k() with { MinOrderAmount = 0 };
        var quote = await Quote("LIVE200K");
        Assert.Equal(quote.ShippingFee, quote.Total);
    }

    [Theory]
    [InlineData("NOT_FOUND")]
    [InlineData("WRONG_SHOP")]
    [InlineData("INACTIVE")]
    [InlineData("EXPIRED")]
    [InlineData("EXHAUSTED")]
    public async Task Quote_InvalidVoucher_NamesTheReason(string reason)
    {
        var voucher = FakeSales.Fixed200k();
        _sales.Voucher = reason switch
        {
            "NOT_FOUND" => null,
            "WRONG_SHOP" => voucher with { ShopId = Guid.NewGuid() },
            "INACTIVE" => voucher with { IsActive = false },
            "EXPIRED" => voucher with { EndDate = DateTime.UtcNow.AddSeconds(-1) },
            _ => voucher with { Remaining = 0 }
        };
        var quote = await Quote("LIVE200K");
        Assert.Equal(new[] { $"VOUCHER_INVALID:{reason}" }, quote.Reasons);
        Assert.Equal(0, quote.Discount);
    }

    [Fact]
    public async Task Quote_ExpiresNoLaterThanTheVoucher()
    {
        var end = DateTime.UtcNow.AddMinutes(1);
        _sales.Voucher = FakeSales.Fixed200k() with { EndDate = end };
        Assert.Equal(end, (await Quote("LIVE200K")).ExpiresAt);
        Assert.InRange((await Quote()).ExpiresAt, DateTime.UtcNow.AddMinutes(4), DateTime.UtcNow.AddMinutes(6));
    }

    [Theory]
    [InlineData(0)]
    [InlineData(-1)]
    public async Task Quote_RejectsNonPositiveQuantity(int quantity)
    {
        var error = await Assert.ThrowsAsync<LiveCheckoutException>(() => Quote(quantity: quantity));
        Assert.Equal("INVALID_ITEMS", error.Code);
    }

    [Fact]
    public async Task Quote_RejectsProductOutsideTheLive()
    {
        var error = await Assert.ThrowsAsync<LiveCheckoutException>(() => new LiveOrderPricing(_sales)
            .QuoteAsync(FakeSales.Live, new[] { new LiveQuoteItem(Guid.NewGuid(), 1) }, null, Guid.NewGuid()));
        Assert.Equal("NOT_FOUND", error.Code);
    }
}
