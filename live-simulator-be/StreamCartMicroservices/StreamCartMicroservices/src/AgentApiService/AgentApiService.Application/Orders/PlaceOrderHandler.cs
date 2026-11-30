namespace AgentApiService.Application.Orders;

public sealed record OrderReservation(string OperationId, Guid? OrderId, string Status);

public interface IOrderReservations
{
    Task<OrderReservation> Reserve(GrantContext grant, Guid live, PlaceOrderRequest request, CancellationToken ct);
    Task<OrderReservation> Find(Guid grant, string operation, CancellationToken ct);
    Task<OrderReservation> Find(Guid grant, Guid order, CancellationToken ct);
    Task MarkPlaced(Guid grant, string operation, Guid order);
    Task Reject(Guid grant, string operation);
    Task<int> CountToday(Guid grant, CancellationToken ct);
}

public sealed class PlaceOrderHandler(IOrderReservations reservations, IOrderInternalClient orders)
{
    public async Task<Order> Handle(GrantContext grant, Guid live, PlaceOrderRequest request, CancellationToken ct)
    {
        if (!grant.Scopes.Contains("order"))
            throw new ApiException(403, "SCOPE_MISSING", "Grant does not allow orders");
        if (!grant.Limits.AllowedPaymentMethods.Contains(request.PaymentMethod))
            throw new ApiException(403, "PAYMENT_NOT_ALLOWED", "Payment method is not allowed");
        if (request.ExpectedTotal < 0 || request.Items.Any(i => i is null || i.LiveProductId == Guid.Empty) ||
            request.OperationId.Any(c => !char.IsAsciiLetterOrDigit(c) && c is not (':' or '_' or '-' or '.')))
            throw ApiException.InvalidRequest();

        var reservation = await reservations.Reserve(grant, live, request, ct);
        if (reservation.OrderId is { } existing)
            return await orders.GetOrder(grant.AccountId, existing, request.OperationId, ct);
        // A rejected operation no longer holds a slot. An alternate or expired idempotency key
        // must not let it bypass the daily limit; its original final response is replayed by the filter.
        if (reservation.Status == "rejected")
            throw ApiException.NotFound();

        CheckoutReceipt receipt;
        try { receipt = await orders.Checkout(grant.AccountId, live, request, ct); }
        catch (ApiException error) when (error.Status is 400 or 403 or 404 or 409 or 410 or 422 &&
                                         error.Body.Error?.Code != "IN_PROGRESS")
        {
            await reservations.Reject(grant.GrantId, request.OperationId);
            throw;
        }
        if (receipt.OrderId == Guid.Empty)
            throw ApiException.Unavailable();

        await reservations.MarkPlaced(grant.GrantId, request.OperationId, receipt.OrderId);
        var order = receipt.Order ?? await orders.ByOperation(grant.AccountId, request.OperationId, ct);
        if (order.OrderId != receipt.OrderId || order.OperationId != request.OperationId)
            throw ApiException.Unavailable();
        return order;
    }

    public async Task<Order> ByOperation(GrantContext grant, string operation, CancellationToken ct)
    {
        var reservation = await reservations.Find(grant.GrantId, operation, ct);
        var order = await orders.ByOperation(grant.AccountId, operation, ct);
        if (order.OrderId == Guid.Empty || order.OperationId != operation ||
            (reservation.OrderId is { } existing && existing != order.OrderId))
            throw ApiException.Unavailable();
        if (reservation.OrderId is null)
            await reservations.MarkPlaced(grant.GrantId, operation, order.OrderId);
        return order;
    }

    // Only an order this grant placed: the reservation lookup answers 404 for anything else.
    public async Task<string> Cancel(GrantContext grant, Guid id, string reason, CancellationToken ct)
    {
        await reservations.Find(grant.GrantId, id, ct);
        return await orders.Cancel(grant.AccountId, id, reason, ct);
    }

    public async Task<Order> Get(GrantContext grant, Guid id, CancellationToken ct)
    {
        var reservation = await reservations.Find(grant.GrantId, id, ct);
        var order = await orders.GetOrder(grant.AccountId, id, reservation.OperationId, ct);
        if (order.OrderId != id || order.OperationId != reservation.OperationId)
            throw ApiException.Unavailable();
        return order;
    }
}
