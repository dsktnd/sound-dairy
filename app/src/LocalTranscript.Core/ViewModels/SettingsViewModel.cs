using System.Text.Json;
using LocalTranscript.Core.Engine;
using LocalTranscript.Core.Mvvm;
using LocalTranscript.Core.Services;

namespace LocalTranscript.Core.ViewModels;

/// <summary>設定（UI-03）。変更は保存し、次回の開始時から反映する。</summary>
public sealed class SettingsViewModel : ObservableObject
{
    private readonly IEngine _engine;
    private readonly IDialogs _dialogs;
    private int _intervalMin = 60;
    private Options.Choice _mic = Options.Directions[0];
    private Options.Choice _pc = Options.Directions[0];
    private Options.Choice _file = Options.Directions[0];
    private string _recordsDir = "";
    private string _recordsPath = "";
    private string _whisperModel = "small";
    private double _sensitivity = 0.5;
    private string _message = "";

    public SettingsViewModel(IEngine engine, IDialogs dialogs)
    {
        _engine = engine;
        _dialogs = dialogs;
        SaveCommand = new AsyncCommand(SaveAsync, null, e => Message = e.Message);
        BrowseFolderCommand = new RelayCommand(() =>
        {
            var p = _dialogs.PickFolder(RecordsPath);
            if (p is not null) RecordsDir = p;
        });
    }

    public IReadOnlyList<Options.Choice> Directions => Options.Directions;
    public IReadOnlyList<int> IntervalPresets => Options.IntervalPresets;
    public AsyncCommand SaveCommand { get; }
    public RelayCommand BrowseFolderCommand { get; }

    /// <summary>区切り間隔（1～240 分）。</summary>
    public int IntervalMin { get => _intervalMin; set => Set(ref _intervalMin, value); }
    public Options.Choice MicDirection { get => _mic; set => Set(ref _mic, value); }
    public Options.Choice PcDirection { get => _pc; set => Set(ref _pc, value); }
    public Options.Choice FileDirection { get => _file; set => Set(ref _file, value); }
    public string RecordsDir { get => _recordsDir; set { if (Set(ref _recordsDir, value)) Raise(nameof(RecordsPath)); } }
    public string RecordsPath => _recordsDir.Length > 0 ? _recordsDir : _recordsPath;
    public string WhisperModel { get => _whisperModel; set => Set(ref _whisperModel, value); }

    /// <summary>
    /// 発話検出の感度（0～1）。上げると開始しきい値を下げて小声を拾いやすくし、
    /// 下げると環境音を拾いにくくする（RT-02）。0.5 が初期値 0.60／0.35。
    /// </summary>
    public double Sensitivity { get => _sensitivity; set => Set(ref _sensitivity, Math.Clamp(value, 0, 1)); }

    public string Message { get => _message; private set => Set(ref _message, value); }

    public static (double start, double end) Thresholds(double sensitivity)
    {
        var start = Math.Round(0.80 - 0.40 * sensitivity, 2); // 0.5 → 0.60
        var end = Math.Round(Math.Min(start - 0.15, 0.55 - 0.40 * sensitivity), 2); // 0.5 → 0.35
        return (start, end);
    }

    public static double SensitivityFrom(double startThreshold) => Math.Clamp((0.80 - startThreshold) / 0.40, 0, 1);

    public async Task LoadAsync()
    {
        Apply(await _engine.SendAsync("settings_get"));
    }

    private void Apply(JsonElement s)
    {
        IntervalMin = s.GetProperty("interval_min").GetInt32();
        MicDirection = Find(s, "mic_direction");
        PcDirection = Find(s, "pc_direction");
        FileDirection = Find(s, "file_direction");
        _recordsPath = s.GetProperty("records_path").GetString() ?? "";
        RecordsDir = s.GetProperty("records_dir").GetString() ?? "";
        Raise(nameof(RecordsPath));
        WhisperModel = s.GetProperty("whisper_model").GetString() ?? "small";
        Sensitivity = SensitivityFrom(s.GetProperty("vad").GetProperty("start_threshold").GetDouble());
        Loaded?.Invoke(this, EventArgs.Empty);
    }

    private static Options.Choice Find(JsonElement s, string key) =>
        Options.Directions.FirstOrDefault(d => d.Value == s.GetProperty(key).GetString()) ?? Options.Directions[0];

    /// <summary>読み込み・保存の後（リアルタイム・ファイル画面の初期値に反映する）。</summary>
    public event EventHandler? Loaded;

    private async Task SaveAsync()
    {
        if (IntervalMin is < 1 or > 240)
        {
            Message = "区切り間隔は1～240分の整数で指定してください";
            return;
        }
        var (start, end) = Thresholds(Sensitivity);
        var r = await _engine.SendAsync("settings_set", new Dictionary<string, object?>
        {
            ["values"] = new Dictionary<string, object?>
            {
                ["interval_min"] = IntervalMin,
                ["mic_direction"] = MicDirection.Value,
                ["pc_direction"] = PcDirection.Value,
                ["file_direction"] = FileDirection.Value,
                ["records_dir"] = RecordsDir,
                ["whisper_model"] = WhisperModel,
                ["vad.start_threshold"] = start,
                ["vad.end_threshold"] = end,
            },
        });
        Apply(r);
        Message = "保存しました（次回の開始から反映します）";
    }
}
