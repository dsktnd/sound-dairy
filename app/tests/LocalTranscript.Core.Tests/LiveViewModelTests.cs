using LocalTranscript.Core.Engine;
using LocalTranscript.Core.Services;
using LocalTranscript.Core.ViewModels;

namespace LocalTranscript.Core.Tests;

public class LiveViewModelTests
{
    private static (LiveViewModel vm, FakeEngine engine, FakeDevices devices) Make(string mode = "both")
    {
        var engine = new FakeEngine
        {
            Reply = (cmd, _) => cmd switch
            {
                "start_live" => new { record_id = "R1", folder = "/tmp/rec" },
                "stop_live" => new { utterances = 2, untranslated = 0 },
                _ => null,
            },
        };
        var devices = new FakeDevices();
        var vm = new LiveViewModel(engine, devices, new FakeDialogs());
        vm.RefreshDevices();
        vm.Mode = Options.Modes.First(m => m.Value == mode);
        return (vm, engine, devices);
    }

    [Fact]
    public async Task Inputs_are_opened_only_after_start_and_follow_the_mode()
    {
        var (vm, engine, devices) = Make("mic");
        Assert.Equal("停止中", vm.State);
        Assert.Empty(devices.Opened); // 起動直後はマイクにアクセスしない
        await vm.StartCommand.ExecuteAsync();
        Assert.Equal(["start_live"], engine.Commands);
        var args = engine.Sent[0].Args!;
        Assert.Equal("mic", args["mode"]);
        Assert.Equal(["mic"], ((Dictionary<string, string>)args["directions"]!).Keys.ToArray());
        Assert.Equal(["mic"], devices.Opened.Select(s => s.Source));
        Assert.True(vm.IsRecording && vm.UsesInput);
        devices.Opened[0].Emit(1600);
        Assert.Equal(("mic", 1600), engine.Audio.Single());
    }

    [Fact]
    public async Task Rejected_direction_restores_previous_choice()
    {
        var (vm, engine, _) = Make("mic");
        await vm.StartCommand.ExecuteAsync();
        var original = vm.MicDirection;
        engine.Reply = (_, _) => new InvalidOperationException("モデルがありません");
        vm.MicDirection = Options.Directions.First(d => d.Value == "en-ja");
        Assert.Equal(original, vm.MicDirection);
        Assert.Equal("モデルがありません", vm.LastError);
    }

    [Fact]
    public async Task Pause_releases_inputs_and_resume_reopens()
    {
        var (vm, engine, devices) = Make();
        await vm.StartCommand.ExecuteAsync();
        Assert.Equal(2, devices.Opened.Count);
        await vm.PauseResumeCommand.ExecuteAsync();
        Assert.All(devices.Opened, s => Assert.True(s.Disposed));
        Assert.True(vm.IsPaused);
        Assert.False(vm.UsesInput);
        Assert.Equal("再開", vm.PauseResumeLabel);
        await vm.PauseResumeCommand.ExecuteAsync();
        Assert.Equal(4, devices.Opened.Count);
        Assert.Equal(["start_live", "pause", "resume"], engine.Commands);
    }

    [Fact]
    public async Task Device_failure_reports_input_lost_and_keeps_other_input()
    {
        var (vm, engine, devices) = Make();
        devices.FailOn = "mic";
        await vm.StartCommand.ExecuteAsync();
        Assert.Contains("input_lost", engine.Commands);
        Assert.Equal("切断", vm.Mic.State);
        Assert.Equal(["pc"], devices.Opened.Select(s => s.Source));
        Assert.Contains("マイク", vm.LastError);
        devices.Opened[0].Fail("機器が切断されました");
        await Task.Delay(10);
        Assert.Equal(2, engine.Commands.Count(c => c == "input_lost"));
    }

    [Fact]
    public async Task Muted_input_sends_no_audio_and_stop_closes_everything()
    {
        var (vm, engine, devices) = Make();
        await vm.StartCommand.ExecuteAsync();
        await vm.MuteMicCommand.ExecuteAsync();
        Assert.True(vm.Mic.Muted);
        devices.Opened.First(s => s.Source == "mic").Emit(160);
        devices.Opened.First(s => s.Source == "pc").Emit(160);
        Assert.Equal(["pc"], engine.Audio.Select(a => a.Source));
        await vm.StopCommand.ExecuteAsync();
        Assert.All(devices.Opened, s => Assert.True(s.Disposed));
        Assert.False(vm.IsRecording);
        Assert.False(vm.Mic.Muted);
        Assert.Contains("本文保存済み（2 件）", vm.SummaryStatus);
    }

    [Fact]
    public async Task Failed_start_does_not_open_inputs()
    {
        var (vm, engine, devices) = Make();
        engine.Reply = (cmd, _) => cmd == "start_live" ? new EngineException("文字起こしモデルを読み込めません") : null;
        await vm.StartCommand.ExecuteAsync();
        Assert.Empty(devices.Opened);
        Assert.False(vm.IsRecording);
        Assert.Contains("モデル", vm.LastError);
    }

    [Fact]
    public void Device_test_opens_and_closes_inputs_without_engine()
    {
        var (vm, engine, devices) = Make();
        vm.TestDevicesCommand.Execute(null);
        Assert.True(vm.IsTesting);
        devices.Opened[0].Emit(100);
        vm.TestDevicesCommand.Execute(null);
        Assert.All(devices.Opened, s => Assert.True(s.Disposed));
        Assert.Empty(engine.Sent);
        Assert.Empty(engine.Audio);
    }

    [Fact]
    public async Task Engine_events_update_status_and_ignore_other_records()
    {
        var (vm, engine, _) = Make();
        await vm.StartCommand.ExecuteAsync();
        engine.EventReceived += (_, e) => vm.OnEngineEvent(e);
        engine.Raise(new { type = "clock", elapsed = 3725.4, section = 2, remaining = 3474.6, delay = 0 });
        Assert.Equal("01:02:05", vm.Elapsed);
        Assert.Equal("区間 02", vm.Section);
        engine.Raise(new { type = "level", source = "pc", db = -30.0, state = "認識中" });
        Assert.Equal(0.5, vm.Pc.Level, 3);
        Assert.Equal("認識中", vm.Pc.State);
        engine.Raise(new { type = "final", record_id = "OTHER", utterance_id = "x", revision = 1, text = "file", t_start = 0 });
        Assert.Empty(vm.Transcript.Lines);
        engine.Raise(new { type = "final", record_id = "R1", utterance_id = "y", revision = 1, text = "live", t_start = 0 });
        Assert.Single(vm.Transcript.Lines);
        Assert.NotEqual("", vm.LastSaved);
        // エンジン側の自動一時停止（全入力切断・未処理 120 秒）
        engine.Raise(new { type = "state", state = "一時停止", reason = "未処理の音声が120秒に達しました" });
        Assert.True(vm.IsPaused);
        Assert.Contains("120秒", vm.LastError);
    }

    [Fact]
    public void Sensitivity_maps_to_spec_thresholds()
    {
        Assert.Equal((0.60, 0.35), SettingsViewModel.Thresholds(0.5));
        var (s, e) = SettingsViewModel.Thresholds(1.0);
        Assert.True(s < 0.6 && e < s);
        Assert.Equal(0.5, SettingsViewModel.SensitivityFrom(0.60), 3);
    }
}

public class ModelsViewModelTests
{
    private sealed class FakeDownloader : IModelDownloader
    {
        public List<string> Keys { get; } = new();

        public Task DownloadAsync(IReadOnlyList<string> keys, IProgress<string> progress, CancellationToken ct)
        {
            Keys.AddRange(keys);
            progress.Report("取得中");
            return Task.CompletedTask;
        }
    }

    private static object Model(string key, bool installed, bool bundled = false) => new
    {
        key, purpose = key, size = "1 MB", source = "repo/" + key, path = "/m/" + key, installed, bundled,
    };

    [Fact]
    public async Task Downloads_only_missing_models_after_confirmation_and_reloads()
    {
        var installed = false;
        var engine = new FakeEngine
        {
            Reply = (cmd, _) => cmd == "models"
                ? new[] { Model("asr", installed), Model("ja-en", true, true), Model("summary", false) }
                : null,
        };
        var dialogs = new FakeDialogs { ConfirmResult = false };
        var dl = new FakeDownloader();
        var vm = new ModelsViewModel(engine, dl, dialogs);
        await vm.RefreshAsync();
        Assert.False(vm.AsrReady);
        Assert.Contains("文字起こしモデルが未導入", vm.Summary);
        Assert.Equal("導入済み（同梱）", vm.Items[1].StatusLabel);

        await vm.DownloadCommand.ExecuteAsync(); // 確認でキャンセル
        Assert.Empty(dl.Keys);

        dialogs.ConfirmResult = true;
        installed = true;
        await vm.DownloadCommand.ExecuteAsync();
        Assert.Equal(["asr", "summary"], dl.Keys);
        Assert.Contains("models_reload", engine.Commands);
        Assert.True(vm.AsrReady);
        // Progress<T> は画面スレッド（試験ではスレッドプール）経由で非同期に届く
        for (var i = 0; i < 100 && !vm.Log.Contains("取得中"); i++) await Task.Delay(10);
        Assert.Contains("取得中", vm.Log);
    }

    [Fact]
    public async Task Japanese_model_alone_is_enough_to_start()
    {
        var engine = new FakeEngine
        {
            Reply = (cmd, _) => cmd == "models"
                ? new[] { Model("asr", false), Model("asr-ja", true, true), Model("summary", false) }
                : null,
        };
        var vm = new ModelsViewModel(engine, new FakeDownloader(), new FakeDialogs());
        await vm.RefreshAsync();
        Assert.True(vm.AsrReady);
    }

    [Fact]
    public void Launch_options_for_other_commands()
    {
        var o = EngineLaunchOptions.Resolve("/nonexistent", "/py", demo: true, home: "/h");
        Assert.Equal(["-m", "sound_dairy", "serve", "--demo"], o.Arguments);
        var d = o.ForCommand("models", "--download", "asr");
        Assert.Equal("/py", d.FileName);
        Assert.Equal(["-m", "sound_dairy", "models", "--download", "asr"], d.Arguments);
        Assert.Equal("/h", d.Environment["SOUND_DAIRY_HOME"]);
    }

    [Fact]
    public void Launch_options_prefer_bundled_python_only_with_marker()
    {
        var app = Directory.CreateTempSubdirectory("lt-app").FullName;
        var engine = Directory.CreateDirectory(Path.Combine(app, "engine")).FullName;
        File.WriteAllText(Path.Combine(engine, EngineLaunchOptions.BundledPythonName), "");
        // 目印がなければ同梱扱いしない（たまたま置かれた python.exe を使わない）
        Assert.False(EngineLaunchOptions.Resolve(app).IsBundled);

        File.WriteAllText(Path.Combine(engine, EngineLaunchOptions.BundleMarker), "");
        var o = EngineLaunchOptions.Resolve(app, demo: true);
        Assert.True(o.IsBundled);
        Assert.Equal(Path.Combine(engine, "python.exe"), o.FileName);
        Assert.Equal(["-X", "utf8", "-m", "sound_dairy", "serve", "--demo"], o.Arguments);
        Assert.Equal(["-X", "utf8", "-m", "sound_dairy", "models"], o.ForCommand("models").Arguments);
        // 開発時に --python を指定したときはそちらを使う
        Assert.False(EngineLaunchOptions.Resolve(app, "/py").IsBundled);
    }
}
