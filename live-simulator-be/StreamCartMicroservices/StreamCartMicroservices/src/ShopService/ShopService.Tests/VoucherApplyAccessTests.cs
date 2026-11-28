using System.Reflection;
using Microsoft.AspNetCore.Authorization;
using ShopService.Api.Controllers;
using Xunit;

public class VoucherApplyAccessTests
{
    // Applying spends one use without creating an order, so only the order service may call it.
    [Fact]
    public void Apply_accepts_the_internal_service_token_only()
    {
        var authorize = typeof(ShopVoucherController).GetMethod("ApplyVoucher")!.GetCustomAttribute<AuthorizeAttribute>();
        Assert.Equal("Internal", authorize?.Policy);
    }
}
