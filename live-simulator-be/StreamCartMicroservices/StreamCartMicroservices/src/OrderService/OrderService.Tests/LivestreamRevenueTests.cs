using Microsoft.Extensions.Logging.Abstractions;
using Moq;
using OrderService.Application.Handlers.OrderQueryHandlers;
using OrderService.Application.Interfaces.IRepositories;
using OrderService.Application.Interfaces.IServices;
using OrderService.Application.Queries.OrderQueries;
using OrderService.Domain.Entities;
using OrderService.Domain.Enums;
using Xunit;

public class LivestreamRevenueTests
{
    [Theory]
    [InlineData(true, 3, 450, 1, 100)]
    [InlineData(false, 0, 0, 0, 0)]
    public async Task Counts_only_valid_orders_and_separates_agent_from_web(
        bool hasOrders, int totalOrders, int totalValue, int agentOrders, int agentValue)
    {
        var liveId = Guid.NewGuid();
        Orders Order(string? operation, OrderStatus status, decimal goods) =>
            new(Guid.NewGuid(), Guid.NewGuid(), "Buyer", "000", "Street", "Ward", "District", "City", "Post",
                "Street", "Ward", "District", "City", "Post", "Shop", "000", Guid.NewGuid(), livestreamId: liveId)
            {
                OperationId = operation, OrderStatus = status, FinalAmount = goods + 30, ShippingFee = 30
            };
        Orders[] orders = hasOrders
            ? [Order("order:task-A:2", OrderStatus.Pending, 100),
               Order("web:checkout", OrderStatus.Completed, 150), Order(null, OrderStatus.Delivered, 200),
               Order("order:task-B:1", OrderStatus.Cancelled, 300), Order("order:task-C:1", OrderStatus.Refunded, 400),
               Order("order:task-D:1", OrderStatus.Failed, 500), Order("order:task-E:1", OrderStatus.Draft, 600)]
            : [];
        var repository = new Mock<IOrderRepository>();
        repository.Setup(r => r.GetByLivestreamAsync(liveId)).ReturnsAsync(orders);
        var handler = new GetLivestreamRevenueQueryHandler(repository.Object, Mock.Of<IProductServiceClient>(),
            NullLogger<GetLivestreamRevenueQueryHandler>.Instance, Mock.Of<IHttpClientFactory>());

        var result = await handler.Handle(new GetLivestreamRevenueQuery { LivestreamId = liveId }, default);

        Assert.Equal(totalOrders, result.TotalOrders);
        Assert.Equal((decimal)totalValue, result.TotalRevenue);
        Assert.Equal(agentOrders, result.LiveHuntOrderCount);
        Assert.Equal((decimal)agentValue, result.LiveHuntOrderValue);
    }
}
