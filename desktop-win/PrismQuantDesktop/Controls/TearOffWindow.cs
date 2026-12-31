using Avalonia;
using Avalonia.Controls;
using Avalonia.Input;
using Avalonia.Layout;
using Avalonia.Media;
using Avalonia.Platform;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Controls;

/// <summary>
/// 机构多屏可拆独立亚克力副窗（Tear-Off Window）：
/// 支持拖拽至副屏独立驻留、红/蓝/绿 Symbol Linking 色组联动、自动记忆多屏坐标与尺寸。
/// </summary>
public sealed class TearOffWindow : Window
{
    private readonly string _moduleKey;
    private string _linkGroup;
    private readonly Action<string, string>? _onLinkedSymbol;
    private readonly ComboBox _cmbLink;

    public string ModuleKey => _moduleKey;
    public string LinkGroup => _linkGroup;

    public TearOffWindow(
        string moduleKey,
        string title,
        Control content,
        bool isDark,
        string backdropMode,
        Action<string, string>? onLinkedSymbol = null,
        string initialLinkGroup = "red")
    {
        _moduleKey = moduleKey;
        _linkGroup = initialLinkGroup;
        _onLinkedSymbol = onLinkedSymbol;

        Title = $"PrismQuant · {title}";
        Width = 980;
        Height = 640;
        MinWidth = 560;
        MinHeight = 380;
        ExtendClientAreaToDecorationsHint = true;
        ExtendClientAreaChromeHints = ExtendClientAreaChromeHints.NoChrome;
        ExtendClientAreaTitleBarHeightHint = 36;
        Background = Brushes.Transparent;

        var saved = WorkspaceManagerService.GetSavedBounds(moduleKey);
        if (saved != null && saved.Width >= 560 && saved.Height >= 380)
        {
            Width = saved.Width;
            Height = saved.Height;
            Position = new PixelPoint(saved.X, saved.Y);
            WindowStartupLocation = WindowStartupLocation.Manual;
            _linkGroup = saved.LinkGroup;
        }
        else
        {
            WindowStartupLocation = WindowStartupLocation.CenterScreen;
        }

        _cmbLink = UiFactory.MakeCombo([
            ("🔴 红组联动", "red"),
            ("🔵 蓝组联动", "blue"),
            ("🟢 绿组联动", "green"),
            ("⚪ 独立窗口", "none"),
        ], 108, _linkGroup switch { "blue" => 1, "green" => 2, "none" => 3, _ => 0 });
        _cmbLink.Height = UiScale.CompactControl;
        _cmbLink.MinHeight = UiScale.CompactControl;
        _cmbLink.FontSize = UiScale.Caption;
        _cmbLink.SelectionChanged += (_, _) =>
        {
            _linkGroup = UiFactory.GetComboTag(_cmbLink, "red");
            PersistBounds();
        };

        var topBar = new Border
        {
            Height = UiScale.Tab,
            BorderThickness = new Thickness(0, 0, 0, 1),
            Padding = new Thickness(12, 0, 6, 0),
        };
        topBar.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceSidebarBrush"));
        topBar.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));

        var titleSp = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Gap, VerticalAlignment = VerticalAlignment.Center };
        titleSp.Children.Add(UiFactory.MakePrismLogo(17));
        titleSp.Children.Add(new TextBlock { Text = title, FontSize = UiScale.Body, FontWeight = FontWeight.SemiBold, VerticalAlignment = VerticalAlignment.Center });
        titleSp.Children.Add(UiFactory.Badge("Tear-Off", out _, "#38BDF8", "#2238BDF8"));

        var rightSp = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Unit, VerticalAlignment = VerticalAlignment.Center };
        var btnClose = new Button { Content = UiFactory.MakeIcon("IconClose", 11), Classes = { "win-cap", "win-close" }, Height = 30 };
        btnClose.Click += (_, _) => Close();
        rightSp.Children.Add(_cmbLink);
        rightSp.Children.Add(btnClose);

        var barGrid = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
        Grid.SetColumn(titleSp, 0); Grid.SetColumn(rightSp, 1);
        barGrid.Children.Add(titleSp); barGrid.Children.Add(rightSp);
        topBar.Child = barGrid;
        topBar.PointerPressed += (_, e) =>
        {
            if (e.Source is Button or ComboBox) return;
            if (e.GetCurrentPoint(this).Properties.IsLeftButtonPressed) BeginMoveDrag(e);
        };

        var layout = new Grid { RowDefinitions = new RowDefinitions("36,*") };
        Grid.SetRow(topBar, 0); Grid.SetRow(content, 1);
        layout.Children.Add(topBar); layout.Children.Add(content);

        var outer = new Border { Child = layout };
        outer.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceBaseBrush"));
        Content = outer;

        NativeWindowChrome.ApplyWin11Chrome(this, isDark, NativeWindowChrome.ParseBackdrop(backdropMode));

        WorkspaceManagerService.LinkedSymbolChanged += HandleLinkedSymbol;
        Closing += (_, _) =>
        {
            WorkspaceManagerService.LinkedSymbolChanged -= HandleLinkedSymbol;
            PersistBounds();
        };
    }

    private void HandleLinkedSymbol(string group, string market, string symbol)
    {
        if (_onLinkedSymbol == null || _linkGroup == "none") return;
        if (!string.Equals(group, _linkGroup, StringComparison.OrdinalIgnoreCase)) return;
        Avalonia.Threading.Dispatcher.UIThread.Post(() => _onLinkedSymbol(market, symbol));
    }

    private void PersistBounds()
    {
        WorkspaceManagerService.SaveWindowBounds(new TearOffBounds(
            _moduleKey,
            Position.X,
            Position.Y,
            (int)Math.Round(Width),
            (int)Math.Round(Height),
            _linkGroup));
    }
}
