using System.Windows;
using System.Windows.Controls;

namespace LocalTranscript.App.Views;

public partial class LiveView : System.Windows.Controls.UserControl
{
    private bool _follow = true;

    public LiveView() => InitializeComponent();

    /// <summary>過去の行を読んでいる間は自動スクロールを止め、「最新へ」を表示する。</summary>
    private void OnScrollChanged(object sender, ScrollChangedEventArgs e)
    {
        if (e.ExtentHeightChange == 0)
            _follow = Scroller.VerticalOffset >= Scroller.ScrollableHeight - 4; // 利用者のスクロール
        else if (_follow)
            Scroller.ScrollToEnd(); // 行が増えた
        LatestButton.Visibility = _follow ? Visibility.Collapsed : Visibility.Visible;
    }

    private void OnLatest(object sender, RoutedEventArgs e)
    {
        _follow = true;
        Scroller.ScrollToEnd();
    }
}
