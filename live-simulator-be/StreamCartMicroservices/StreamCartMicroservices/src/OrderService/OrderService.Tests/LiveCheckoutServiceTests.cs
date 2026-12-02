using OrderService.Application.DTOs;
using OrderService.Application.Services;
using OrderService.Domain.Enums;
using Xunit;

public class LiveCheckoutServiceTests
{
    private readonly FakeSales _sales = new();
    private readonly FakeOrders _orders = new();
    private readonly Guid _buyer = Guid.NewGuid();

    private Task<LiveCheckoutResult> Checkout(string op = "order:t1:1", long? expected = 1_610_000, string? voucher = null, Guid? account = null) =>
        new LiveCheckoutService(_sales, new LiveOrderPricing(_sales), _orders).CheckoutAsync(new LiveCheckoutRequest(
            op, account ?? _buyer, FakeSales.Live, new[] { new LiveQuoteItem(FakeSales.Fryer, 1) }, voucher, "COD", expected));

    private async Task<string> Fails(Func<Task> action) => (await Assert.ThrowsAsync<LiveCheckoutException>(action)).Code;

    [Theory]
    [InlineData(null, "MOMO-DEMO-01", false)]
    [InlineData("true", null, false)]
    [InlineData("true", "MOMO-DEMO-01", true)]
    public async Task Simulated_wallet_requires_demo_mode_and_transaction(string? mode, string? tx, bool allowed)
    {
        var previous = Environment.GetEnvironmentVariable("DEMO_MODE");
        try
        {
            Environment.SetEnvironmentVariable("DEMO_MODE", mode);
            var service = new LiveCheckoutService(_sales, new LiveOrderPricing(_sales), _orders);
            var request = new LiveCheckoutRequest("order:demo:1", _buyer, FakeSales.Live,
                new[] { new LiveQuoteItem(FakeSales.Fryer, 1) }, null, "MoMo", 1_610_000, PaymentTransactionId: tx);
            if (allowed)
                Assert.Equal(PaymentStatus.Paid, (await service.CheckoutAsync(request)).Order.PaymentStatus);
            else
            {
                Assert.Equal("PAYMENT_NOT_ALLOWED", await Fails(() => service.CheckoutAsync(request)));
                Assert.Empty(_sales.Reserved);
            }
        }
        finally
        {
            Environment.SetEnvironmentVariable("DEMO_MODE", previous);
        }
    }

    [Fact]
    public async Task Success_creates_one_pending_order_priced_by_the_server()
    {
        _sales.Voucher = FakeSales.Fixed200k();
        var result = await Checkout(expected: 1_410_000, voucher: "LIVE200K");

        Assert.True(result.Created);
        var order = result.Order;
        Assert.Equal(OrderStatus.Pending, order.OrderStatus);
        Assert.Equal((1_590_000m, 20_000m, 200_000m, 1_410_000m), (order.TotalPrice, order.ShippingFee, order.DiscountAmount, order.FinalAmount));
        Assert.Equal("LIVE200K", order.VoucherCode);
        Assert.Single(order.Items);
        Assert.Equal(new[] { "order:t1:1" }, _sales.Reserved);
        Assert.Equal(new[] { "order:t1:1" }, _sales.VoucherUses);
    }

    [Fact]
    public async Task Same_operation_again_returns_the_same_order_without_touching_stock_even_after_the_live_ended()
    {
        var first = await Checkout();
        _sales.IsLive = false;
        _sales.Price = 1m;
        var again = await Checkout();

        Assert.False(again.Created);
        Assert.Same(first.Order, again.Order);
        Assert.Single(_sales.Reserved);
    }

    [Fact]
    public async Task Parallel_calls_with_one_operation_create_one_order()
    {
        var results = await Task.WhenAll(Enumerable.Range(0, 3).Select(_ => Task.Run(() => Checkout())));
        Assert.Single(results, r => r.Created);
        Assert.Equal(1, _orders.Placed);
        Assert.Single(_sales.Reserved);
    }

    [Fact]
    public async Task Price_mismatch_fails_with_a_new_quote_and_reserves_nothing()
    {
        _sales.Price = 1_700_000m;
        var error = await Assert.ThrowsAsync<LiveCheckoutException>(() => Checkout());

        Assert.Equal(("PRICE_CHANGED", 409), (error.Code, error.Status));
        Assert.Equal(1_720_000, error.Quote!.Total);
        Assert.Empty(_sales.Reserved);
        Assert.Equal(0, _orders.Placed);
        // Replaying a failed operation repeats the failure, even if the price comes back.
        _sales.Price = 1_590_000m;
        var replay = await Assert.ThrowsAsync<LiveCheckoutException>(() => Checkout());
        Assert.Equal(("PRICE_CHANGED", 1_610_000L), (replay.Code, replay.Quote!.Total));
    }

    [Fact]
    public async Task Invalid_voucher_is_400_and_creates_no_order()
    {
        var error = await Assert.ThrowsAsync<LiveCheckoutException>(() => Checkout(voucher: "NOPE"));
        Assert.Equal(("VOUCHER_INVALID", 400, "NOT_FOUND"), (error.Code, error.Status, error.Reason));
        Assert.Equal(0, _orders.Placed);
        Assert.Empty(_sales.Reserved);
    }

    [Fact]
    public async Task Failed_reserve_releases_and_fails()
    {
        _sales.ReserveError = "OUT_OF_STOCK";
        Assert.Equal("OUT_OF_STOCK", await Fails(() => Checkout()));
        Assert.Equal(new[] { "order:t1:1" }, _sales.Released);
        Assert.Equal(0, _orders.Placed);
    }

    [Fact]
    public async Task Exhausted_voucher_releases_the_stock()
    {
        _sales.Voucher = FakeSales.Fixed200k();
        _sales.VoucherAvailable = false;
        Assert.Equal("VOUCHER_EXHAUSTED", await Fails(() => Checkout(expected: 1_410_000, voucher: "LIVE200K")));
        Assert.Equal(new[] { "order:t1:1" }, _sales.Released);
        Assert.Equal(0, _orders.Placed);
    }

    [Fact]
    public async Task Ended_live_or_missing_address_creates_nothing()
    {
        _sales.IsLive = false;
        Assert.Equal("LIVE_ENDED", await Fails(() => Checkout()));
        _sales.IsLive = true;
        _sales.HasAddress = false;
        Assert.Equal("NO_DEFAULT_ADDRESS", await Fails(() => Checkout()));
        Assert.Empty(_orders.ByOperation);
    }

    [Fact]
    public async Task Transient_error_leaves_a_draft_that_a_resend_finishes()
    {
        _sales.ReserveThrows = new HttpRequestException("timeout");
        await Assert.ThrowsAsync<HttpRequestException>(() => Checkout());
        Assert.Equal(OrderStatus.Draft, _orders.ByOperation["order:t1:1"].OrderStatus);

        _sales.ReserveThrows = null;
        var result = await Checkout();
        Assert.Equal(OrderStatus.Pending, result.Order.OrderStatus);
        Assert.True(result.Created);
    }

    [Fact]
    public async Task Draft_found_after_the_live_ended_is_released_and_failed()
    {
        _sales.ReserveThrows = new HttpRequestException("timeout");
        await Assert.ThrowsAsync<HttpRequestException>(() => Checkout());
        _sales.IsLive = false;

        Assert.Equal("LIVE_ENDED", await Fails(() => Checkout()));
        Assert.Equal(new[] { "order:t1:1" }, _sales.Released);
        Assert.Equal(OrderStatus.Failed, _orders.ByOperation["order:t1:1"].OrderStatus);
    }

    [Fact]
    public async Task Another_account_cannot_reuse_an_operation_id()
    {
        await Checkout();
        Assert.Equal("NOT_FOUND", await Fails(() => Checkout(account: Guid.NewGuid())));
    }

    [Fact]
    public async Task Resend_with_a_different_body_is_refused_and_changes_nothing()
    {
        _sales.ReserveThrows = new HttpRequestException("timeout");
        await Assert.ThrowsAsync<HttpRequestException>(() => Checkout());
        _sales.ReserveThrows = null;

        Assert.Equal("IDEMPOTENCY_KEY_REUSED", await Fails(() => Checkout(expected: 1_000)));
        Assert.Equal("IDEMPOTENCY_KEY_REUSED", await Fails(() => Checkout(voucher: "LIVE200K")));
        Assert.Empty(_sales.Released);
        Assert.Equal(OrderStatus.Draft, _orders.ByOperation["order:t1:1"].OrderStatus);

        await Checkout();
        Assert.Equal("IDEMPOTENCY_KEY_REUSED", await Fails(() => Checkout(expected: 1_000)));
    }

    [Fact]
    public async Task Version_race_reports_a_fresh_quote()
    {
        _sales.ReserveError = "PRICE_CHANGED";
        _sales.OnReserve = () => _sales.Price = 1_700_000m;
        var error = await Assert.ThrowsAsync<LiveCheckoutException>(() => Checkout());
        Assert.Equal(1_720_000, error.Quote!.Total);
    }

    [Fact]
    public async Task Abandon_releases_a_draft_and_leaves_a_finished_order_alone()
    {
        var service = new LiveCheckoutService(_sales, new LiveOrderPricing(_sales), _orders);
        _sales.ReserveThrows = new HttpRequestException("timeout");
        await Assert.ThrowsAsync<HttpRequestException>(() => Checkout("web:1", expected: null));
        await service.AbandonAsync("web:1");
        Assert.Equal(new[] { "web:1" }, _sales.Released);
        Assert.Equal(OrderStatus.Failed, _orders.ByOperation["web:1"].OrderStatus);

        _sales.ReserveThrows = null;
        await Checkout("web:2", expected: null);
        await service.AbandonAsync("web:2");
        Assert.Single(_sales.Released);
        Assert.Equal(OrderStatus.Pending, _orders.ByOperation["web:2"].OrderStatus);
    }

    [Fact]
    public async Task Voucher_used_up_is_409_voucher_exhausted()
    {
        _sales.Voucher = FakeSales.Fixed200k() with { Remaining = 0 };
        var error = await Assert.ThrowsAsync<LiveCheckoutException>(() => Checkout(expected: 1_410_000, voucher: "LIVE200K"));
        Assert.Equal(("VOUCHER_EXHAUSTED", 409), (error.Code, error.Status));
    }

    [Fact]
    public async Task Online_payment_order_waits_for_payment()
    {
        var service = new LiveCheckoutService(_sales, new LiveOrderPricing(_sales), _orders);
        var order = await service.CheckoutCartAsync(_buyer, FakeSales.Live,
            new[] { new WebCartLine(_sales.ProductId, null, 2) }, null, "BankTransfer", Guid.NewGuid());
        Assert.Equal((OrderStatus.Waiting, 3_200_000m), (order.OrderStatus, order.FinalAmount));
    }

    [Fact]
    public async Task Web_cart_rejects_a_product_outside_the_live_and_abandons_on_failure()
    {
        var service = new LiveCheckoutService(_sales, new LiveOrderPricing(_sales), _orders);
        Task<OrderService.Domain.Entities.Orders> Cart(Guid product) => service.CheckoutCartAsync(_buyer, FakeSales.Live,
            new[] { new WebCartLine(product, null, 1) }, null, "COD", Guid.NewGuid());

        Assert.Equal("NOT_FOUND", await Fails(() => Cart(Guid.NewGuid())));
        Assert.Empty(_orders.ByOperation);

        _sales.ReserveThrows = new HttpRequestException("timeout");
        await Assert.ThrowsAsync<HttpRequestException>(() => Cart(_sales.ProductId));
        Assert.Equal(OrderStatus.Failed, Assert.Single(_orders.ByOperation.Values).OrderStatus);
        Assert.Single(_sales.Released);
    }

    [Fact]
    public async Task Product_removed_mid_checkout_releases_and_fails_definitively()
    {
        _sales.ReserveError = "NOT_FOUND";
        _sales.OnReserve = () => _sales.Removed = true;

        Assert.Equal("OUT_OF_STOCK", await Fails(() => Checkout()));
        Assert.Equal(new[] { "order:t1:1" }, _sales.Released);
        Assert.Equal(OrderStatus.Failed, _orders.ByOperation["order:t1:1"].OrderStatus);
        Assert.Equal("OUT_OF_STOCK", await Fails(() => Checkout()));
    }

    [Fact]
    public async Task Product_removed_before_a_resend_releases_the_draft()
    {
        _sales.ReserveThrows = new HttpRequestException("timeout");
        await Assert.ThrowsAsync<HttpRequestException>(() => Checkout());
        _sales.ReserveThrows = null;
        _sales.Removed = true;

        Assert.Equal("OUT_OF_STOCK", await Fails(() => Checkout()));
        Assert.Equal(new[] { "order:t1:1" }, _sales.Released);
        Assert.Equal(OrderStatus.Failed, _orders.ByOperation["order:t1:1"].OrderStatus);
    }

    [Fact]
    public async Task Live_ending_at_reservation_time_fails_with_live_ended()
    {
        _sales.ReserveError = "LIVE_ENDED";
        Assert.Equal("LIVE_ENDED", await Fails(() => Checkout()));
        Assert.Equal(OrderStatus.Failed, _orders.ByOperation["order:t1:1"].OrderStatus);
        Assert.Single(_sales.Released);
    }

    [Fact]
    public async Task Invalid_items_stay_a_400_through_checkout()
    {
        var error = await Assert.ThrowsAsync<LiveCheckoutException>(() => new LiveCheckoutService(_sales, new LiveOrderPricing(_sales), _orders)
            .CheckoutAsync(new LiveCheckoutRequest("op-bad", _buyer, FakeSales.Live,
                new[] { new LiveQuoteItem(FakeSales.Fryer, 0) }, null, "COD", 1)));
        Assert.Equal(("INVALID_ITEMS", 400), (error.Code, error.Status));
    }

    [Fact]
    public async Task Web_cart_quote_matches_what_checkout_then_charges()
    {
        var service = new LiveCheckoutService(_sales, new LiveOrderPricing(_sales), _orders);
        var cart = new[] { new WebCartLine(_sales.ProductId, null, 2) };

        var quote = await service.QuoteCartAsync(_buyer, FakeSales.Live, cart, null);
        Assert.Equal((3_180_000L, 20_000L, 3_200_000L), (quote.Subtotal, quote.ShippingFee, quote.Total));
        Assert.Empty(_orders.ByOperation);

        var order = await service.CheckoutCartAsync(_buyer, FakeSales.Live, cart, null, "COD", Guid.NewGuid(), expectedTotal: quote.Total);
        Assert.Equal(3_200_000m, order.FinalAmount);
    }

    [Fact]
    public async Task Web_cart_is_refused_when_the_price_moved_since_the_quote()
    {
        var service = new LiveCheckoutService(_sales, new LiveOrderPricing(_sales), _orders);
        var cart = new[] { new WebCartLine(_sales.ProductId, null, 1) };
        var quote = await service.QuoteCartAsync(_buyer, FakeSales.Live, cart, null);
        _sales.Price = 1_700_000m;

        var error = await Assert.ThrowsAsync<LiveCheckoutException>(() =>
            service.CheckoutCartAsync(_buyer, FakeSales.Live, cart, null, "COD", Guid.NewGuid(), expectedTotal: quote.Total));
        Assert.Equal("PRICE_CHANGED", error.Code);
        Assert.Equal(0, _orders.Placed);
        Assert.Empty(_sales.Reserved);
    }

    [Fact]
    public async Task Web_checkout_without_expected_total_takes_the_server_price()
    {
        _sales.Price = 1_700_000m;
        Assert.Equal(1_720_000m, (await Checkout("web:1", expected: null)).Order.FinalAmount);
    }
}
