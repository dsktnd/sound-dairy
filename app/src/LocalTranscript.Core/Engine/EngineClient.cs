using System.Collections.Concurrent;
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.Json;

namespace LocalTranscript.Core.Engine;

/// <summary>
/// 処理プロセスを子プロセスとして起動し、標準入出力の JSON Lines でやり取りする。
/// 1 行 1 コマンド（id 付き）を送り、"ok"／"error" の応答と、それ以外のイベントを受け取る。
/// </summary>
public sealed class EngineClient : IEngine, IAsyncDisposable
{
    private readonly EngineLaunchOptions _options;
    private readonly object _writeLock = new();
    private readonly ConcurrentDictionary<int, TaskCompletionSource<JsonElement>> _pending = new();
    private readonly TaskCompletionSource<EngineEvent> _ready = new(TaskCreationOptions.RunContinuationsAsynchronously);
    private readonly Queue<string> _stderrTail = new();
    private Process? _process;
    private StreamWriter? _stdin;
    private Task? _readTask;
    private int _nextId;
    private volatile bool _closing;

    public EngineClient(EngineLaunchOptions options) => _options = options;

    public event EventHandler<EngineEvent>? EventReceived;

    /// <summary>処理プロセスが予期せず終了した。引数は診断用の末尾の出力。</summary>
    public event EventHandler<string>? Exited;

    public bool IsRunning => _process is { HasExited: false };

    /// <summary>起動し、"ready" を受け取るまで待つ。ready には異常終了から復旧した記録 ID が含まれる。</summary>
    public async Task<EngineEvent> StartAsync(TimeSpan timeout, CancellationToken cancellationToken = default)
    {
        var psi = new ProcessStartInfo(_options.FileName)
        {
            RedirectStandardInput = true,
            RedirectStandardOutput = true,
            RedirectStandardError = true,
            UseShellExecute = false,
            CreateNoWindow = true,
            StandardOutputEncoding = new UTF8Encoding(false),
            StandardErrorEncoding = new UTF8Encoding(false),
            StandardInputEncoding = new UTF8Encoding(false),
        };
        foreach (var a in _options.Arguments) psi.ArgumentList.Add(a);
        if (_options.WorkingDirectory is not null) psi.WorkingDirectory = _options.WorkingDirectory;
        foreach (var (k, v) in _options.Environment) psi.Environment[k] = v;

        _process = new Process { StartInfo = psi, EnableRaisingEvents = true };
        try
        {
            _process.Start();
        }
        catch (Exception e)
        {
            throw new EngineException($"処理プロセスを起動できません（{_options.FileName}）: {e.Message}");
        }
        _stdin = _process.StandardInput;
        _stdin.AutoFlush = false;
        _stdin.NewLine = "\n";
        _process.ErrorDataReceived += (_, e) =>
        {
            if (e.Data is null) return;
            lock (_stderrTail)
            {
                _stderrTail.Enqueue(e.Data);
                while (_stderrTail.Count > 40) _stderrTail.Dequeue();
            }
        };
        _process.BeginErrorReadLine();
        _readTask = Task.Run(ReadLoopAsync);

        using var cts = CancellationTokenSource.CreateLinkedTokenSource(cancellationToken);
        cts.CancelAfter(timeout);
        try
        {
            return await _ready.Task.WaitAsync(cts.Token).ConfigureAwait(false);
        }
        catch (OperationCanceledException) when (!cancellationToken.IsCancellationRequested)
        {
            throw new EngineException("処理プロセスの起動が時間内に完了しませんでした。" + DiagnosticTail());
        }
    }

    public string DiagnosticTail()
    {
        lock (_stderrTail) return _stderrTail.Count == 0 ? "" : "\n" + string.Join("\n", _stderrTail);
    }

    private async Task ReadLoopAsync()
    {
        var reader = _process!.StandardOutput;
        try
        {
            while (await reader.ReadLineAsync().ConfigureAwait(false) is { } line)
            {
                if (line.Length == 0) continue;
                EngineEvent ev;
                try
                {
                    ev = EngineEvent.Parse(line);
                }
                catch (JsonException)
                {
                    continue; // JSON 以外の出力は無視する
                }
                Dispatch(ev);
            }
        }
        catch (Exception) when (_closing)
        {
        }
        finally
        {
            OnExited();
        }
    }

    internal void Dispatch(EngineEvent ev)
    {
        var id = ev.Get("id");
        if (id is { ValueKind: JsonValueKind.Number } && (ev.Type == "ok" || ev.Type == "error"))
        {
            if (_pending.TryRemove(id.Value.GetInt32(), out var tcs))
            {
                if (ev.Type == "ok")
                    tcs.TrySetResult(ev.Get("result") ?? default);
                else
                    tcs.TrySetException(new EngineException(ev.Str("message") ?? "不明なエラー"));
            }
            return;
        }
        if (ev.Type == "ready") _ready.TrySetResult(ev);
        EventReceived?.Invoke(this, ev);
    }

    private void OnExited()
    {
        var tail = DiagnosticTail();
        var ex = new EngineException("処理プロセスが終了しました。" + tail);
        foreach (var key in _pending.Keys)
            if (_pending.TryRemove(key, out var tcs)) tcs.TrySetException(ex);
        _ready.TrySetException(ex);
        if (!_closing) Exited?.Invoke(this, tail);
    }

    public Task<JsonElement> SendAsync(string cmd, IReadOnlyDictionary<string, object?>? args = null,
        CancellationToken cancellationToken = default)
    {
        var id = Interlocked.Increment(ref _nextId);
        var payload = new Dictionary<string, object?> { ["id"] = id, ["cmd"] = cmd };
        if (args is not null)
            foreach (var (k, v) in args) payload[k] = v;
        var tcs = new TaskCompletionSource<JsonElement>(TaskCreationOptions.RunContinuationsAsynchronously);
        _pending[id] = tcs;
        if (cancellationToken.CanBeCanceled)
            cancellationToken.Register(() =>
            {
                if (_pending.TryRemove(id, out var t)) t.TrySetCanceled(cancellationToken);
            });
        try
        {
            WriteLine(JsonSerializer.Serialize(payload));
        }
        catch (Exception e)
        {
            _pending.TryRemove(id, out _);
            tcs.TrySetException(new EngineException("処理プロセスに送信できません: " + e.Message));
        }
        return tcs.Task;
    }

    public void SendAudio(string source, ReadOnlySpan<short> pcm16k)
    {
        if (pcm16k.IsEmpty || !IsRunning) return;
        // Windows（x64/ARM64）はリトルエンディアンなので、そのままバイト列にできる
        var b64 = Convert.ToBase64String(MemoryMarshal.AsBytes(pcm16k));
        try
        {
            WriteLine($"{{\"cmd\":\"audio\",\"source\":\"{source}\",\"pcm16\":\"{b64}\"}}");
        }
        catch (IOException)
        {
            // 終了処理中。Exited で通知される。
        }
    }

    private void WriteLine(string line)
    {
        var w = _stdin ?? throw new InvalidOperationException("処理プロセスが起動していません");
        lock (_writeLock)
        {
            w.WriteLine(line);
            w.Flush();
        }
    }

    public async ValueTask DisposeAsync()
    {
        if (_process is null) return;
        _closing = true;
        try
        {
            if (!_process.HasExited)
            {
                using var cts = new CancellationTokenSource(TimeSpan.FromSeconds(5));
                try
                {
                    await SendAsync("shutdown", cancellationToken: cts.Token).ConfigureAwait(false);
                    await _process.WaitForExitAsync(cts.Token).ConfigureAwait(false);
                }
                catch (Exception)
                {
                    // 応答がなければ強制終了する
                }
            }
            if (!_process.HasExited) _process.Kill(entireProcessTree: true);
            if (_readTask is not null) await _readTask.ConfigureAwait(false);
        }
        finally
        {
            _process.Dispose();
        }
    }
}
