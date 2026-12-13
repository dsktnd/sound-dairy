using LocalTranscript.Core.Engine;
using LocalTranscript.Core.Mvvm;
using LocalTranscript.Core.Services;

namespace LocalTranscript.Core.ViewModels;

/// <summary>画面全体。エンジンのイベントを画面スレッドに渡し、各画面に配る。</summary>
public sealed class MainViewModel : ObservableObject
{
    private readonly IUiDispatcher _ui;
    private string _engineStatus = "処理プロセスを起動しています…";
    private int _selectedTab;

    public MainViewModel(IEngine engine, IAudioDevices devices, IDialogs dialogs, IUiDispatcher ui)
    {
        _ui = ui;
        Live = new LiveViewModel(engine, devices, dialogs);
        File = new FileViewModel(engine, dialogs);
        History = new HistoryViewModel(engine, dialogs);
        Settings = new SettingsViewModel(engine, dialogs);
        engine.EventReceived += (_, e) => _ui.Post(() => OnEngineEvent(e));
        Settings.Loaded += (_, _) =>
        {
            if (!Live.IsRecording)
                Live.ApplySettings(Settings.MicDirection.Value, Settings.PcDirection.Value, Settings.IntervalMin);
            File.Direction = Settings.FileDirection;
            File.IntervalMin = Settings.IntervalMin;
            File.SaveFolder = Settings.RecordsPath;
        };
        File.OpenRecordRequested += async (_, id) =>
        {
            SelectedTab = 2;
            try { await History.OpenRecordAsync(id); } catch (Exception ex) { EngineStatus = ex.Message; }
        };
    }

    public LiveViewModel Live { get; }
    public FileViewModel File { get; }
    public HistoryViewModel History { get; }
    public SettingsViewModel Settings { get; }

    public string EngineStatus { get => _engineStatus; set => Set(ref _engineStatus, value); }
    public int SelectedTab { get => _selectedTab; set => Set(ref _selectedTab, value); }

    /// <summary>処理プロセスの起動後に呼ぶ。</summary>
    public async Task InitializeAsync(EngineEvent ready)
    {
        var recovered = ready.Get("recovered")?.GetArrayLength() ?? 0;
        EngineStatus = recovered > 0
            ? $"異常終了した記録を {recovered} 件復旧しました（履歴で「未完了」と表示）"
            : "準備完了";
        await Settings.LoadAsync();
        Live.RefreshDevices();
        await History.RefreshAsync();
    }

    public void OnEngineEvent(EngineEvent e)
    {
        Live.OnEngineEvent(e);
        File.OnEngineEvent(e);
        History.OnEngineEvent(e);
        if (e.Type == "status") EngineStatus = e.Str("message") ?? EngineStatus;
    }
}
