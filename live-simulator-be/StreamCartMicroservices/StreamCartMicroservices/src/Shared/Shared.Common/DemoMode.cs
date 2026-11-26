namespace Shared.Common;

/// <summary>Contest demo switch (spec B13): self-registered users must not get stuck on email or admin approval.</summary>
public static class DemoMode
{
    public static bool IsOn => Environment.GetEnvironmentVariable("DEMO_MODE") == "true";
}
