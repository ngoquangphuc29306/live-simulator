using System.Reflection;
using LivestreamService.Application.Interfaces;
using LivestreamService.Domain.Entities;
using LivestreamService.Infrastructure.BackgroundServices;
using Moq;
using Xunit;

public class DemoTimeMonitoringTests
{
    // Demo shops have no paid membership; the job must not end their live for that.
    [Fact]
    public async Task Demo_mode_never_auto_ends_a_live()
    {
        var previous = Environment.GetEnvironmentVariable("DEMO_MODE");
        Environment.SetEnvironmentVariable("DEMO_MODE", "true");
        try
        {
            var method = typeof(LivestreamTimeMonitoringJob).GetMethod("ProcessLivestreamTimeMonitoring", BindingFlags.NonPublic | BindingFlags.Instance)!;
            var live = new Livestream("t", "d", Guid.NewGuid(), Guid.NewGuid(), Guid.NewGuid(), DateTime.UtcNow, "room");
            var host = live.LivestreamHostId;
            live.Start("seller", host);

            // Strict mocks: any call (validating, ending, notifying) fails the test.
            var arguments = method.GetParameters().Select(p => p.ParameterType == typeof(Livestream)
                ? live
                : ((Mock)Activator.CreateInstance(typeof(Mock<>).MakeGenericType(p.ParameterType), MockBehavior.Strict)!).Object).ToArray();
            var job = System.Runtime.CompilerServices.RuntimeHelpers.GetUninitializedObject(typeof(LivestreamTimeMonitoringJob));

            await (Task)method.Invoke(job, arguments)!;

            Assert.Null(live.ActualEndTime);
        }
        finally
        {
            Environment.SetEnvironmentVariable("DEMO_MODE", previous);
        }
    }
}
