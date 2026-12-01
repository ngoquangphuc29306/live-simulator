using System.Reflection;
using Microsoft.AspNetCore.Mvc.Routing;
using OrderService.Api.Controllers;
using Xunit;

// A placed order's lines are the amount the buyer agreed to; nothing outside checkout may rewrite them.
public class OrderItemAccessTests
{
    [Fact]
    public void Order_lines_cannot_be_written_over_http()
    {
        var verbs = typeof(OrderItemController).GetMethods()
            .SelectMany(m => m.GetCustomAttributes<HttpMethodAttribute>())
            .SelectMany(a => a.HttpMethods)
            .Distinct();
        Assert.Equal(["GET"], verbs);
    }
}
