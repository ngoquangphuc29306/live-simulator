using System.Collections.Concurrent;
using System.Globalization;
using System.Security.Cryptography;
using AgentApiService.Application;

namespace AgentApiService.Infrastructure.Events;

public sealed record LiveEvent(string SchemaVersion, string EventId, long? Seq, string? Cursor, Guid LiveId,
    string Type, DateTime OccurredAt, long? EntityVersion, object Payload)
{
    public static LiveEvent Private(Guid live, string type, DateTime at, object payload) =>
        new("1", $"grant:{Guid.NewGuid()}", null, null, live, type, at, null, payload);
}

public sealed class LiveEventLog(TimeProvider clock)
{
    private readonly ConcurrentDictionary<Guid, Ring> logs = new();
    public string Epoch { get; } = Convert.ToHexString(RandomNumberGenerator.GetBytes(3)).ToLowerInvariant();
    private Ring For(Guid live) => logs.GetOrAdd(live, _ => new());

    public LiveEvent Append(Guid live, string type, object payload, long? version = null)
    {
        var ring = For(live);
        lock (ring)
        {
            var seq = ++ring.Seq;
            var cursor = CursorFor(seq);
            var evt = new LiveEvent("1", $"{live}:{cursor}", seq, cursor, live, type,
                clock.GetUtcNow().UtcDateTime, version, payload);
            ring.Events.Enqueue(evt);
            if (ring.Events.Count > 500)
                ring.Events.Dequeue();
            return evt;
        }
    }

    public string Cursor(Guid live)
    {
        var ring = For(live);
        lock (ring)
            return CursorFor(ring.Seq);
    }

    public LiveEvent[] Since(Guid live, string cursor)
    {
        var parts = cursor.Split(':', 2);
        if (parts.Length != 2 || parts[0] != Epoch ||
            !long.TryParse(parts[1], NumberStyles.None, CultureInfo.InvariantCulture, out var seq))
            throw Expired();
        var ring = For(live);
        lock (ring)
        {
            var oldestCursor = ring.Events.TryPeek(out var first) ? first.Seq!.Value - 1 : ring.Seq;
            if (seq < oldestCursor || seq > ring.Seq)
                throw Expired();
            return ring.Events.Where(e => e.Seq > seq).ToArray();
        }
    }

    private string CursorFor(long seq) => $"{Epoch}:{seq.ToString(CultureInfo.InvariantCulture)}";
    private static ApiException Expired() => new(410, "CURSOR_EXPIRED", "Cursor expired, take a new snapshot");

    private sealed class Ring
    {
        public long Seq;
        public Queue<LiveEvent> Events { get; } = new(500);
    }
}
