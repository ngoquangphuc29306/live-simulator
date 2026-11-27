using MassTransit;
using MediatR;
using Microsoft.Extensions.Logging;
using OrderService.Application.Commands.OrderCommands;
using OrderService.Application.DTOs;
using OrderService.Application.Events;
using OrderService.Application.Interfaces;
using OrderService.Application.Services;
using OrderService.Domain.Entities;
using Shared.Common.Models;
using Shared.Messaging.Event.LivestreamEvents;
using Shared.Messaging.Event.OrderEvents;

namespace OrderService.Application.Handlers
{
    // Web checkout: same server-side pricing as the agent, whatever price or fee the browser sends.
    public class CreateLiveCartOrderCommandHandler : IRequestHandler<CreateLiveCartOrderCommand, ApiResponse<LivestreamOrderResult>>
    {
        private readonly ILiveSalesGateway _sales;
        private readonly LiveCheckoutService _checkout;
        private readonly IMediator _mediator;
        private readonly ILogger<CreateLiveCartOrderCommandHandler> _logger;

        public CreateLiveCartOrderCommandHandler(ILiveSalesGateway sales, LiveCheckoutService checkout, IMediator mediator,
            ILogger<CreateLiveCartOrderCommandHandler> logger)
        {
            _sales = sales;
            _checkout = checkout;
            _mediator = mediator;
            _logger = logger;
        }

        public async Task<ApiResponse<LivestreamOrderResult>> Handle(CreateLiveCartOrderCommand request, CancellationToken cancellationToken)
        {
            var operationId = $"web:{Guid.NewGuid():N}";
            try
            {
                var sale = await _sales.GetSaleAsync(request.LivestreamId);
                if (sale == null) return ApiResponse<LivestreamOrderResult>.ErrorResult("Không tìm thấy livestream");

                var items = new List<LiveQuoteItem>();
                foreach (var item in request.CartItems)
                {
                    var product = sale.Products.FirstOrDefault(p => p.ProductId == item.ProductId && p.VariantId == item.VariantId);
                    if (product == null) return ApiResponse<LivestreamOrderResult>.ErrorResult("Sản phẩm không có trong livestream");
                    items.Add(new LiveQuoteItem(product.Id, item.Quantity));
                }

                var result = await _checkout.CheckoutAsync(new LiveCheckoutRequest(operationId, request.UserId,
                    request.LivestreamId, items, request.VoucherCode, request.PaymentMethod, null,
                    request.DeliveryAddressId, request.CustomerNotes, request.CreatedFromCommentId));
                var order = result.Order;
                await _mediator.Publish(new LiveOrderPlaced(order), cancellationToken);

                return ApiResponse<LivestreamOrderResult>.SuccessResult(new LivestreamOrderResult
                {
                    OrderId = order.Id,
                    OrderCode = order.OrderCode,
                    TotalAmount = order.FinalAmount,
                    CreatedAt = order.OrderDate,
                    ItemCount = order.Items.Sum(i => i.Quantity),
                    LivestreamId = request.LivestreamId
                }, "🎉 Đặt hàng từ livestream thành công!");
            }
            catch (LiveCheckoutException e)
            {
                return ApiResponse<LivestreamOrderResult>.ErrorResult($"Không đặt được đơn: {e.Code}");
            }
            catch (Exception ex)
            {
                _logger.LogError(ex, "❌ Error creating live cart order");
                try
                {
                    // The browser cannot resend this operation, so nothing may stay held for it.
                    await _checkout.AbandonAsync(operationId);
                }
                catch (Exception release)
                {
                    _logger.LogError(release, "Could not release {OperationId}", operationId);
                }
                return ApiResponse<LivestreamOrderResult>.ErrorResult($"Lỗi hệ thống: {ex.Message}");
            }
        }
    }

    public class LiveOrderPlacedHandler : INotificationHandler<LiveOrderPlaced>
    {
        private readonly IAccountServiceClient _accountServiceClient;
        private readonly IPublishEndpoint _publishEndpoint;
        private readonly ILogger<LiveOrderPlacedHandler> _logger;

        public LiveOrderPlacedHandler(IAccountServiceClient accountServiceClient, IPublishEndpoint publishEndpoint,
            ILogger<LiveOrderPlacedHandler> logger)
        {
            _accountServiceClient = accountServiceClient;
            _publishEndpoint = publishEndpoint;
            _logger = logger;
        }

        public async Task Handle(LiveOrderPlaced notification, CancellationToken cancellationToken)
        {
            var order = notification.Order;
            await PublishOrderEventsAsync(order, order.PaymentMethod, order.AccountId);
            await PublishLivestreamOrderStatsUpdateAsync(order.LivestreamId!.Value, new List<Orders> { order });
        }

        private async Task PublishOrderEventsAsync(Orders order, string paymentMethod, Guid userId)
        {
            try
            {
                var orderItemEvent = order.Items.Select(x => new OrderItemInEvent
                {
                    ProductId = x.ProductId.ToString(),
                    VariantId = x.VariantId?.ToString(),
                    Quantity = x.Quantity,
                }).ToList();

                if (paymentMethod == "COD")
                {
                    var shopAccounts = await _accountServiceClient.GetAccountByShopIdAsync(order.ShopId);
                    if (shopAccounts != null && shopAccounts.Any())
                    {
                        var @event = new OrderCreatedOrUpdatedEvent
                        {
                            OrderCode = order.OrderCode,
                            Message = "đã được tạo thành công từ livestream. Vui lòng chuẩn bị đơn hàng",
                            UserId = shopAccounts.Select(x => x.Id.ToString()).ToList(),
                            OrderStatus = "Pending",
                            OrderItems = orderItemEvent,
                            ShopId = order.ShopId.ToString(),
                            CreatedBy = order.CreatedBy,
                        };

                        await _publishEndpoint.Publish(@event);
                    }
                }
                else
                {
                    var @event = new OrderCreatedOrUpdatedEvent
                    {
                        OrderCode = order.OrderCode,
                        Message = "đã được tạo thành công từ livestream",
                        UserId = new List<string> { userId.ToString() },
                        OrderStatus = "Waiting",
                        OrderItems = orderItemEvent,
                        ShopId = order.ShopId.ToString(),
                        CreatedBy = order.CreatedBy,
                    };

                    await _publishEndpoint.Publish(@event);
                }
            }
            catch (Exception ex)
            {
                _logger.LogError(ex, "Error publishing order events for order {OrderId}", order.Id);
            }
        }

        private async Task PublishLivestreamOrderStatsUpdateAsync(Guid livestreamId, List<Orders> newOrders)
        {
            try
            {
                var totalNewOrders = newOrders.Count;
                var totalNewRevenue = newOrders.Sum(o => o.FinalAmount);
                var totalNewItems = newOrders.Sum(o => o.Items?.Sum(i => i.Quantity) ?? 0);

                var livestreamStatsEvent = new LivestreamOrderStatsUpdatedEvent
                {
                    LivestreamId = livestreamId,
                    NewOrderCount = totalNewOrders,
                    NewRevenue = totalNewRevenue,
                    NewItemCount = totalNewItems,
                    OrderIds = newOrders.Select(o => o.Id).ToList(),
                    Timestamp = DateTime.UtcNow,
                    ProductsSold = newOrders
                        .SelectMany(o => o.Items)
                        .GroupBy(i => i.ProductId)
                        .Select(g => new LivestreamProductSalesInfo
                        {
                            ProductId = g.Key,
                            QuantitySold = g.Sum(i => i.Quantity),
                            Revenue = g.Sum(i => i.UnitPrice * i.Quantity)
                        }).ToList()
                };

                await _publishEndpoint.Publish(livestreamStatsEvent);

                _logger.LogInformation("📊 Published livestream stats update for {LivestreamId}: {OrderCount} orders, {Revenue:N0}đ",
                    livestreamId, totalNewOrders, totalNewRevenue);
            }
            catch (Exception ex)
            {
                _logger.LogError(ex, "❌ Error publishing livestream stats update for {LivestreamId}", livestreamId);
            }
        }
    }
}
