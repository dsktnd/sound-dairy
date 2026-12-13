using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Media.Animation;
using LocalTranscript.Core.ViewModels;

namespace LocalTranscript.App.Views;

public partial class HistoryView : System.Windows.Controls.UserControl
{
    // 区間と時刻 → 本文の行（要約の時刻から本文へ移動するため）
    private readonly Dictionary<(int, string), Border> _rows = new();

    public HistoryView()
    {
        InitializeComponent();
        DataContextChanged += (_, _) =>
        {
            if (DataContext is HistoryViewModel vm) vm.Sections.CollectionChanged += (_, _) => _rows.Clear();
        };
    }

    private HistoryViewModel? Vm => DataContext as HistoryViewModel;

    private void OnUtteranceLoaded(object sender, RoutedEventArgs e)
    {
        if (sender is Border { Tag: UtteranceView u } b) _rows.TryAdd((u.Section, u.Time), b);
    }

    private void OnTimeClick(object sender, RoutedEventArgs e)
    {
        if (sender is not System.Windows.Documents.Hyperlink { Tag: TimeRef t }) return;
        if (!_rows.TryGetValue((t.Section, t.Time), out var row)) return;
        row.BringIntoView();
        var brush = new SolidColorBrush(Color.FromRgb(0xFF, 0xF0, 0xB3));
        row.Background = brush;
        brush.BeginAnimation(SolidColorBrush.OpacityProperty,
            new DoubleAnimation(1, 0, TimeSpan.FromSeconds(2.5)) { BeginTime = TimeSpan.FromSeconds(1) });
    }

    private static UtteranceView? FromMenu(object sender) =>
        (sender as MenuItem)?.DataContext as UtteranceView;

    private async void OnRetranslateJa(object sender, RoutedEventArgs e)
    {
        if (FromMenu(sender) is { } u && Vm is { } vm) await vm.RetranslateAsync(u.Id, "ja");
    }

    private async void OnRetranslateEn(object sender, RoutedEventArgs e)
    {
        if (FromMenu(sender) is { } u && Vm is { } vm) await vm.RetranslateAsync(u.Id, "en");
    }
}
