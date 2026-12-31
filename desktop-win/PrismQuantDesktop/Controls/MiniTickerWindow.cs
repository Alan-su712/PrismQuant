using Avalonia;
using Avalonia.Controls;
using Avalonia.Input;
using Avalonia.Layout;
using Avalonia.Media;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Controls;

/// <summary>悬浮条按当前行情源显示成交价，单独标注账户模式和渠道。</summary>
public sealed class MiniTickerWindow : Window
{
    private readonly Action _onRestoreMain;
    private readonly Action<string, string> _onOpenSymbol;
    private readonly Dictionary<string, (TextBlock Source, TextBlock Px, TextBlock Chg)> _slots = new(StringComparer.OrdinalIgnoreCase);
    private readonly TextBlock _eqTxt = new() { Text = "—", FontSize = UiScale.Caption, FontWeight = FontWeight.SemiBold, Classes = { "mono" }, VerticalAlignment = VerticalAlignment.Center };
    private readonly Avalonia.Controls.Shapes.Ellipse _dot = new() { Width = 7, Height = 7, Fill = new SolidColorBrush(Color.Parse("#64748B")), VerticalAlignment = VerticalAlignment.Center };
    private readonly Border _shell;

    public MiniTickerWindow(Action onRestoreMain, Action<string, string> onOpenSymbol)
    {
        _onRestoreMain = onRestoreMain;
        _onOpenSymbol = onOpenSymbol;

        Title = "PrismQuant · 悬浮盯盘";
        SizeToContent = SizeToContent.Width;
        Height = 70;
        MinWidth = 620;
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
            Spacing = UiScale.Gap,
            VerticalAlignment = VerticalAlignment.Center,
            Margin = new Thickness(12, 0, 8, 0),
        };

        var brand = new StackPanel
        {
            Orientation = Orientation.Horizontal,
            Spacing = UiScale.Unit,
            VerticalAlignment = VerticalAlignment.Center,
            Cursor = new Cursor(StandardCursorType.Hand),
        };
        brand.Children.Add(_dot);
        var account = new StackPanel { Spacing = UiScale.Fine };
        account.Children.Add(new TextBlock { Text = "PrismQuant", FontSize = UiScale.Caption, FontWeight = FontWeight.SemiBold, Classes = { "muted" } });
        account.Children.Add(_eqTxt);
        brand.Children.Add(account);
        brand.PointerPressed += (_, e) =>
        {
            if (e.ClickCount >= 2) { _onRestoreMain(); e.Handled = true; }
        };
        row.Children.Add(brand);
        row.Children.Add(Sep());

        var defs = new[]
        {
            ("tradfi", "QQQ", "QQQ"),
            ("tradfi", "SPY", "SPY"),
            ("crypto", "BTCUSDT", "BTC"),
            ("crypto", "ETHUSDT", "ETH"),
        };

        foreach (var (mkt, sym, label) in defs)
        {
            var px = new TextBlock { Text = "--", FontSize = UiScale.Caption, FontWeight = FontWeight.SemiBold, Classes = { "mono" }, VerticalAlignment = VerticalAlignment.Center };
            var chg = new TextBlock { Text = "", FontSize = UiScale.Micro, Classes = { "mono" }, VerticalAlignment = VerticalAlignment.Center };
            var source = new TextBlock { Text = "待同步", FontSize = UiScale.Micro, Classes = { "muted" } };
            _slots[sym] = (source, px, chg);
            var head = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Unit };
            head.Children.Add(new TextBlock { Text = label, FontSize = UiScale.Caption, FontWeight = FontWeight.SemiBold });
            head.Children.Add(source);
            var values = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Unit };
            values.Children.Add(px);
            values.Children.Add(chg);
            var sp = new StackPanel { MinWidth = 92, Spacing = UiScale.Fine };
            sp.Children.Add(head);
            sp.Children.Add(values);

            string capM = mkt, capS = sym;
            var btn = new Button
            {
                Content = sp,
                Classes = { "ghost" },
                Padding = new Thickness(8, 3),
                BorderThickness = new Thickness(0),
                CornerRadius = UiScale.Medium,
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
            Height = UiScale.CompactControl,
            Padding = new Thickness(0),
            FontSize = UiScale.Caption,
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
            Height = UiScale.CompactControl,
            Padding = new Thickness(0),
            FontSize = UiScale.Body,
            VerticalAlignment = VerticalAlignment.Center,
            Cursor = new Cursor(StandardCursorType.Hand),
        };
        ToolTip.SetTip(btnHide, "隐藏迷你悬浮盯盘条");
        btnHide.Click += (_, _) => Hide();

        var actions = new StackPanel
        {
            Orientation = Orientation.Horizontal,
            Spacing = UiScale.Unit,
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
            Height = 54,
            Margin = new Thickness(8),
            CornerRadius = UiScale.Medium,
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

    internal void UpdateQuotes(MarketChannel channel, QuoteBatch? batch)
    {
        foreach (string symbol in channel.IsEquity ? new[] { "QQQ", "SPY" } : ["BTCUSDT", "ETHUSDT"])
        {
            var slot = _slots[symbol];
            slot.Source.Text = channel.Label;
            var item = batch?.Quotes.GetValueOrDefault(symbol) ?? default;
            slot.Px.Text = QuoteDisplay.Price(item.Px);
            slot.Chg.Text = item.Px > 0 ? QuoteDisplay.Change(item.Pct) : "";
            slot.Chg.Foreground = UiFactory.ResBrush(item.Pct switch
            {
                > 0 => "GainBrush", < 0 => "LossBrush", _ => "TextSecondaryBrush",
            }, "#94A3B8");
        }
    }

    internal void UpdateEquity(string display, bool online)
    {
        _eqTxt.Text = display;
        _dot.Fill = UiFactory.ResBrush(online ? "GainBrush" : "WarnBrush", "#94A3B8");
    }
}
