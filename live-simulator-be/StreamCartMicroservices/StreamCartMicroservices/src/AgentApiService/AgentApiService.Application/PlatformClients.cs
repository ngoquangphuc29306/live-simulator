namespace AgentApiService.Application;

public interface ILivestreamInternalClient
{
    Task<Live> GetLive(Guid account, Guid live, CancellationToken ct);
    Task<Live[]> GetActiveLives(Guid account, CancellationToken ct);
    Task<Live[]> GetUpcomingLives(Guid account, CancellationToken ct);
    Task<Live[]> GetShopLives(Guid account, Guid shop, CancellationToken ct);
    Task<LiveProduct[]> GetProducts(Guid account, Guid live, CancellationToken ct);
    Task<LiveProduct> GetProduct(Guid account, Guid live, Guid liveProduct, CancellationToken ct);
    Task<Comment> Comment(Guid account, Guid live, string text, string displayName, CancellationToken ct);
    Task Kick(Guid account, string identity, CancellationToken ct);
    Task<MediaToken> Listen(Guid account, Guid live, string identity, CancellationToken ct);
    Task<CartEntry[]> GetMyCart(Guid account, Guid live, CancellationToken ct);
    Task<CartAddition> AddToCart(Guid account, Guid live, OrderItem item, CancellationToken ct);
    Task<bool> RemoveFromCart(Guid account, Guid live, Guid item, CancellationToken ct);
}

public interface IProductInternalClient
{
    Task<ProductInfo> GetProductInfo(Guid account, Guid product, Guid? variant, CancellationToken ct);
    Task<CategorySummary[]> ListCategories(Guid account, CancellationToken ct);
}

public interface IShopInternalClient
{
    Task EnsureShopExists(Guid account, Guid shop, CancellationToken ct);
    Task<ShopSummary[]> ListShops(Guid account, string? search, int limit, CancellationToken ct);
    Task<Voucher[]> LiveVouchers(Guid account, Guid shop, Guid live, CancellationToken ct);
    Task<Voucher[]> Wallet(Guid account, CancellationToken ct);
    Task Claim(Guid account, Guid voucher, CancellationToken ct);
}

public interface IOrderInternalClient
{
    Task<Quote> Quote(Guid account, Guid live, QuoteRequest request, CancellationToken ct);
    Task<CheckoutReceipt> Checkout(Guid account, Guid live, PlaceOrderRequest request, CancellationToken ct);
    Task<Order> ByOperation(Guid account, string operation, CancellationToken ct);
    Task<Order> GetOrder(Guid account, Guid order, string operation, CancellationToken ct);
    /// <summary>Returns the order's status after cancelling it.</summary>
    Task<string> Cancel(Guid account, Guid order, string reason, CancellationToken ct);
}

public interface IAccountInternalClient
{
    Task<string> DisplayName(Guid account, CancellationToken ct);
    Task<DefaultAddress> Address(Guid account, CancellationToken ct);
}
