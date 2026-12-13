using System.ComponentModel;
using System.Windows;
using LocalTranscript.App.Services;
using LocalTranscript.Core.ViewModels;

namespace LocalTranscript.App;

public partial class MainWindow : Window
{
    private readonly MainViewModel _vm;
    private readonly TrayIcon _tray;
    private bool _closingConfirmed;

    public MainWindow(MainViewModel vm)
    {
        InitializeComponent();
        _vm = vm;
        DataContext = vm;
        _tray = new TrayIcon(Restore);
        vm.Live.PropertyChanged += (_, e) =>
        {
            if (e.PropertyName is nameof(LiveViewModel.IsRecording) or nameof(LiveViewModel.State)
                or nameof(LiveViewModel.UsesInput))
                UpdateTray();
        };
        StateChanged += (_, _) => UpdateTray();
    }

    private void UpdateTray()
    {
        var live = _vm.Live;
        // 記録中（入力を使用中・一時停止中）は、最小化しても状態をタスクトレイに表示する
        _tray.Update(live.IsRecording, live.UsesInput ? $"入力使用中・{live.State}" : live.State);
    }

    private void Restore()
    {
        Show();
        if (WindowState == WindowState.Minimized) WindowState = WindowState.Normal;
        Activate();
    }

    protected override async void OnClosing(CancelEventArgs e)
    {
        if (_closingConfirmed || !_vm.Live.IsRecording)
        {
            _vm.Live.StopDeviceTest();
            _tray.Dispose();
            base.OnClosing(e);
            return;
        }
        e.Cancel = true;
        if (System.Windows.MessageBox.Show("記録を停止して終了しますか？（確定した本文は保存されます）", "終了の確認",
                MessageBoxButton.OKCancel, MessageBoxImage.Question) != MessageBoxResult.OK)
            return;
        await _vm.Live.ShutdownAsync();
        _closingConfirmed = true;
        Close();
    }
}
