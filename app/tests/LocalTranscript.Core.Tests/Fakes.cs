using System.Text.Json;
using LocalTranscript.Core.Engine;
using LocalTranscript.Core.Services;

namespace LocalTranscript.Core.Tests;

internal sealed class FakeEngine : IEngine
{
    public List<(string Cmd, IReadOnlyDictionary<string, object?>? Args)> Sent { get; } = new();
    public List<(string Source, int Samples)> Audio { get; } = new();
    public Func<string, IReadOnlyDictionary<string, object?>?, object?> Reply { get; set; } = (_, _) => null;

    public event EventHandler<EngineEvent>? EventReceived;

    public Task<JsonElement> SendAsync(string cmd, IReadOnlyDictionary<string, object?>? args = null,
        CancellationToken cancellationToken = default)
    {
        Sent.Add((cmd, args));
        var r = Reply(cmd, args);
        if (r is Exception e) return Task.FromException<JsonElement>(e);
        return Task.FromResult(JsonSerializer.SerializeToElement(r));
    }

    public void SendAudio(string source, ReadOnlySpan<short> pcm16k) => Audio.Add((source, pcm16k.Length));

    public void Raise(object ev) =>
        EventReceived?.Invoke(this, new EngineEvent(JsonSerializer.SerializeToElement(ev)));

    public IEnumerable<string> Commands => Sent.Select(s => s.Cmd);
}

internal sealed class FakeSource(string source) : IAudioSource
{
    public string Source { get; } = source;
    public string DeviceName => $"fake-{Source}";
    public bool Started { get; private set; }
    public bool Disposed { get; private set; }
    public event EventHandler<short[]>? Data;
    public event EventHandler<string>? Failed;
    public void Start() => Started = true;
    public void Stop() => Started = false;

    public void Dispose()
    {
        Started = false;
        Disposed = true;
    }

    public void Emit(int n) => Data?.Invoke(this, new short[n]);
    public void Fail(string msg) => Failed?.Invoke(this, msg);
}

internal sealed class FakeDevices : IAudioDevices
{
    public List<FakeSource> Opened { get; } = new();
    public string? FailOn { get; set; }

    public IReadOnlyList<AudioDevice> Microphones() => [new("m1", "マイク1", true)];
    public IReadOnlyList<AudioDevice> Speakers() => [new("s1", "スピーカー1", true)];

    public IAudioSource Open(string source, string? deviceId)
    {
        if (FailOn == source) throw new UnauthorizedAccessException("アクセス拒否");
        var s = new FakeSource(source);
        Opened.Add(s);
        return s;
    }
}

internal sealed class FakeDialogs : IDialogs
{
    public bool ConfirmResult { get; set; } = true;
    public string? Copied { get; private set; }
    public string? PickAudioFile() => null;
    public string? PickFolder(string? initial) => null;
    public bool Confirm(string title, string message) => ConfirmResult;
    public void ShowError(string title, string message) { }
    public void OpenFolder(string path) { }
    public void CopyText(string text) => Copied = text;
}
