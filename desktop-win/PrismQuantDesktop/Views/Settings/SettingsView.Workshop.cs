using System.IO;
using System.Text.Json;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Input;
using Avalonia.Layout;
using Avalonia.Media;
using Avalonia.Platform.Storage;
using PrismQuantDesktop.Dialogs;
using PrismQuantDesktop.Services;
using static PrismQuantDesktop.Services.DesktopWorkshop;
using static PrismQuantDesktop.Services.LocaleService;

namespace PrismQuantDesktop.Views;

public sealed partial class SettingsView
{
    private readonly StackPanel _workshop = new() { Spacing = UiScale.Section, MaxWidth = UiScale.Wide };
    private StackPanel _mods = new();
    private readonly TextBlock _modNotice = new() { TextWrapping = TextWrapping.Wrap, Margin = UiScale.FieldPadding };
    private bool WorkshopCurrent => Current && _currentKey == "workshop" && !_host.PrivacyMasked && _workshop.IsEffectivelyVisible;

    private static Border WorkshopBanner()
    {
        var art = new Grid { Background = new SolidColorBrush(Color.Parse(WorkstationTheme.Subtle.Night)), IsHitTestVisible = false };
        // 用等距投影的棱柱排列出上升的行情阶梯。
        var plane = new Canvas { Width = 900, Height = UiScale.BrandIcon };
        var blue = Color.Parse(WorkstationTheme.Accent.Night);
        var deep = Color.Parse(WorkstationTheme.Accent.Day);
        void Facet(string shape, double x, double y, Color color, double opacity)
        {
            var face = new Avalonia.Controls.Shapes.Path
                { Data = StreamGeometry.Parse(shape), Fill = new SolidColorBrush(color), Opacity = opacity };
            Canvas.SetLeft(face, x);
            Canvas.SetTop(face, y);
            plane.Children.Add(face);
        }
        for (int i = 0; i < 12; i++)
        {
            double x = i * UiScale.TitleBar, y = 68 - (i * 17 % 7) * 9;
            double light = 1 - i / 12d;
            Facet("M0 12L24 0 48 12 24 24Z", x, y, blue, light);
            Facet("M0 12L24 24V128H0Z", x, y, deep, light * .85);
            Facet("M24 24L48 12V128H24Z", x, y, blue, light * .32);
            Facet("M0 12L24 0 48 12 24 2Z", x, y, Colors.White, light * .7);
        }
        art.Children.Add(new Viewbox { Child = plane, Stretch = Stretch.Fill });
        var title = new StackPanel { Spacing = UiScale.Unit, HorizontalAlignment = HorizontalAlignment.Right,
            VerticalAlignment = VerticalAlignment.Center, Margin = new Thickness(UiScale.Group, UiScale.Inset) };
        title.Children.Add(new TextBlock { Text = "PrismQuant Workshop", Tag = "keep_locale",
            Foreground = Brushes.White, FontSize = UiScale.Value, FontWeight = FontWeight.SemiBold });
        title.Children.Add(new TextBlock { Text = "API 1.0", Foreground = Brushes.White,
            FontSize = UiScale.Body, HorizontalAlignment = HorizontalAlignment.Right });
        art.Children.Add(title);
        return new Border { Child = art, Height = UiScale.BrandIcon, ClipToBounds = true, CornerRadius = UiScale.Medium };
    }

    private void ShowWorkshop()
    {
        _workshop.Children.Clear();
        _mods = new StackPanel();
        Notice("");
        if (!Current || _host.PrivacyMasked)
        {
            _workshop.Children.Add(new TextBlock { Text = T("请解除隐匿后使用 Workshop", "Unmask to open Workshop") });
            return;
        }
        static TextBlock Section(string title) => new() { Text = title, Classes = { "muted" },
            FontSize = UiScale.Body, Margin = UiScale.FieldPadding };
        _workshop.Children.Add(WorkshopBanner());
        _workshop.Children.Add(AboutGroup(AboutRow(T("从本机安装", "Install from file"), ChooseMod, "IconWorkshop",
            T("只读行情模组  ·  .pqmod.json", "Read-only indicators  ·  .pqmod.json"))));
        _workshop.Children.Add(_modNotice);
        _workshop.Children.Add(Section(T("模组管理", "Manage mods")));
        _workshop.Children.Add(AboutGroup(_mods));
        _workshop.Children.Add(Section(T("制作模组", "Create a mod")));
        _workshop.Children.Add(AboutGroup(
            AboutRow(T("第三方模组接口规范", "Workshop API specification"), () =>
            {
                using var reader = new StreamReader(Open(Guide));
                _host.ShowCode(T("Workshop 接口规范", "Workshop API v1"), reader.ReadToEnd());
            }, "IconBook"),
            AboutRow(T("导出开发包", "Export developer kit"), () =>
            {
                try { Notice(T("开发包已保存至 ", "Saved to ") + Export()); }
                catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
                { Notice(T("无法写入导出目录。", "Cannot write to the export folder.")); }
            }, "IconCode", T("接口规范与示例清单", "Specification and example manifest"))));
        RenderMods();
    }

    private void Notice(string message)
    {
        _modNotice.Text = message;
        _modNotice.IsVisible = message.Length > 0;
        if (_modNotice.IsVisible) _modNotice.BringIntoView();
    }

    private async void ChooseMod()
    {
        if (!WorkshopCurrent || TopLevel.GetTopLevel(this) is not { } top) return;
        try
        {
            var files = await top.StorageProvider.OpenFilePickerAsync(new FilePickerOpenOptions
            {
                Title = T("选择行情模组", "Select an indicator mod"), AllowMultiple = false,
                FileTypeFilter = [new FilePickerFileType("PrismQuant") { Patterns = ["*.pqmod.json"] }]
            });
            if (files.Count != 1 || !WorkshopCurrent) return;
            using var file = files[0];
            await InstallFileAsync(file.TryGetLocalPath());
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException or ArgumentException)
        { if (WorkshopCurrent) Notice(T("无法读取所选文件。", "Cannot read this file.")); }
    }

    private async Task InstallFileAsync(string? path)
    {
        if (!WorkshopCurrent) return;
        if (path == null || !path.EndsWith(".pqmod.json", StringComparison.OrdinalIgnoreCase) ||
            !Path.IsPathFullyQualified(path) || path.StartsWith(@"\\") ||
            new DriveInfo(path).DriveType is not (DriveType.Fixed or DriveType.Removable) ||
            File.GetAttributes(path).HasFlag(FileAttributes.ReparsePoint))
        {
            Notice(T("请选择本机的 .pqmod.json 文件。", "Choose a local .pqmod.json file."));
            return;
        }
        await using var stream = File.OpenRead(path);
        await InstallModAsync(stream);
    }

    private async Task InstallModAsync(Stream stream)
    {
        if (!WorkshopCurrent) return;
        var currentList = _mods;
        Manifest mod;
        try { mod = await ReadAsync(stream); }
        catch (Exception ex) when (ex is JsonException or InvalidDataException)
        {
            if (WorkshopCurrent) Notice(T("清单未通过校验。请核对接口版本、字段、只读权限和 16 KiB 大小限制。",
                "Invalid manifest. Check version, fields, read-only access and the 16 KiB limit."));
            return;
        }
        if (!WorkshopCurrent || currentList != _mods || !await PrismDialog.ShowConfirmAsync(T("安装行情模组", "Install indicator"),
            $"{mod.Name}  ·  {mod.Version}\n{mod.Id}  ·  {mod.Author}\n{mod.Description}\n\n" +
            T("作者信息未经核实。仅在本机计算，安装后默认停用。", "Author is self-declared. Local calculations only. No scripts. Disabled on install."),
            PrismDialogTone.Info, T("安装", "Install")) || currentList != _mods) return;
        RenderMods(list => list.Insert(0, new(mod, false)));
    }

    private void RenderMods(Action<List<Entry>>? update = null)
    {
        if (update != null && !WorkshopCurrent) return;
        List<Entry> list;
        try
        {
            list = Load();
            if (update != null)
            {
                update(list);
                if (list.DistinctBy(e => e.Mod.Id).Count() != list.Count)
                {
                    Notice(T("同一标识已安装。更换版本前请先卸载原模组。", "Already installed. Uninstall the previous version first."));
                    return;
                }
                Save(list);
            }
        }
        catch (Exception ex) when (ex is InvalidDataException or JsonException or IOException or UnauthorizedAccessException)
        {
            Notice(T("模组目录不可用或已满，未覆盖原文件。", "Catalog unavailable or full. Original file preserved."));
            return;
        }
        Notice("");
        _mods.Children.Clear();
        foreach (var entry in list) _mods.Children.Add(ModRow(entry));
        if (list.All(e => e.Mod.Id != "example.trend"))
            _mods.Children.Add(AboutRow(T("安装示例模组", "Install sample mod"), async () =>
            {
                using var stream = Open(Sample);
                await InstallModAsync(stream);
            }, "IconSpark", T("趋势观察  ·  均价、涨跌幅与距最高收盘价", "Trend  ·  Mean, change and distance from high")));
    }

    private Control ModRow(Entry entry)
    {
        var mod = entry.Mod;
        var row = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto,Auto,Auto"),
            ColumnSpacing = UiScale.Gap, Margin = UiScale.TabPadding };
        var group = new StackPanel();
        var state = entry.Enabled ? T("已启用", "Enabled") : T("已停用", "Disabled");
        var label = new StackPanel { Spacing = UiScale.Fine };
        label.Children.Add(new TextBlock { Text = $"{mod.Name}  ·  {mod.Version}  ·  {state}",
            FontSize = UiScale.Label, TextWrapping = TextWrapping.Wrap, Tag = "keep_locale" });
        label.Children.Add(new TextBlock { Text = $"{mod.Id}  ·  {mod.Author}", Classes = { "muted" },
            FontSize = UiScale.Caption, TextWrapping = TextWrapping.Wrap, Tag = "keep_locale" });
        row.Children.Add(label);
        var use = new Button { Content = T("使用", "Use"), Classes = { "primary" }, IsVisible = entry.Enabled };
        var toggle = new Button { Content = entry.Enabled ? T("停用", "Disable") : T("启用", "Enable"),
            Classes = { entry.Enabled ? "ghost" : "primary" } };
        var remove = new Button { Content = T("卸载", "Uninstall"), Classes = { "ghost" } };
        foreach (var button in new[] { use, toggle, remove })
        {
            button.VerticalAlignment = VerticalAlignment.Center;
            Grid.SetColumn(button, row.Children.Count);
            row.Children.Add(button);
        }
        group.Children.Add(row);
        use.Click += (_, _) =>
        {
            if (!WorkshopCurrent || !entry.Enabled || !use.IsEffectivelyVisible || TopLevel.GetTopLevel(use) == null) return;
            if (group.Children.Count > 1)
            {
                group.Children.RemoveAt(1);
                use.Content = T("使用", "Use");
                return;
            }
            use.Content = T("收起", "Collapse");
            var tools = ModTools(mod);
            group.Children.Add(tools);
            MotionEngine.PlayFlyoutIn(tools);
        };
        void Change(bool delete)
        {
            if (!row.IsEffectivelyVisible || TopLevel.GetTopLevel(row) == null) return;
            RenderMods(list =>
            {
                int index = list.FindIndex(e => e.Mod.Id == mod.Id && e.Mod.Version == mod.Version);
                if (index < 0) throw new InvalidDataException();
                if (delete) list.RemoveAt(index);
                else list[index] = list[index] with { Enabled = !entry.Enabled };
            });
        }
        toggle.Click += (_, _) => Change(false);
        remove.Click += async (_, _) =>
        {
            if (WorkshopCurrent && await PrismDialog.ShowConfirmAsync(T("卸载模组", "Uninstall mod"),
                $"{mod.Name}  ·  {mod.Id}\n\n" + T("将移除本机安装副本和启用状态。原始文件保留。", "Removes the installed copy and its state. Your source file is retained."),
                PrismDialogTone.Warning, T("确认卸载", "Uninstall"))) Change(true);
        };
        return group;
    }

    private StackPanel ModTools(Manifest mod)
    {
        var panel = new StackPanel { Spacing = UiScale.Inset, Margin = UiScale.TabPadding };
        panel.Children.Add(new TextBlock { Text = mod.Description, TextWrapping = TextWrapping.Wrap, Tag = "keep_locale" });
        var bar = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*,Auto,Auto,Auto"), ColumnSpacing = UiScale.Gap };
        var market = UiFactory.MakeCombo([(T("美股", "US stocks"), "tradfi"), (T("加密", "Crypto"), "crypto")], UiScale.BrandIcon);
        var symbol = UiFactory.MakeInput(T("标的代码", "Symbol"), mono: true);
        symbol.MaxLength = 32;
        var period = UiFactory.MakeCombo([("1d", "1d"), ("1h", "1h"), ("15m", "15m")], UiScale.BrandIcon);
        var read = new Button { Content = T("读取缓存", "Read cache"), Classes = { "primary" } };
        var demo = new Button { Content = T("示例试算", "Use example"), Classes = { "ghost" } };
        foreach (var (control, name) in new (Control, string)[] { (market, "市场"), (symbol, "标的代码"),
            (period, "周期"), (read, "读取缓存"), (demo, "示例试算") })
        {
            Avalonia.Automation.AutomationProperties.SetName(control, Tr(name));
            Grid.SetColumn(control, bar.Children.Count);
            bar.Children.Add(control);
        }
        panel.Children.Add(bar);
        var results = new StackPanel { Spacing = UiScale.Gap };
        panel.Children.Add(results);
        void Display(string source, double[] prices)
        {
            results.Children.Clear();
            results.Children.Add(new TextBlock { Text = source, Classes = { "muted" }, TextWrapping = TextWrapping.Wrap });
            var values = new WrapPanel();
            foreach (var metric in mod.Metrics)
                values.Children.Add(new TextBlock { Text = Calculate(metric, prices), Margin = new Thickness(0, 0, UiScale.Group, UiScale.Unit),
                    FontSize = UiScale.Heading, FontWeight = FontWeight.SemiBold });
            results.Children.Add(values);
        }
        int revision = 0;
        void Reset() { revision++; results.Children.Clear(); }
        symbol.TextChanged += (_, _) => Reset();
        market.SelectionChanged += (_, _) => Reset();
        period.SelectionChanged += (_, _) => Reset();
        demo.Click += (_, _) =>
        {
            if (!WorkshopCurrent || !panel.IsEffectivelyVisible) return;
            Reset();
            Display(T("示例收盘价", "Sample closes") + "  ·  100  102  105  108  104", [100, 102, 105, 108, 104]);
        };
        read.Click += async (_, _) =>
        {
            if (!WorkshopCurrent || !panel.IsEffectivelyVisible) return;
            Reset();
            int request = revision;
            var channel = _host.Channel(UiFactory.GetComboTag(market));
            string code = symbol.Text?.Trim().ToUpperInvariant() ?? "", interval = UiFactory.GetComboTag(period);
            bool Fresh() => WorkshopCurrent && request == revision && panel.IsEffectivelyVisible && TopLevel.GetTopLevel(panel) != null;
            try
            {
                var (source, prices) = await Task.Run(() => History(channel, code, interval));
                if (Fresh()) Display(source, prices);
            }
            catch (InvalidDataException)
            {
                if (Fresh()) results.Children.Add(new TextBlock { Text = T("未找到匹配的缓存，请先在图表中查看该标的和周期。",
                    "No matching cache. View this symbol and interval on the chart first."), TextWrapping = TextWrapping.Wrap });
            }
        };
        panel.Loaded += (_, _) => symbol.Focus(NavigationMethod.Tab);
        return panel;
    }
}
