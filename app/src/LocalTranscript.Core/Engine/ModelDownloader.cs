using System.Diagnostics;
using System.Text;

namespace LocalTranscript.Core.Engine;

/// <summary>モデルの一括取得。利用者が操作したときだけ、別プロセスでネットワークに接続する。</summary>
public interface IModelDownloader
{
    /// <summary>進行状況を 1 行ずつ通知する。失敗時は EngineException。</summary>
    Task DownloadAsync(IReadOnlyList<string> keys, IProgress<string> progress, CancellationToken cancellationToken);
}

/// <summary>
/// `python -m sound_dairy models --download &lt;keys&gt;` を実行する。
/// 通常の処理プロセス（serve）はネットワークに接続しないため、取得だけを別プロセスに分ける（F-05, T10）。
/// </summary>
public sealed class ProcessModelDownloader(EngineLaunchOptions engine) : IModelDownloader
{
    public async Task DownloadAsync(IReadOnlyList<string> keys, IProgress<string> progress,
        CancellationToken cancellationToken)
    {
        var o = engine.ForCommand(["models", "--download", .. keys]);
        var psi = new ProcessStartInfo(o.FileName)
        {
            RedirectStandardOutput = true,
            RedirectStandardError = true,
            UseShellExecute = false,
            CreateNoWindow = true,
            StandardOutputEncoding = new UTF8Encoding(false),
            StandardErrorEncoding = new UTF8Encoding(false),
        };
        foreach (var a in o.Arguments) psi.ArgumentList.Add(a);
        foreach (var (k, v) in o.Environment) psi.Environment[k] = v;
        // 進捗バーの代わりに行単位で出す
        psi.Environment["HF_HUB_DISABLE_PROGRESS_BARS"] = "1";
        using var p = new Process { StartInfo = psi, EnableRaisingEvents = true };
        var errors = new StringBuilder();
        p.OutputDataReceived += (_, e) =>
        {
            if (e.Data is { Length: > 0 }) progress.Report(e.Data);
        };
        p.ErrorDataReceived += (_, e) =>
        {
            if (e.Data is not { Length: > 0 }) return;
            lock (errors) errors.AppendLine(e.Data);
            if (e.Data.StartsWith("エラー")) progress.Report(e.Data);
        };
        try
        {
            p.Start();
        }
        catch (Exception e)
        {
            throw new EngineException("モデルの取得を開始できません: " + e.Message);
        }
        p.BeginOutputReadLine();
        p.BeginErrorReadLine();
        try
        {
            await p.WaitForExitAsync(cancellationToken);
        }
        catch (OperationCanceledException)
        {
            p.Kill(entireProcessTree: true);
            throw;
        }
        if (p.ExitCode != 0)
        {
            string tail;
            lock (errors) tail = string.Join("\n", errors.ToString().Split('\n').TakeLast(6));
            throw new EngineException("モデルの取得に失敗しました。ネットワーク接続を確認してください。\n" + tail.Trim());
        }
    }
}
