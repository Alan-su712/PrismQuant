using Avalonia;
using Avalonia.Controls;
using Avalonia.Input;
using Avalonia.Layout;
using Avalonia.Media;
using PrismQuantDesktop.Controls;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Views;

public sealed partial class SettingsView
{
    private readonly Grid _saveBar = new() { ColumnDefinitions = new ColumnDefinitions("*,Auto,Auto"),
        ColumnSpacing = UiScale.Inset, IsVisible = false };
    private readonly TextBlock _saveState = new() { FontSize = UiScale.Caption, Classes = { "muted" }, VerticalAlignment = VerticalAlignment.Center, TextTrimming = TextTrimming.CharacterEllipsis };
    private readonly Button _save = new() { Content = "保存此页", Classes = { "primary" } };
    private readonly Button _discard = new() { Content = "撤销更改", Classes = { "ghost" } };
    private readonly Dictionary<string, TextBlock> _dirtyMarks = new();


    private (TextBox, ScrollViewer) BuildSettingsLayout()
    {
        var search = UiFactory.MakeSearch("搜索设置");
        search.PropertyChanged += (_, e) =>
        {
            if (e.Property == TextBox.TextProperty) RebuildCategoryButtons(search.Text ?? "");
        };
        search.KeyDown += (_, e) =>
        {
            if (e.Key == Key.Escape) { search.Text = ""; e.Handled = true; }
            else if (e.Key == Key.Enter && _catBtns.Keys.FirstOrDefault() is { } first)
            {
                e.Handled = true;
                search.Text = "";
                SelectSection(first);
                _catBtns[first].Focus();
            }
        };
        RebuildCategoryButtons("");
        var left = new Grid { RowDefinitions = new RowDefinitions("Auto,*") };
        search.Margin = new Thickness(UiScale.Inset, UiScale.Gap);
        _catStack.Margin = new Thickness(UiScale.Gap, 0);
        var list = new ScrollViewer { Content = _catStack,
            VerticalScrollBarVisibility = Avalonia.Controls.Primitives.ScrollBarVisibility.Auto };
        left.Children.Add(search);
        Grid.SetRow(list, 1);
        left.Children.Add(list);

        var stack = new StackPanel { Margin = UiScale.PanelPadding };
        foreach (var (k, p) in _panes)
        {
            if (k == "manuals") continue;
            p.IsVisible = k == _currentKey;
            stack.Children.Add(p);
        }
        var scroll = new ScrollViewer { Content = stack };
        var right = new Grid { RowDefinitions = new RowDefinitions("Auto,*,Auto") };
        var fade = new LinearGradientBrush
        {
            StartPoint = new RelativePoint(0, 0, RelativeUnit.Relative),
            EndPoint = new RelativePoint(0, 1, RelativeUnit.Relative),
            GradientStops = { new GradientStop(Colors.Transparent, 0), new GradientStop(Colors.Black, 0.45) }
        };
        var glass = new Border { OpacityMask = fade, IsHitTestVisible = false,
            Margin = new Thickness(0, -UiScale.Inset, 0, 0),
            [!Border.BackgroundProperty] = UiFactory.DynRes("SurfacePopupGlassBrush") };
        Grid.SetColumnSpan(glass, 3);
        _saveBar.Children.Add(glass);
        _saveState.Margin = new Thickness(UiScale.Section, UiScale.Inset, 0, UiScale.Inset);
        _discard.Margin = new Thickness(0, UiScale.Inset, 0, UiScale.Inset);
        _save.Margin = new Thickness(0, UiScale.Inset, UiScale.Section, UiScale.Inset);
        _saveBar.Children.Add(_saveState);
        Grid.SetColumn(_discard, 1);
        Grid.SetColumn(_save, 2);
        _saveBar.Children.Add(_discard);
        _saveBar.Children.Add(_save);
        _saveBar.ZIndex = 1;
        Grid.SetRow(_saveBar, 2);
        right.Children.Add(_saveBar);
        _save.Click += async (_, _) => await SaveAllAsync();
        _discard.Click += (_, _) => DiscardSection();
        KeyDown += async (_, e) =>
        {
            if (e.Key != Key.S || e.KeyModifiers != KeyModifiers.Control || !_save.IsVisible || !_save.IsEnabled) return;
            e.Handled = true;
            await SaveAllAsync();
        };
        Grid.SetRow(scroll, 1);
        Grid.SetRow(_manualsPane, 1);
        right.Children.Add(scroll);
        right.Children.Add(_manualsPane);
        var root = new Grid { ColumnDefinitions = new ColumnDefinitions($"{UiScale.SettingsRail},*") };
        root.Children.Add(new Border
        {
            Child = left, BorderThickness = new Thickness(0, 0, 1, 0),
            [!Border.BackgroundProperty] = UiFactory.DynRes("SurfaceSidebarBrush"),
            [!Border.BorderBrushProperty] = UiFactory.DynRes("PaneOutlineBrush"),
        });
        Grid.SetColumn(right, 1);
        root.Children.Add(right);
        Content = root;
        return (search, scroll);
    }

    private void RebuildCategoryButtons(string query)
    {
        _catStack.Children.Clear();
        _catBtns.Clear();
        _catIcons.Clear();
        _dirtyMarks.Clear();
        string q = query.Trim();
        foreach (var cat in _categories)
        {
            var label = LocaleService.Tr(cat.Title);
            if (q.Length != 0 && !$"{label} {cat.Title} {cat.Keywords}".Contains(q, StringComparison.OrdinalIgnoreCase)) continue;
            if (q.Length == 0 && cat.Key is "tradfi-broker" or "strategy" or "engine" or "manuals")
                _catStack.Children.Add(new Border { Height = UiScale.Gap });
            var icon = UiFactory.MakeIcon(cat.IconKey, UiScale.ItemIcon);
            var row = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*,Auto"), ColumnSpacing = UiScale.Gap };
            row.Children.Add(icon);
            var title = new TextBlock { Text = label,
                FontSize = UiScale.Label, VerticalAlignment = VerticalAlignment.Center };
            Grid.SetColumn(title, 1);
            row.Children.Add(title);
            var mark = new TextBlock { Text = "•", IsVisible = false, [!TextBlock.ForegroundProperty] = UiFactory.DynRes("AccentBlueTextBrush") };
            _dirtyMarks[cat.Key] = mark;
            Grid.SetColumn(mark, 2);
            row.Children.Add(mark);
            var button = new Button { Content = row, Classes = { cat.Key == _currentKey ? "set-nav-active" : "set-nav" },
                MinHeight = UiScale.Control, Padding = UiScale.ButtonPadding, HorizontalContentAlignment = HorizontalAlignment.Stretch };
            button.Bind(Avalonia.Automation.AutomationProperties.NameProperty, title.GetObservable(TextBlock.TextProperty));
            button.Click += (_, _) => SelectSection(cat.Key, animateIcon: true);
            _catBtns[cat.Key] = button;
            _catIcons[cat.Key] = icon;
            _catStack.Children.Add(button);
        }
        if (_catBtns.Count == 0)
            _catStack.Children.Add(new TextBlock { Text = LocaleService.T("没有匹配项", "No results"), Classes = { "muted" }, Margin = new Thickness(UiScale.Inset) });
        UpdateSaveBar();
    }

    private void DiscardSection()
    {
        if (!_loadedOnce || _saving || !Current) return;
        _applying = _syncingLangCombo = true;
        try
        {
            foreach (var f in _fields.Where(f => f.Section == _currentKey)) f.Load(_lastSettingsSnapshot);
            if (_currentKey == "developer") _rawJsonBox.Text = _rawInitial;
            if (_currentKey == "llm") ApplyLlmProviderDefaults(UiFactory.GetComboTag(_llmProvCombo), false);
            if (_currentKey == "general")
            {
                if (UiFactory.GetComboTag(_langCombo) is { Length: > 0 } lang) LocaleService.SetLanguage(lang, persist: true);
                if (UiFactory.GetComboTag(_uiModeCombo) is { Length: > 0 } mode) _host.ApplyUiModeAction(mode);
            }
        }
        finally { _applying = _syncingLangCombo = false; }
        UpdateSaveBar();
        if (_currentKey == "about") _ = LoadUpdateStatusAsync();
    }

    private string? UpdateInputError()
    {
        foreach (var f in _fields.Where(f => f.Section == "about" && f.Dirty))
        {
            if (f.Key == "github_update_poll_minutes" && (!int.TryParse(f.Raw, out var value) || value is < 5 or > 1440))
                return "检查间隔请填 5 至 1440 的整数";
            if (f.Key == "github_update_repo" && f.Raw.Length != 0 &&
                !System.Text.RegularExpressions.Regex.IsMatch(f.Raw, @"^[a-zA-Z0-9_.-]{1,64}/[a-zA-Z0-9_.-]{1,100}$"))
                return "仓库请填 所有者/仓库名，或留空自动识别";
            if (f.Key == "github_update_branch" && !System.Text.RegularExpressions.Regex.IsMatch(f.Raw, @"^[a-zA-Z0-9_./-]{1,64}$"))
                return "请核对分支名称，长度为 1 至 64 个字符";
        }
        return null;
    }

    private void UpdateSaveBar()
    {
        var edits = _loadedOnce ? _fields.Where(f => f.Dirty).ToArray() : [];
        foreach (var (name, mark) in _dirtyMarks) mark.IsVisible = edits.Any(f => f.Section == name) || name == "developer" && RawDraft;
        int count = edits.Count(f => f.Section == _currentKey) + (_currentKey == "developer" && RawDraft ? 1 : 0);
        _save.IsVisible = count > 0 && _fields.Any(f => f.Section == _currentKey);
        _manualTools.IsVisible = _currentKey == "manuals";
        _saveState.IsVisible = !_manualTools.IsVisible;
        string? error = _currentKey == "about" && count > 0 ? UpdateInputError() : null;
        if (_currentKey == "about" && _loadedOnce && (!Paper(Config) || _host.PrivacyMasked))
            error = "请解除隐匿并确认处于模拟模式后再保存";
        _save.IsEnabled = count > 0 && !_saving && error == null;
        _discard.IsVisible = count > 0;
        _discard.IsEnabled = !_saving;
        _saveBar.IsVisible = !_manualTools.IsVisible && (count > 0 || _saving || error != null || !_loadedOnce || edits.Length > 0 || RawDraft);
        _saveState.Text = _saving ? "正在核对…" : error != null ? error : count > 0 ? $"本页 {count} 项未保存" :
            !_loadedOnce ? "未同步设置" : "其他分区有未保存的更改";
    }

    private static string VenueName(string venue) => venue switch
    {
        "schwab" => "嘉信理财", "ibkr" => "盈透证券", "moomoo" or "futu" => "富途",
        "alpaca" => "Alpaca", "tradier" => "Tradier", "binance" => "币安", "bybit" => "Bybit",
        "okx" => "OKX", "bitget" => "Bitget", "gateio" => "Gate.io", "kucoin" => "KuCoin",
        "hyperliquid" => "Hyperliquid", "polymarket" => "Polymarket", "binance_prediction" => "币安预测",
        _ => "未知渠道",
    };
}
