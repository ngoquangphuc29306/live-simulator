using Moq;
using ProductService.Application.DTOs;
using ProductService.Application.Handlers.DetailHandlers;
using ProductService.Application.Interfaces;
using ProductService.Application.Queries.DetailQueries;
using ProductService.Domain.Entities;
using ProductService.Infrastructure.Interfaces;
using Xunit;

// The Agent matches the buyer's request against categoryName, so it has to be the product's real category.
public class ProductCategoryNameTests
{
    [Theory]
    [InlineData("Nồi chiên không dầu")]
    [InlineData(null)]
    public async Task ProductDetail_ReturnsTheCategoryOfTheProduct(string? categoryName)
    {
        var categoryId = Guid.NewGuid();
        var product = new Product("AF-500", "AF-500", "SKU-1", categoryId, 1_590_000, 5, null);
        var products = new Mock<IProductRepository>();
        products.Setup(x => x.GetByIdAsync(It.IsAny<string>())).ReturnsAsync(product);
        var categories = new Mock<ICategoryRepository>();
        if (categoryName is not null)
            categories.Setup(x => x.GetByIdAsync(categoryId.ToString()))
                .ReturnsAsync(new Category { CategoryName = categoryName });

        var handler = new GetProductDetailQueryHandler(
            products.Object, new Mock<IProductVariantRepository>().Object, new Mock<IProductImageRepository>().Object,
            new Mock<IProductAttributeRepository>().Object, new Mock<IAttributeValueRepository>().Object,
            new Mock<IProductCombinationRepository>().Object, new Mock<IShopServiceClient>().Object,
            new Mock<IAccountCLientService>().Object, categories.Object);

        var detail = await handler.Handle(new GetProductDetailQuery { ProductId = product.Id }, default);

        Assert.Equal(categoryName ?? "Uncategorized", detail!.CategoryName);
    }
}
