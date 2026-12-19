using Avalonia;
using Avalonia.Controls;
using Avalonia.Input;
using Avalonia.Layout;
using Avalonia.Media;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Controls;

/// <summary>
/// 桌面端专属：Win11 亚克力迷你悬浮盯盘条（Always-on-Top Mini Ticker v2）。
/// - SizeToContent.Width 自适应宽度，彻底杜绝涨跌幅文字与右侧按钮重叠裁切
/// - 外层透明预留阴影留白，彻底消除圆角外的直角裁边与双框重影
/// - 实时接收 QQQ / SPY / BTC / ETH 最新价与 display_change_pct（盘前/盘后 23h 实时代理）
/// </summary>
public sealed class MiniTickerWindow : Window
{
    private readonly Action _onRestoreMain;
    private readonly Action<string, string> _onOpenSymbol;
    private readonly Dictionary<string, (TextBlock Px, TextBlock Chg)> _slots = new(StringComparer.OrdinalIgnoreCase);
    private readonly TextBlock _eqTxt = new() { Text = "$--", FontSize = 11.5, FontWeight = FontWeight.SemiBold, Classes = { "mono" }, VerticalAlignment = VerticalAlignment.Center };
    private readonly Avalonia.Controls.Shapes.Ellipse _dot = new() { Width = 7, Height = 7, Fill = new SolidColorBrush(Color.Parse("#22C55E")), VerticalAlignment = VerticalAlignment.Center };
    private readonly Border _shell;

    public MiniTickerWindow(Action onRestoreMain, Action<string, string> onOpenSymbol)
    {
        _onRestoreMain = onRestoreMain;
        _onOpenSymbol = onOpenSymbol;

        Title = "PrismQuant Mini Ticker";
        SizeToContent = SizeToContent.Width;
        Height = 52;
        MinWidth = 660;
        Width = 720;
        CanResize = false;
        Topmost = true;
        ShowInTaskbar = false;
        SystemDecorations = SystemDecorations.None;
        ExtendClientAreaToDecorationsHint = false;
        TransparencyLevelHint = [WindowTransparencyLevel.Transparent];
        Background = Brushes.Transparent;
        WindowStartupLocation = WindowStartupLocation.Manual;
        Position = new PixelPoint(40, 28);

        var row = new StackPanel
        {
            Orientation = Orientation.Horizontal,
            Spacing = 8,
            VerticalAlignment = VerticalAlignment.Center,
            Margin = new Thickness(12, 0, 8, 0),
        };

        var brand = new StackPanel
        {
            Orientation = Orientation.Horizontal,
            Spacing = 6,
            VerticalAlignment = VerticalAlignment.Center,
            Cursor = new Cursor(StandardCursorType.Hand),
        };
        brand.Children.Add(_dot);
        brand.Children.Add(new TextBlock { Text = "PQ", FontSize = 11.5, FontWeight = FontWeight.Bold, VerticalAlignment = VerticalAlignment.Center });
        brand.Children.Add(_eqTxt);
        brand.PointerPressed += (_, e) =>
        {
            if (e.ClickCount >= 2) { _onRestoreMain(); e.Handled = true; }
        };
        row.Children.Add(brand);
        row.Children.Add(Sep());

        var defs = new[]
        {
            ("tradfi", "QQQ", "NDX"),
            ("tradfi", "SPY", "SPX"),
            ("crypto", "BTCUSDT", "BTC"),
            ("crypto", "ETHUSDT", "ETH"),
        };

        foreach (var (mkt, sym, label) in defs)
        {
            var px = new TextBlock { Text = "--", FontSize = 11.5, FontWeight = FontWeight.SemiBold, Classes = { "mono" }, VerticalAlignment = VerticalAlignment.Center };
            var chg = new TextBlock { Text = "", FontSize = 10.5, Classes = { "mono" }, VerticalAlignment = VerticalAlignment.Center };
            _slots[sym] = (px, chg);

            var sp = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 5, VerticalAlignment = VerticalAlignment.Center };
            sp.Children.Add(new TextBlock { Text = label, FontSize = 10.5, Classes = { "muted" }, VerticalAlignment = VerticalAlignment.Center });
            sp.Children.Add(px);
            sp.Children.Add(chg);

            string capM = mkt, capS = sym;
            var btn = new Button
            {
                Content = sp,
                Classes = { "ghost" },
                Padding = new Thickness(8, 3),
                BorderThickness = new Thickness(0),
                CornerRadius = new CornerRadius(12),
                Cursor = new Cursor(StandardCursorType.Hand),
            };
            btn.Click += (_, _) => { _onRestoreMain(); _onOpenSymbol(capM, capS); };
            row.Children.Add(btn);
        }

        var btnExpand = new Button
        {
            Content = "↗",
            Classes = { "icon-btn" },
            Width = 24,
            Height = 24,
            Padding = new Thickness(0),
            FontSize = 11.5,
            VerticalAlignment = VerticalAlignment.Center,
            Cursor = new Cursor(StandardCursorType.Hand),
        };
        ToolTip.SetTip(btnExpand, "返回 PrismQuant 主终端");
        btnExpand.Click += (_, _) => _onRestoreMain();

        var btnHide = new Button
        {
            Content = "×",
            Classes = { "icon-btn" },
            Width = 24,
            Height = 24,
            Padding = new Thickness(0),
            FontSize = 13,
            VerticalAlignment = VerticalAlignment.Center,
            Cursor = new Cursor(StandardCursorType.Hand),
        };
        ToolTip.SetTip(btnHide, "隐藏迷你悬浮盯盘条");
        btnHide.Click += (_, _) => Hide();

        var actions = new StackPanel
        {
            Orientation = Orientation.Horizontal,
            Spacing = 4,
            VerticalAlignment = VerticalAlignment.Center,
            Margin = new Thickness(4, 0, 10, 0),
        };
        actions.Children.Add(Sep());
        actions.Children.Add(btnExpand);
        actions.Children.Add(btnHide);

        var grid = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,Auto"), Background = Brushes.Transparent };
        Grid.SetColumn(row, 0);
        Grid.SetColumn(actions, 1);
        grid.Children.Add(row);
        grid.Children.Add(actions);

        _shell = new Border
        {
            Height = 36,
            Margin = new Thickness(8),
            CornerRadius = new CornerRadius(18),
            BorderThickness = new Thickness(1),
            BoxShadow = new BoxShadows(new BoxShadow { Blur = 14, OffsetY = 3, Color = Color.FromArgb(0x55, 0, 0, 0) }),
            Child = grid,
        };
        _shell.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceDialogBrush"));
        _shell.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderStrongBrush"));

        _shell.PointerPressed += (_, e) =>
        {
            if (e.GetCurrentPoint(this).Properties.IsLeftButtonPressed && !IsInsideButton(e.Source as Visual))
                BeginMoveDrag(e);
        };

        Content = _shell;
    }

    private static bool IsInsideButton(Visual? v)
    {
        for (Visual? cur = v; cur != null; cur = cur.Parent as Visual)
        {
            if (cur is Button) return true;
        }
        return false;
    }

    private static Border Sep()
    {
        var b = new Border { Width = 1, Height = 14, Margin = new Thickness(2, 0), VerticalAlignment = VerticalAlignment.Center };
        b.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));
        return b;
    }

    private void FitWidthToContent()
    {
        try
        {
            _shell.Measure(new Size(double.PositiveInfinity, 52));
            double desired = Math.Ceiling(_shell.DesiredSize.Width) + 12;
            double target = Math.Clamp(desired, 640, 1180);
            if (Math.Abs(Width - target) >= 4)
            {
                SizeToContent = SizeToContent.Manual;
                Width = target;
            }
        }
        catch { }
    }

    public void UpdateQuote(string symbol, string pxText, string chgText, bool isGain)
    {
        if (!_slots.TryGetValue(symbol, out var slot)) return;
        slot.Px.Text = pxText;
        slot.Chg.Text = chgText;
        slot.Chg.Foreground = UiFactory.ResBrush(isGain ? "GainBrush" : "LossBrush", isGain ? "#22C55E" : "#EF4444");
        FitWidthToContent();
    }

    public void UpdateEquity(double equityUsd, bool online)
    {
        _eqTxt.Text = equityUsd > 0 ? $"${equityUsd:N0}" : "$--";
        _dot.Fill = new SolidColorBrush(Color.Parse(online ? "#22C55E" : "#EF4444"));
        FitWidthToContent();
    }
}
