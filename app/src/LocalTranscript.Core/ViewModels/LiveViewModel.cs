using System.Collections.ObjectModel;
using LocalTranscript.Core.Audio;
using LocalTranscript.Core.Engine;
using LocalTranscript.Core.Mvvm;
using LocalTranscript.Core.Services;

namespace LocalTranscript.Core.ViewModels;

/// <summary>1 系統の入力の表示（機器名・音量・発話の検出状態・ミュート）。</summary>
public sealed class InputStatus(string source, string label) : ObservableObject
{
    private double _level;
    private string _state = "停止中";
    private bool _muted;
    private string _deviceName = "";
    private bool _enabled;

    public string Source { get; } = source;
    public string Label { get; } = label;

    /// <summary>0～1 のメーター値（-60 dB～0 dB）。</summary>
    public double Level { get => _level; set => Set(ref _level, value); }
    public string State { get => _state; set => Set(ref _state, value); }
    public bool Muted { get => _muted; set => Set(ref _muted, value); }
    public string DeviceName { get => _deviceName; set => Set(ref _deviceName, value); }
    public bool Enabled { get => _enabled; set => Set(ref _enabled, value); }

    public static double LevelFromDb(double db) => Math.Clamp((db + 60) / 60, 0, 1);
}

/// <summary>リアルタイム画面（UI-01, IN-01, RT-01）。</summary>
public sealed class LiveViewModel : ObservableObject
{
    private readonly IEngine _engine;
    private readonly IAudioDevices _devices;
    private readonly IDialogs _dialogs;
    private readonly Dictionary<string, IAudioSource> _open = new();
    private readonly Dictionary<string, IAudioSource> _testing = new();
    private string _state = "停止中";
    private string _recordName = DefaultName();
    private Options.Choice _mode = Options.Modes[2];
    private Options.Choice _micDirection = Options.Directions[0];
    private Options.Choice _pcDirection = Options.Directions[0];
    private AudioDevice? _micDevice;
    private AudioDevice? _pcDevice;
    private string? _recordId;
    private bool _isRecording;
    private bool _isPaused;
    private bool _isTesting;
    private string _elapsed = "00:00:00";
    private string _section = "";
    private string _remaining = "";
    private string _saveFolder = "";
    private string _lastSaved = "";
    private string _delay = "";
    private string _lastError = "";
    private string _summaryStatus = "";
    private int _intervalMin = 60;

    public LiveViewModel(IEngine engine, IAudioDevices devices, IDialogs dialogs)
    {
        _engine = engine;
        _devices = devices;
        _dialogs = dialogs;
        Mic = new InputStatus("mic", "マイク");
        Pc = new InputStatus("pc", "PC音声");
        StartCommand = new AsyncCommand(StartAsync, () => !_isRecording, ShowError);
        PauseResumeCommand = new AsyncCommand(PauseResumeAsync, () => _isRecording, ShowError);
        StopCommand = new AsyncCommand(StopAsync, () => _isRecording, ShowError);
        MuteMicCommand = new AsyncCommand(() => ToggleMuteAsync(Mic), () => _isRecording && Mic.Enabled, ShowError);
        MutePcCommand = new AsyncCommand(() => ToggleMuteAsync(Pc), () => _isRecording && Pc.Enabled, ShowError);
        TestDevicesCommand = new RelayCommand(ToggleDeviceTest, () => !_isRecording);
        CopyAllCommand = new RelayCommand(() => _dialogs.CopyText(Transcript.ToPlainText()));
        OpenFolderCommand = new RelayCommand(() => _dialogs.OpenFolder(_saveFolder), () => _saveFolder.Length > 0);
        RefreshDevicesCommand = new RelayCommand(RefreshDevices, () => !_isRecording);
        UpdateEnabledInputs();
    }

    public TranscriptViewModel Transcript { get; } = new();
    public InputStatus Mic { get; }
    public InputStatus Pc { get; }
    public IReadOnlyList<Options.Choice> Modes => Options.Modes;
    public IReadOnlyList<Options.Choice> Directions => Options.Directions;
    public ObservableCollection<AudioDevice> Microphones { get; } = new();
    public ObservableCollection<AudioDevice> Speakers { get; } = new();

    public AsyncCommand StartCommand { get; }
    public AsyncCommand PauseResumeCommand { get; }
    public AsyncCommand StopCommand { get; }
    public AsyncCommand MuteMicCommand { get; }
    public AsyncCommand MutePcCommand { get; }
    public RelayCommand TestDevicesCommand { get; }
    public RelayCommand CopyAllCommand { get; }
    public RelayCommand OpenFolderCommand { get; }
    public RelayCommand RefreshDevicesCommand { get; }

    /// <summary>「停止中」「無音待機」「認識中」「一時停止」など。</summary>
    public string State { get => _state; private set => Set(ref _state, value); }

    public string RecordName { get => _recordName; set => Set(ref _recordName, value); }

    public Options.Choice Mode
    {
        get => _mode;
        set
        {
            if (Set(ref _mode, value)) UpdateEnabledInputs();
        }
    }

    public Options.Choice MicDirection { get => _micDirection; set => SetDirection(ref _micDirection, value, "mic"); }
    public Options.Choice PcDirection { get => _pcDirection; set => SetDirection(ref _pcDirection, value, "pc"); }
    public AudioDevice? MicDevice { get => _micDevice; set => Set(ref _micDevice, value); }
    public AudioDevice? PcDevice { get => _pcDevice; set => Set(ref _pcDevice, value); }

    public bool IsRecording { get => _isRecording; private set { if (Set(ref _isRecording, value)) RefreshCommands(); } }
    public bool IsPaused { get => _isPaused; private set { if (Set(ref _isPaused, value)) Raise(nameof(PauseResumeLabel)); } }
    public bool IsTesting { get => _isTesting; private set { if (Set(ref _isTesting, value)) Raise(nameof(TestLabel)); } }
    public bool IsIdle => !_isRecording;
    public string PauseResumeLabel => _isPaused ? "再開" : "一時停止";
    public string TestLabel => _isTesting ? "機器テストを終了" : "機器テスト";

    /// <summary>入力を使用中（タスクトレイに状態を表示する）。</summary>
    public bool UsesInput => _isRecording && !_isPaused;

    public string Elapsed { get => _elapsed; private set => Set(ref _elapsed, value); }
    public string Section { get => _section; private set => Set(ref _section, value); }
    public string Remaining { get => _remaining; private set => Set(ref _remaining, value); }
    public string SaveFolder { get => _saveFolder; private set { if (Set(ref _saveFolder, value)) OpenFolderCommand.RaiseCanExecuteChanged(); } }
    public string LastSaved { get => _lastSaved; private set => Set(ref _lastSaved, value); }
    public string Delay { get => _delay; private set => Set(ref _delay, value); }
    public string LastError { get => _lastError; private set => Set(ref _lastError, value); }
    public string SummaryStatus { get => _summaryStatus; private set => Set(ref _summaryStatus, value); }
    public string? RecordId => _recordId;

    public int IntervalMin { get => _intervalMin; set => Set(ref _intervalMin, value); }

    private static string DefaultName() => $"{DateTime.Now:yyyy-MM-dd HH:mm} の記録";

    private void ShowError(Exception e) => LastError = e.Message;

    private void SetDirection(ref Options.Choice field, Options.Choice value, string source)
    {
        var previous = field;
        if (!Set(ref field, value, source == "mic" ? nameof(MicDirection) : nameof(PcDirection))) return;
        // 会話中の変更は次の発話から適用する
        if (_isRecording && Active(source))
            _ = ChangeDirectionAsync(source, previous, value);
    }

    private async Task ChangeDirectionAsync(string source, Options.Choice previous, Options.Choice value)
    {
        var record = _recordId;
        try
        {
            await _engine.SendAsync("set_direction", new Dictionary<string, object?>
                { ["source"] = source, ["direction"] = value.Value });
        }
        catch (Exception e)
        {
            if (_recordId != record) return;
            LastError = e.Message;
            if (source == "mic" && _micDirection == value)
                Set(ref _micDirection, previous, nameof(MicDirection));
            if (source == "pc" && _pcDirection == value)
                Set(ref _pcDirection, previous, nameof(PcDirection));
        }
    }

    private bool Active(string source) => _mode.Value == "both" || _mode.Value == source;

    private IEnumerable<InputStatus> ActiveInputs() => new[] { Mic, Pc }.Where(i => Active(i.Source));

    private void UpdateEnabledInputs()
    {
        Mic.Enabled = Active("mic");
        Pc.Enabled = Active("pc");
    }

    private void RefreshCommands()
    {
        StartCommand.RaiseCanExecuteChanged();
        PauseResumeCommand.RaiseCanExecuteChanged();
        StopCommand.RaiseCanExecuteChanged();
        MuteMicCommand.RaiseCanExecuteChanged();
        MutePcCommand.RaiseCanExecuteChanged();
        TestDevicesCommand.RaiseCanExecuteChanged();
        RefreshDevicesCommand.RaiseCanExecuteChanged();
        Raise(nameof(IsIdle));
        Raise(nameof(UsesInput));
    }

    /// <summary>設定の初期値を反映する（起動時）。</summary>
    public void ApplySettings(string micDirection, string pcDirection, int intervalMin)
    {
        MicDirection = Options.Directions.FirstOrDefault(d => d.Value == micDirection) ?? Options.Directions[0];
        PcDirection = Options.Directions.FirstOrDefault(d => d.Value == pcDirection) ?? Options.Directions[0];
        IntervalMin = intervalMin;
    }

    /// <summary>機器一覧の取得。機器を列挙するだけで、入力は開かない。</summary>
    public void RefreshDevices()
    {
        try
        {
            Replace(Microphones, _devices.Microphones());
            Replace(Speakers, _devices.Speakers());
            MicDevice = Microphones.FirstOrDefault(d => d.IsDefault) ?? Microphones.FirstOrDefault();
            PcDevice = Speakers.FirstOrDefault(d => d.IsDefault) ?? Speakers.FirstOrDefault();
        }
        catch (Exception e)
        {
            LastError = "機器の一覧を取得できません: " + e.Message;
        }
    }

    private static void Replace<T>(ObservableCollection<T> target, IEnumerable<T> items)
    {
        target.Clear();
        foreach (var i in items) target.Add(i);
    }

    // --- 機器テスト（利用者の操作で始め、終了後は直ちに入力を閉じる） ---
    private void ToggleDeviceTest()
    {
        if (_isTesting)
        {
            StopDeviceTest();
            return;
        }
        LastError = "";
        foreach (var input in ActiveInputs())
        {
            try
            {
                var src = _devices.Open(input.Source, DeviceId(input.Source));
                src.Data += (_, pcm) => input.Level = InputStatus.LevelFromDb(SampleDecoder.LevelDb(pcm));
                src.Failed += (_, msg) => LastError = $"{input.Label}: {msg}";
                input.DeviceName = src.DeviceName;
                input.State = "機器テスト中";
                _testing[input.Source] = src;
                src.Start();
            }
            catch (Exception e)
            {
                LastError = $"{input.Label}を開けません: {e.Message}";
            }
        }
        IsTesting = _testing.Count > 0;
    }

    public void StopDeviceTest()
    {
        foreach (var (source, src) in _testing)
        {
            src.Dispose();
            var input = source == "mic" ? Mic : Pc;
            input.Level = 0;
            input.State = "停止中";
        }
        _testing.Clear();
        IsTesting = false;
    }

    private string? DeviceId(string source) => source == "mic" ? MicDevice?.Id : PcDevice?.Id;

    // --- 記録 ---
    private async Task StartAsync()
    {
        StopDeviceTest();
        LastError = "";
        Transcript.Clear();
        var directions = new Dictionary<string, string>();
        foreach (var i in ActiveInputs())
            directions[i.Source] = (i.Source == "mic" ? MicDirection : PcDirection).Value;
        // 機器・保存先・モデルはエンジン側で確認する。失敗したら入力は開かない。
        var result = await _engine.SendAsync("start_live", new Dictionary<string, object?>
        {
            ["mode"] = Mode.Value,
            ["name"] = string.IsNullOrWhiteSpace(RecordName) ? null : RecordName,
            ["directions"] = directions,
        });
        _recordId = result.GetProperty("record_id").GetString();
        SaveFolder = result.GetProperty("folder").GetString() ?? "";
        IsPaused = false;
        IsRecording = true;
        State = "無音待機";
        SummaryStatus = "";
        Delay = "";
        await OpenInputsAsync();
        Raise(nameof(UsesInput));
    }

    private async Task OpenInputsAsync()
    {
        foreach (var input in ActiveInputs())
        {
            try
            {
                var src = _devices.Open(input.Source, DeviceId(input.Source));
                src.Data += (_, pcm) =>
                {
                    if (!input.Muted) _engine.SendAudio(input.Source, pcm);
                };
                src.Failed += (_, msg) => _ = ReportLostAsync(input, msg);
                input.DeviceName = src.DeviceName;
                input.State = "無音待機";
                _open[input.Source] = src;
                src.Start();
            }
            catch (Exception e)
            {
                await ReportLostAsync(input, e.Message);
            }
        }
    }

    /// <summary>権限不足・機器切断。原因を表示し、正常な入力は続ける（DEV-02）。</summary>
    private async Task ReportLostAsync(InputStatus input, string message)
    {
        input.State = "切断";
        input.Level = 0;
        LastError = $"{input.Label}を使用できません: {message}　設定で機器を選び直してください。";
        if (_open.Remove(input.Source, out var src)) src.Dispose();
        await SendSafe("input_lost", new() { ["source"] = input.Source, ["detail"] = message });
    }

    private void CloseInputs()
    {
        foreach (var src in _open.Values) src.Dispose();
        _open.Clear();
        foreach (var i in new[] { Mic, Pc })
        {
            i.Level = 0;
        }
    }

    private async Task PauseResumeAsync()
    {
        if (!_isPaused)
        {
            CloseInputs(); // 入力を解放する
            await _engine.SendAsync("pause");
            IsPaused = true;
            State = "一時停止";
            foreach (var i in ActiveInputs()) i.State = "一時停止";
        }
        else
        {
            await _engine.SendAsync("resume");
            IsPaused = false;
            State = "無音待機";
            await OpenInputsAsync();
        }
        Raise(nameof(UsesInput));
    }

    private async Task StopAsync()
    {
        CloseInputs();
        State = "停止処理中";
        try
        {
            var r = await _engine.SendAsync("stop_live");
            var n = r.GetProperty("utterances").GetInt32();
            var untranslated = r.TryGetProperty("untranslated", out var u) ? u.GetInt32() : 0;
            State = "停止中";
            SummaryStatus = n == 0
                ? "発話はありませんでした"
                : $"本文保存済み（{n} 件）" + (untranslated > 0 ? $"・翻訳未完了 {untranslated} 件" : "") + "・要約待ち";
        }
        finally
        {
            IsRecording = false;
            IsPaused = false;
            foreach (var i in new[] { Mic, Pc })
            {
                i.State = "停止中";
                i.Muted = false;
            }
            RecordName = DefaultName();
        }
    }

    private async Task ToggleMuteAsync(InputStatus input)
    {
        var on = !input.Muted;
        await _engine.SendAsync("mute", new Dictionary<string, object?> { ["source"] = input.Source, ["on"] = on });
        input.Muted = on;
        input.State = on ? "ミュート" : "無音待機";
        if (on) input.Level = 0;
    }

    private async Task SendSafe(string cmd, Dictionary<string, object?> args)
    {
        try
        {
            await _engine.SendAsync(cmd, args);
        }
        catch (Exception e)
        {
            LastError = e.Message;
        }
    }

    /// <summary>アプリ終了時。入力を閉じて記録を確定する。</summary>
    public async Task ShutdownAsync()
    {
        StopDeviceTest();
        if (_isRecording) await StopAsync();
    }

    // --- エンジンのイベント（画面スレッドで呼ぶ） ---
    public void OnEngineEvent(EngineEvent e)
    {
        var rid = e.Str("record_id");
        if (rid is not null && rid != _recordId) return; // ファイル処理のイベント
        if (Transcript.Apply(e))
        {
            if (e.Type == "final") LastSaved = DateTime.Now.ToString("HH:mm:ss");
            return;
        }
        switch (e.Type)
        {
            case "level":
            {
                var input = e.Str("source") == "mic" ? Mic : Pc;
                if (!input.Muted)
                {
                    input.Level = InputStatus.LevelFromDb(e.Num("db", -120));
                    input.State = e.Str("state") ?? input.State;
                }
                break;
            }
            case "state":
                if (_isRecording) State = e.Str("state") ?? State;
                if (e.Str("state") == "一時停止" && !_isPaused && _isRecording)
                {
                    // 全入力の切断や処理の遅れで、エンジン側が一時停止した
                    CloseInputs();
                    IsPaused = true;
                    var reason = e.Str("reason");
                    if (!string.IsNullOrEmpty(reason)) LastError = reason;
                    Raise(nameof(UsesInput));
                }
                break;
            case "clock":
            {
                Elapsed = Options.FormatSeconds(e.Num("elapsed"));
                Section = $"区間 {e.Int("section"):00}";
                Remaining = "次の区切りまで " + Options.FormatSeconds(e.Num("remaining"));
                var d = e.Num("delay");
                Delay = d >= 1 ? $"処理遅延 {d:0} 秒" : "";
                break;
            }
            case "delay":
                Delay = e.Str("status") == "処理遅延" ? $"処理遅延 {e.Num("seconds"):0} 秒・要約は保留中" : "";
                break;
            case "section_closed":
                LastSaved = DateTime.Now.ToString("HH:mm:ss");
                SummaryStatus = $"区間 {e.Int("section"):00}: {e.Str("status")}";
                break;
            case "summary_done":
                SummaryStatus = $"区間 {e.Int("section"):00}: 要約保存済み";
                break;
            case "summary_failed":
                SummaryStatus = $"区間 {e.Int("section"):00}: 要約失敗（本文は保存済み・履歴から再実行できます）";
                break;
            case "error":
                LastError = e.Str("message") ?? "エラー";
                break;
        }
    }
}
