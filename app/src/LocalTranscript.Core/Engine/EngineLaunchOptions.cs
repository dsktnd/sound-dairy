namespace LocalTranscript.Core.Engine;

/// <summary>処理プロセスの起動方法。</summary>
public sealed class EngineLaunchOptions
{
    /// <summary>
    /// 配布版の処理エンジン: engine\python.exe（Python 公式の埋め込み用配布物。PSF の署名付き）と、
    /// 同梱を示す目印ファイル。独自の exe を作らないため、ウイルス対策ソフトに誤検出されにくい。
    /// </summary>
    public const string BundledPythonName = "python.exe";
    public const string BundleMarker = "sound-dairy-engine.txt";

    public string FileName { get; set; } = "python";

    /// <summary>コマンドの前に付ける引数（"-m sound_dairy" など）。</summary>
    public List<string> Prefix { get; } = new();

    public List<string> Arguments { get; } = new();
    public string? WorkingDirectory { get; set; }
    public bool IsBundled { get; private set; }

    public Dictionary<string, string> Environment { get; } = new()
    {
        // 標準入出力を UTF-8 に固定する（Windows の既定 cp932 にしない）
        ["PYTHONUTF8"] = "1",
        ["PYTHONIOENCODING"] = "utf-8",
    };

    /// <summary>
    /// 起動方法を決める。優先順: 同梱の engine\python.exe → 指定の Python → PATH 上の python。
    /// 配布版は同梱の Python を使い、利用者に Python 環境の構築を求めない（DEV-01）。
    /// </summary>
    public static EngineLaunchOptions Resolve(string appDirectory, string? python = null, bool demo = false,
        string? home = null)
    {
        var o = new EngineLaunchOptions();
        var engineDir = Path.Combine(appDirectory, "engine");
        var bundled = Path.Combine(engineDir, BundledPythonName);
        if (python is null && File.Exists(bundled) && File.Exists(Path.Combine(engineDir, BundleMarker)))
        {
            o.FileName = bundled;
            o.IsBundled = true;
            // 同梱の Python は ._pth で検索パスを固定しているため、利用者の Python 環境の影響を受けない
            o.Prefix.AddRange(["-X", "utf8", "-m", "sound_dairy"]);
        }
        else
        {
            o.FileName = python ?? System.Environment.GetEnvironmentVariable("SOUND_DAIRY_PYTHON") ?? "python";
            o.Prefix.AddRange(["-m", "sound_dairy"]);
        }
        o.Arguments.AddRange(o.Prefix);
        o.Arguments.Add("serve");
        if (demo) o.Arguments.Add("--demo");
        if (home is not null) o.Environment["SOUND_DAIRY_HOME"] = home;
        return o;
    }

    /// <summary>同じ処理プロセスで別のコマンドを実行する（モデルの取得など）。</summary>
    public EngineLaunchOptions ForCommand(params string[] command)
    {
        var o = new EngineLaunchOptions { FileName = FileName, WorkingDirectory = WorkingDirectory, IsBundled = IsBundled };
        o.Prefix.AddRange(Prefix);
        o.Arguments.AddRange(Prefix);
        o.Arguments.AddRange(command);
        foreach (var (k, v) in Environment) o.Environment[k] = v;
        return o;
    }
}
