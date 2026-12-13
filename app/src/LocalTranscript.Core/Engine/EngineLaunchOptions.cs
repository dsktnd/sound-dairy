namespace LocalTranscript.Core.Engine;

/// <summary>処理プロセスの起動方法。</summary>
public sealed class EngineLaunchOptions
{
    public const string BundledExeName = "sound-dairy-engine.exe";

    public string FileName { get; set; } = "python";
    public List<string> Arguments { get; } = new();
    public string? WorkingDirectory { get; set; }
    public Dictionary<string, string> Environment { get; } = new()
    {
        // 標準入出力を UTF-8 に固定する（Windows の既定 cp932 にしない）
        ["PYTHONUTF8"] = "1",
        ["PYTHONIOENCODING"] = "utf-8",
    };

    /// <summary>
    /// 起動方法を決める。優先順: 同梱の engine\sound-dairy-engine.exe → 指定の Python → PATH 上の python。
    /// 配布版は同梱 exe を使い、利用者に Python 環境の構築を求めない（DEV-01）。
    /// </summary>
    public static EngineLaunchOptions Resolve(string appDirectory, string? python = null, bool demo = false,
        string? home = null)
    {
        var o = new EngineLaunchOptions();
        var bundled = Path.Combine(appDirectory, "engine", BundledExeName);
        if (python is null && File.Exists(bundled))
        {
            o.FileName = bundled;
            o.Arguments.Add("serve");
        }
        else
        {
            o.FileName = python ?? System.Environment.GetEnvironmentVariable("SOUND_DAIRY_PYTHON") ?? "python";
            o.Arguments.AddRange(["-m", "sound_dairy", "serve"]);
        }
        if (demo) o.Arguments.Add("--demo");
        if (home is not null) o.Environment["SOUND_DAIRY_HOME"] = home;
        return o;
    }
}
