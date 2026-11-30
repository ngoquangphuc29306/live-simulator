using System.Reflection;
using LivestreamService.Api.Controllers;
using LivestreamService.Application.Commands.LiveStreamService;
using LivestreamService.Application.Handlers.LivestreamProduct;
using LivestreamService.Application.Interfaces;
using LivestreamService.Domain.Entities;
using Microsoft.AspNetCore.Authorization;
using Microsoft.Extensions.Logging.Abstractions;
using Moq;
using Xunit;

// The same handlers serve REST and the SignalR hub, so the ownership check lives in them.
public class ProductOwnershipTests
{
    private static readonly Guid Seller = Guid.NewGuid();
    private static readonly Guid Host = Guid.NewGuid();

    private readonly Livestream _live = new("t", "d", Seller, Guid.NewGuid(), Host, DateTime.UtcNow, "room");
    private readonly Mock<ILivestreamProductRepository> _products = new();
    private readonly Mock<ILivestreamRepository> _lives = new();
    private readonly Mock<IProductServiceClient> _catalog = new();
    private readonly LivestreamProduct _item;

    public ProductOwnershipTests()
    {
        _item = new LivestreamProduct(_live.Id, "p1", "", 100m, 100m, 5);
        _products.Setup(r => r.GetByCompositeKeyAsync(_live.Id, "p1", It.IsAny<string>())).ReturnsAsync(_item);
        _products.Setup(r => r.GetByIdAsync(_item.Id.ToString())).ReturnsAsync(_item);
        _lives.Setup(r => r.GetByIdAsync(_live.Id.ToString())).ReturnsAsync(_live);
    }

    private IEnumerable<Func<Task>> Writes(Guid caller) => new Func<Task>[]
    {
        () => new UpdateLivestreamProductHandler(_products.Object, _lives.Object, _catalog.Object, NullLogger<UpdateLivestreamProductHandler>.Instance)
            .Handle(new UpdateLivestreamProductCommand { LivestreamId = _live.Id, ProductId = "p1", VariantId = "", Price = 1m, IsPin = true, SellerId = caller }, default),
        () => new PinProductHandler(_products.Object, _lives.Object, _catalog.Object, NullLogger<PinProductHandler>.Instance)
            .Handle(new PinProductCommand { LivestreamId = _live.Id, ProductId = "p1", VariantId = "", IsPin = true, SellerId = caller }, default),
        () => new UpdateStockHandler(_products.Object, _lives.Object, _catalog.Object, NullLogger<UpdateStockHandler>.Instance)
            .Handle(new UpdateStockCommand { LivestreamId = _live.Id, ProductId = "p1", VariantId = "", Stock = 0, SellerId = caller }, default),
        () => new PinProductByIdHandler(_products.Object, _lives.Object, _catalog.Object, NullLogger<PinProductByIdHandler>.Instance)
            .Handle(new PinProductByIdCommand { Id = _item.Id, IsPin = true, SellerId = caller }, default),
        () => new UpdateStockByIdHandler(_products.Object, _lives.Object, _catalog.Object, NullLogger<UpdateStockByIdHandler>.Instance)
            .Handle(new UpdateStockByIdCommand { Id = _item.Id, Stock = 0, SellerId = caller }, default),
        () => new DeleteLivestreamProductByIdHandler(_products.Object, _lives.Object, NullLogger<DeleteLivestreamProductByIdHandler>.Instance)
            .Handle(new DeleteLivestreamProductByIdCommand { Id = _item.Id, SellerId = caller }, default),
    };

    [Fact]
    public async Task A_stranger_cannot_change_any_product_of_the_live()
    {
        foreach (var caller in new[] { Guid.NewGuid(), Guid.Empty })
            foreach (var write in Writes(caller))
                await Assert.ThrowsAsync<UnauthorizedAccessException>(write);

        _products.Verify(r => r.ReplaceAsync(It.IsAny<string>(), It.IsAny<LivestreamProduct>()), Times.Never);
        _products.Verify(r => r.DeleteAsync(It.IsAny<string>()), Times.Never);
        Assert.Equal((100m, 5, false), (_item.Price, _item.Stock, _item.IsPin));
    }

    [Fact]
    public void The_seller_and_the_host_run_the_live()
    {
        Assert.True(_live.IsRunBy(Seller));
        Assert.True(_live.IsRunBy(Host));
        Assert.False(_live.IsRunBy(Guid.NewGuid()));
    }

    [Theory]
    [InlineData("UpdateLivestreamProduct")]
    [InlineData("PinProduct")]
    [InlineData("UpdateStock")]
    [InlineData("DeleteLivestreamProduct")]
    [InlineData("DeleteLivestreamProductById")]
    [InlineData("PinProductById")]
    [InlineData("UpdateStockById")]
    public void Writes_require_login(string action) =>
        Assert.NotNull(typeof(LivestreamProductController).GetMethod(action)!.GetCustomAttribute<AuthorizeAttribute>());
}
