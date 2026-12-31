using Avalonia;
using Avalonia.Controls;
using Avalonia.Input;
using Avalonia.Layout;
using Avalonia.Media;
using Avalonia.Threading;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Controls;

/// <summary>
/// 最小化至系统托盘时的右下角原生亚克力气泡提示：
/// 明确告知用户「已留存在后台运行」而非直接退出，点击气泡可立即恢复主窗口，3.8 秒自动淡出关闭。
/// </summary>
public sealed class TrayBalloonToast : Window
{
    private readonly DispatcherTimer _closeTimer;

    public TrayBalloonToast(string title, string message, Action? onClickRestore = null)
    {
        Width = 348;
        SizeToContent = SizeToContent.Height;
        CanResize = false;
        ShowInTaskbar = false;
        Topmost = true;
        SystemDecorations = SystemDecorations.None;
        Background = Brushes.Transparent;

        var ico = new Border
        {
            Width = 30,
            Height = 30,
            CornerRadius = UiScale.Medium,
            Background = new SolidColorBrush(Color.Parse("#2422C55E")),
            VerticalAlignment = VerticalAlignment.Top,
            Child = UiFactory.MakePrismLogo(18),
        };
        var txtSp = new StackPanel { Spacing = UiScale.Unit };
        txtSp.Children.Add(new TextBlock { Text = title, FontSize = UiScale.Body, FontWeight = FontWeight.SemiBold, TextWrapping = TextWrapping.Wrap });
        txtSp.Children.Add(new TextBlock { Text = message, FontSize = UiScale.Caption, Classes = { "muted" }, TextWrapping = TextWrapping.Wrap, LineHeight = 16 });

        var row = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,10,*") };
        Grid.SetColumn(ico, 0); Grid.SetColumn(txtSp, 2);
        row.Children.Add(ico); row.Children.Add(txtSp);

        var card = new Border
        {
            CornerRadius = UiScale.Medium,
            BorderThickness = new Thickness(0),
            Padding = new Thickness(13, 11),
            Cursor = new Cursor(StandardCursorType.Hand),
            Child = row,
        };
        card.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfacePopupGlassBrush"));

        card.PointerPressed += (_, _) =>
        {
            onClickRestore?.Invoke();
            Close();
        };

        Content = card;

        _closeTimer = new DispatcherTimer { Interval = TimeSpan.FromSeconds(3.8) };
        _closeTimer.Tick += (_, _) =>
        {
            _closeTimer.Stop();
            try { Close(); } catch { }
        };

        Opened += (_, _) =>
        {
            NativeWindowChrome.ApplyWin11Acrylic(this);
            PositionBottomRight();
            _closeTimer.Start();
        };
        Closed += (_, _) => _closeTimer.Stop();
    }

    private void PositionBottomRight()
    {
        try
        {
            var screen = Screens.Primary;
            if (screen == null) return;
            var wa = screen.WorkingArea;
            double scale = RenderScaling > 0 ? RenderScaling : 1.0;
            int pxW = (int)Math.Round(Width * scale);
            int pxH = (int)Math.Round(Math.Max(78, Bounds.Height) * scale);
            int margin = (int)Math.Round(16 * scale);
            Position = new PixelPoint(wa.Right - pxW - margin, wa.Bottom - pxH - margin);
        }
        catch { }
    }

    public static void ShowHint(string title, string message, Action? onClickRestore = null)
    {
        Dispatcher.UIThread.Post(() =>
        {
            try
            {
                var win = new TrayBalloonToast(title, message, onClickRestore);
                win.Show();
            }
            catch { }
        });
    }
}
