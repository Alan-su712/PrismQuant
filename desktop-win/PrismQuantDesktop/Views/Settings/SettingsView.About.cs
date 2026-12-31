using System.Diagnostics;
using System.Reflection;
using System.Runtime.InteropServices;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Input;
using Avalonia.Layout;
using Avalonia.Media;
using Avalonia.Threading;
using PrismQuantDesktop.Dialogs;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Views;

public sealed partial class SettingsView
{
    private const string ProjectUrl = "https://github.com/Alan-su712/PrismQuant";

    private static string BuildDate()
    {
        var utc = typeof(SettingsView).Assembly.GetCustomAttributes<AssemblyMetadataAttribute>()
            .FirstOrDefault(a => a.Key == "BuildUtc")?.Value;
        return DateTimeOffset.TryParse(utc, out var built)
            ? $"构建日期  UTC+8  {built.ToOffset(TimeSpan.FromHours(8)):yyyy-MM-dd HH:mm:ss}" : "构建日期未记录";
    }

    private static Border AboutBanner()
    {
        using var stream = Avalonia.Platform.AssetLoader.Open(new Uri("avares://PrismQuant/Assets/about.png"));
        var art = new Grid();
        art.Children.Add(new Image { Source = Avalonia.Media.Imaging.Bitmap.DecodeToWidth(stream, UiScale.Compact), Stretch = Stretch.Fill });
        var name = new StackPanel { Margin = UiScale.FieldPadding, Spacing = UiScale.Fine, VerticalAlignment = VerticalAlignment.Center };
        name.Children.Add(new TextBlock { Text = "PrismQuant", FontSize = UiScale.Heading, Foreground = Brushes.White });
        name.Children.Add(new TextBlock { Text = "for Windows", Tag = "keep_locale", FontSize = UiScale.Micro, Foreground = Brushes.White, Opacity = 0.84 });
        art.Children.Add(name);
        return new Border { Child = art, Width = UiScale.BrandIcon + UiScale.Large * 2, Height = UiScale.Large * 2,
            ClipToBounds = true, CornerRadius = UiScale.Medium, VerticalAlignment = VerticalAlignment.Center };
    }

    private static Border AboutGroup(params Control[] rows)
    {
        var stack = new StackPanel();
        foreach (var row in rows) stack.Children.Add(row);
        return new Border { Classes = { "settings-group" }, Padding = default, ClipToBounds = true, Child = stack };
    }

    private static Button AboutRow(string title, Action open, string? icon = null, string? detail = null, bool external = false,
        RotateTransform? disclosure = null)
    {
        var grid = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*,Auto") };
        if (icon != null)
        {
            var glyph = UiFactory.MakeIcon(icon, UiScale.Value);
            glyph.Margin = new Thickness(0, 0, UiScale.Inset, 0);
            grid.Children.Add(glyph);
        }
        var labels = new StackPanel { VerticalAlignment = VerticalAlignment.Center, Spacing = UiScale.Fine };
        labels.Children.Add(new TextBlock { Text = title, FontSize = UiScale.Label, TextWrapping = TextWrapping.Wrap });
        if (detail != null) labels.Children.Add(new TextBlock { Text = detail, FontSize = UiScale.Caption, Classes = { "muted" }, TextWrapping = TextWrapping.Wrap });
        Grid.SetColumn(labels, 1);
        grid.Children.Add(labels);
        var next = UiFactory.MakeIcon(external ? "IconExternal" : "IconChevronRight", UiScale.Label);
        if (disclosure != null) next.RenderTransform = disclosure;
        Grid.SetColumn(next, 2);
        grid.Children.Add(next);
        var button = new Button { Classes = { "salt-row" }, Content = grid, MinHeight = UiScale.Field,
            Margin = default, Padding = UiScale.TabPadding };
        button.Click += (_, _) => open();
        return button;
    }

    private Button AboutLink(string title, string url, string? icon = null, string? detail = null) =>
        AboutLink(title, () => url, icon, detail);

    private Button AboutLink(string title, Func<string> address, string? icon, string? detail = null)
    {
        var button = AboutRow(title, () =>
        {
            OpenUrl(address());
        }, icon, detail, external: true);
        var copy = new MenuItem { Header = "复制链接" };
        copy.Click += async (_, _) =>
        {
            try
            {
                if (TopLevel.GetTopLevel(this)?.Clipboard is not { } clipboard) return;
                await clipboard.SetTextAsync(address());
                _host.Notify("已复制链接");
            }
            catch (Exception) { _host.Notify("暂时无法访问剪贴板", true); }
        };
        button.ContextMenu = new ContextMenu { Items = { copy } };
        return button;
    }

    private readonly StackPanel _aboutHome = new() { Spacing = UiScale.Section, MaxWidth = UiScale.Wide };

    private Control BuildAboutPane()
    {
        var pane = _aboutHome;
        var identity = new StackPanel { VerticalAlignment = VerticalAlignment.Center, Spacing = UiScale.Unit };
        identity.Children.Add(new TextBlock { Text = UiFactory.ProductLine, FontWeight = FontWeight.SemiBold,
            FontSize = UiScale.Heading, TextWrapping = TextWrapping.Wrap });
        identity.Children.Add(new TextBlock { Text = BuildDate(), Classes = { "muted" }, TextWrapping = TextWrapping.Wrap });
        _updateStatusTxt.FontSize = UiScale.Caption;
        identity.Children.Add(_updateStatusTxt);
        var check = new Button { Content = "检查更新", Classes = { "primary" }, VerticalAlignment = VerticalAlignment.Center };
        check.Click += async (_, _) =>
        {
            check.IsEnabled = false;
            try { await CheckUpdateAsync(); }
            finally { check.IsEnabled = true; }
        };
        var head = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*,Auto"), ColumnSpacing = UiScale.Inset };
        Grid.SetColumn(identity, 1);
        Grid.SetColumn(check, 2);
        head.Children.Add(AboutBanner());
        head.Children.Add(identity);
        head.Children.Add(check);
        pane.Children.Add(head);

        var source = new StackPanel { Spacing = UiScale.Gap };
        source.Children.Add(TwoCol(
            UiFactory.FieldGroup("仓库（所有者/仓库名）", _ghRepoBox, 0),
            UiFactory.FieldGroup("访问令牌（可选）", _ghTokenBox, 0)));
        source.Children.Add(ThreeCol(
            UiFactory.FieldGroup("检查内容", _ghChannel, 0),
            UiFactory.FieldGroup("源码分支", _ghBranchBox, 0),
            UiFactory.FieldGroup("检查间隔（分钟）", _ghPollMinBox, 0)));
        var toggles = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Section };
        toggles.Children.Add(_ghUpdEnabledChk);
        toggles.Children.Add(_ghUpdNotifyChk);
        source.Children.Add(UiFactory.SettingsCard("IconBell", "更新通知", "检查间隔为 5 至 1440 分钟", toggles));
        var pull = new Button { Content = "更新节点源码", Classes = { "ghost" } };
        pull.Click += async (_, _) => await ApplyUpdateAsync();
        source.Children.Add(UiFactory.SettingsCard("IconCloud", "节点源码", "仅更新节点，桌面应用需单独更新。检查使用已保存的来源，令牌单独保存。", pull));
        source.IsVisible = false;
        source.Margin = UiScale.FieldPadding;
        source.SizeChanged += (_, e) =>
        {
            if (source.IsEffectivelyVisible && e.NewSize.Height > e.PreviousSize.Height)
                Dispatcher.UIThread.Post(() => source.BringIntoView(), DispatcherPriority.Loaded);
        };
        var arrow = new RotateTransform();
        var update = AboutRow("更新来源与通知", () =>
        {
            source.IsVisible = !source.IsVisible;
            arrow.Angle = source.IsVisible ? 90 : 0;
            if (!source.IsVisible) return;
            MotionEngine.PlayFlyoutIn(source);
        }, disclosure: arrow);
        _moreButton = AboutRow("更多", ShowMore);
        pane.Children.Add(AboutGroup(
            AboutRow("制作人员", ShowCredits),
            AboutRow("更新日志", OpenChangelog),
            AboutRow("使用开源项目", ShowDependencies),
            AboutRow("项目致谢", ShowThanks),
            _moreButton,
            AboutRow("环境检测", ShowEnvironment),
            update, source));
        pane.Children.Add(AboutGroup(
            AboutLink("项目源码", ProjectUrl, "IconCode", "Alan-su712/PrismQuant"),
            AboutLink("问题反馈", ProjectUrl + "/issues/new", "IconInfo"),
            AboutLink("网页版看板", () => new Uri(BackendEndpointService.CurrentUri, "/index.html").AbsoluteUri, "IconGlobe")));
        var footer = new StackPanel { Margin = UiScale.FieldPadding };
        var salt = new Button { Classes = { "ghost" }, Padding = default, MinHeight = 0,
            HorizontalAlignment = HorizontalAlignment.Left, Content = new TextBlock { Text = "Powered by SaltUI",
                Tag = "keep_locale", Classes = { "muted" }, FontSize = UiScale.Caption } };
        salt.Click += (_, _) => OpenUrl("https://github.com/Moriafly/SaltUI");
        footer.Children.Add(salt);
        footer.Children.Add(new TextBlock { Text = $"© {DateTime.Now.Year} PRISM Studio 版权所有", Classes = { "muted" },
            FontSize = UiScale.Caption });
        pane.Children.Add(footer);
        return new Border { Child = pane };
    }

    private Button _moreButton = null!;
    private Func<(string, string)> _deviceInfo = () =>
    {
        static string Read(string key)
        {
            try
            {
                if (Microsoft.Win32.Registry.GetValue(@"HKEY_LOCAL_MACHINE\HARDWARE\DESCRIPTION\System\BIOS", key, null)
                    is string value && !string.IsNullOrWhiteSpace(value)) return value.Trim();
            }
            catch (Exception e) when (e is UnauthorizedAccessException or System.IO.IOException or System.Security.SecurityException) { }
            return LocaleService.T("未知", "Unknown");
        }
        return (Read("SystemManufacturer"), Read("SystemProductName"));
    };

    private void ShowMore()
    {
        if (_host.PrivacyMasked || _currentKey != "about") return;
        var page = (Border)_panes["about"];
        var offset = _rightScroll.Offset;
        var body = new StackPanel { Spacing = UiScale.Section, MaxWidth = UiScale.Wide };
        var back = new Button { Name = "BackToAbout", Content = "←", Classes = { "ghost" }, FontSize = UiScale.Title };
        Avalonia.Automation.AutomationProperties.SetName(back, LocaleService.T("返回关于", "Back to About"));
        void Return()
        {
            page.Child = _aboutHome;
            _rightScroll.Offset = offset;
            _moreButton.Focus();
        }
        back.Click += (_, _) => Return();
        body.KeyDown += (_, e) =>
        {
            if (e.Key == Key.Escape) { e.Handled = true; Return(); }
        };
        body.Children.Add(new StackPanel { Orientation = Orientation.Horizontal, Children = {
            back, new TextBlock { Text = "更多", FontSize = UiScale.Title, VerticalAlignment = VerticalAlignment.Center } } });
        var versions = new StackPanel { Margin = UiScale.TabPadding, Spacing = UiScale.Unit };
        foreach (var (label, value) in new[] {
            ("PrismQuant", UiFactory.ProductLine),
            (LocaleService.T("运行环境", "Runtime"), $"{RuntimeInformation.FrameworkDescription} · {RuntimeInformation.ProcessArchitecture}"),
            ("Avalonia", typeof(Control).Assembly.GetName().Version!.ToString()),
            ("SkiaSharp", typeof(SkiaSharp.SKCanvas).Assembly.GetName().Version!.ToString()),
            ("SaltUI", "3.1.0"), ("Compose Desktop", "1.13.0") })
        {
            var row = new Grid { ColumnDefinitions = new ColumnDefinitions($"{UiScale.BrandIcon + UiScale.Large * 2},*") };
            row.Children.Add(new TextBlock { Text = label, Tag = "keep_locale", Classes = { "muted" }, FontSize = UiScale.Label, TextWrapping = TextWrapping.Wrap });
            var text = new TextBlock { Text = value, Tag = "keep_locale", FontSize = UiScale.Label, TextWrapping = TextWrapping.Wrap };
            Grid.SetColumn(text, 1);
            row.Children.Add(text);
            versions.Children.Add(row);
        }
        body.Children.Add(AboutGroup(versions));
        void Pair(string title, string left, string first, string right, string second)
        {
            body.Children.Add(new TextBlock { Text = title, Margin = new Thickness(UiScale.Section, UiScale.Inset, 0, 0) });
            var pair = new Grid { ColumnDefinitions = new ColumnDefinitions("*,*"), Margin = UiScale.TabPadding, ColumnSpacing = UiScale.Group };
            foreach (var (label, value) in new[] { (left, first), (right, second) })
            {
                var col = new StackPanel();
                col.Children.Add(new TextBlock { Text = label, FontSize = UiScale.Caption, Classes = { "muted" } });
                col.Children.Add(new TextBlock { Text = value, FontSize = UiScale.Label, TextWrapping = TextWrapping.Wrap, Tag = "keep_locale" });
                Grid.SetColumn(col, pair.Children.Count);
                pair.Children.Add(col);
            }
            body.Children.Add(AboutGroup(pair));
        }
        var os = Environment.OSVersion.Version;
        Pair(LocaleService.T("系统", "System"), LocaleService.T("操作系统", "Operating system"),
            $"Windows {(OperatingSystem.IsWindowsVersionAtLeast(10, 0, 22000) ? 11 : os.Major)} · {RuntimeInformation.OSArchitecture}",
            LocaleService.T("系统版本", "System build"), os.ToString(3));
        var (maker, model) = _deviceInfo();
        Pair(LocaleService.T("设备", "Device"), LocaleService.T("制造商", "Manufacturer"), maker, LocaleService.T("产品型号", "Product model"), model);
        body.Children.Add(AboutGroup(AboutRow(LocaleService.T("打开应用数据目录", "Open app data folder"), () =>
        {
            if (_host.PrivacyMasked || page.Child != body) return;
            try { Process.Start(new ProcessStartInfo(DesktopPaths.DataRoot) { UseShellExecute = true }); }
            catch (System.ComponentModel.Win32Exception) { _host.Notify("无法打开应用数据目录", true); }
        }, "IconExternal"), AboutRow(LocaleService.T("重新打开引导", "Preview setup"),
            () => (TopLevel.GetTopLevel(this) as MainWindow)?.ShowSetupPreview(), "IconBook")));
        page.Child = body;
        LocaleService.ApplyToTree(body);
        _rightScroll.ScrollToHome();
        back.Focus();
    }

    private async void ShowThanks()
    {
        var thanks = AboutGroup(
            AboutLink("Moriafly · SaltUI", "https://github.com/Moriafly/SaltUI", "IconTheme", "界面设计与导航组件"),
            AboutLink("JetBrains · Compose Multiplatform", "https://github.com/JetBrains/compose-multiplatform", "IconCode"),
            AboutLink("Avalonia", "https://github.com/AvaloniaUI/Avalonia", "IconCode", "桌面界面"),
            AboutLink("全部贡献者", ProjectUrl + "/graphs/contributors", "IconUser"));
        await ShowAboutSheet("项目致谢", new ScrollViewer { Content = thanks });
    }

    private async void ShowCredits()
    {
        var team = new StackPanel { Spacing = UiScale.Section };
        using var image = Avalonia.Platform.AssetLoader.Open(new Uri("avares://PrismQuant/Assets/Venues/prism-studio.png"));
        using var studio = new Avalonia.Media.Imaging.Bitmap(image);
        team.Children.Add(new Avalonia.Controls.Shapes.Ellipse { Width = UiScale.Rail, Height = UiScale.Rail,
            HorizontalAlignment = HorizontalAlignment.Center, Fill = new ImageBrush(studio) { Stretch = Stretch.UniformToFill } });
        team.Children.Add(new TextBlock { Text = "PRISM Studio", HorizontalAlignment = HorizontalAlignment.Center,
            FontSize = UiScale.Value, FontWeight = FontWeight.SemiBold });
        team.Children.Add(AboutGroup(
            AboutLink("github.com/prismquant-studio", "https://github.com/prismquant-studio", "IconCode", "PRISM Studio"),
            AboutLink("Alan Su", "https://github.com/Alan-su712", "IconUser", "项目作者  ·  @Alan-su712"),
            AboutLink("全部贡献者", ProjectUrl + "/graphs/contributors", "IconCode")));
        await ShowAboutSheet("制作人员", new ScrollViewer { Content = team });
    }

    private async void ShowDependencies()
    {
        var projects = new StackPanel { Spacing = UiScale.Inset };
        projects.Children.Add(AboutGroup(
            AboutLink("SaltUI", "https://github.com/Moriafly/SaltUI", detail: "界面设计与导航组件"),
            AboutLink("Avalonia", "https://github.com/AvaloniaUI/Avalonia", detail: "桌面界面"),
            AboutLink("FluentAvalonia", "https://github.com/amwx/FluentAvalonia", detail: "界面控件"),
            AboutLink("SkiaSharp", "https://github.com/mono/SkiaSharp", detail: "图表与矢量绘制"),
            AboutLink("Python", "https://www.python.org/", detail: "研究引擎"),
            AboutLink("DuckDB", "https://duckdb.org/", detail: "分析数据库")));
        projects.Children.Add(new TextBlock { Text = "字体致谢    MiSans", Classes = { "muted" }, Margin = UiScale.FieldPadding });
        await ShowAboutSheet("使用开源项目", new ScrollViewer { Content = projects });
    }

    private async void ShowEnvironment()
    {
        var owner = _host.OwnerWindow;
        var content = new StackPanel { Spacing = UiScale.Inset };
        static Grid Fact(string name, string value)
        {
            var row = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*"), ColumnSpacing = UiScale.Section,
                Margin = UiScale.TabPadding };
            row.Children.Add(new TextBlock { Text = name, Classes = { "muted" } });
            var text = new TextBlock { Text = value, TextWrapping = TextWrapping.Wrap, TextAlignment = TextAlignment.Right };
            Grid.SetColumn(text, 1);
            row.Children.Add(text);
            return row;
        }

        var material = owner.ActualTransparencyLevel;
        string level = material == WindowTransparencyLevel.AcrylicBlur ? "亚克力毛玻璃" :
            material == WindowTransparencyLevel.Mica ? "云母" : "纯色";
        content.Children.Add(AboutGroup(
            Fact("操作系统", $"{RuntimeInformation.OSDescription}  ·  {RuntimeInformation.OSArchitecture}"),
            Fact("桌面运行时", $"{RuntimeInformation.FrameworkDescription}  ·  {RuntimeInformation.ProcessArchitecture}"),
            Fact("界面框架", $"Avalonia {typeof(Control).Assembly.GetName().Version?.ToString(3)}"),
            Fact("窗口缩放", $"{owner.RenderScaling:0%}"),
            Fact("实际窗口材质", level)));
        var results = new StackPanel();
        content.Children.Add(AboutGroup(results));
        var retry = new Button { Content = "重新检测", Classes = { "primary" }, HorizontalAlignment = HorizontalAlignment.Right };
        async Task Detect()
        {
            results.Children.Clear();
            if (!Current || _host.PrivacyMasked)
            {
                results.Children.Add(Fact("引擎节点", "当前会话未核实或已隐匿"));
                return;
            }
            retry.IsEnabled = false;
            results.Children.Add(Fact("引擎节点", "正在检测…"));
            var watch = Stopwatch.StartNew();
            var res = await _host.Api.GetAsync("/api/settings", suppressAuthEvent: true, timeoutSec: 6);
            retry.IsEnabled = true;
            results.Children.Clear();
            if (!Current || _host.PrivacyMasked || !res.Ok || res.FromCache || ExecutionAuthorization.Flag(res.Data, "ok") == false ||
                res.Data.GetObj("config").ValueKind != System.Text.Json.JsonValueKind.Object)
            {
                results.Children.Add(Fact("引擎节点", "未核实，请检查连接和登录状态"));
                return;
            }
            var env = res.Data.GetObj("runtime_env");
            var os = env.GetStr("os_platform");
            var python = env.GetStr("python_version");
            string kind = BackendEndpointService.IsLocalManaged ? "本机托管" : "远程连接";
            results.Children.Add(Fact("引擎节点", $"{kind}  ·  请求耗时 {watch.ElapsedMilliseconds} 毫秒"));
            results.Children.Add(Fact("节点地址", $"{BackendEndpointService.Host}:{BackendEndpointService.Port}"));
            results.Children.Add(Fact("节点系统", os.Length > 0 ? os : "未提供"));
            results.Children.Add(Fact("Python", python.Length > 0 ? python : "未提供"));
        }
        retry.Click += async (_, _) => await Detect();
        await ShowAboutSheet("环境检测", new ScrollViewer { Content = content }, retry, Detect);
    }

    private async Task ShowAboutSheet(string title, Control body, Control? tools = null, Func<Task>? onOpen = null, bool journal = false)
    {
        var owner = _host.OwnerWindow;
        if (!Current || _currentKey != "about" || !owner.IsVisible || _aboutSheet != null) return;
        var name = new TextBlock { Text = title, FontSize = UiScale.Heading, FontWeight = FontWeight.SemiBold,
            VerticalAlignment = VerticalAlignment.Center, TextWrapping = TextWrapping.Wrap };
        var close = new Button { Content = UiFactory.MakeIcon("IconClose", UiScale.Label),
            Classes = { "icon-btn" }, Width = UiScale.Control, Height = UiScale.Control, Padding = default };
        ToolTip.SetTip(close, "关闭");
        Avalonia.Automation.AutomationProperties.SetName(close, "关闭");
        var header = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto,Auto"), ColumnSpacing = UiScale.Gap };
        header.Children.Add(name);
        if (tools != null) { Grid.SetColumn(tools, 1); header.Children.Add(tools); }
        Grid.SetColumn(close, 2);
        header.Children.Add(close);
        var layout = new Grid { RowDefinitions = new RowDefinitions("Auto,*"), RowSpacing = UiScale.Inset };
        header.Margin = new Thickness(0, 0, UiScale.Section, 0);
        layout.Children.Add(header);
        if (body is ScrollViewer scroller) scroller.Padding = header.Margin;
        Grid.SetRow(body, 1);
        layout.Children.Add(body);
        var card = new Border { Child = layout, CornerRadius = UiScale.Medium, Padding = new Thickness(UiScale.Section, UiScale.Section, 0, UiScale.Section),
            [!Border.BackgroundProperty] = UiFactory.DynRes(journal ? "SurfaceCardBrush" : "SurfaceBaseBrush") };
        var win = new Window
        {
            Title = LocaleService.Tr(title), WindowStartupLocation = WindowStartupLocation.CenterOwner,
            SystemDecorations = SystemDecorations.None, ShowInTaskbar = false, CanResize = false,
            Width = Math.Min(journal ? UiScale.Expanded : UiScale.Compact, owner.ClientSize.Width - UiScale.TitleBar),
            MaxHeight = owner.ClientSize.Height - UiScale.TitleBar,
            SizeToContent = journal ? SizeToContent.Manual : SizeToContent.Height,
            Background = Brushes.Transparent, Content = card,
        };
        if (journal) win.Height = Math.Min(UiScale.Expanded, win.MaxHeight);
        win.Opened += async (_, _) =>
        {
            NativeWindowChrome.ApplyWin11Chrome(win, NativeWindowChrome.IsCurrentThemeDark, NativeWindowChrome.ParseBackdrop(_host.BackdropMode));
            LocaleService.ApplyToTree(win);
            MotionEngine.PlayDialogIn(card);
            if (onOpen != null) await onOpen();
        };
        close.Click += (_, _) => win.Close();
        win.KeyDown += (_, e) => { if (e.Key == Key.Escape) win.Close(); };
        name.PointerPressed += (_, e) => { if (e.GetCurrentPoint(win).Properties.IsLeftButtonPressed) win.BeginMoveDrag(e); };
        _aboutSheet = win;
        try { await ModalBlurHost.ShowDialogWithBlurAsync(win, owner); }
        finally { _aboutSheet = null; }
    }

    private Window? _aboutSheet;
}
