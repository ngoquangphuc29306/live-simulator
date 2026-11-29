using System.Reflection;
using Microsoft.AspNetCore.Authorization;
using Microsoft.AspNetCore.Mvc;
using OrderService.Api.Controllers;
using Xunit;

public class SystemStatsAccessTests
{
    // A moderator belongs to one shop, so must not see the totals of every shop.
    [Fact]
    public void Platform_wide_statistics_are_for_platform_staff()
    {
        var roles = typeof(OrderController).GetMethods()
            .Where(m => m.GetCustomAttribute<HttpGetAttribute>()?.Template?.StartsWith("system/") == true)
            .Select(m => m.GetCustomAttribute<AuthorizeAttribute>()?.Roles)
            .ToList();

        Assert.Equal(3, roles.Count);
        Assert.All(roles, r => Assert.Equal("Admin,OperationManager", r));
    }
}
