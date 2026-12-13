using System.Windows;
using LocalTranscript.App.Audio;
using LocalTranscript.App.Services;
using LocalTranscript.Core.Engine;
using LocalTranscript.Core.Services;
using LocalTranscript.Core.ViewModels;

namespace LocalTranscript.App;

/// <summary>
/// 起動時に処理プロセス（sound-dairy serve）を開始する。処理プロセスはマイクを開かない。
/// 引数: --demo（モデルなしのデモ）、--python &lt;パス&gt;（開発時に使う Python）、--home &lt;データの場所&gt;
/// </summary>
public partial class App : System.Windows.Application
{
    private EngineClient? _engine;

    protected override async void OnStartup(StartupEventArgs e)
    {
        base.OnStartup(e);
        var args = e.Args;
        string? Arg(string name)
        {
            var i = Array.IndexOf(args, name);
            return i >= 0 && i + 1 < args.Length ? args[i + 1] : null;
        }

        // ポータブル版: exe と同じフォルダーに portable.txt があれば、データをそのフォルダーの data\ に置く
        var portable = PortableMode.Resolve(AppContext.BaseDirectory);
        var options = EngineLaunchOptions.Resolve(AppContext.BaseDirectory, Arg("--python"),
            args.Contains("--demo"), Arg("--home") ?? portable.Home);
        _engine = new EngineClient(options);
        var dialogs = new WpfDialogs();
        var vm = new MainViewModel(_engine, new WasapiAudioDevices(), dialogs, new WpfDispatcher(),
            new ProcessModelDownloader(options));
        var window = new MainWindow(vm);
        MainWindow = window;
        window.Show();

        _engine.Exited += (_, tail) => Dispatcher.BeginInvoke(() =>
        {
            vm.EngineStatus = "処理プロセスが終了しました。アプリを再起動してください。";
            dialogs.ShowError("処理プロセスの終了",
                "文字起こしの処理プロセスが終了しました。確定済みの本文は保存されています。" + tail);
        });
        if (portable.IsPortable) window.Title += "（ポータブル版）";
        try
        {
            var ready = await _engine.StartAsync(TimeSpan.FromSeconds(60));
            await vm.InitializeAsync(ready);
            vm.Notice = portable.Warning ?? portable.Describe();
        }
        catch (Exception ex)
        {
            vm.EngineStatus = "処理プロセスを起動できません";
            dialogs.ShowError("起動エラー", ex.Message);
        }
    }

    protected override void OnExit(ExitEventArgs e)
    {
        _engine?.DisposeAsync().AsTask().Wait(TimeSpan.FromSeconds(8));
        base.OnExit(e);
    }
}
