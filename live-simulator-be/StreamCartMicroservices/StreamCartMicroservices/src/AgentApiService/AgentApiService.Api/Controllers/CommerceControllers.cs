using AgentApiService.Application;
using AgentApiService.Application.Idempotency;
using AgentApiService.Application.Orders;
using AgentApiService.Infrastructure;
using Microsoft.AspNetCore.Mvc;

namespace AgentApiService.Api.Controllers;

public sealed class MeController(IAccountInternalClient accounts, IShopInternalClient shops,
    IOrderReservations reservations) : AgentController
{
    [RequireScope]
    [HttpGet("me")]
    public async Task<IActionResult> Me(CancellationToken ct) => Result(new
    {
        Grant.AccountId,
        displayName = await accounts.DisplayName(Grant.AccountId, ct),
        Grant.Scopes,
        Grant.Limits,
        ordersToday = await reservations.CountToday(Grant.GrantId, ct)
    });

    [RequireScope("live.read")]
    [HttpGet("me/vouchers")]
    public async Task<IActionResult> Wallet(CancellationToken ct) => Result(new
    {
        vouchers = (await shops.Wallet(Grant.AccountId, ct))
            .Where(v => v.TargetAccountId is null || v.TargetAccountId == Grant.AccountId)
            .Select(v => v with { InWallet = true }).ToArray()
    });

    [RequireScope("voucher.claim"), Idempotent]
    [HttpPost("me/vouchers/{voucherId:guid}/claim")]
    public async Task<IActionResult> Claim(Guid voucherId, CancellationToken ct)
    {
        await shops.Claim(Grant.AccountId, voucherId, ct);
        return Result(new { voucherId, inWallet = true });
    }

    [RequireScope("order")]
    [HttpGet("me/addresses/default")]
    public async Task<IActionResult> Address(CancellationToken ct) => Result(await accounts.Address(Grant.AccountId, ct));
}

[RequireScope("cart.write")]
public sealed class MyCartController(ILivestreamInternalClient livestream) : AgentController
{
    [HttpGet("lives/{liveId:guid}/my-cart")]
    public async Task<IActionResult> Cart(Guid liveId, CancellationToken ct) =>
        Result(new { items = await livestream.GetMyCart(Grant.AccountId, liveId, ct) });

    [Idempotent]
    [HttpPost("lives/{liveId:guid}/my-cart/items")]
    public async Task<IActionResult> Add(Guid liveId, OrderItem item, CancellationToken ct)
    {
        if (item.LiveProductId == Guid.Empty)
            throw ApiException.InvalidRequest();
        var cart = await livestream.GetMyCart(Grant.AccountId, liveId, ct);
        if (cart.FirstOrDefault(x => x.LiveProductId == item.LiveProductId) is { } existing)
            return Result(new CartAddition(false, existing.CartItemId, existing.Quantity));
        return Result(await livestream.AddToCart(Grant.AccountId, liveId, item, ct));
    }

    [Idempotent]
    [HttpDelete("lives/{liveId:guid}/my-cart/items/{itemId:guid}")]
    public async Task<IActionResult> Remove(Guid liveId, Guid itemId, CancellationToken ct) =>
        Result(new { removed = await livestream.RemoveFromCart(Grant.AccountId, liveId, itemId, ct) });
}

public sealed class OrdersController(IOrderInternalClient orders, PlaceOrderHandler handler) : AgentController
{
    [RequireScope("live.read")]
    [HttpPost("lives/{liveId:guid}/quote")]
    public async Task<IActionResult> Quote(Guid liveId, QuoteRequest request, CancellationToken ct)
    {
        if (request.Items.Any(i => i is null || i.LiveProductId == Guid.Empty))
            throw ApiException.InvalidRequest();
        return Result(await orders.Quote(Grant.AccountId, liveId, request, ct));
    }

    [RequireScope("order"), Idempotent]
    [HttpPost("lives/{liveId:guid}/orders")]
    public async Task<IActionResult> Place(Guid liveId, PlaceOrderRequest request, CancellationToken ct) =>
        Result(await handler.Handle(Grant, liveId, request, ct));

    [RequireScope("order")]
    [HttpGet("orders/by-operation/{operationId}")]
    public async Task<IActionResult> ByOperation(string operationId, CancellationToken ct) =>
        Result(await handler.ByOperation(Grant, operationId, ct));

    [RequireScope("order")]
    [HttpGet("orders/{orderId:guid}")]
    public async Task<IActionResult> Get(Guid orderId, CancellationToken ct) =>
        Result(await handler.Get(Grant, orderId, ct));

    [RequireScope("order"), Idempotent]
    [HttpPost("orders/{orderId:guid}/cancel")]
    public async Task<IActionResult> Cancel(Guid orderId, CancelRequest request, CancellationToken ct) =>
        Result(new
        {
            orderId,
            status = await handler.Cancel(Grant, orderId, request.Reason ?? "Cancelled by the agent's user", ct)
        });
}

internal static class CommerceRegistration
{
    public static void AddAgentCommerce(this IServiceCollection services)
    {
        services.AddScoped<IdempotencyFilter>();
        services.AddScoped<IIdempotencyStore, IdempotencyStore>();
        services.AddScoped<IOrderReservations, OrderReservations>();
        services.AddScoped<PlaceOrderHandler>();
    }
}
