using System.Collections.ObjectModel;
using System.Text.Json;
using LocalTranscript.Core.Engine;
using LocalTranscript.Core.Mvvm;
using LocalTranscript.Core.Services;

namespace LocalTranscript.Core.ViewModels;

public sealed record ModelItem(string Key, string Purpose, string Size, string Source, string Path, bool Installed,
    bool Bundled)
{
    public string StatusLabel => Installed ? (Bundled ? "導入済み（同梱）" : "導入済み") : "未導入";
}

/// <summary>
/// モデルの準備（DEV-01）。容量・配布元を示し、一括取得かローカル導入（フォルダーから）を選ぶ。
/// 文字起こしモデルがなければ記録を開始できない。翻訳・要約は、なければその機能だけが使えない。
/// </summary>
public sealed class ModelsViewModel : ObservableObject
{
    private readonly IEngine _engine;
    private readonly IModelDownloader _downloader;
    private readonly IDialogs _dialogs;
    private CancellationTokenSource? _cts;
    private bool _busy;
    private string _summary = "";

    public ModelsViewModel(IEngine engine, IModelDownloader downloader, IDialogs dialogs)
    {
        _engine = engine;
        _downloader = downloader;
        _dialogs = dialogs;
        Action<Exception> onError = e => AddLog(e.Message);
        DownloadCommand = new AsyncCommand(DownloadAsync, () => !_busy && Missing.Any(), onError);
        ImportCommand = new AsyncCommand(ImportAsync, () => !_busy, onError);
        CancelCommand = new RelayCommand(() => _cts?.Cancel(), () => _busy);
        RefreshCommand = new AsyncCommand(RefreshAsync, () => !_busy, onError);
    }

    public ObservableCollection<ModelItem> Items { get; } = new();
    public ObservableCollection<string> Log { get; } = new();
    public AsyncCommand DownloadCommand { get; }
    public AsyncCommand ImportCommand { get; }
    public RelayCommand CancelCommand { get; }
    public AsyncCommand RefreshCommand { get; }

    public bool IsBusy
    {
        get => _busy;
        private set
        {
            if (!Set(ref _busy, value)) return;
            DownloadCommand.RaiseCanExecuteChanged();
            ImportCommand.RaiseCanExecuteChanged();
            CancelCommand.RaiseCanExecuteChanged();
            RefreshCommand.RaiseCanExecuteChanged();
        }
    }

    public string Summary { get => _summary; private set => Set(ref _summary, value); }
    // 文字起こしは Whisper か日本語専用モデル（asr-ja）のどちらかがあれば始められる
    public bool AsrReady => Items.Any(i => (i.Key == "asr" || i.Key == "asr-ja") && i.Installed);
    private IEnumerable<ModelItem> Missing => Items.Where(i => !i.Installed);

    /// <summary>導入状況が変わった（処理プロセス側はモデルを読み込み直す）。</summary>
    public event EventHandler? Changed;

    public async Task RefreshAsync()
    {
        var r = await _engine.SendAsync("models");
        Items.Clear();
        foreach (var m in r.EnumerateArray())
            Items.Add(new ModelItem(S(m, "key"), S(m, "purpose"), S(m, "size"), S(m, "source"), S(m, "path"),
                m.GetProperty("installed").GetBoolean(), m.GetProperty("bundled").GetBoolean()));
        var missing = Missing.ToList();
        Summary = missing.Count == 0
            ? "すべてのモデルが導入済みです。ネットワークに接続せずに利用できます。"
            : AsrReady
                ? $"未導入: {string.Join("、", missing.Select(m => m.Purpose))}（その機能だけが使えません）"
                : "文字起こしモデルが未導入です。記録を始める前に準備してください。";
        Raise(nameof(AsrReady));
        DownloadCommand.RaiseCanExecuteChanged();
    }

    private async Task DownloadAsync()
    {
        var missing = Missing.ToList();
        var list = string.Join("\n", missing.Select(m => $"・{m.Purpose}　{m.Size}　配布元 {m.Source}"));
        if (!_dialogs.Confirm("モデルの一括取得",
                $"次のモデルをネットワークから取得します。\n\n{list}\n\n" +
                "取得は初回のみで、以後はネットワークに接続せずに動作します。音声や本文は送信しません。"))
            return;
        IsBusy = true;
        _cts = new CancellationTokenSource();
        try
        {
            AddLog("取得を開始しました");
            await _downloader.DownloadAsync(missing.Select(m => m.Key).ToList(), new Progress<string>(AddLog),
                _cts.Token);
            AddLog("取得が完了しました");
        }
        catch (OperationCanceledException)
        {
            AddLog("取得を中止しました（途中のファイルは次回の取得で続きから補われます）");
        }
        finally
        {
            IsBusy = false;
            _cts.Dispose();
            _cts = null;
            await _engine.SendAsync("models_reload");
            await RefreshAsync();
            Changed?.Invoke(this, EventArgs.Empty);
        }
    }

    /// <summary>ローカル導入。別の PC で取得したモデルや USB メモリから、フォルダーごとコピーする。</summary>
    private async Task ImportAsync()
    {
        var folder = _dialogs.PickFolder(null);
        if (folder is null) return;
        IsBusy = true;
        try
        {
            var r = await _engine.SendAsync("models_import", new Dictionary<string, object?> { ["path"] = folder });
            AddLog(r.GetArrayLength() == 0
                ? "このフォルダーには導入できるモデルがありませんでした（フォルダー名を確認してください）"
                : $"導入しました: {string.Join("、", r.EnumerateArray().Select(x => x.GetString()))}");
        }
        finally
        {
            IsBusy = false;
            await RefreshAsync();
            Changed?.Invoke(this, EventArgs.Empty);
        }
    }

    private void AddLog(string line)
    {
        Log.Add(line);
        while (Log.Count > 200) Log.RemoveAt(0);
    }

    private static string S(JsonElement e, string name) =>
        e.TryGetProperty(name, out var v) && v.ValueKind == JsonValueKind.String ? v.GetString() ?? "" : "";
}
