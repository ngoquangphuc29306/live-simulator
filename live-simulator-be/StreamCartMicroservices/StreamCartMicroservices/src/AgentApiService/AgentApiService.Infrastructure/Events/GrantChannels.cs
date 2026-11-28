using System.Threading.Channels;
using AgentApiService.Application;

namespace AgentApiService.Infrastructure.Events;

public sealed class GrantChannels
{
    private readonly object gate = new();
    private readonly Dictionary<Guid, HashSet<Subscription>> lives = new();

    public Guid[] ActiveLives()
    {
        lock (gate)
            return lives.Keys.ToArray();
    }

    public GrantContext[] ActiveGrants(Guid live)
    {
        lock (gate)
            return lives.TryGetValue(live, out var streams)
                ? streams.Select(s => s.Grant).DistinctBy(g => g.GrantId).ToArray() : [];
    }

    public Subscription Subscribe(Guid live, GrantContext grant)
    {
        lock (gate)
        {
            var sub = new Subscription(this, live, grant);
            if (!lives.TryGetValue(live, out var listeners))
                lives.Add(live, listeners = []);
            listeners.Add(sub);
            return sub;
        }
    }

    public void PublishLive(LiveEvent evt) => Publish(evt, null);
    public void PublishGrant(Guid grantId, LiveEvent evt) => Publish(evt, grantId);

    private void Publish(LiveEvent evt, Guid? grantId)
    {
        lock (gate)
        {
            if (!lives.TryGetValue(evt.LiveId, out var streams))
                return;
            foreach (var stream in streams.ToArray())
                if ((grantId is null || stream.Grant.GrantId == grantId) && !stream.Write(evt))
                    stream.Dispose();
        }
    }

    public void Revoke(Guid grantId, DateTime at)
    {
        lock (gate)
        {
            foreach (var streams in lives.Values.ToArray())
            foreach (var stream in streams.Where(s => s.Grant.GrantId == grantId).ToArray())
            {
                stream.Revoked(LiveEvent.Private(stream.Live, "GRANT_REVOKED", at, new { grantId }));
                stream.Dispose();
            }
        }
    }

    public sealed class Subscription(GrantChannels owner, Guid live, GrantContext grant) : IDisposable
    {
        private readonly Channel<LiveEvent> queue = Channel.CreateBounded<LiveEvent>(512);
        private readonly TaskCompletionSource<LiveEvent> revoked = new(TaskCreationOptions.RunContinuationsAsynchronously);
        public ChannelReader<LiveEvent> Reader => queue.Reader;
        public Task<LiveEvent> Revocation => revoked.Task;
        public GrantContext Grant => grant;
        public Guid Live => live;
        internal bool Write(LiveEvent evt) => queue.Writer.TryWrite(evt);
        internal void Revoked(LiveEvent evt) => revoked.TrySetResult(evt);

        public void Dispose()
        {
            lock (owner.gate)
            {
                if (owner.lives.TryGetValue(live, out var streams))
                {
                    streams.Remove(this);
                    if (streams.Count == 0)
                        owner.lives.Remove(live);
                }
                queue.Writer.TryComplete();
            }
        }
    }
}
