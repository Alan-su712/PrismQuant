using Avalonia;
using Avalonia.Input;
using Avalonia.Controls;
using Avalonia.Controls.Primitives;
using Avalonia.Layout;
using Avalonia.Media;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Controls;

/// <summary>主导航与折叠菜单共用同一份页面顺序、名称和快捷键。</summary>
internal sealed class WorkspaceNavigation : Grid
{
    internal static readonly (string Key, string Short, string Label, string Icon, string Keycap, string Group, string Detail)[] Pages =
    [
        ("home", "总览", "投资总览", "IconHome", "1", "市场", "资产、策略与市场概况"),
        ("terminal", "终端", "市场终端", "IconCandles", "3", "", "多图联动、行情深度与期权链"),
        ("market", "板块", "市场分析", "IconSector", "", "", "行业热力图、指数与基本面扫描"),
        ("mission", "看板", "跨市场看板", "IconGlobe", "0", "", "跨资产行情、异动与大屏"),
        ("live", "实盘", "实盘持仓", "IconBank", "2", "交易", "券商和交易所的账户与仓位"),
        ("trade", "下单", "图表交易", "IconOrders", "5", "", "K 线、指标、委托与成交"),
        ("crypto", "合约", "加密合约", "IconContract", "", "", "永续合约、资金费率与归因"),
        ("prediction", "预测", "预测市场", "IconPrediction", "7", "", "事件盘口、持仓与执行条件"),
        ("research", "研究", "研究台", "IconResearch", "6", "研究与管理", "因子检验、截面、回测与策略"),
        ("engine", "引擎", "量化引擎", "IconEngine", "4", "", "策略运行、任务与审计"),
        ("risk", "风控", "组合风控", "IconShield", "8", "", "风险归因、压力测试与对账"),
        ("journal", "日志", "系统日志", "IconJournal", "9", "", "系统事件与审计记录"),
        ("settings", "设置", "系统设置", "IconSettings", ",", "", "交易渠道、外观和系统配置"),
    ];

    private readonly Dictionary<string, Button> _buttons = new();
    private readonly List<Border> _groups = [];
    private readonly SaltRegion _salt;
    private readonly StackPanel _main = new();
    private readonly StackPanel _footer = new()
    {
        Spacing = UiScale.Unit, Margin = new Thickness(UiScale.Gap),
    };
    private readonly Border _marker = new()
    {
        CornerRadius = UiScale.Medium, IsHitTestVisible = false, Margin = new Thickness(UiScale.Gap, 0),
        VerticalAlignment = VerticalAlignment.Top, IsVisible = false, RenderTransform = new TranslateTransform(),
        [!Border.BackgroundProperty] = UiFactory.DynRes("SurfaceSelectedBrush"),
        Child = new Border
        {
            Width = 3, Height = UiScale.Group, CornerRadius = UiScale.Small,
            HorizontalAlignment = HorizontalAlignment.Left, VerticalAlignment = VerticalAlignment.Center,
            [!Border.BackgroundProperty] = UiFactory.DynRes("AccentBlueTextBrush"),
        },
    };
    private readonly Button _stop;
    private bool? _compact;
    private string _selected = "";

    public WorkspaceNavigation(Action<string> navigate, Action stop)
    {
        RowDefinitions = new RowDefinitions("*,Auto");
        _salt = new SaltRegion(_main, "nav");
        foreach (var page in Pages)
        {
            if (page.Group.Length > 0)
            {
                var section = new Border
                {
                    Child = new TextBlock { Text = page.Group, Tag = "keep_locale", Classes = { "muted" }, FontWeight = FontWeight.Medium,
                        FontSize = UiScale.Caption, Margin = new Thickness(UiScale.Inset, 0) },
                    VerticalAlignment = VerticalAlignment.Center,
                };
                _groups.Add(section);
                _main.Children.Add(section);
            }

            var button = new Button { Classes = { "rail-item" } };
            string keys = page.Keycap.Length == 0 ? "" : $"    Ctrl+{page.Keycap}";
            Describe(button, page.Label + keys + "\n" + page.Detail);
            Avalonia.Automation.AutomationProperties.SetName(button, page.Label);
            if (page.Key == "settings") button.Click += (_, _) => navigate(page.Key);
            else _salt.Bind(button, () => navigate(page.Key), page.Icon, page.Keycap.Length == 0 ? "" : "Ctrl+" + page.Keycap);
            button.PointerEntered += (_, _) =>
            {
                if (page.Key != "mission" && button.Content is Grid row) MotionEngine.PlayIconMicroAnimation(row.Children[0], page.Key);
            };
            _buttons.Add(page.Key, button);
            (page.Key == "settings" ? _footer : _main).Children.Add(button);
        }
        _stop = new Button { Classes = { "rail-item", "stop" } };
        Describe(_stop, "紧急停止    Alt+Shift+K");
        Avalonia.Automation.AutomationProperties.SetName(_stop, "紧急停止");
        _stop.Click += (_, _) => stop();
        _footer.Children.Add(_stop);
        var footer = new Border { Child = _footer };
        SetRow(footer, 1);
        var scroller = new ScrollViewer { Content = _salt, VerticalScrollBarVisibility = ScrollBarVisibility.Auto };
        scroller.ScrollChanged += (_, _) => PlaceMarker(false);
        SetRowSpan(_marker, 2);
        Children.Add(_marker);
        Children.Add(scroller);
        Children.Add(footer);
        SetCompact(false);
        AttachedToVisualTree += (_, _) =>
        {
            TranslateLabels();
            LocaleService.LanguageChanged += LanguageChanged;
        };
        DetachedFromVisualTree += (_, _) => LocaleService.LanguageChanged -= LanguageChanged;
    }

    private static void Describe(Button button, string hint)
    {
        ToolTip.SetTip(button, hint);
        ToolTip.SetPlacement(button, PlacementMode.Right);
        ToolTip.SetShowDelay(button, 280);
        button.GotFocus += (_, e) =>
        {
            if (e.NavigationMethod is NavigationMethod.Tab or NavigationMethod.Directional)
                ToolTip.SetIsOpen(button, true);
        };
        button.LostFocus += (_, _) => ToolTip.SetIsOpen(button, false);
    }

    public void SetCompact(bool compact)
    {
        if (_compact == compact) return;
        _compact = compact;
        _marker.Height = compact ? UiScale.Field : UiScale.Control;
        _main.Margin = new Thickness(UiScale.Gap, UiScale.Gap, UiScale.Gap, UiScale.Unit);
        _main.Spacing = compact ? UiScale.Unit : UiScale.Fine;
        foreach (var section in _groups)
        {
            section.IsVisible = !compact || section != _groups[0];
            section.Child!.IsVisible = !compact;
            section.Height = compact ? 1 : UiScale.DenseRow;
            section.Margin = compact ? new Thickness(UiScale.Gap, UiScale.Unit) :
                new Thickness(0, section == _groups[0] ? 0 : UiScale.Inset, 0, 0);
            section.Background = compact ? UiFactory.ResBrush("PaneOutlineBrush") : Brushes.Transparent;
        }
        foreach (var page in Pages)
        {
            var button = _buttons[page.Key];
            button.Height = compact ? UiScale.Field : UiScale.Control;
            button.Content = Label(page.Icon, page.Label, compact, page.Keycap);
        }
        _stop.Height = compact ? UiScale.Field : UiScale.Control;
        _stop.Content = Label("IconKill", "紧急停止", compact);
        TranslateLabels();
    }

    private void LanguageChanged(string language)
    {
        if (Avalonia.Threading.Dispatcher.UIThread.CheckAccess()) TranslateLabels();
        else Avalonia.Threading.Dispatcher.UIThread.Post(TranslateLabels);
    }

    internal void TranslateLabels()
    {
        _salt.Refresh();
        int group = 0;
        foreach (var page in Pages)
        {
            if (page.Group.Length > 0 && _groups[group++].Child is TextBlock heading)
                heading.Text = LocaleService.Tr(page.Group);
            if (_buttons[page.Key].Content is Grid row && row.Children.LastOrDefault() is TextBlock label)
            {
                label.Text = LocaleService.Tr(page.Label);
                if (row.Children.Count == 3) row.Children[1].IsVisible = label.Text.Length <= 5;
            }
            Avalonia.Automation.AutomationProperties.SetName(_buttons[page.Key], LocaleService.Tr(page.Label));
        }
        if (_stop.Content is Grid stop && stop.Children.LastOrDefault() is TextBlock caption)
            caption.Text = LocaleService.Tr("紧急停止");
        Avalonia.Automation.AutomationProperties.SetName(_stop, LocaleService.Tr("紧急停止"));
    }

    protected override Size ArrangeOverride(Size finalSize)
    {
        var arranged = base.ArrangeOverride(finalSize);
        PlaceMarker(false);
        return arranged;
    }

    private double _destination = double.NaN;
    private void PlaceMarker(bool animate)
    {
        if (!_buttons.TryGetValue(_selected, out var button) || button.Bounds.Height <= 0) return;
        var mid = button.TranslatePoint(new Point(0, button.Bounds.Height / 2), this);
        if (mid is not { } point) return;
        double next = Math.Round(point.Y - _marker.Height / 2);
        // 导航可滚动，选中项移出视口后不能把底栏染成选中状态。
        if (_selected != "settings" && (next < 0 || next + _marker.Height > RowDefinitions[0].ActualHeight))
        {
            _marker.IsVisible = false;
            return;
        }
        if (_marker.IsVisible && _destination == next) return;
        var shift = (TranslateTransform)_marker.RenderTransform!;
        MotionEngine.PlayRailPillSlide(_marker, animate && _marker.IsVisible ? shift.Y : next, next);
        _destination = next;
        _marker.IsVisible = true;
    }

    private static Grid Label(string icon, string name, bool compact, string keycap = "")
    {
        var row = new Grid
        {
            ColumnDefinitions = new ColumnDefinitions(compact ? "*" : "20,*,Auto"), ColumnSpacing = UiScale.Unit,
            Margin = compact ? default : new Thickness(UiScale.Gap, 0),
        };
        Control glyph = icon == "IconGlobe"
            ? new NavigationGlobe { Width = UiScale.ItemIcon, Height = UiScale.ItemIcon }
            : UiFactory.MakeIcon(icon, UiScale.ItemIcon, Brushes.Transparent, 1.8);
        if (glyph is Viewbox { Child: Avalonia.Controls.Shapes.Path path })
            path.ClearValue(Avalonia.Controls.Shapes.Shape.FillProperty);
        row.Children.Add(glyph);
        if (compact) return row;

        var label = new TextBlock
        {
            Text = name, Tag = "keep_locale", FontSize = UiScale.Label, Classes = { "rail-label" },
            VerticalAlignment = VerticalAlignment.Center, TextTrimming = TextTrimming.CharacterEllipsis,
        };
        if (keycap.Length != 0)
        {
            var hint = new TextBlock
            {
                Text = "Ctrl+" + keycap, FontSize = UiScale.Micro, Classes = { "caption" },
                VerticalAlignment = VerticalAlignment.Center, Tag = "keep_locale",
            };
            SetColumn(hint, 2);
            row.Children.Add(hint);
        }
        SetColumn(label, 1);
        row.Children.Add(label);
        return row;
    }

    public string Select(string key, bool animate)
    {
        var page = Pages.FirstOrDefault(x => x.Key == key);
        if (page.Key == null) page = Pages[0];
        if (_buttons.TryGetValue(_selected, out var old)) old.Classes.Remove("current");
        var button = _buttons[page.Key];
        button.Classes.Set("current", true);
        _selected = page.Key;
        _salt.Refresh();
        if (IsEffectivelyVisible)
        {
            button.BringIntoView();
            PlaceMarker(animate);
            if (animate && !_salt.Pulse(button) && button.Content is Grid row)
                MotionEngine.PlayIconMicroAnimation(row.Children[0], page.Key);
        }
        return page.Label;
    }
}
