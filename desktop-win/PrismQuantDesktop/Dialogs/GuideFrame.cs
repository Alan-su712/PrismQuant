using Avalonia;
using Avalonia.Controls;
using Avalonia.Layout;
using Avalonia.Media;
using PrismQuantDesktop.Controls;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Dialogs;

// 两个向导只共享窗口、分页和交互预览。保存、权限和业务状态归各自的窗口。
internal sealed class GuideFrame : Grid
{
    private readonly TextBlock _title = new() { TextWrapping = TextWrapping.Wrap, FontSize = UiScale.Title, FontWeight = FontWeight.SemiBold };
    private readonly TextBlock _intro = new() { Classes = { "muted" }, TextWrapping = TextWrapping.Wrap };
    private readonly ContentControl _content = new() { HorizontalContentAlignment = HorizontalAlignment.Stretch };
    private readonly Grid _stage = new() { ColumnDefinitions = new ColumnDefinitions("*,0"), ClipToBounds = true };
    private readonly ScrollViewer _view;
    private readonly Border _preview = new()
    {
        Classes = { "settings-group" },
        Padding = new Thickness(UiScale.Section), ClipToBounds = true,
    };
    private readonly Button[] _steps;
    private readonly int _last;
    private readonly Grid _footer;
    private readonly Control? _connection;
    private int _current = -1;
    private readonly ActivityIndicator _saving = new() { IsVisible = false };

    internal void SetBusy(bool busy)
    {
        IsEnabled = !busy;
        _saving.IsVisible = busy;
    }
    internal Button Back { get; } = new() { Content = "上一步", Classes = { "ghost" }, Height = UiScale.Tab };
    internal Button Next { get; } = new() { Content = "下一步", Classes = { "primary" }, MinWidth = 100, Height = UiScale.Tab };
    internal Button Skip { get; } = new() { Classes = { "ghost" }, Height = UiScale.Control };
    internal TextBlock Status { get; } = new()
    {
        TextWrapping = TextWrapping.Wrap, Foreground = UiFactory.ResBrush("LossBrush"), FontSize = UiScale.Caption,
        Margin = new Thickness(UiScale.Large, 0, UiScale.Large, UiScale.Gap), IsVisible = false,
    };

    internal GuideFrame(Window host, string[] steps, Action<int> jump, Control? connection = null, Button? extra = null)
    {
        _connection = connection;
        host.Width = 960;
        host.Height = 600;
        host.MinWidth = 800;
        host.MinHeight = 536;
        if (connection != null && host.Screens.Primary is { } screen)
        {
            host.Width = Math.Clamp(screen.WorkingArea.Width / screen.Scaling - UiScale.Group, host.MinWidth, 1120);
            host.Height = Math.Clamp(screen.WorkingArea.Height / screen.Scaling - UiScale.Group, host.MinHeight, 700);
        }
        host.CanResize = true;
        host.SystemDecorations = SystemDecorations.BorderOnly;
        host.ExtendClientAreaToDecorationsHint = true;
        host.ExtendClientAreaChromeHints = Avalonia.Platform.ExtendClientAreaChromeHints.NoChrome;
        Background = UiFactory.ResBrush("SurfaceBaseBrush");
        if (connection == null) NativeWindowChrome.ApplyWin11Chrome(host, NativeWindowChrome.IsCurrentThemeDark, WorkstationTheme.Backdrop);
        RowDefinitions = new RowDefinitions("Auto,*,Auto,Auto");
        var top = new Grid
        {
            ColumnDefinitions = new ColumnDefinitions("*,Auto,Auto,Auto"), Background = Brushes.Transparent,
            Margin = new Thickness(UiScale.Group, UiScale.Section, UiScale.Inset, UiScale.Section), ColumnSpacing = UiScale.Inset,
        };
        top.PointerPressed += (_, e) =>
        {
            if (!e.Handled && e.GetCurrentPoint(host).Properties.IsLeftButtonPressed) host.BeginMoveDrag(e);
        };
        if (connection == null) top.Children.Add(new StackPanel
        {
            Orientation = Orientation.Horizontal, Spacing = UiScale.Inset, IsHitTestVisible = false,
            Children =
            {
                UiFactory.MakePrismLogo(UiScale.Control),
                new StackPanel
                {
                    VerticalAlignment = VerticalAlignment.Center, Spacing = UiScale.Fine,
                    Children =
                    {
                        new TextBlock { Text = "PrismQuant", FontSize = UiScale.Heading, FontWeight = FontWeight.SemiBold, Tag = "keep_locale" },
                        new TextBlock { Text = UiFactory.ProductLine, FontSize = UiScale.Caption, Classes = { "muted" }, Tag = "keep_locale" },
                    },
                },
            },
        });
        if (connection != null) { SetColumn(connection, 1); top.Children.Add(connection); }
        SetColumn(Skip, 2);
        top.Children.Add(Skip);
        var close = new Button { Classes = { "icon-btn" }, Content = UiFactory.MakeIcon("IconClose"), Width = UiScale.Control, Height = UiScale.Control };
        Avalonia.Automation.AutomationProperties.SetName(close, "关闭");
        close.Click += (_, _) => host.Close();
        SetColumn(close, 3);
        top.Children.Add(close);
        Children.Add(top);

        var copy = new Grid { RowDefinitions = new RowDefinitions("Auto,Auto,*"), RowSpacing = UiScale.Gap };
        copy.Children.Add(_title);
        SetRow(_intro, 1);
        copy.Children.Add(_intro);
        _content.Margin = new Thickness(0, 0, UiScale.Large, 0);
        _view = new ScrollViewer { Content = _content, Margin = new Thickness(0, UiScale.Inset, -UiScale.Large, 0) };
        SetRow(_view, 2);
        copy.Children.Add(_view);
        _stage.Children.Add(copy);
        SetColumn(_preview, 1);
        _stage.Children.Add(_preview);
        SetRow(_stage, 1);
        Children.Add(_stage);
        SetRow(Status, 2);
        Children.Add(Status);

        _footer = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), ColumnSpacing = connection == null ? UiScale.Gap : 0 };
        _last = steps.Length - 1;
        _steps = [];
        if (connection == null)
        {
            var links = new WrapPanel { VerticalAlignment = VerticalAlignment.Center };
            _steps = steps.Select((name, i) =>
            {
                var button = new Button { Content = name, Classes = { "ghost" }, FontSize = UiScale.Caption,
                    Padding = UiScale.SegmentPadding, Height = UiScale.Control };
                button.Click += (_, _) => jump(i);
                links.Children.Add(button);
                return button;
            }).ToArray();
            _footer.Children.Add(links);
        }
        var controls = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Gap, Children = { _saving, Back } };
        if (extra != null) controls.Children.Add(extra);
        controls.Children.Add(Next);
        SetColumn(controls, 1);
        _footer.Children.Add(controls);
        var bar = new Border
        {
            Padding = new Thickness(UiScale.Group, UiScale.Section), Child = _footer,
        };
        SetRow(bar, 3);
        Children.Add(bar);
    }

    internal void ShowStep(int index, string title, string intro, Control content, string? demo = null)
    {
        int direction = Math.Sign(index - _current);
        _current = index;
        _title.Text = title;
        _intro.Text = intro;
        if (_connection != null)
        {
            bool last = index == _last;
            _intro.IsVisible = intro.Length != 0;
            _title.IsVisible = _connection.IsVisible = !last;
            _footer.HorizontalAlignment = HorizontalAlignment.Center;
            _title.TextAlignment = demo == null ? TextAlignment.Center : TextAlignment.Left;
            _intro.TextAlignment = demo == null ? TextAlignment.Center : TextAlignment.Left;
            _content.VerticalContentAlignment = demo == null ? VerticalAlignment.Center : VerticalAlignment.Top;
            _view.Margin = new Thickness(0, intro.Length == 0 ? 0 : UiScale.Section, -UiScale.Large, 0);
        }
        _content.Content = content;
        _view.Offset = default;
        Status.IsVisible = false;
        Back.IsVisible = index > 0;
        for (int i = 0; i < _steps.Length; i++)
        {
            _steps[i].Foreground = UiFactory.ResBrush(i == index ? "AccentBlueTextBrush" : "TextMutedBrush");
            _steps[i].FontWeight = i == index ? FontWeight.SemiBold : FontWeight.Normal;
        }
        ShowSample(demo);
        if (direction == 0) return;
        var shift = new TranslateTransform();
        _stage.RenderTransform = shift;
        _ = MotionEngine.Transition(_stage, 270, p =>
        {
            shift.X = direction * UiScale.Group * (1 - p);
            _stage.Opacity = .32 + .68 * p;
        });
    }

    internal void ShowSample(string? mode)
    {
        if (mode != null && _preview.Tag as string == mode) return;
        _preview.Tag = mode;
        _preview.IsVisible = mode != null;
        _stage.Margin = new Thickness(UiScale.Large, UiScale.Group, mode == null ? 0 : UiScale.Large, UiScale.Group);
        _stage.ColumnSpacing = UiScale.Large;
        _stage.ColumnDefinitions[1].Width = mode == null ? new GridLength(0) : new GridLength(1.25, GridUnitType.Star);
        if (mode == null) { _preview.Child = null; return; }
        bool research = mode is "engineer" or "balanced" or "aggressive" or "conservative";
        bool candles = mode is "trader" or "broker_live";
        var plot = new Grid { RowDefinitions = new RowDefinitions("Auto,*,Auto"), RowSpacing = UiScale.Inset };
        var heading = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
        heading.Children.Add(new TextBlock
        {
            Text = research ? "策略与基准" : candles ? "价格与成交量" : "走势预览",
            FontWeight = FontWeight.SemiBold, FontSize = UiScale.Label, VerticalAlignment = VerticalAlignment.Center,
        });
        var badge = new TextBlock { Text = "示例数据", FontSize = UiScale.Caption, Classes = { "muted" }, VerticalAlignment = VerticalAlignment.Center };
        SetColumn(badge, 1);
        heading.Children.Add(badge);
        plot.Children.Add(heading);
        // 固定的离线样例仅交给图表，不写入行情缓存、账户或研究记录。
        var bars = new List<CandleBar>();
        var random = new Random(37);
        double price = 100;
        for (int i = 0; i < 108; i++)
        {
            double open = price;
            price += 0.12 + 0.34 * Math.Sin(i * .19) + 1.7 * (random.NextDouble() - .5);
            bars.Add(new CandleBar(1736121600L + i * 3600, open, Math.Max(open, price) + random.NextDouble() * .6,
                Math.Min(open, price) - random.NextDouble() * .6, price, random.Next(100, 1100)));
        }
        Control chart;
        if (candles)
        {
            var kline = new KlineChartControl { IsLightTheme = ActualThemeVariant == Avalonia.Styling.ThemeVariant.Light, ShowMa20 = true, ShowEma50 = false, ShowMacd = false, IntervalLabel = "1h" };
            kline.SetCandles(bars);
            chart = kline;
        }
        else
        {
            var line = new LineChartControl { IsLightTheme = ActualThemeVariant == Avalonia.Styling.ThemeVariant.Light };
            List<ChartSeries> series = [new(LocaleService.Tr(research ? "策略" : "走势"), Color.Parse("#438CFD"), bars.Select(b => b.Close).ToList(), true)];
            if (research) series.Add(new ChartSeries(LocaleService.Tr("基准"), Color.Parse("#C58937"), bars.Select((b, i) => 100 + i * .08 + (b.Close - 100) * .2).ToList()));
            line.SetData(series, bars.Select((_, i) => (i + 1).ToString()).ToList());
            chart = line;
        }
        SetRow(chart, 1);
        plot.Children.Add(chart);
        var hint = new TextBlock
        {
            Text = candles ? "拖动平移，滚轮缩放，悬停查看价格" : "将鼠标移到图上，查看各时点的读数",
            Classes = { "muted" }, FontSize = UiScale.Caption, TextWrapping = TextWrapping.Wrap,
        };
        SetRow(hint, 2);
        plot.Children.Add(hint);
        _preview.Child = plot;
        var scale = new ScaleTransform();
        plot.RenderTransform = scale;
        plot.RenderTransformOrigin = RelativePoint.Center;
        _ = MotionEngine.Transition(plot, 380, p =>
        {
            scale.ScaleX = scale.ScaleY = .95 + .05 * p;
            plot.Opacity = .25 + .75 * p;
        });
    }
}
