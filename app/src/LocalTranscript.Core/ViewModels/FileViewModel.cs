using System.Text.Json;
using LocalTranscript.Core.Engine;
using LocalTranscript.Core.Mvvm;
using LocalTranscript.Core.Services;

namespace LocalTranscript.Core.ViewModels;

/// <summary>録音済みファイル画面（UI-02）。</summary>
public sealed class FileViewModel : ObservableObject
{
    public static readonly string[] Extensions = [".wav", ".mp3", ".m4a", ".flac"];

    private readonly IEngine _engine;
    private readonly IDialogs _dialogs;
    private string? _path;
    private string _info = "ファイルを選択するか、ここにドラッグ＆ドロップしてください。";
    private Options.Choice _direction = Options.Directions[0];
    private string _name = "";
    private double _percent;
    private string _position = "";
    private string _status = "";
    private bool _isChecked;
    private bool _isProcessing;
    private string? _recordId;
    private string _resultFolder = "";
    private int _intervalMin = 60;
    private string _saveFolder = "";

    public FileViewModel(IEngine engine, IDialogs dialogs)
    {
        _engine = engine;
        _dialogs = dialogs;
        BrowseCommand = new AsyncCommand(BrowseAsync, () => !_isProcessing, e => Status = e.Message);
        StartCommand = new AsyncCommand(StartAsync, () => _isChecked && !_isProcessing, e => Status = e.Message);
        CancelCommand = new AsyncCommand(CancelAsync, () => _isProcessing, e => Status = e.Message);
        OpenResultCommand = new RelayCommand(() => _dialogs.OpenFolder(_resultFolder), () => _resultFolder.Length > 0);
    }

    public IReadOnlyList<Options.Choice> Directions => Options.Directions;
    public AsyncCommand BrowseCommand { get; }
    public AsyncCommand StartCommand { get; }
    public AsyncCommand CancelCommand { get; }
    public RelayCommand OpenResultCommand { get; }

    public string? FilePath { get => _path; private set => Set(ref _path, value); }
    public string Info { get => _info; private set => Set(ref _info, value); }
    public Options.Choice Direction { get => _direction; set => Set(ref _direction, value); }
    public string RecordName { get => _name; set => Set(ref _name, value); }
    public double Percent { get => _percent; private set => Set(ref _percent, value); }
    public string Position { get => _position; private set => Set(ref _position, value); }
    public string Status { get => _status; private set => Set(ref _status, value); }
    public bool IsProcessing { get => _isProcessing; private set { if (Set(ref _isProcessing, value)) Refresh(); } }
    public int IntervalMin { get => _intervalMin; set => Set(ref _intervalMin, value); }
    public string SaveFolder { get => _saveFolder; set => Set(ref _saveFolder, value); }

    /// <summary>正常終了・中断後に、その記録を履歴画面で開く。</summary>
    public event EventHandler<string>? OpenRecordRequested;

    private void Refresh()
    {
        BrowseCommand.RaiseCanExecuteChanged();
        StartCommand.RaiseCanExecuteChanged();
        CancelCommand.RaiseCanExecuteChanged();
        OpenResultCommand.RaiseCanExecuteChanged();
    }

    private async Task BrowseAsync()
    {
        var p = _dialogs.PickAudioFile();
        if (p is not null) await SelectAsync(p);
    }

    /// <summary>ファイル選択・ドラッグ＆ドロップ。拡張子と実際に読み込める形式を確認する。</summary>
    public async Task SelectAsync(string path)
    {
        _isChecked = false;
        FilePath = path;
        Percent = 0;
        Position = "";
        Status = "";
        Refresh();
        if (!Extensions.Contains(System.IO.Path.GetExtension(path).ToLowerInvariant()))
        {
            Info = "対応していない形式です。WAV、MP3、M4A、FLAC を選んでください。";
            return;
        }
        try
        {
            var r = await _engine.SendAsync("check_file", new Dictionary<string, object?> { ["path"] = path });
            var duration = r.GetProperty("duration").GetDouble();
            Info = $"録音時間 {Options.FormatSeconds(duration)}　形式 {r.GetProperty("codec").GetString()}";
            RecordName = System.IO.Path.GetFileNameWithoutExtension(path);
            _isChecked = true;
        }
        catch (EngineException e)
        {
            Info = e.Message;
        }
        Refresh();
    }

    public bool CanAccept(string path) =>
        !_isProcessing && Extensions.Contains(System.IO.Path.GetExtension(path).ToLowerInvariant());

    private async Task StartAsync()
    {
        _recordId = null;
        _resultFolder = "";
        Percent = 0;
        Status = "開始しています";
        await _engine.SendAsync("add_file", new Dictionary<string, object?>
        {
            ["path"] = FilePath,
            ["name"] = string.IsNullOrWhiteSpace(RecordName) ? null : RecordName,
            ["direction"] = Direction.Value,
        });
        IsProcessing = true;
    }

    private Task CancelAsync() => _engine.SendAsync("cancel_file");

    public void OnEngineEvent(EngineEvent e)
    {
        switch (e.Type)
        {
            case "file_queued":
                if (_isProcessing) Status = "待機中: " + e.Str("status");
                return;
            case "file_started":
                if (!_isProcessing || !string.Equals(e.Str("path"), FilePath, StringComparison.OrdinalIgnoreCase)) return;
                _recordId = e.Str("record_id");
                Status = "文字起こし中";
                return;
        }
        if (_recordId is null || e.Str("record_id") != _recordId) return;
        switch (e.Type)
        {
            case "progress":
                Percent = e.Num("percent");
                Position = $"{Options.FormatSeconds(e.Num("position"))} / {Options.FormatSeconds(e.Num("duration"))}";
                break;
            case "file_held":
                Status = "ライブ記録中のため保留（終了後に続きから処理します）";
                break;
            case "file_resumed":
                Status = "文字起こし中";
                break;
            case "section_closed":
                Status = $"区間 {e.Int("section"):00} を保存しました";
                break;
            case "record_finished":
            {
                IsProcessing = false;
                _resultFolder = e.Str("folder") ?? "";
                var status = e.Str("status");
                var message = e.Str("message");
                Status = status == "completed"
                    ? message ?? $"完了（発話 {e.Int("utterances")} 件・{e.Int("sections")} 区間）。要約は順次作成します。"
                    : "中断: " + (message ?? "確定分を保存しました");
                if (status == "completed") Percent = 100;
                Refresh();
                if (message != "発話が検出されませんでした" && _recordId is not null)
                    OpenRecordRequested?.Invoke(this, _recordId);
                break;
            }
        }
    }
}
