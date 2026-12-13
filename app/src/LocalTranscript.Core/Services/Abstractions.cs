namespace LocalTranscript.Core.Services;

/// <summary>画面スレッドへの受け渡し。</summary>
public interface IUiDispatcher
{
    void Post(Action action);
}

public sealed class ImmediateDispatcher : IUiDispatcher
{
    public void Post(Action action) => action();
}

public sealed record AudioDevice(string Id, string Name, bool IsDefault)
{
    public override string ToString() => IsDefault ? $"{Name}（既定）" : Name;
}

/// <summary>1 系統の音声入力。Data は 16 kHz・モノラル・16 bit。</summary>
public interface IAudioSource : IDisposable
{
    string Source { get; }
    string DeviceName { get; }
    event EventHandler<short[]>? Data;

    /// <summary>機器の切断・権限不足など。引数は利用者向けの理由。</summary>
    event EventHandler<string>? Failed;

    void Start();
    void Stop();
}

public interface IAudioDevices
{
    IReadOnlyList<AudioDevice> Microphones();

    /// <summary>出力機器（PC 再生音のループバック取得先）。</summary>
    IReadOnlyList<AudioDevice> Speakers();

    /// <summary>source は "mic" または "pc"。deviceId が null なら既定の機器。</summary>
    IAudioSource Open(string source, string? deviceId);
}

public interface IDialogs
{
    string? PickAudioFile();
    string? PickFolder(string? initial);
    bool Confirm(string title, string message);
    void ShowError(string title, string message);
    void OpenFolder(string path);
    void CopyText(string text);
}

public static class Options
{
    public sealed record Choice(string Value, string Label)
    {
        public override string ToString() => Label;
    }

    /// <summary>翻訳方向（TR-01）。</summary>
    public static readonly IReadOnlyList<Choice> Directions =
    [
        new("auto", "日英自動"),
        new("ja-en", "日 → 英"),
        new("en-ja", "英 → 日"),
        new("off", "翻訳オフ（言語自動）"),
        new("off-ja", "翻訳オフ（日本語）"),
        new("off-en", "翻訳オフ（英語）"),
    ];

    /// <summary>入力モード（IN-01）。</summary>
    public static readonly IReadOnlyList<Choice> Modes =
    [
        new("mic", "マイクのみ"),
        new("pc", "PC再生音のみ"),
        new("both", "マイク＋PC再生音"),
    ];

    public static readonly IReadOnlyList<int> IntervalPresets = [15, 30, 60, 90, 120];

    public static string FormatSeconds(double seconds)
    {
        var t = TimeSpan.FromSeconds(Math.Max(0, Math.Floor(seconds)));
        return $"{(int)t.TotalHours:00}:{t.Minutes:00}:{t.Seconds:00}";
    }
}
