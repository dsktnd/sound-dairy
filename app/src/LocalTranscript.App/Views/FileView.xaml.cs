using LocalTranscript.Core.ViewModels;

namespace LocalTranscript.App.Views;

public partial class FileView : System.Windows.Controls.UserControl
{
    public FileView() => InitializeComponent();

    private FileViewModel? Vm => DataContext as FileViewModel;

    private static string? DroppedFile(System.Windows.DragEventArgs e) =>
        e.Data.GetData(System.Windows.DataFormats.FileDrop) is string[] { Length: 1 } files ? files[0] : null;

    private void OnDragOver(object sender, System.Windows.DragEventArgs e)
    {
        var path = DroppedFile(e);
        e.Effects = path is not null && Vm?.CanAccept(path) == true
            ? System.Windows.DragDropEffects.Copy
            : System.Windows.DragDropEffects.None;
        e.Handled = true;
    }

    private async void OnDrop(object sender, System.Windows.DragEventArgs e)
    {
        var path = DroppedFile(e);
        if (path is not null && Vm is { } vm && !vm.IsProcessing) await vm.SelectAsync(path);
    }
}
