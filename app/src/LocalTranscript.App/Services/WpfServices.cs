using System.Diagnostics;
using System.Windows;
using LocalTranscript.Core.Services;
using Microsoft.Win32;

namespace LocalTranscript.App.Services;

public sealed class WpfDispatcher : IUiDispatcher
{
    public void Post(Action action) => System.Windows.Application.Current?.Dispatcher.BeginInvoke(action);
}

public sealed class WpfDialogs : IDialogs
{
    public string? PickAudioFile()
    {
        var d = new OpenFileDialog
        {
            Title = "音声ファイルを選択",
            Filter = "音声ファイル (*.wav;*.mp3;*.m4a;*.flac)|*.wav;*.mp3;*.m4a;*.flac",
            CheckFileExists = true,
        };
        return d.ShowDialog() == true ? d.FileName : null;
    }

    public string? PickFolder(string? initial)
    {
        var d = new OpenFolderDialog { Title = "保存先を選択", InitialDirectory = initial ?? "" };
        return d.ShowDialog() == true ? d.FolderName : null;
    }

    public bool Confirm(string title, string message) =>
        System.Windows.MessageBox.Show(message, title, MessageBoxButton.OKCancel, MessageBoxImage.Warning) ==
        MessageBoxResult.OK;

    public void ShowError(string title, string message) =>
        System.Windows.MessageBox.Show(message, title, MessageBoxButton.OK, MessageBoxImage.Error);

    public void OpenFolder(string path)
    {
        if (string.IsNullOrEmpty(path) || !System.IO.Directory.Exists(path)) return;
        Process.Start(new ProcessStartInfo("explorer.exe", $"\"{path}\"") { UseShellExecute = true });
    }

    public void CopyText(string text) => System.Windows.Clipboard.SetText(text);
}

/// <summary>入力の使用中は、最小化してもタスクトレイで状態を示す（UI-01）。</summary>
public sealed class TrayIcon : IDisposable
{
    private readonly System.Windows.Forms.NotifyIcon _icon;

    public TrayIcon(Action restore)
    {
        _icon = new System.Windows.Forms.NotifyIcon
        {
            Icon = System.Drawing.SystemIcons.Information,
            Visible = false,
            Text = "Local Transcript",
        };
        _icon.DoubleClick += (_, _) => restore();
        var menu = new System.Windows.Forms.ContextMenuStrip();
        menu.Items.Add("画面を表示", null, (_, _) => restore());
        _icon.ContextMenuStrip = menu;
    }

    public void Update(bool visible, string state)
    {
        _icon.Visible = visible;
        var text = $"Local Transcript：{state}";
        _icon.Text = text.Length > 63 ? text[..63] : text; // NotifyIcon の上限
    }

    public void Dispose()
    {
        _icon.Visible = false;
        _icon.Dispose();
    }
}
