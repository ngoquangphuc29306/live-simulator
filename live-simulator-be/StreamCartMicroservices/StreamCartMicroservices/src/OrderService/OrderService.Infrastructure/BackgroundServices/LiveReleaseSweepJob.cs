using OrderService.Infrastructure.Services;
using Quartz;

namespace OrderService.Infrastructure.BackgroundServices
{
    [DisallowConcurrentExecution]
    public class LiveReleaseSweepJob : IJob
    {
        private readonly LiveReleaseSweep _sweep;

        public LiveReleaseSweepJob(LiveReleaseSweep sweep) => _sweep = sweep;

        public Task Execute(IJobExecutionContext context) => _sweep.RunAsync();
    }
}
