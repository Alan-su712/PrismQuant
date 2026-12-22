using System.Diagnostics;
using System.Text.Json;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Controls.ApplicationLifetimes;
using Avalonia.Controls.Primitives;
using Avalonia.Input;
using Avalonia.Layout;
using Avalonia.Media;
using Avalonia.Media.Imaging;
using Avalonia.Platform;
using Avalonia.Styling;
using Avalonia.Threading;
using Avalonia.VisualTree;
using Microsoft.Win32;
using PrismQuantDesktop.Controls;
using PrismQuantDesktop.Dialogs;
using PrismQuantDesktop.Services;
using PrismQuantDesktop.Views;
using SkiaSharp;

namespace PrismQuantDesktop;

public sealed record QuickSearchItem(string Title, string Subtitle, string Shortcut, string IconKey, string Keywords, Action Execute);

/// <summary>
/// PrismQuant Windows 11 原生主工作站窗口（Avalonia 11 + Skia + WinUIComposition 120fps）：
/// - 对标椒盐音乐高级中性碳墨 / 云雾暖白原生 Acrylic 亚克力毛玻璃
/// - 42px 自定义可拖动顶栏（无三键重影、内嵌精准搜索框、官方超椭圆三棱镜 Logo）
/// - 66px 无竖条极简图标轨 + 全图标 120fps 专属语义微动效 + CompactOverlay 纯 GPU 滑出抽屉
/// </summary>
public sealed class MainWindow : Window
{
    private const string DesktopPrefRegPath = @"Software\PrismQuant\Desktop";

    public PrismApiClient Api { get; }
    public BackendHostService Backend { get; }
    public EngineGuardianService Guardian { get; }
    private readonly BackendEventStreamService _sse;
    private readonly BackgroundWarmupService _warmup;
    private readonly GlobalHotkeyService _hotkeys;
    private LumenSpotlightWindow? _spotlight;
    private bool _wallboardMode;
    private bool _bossStealthHidden;
    private readonly bool _preAuthenticated;
    private readonly bool _preBackendReady;
    private readonly string _initialViewKey;
    private readonly string? _initialUiMode;
    private readonly bool? _initialThemeDark;
    private readonly WorkspaceLinkBroker _linkBroker = new();
    private EngineDockDrawer? _engineDrawer;
    private readonly Dictionary<string, Button> _perspectiveBtns = new(StringComparer.OrdinalIgnoreCase);

    public string CurrentUiMode { get; private set; } = "dev";
    public bool IsDarkTheme { get; private set; } = true;
    public string BackdropMode { get; private set; } = "acrylic";

    private readonly Dictionary<string, IWorkstationView> _views = new();
    private readonly LinkedList<string> _viewLru = new();
    // 瘦身计划：保留首页（常驻）+ 当前页 + 最近 3 个活跃非首页（共最多 4 个非首页缓存视图）
    private const int MaxNonHomeCachedViews = 4;
    private readonly Dictionary<string, TearOffWindow> _tearOffWindows = new(StringComparer.OrdinalIgnoreCase);
    private readonly Dictionary<string, Button> _navBtns = new();
    private readonly Dictionary<string, Control> _navIcons = new();
    private readonly Dictionary<string, Button> _overlayNavBtns = new();

    private readonly DispatcherTimer _clockTimer = new() { Interval = TimeSpan.FromSeconds(1) };
    private readonly DispatcherTimer _pollTimer = new() { Interval = TimeSpan.FromSeconds(5) };
    private readonly DispatcherTimer _toastTimer = new() { Interval = TimeSpan.FromSeconds(3.2) };
    private readonly DispatcherTimer _resizeGuardTimer = new() { Interval = TimeSpan.FromMilliseconds(120) };
    private readonly List<TextBlock> _compactTopBarLabels = [];
    private Border? _brandPreviewBadge;
    private bool _pollInFlight;

    private WorkstationHost _host = null!;
    private List<QuickSearchItem> _searchItems = [];
    private string _activeKey = "home";
    private bool _navExpanded;
    private bool _isLocked;
    private bool _forceExit;
    private bool _closePromptOpen;
    private bool _backendOnline;
    private int _consecutiveHealthMisses;

    // UI elements
    private readonly Border _outerChrome;
    private readonly Grid _topRoot;
    private readonly Grid _mainBlurGrid;
    private readonly Border _topBarBorder;
    private readonly Border _navRailBorder;
    private readonly Border _statusBarBorder;
    private readonly Button _btnCopilot;
    private LumenCopilotWindow? _copilotWin;
    private readonly Popup _searchPopup;
    private readonly Border _notifOverlayScrim;
    private readonly Image _notifBlurImg;
    private readonly Border _notifTint;
    private WriteableBitmap? _notifBlurBmp;
    private bool _notifOpen;
    private int _notifAnimGen;
    private readonly TranslateTransform _notifTranslate = new(0, -10);
    private readonly ScaleTransform _notifScale = new(0.96, 0.96);
    private readonly Border _guardianBanner;
    private readonly TextBlock _guardianBannerTitle;
    private readonly TextBlock _guardianBannerSub;
    private readonly Border _modalScrim;
    private readonly ContentControl _viewHost;
    private readonly ProgressBar _busyBar;
    private readonly TextBox _topSearchBox;
    private readonly Border _topSearchBorder;
    private readonly Border _searchDropBorder;
    private readonly ListBox _searchDropList;
    private readonly TextBlock _searchHintTxt;
    private readonly Grid _bodyGrid;
    private readonly Border _navOverlayScrim;
    private readonly Border _navOverlayDrawer;
    private readonly Image _navDrawerBlurImg;
    private readonly Border _navDrawerTint;
    private WriteableBitmap? _navDrawerBlurBmp;
    private MiniTickerWindow? _miniTicker;
    private readonly Border _toastBorder;
    private readonly TextBlock _toastText;
    private readonly Avalonia.Controls.Shapes.Ellipse _healthDot;
    private readonly TextBlock _tickerMarketTxt;
    private readonly TextBlock _tickerEquityTxt;
    private readonly TextBlock _tickerCryptoTxt;
    private readonly TextBlock _statusPingTxt;
    private readonly TextBlock _statusBusyTxt;
    private readonly TextBlock _statusClockTxt;

    // 桌面端原生通知中心控件与心跳增量 diff 状态
    private readonly Border _notifBadgeBorder;
    private readonly TextBlock _notifBadgeTxt;
    private readonly Control _notifBellIcon;
    private readonly Button _btnNotifBell;
    private int _lastUnreadNotifCount;
    private string _lastNotifRenderSig = string.Empty;
    private readonly Border _notifPanelBorder;
    private readonly StackPanel _notifListSp = new() { Spacing = 6 };
    private readonly Dictionary<string, Button> _notifCatBtns = new(StringComparer.OrdinalIgnoreCase);
    private readonly ToggleSwitch _notifDndChk;
    private string _activeNotifCat = "all";
    private bool? _lastKillState;
    private int _lastTradfiPosCount = -1;
    private bool _onboardingChecked;
    private readonly Border _beginnerBanner;

    private string BackendStatusLabel => _backendOnline
        ? (Backend.LastStatus.Ready ? Backend.LastStatus.LaunchSource : "本地引擎在线")
        : $"离线 ({BackendEndpointService.CurrentBaseUrl})";

    public MainWindow(
        PrismApiClient? sharedApi = null,
        BackendHostService? sharedBackend = null,
        bool preAuthenticated = false,
        bool preBackendReady = false,
        string? initialViewKey = null,
        string? initialUiMode = null,
        bool? initialThemeDark = null)
    {
        _initialViewKey = string.IsNullOrWhiteSpace(initialViewKey) ? "home" : initialViewKey.Trim().ToLowerInvariant();
        _initialUiMode = initialUiMode;
        _initialThemeDark = initialThemeDark;
        Api = sharedApi ?? new PrismApiClient();
        Backend = sharedBackend ?? new BackendHostService();
        Guardian = new EngineGuardianService(Backend);
        _sse = new BackendEventStreamService(Api);
        _warmup = new BackgroundWarmupService(Api);
        _sse.EventReceived += OnBackendSseEvent;
        Guardian.StateChanged += snap => Dispatcher.UIThread.Post(() => ApplyGuardianBanner(snap));
        Guardian.Recovered += info => Dispatcher.UIThread.Post(() => _ = OnEngineGuardianRecoveredAsync(info));
        BackendEndpointService.EndpointChanged += profile => Dispatcher.UIThread.Post(() =>
        {
            _sse.Restart();
            _ = RefreshHeartbeatAndTickerAsync();
            _ = RefreshCurrentViewAsync(silent: true);
        });
        PriceAlertService.AlertTriggered += (rule, px, pct) => Dispatcher.UIThread.Post(() =>
        {
            string msg = $"{PriceAlertService.DescribeRule(rule)}（现价 ${px:N2} · {(pct >= 0 ? "+" : "")}{pct:F2}%）";
            NotificationCenterService.Push("价格异动预警", msg, "trade", "warn", dedupKey: $"alert:{rule.Id}", dedupSeconds: 60);
            AudioRadarService.PlayPriceAlert();
            if (!NotificationCenterService.DoNotDisturb)
                ShowToast($"价格预警触发：{msg}", "warn");
        });
        NotificationCenterService.OnChanged += () => Dispatcher.UIThread.Post(RefreshNotificationCenterUi);
        _preAuthenticated = preAuthenticated;
        _preBackendReady = preBackendReady;
        Title = "PrismQuant · Lumen OS 原生量化终端";
        Width = 1500;
        Height = 920;
        // 严格缩放边界保护：防止窗口被拖过小时布局溢出导致整屏内容坍塌消失
        MinWidth = 1160;
        MinHeight = 720;
        WindowStartupLocation = WindowStartupLocation.CenterScreen;
        ExtendClientAreaToDecorationsHint = true;
        ExtendClientAreaChromeHints = ExtendClientAreaChromeHints.NoChrome;
        ExtendClientAreaTitleBarHeightHint = 42;
        Background = Brushes.Transparent;

        try
        {
            using var s = AssetLoader.Open(new Uri("avares://PrismQuant/Assets/app.ico"));
            Icon = new WindowIcon(s);
        }
        catch { }

        LoadAppearancePrefs();
        FontManagerService.LoadPrefs();
        LocaleService.LoadPrefs();
        TrayHostService.Load();

        _host = new WorkstationHost
        {
            Api = Api,
            Backend = Backend,
            Guardian = Guardian,
            OwnerWindow = this,
            ShowToastAction = ShowToast,
            NavigateToAction = NavigateTo,
            OpenSymbolInTerminalAction = OpenSymbolInTerminal,
            ApplyUiModeAction = ApplyUiMode,
            ApplyThemeAction = dark => ApplyTheme(dark, persist: true),
            ApplyBackdropAction = mode => ApplyBackdrop(mode, persist: true),
            ApplyFontAction = (font, render) => ApplyFontSettings(font, render, persist: true),
            GetUiMode = () => CurrentUiMode,
            GetIsDark = () => IsDarkTheme,
            GetBackdropMode = () => BackdropMode,
            GetFontPreset = () => FontManagerService.CurrentFontPreset,
            GetFontRenderMode = () => FontManagerService.CurrentRenderMode,
            SetBusyAction = SetGlobalBusy,
            NavigateToSettingsSectionAction = NavigateToSettingsSection,
            ShowCommandPaletteAction = FocusTopSearch,
            LockToLoginPortalAction = () => _ = LockAndShowLoginWindowAsync(callLogout: true),
            OpenKillDialogAction = OpenKillDialog,
            OpenResumeDialogAction = OpenResumeDialog,
            ShowCodeDialogAction = ShowCodeDialog,
            ToggleMiniTickerAction = show => ToggleMiniTicker(show),
            GetMiniTickerVisible = () => _miniTicker?.IsVisible == true,
            OpenOnboardingWizardAction = step => _ = ShowOnboardingWizardAsync(step),
            ToggleNotificationCenterAction = () => ToggleNotificationCenter(),
            LinkBroker = _linkBroker,
            ToggleEngineDrawerAction = () => _engineDrawer?.Toggle(),
        };

        // ─── 构建根壳层 ──────────────────────────────────────────────
        var topRoot = new Grid();
        _topRoot = topRoot;
        // 消除原先常驻 2px 进度条空行导致的顶栏下方双白线缝隙：进度条叠加在顶栏底部 0 占位
        _mainBlurGrid = new Grid { RowDefinitions = new RowDefinitions("42,Auto,*,32") };

        // 1. 顶部 42px 极简操控栏
        var topBar = new Border
        {
            BorderThickness = new Thickness(0, 0, 0, 1),
        };
        _topBarBorder = topBar;
        topBar.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceSidebarBrush"));
        topBar.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));

        var topGrid = new Grid
        {
            ColumnDefinitions = new ColumnDefinitions("Auto,*,Auto"),
            Background = Brushes.Transparent,
            ClipToBounds = true,
        };
        topBar.PointerPressed += (_, e) =>
        {
            if (IsTopBarInteractiveTarget(e.Source as Visual, topBar)) return;
            if (e.ClickCount == 2) ToggleMaximize();
            else if (e.GetCurrentPoint(this).Properties.IsLeftButtonPressed) BeginMoveDrag(e);
        };

        // 左：汉堡 + 刷新 + 搜索框
        var leftTools = new StackPanel { Orientation = Orientation.Horizontal, VerticalAlignment = VerticalAlignment.Center, Margin = new Thickness(8, 0, 0, 0), Spacing = 4 };
        var btnMenu = new Button { Content = UiFactory.MakeIcon("IconMenu", 15), Classes = { "icon-btn" }, Width = 32, Height = 30 };
        ToolTip.SetTip(btnMenu, "展开 / 收起左侧导航");
        btnMenu.Click += (_, _) => ToggleNavExpand();

        var btnRefresh = new Button { Content = UiFactory.MakeIcon("IconRefresh", 15), Classes = { "icon-btn" }, Width = 32, Height = 30 };
        ToolTip.SetTip(btnRefresh, "刷新当前视图 (Ctrl+R)");
        btnRefresh.Click += (_, _) => _ = RefreshCurrentViewAsync();

        _topSearchBox = new TextBox
        {
            Watermark = "搜索代码 / 页面 / 设置",
            Classes = { "search-bare" },
            Background = Brushes.Transparent,
            BorderThickness = new Thickness(0),
            FontSize = 12,
            MinHeight = 24,
            Padding = new Thickness(2, 0),
            VerticalAlignment = VerticalAlignment.Center,
        };
        _topSearchBox.GotFocus += (_, _) =>
        {
            if (_topSearchBorder != null) _topSearchBorder.BorderBrush = UiFactory.ResBrush("AccentBlueBrush", "#3B82F6");
            OpenSearchDrop(_topSearchBox.Text ?? "");
        };
        _topSearchBox.LostFocus += (_, _) =>
        {
            if (_topSearchBorder != null) _topSearchBorder.BorderBrush = UiFactory.ResBrush("BorderSubtleBrush", "#26FFFFFF");
        };
        _topSearchBox.TextChanged += (_, _) => OpenSearchDrop(_topSearchBox.Text ?? "");
        _topSearchBox.KeyDown += TopSearch_KeyDown;

        var searchInner = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*,Auto"), Margin = new Thickness(9, 0, 8, 0) };
        var sIco = UiFactory.MakeIcon("IconSearch", 13);
        sIco.Margin = new Thickness(0, 0, 6, 0);
        sIco.VerticalAlignment = VerticalAlignment.Center;
        var sHint = new TextBlock { Text = "Ctrl+K", FontSize = 10, Classes = { "caption", "mono" }, VerticalAlignment = VerticalAlignment.Center, Margin = new Thickness(6, 0, 0, 0) };
        Grid.SetColumn(sIco, 0);
        Grid.SetColumn(_topSearchBox, 1);
        Grid.SetColumn(sHint, 2);
        searchInner.Children.Add(sIco);
        searchInner.Children.Add(_topSearchBox);
        searchInner.Children.Add(sHint);

        _topSearchBorder = new Border
        {
            Width = 256,
            Height = 28,
            CornerRadius = new CornerRadius(6),
            BorderThickness = new Thickness(1),
            Margin = new Thickness(4, 0, 0, 0),
            Child = searchInner,
        };
        _topSearchBorder.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceSubtleBrush"));
        _topSearchBorder.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));

        leftTools.Children.Add(btnMenu);
        leftTools.Children.Add(btnRefresh);
        leftTools.Children.Add(_topSearchBorder);
        Grid.SetColumn(leftTools, 0);

        // 中：官方超椭圆三棱镜 Logo + 品牌（独立跨全宽正居中层，100% 物理居中、不被右栏挤偏；去掉冗余模块切换胶囊）
        var brandCenter = new StackPanel
        {
            Orientation = Orientation.Horizontal,
            HorizontalAlignment = HorizontalAlignment.Center,
            VerticalAlignment = VerticalAlignment.Center,
            Spacing = 7,
            Background = Brushes.Transparent,
            IsHitTestVisible = false,
        };
        brandCenter.Children.Add(UiFactory.MakePrismLogo(20));
        brandCenter.Children.Add(new TextBlock { Text = "PrismQuant", FontSize = 13.5, FontWeight = FontWeight.SemiBold, VerticalAlignment = VerticalAlignment.Center, Tag = "keep_locale" });
        var bLumen = UiFactory.Badge("Lumen OS 2.0", out var tLumen); tLumen.Tag = "keep_locale";
        brandCenter.Children.Add(bLumen);
        Grid.SetColumn(brandCenter, 0);
        Grid.SetColumnSpan(brandCenter, 3);

        // 右：通知中心铃铛 + 迷你悬浮盯盘条 + 主题切换 + 锁屏 + Win11 三键
        var rightTools = new StackPanel { Orientation = Orientation.Horizontal, HorizontalAlignment = HorizontalAlignment.Right, VerticalAlignment = VerticalAlignment.Center };

        _notifBadgeTxt = new TextBlock { Text = "0", FontSize = 9.5, FontWeight = FontWeight.Bold, Foreground = Brushes.White, HorizontalAlignment = HorizontalAlignment.Center, VerticalAlignment = VerticalAlignment.Center, Tag = "keep_locale" };
        _notifBadgeBorder = new Border
        {
            MinWidth = 15,
            Height = 15,
            CornerRadius = new CornerRadius(8),
            Padding = new Thickness(3, 0),
            Background = new SolidColorBrush(Color.Parse("#EF4444")),
            HorizontalAlignment = HorizontalAlignment.Right,
            VerticalAlignment = VerticalAlignment.Top,
            Margin = new Thickness(0, 1, 1, 0),
            IsVisible = false,
            Child = _notifBadgeTxt,
        };
        var bellGrid = new Grid { Width = 28, Height = 26 };
        _notifBellIcon = UiFactory.MakeIcon("IconBell", 15);
        bellGrid.Children.Add(_notifBellIcon);
        bellGrid.Children.Add(_notifBadgeBorder);
        _btnNotifBell = new Button { Content = bellGrid, Classes = { "icon-btn" }, Width = 34, Height = 30, Margin = new Thickness(0, 0, 2, 0) };
        ToolTip.SetTip(_btnNotifBell, "通知中心（实时成交、风控熔断与价格预警）");
        _btnNotifBell.Click += (_, _) => ToggleNotificationCenter();

        // DawnUI `06/private-balance`：一键隐私掩码按钮（遮蔽全部净值、现金与实盘余额）
        var privTxt = new TextBlock { Text = "隐匿", FontSize = 11.5, VerticalAlignment = VerticalAlignment.Center };
        _compactTopBarLabels.Add(privTxt);
        var privInner = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 4, VerticalAlignment = VerticalAlignment.Center };
        privInner.Children.Add(UiFactory.MakeIcon("IconShield", 13));
        privInner.Children.Add(privTxt);
        var btnPrivacy = new Button { Content = privInner, Classes = { "icon-btn" }, Height = 30, Padding = new Thickness(7, 0), Margin = new Thickness(0, 0, 2, 0) };
        ToolTip.SetTip(btnPrivacy, "隐私模式：一键遮蔽所有账户净值与资金余额");
        btnPrivacy.Click += (_, _) =>
        {
            _host.TogglePrivacyMask();
            privTxt.Text = _host.PrivacyMasked ? LocaleService.T("已隐匿", "Masked") : LocaleService.T("隐匿", "Privacy");
            MotionEngine.PlayPrivacyMaskMorph(_tickerEquityTxt);
            MotionEngine.PlayPrivacyMaskMorph(_tickerCryptoTxt);
            if (_host.PrivacyMasked)
            {
                _tickerEquityTxt.Text = LocaleService.T("美股 •••••• · 嘉信 ••••••", "US •••••• · Schwab ••••••");
                _tickerCryptoTxt.Text = "Alpha-X ••••••";
            }
            else
            {
                _ = RefreshHeartbeatAndTickerAsync();
            }
        };

        var guideTxt = new TextBlock { Text = "新手引导", FontSize = 11.5, VerticalAlignment = VerticalAlignment.Center };
        _compactTopBarLabels.Add(guideTxt);
        var obInner = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 4, VerticalAlignment = VerticalAlignment.Center };
        obInner.Children.Add(UiFactory.MakeIcon("IconSpark", 13.5, new SolidColorBrush(Color.Parse("#F59E0B"))));
        obInner.Children.Add(guideTxt);
        var btnGuide = new Button { Content = obInner, Classes = { "icon-btn" }, Height = 30, Padding = new Thickness(8, 0), Margin = new Thickness(0, 0, 2, 0) };
        ToolTip.SetTip(btnGuide, "打开 5 步交互式新手出厂引导向导");
        btnGuide.Click += (_, _) => _ = ShowOnboardingWizardAsync(0);

        var copInner = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 4, VerticalAlignment = VerticalAlignment.Center };
        copInner.Children.Add(UiFactory.MakeIcon("IconBrain", 13.5));
        copInner.Children.Add(new TextBlock { Text = "AI 指挥官", FontSize = 11.5, VerticalAlignment = VerticalAlignment.Center });
        _btnCopilot = new Button { Content = copInner, Classes = { "icon-btn" }, Height = 30, Padding = new Thickness(8, 0), Margin = new Thickness(0, 0, 2, 0) };
        ToolTip.SetTip(_btnCopilot, "呼出 / 收起 Lumen AI Co-Pilot 侧边指挥官抽屉 (Ctrl+J)");
        _btnCopilot.Click += (_, _) => ToggleCopilotDrawer();

        var wsTxt = new TextBlock { Text = "多屏", FontSize = 11.5, VerticalAlignment = VerticalAlignment.Center };
        _compactTopBarLabels.Add(wsTxt);
        var wsInner = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 4, VerticalAlignment = VerticalAlignment.Center };
        wsInner.Children.Add(UiFactory.MakeIcon("IconMarket", 13.5));
        wsInner.Children.Add(wsTxt);
        var btnWorkspace = new Button { Content = wsInner, Classes = { "icon-btn" }, Height = 30, Padding = new Thickness(8, 0), Margin = new Thickness(0, 0, 2, 0) };
        ToolTip.SetTip(btnWorkspace, "机构多屏副窗弹出 (Tear-Off) 与工作区预设模板切换");
        btnWorkspace.Click += (_, _) => ShowWorkspaceMenu(btnWorkspace);

        var tickerTxt = new TextBlock { Text = "盯盘条", FontSize = 11.5, VerticalAlignment = VerticalAlignment.Center };
        _compactTopBarLabels.Add(tickerTxt);
        var tickerInner = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 4, VerticalAlignment = VerticalAlignment.Center };
        tickerInner.Children.Add(UiFactory.MakeIcon("IconTrade", 13.5));
        tickerInner.Children.Add(tickerTxt);
        var btnMiniTicker = new Button { Content = tickerInner, Classes = { "icon-btn" }, Height = 30, Padding = new Thickness(8, 0), Margin = new Thickness(0, 0, 2, 0) };
        ToolTip.SetTip(btnMiniTicker, "弹出 / 隐藏桌面端专属亚克力置顶悬浮盯盘条");
        btnMiniTicker.Click += (_, _) => ToggleMiniTicker();

        var lockTxt = new TextBlock { Text = "锁屏", FontSize = 11.5, VerticalAlignment = VerticalAlignment.Center };
        _compactTopBarLabels.Add(lockTxt);
        var lockInner = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 5, VerticalAlignment = VerticalAlignment.Center };
        lockInner.Children.Add(UiFactory.MakeIcon("IconLock", 13.5));
        lockInner.Children.Add(lockTxt);
        var btnLock = new Button { Content = lockInner, Classes = { "icon-btn" }, Height = 30, Padding = new Thickness(9, 0), Margin = new Thickness(2, 0, 6, 0) };
        ToolTip.SetTip(btnLock, "锁定终端并返回登录门户");
        btnLock.Click += (_, _) => _ = LockAndShowLoginWindowAsync(callLogout: true);

        var div = new Border { Width = 1, Height = 16, Margin = new Thickness(0, 0, 4, 0) };
        div.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));

        var btnMin = new Button { Content = UiFactory.MakeIcon("IconMin", 11), Classes = { "win-cap" } };
        btnMin.Click += (_, _) => WindowState = WindowState.Minimized;
        var btnMax = new Button { Content = UiFactory.MakeIcon("IconMax", 10.5), Classes = { "win-cap" } };
        btnMax.Click += (_, _) => ToggleMaximize();
        var btnClose = new Button { Content = UiFactory.MakeIcon("IconClose", 11), Classes = { "win-cap", "win-close" } };
        btnClose.Click += (_, _) => HandleCloseRequested();

        rightTools.Children.Add(_btnNotifBell);
        rightTools.Children.Add(btnPrivacy);
        rightTools.Children.Add(btnGuide);
        rightTools.Children.Add(_btnCopilot);
        rightTools.Children.Add(btnWorkspace);
        rightTools.Children.Add(btnMiniTicker);
        rightTools.Children.Add(btnLock);
        rightTools.Children.Add(div);
        rightTools.Children.Add(btnMin);
        rightTools.Children.Add(btnMax);
        rightTools.Children.Add(btnClose);
        Grid.SetColumn(rightTools, 2);

        topGrid.Children.Add(leftTools);
        topGrid.Children.Add(brandCenter);
        topGrid.Children.Add(rightTools);
        topBar.Child = topGrid;
        Grid.SetRow(topBar, 0);

        // 2. 顶部 2px 进度条（直接叠加在 42px 顶栏底缘，空闲时零占位、零双白线）
        _busyBar = new ProgressBar { IsIndeterminate = true, IsVisible = false, Height = 2, MinHeight = 2, VerticalAlignment = VerticalAlignment.Bottom, ZIndex = 20 };
        Grid.SetRow(_busyBar, 0);

        // 2.5 桌面优先守护恢复横幅（仅在引擎/看板掉线自愈时非阻塞展开，绝不中断桌面端操作）
        _guardianBannerTitle = new TextBlock { Text = "检测到量化引擎/看板离线 · 桌面守护正在后台自动拉起…", FontSize = 12, FontWeight = FontWeight.SemiBold, Foreground = new SolidColorBrush(Color.Parse("#FDE68A")), VerticalAlignment = VerticalAlignment.Center };
        _guardianBannerSub = new TextBlock { Text = "桌面端优先保持独立可用", FontSize = 11, Classes = { "muted" }, VerticalAlignment = VerticalAlignment.Center, Margin = new Thickness(8, 0, 0, 0) };
        var gLeft = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 6, VerticalAlignment = VerticalAlignment.Center };
        gLeft.Children.Add(UiFactory.MakeIcon("IconShield", 14, new SolidColorBrush(Color.Parse("#F59E0B"))));
        gLeft.Children.Add(_guardianBannerTitle);
        gLeft.Children.Add(_guardianBannerSub);

        var bHealNow = new Button { Content = "立即拉起全栈引擎", Classes = { "primary" }, Padding = new Thickness(10, 3), FontSize = 11 };
        bHealNow.Click += async (_, _) =>
        {
            var st = await Guardian.TriggerManualHealAsync(preferFullStack: true);
            ShowToast(st.Message, st.Ready ? "ok" : "error");
        };
        var bHealLog = new Button { Content = "查看守护日志", Classes = { "ghost" }, Padding = new Thickness(9, 3), FontSize = 11 };
        bHealLog.Click += (_, _) => ShowCodeDialog("本地引擎守护日志 (backend_managed.log)", BackendHostService.ReadRecentManagedLog(160));
        var gRight = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 6, VerticalAlignment = VerticalAlignment.Center };
        gRight.Children.Add(bHealNow); gRight.Children.Add(bHealLog);

        var gRow = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
        Grid.SetColumn(gLeft, 0); Grid.SetColumn(gRight, 1);
        gRow.Children.Add(gLeft); gRow.Children.Add(gRight);
        _guardianBanner = new Border
        {
            IsVisible = false,
            Background = new SolidColorBrush(Color.Parse("#2AF59E0B")),
            BorderBrush = new SolidColorBrush(Color.Parse("#55F59E0B")),
            BorderThickness = new Thickness(0, 0, 0, 1),
            Padding = new Thickness(14, 5),
            Child = gRow,
        };

        // 2.6 真实可用的「新手引导模式」交互式导航条（在设置切至新手引导模式时立即平滑滑入）
        var bgLeft = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8, VerticalAlignment = VerticalAlignment.Center };
        bgLeft.Children.Add(UiFactory.MakeIcon("IconSpark", 14, new SolidColorBrush(Color.Parse("#60A5FA"))));
        bgLeft.Children.Add(new TextBlock { Text = "新手引导模式已开启", FontSize = 12, FontWeight = FontWeight.SemiBold, Foreground = new SolidColorBrush(Color.Parse("#93C5FD")), VerticalAlignment = VerticalAlignment.Center });
        bgLeft.Children.Add(new TextBlock { Text = "推荐按顺序完成：5步开箱向导 → 绑定券商/加密 → 配置大模型 → 查看总览风控", FontSize = 11, Classes = { "muted" }, VerticalAlignment = VerticalAlignment.Center });

        var bgBtns = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 6, VerticalAlignment = VerticalAlignment.Center };
        Button GuideStepBtn(string text, string cls, Action act)
        {
            var b = new Button { Content = text, Classes = { cls }, Padding = new Thickness(9, 3), FontSize = 11 };
            b.Click += (_, _) => act();
            return b;
        }
        bgBtns.Children.Add(GuideStepBtn("① 启动 5 步向导", "primary", () => _ = ShowOnboardingWizardAsync(0)));
        bgBtns.Children.Add(GuideStepBtn("② 渠道设置", "ghost", () => NavigateToSettingsSection("tradfi-broker")));
        bgBtns.Children.Add(GuideStepBtn("③ AI 模型网关", "ghost", () => NavigateToSettingsSection("llm")));
        bgBtns.Children.Add(GuideStepBtn("④ 新手教程", "ghost", () => NavigateToSettingsSection("manuals")));
        bgBtns.Children.Add(GuideStepBtn("切回专业模式", "ghost", () => ApplyUiMode("dev")));

        var bgRow = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
        Grid.SetColumn(bgLeft, 0); Grid.SetColumn(bgBtns, 1);
        bgRow.Children.Add(bgLeft); bgRow.Children.Add(bgBtns);
        _beginnerBanner = new Border
        {
            IsVisible = false,
            Background = new SolidColorBrush(Color.Parse("#243B82F6")),
            BorderBrush = new SolidColorBrush(Color.Parse("#443B82F6")),
            BorderThickness = new Thickness(0, 0, 0, 1),
            Padding = new Thickness(14, 5),
            Child = bgRow,
        };
        var bannerStack = new StackPanel();
        bannerStack.Children.Add(_guardianBanner);
        bannerStack.Children.Add(_beginnerBanner);
        Grid.SetRow(bannerStack, 1);

        // 3. 主工作区：左 66px 导航轨 + 右 8 大终端视图 + CompactOverlay 120fps 抽屉
        var bodyGrid = new Grid { ColumnDefinitions = new ColumnDefinitions("66,*") };
        _bodyGrid = bodyGrid;

        var navRail = new Border { BorderThickness = new Thickness(0, 0, 1, 0) };
        _navRailBorder = navRail;
        navRail.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceSidebarBrush"));
        navRail.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));

        var navRailGrid = new Grid { RowDefinitions = new RowDefinitions("*,Auto") };
        var navMainStack = new StackPanel { Margin = new Thickness(0, 6, 0, 6), Spacing = 2 };

        var navDefs = new (string Key, string ShortLbl, string LongLbl, string IconKey, string Tip)[]
        {
            ("home", "总览", "投资总览", "IconHome", "投资总览与策略监控 (Ctrl+1)"),
            ("live", "实盘", "实盘持仓", "IconBank", "券商与交易所真实实盘持仓与集中度监控 (Ctrl+2)"),
            ("terminal", "终端", "市场终端", "IconMarket", "Market Terminal · 可分屏停靠与色标联动分析台 (Ctrl+3)"),
            ("engine", "引擎", "量化引擎", "IconCode", "Quant Engine · 策略生命周期与风控引擎主控台 (Ctrl+4)"),
            ("trade", "下单", "图表交易", "IconTrade", "K 线分析 · MACD/RSI、期权链与完整下单 (Ctrl+5)"),
            ("crypto", "合约", "加密合约", "IconCrypto", "Alpha-X 加密合约与 Carry 雷达"),
            ("research", "科研", "AlphaForge 科研", "IconResearch", "防过拟合实验室、因子研究与回测 (Ctrl+6)"),
            ("market", "板块", "市场分析", "IconSpark", "12 板块热力图与基本面扫描"),
            ("prediction", "预测", "预测市场", "IconPrediction", "Polymarket Route A 预测市场 (Ctrl+7)"),
            ("risk", "风控", "组合风控", "IconShield", "组合风险归因、VaR/压力测试与对账中心 (Ctrl+8)"),
            ("mission", "作战墙", "Lumen 作战墙", "IconSpark", "Lumen OS 专属 · 三市场跨资产共振作战墙 (Ctrl+0 · F11)"),
            ("journal", "日志", "系统日志", "IconJournal", "系统日志与合规审计记录 (Ctrl+9)"),
        };

        foreach (var d in navDefs)
        {
            var ico = UiFactory.MakeIcon(d.IconKey, 18);
            var sp = new StackPanel { Spacing = 3, HorizontalAlignment = HorizontalAlignment.Center };
            sp.Children.Add(ico);
            sp.Children.Add(new TextBlock { Text = d.ShortLbl, FontSize = 10.5, HorizontalAlignment = HorizontalAlignment.Center });
            var btn = new Button { Content = sp, Classes = { "nav-item" } };
            ToolTip.SetTip(btn, d.Tip);
            string k = d.Key;
            btn.Click += (_, _) => NavigateTo(k);
            _navBtns[k] = btn;
            _navIcons[k] = ico;
            navMainStack.Children.Add(btn);
        }
        var navScroll = new ScrollViewer { Content = navMainStack, VerticalScrollBarVisibility = Avalonia.Controls.Primitives.ScrollBarVisibility.Auto };
        Grid.SetRow(navScroll, 0);

        // 底部固定：设置 + 紧急停止
        var bottomNav = new StackPanel { Margin = new Thickness(5, 4, 5, 10), Spacing = 6 };
        var navSep = new Border { Height = 1, Margin = new Thickness(6, 2) };
        navSep.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));
        bottomNav.Children.Add(navSep);

        var setIco = UiFactory.MakeIcon("IconSettings", 18);
        var setSp = new StackPanel { Spacing = 3, HorizontalAlignment = HorizontalAlignment.Center };
        setSp.Children.Add(setIco);
        setSp.Children.Add(new TextBlock { Text = "设置", FontSize = 10.5, HorizontalAlignment = HorizontalAlignment.Center });
        var btnSettings = new Button { Content = setSp, Classes = { "nav-item" }, Margin = new Thickness(0) };
        ToolTip.SetTip(btnSettings, "系统设置中心 (15 分区 · Ctrl+8)");
        btnSettings.Click += (_, _) => NavigateTo("settings");
        _navBtns["settings"] = btnSettings;
        _navIcons["settings"] = setIco;
        bottomNav.Children.Add(btnSettings);

        var killIco = UiFactory.MakeIcon("IconKill", 17, new SolidColorBrush(Color.Parse("#EF4444")));
        var killSp = new StackPanel { Spacing = 3, HorizontalAlignment = HorizontalAlignment.Center };
        killSp.Children.Add(killIco);
        killSp.Children.Add(new TextBlock { Text = "紧急停止", FontSize = 9.5, FontWeight = FontWeight.SemiBold, Foreground = new SolidColorBrush(Color.Parse("#EF4444")), HorizontalAlignment = HorizontalAlignment.Center });
        var btnKill = new Button
        {
            Content = killSp,
            Background = new SolidColorBrush(Color.Parse("#1CEF4444")),
            BorderBrush = new SolidColorBrush(Color.Parse("#44EF4444")),
            BorderThickness = new Thickness(1),
            CornerRadius = new CornerRadius(8),
            Padding = new Thickness(4, 7),
            HorizontalAlignment = HorizontalAlignment.Stretch,
            HorizontalContentAlignment = HorizontalAlignment.Center,
            Cursor = new Cursor(StandardCursorType.Hand),
        };
        ToolTip.SetTip(btnKill, "紧急停止全部实盘与自动交易 (Alt+Shift+K)");
        btnKill.Click += (_, _) => OpenKillDialog();
        bottomNav.Children.Add(btnKill);
        Grid.SetRow(bottomNav, 1);

        navRailGrid.Children.Add(navScroll);
        navRailGrid.Children.Add(bottomNav);
        navRail.Child = navRailGrid;
        Grid.SetColumn(navRail, 0);

        // 右侧主内容 + 全局底部可停靠引擎监控抽屉 (Ctrl+~) + Toast
        var hostGrid = new Grid { RowDefinitions = new RowDefinitions("*,Auto"), ClipToBounds = true };
        _viewHost = new ContentControl { ClipToBounds = true };
        Grid.SetRow(_viewHost, 0);
        _engineDrawer = new EngineDockDrawer(_host);
        Grid.SetRow(_engineDrawer, 1);
        _toastText = new TextBlock { FontSize = 12, FontWeight = FontWeight.Medium, TextWrapping = TextWrapping.Wrap };
        _toastBorder = new Border
        {
            IsVisible = false,
            HorizontalAlignment = HorizontalAlignment.Right,
            VerticalAlignment = VerticalAlignment.Bottom,
            Margin = new Thickness(0, 0, 18, 18),
            Padding = new Thickness(14, 9),
            CornerRadius = new CornerRadius(8),
            BorderThickness = new Thickness(1),
            MaxWidth = 440,
            Child = _toastText,
        };
        _toastBorder.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceDialogBrush"));
        _toastBorder.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("AccentBlueBrush"));
        Grid.SetRow(_toastBorder, 0);

        hostGrid.Children.Add(_viewHost);
        hostGrid.Children.Add(_engineDrawer);
        hostGrid.Children.Add(_toastBorder);
        Grid.SetColumn(hostGrid, 1);

        // WinUI 3 CompactOverlay 真·毛玻璃扩展抽屉（0.5× 降采样局部 Skia 高斯模糊底图 + 磨砂暗色玻璃罩 + 右侧折射高光边）
        _navOverlayScrim = new Border
        {
            Background = new SolidColorBrush(Color.FromArgb(0x4C, 0x05, 0x07, 0x0C)),
            IsVisible = false,
            Opacity = 0,
            ZIndex = 60,
        };
        _navOverlayScrim.PointerPressed += (_, _) => SetNavDrawerOpen(false);
        Grid.SetColumnSpan(_navOverlayScrim, 2);

        var drawerGrid = new Grid { RowDefinitions = new RowDefinitions("*,Auto") };
        var drawerStack = new StackPanel { Margin = new Thickness(8, 10, 8, 8), Spacing = 2 };
        foreach (var d in navDefs)
        {
            var row = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 12, VerticalAlignment = VerticalAlignment.Center };
            row.Children.Add(UiFactory.MakeIcon(d.IconKey, 17));
            row.Children.Add(new TextBlock { Text = d.LongLbl, FontSize = 13, VerticalAlignment = VerticalAlignment.Center });
            var btn = new Button { Content = row, Classes = { "set-nav" }, Height = 40 };
            string k = d.Key;
            btn.Click += (_, _) => NavigateTo(k);
            _overlayNavBtns[k] = btn;
            drawerStack.Children.Add(btn);
        }
        var drawerBottom = new StackPanel { Margin = new Thickness(8, 4, 8, 12), Spacing = 6 };
        var dSep = new Border { Height = 1, Margin = new Thickness(4, 2) };
        dSep.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));
        drawerBottom.Children.Add(dSep);

        var ovSetRow = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 12, VerticalAlignment = VerticalAlignment.Center };
        ovSetRow.Children.Add(UiFactory.MakeIcon("IconSettings", 17));
        ovSetRow.Children.Add(new TextBlock { Text = "系统设置", FontSize = 13, VerticalAlignment = VerticalAlignment.Center });
        var ovSetBtn = new Button { Content = ovSetRow, Classes = { "set-nav" }, Height = 40 };
        ovSetBtn.Click += (_, _) => NavigateTo("settings");
        _overlayNavBtns["settings"] = ovSetBtn;
        drawerBottom.Children.Add(ovSetBtn);

        var ovKillRow = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 10, VerticalAlignment = VerticalAlignment.Center };
        ovKillRow.Children.Add(UiFactory.MakeIcon("IconKill", 16, new SolidColorBrush(Color.Parse("#EF4444"))));
        ovKillRow.Children.Add(new TextBlock { Text = "紧急停止全部交易", FontSize = 12.5, FontWeight = FontWeight.Medium, Foreground = new SolidColorBrush(Color.Parse("#EF4444")) });
        var ovKillBtn = new Button { Content = ovKillRow, Classes = { "danger" }, HorizontalAlignment = HorizontalAlignment.Stretch, HorizontalContentAlignment = HorizontalAlignment.Left, Padding = new Thickness(11, 8) };
        ovKillBtn.Click += (_, _) => { SetNavDrawerOpen(false); OpenKillDialog(); };
        drawerBottom.Children.Add(ovKillBtn);

        Grid.SetRow(drawerStack, 0);
        Grid.SetRow(drawerBottom, 1);
        drawerGrid.Children.Add(drawerStack);
        drawerGrid.Children.Add(drawerBottom);

        _navDrawerBlurImg = new Image
        {
            Stretch = Stretch.Fill,
            IsHitTestVisible = false,
        };
        _navDrawerTint = new Border
        {
            IsHitTestVisible = false,
            Background = new LinearGradientBrush
            {
                StartPoint = new RelativePoint(0, 0, RelativeUnit.Relative),
                EndPoint = new RelativePoint(0, 1, RelativeUnit.Relative),
                GradientStops =
                {
                    new GradientStop(Color.FromArgb(0x94, 0x13, 0x19, 0x26), 0.0),
                    new GradientStop(Color.FromArgb(0xA8, 0x0D, 0x12, 0x1C), 1.0),
                },
            },
        };
        var drawerLayerHost = new Grid { ClipToBounds = true };
        drawerLayerHost.Children.Add(_navDrawerBlurImg);
        drawerLayerHost.Children.Add(_navDrawerTint);
        drawerLayerHost.Children.Add(drawerGrid);

        _navOverlayDrawer = new Border
        {
            Width = 210,
            HorizontalAlignment = HorizontalAlignment.Left,
            IsVisible = false,
            ZIndex = 65,
            ClipToBounds = true,
            Background = new SolidColorBrush(Color.FromArgb(0xD8, 0x10, 0x15, 0x20)),
            BorderThickness = new Thickness(0, 0, 1, 0),
            BorderBrush = new SolidColorBrush(Color.FromArgb(0x38, 0xFF, 0xFF, 0xFF)),
            BoxShadow = BoxShadows.Parse("12 0 32 0 #66000000"),
            RenderTransform = new TranslateTransform(-220, 0),
            Child = drawerLayerHost,
        };
        Grid.SetColumnSpan(_navOverlayDrawer, 2);

        bodyGrid.Children.Add(navRail);
        bodyGrid.Children.Add(hostGrid);
        bodyGrid.Children.Add(_navOverlayScrim);
        bodyGrid.Children.Add(_navOverlayDrawer);
        Grid.SetRow(bodyGrid, 2);

        // 4. 底部 32px 清爽 3 列状态栏（左核心状态 · 中独立任务进度区零重叠 · 右实时时钟）
        var statusBar = new Border { BorderThickness = new Thickness(0, 1, 0, 0), Padding = new Thickness(12, 0), ClipToBounds = true };
        _statusBarBorder = statusBar;
        statusBar.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceSidebarBrush"));
        statusBar.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));

        var stGrid = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*,Auto,Auto"), VerticalAlignment = VerticalAlignment.Center, ClipToBounds = true };
        _healthDot = new Avalonia.Controls.Shapes.Ellipse { Width = 7, Height = 7, Fill = new SolidColorBrush(Color.Parse("#EAB308")), Margin = new Thickness(0, 0, 8, 0), VerticalAlignment = VerticalAlignment.Center };

        var tickerRow = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8, VerticalAlignment = VerticalAlignment.Center };
        _tickerMarketTxt = new TextBlock { Text = "连接本地量化引擎中…", FontSize = 11.5, Classes = { "muted" }, VerticalAlignment = VerticalAlignment.Center };
        _tickerEquityTxt = new TextBlock { Text = "模拟盘 --", FontSize = 11.5, Classes = { "mono" }, VerticalAlignment = VerticalAlignment.Center };
        _tickerCryptoTxt = new TextBlock { Text = "Alpha-X --", FontSize = 11.5, Classes = { "muted", "mono" }, VerticalAlignment = VerticalAlignment.Center };
        _statusPingTxt = new TextBlock { Text = "心跳 -- ms", FontSize = 11.5, Classes = { "caption", "mono" }, VerticalAlignment = VerticalAlignment.Center };
        tickerRow.Children.Add(_tickerMarketTxt);
        tickerRow.Children.Add(new TextBlock { Text = "·", Classes = { "caption" }, VerticalAlignment = VerticalAlignment.Center });
        tickerRow.Children.Add(_tickerEquityTxt);
        tickerRow.Children.Add(new TextBlock { Text = "·", Classes = { "caption" }, VerticalAlignment = VerticalAlignment.Center });
        tickerRow.Children.Add(_tickerCryptoTxt);
        tickerRow.Children.Add(new TextBlock { Text = "·", Classes = { "caption" }, VerticalAlignment = VerticalAlignment.Center });
        tickerRow.Children.Add(_statusPingTxt);

        _statusBusyTxt = new TextBlock
        {
            FontSize = 11.5,
            Margin = new Thickness(16, 0, 14, 0),
            HorizontalAlignment = HorizontalAlignment.Right,
            VerticalAlignment = VerticalAlignment.Center,
            TextTrimming = TextTrimming.CharacterEllipsis,
        };
        _statusBusyTxt.Bind(TextBlock.ForegroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("AccentBlueTextBrush"));

        _statusClockTxt = new TextBlock { Text = DateTime.Now.ToString("MM/dd HH:mm:ss"), FontSize = 11.5, Classes = { "muted", "mono" }, VerticalAlignment = VerticalAlignment.Center };
        Grid.SetColumn(_healthDot, 0);
        Grid.SetColumn(tickerRow, 1);
        Grid.SetColumn(_statusBusyTxt, 2);
        Grid.SetColumn(_statusClockTxt, 3);
        stGrid.Children.Add(_healthDot);
        stGrid.Children.Add(tickerRow);
        stGrid.Children.Add(_statusBusyTxt);
        stGrid.Children.Add(_statusClockTxt);
        statusBar.Child = stGrid;
        Grid.SetRow(statusBar, 3);

        // 5. 顶层内嵌实时搜索浮层（精准左对齐搜索框下方、绝不飘出窗外）
        _searchDropList = new ListBox
        {
            Background = Brushes.Transparent,
            BorderThickness = new Thickness(0),
            MaxHeight = 380,
            Padding = new Thickness(4),
        };
        _searchDropList.DoubleTapped += (_, _) => Dispatcher.UIThread.Post(ExecuteSelectedSearch, DispatcherPriority.Background);
        _searchDropList.PointerReleased += (_, _) => Dispatcher.UIThread.Post(ExecuteSelectedSearch, DispatcherPriority.Background);

        _searchHintTxt = new TextBlock { Text = "输入任意美股或币种代码按 Enter 直达 · ↑↓ 选择 · Esc 收起", FontSize = 11, Classes = { "caption" } };
        var searchFooter = new Border { BorderThickness = new Thickness(0, 1, 0, 0), Padding = new Thickness(12, 6), Child = _searchHintTxt };
        searchFooter.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));

        var searchDropGrid = new Grid { RowDefinitions = new RowDefinitions("*,Auto") };
        Grid.SetRow(_searchDropList, 0);
        Grid.SetRow(searchFooter, 1);
        searchDropGrid.Children.Add(_searchDropList);
        searchDropGrid.Children.Add(searchFooter);

        _searchDropBorder = new Border
        {
            Width = 430,
            MaxHeight = 430,
            CornerRadius = new CornerRadius(8),
            BorderThickness = new Thickness(0),
            Child = searchDropGrid,
        };
        _searchDropBorder.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfacePopupGlassBrush"));

        _searchPopup = new Popup
        {
            PlacementTarget = _topSearchBorder,
            Placement = PlacementMode.BottomEdgeAlignedLeft,
            VerticalOffset = 4,
            IsLightDismissEnabled = true,
            Child = _searchDropBorder,
        };
        _searchPopup.Opened += (_, _) => NativeWindowChrome.ApplyWin11PopupAcrylic(_searchDropBorder);

        // ─── 右上角内嵌零闪烁真高斯毛玻璃通知中心悬浮面板（告别 Win32 PopupRoot DWM 闪烁 + 120fps 丝滑展开） ─
        _notifDndChk = UiFactory.MakeToggle("免打扰", "提醒", NotificationCenterService.DoNotDisturb);
        _notifDndChk.IsCheckedChanged += (_, _) => NotificationCenterService.DoNotDisturb = _notifDndChk.IsChecked == true;
        var notifHdr = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto,Auto,Auto"), ColumnSpacing = 6, Margin = new Thickness(12, 10, 10, 6) };
        notifHdr.Children.Add(new TextBlock { Text = "通知中心", FontSize = 13.5, FontWeight = FontWeight.SemiBold, VerticalAlignment = VerticalAlignment.Center });
        var bReadAll = new Button { Content = "全部已读", Classes = { "ghost" }, Padding = new Thickness(8, 3), FontSize = 11 };
        bReadAll.Click += (_, _) => NotificationCenterService.MarkAllRead();
        var bClearNotif = new Button { Content = "清空", Classes = { "ghost" }, Padding = new Thickness(8, 3), FontSize = 11 };
        bClearNotif.Click += (_, _) => NotificationCenterService.ClearAll();
        Grid.SetColumn(_notifDndChk, 1); Grid.SetColumn(bReadAll, 2); Grid.SetColumn(bClearNotif, 3);
        notifHdr.Children.Add(_notifDndChk); notifHdr.Children.Add(bReadAll); notifHdr.Children.Add(bClearNotif);

        var notifCatRow = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 4, Margin = new Thickness(12, 0, 12, 8) };
        foreach (var (ck, cl) in new[] { ("all", "全部"), ("trade", "交易与预警"), ("risk", "风控"), ("system", "系统") })
        {
            string capC = ck;
            var cb = new Button { Content = cl, Classes = { ck == _activeNotifCat ? "seg-active" : "seg" }, Padding = new Thickness(9, 3), FontSize = 11 };
            cb.Click += (_, _) => { _activeNotifCat = capC; RefreshNotificationCenterUi(); };
            _notifCatBtns[ck] = cb;
            notifCatRow.Children.Add(cb);
        }

        var notifScroll = new ScrollViewer
        {
            MaxHeight = 360,
            Padding = new Thickness(10, 0, 10, 10),
            Content = _notifListSp,
        };
        var notifGrid = new Grid { RowDefinitions = new RowDefinitions("Auto,Auto,*") };
        Grid.SetRow(notifHdr, 0); Grid.SetRow(notifCatRow, 1); Grid.SetRow(notifScroll, 2);
        notifGrid.Children.Add(notifHdr); notifGrid.Children.Add(notifCatRow); notifGrid.Children.Add(notifScroll);

        _notifBlurImg = new Image
        {
            Width = 394,
            Height = 466,
            HorizontalAlignment = HorizontalAlignment.Left,
            VerticalAlignment = VerticalAlignment.Top,
            Stretch = Stretch.Fill,
            IsHitTestVisible = false,
        };
        _notifTint = new Border { IsHitTestVisible = false };
        var notifLayerHost = new Grid { ClipToBounds = true };
        notifLayerHost.Children.Add(_notifBlurImg);
        notifLayerHost.Children.Add(_notifTint);
        notifLayerHost.Children.Add(notifGrid);

        var notifClipBorder = new Border
        {
            CornerRadius = new CornerRadius(10),
            ClipToBounds = true,
            Child = notifLayerHost,
        };

        _notifPanelBorder = new Border
        {
            Width = 396,
            MaxHeight = 468,
            CornerRadius = new CornerRadius(10),
            BorderThickness = new Thickness(1),
            HorizontalAlignment = HorizontalAlignment.Left,
            VerticalAlignment = VerticalAlignment.Top,
            ZIndex = 93,
            IsVisible = false,
            Opacity = 0.0,
            RenderTransformOrigin = new RelativePoint(0.86, 0.0, RelativeUnit.Relative),
            RenderTransform = new TransformGroup { Children = { _notifScale, _notifTranslate } },
            Child = notifClipBorder,
        };
        UpdateNotifPanelTheme(IsDarkTheme);

        _notifOverlayScrim = new Border
        {
            Background = Brushes.Transparent,
            IsVisible = false,
            ZIndex = 92,
        };
        _notifOverlayScrim.PointerPressed += (_, e) =>
        {
            CloseNotificationCenter();
            e.Handled = true;
        };

        _mainBlurGrid.Children.Add(topBar);
        _mainBlurGrid.Children.Add(_busyBar);
        _mainBlurGrid.Children.Add(bannerStack);
        _mainBlurGrid.Children.Add(bodyGrid);
        _mainBlurGrid.Children.Add(statusBar);
        _mainBlurGrid.Children.Add(_searchPopup);
        _healthDot.Opacity = 1.0; // 静态实心状态点（已移除永久呼吸动画，杜绝空闲态整窗持续重合成）

        _hotkeys = new GlobalHotkeyService(ToggleSpotlight, ToggleBossKeyStealth);
        DragDrop.SetAllowDrop(this, true);
        AddHandler(DragDrop.DropEvent, OnGlobalFileDropped);

        _modalScrim = new Border { IsVisible = false, Opacity = 0, ZIndex = 100, IsHitTestVisible = false };
        topRoot.Children.Add(_mainBlurGrid);
        topRoot.Children.Add(_notifOverlayScrim);
        topRoot.Children.Add(_notifPanelBorder);
        topRoot.Children.Add(_modalScrim);

        _outerChrome = new Border { Child = topRoot };
        _outerChrome.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceBaseBrush"));
        Content = _outerChrome;

        ModalBlurHost.Register(this, _mainBlurGrid, _modalScrim, () => IsDarkTheme);

        Api.OnAuthRequired += () => Dispatcher.UIThread.Post(() => _ = LockAndShowLoginWindowAsync(callLogout: false));
        _clockTimer.Tick += (_, _) =>
        {
            if (!IsVisible || WindowState == WindowState.Minimized) return;
            _statusClockTxt.Text = DateTime.Now.ToString("MM/dd HH:mm:ss");
        };
        _clockTimer.Start();
        _pollTimer.Tick += async (_, _) =>
        {
            if (_pollInFlight) return;
            // 剃刀计划：隐藏在系统托盘或最小化时跳过重量级 3 路盯市与视图刷新，仅保留低功耗存活守护
            if (!IsVisible || WindowState == WindowState.Minimized) return;
            _pollInFlight = true;
            try
            {
                await RefreshHeartbeatAndTickerAsync();
                if (!_isLocked && IsVisible && _activeKey is not ("settings" or "research" or "trade"))
                    await RefreshCurrentViewAsync(silent: true);
            }
            finally { _pollInFlight = false; }
        };
        _pollTimer.Start();
        _toastTimer.Tick += (_, _) => { _toastTimer.Stop(); MotionEngine.PlayToastOut(_toastBorder); };
        _resizeGuardTimer.Tick += (_, _) =>
        {
            _resizeGuardTimer.Stop();
            SkiaResonanceCanvas.GlobalResizePaused = false;
            // 缩放结束后强制恢复根容器与当前视图可见性与重绘，彻底杜绝 WinUIComposition 缩放黑屏/界面消失
            _mainBlurGrid.Opacity = 1.0;
            _viewHost.Opacity = 1.0;
            if (_viewHost.Content is Control activeCtrl)
            {
                activeCtrl.Opacity = 1.0;
                activeCtrl.InvalidateMeasure();
                activeCtrl.InvalidateVisual();
            }
            if (_notifOpen)
                PositionNotificationPanel();
            InvalidateVisual();
        };
        PropertyChanged += (_, ev) =>
        {
            if (ev.Property == ClientSizeProperty || ev.Property == BoundsProperty)
            {
                ApplyResponsiveChromeLayout(ClientSize.Width > 0 ? ClientSize.Width : Bounds.Width);
                if (_notifOpen) PositionNotificationPanel();
                // 高速拖拽缩放期间 120ms 防抖暂停高频 3D 帧，避免 SwapChain 竞争导致界面消失
                SkiaResonanceCanvas.GlobalResizePaused = true;
                _resizeGuardTimer.Stop();
                _resizeGuardTimer.Start();
            }
            else if (ev.Property == WindowStateProperty && WindowState != WindowState.Minimized)
            {
                Dispatcher.UIThread.Post(() =>
                {
                    SkiaResonanceCanvas.GlobalResizePaused = false;
                    _mainBlurGrid.Opacity = 1.0;
                    _viewHost.Opacity = 1.0;
                    if (_viewHost.Content is Control c) { c.Opacity = 1.0; c.InvalidateVisual(); }
                    ApplyResponsiveChromeLayout(ClientSize.Width > 0 ? ClientSize.Width : Bounds.Width);
                }, DispatcherPriority.Render);
            }
        };

        PointerPressed += (_, e) =>
        {
            if (_searchPopup.IsOpen && e.Source is Visual v && !IsDescendantOf(v, _topSearchBorder))
                CloseSearchDrop();
        };
        KeyDown += MainWindow_KeyDown;
        Opened += MainWindow_Opened;
        Closing += (_, e) =>
        {
            if (!_forceExit)
            {
                e.Cancel = true;
                _ = HandleCloseRequestedAsync();
            }
        };
    }

    private void ApplyResponsiveChromeLayout(double width)
    {
        if (width <= 0) return;
        bool compactTop = width < 1420;
        bool ultraCompact = width < 1260;
        foreach (var lbl in _compactTopBarLabels)
            lbl.IsVisible = !compactTop;
        if (_brandPreviewBadge != null)
            _brandPreviewBadge.IsVisible = !ultraCompact;
        if (_topSearchBorder != null)
            _topSearchBorder.Width = ultraCompact ? 168 : (compactTop ? 206 : 256);
    }

    private static bool IsDescendantOf(Visual node, Visual ancestor)
    {
        Visual? cur = node;
        while (cur != null)
        {
            if (ReferenceEquals(cur, ancestor)) return true;
            cur = cur.Parent as Visual;
        }
        return false;
    }

    private void MainWindow_Opened(object? sender, EventArgs e)
    {
        _ = RunMainWindowOpenedAsync();
    }

    private async Task RunMainWindowOpenedAsync()
    {
        try
        {
            await RunMainWindowOpenedCoreAsync();
        }
        catch (Exception ex)
        {
            App.LogCrash("MainWindowOpened", ex);
            ShowToast(LocaleService.T($"窗口初始化异常：{ex.Message}", $"Window init error: {ex.Message}"), "error");
        }
    }

    private async Task RunMainWindowOpenedCoreAsync()
    {
        MemoryRazorService.MarkMilestone("MainWindowOpened");
        if (_initialThemeDark.HasValue) IsDarkTheme = _initialThemeDark.Value;
        ApplyTheme(IsDarkTheme, persist: _initialThemeDark.HasValue);
        if (!string.IsNullOrWhiteSpace(_initialUiMode))
            ApplyUiMode(_initialUiMode);

        // 剃刀计划：冷启仅实例化默认首屏视图（总览 HomeView 为第一首屏，其余按需懒加载）
        string bootKey = string.IsNullOrWhiteSpace(_initialViewKey) ? "home" : _initialViewKey;
        _activeKey = bootKey;
        var bootView = GetOrCreateView(bootKey);
        if (bootView is HomeView hvBoot) hvBoot.HydrateFromCacheSync();
        _viewHost.Content = bootView;
        ApplyFontSettings(FontManagerService.CurrentFontPreset, FontManagerService.CurrentRenderMode, persist: false);
        BuildQuickSearchItems();
        SelectNavVisuals(bootKey, animateIcon: false);
        MemoryRazorService.MarkMilestone("FirstFrameMounted");

        LocaleService.LanguageChanged += _ => Dispatcher.UIThread.Post(() =>
        {
            LocaleService.ApplyToTree(this);
            foreach (var v in _views.Values)
            {
                if (v is Visual vis) LocaleService.ApplyToTree(vis);
            }
            if (_views.TryGetValue("home", out var hv) && hv is HomeView hvObj)
                hvObj.OnLocaleChanged();
            if (_views.TryGetValue("trade", out var tv) && tv is TradeView tvObj)
                tvObj.OnLocaleChanged();
            if (_views.TryGetValue("prediction", out var pv) && pv is PredictionView pvObj)
                pvObj.OnLocaleChanged();
            if (_views.TryGetValue("settings", out var sv) && sv is SettingsView svObj)
                svObj.OnLocaleChanged();
            RefreshNotificationCenterUi(forceListRebuild: true);
            LocaleService.ApplyToTree(_notifPanelBorder);
            if (_miniTicker is Visual mtVis)
                LocaleService.ApplyToTree(mtVis);
        });
        if (!LocaleService.IsDefaultChinese)
            LocaleService.ApplyToTree(this);

        bool ok = _preBackendReady;
        if (!ok)
        {
            SetGlobalBusy(true, LocaleService.T("连接本地 PrismQuant 引擎…", "Connecting local PrismQuant engine..."));
            var status = await Backend.EnsureReadyAsync();
            ok = status.Ready;
            SetGlobalBusy(false, null);
        }
        UpdateBackendBadge(ok);

        if (ok)
        {
            ApiResult auth = new() { Ok = true };
            if (!_preAuthenticated)
            {
                auth = await Api.GetAsync("/api/auth/status", suppressAuthEvent: true);
                bool needLogin = auth.Ok && auth.Data.GetBool("enabled") && !auth.Data.GetBool("authenticated");
                if (needLogin)
                {
                    await LockAndShowLoginWindowAsync(callLogout: false);
                    return;
                }
            }

            // 剃刀计划：将渠道同步、心跳与首页刷新并行触发（Single-Flight 自动合并重复 GET），告别串行瀑布等待！
            var tCfg = SyncInitialVenueConfigAsync();
            RefreshNotificationCenterUi();
            NotificationCenterService.Push("工作台已连接", "本地 8770 量化引擎与实时行情通道已上线", "system", "ok", dedupKey: "boot:online", dedupSeconds: 300);
            Guardian.Start();
            _sse.Start();
            _warmup.StartOnce();
            if (TrayHostService.AutoShowMiniTicker) ToggleMiniTicker(true);

            await Task.WhenAll(tCfg, RefreshHeartbeatAndTickerAsync(), RefreshCurrentViewAsync(silent: true));
            if (_engineDrawer != null) _ = _engineDrawer.RefreshAsync(silent: true);
            MemoryRazorService.MarkMilestone("HomeLiveSynced", flushToDisk: true);

            if (FirstRunDetector.LoadPreferences().Completed)
                _onboardingChecked = true;
            if (!_onboardingChecked && auth.Ok && auth.Data.ValueKind == System.Text.Json.JsonValueKind.Object && auth.Data.GetBool("should_show_onboarding"))
            {
                _onboardingChecked = true;
                _ = ShowOnboardingWizardAsync(0);
            }
        }
        else
        {
            Guardian.Start();
            MemoryRazorService.MarkMilestone("OfflineBootReady", flushToDisk: true);
            ShowToast(LocaleService.T("后端暂未就绪，桌面端已独立启动并在后台自动拉起引擎与看板", "Backend offline; desktop started independently and is auto-healing engine in background"), "warn");
        }
    }

    private async Task SyncInitialVenueConfigAsync()
    {
        try
        {
            var setRes = await Api.GetAsync("/api/settings", suppressAuthEvent: true, timeoutSec: 8);
            if (!setRes.Ok) return;
            var cfg0 = setRes.Data.GetObj("config").ValueKind == System.Text.Json.JsonValueKind.Object ? setRes.Data.GetObj("config") : setRes.Data;
            string v0 = cfg0.GetStr("venue", "broker");
            string cv0 = cfg0.GetStr("crypto_venue");
            if (v0 is "schwab" or "ibkr" or "alpaca" or "tradier" or "moomoo") _host.ActiveTradfiVenue = v0;
            if (!string.IsNullOrWhiteSpace(cv0)) _host.ActiveCryptoVenue = cv0;
            else if (v0 is "binance" or "bybit" or "okx" or "bitget" or "gateio" or "kucoin" or "hyperliquid") _host.ActiveCryptoVenue = v0;
            string proxyUrl = cfg0.GetStr("proxy_url", "http_proxy", "https_proxy");
            if (!string.IsNullOrWhiteSpace(proxyUrl))
                BackendEndpointService.SetProxyUrl(proxyUrl);
        }
        catch { }
    }

    /// <summary>剃刀计划 · 按需懒加载视图工厂：冷启仅创建首页，其余重型工作区首次点击时毫秒级创建，并由 LRU 自动回收闲置重页。</summary>
    private IWorkstationView GetOrCreateView(string key)
    {
        string norm = (key ?? "home").Trim().ToLowerInvariant();
        string targetKey = norm is "live" or "terminal" or "engine" or "mission" or "market" or "trade" or "crypto" or "research" or "prediction" or "risk" or "journal" or "settings" ? norm : "home";
        if (_views.TryGetValue(targetKey, out var cached))
        {
            TouchViewLru(targetKey);
            return cached;
        }

        IWorkstationView created = targetKey switch
        {
            "live" => new LivePositionsView(_host),
            "terminal" => new MarketTerminalView(_host),
            "engine" => new QuantEngineView(_host),
            "mission" => new LumenMissionControlView(_host, ToggleWallboardMode),
            "market" => new MarketView(_host),
            "trade" => new TradeView(_host),
            "crypto" => new CryptoView(_host),
            "research" => new ResearchView(_host),
            "prediction" => new PredictionView(_host),
            "risk" => new RiskVaultView(_host),
            "journal" => new JournalView(_host),
            "settings" => new SettingsView(_host),
            _ => new HomeView(_host),
        };
        _views[targetKey] = created;
        TouchViewLru(targetKey);

        // 首次构建即同步当前主题、亚克力、字体与语言，零闪烁
        bool glass = NativeWindowChrome.ParseBackdrop(BackdropMode) is WindowBackdropKind.Acrylic or WindowBackdropKind.Mica;
        string cssFont = FontManagerService.ResolveCssFontFamily(FontManagerService.CurrentFontPreset);
        try
        {
            switch (created)
            {
                case HomeView h: h.ApplyTheme(!IsDarkTheme, glass); h.ApplyFont(cssFont); break;
                case MarketView m: m.ApplyTheme(!IsDarkTheme, glass); m.ApplyFont(cssFont); break;
                case TradeView t: t.ApplyTheme(!IsDarkTheme, glass); t.ApplyFont(cssFont); break;
                case CryptoView c: c.ApplyTheme(!IsDarkTheme, glass); c.ApplyFont(cssFont); break;
                case ResearchView r: r.ApplyTheme(!IsDarkTheme, glass); r.ApplyFont(cssFont); break;
                case RiskVaultView rk: rk.ApplyTheme(!IsDarkTheme, glass); break;
                case LumenMissionControlView ms: ms.ApplyTheme(!IsDarkTheme); break;
            }
            if (!LocaleService.IsDefaultChinese && created is Visual vis)
            {
                LocaleService.ApplyToTree(vis);
                if (created is SettingsView sv) sv.OnLocaleChanged();
                else if (created is TradeView tv) tv.OnLocaleChanged();
                else if (created is PredictionView pv) pv.OnLocaleChanged();
            }
        }
        catch { }

        return created;
    }

    private const string AppearanceConfigFile = "desktop_appearance.json";

    private void LoadAppearancePrefs()
    {
        // 机构级桌面端统一深色碳墨毛玻璃视觉体系（已移除浅色主题）
        IsDarkTheme = true;
        try
        {
            string? raw = DesktopPaths.TryReadConfigText(AppearanceConfigFile);
            if (!string.IsNullOrWhiteSpace(raw))
            {
                using var doc = System.Text.Json.JsonDocument.Parse(raw);
                var r = doc.RootElement;
                if (r.TryGetProperty("backdrop_mode", out var bm) && bm.ValueKind == System.Text.Json.JsonValueKind.String)
                {
                    string v = (bm.GetString() ?? "acrylic").Trim().ToLowerInvariant();
                    BackdropMode = v is "acrylic" or "mica" or "solid" ? v : "acrylic";
                }
                return;
            }
        }
        catch { }
        try
        {
            using var key = Registry.CurrentUser.OpenSubKey(DesktopPrefRegPath, writable: false);
            if (key == null) return;
            string bm = key.GetValue("BackdropMode")?.ToString()?.Trim().ToLowerInvariant() ?? "acrylic";
            BackdropMode = bm is "acrylic" or "mica" or "solid" ? bm : "acrylic";
        }
        catch { }
    }

    private void SaveAppearancePrefs()
    {
        DesktopPaths.WriteJsonAtomic(AppearanceConfigFile, new { theme_dark = IsDarkTheme, backdrop_mode = BackdropMode }, indented: false);
        try
        {
            using var key = Registry.CurrentUser.CreateSubKey(DesktopPrefRegPath, writable: true);
            key?.SetValue("ThemeDark", IsDarkTheme ? 1 : 0, RegistryValueKind.DWord);
            key?.SetValue("BackdropMode", BackdropMode, RegistryValueKind.String);
        }
        catch { }
    }

    private void ToggleMaximize()
    {
        WindowState = WindowState == WindowState.Maximized ? WindowState.Normal : WindowState.Maximized;
    }

    // ─── 主题、Win11 亚克力材质与字体三引擎热切 ─────────────────────────

    public void ApplyFontSettings(string fontPreset, string renderMode, bool persist = true)
    {
        string cssFont = FontManagerService.Apply(fontPreset, renderMode, persist);
        try { if (_views.TryGetValue("home", out var hv) && hv is HomeView h) h.ApplyFont(cssFont); } catch { }
        try { if (_views.TryGetValue("market", out var mv) && mv is MarketView m) m.ApplyFont(cssFont); } catch { }
        try { if (_views.TryGetValue("trade", out var tv) && tv is TradeView t) t.ApplyFont(cssFont); } catch { }
        try { if (_views.TryGetValue("crypto", out var cv) && cv is CryptoView c) c.ApplyFont(cssFont); } catch { }
        try { if (_views.TryGetValue("research", out var rv) && rv is ResearchView r) r.ApplyFont(cssFont); } catch { }
    }

    public void ApplyBackdrop(string mode, bool persist = true)
    {
        string norm = (mode ?? "acrylic").Trim().ToLowerInvariant();
        if (norm is not ("acrylic" or "mica" or "solid")) norm = "acrylic";
        BackdropMode = norm;
        if (persist) SaveAppearancePrefs();
        ApplyTheme(IsDarkTheme, persist: false);
    }

    public void ApplyTheme(bool dark, bool persist = true)
    {
        IsDarkTheme = true;
        dark = true;
        if (persist) SaveAppearancePrefs();

        var backdropKind = NativeWindowChrome.ParseBackdrop(BackdropMode);
        bool glass = backdropKind is WindowBackdropKind.Acrylic or WindowBackdropKind.Mica;

        if (Application.Current != null)
        {
            Application.Current.RequestedThemeVariant = dark ? ThemeVariant.Dark : ThemeVariant.Light;
            var res = Application.Current.Resources;
            if (dark)
            {
                // 深色通透真·亚克力毛玻璃（对标椒盐音乐 Fluent 2：30% 基底 + 35% 磨砂卡，叠加约 54% 既透出壁纸光影又保持文字 ≥8:1 清晰度）
                res["SurfaceBaseBrush"] = new SolidColorBrush(glass ? Color.FromArgb(0x4C, 0x0E, 0x11, 0x18) : Color.FromRgb(0x14, 0x16, 0x1D));
                res["SurfaceSidebarBrush"] = new SolidColorBrush(glass ? Color.FromArgb(0x64, 0x0B, 0x0E, 0x16) : Color.FromRgb(0x11, 0x13, 0x19));
                res["SurfaceCardBrush"] = new SolidColorBrush(glass ? Color.FromArgb(0x5A, 0x17, 0x1C, 0x28) : Color.FromRgb(0x1E, 0x22, 0x2C));
                res["SurfaceElevatedBrush"] = new SolidColorBrush(glass ? Color.FromArgb(0x74, 0x20, 0x27, 0x36) : Color.FromRgb(0x27, 0x2D, 0x3A));
                res["SurfaceSubtleBrush"] = new SolidColorBrush(glass ? Color.FromArgb(0x42, 0x12, 0x16, 0x22) : Color.FromRgb(0x18, 0x1B, 0x24));
                res["SurfaceDialogBrush"] = new SolidColorBrush(Color.FromArgb(0xEE, 0x15, 0x1A, 0x24));
                res["SurfacePopupGlassBrush"] = new SolidColorBrush(glass ? Color.FromArgb(0x7A, 0x15, 0x1B, 0x27) : Color.FromRgb(0x1A, 0x1F, 0x29));
                res["BorderSubtleBrush"] = new SolidColorBrush(glass ? Color.FromArgb(0x26, 0xFF, 0xFF, 0xFF) : Color.FromRgb(0x2B, 0x31, 0x3E));
                res["BorderHoverBrush"] = new SolidColorBrush(glass ? Color.FromArgb(0x44, 0xFF, 0xFF, 0xFF) : Color.FromRgb(0x3F, 0x47, 0x58));
                res["BorderStrongBrush"] = new SolidColorBrush(glass ? Color.FromArgb(0x3A, 0xFF, 0xFF, 0xFF) : Color.FromRgb(0x38, 0x40, 0x50));
                res["TextPrimaryBrush"] = new SolidColorBrush(Color.FromRgb(0xF8, 0xFA, 0xFC));
                res["TextSecondaryBrush"] = new SolidColorBrush(Color.FromRgb(0xD5, 0xDF, 0xEC));
                res["TextMutedBrush"] = new SolidColorBrush(Color.FromRgb(0x9C, 0xAC, 0xC2));
                res["AccentBlueBrush"] = new SolidColorBrush(Color.FromRgb(0x3B, 0x82, 0xF6));
                res["AccentBlueTextBrush"] = new SolidColorBrush(Color.FromRgb(0x60, 0xA5, 0xFA));
                res["AccentBlueBgBrush"] = new SolidColorBrush(Color.FromArgb(0x2A, 0x60, 0xA5, 0xFA));
                res["GainBrush"] = new SolidColorBrush(Color.FromRgb(0x22, 0xC5, 0x5E));
                res["LossBrush"] = new SolidColorBrush(Color.FromRgb(0xEF, 0x44, 0x44));
            }
            else
            {
                // 浅色真·冰雾亚克力：24% 透亮冷雾玻璃底 + 51% 晶莹磨砂白卡 + 深墨高对比字体
                res["SurfaceBaseBrush"] = new SolidColorBrush(glass ? Color.FromArgb(0x3C, 0xDE, 0xE7, 0xF4) : Color.FromRgb(0xF1, 0xF5, 0xF9));
                res["SurfaceSidebarBrush"] = new SolidColorBrush(glass ? Color.FromArgb(0x58, 0xEF, 0xF4, 0xFA) : Color.FromRgb(0xF8, 0xFA, 0xFC));
                res["SurfaceCardBrush"] = new SolidColorBrush(glass ? Color.FromArgb(0x82, 0xFF, 0xFF, 0xFF) : Color.FromRgb(0xFF, 0xFF, 0xFF));
                res["SurfaceElevatedBrush"] = new SolidColorBrush(glass ? Color.FromArgb(0xA8, 0xFF, 0xFF, 0xFF) : Color.FromRgb(0xEE, 0xF2, 0xF6));
                res["SurfaceSubtleBrush"] = new SolidColorBrush(glass ? Color.FromArgb(0x52, 0xDC, 0xE6, 0xF2) : Color.FromRgb(0xF1, 0xF5, 0xF9));
                res["SurfaceDialogBrush"] = new SolidColorBrush(Color.FromArgb(0xF4, 0xFF, 0xFF, 0xFF));
                res["SurfacePopupGlassBrush"] = new SolidColorBrush(glass ? Color.FromArgb(0xA2, 0xF4, 0xF7, 0xFC) : Color.FromRgb(0xFF, 0xFF, 0xFF));
                res["BorderSubtleBrush"] = new SolidColorBrush(glass ? Color.FromArgb(0x28, 0x0F, 0x17, 0x2A) : Color.FromRgb(0xCB, 0xD5, 0xE1));
                res["BorderHoverBrush"] = new SolidColorBrush(glass ? Color.FromArgb(0x42, 0x0F, 0x17, 0x2A) : Color.FromRgb(0x94, 0xA3, 0xB8));
                res["BorderStrongBrush"] = new SolidColorBrush(glass ? Color.FromArgb(0x3A, 0x0F, 0x17, 0x2A) : Color.FromRgb(0x94, 0xA3, 0xB8));
                res["TextPrimaryBrush"] = new SolidColorBrush(Color.FromRgb(0x0F, 0x17, 0x2A));
                res["TextSecondaryBrush"] = new SolidColorBrush(Color.FromRgb(0x33, 0x41, 0x55));
                res["TextMutedBrush"] = new SolidColorBrush(Color.FromRgb(0x47, 0x55, 0x69));
                res["AccentBlueBrush"] = new SolidColorBrush(Color.FromRgb(0x1D, 0x4E, 0xD8));
                res["AccentBlueTextBrush"] = new SolidColorBrush(Color.FromRgb(0x1D, 0x4E, 0xD8));
                res["AccentBlueBgBrush"] = new SolidColorBrush(Color.FromArgb(0x1E, 0x1D, 0x4E, 0xD8));
                res["GainBrush"] = new SolidColorBrush(Color.FromRgb(0x15, 0x80, 0x3D));
                res["LossBrush"] = new SolidColorBrush(Color.FromRgb(0xDC, 0x26, 0x26));
            }
        }

        NativeWindowChrome.ApplyWin11Chrome(this, dark, backdropKind);
        UpdateNotifPanelTheme(dark);
        if (_notifOpen)
            PositionNotificationPanel();
        try { SkiaMarketGrid.SetGlobalTheme(!dark, glass); } catch { }
        try { if (_views.TryGetValue("home", out var hv) && hv is HomeView h) h.ApplyTheme(!dark, glass); } catch { }
        try { if (_views.TryGetValue("market", out var mv) && mv is MarketView m) m.ApplyTheme(!dark, glass); } catch { }
        try { if (_views.TryGetValue("trade", out var tv) && tv is TradeView t) t.ApplyTheme(!dark, glass); } catch { }
        try { if (_views.TryGetValue("crypto", out var cv) && cv is CryptoView c) c.ApplyTheme(!dark, glass); } catch { }
        try { if (_views.TryGetValue("research", out var rv) && rv is ResearchView r) r.ApplyTheme(!dark, glass); } catch { }
        try { if (_views.TryGetValue("risk", out var rkv) && rkv is RiskVaultView rk) rk.ApplyTheme(!dark, glass); } catch { }
        try { if (_views.TryGetValue("mission", out var msv) && msv is LumenMissionControlView ms) ms.ApplyTheme(!dark); } catch { }
    }

    // ─── 导航、全图标微动效与 CompactOverlay 抽屉 ────────────────────

    private static bool IsTopBarInteractiveTarget(Visual? src, Visual stopAt)
    {
        for (var cur = src; cur != null && !ReferenceEquals(cur, stopAt); cur = cur.GetVisualParent())
        {
            if (cur is Button || cur is TextBox || cur is ComboBox || cur is CheckBox || cur is ToggleSwitch)
                return true;
        }
        return false;
    }

    private void TouchViewLru(string targetKey)
    {
        if (string.Equals(targetKey, "home", StringComparison.OrdinalIgnoreCase)) return;
        var existing = _viewLru.Find(targetKey);
        if (existing != null) _viewLru.Remove(existing);
        _viewLru.AddFirst(targetKey);
    }

    private void EvictIdleViewsIfNeeded(string activeKey)
    {
        bool evicted = false;
        var node = _viewLru.Last;
        while (_viewLru.Count > MaxNonHomeCachedViews && node != null)
        {
            var prev = node.Previous;
            string k = node.Value;
            if (!string.Equals(k, "home", StringComparison.OrdinalIgnoreCase)
                && !string.Equals(k, activeKey, StringComparison.OrdinalIgnoreCase))
            {
                if (_views.TryGetValue(k, out var view) && !ReferenceEquals(_viewHost.Content, view))
                {
                    _viewLru.Remove(node);
                    _views.Remove(k);
                    if (view is IDisposable disp)
                    {
                        try { disp.Dispose(); } catch { }
                    }
                    evicted = true;
                }
            }
            node = prev;
        }
        if (evicted) MemoryRazorService.ScheduleIdleGc("view_lru_evict");
    }

    public void NavigateTo(string key)
    {
        string targetKey = key is "home" or "live" or "terminal" or "engine" or "mission" or "market" or "trade" or "crypto" or "research" or "prediction" or "risk" or "journal" or "settings" ? key : "home";
        bool samePage = string.Equals(_activeKey, targetKey, StringComparison.OrdinalIgnoreCase) && _viewHost.Content != null;
        _activeKey = targetKey;
        if (_navExpanded) SetNavDrawerOpen(false);
        SelectNavVisuals(targetKey, animateIcon: !samePage);
        var view = GetOrCreateView(targetKey);
        if (!samePage)
        {
            // 先同步预置首帧起点再挂载进 _viewHost，彻底杜绝第一帧闪现终点态再拉回起点的抽动
            if (view is Control preCtrl) MotionEngine.PreparePageEntrance(preCtrl);
            _viewHost.Content = view;
            if (view is Control ctrl) MotionEngine.PlayPageEntrance(ctrl);
            // 切走后再回收超出 LRU 上限的闲置重型视图（确保当前页已完成挂载）
            EvictIdleViewsIfNeeded(targetKey);
        }
        if (!LocaleService.IsDefaultChinese && view is Visual vis)
            Dispatcher.UIThread.Post(() => LocaleService.ApplyToTree(vis));
        // 切页始终走静默 SWR 后台刷新（所有视图已接入 PrismApiClient 全站统一 SWR 缓存），绝不显示阻塞转圈
        _ = RefreshCurrentViewAsync(silent: true);
    }

    public void NavigateToSettingsSection(string sectionKey)
    {
        NavigateTo("settings");
        if (GetOrCreateView("settings") is SettingsView sv) sv.SelectSection(sectionKey);
    }

    private void SelectNavVisuals(string key, bool animateIcon)
    {
        foreach (var (k, btn) in _navBtns)
            UiFactory.SetExclusiveClass(btn, "nav-item-active", "nav-item", k == key);
        foreach (var (k, btn) in _overlayNavBtns)
            UiFactory.SetExclusiveClass(btn, "set-nav-active", "set-nav", k == key);
        foreach (var (k, btn) in _perspectiveBtns)
        {
            bool active = string.Equals(k, key, StringComparison.OrdinalIgnoreCase);
            btn.Classes.Set("accent", active);
            btn.Background = active ? new SolidColorBrush(Color.Parse("#2563EB")) : Brushes.Transparent;
            btn.Foreground = active ? Brushes.White : UiFactory.ResBrush("TextMutedBrush", "#94A3B8");
        }
        if (animateIcon && _navIcons.TryGetValue(key, out var ico))
            MotionEngine.PlayIconMicroAnimation(ico, key);
        if (animateIcon && _navBtns.TryGetValue(key, out var navBtn))
            MotionEngine.PlayTactileSpring(navBtn);
    }

    private void ToggleNavExpand() => SetNavDrawerOpen(!_navExpanded);

    private void SetNavDrawerOpen(bool open)
    {
        if (_navExpanded == open) return;
        _navExpanded = open;
        if (open) RefreshNavDrawerBlur();
        MotionEngine.PlayDrawerSlide(_navOverlayDrawer, _navOverlayScrim, open, hiddenOffsetX: -220);
    }

    /// <summary>
    /// 局部真高斯近似毛玻璃（Win32 Screen DC 降采样 + 3-pass 纯托管可分离盒式模糊）：
    /// 严禁对含自定义 SKCanvas 的 _bodyGrid 调用 RenderTargetBitmap.Render（会引发渲染栈溢出崩溃）。
    /// </summary>
    private void RefreshNavDrawerBlur()
    {
        try
        {
            if (_navOverlayDrawer.IsVisible) return;
            double drawerW = _navOverlayDrawer.Width > 0 ? _navOverlayDrawer.Width : 210;
            double bodyH = _bodyGrid.Bounds.Height;
            if (bodyH < 40 || _bodyGrid.Bounds.Width < 80) return;

            var outWb = FrostedGlassCapture.CaptureBlurredRegion(this, _bodyGrid, 0, 0, drawerW, bodyH, blurRadius: 5, maxSampleSide: 180);
            if (outWb != null)
            {
                var old = _navDrawerBlurBmp;
                _navDrawerBlurBmp = outWb;
                _navDrawerBlurImg.Source = outWb;
                old?.Dispose();
            }
        }
        catch
        {
            // 回退到 Border 自身的深色磨砂半透明背景，绝不崩溃或白屏
        }
    }

    // ─── 登录流转、托盘、搜索、弹窗 ─────────────────────────────────

    private async Task LockAndShowLoginWindowAsync(bool callLogout)
    {
        if (_isLocked) return;
        _isLocked = true;
        CloseSearchDrop();
        if (callLogout) await Api.PostAsync("/api/auth/logout", suppressAuthEvent: true);

        Hide();
        var loginWin = new LoginWindow(Api, $"引擎 · {BackendStatusLabel} ({BackendEndpointService.CurrentBaseUrl})", _backendOnline);
        var tcs = new TaskCompletionSource<bool>();
        loginWin.Closed += (_, _) => tcs.TrySetResult(loginWin.Authenticated);
        loginWin.Show();
        bool ok = await tcs.Task;

        if (ok)
        {
            _isLocked = false;
            Show();
            Activate();
            if (_viewHost.Content == null && _views.TryGetValue(_activeKey, out var curV))
                _viewHost.Content = curV;
            ShowToast(LocaleService.T("已解锁 PrismQuant 量化工作站", "PrismQuant Workstation Unlocked"), "ok");
            await RefreshHeartbeatAndTickerAsync();
            await RefreshCurrentViewAsync();
            _warmup.StartOnce();
        }
        else
        {
            ExitCompletely();
        }
    }

    private void HandleCloseRequested() => _ = HandleCloseRequestedAsync();

    private async Task HandleCloseRequestedAsync()
    {
        if (_forceExit || _closePromptOpen) return;
        string mode = TrayHostService.CloseAction;
        if (string.Equals(mode, "tray", StringComparison.OrdinalIgnoreCase))
        {
            MinimizeToTrayWithNotice();
            return;
        }
        if (string.Equals(mode, "exit", StringComparison.OrdinalIgnoreCase))
        {
            ExitCompletely();
            return;
        }

        // 默认 ask 模式：弹出清晰原生确认弹窗，明确告知用户是「留存后台到系统托盘」还是「直接彻底退出」
        _closePromptOpen = true;
        try
        {
            var dlg = new CloseConfirmDialog(EngineGuardianService.Config.KeepEngineAliveOnExit);
            await ModalBlurHost.ShowDialogWithBlurAsync<CloseChoiceResult>(dlg, this);
            if (dlg.Choice == CloseChoiceResult.MinimizeToTray)
            {
                if (dlg.RememberChoice) TrayHostService.SetCloseAction("tray");
                MinimizeToTrayWithNotice();
            }
            else if (dlg.Choice == CloseChoiceResult.ExitCompletely)
            {
                if (dlg.RememberChoice) TrayHostService.SetCloseAction("exit");
                ExitCompletely();
            }
        }
        catch (Exception ex)
        {
            App.LogCrash("CloseConfirmDialog", ex);
        }
        finally
        {
            _closePromptOpen = false;
        }
    }

    public void MinimizeToTrayWithNotice()
    {
        ShowInTaskbar = false;
        Hide();
        // 剃刀计划：托盘驻留时暂停 1s 时钟渲染并温和回收未用物理内存页
        _clockTimer.Stop();
        MemoryRazorService.ScheduleTrayMemoryTrim();
        string title = LocaleService.T("PrismQuant 已留存在后台运行", "PrismQuant Minimized to System Tray");
        string msg = LocaleService.T("已最小化至右下角系统托盘继续守护引擎与盯盘，点击此处或托盘图标可随时恢复窗口。", "Running in the background with 24/7 Engine Guardian & alerts. Click here or the tray icon to restore.");
        App.ShowTrayBalloon(title, msg);
        TrayBalloonToast.ShowHint(title, msg, onClickRestore: RestoreFromTray);
    }

    public void ToggleMiniTicker(bool? show = null)
    {
        if (_miniTicker == null)
        {
            _miniTicker = new MiniTickerWindow(
                onRestoreMain: RestoreFromTray,
                onOpenSymbol: (mkt, sym) => OpenSymbolInTerminal(mkt, sym));
        }
        bool want = show ?? !_miniTicker.IsVisible;
        if (want)
        {
            _miniTicker.Show();
            _miniTicker.Activate();
        }
        else
        {
            _miniTicker.Hide();
        }
    }

    public void RestoreFromTray()
    {
        if (_isLocked) return;
        MemoryRazorService.CancelPendingTrim();
        ShowInTaskbar = true;
        Show();
        if (WindowState == WindowState.Minimized) WindowState = WindowState.Normal;
        if (!_clockTimer.IsEnabled) _clockTimer.Start();
        Activate();
    }

    public void ExitCompletely()
    {
        if (_forceExit) return;
        _forceExit = true;
        _clockTimer.Stop();
        _pollTimer.Stop();
        try { Guardian.Dispose(); } catch { }
        try { _hotkeys.Dispose(); } catch { }
        try { _spotlight?.Close(); } catch { }
        try { _copilotWin?.Hide(); } catch { }
        try { _sse.Dispose(); } catch { }
        try { _warmup.Dispose(); } catch { }
        try { _miniTicker?.Close(); } catch { }
        foreach (var tw in _tearOffWindows.Values.ToList()) { try { tw.Close(); } catch { } }
        _tearOffWindows.Clear();
        foreach (var v in _views.Values.ToList())
        {
            if (v is IDisposable disp)
            {
                try { disp.Dispose(); } catch { }
            }
        }
        _views.Clear();
        _viewLru.Clear();
        App.RemoveTrayIcon();
        try { Backend.Dispose(); } catch { }
        Close();
        if (Application.Current?.ApplicationLifetime is IClassicDesktopStyleApplicationLifetime d)
            d.Shutdown(0);
    }

    public async Task RestartBackendFromTrayAsync()
    {
        SetGlobalBusy(true, "重启托管后端…");
        try
        {
            var st = await Backend.RestartManagedAsync();
            UpdateBackendBadge(st.Ready);
            ShowToast(string.IsNullOrWhiteSpace(st.Message) ? st.LaunchSource : st.Message, st.Ready ? "ok" : "error");
            if (st.Ready)
            {
                await RefreshHeartbeatAndTickerAsync();
                await RefreshCurrentViewAsync(silent: true);
            }
        }
        finally { SetGlobalBusy(false, null); }
    }

    private async Task RefreshHeartbeatAndTickerAsync()
    {
        var sw = Stopwatch.StartNew();
        bool ok = await BackendHostService.ProbeHealthAsync(2500);
        sw.Stop();
        if (ok)
        {
            _consecutiveHealthMisses = 0;
            UpdateBackendBadge(true);
            _statusPingTxt.Text = LocaleService.Tr($"心跳 {sw.ElapsedMilliseconds}ms");
            Api.RecordExternalEnginePing(sw.ElapsedMilliseconds);
        }
        else
        {
            _consecutiveHealthMisses++;
            // 单次引擎繁忙抖动不立刻标红，连续 2 次探活失败才判定离线
            if (_consecutiveHealthMisses >= 2 || !_backendOnline)
            {
                UpdateBackendBadge(false);
                _statusPingTxt.Text = LocaleService.T("心跳 离线", "Ping Offline");
            }
            return;
        }

        if (_isLocked) return;
        // 三路实时心跳并行拉取（明确按美股主券商拉取 /api/status?venue=，彻底避免被加密账本污染）
        string usVenue = string.IsNullOrWhiteSpace(_host.ActiveTradfiVenue) ? "schwab" : _host.ActiveTradfiVenue;
        var tSt = Api.GetAsync($"/api/status?venue={Uri.EscapeDataString(usVenue)}", suppressAuthEvent: true, timeoutSec: 10);
        var tCr = Api.GetAsync("/api/crypto/omni", suppressAuthEvent: true, timeoutSec: 10);
        var tMtm = Api.GetAsync("/api/realtime/mtm?domain=tradfi", suppressAuthEvent: true, timeoutSec: 10);
        await Task.WhenAll(tSt, tCr, tMtm);
        var stRes = tSt.Result;
        var crRes = tCr.Result;
        var mtmRes = tMtm.Result;

        string realPhase = "";
        if (mtmRes.Ok)
        {
            var mtm0 = mtmRes.Data.GetObj("mtm");
            realPhase = mtm0.GetStr("market_session", "session_phase");
            if (string.IsNullOrEmpty(realPhase))
                realPhase = mtmRes.Data.GetStr("market_session", "session_phase");
        }
        if (stRes.Ok)
        {
            var st = stRes.Data.GetObj("status");
            var radar = stRes.Data.GetObj("risk_radar").GetObj("account");
            bool killedNow = stRes.Data.GetBool(false, "kill_switch") || st.GetBool(false, "kill_switch");
            if (_lastKillState.HasValue && _lastKillState.Value != killedNow)
            {
                NotificationCenterService.Push(
                    killedNow ? "风控急停已触发" : "风控急停已解除",
                    killedNow ? "系统已激活 Kill Switch，全部开仓委托已拦截。" : "系统已恢复正常巡航状态。",
                    "risk",
                    killedNow ? "error" : "ok",
                    dedupKey: $"kill:{killedNow}",
                    dedupSeconds: 10);
            }
            _lastKillState = killedNow;

            int posCntNow = st.TryProp("positions", out var posMapNow) && posMapNow.ValueKind == JsonValueKind.Object ? posMapNow.EnumerateObject().Count() : 0;
            if (_lastTradfiPosCount >= 0 && _lastTradfiPosCount != posCntNow)
            {
                NotificationCenterService.Push(
                    "美股组合持仓变动",
                    $"当前美股活跃持仓由 {_lastTradfiPosCount} 笔变更为 {posCntNow} 笔。",
                    "trade",
                    "info",
                    dedupKey: $"uspos:{posCntNow}",
                    dedupSeconds: 30);
            }
            _lastTradfiPosCount = posCntNow;

            if (string.IsNullOrEmpty(realPhase))
                realPhase = st.GetStr("market_session", "session_phase");
            if (string.IsNullOrEmpty(realPhase))
                realPhase = stRes.Data.GetObj("risk_overview").GetStr("session_phase");
            double eq = st.GetNum("equity", 0);
            double radarEq = radar.GetNum("liquidation_value_usd", 0);
            string modeTag = stRes.Data.GetPathStr("paper", "system", "execution_mode").Equals("live", StringComparison.OrdinalIgnoreCase) ? "实盘" : "模拟盘";
            if (_host.PrivacyMasked)
            {
                _tickerEquityTxt.Text = LocaleService.T("美股 •••••• · 嘉信 ••••••", "US •••••• · Schwab ••••••");
            }
            else if (radarEq > 0)
            {
                MotionEngine.AnimateNumericValue(_tickerEquityTxt, radarEq, v => LocaleService.Tr($"美股{modeTag} ${eq:N2} · 嘉信 ${v:N2}"));
            }
            else if (eq > 0)
            {
                MotionEngine.AnimateNumericValue(_tickerEquityTxt, eq, v => LocaleService.Tr($"美股{modeTag} ${v:N2}"));
            }
            _miniTicker?.UpdateEquity(radarEq > 0 ? radarEq : eq, _backendOnline);
        }
        {
            string pNorm = (realPhase ?? "").Trim().ToLowerInvariant();
            if (string.IsNullOrEmpty(pNorm) || pNorm is "unknown" or "offline")
                pNorm = GetFallbackUsSessionPhase();
            string phaseCn = pNorm switch
            {
                "regular" or "rth" or "open" => "美股盘中",
                "pre_market" or "premarket" or "pre" => "美股盘前",
                "after_hours" or "afterhours" or "post" => "美股盘后",
                "overnight" or "night" or "23h" => "23h 夜盘",
                "maintenance" => "清算维护",
                _ => "美股休市",
            };
            _tickerMarketTxt.Text = LocaleService.Tr($"{phaseCn} · {BackendStatusLabel}");
        }
        if (crRes.Ok)
        {
            var ax = crRes.Data.GetObj("alpha_x");
            double axEq = ax.GetNum("equity_usd", 0);
            double dd = ax.GetNum("current_drawdown_pct", 0);
            if (_host.PrivacyMasked)
            {
                _tickerCryptoTxt.Text = "Alpha-X ••••••";
            }
            else if (axEq > 0)
            {
                MotionEngine.AnimateNumericValue(_tickerCryptoTxt, axEq, v => LocaleService.Tr($"Alpha-X ${v:N2} (回撤 {dd:F2}%)"));
            }
            var scanRows = crRes.Data.GetObj("scan").GetArr("rows");
            if (scanRows.Count == 0) scanRows = crRes.Data.GetArr("scan_rows");
            if (scanRows.Count == 0) scanRows = crRes.Data.GetArr("opportunities");
            foreach (var r in scanRows)
            {
                string s = r.GetStr("symbol").ToUpperInvariant();
                double px = r.GetDbl("mark_price", r.GetDbl("price", r.GetDbl("last_price")));
                double pct = r.GetDbl("change_24h_pct", r.GetDbl("ret_24h_pct", r.GetDbl("change_pct")));
                if (px > 0)
                {
                    PriceAlertService.EvaluateQuote("crypto", s, px, pct);
                    if (s is "BTCUSDT" or "ETHUSDT")
                    {
                        string pxStr = px >= 1000 ? $"{px:N0}" : $"{px:N2}";
                        string chgStr = $"{(pct >= 0 ? "+" : "")}{pct:F2}%";
                        _miniTicker?.UpdateQuote(s, pxStr, chgStr, pct >= 0);
                    }
                }
            }
        }
        if (mtmRes.Ok)
        {
            var mtm = mtmRes.Data.GetObj("mtm");
            var quotes = mtm.GetObj("quotes");
            if (quotes.ValueKind == System.Text.Json.JsonValueKind.Object)
            {
                foreach (var kv in quotes.EnumerateObject())
                {
                    double qpx = kv.Value.GetDbl("price", kv.Value.GetDbl("last"));
                    double qpct = kv.Value.GetDbl("change_pct", kv.Value.GetDbl("pct_change"));
                    if (qpx > 0) PriceAlertService.EvaluateQuote("tradfi", kv.Name, qpx, qpct);
                }
            }
            var idxList = mtm.GetArr("indices");
            var idxSpecs = new (string Sym, string Id)[] { ("QQQ", "nasdaq"), ("SPY", "sp500") };
            foreach (var (sym, id) in idxSpecs)
            {
                double px = 0, pct = 0;
                foreach (var it in idxList)
                {
                    if (string.Equals(it.GetStr("id"), id, StringComparison.OrdinalIgnoreCase)
                        || string.Equals(it.GetStr("etf_symbol"), sym, StringComparison.OrdinalIgnoreCase))
                    {
                        px = it.GetDbl("price", it.GetDbl("etf_price"));
                        pct = it.GetDbl("display_change_pct", it.GetDbl("etf_change_pct", it.GetDbl("change_pct")));
                        break;
                    }
                }
                if (px <= 0 && quotes.ValueKind == System.Text.Json.JsonValueKind.Object && quotes.TryGetProperty(sym, out var qObj))
                {
                    px = qObj.GetDbl("price", qObj.GetDbl("last"));
                    pct = qObj.GetDbl("change_pct", qObj.GetDbl("pct_change"));
                }
                if (px > 0)
                {
                    string pxStr = px >= 1000 ? $"{px:N1}" : $"{px:N2}";
                    string chgStr = $"{(pct >= 0 ? "+" : "")}{pct:F2}%";
                    _miniTicker?.UpdateQuote(sym, pxStr, chgStr, pct >= 0);
                }
            }
        }
    }

    private void ApplyGuardianBanner(GuardianStatusSnapshot snap)
    {
        bool showBanner = snap.Phase is GuardianPhase.Recovering or GuardianPhase.CircuitOpen or GuardianPhase.RemoteOffline;
        _guardianBanner.IsVisible = showBanner;
        if (showBanner)
        {
            _guardianBannerTitle.Text = LocaleService.Tr(snap.Headline);
            _guardianBannerSub.Text = LocaleService.Tr(snap.Detail);
            bool critical = snap.Phase is GuardianPhase.CircuitOpen or GuardianPhase.RemoteOffline;
            _guardianBanner.Background = new SolidColorBrush(Color.Parse(critical ? "#2AEF4444" : "#2AF59E0B"));
            _guardianBanner.BorderBrush = new SolidColorBrush(Color.Parse(critical ? "#55EF4444" : "#55F59E0B"));
            _guardianBannerTitle.Foreground = new SolidColorBrush(Color.Parse(critical ? "#FCA5A5" : "#FDE68A"));
        }
    }

    private async Task OnEngineGuardianRecoveredAsync(BackendStatusInfo info)
    {
        try
        {
            _guardianBanner.IsVisible = false;
            UpdateBackendBadge(true);
            await Api.EnsureCsrfTokenAsync(forceRefresh: true);
            _sse.Restart();
            NotificationCenterService.Push("桌面守护自愈成功", $"已自动恢复本地引擎与看板：{info.Message}", "system", "ok", dedupKey: "guardian:recovered", dedupSeconds: 20);
            ShowToast("桌面守护已自动恢复本地引擎与看板，数据流已无缝重连", "ok");
            await RefreshHeartbeatAndTickerAsync();
            await RefreshCurrentViewAsync(silent: true);
        }
        catch { }
    }

    private void OnBackendSseEvent(BackendStreamEvent ev)
    {
        _engineDrawer?.AppendStreamEvent(ev.EventType, ev.Data);
        Dispatcher.UIThread.Post(() =>
        {
            if (_isLocked) return;
            string kind = ev.EventType.ToLowerInvariant();
            if (kind.Contains("kill") || kind.Contains("risk") || kind.Contains("alert"))
            {
                string title = ev.Data.GetStrOr("title", "引擎实时告警");
                string msg = ev.Data.GetStrOr("message", ev.Data.GetStr("reason"));
                if (kind.Contains("kill")) AudioRadarService.PlayRiskSiren();
                if (!string.IsNullOrWhiteSpace(msg))
                    NotificationCenterService.Push(title, msg, "risk", kind.Contains("kill") ? "error" : "warn", dedupKey: $"sse:{kind}:{msg}", dedupSeconds: 15);
            }
            else if (kind.Contains("fill") || kind.Contains("order") || kind.Contains("trade"))
            {
                string sym = ev.Data.GetStr("symbol");
                string side = ev.Data.GetStr("side");
                if (!string.IsNullOrWhiteSpace(sym))
                {
                    AudioRadarService.PlayTradeFill();
                    NotificationCenterService.Push("实时成交通知", $"{side} {sym} 订单状态更新", "trade", "ok", dedupKey: $"sse:trade:{sym}:{side}", dedupSeconds: 10);
                }
            }
        });
    }

    private void UpdateBackendBadge(bool online)
    {
        _backendOnline = online;
        _healthDot.Fill = new SolidColorBrush(Color.Parse(online ? "#22C55E" : "#EF4444"));
        if (!online) _tickerMarketTxt.Text = LocaleService.T("后端离线 · 请检查 8770 端口", "Backend Offline · Check port 8770");
    }

    public async Task RefreshCurrentViewAsync(bool silent = false)
    {
        if (_isLocked || !_views.TryGetValue(_activeKey, out var view)) return;
        if (!silent) SetGlobalBusy(true, LocaleService.T("刷新数据…", "Refreshing..."));
        try
        {
            await view.RefreshAsync(silent);
            // 仅非简体中文模式才遍历翻译 UI 树，彻底消除默认模式下每 5 秒整棵 Visual Tree DFS 扫描卡顿！
            if (!LocaleService.IsDefaultChinese && view is Visual vis)
                LocaleService.ApplyToTree(vis);
        }
        catch (Exception ex) { ShowToast(LocaleService.T($"刷新失败：{ex.Message}", $"Refresh failed: {ex.Message}"), "error"); }
        finally { if (!silent) SetGlobalBusy(false, null); }
    }

    private void OpenSymbolInTerminal(string market, string symbol)
    {
        WorkspaceManagerService.BroadcastSymbol("red", market, symbol);
        NavigateTo("trade");
        if (GetOrCreateView("trade") is TradeView tv) tv.SelectMarketAndSymbol(market, symbol);
    }

    private void ShowWorkspaceMenu(Control anchor)
    {
        var items = new List<ActionMenuItem>
        {
            new("弹出独立副窗 · 图表与 EMS 下单台 (红组联动)", () => OpenTearOffModule("trade_desk", "独立交易执行台 (EMS)")),
            new("弹出独立副窗 · 美股期权链与 Greeks 曲面 (红组联动)", () => OpenTearOffModule("options_desk", "美股期权链 & IV Skew")),
            new("弹出独立副窗 · 组合风控 VaR 与实时对账中心", () => OpenTearOffModule("risk_desk", "组合风控 & 实时对账")),
            new("弹出独立副窗 · Multi-Pod 组合与 Execution Alpha/TCA", () => OpenTearOffModule("inst_research", "机构治理 · Multi-Pod & TCA")),
            new("弹出独立副窗 · Lumen Time-Machine 逐帧复盘影院", () => OpenTearOffModule("time_machine", "Lumen 逐帧复盘影院")),
            new("切换 F11 副屏大屏墙模式 (Wallboard)", ToggleWallboardMode),
            new("", null, IsSeparator: true),
        };
        foreach (var preset in WorkspaceManagerService.Presets)
        {
            var cap = preset;
            string mark = string.Equals(WorkspaceManagerService.ActivePreset, cap.Key, StringComparison.OrdinalIgnoreCase) ? "✓ " : "  ";
            items.Add(new($"{mark}工作区预设：{cap.Label}", () =>
            {
                WorkspaceManagerService.ApplyPreset(cap.Key);
                if (cap.PrimaryView == "trade") OpenSymbolInTerminal(cap.DefaultMarket, cap.DefaultSymbol);
                else NavigateTo(cap.PrimaryView);
                ShowToast($"已切换机构工作区预设：{cap.Label}", "ok");
            }));
        }
        UiFactory.ShowActionFlyout(anchor, items, PlacementMode.BottomEdgeAlignedRight);
    }

    public void OpenTearOffModule(string moduleKey, string title)
    {
        if (_tearOffWindows.TryGetValue(moduleKey, out var existing) && existing.IsVisible)
        {
            if (existing.WindowState == WindowState.Minimized) existing.WindowState = WindowState.Normal;
            existing.Activate();
            return;
        }

        Control content;
        Action<string, string>? linkHandler = null;
        switch (moduleKey)
        {
            case "options_desk":
                var opt = new PrismQuantDesktop.Views.Trade.OptionsChainPanel(_host);
                opt.ApplyTheme(!IsDarkTheme);
                _ = opt.LoadAsync("SPY");
                content = opt;
                linkHandler = (mkt, sym) => { if (mkt == "tradfi") _ = opt.LoadAsync(sym); };
                break;
            case "risk_desk":
                var rv = new RiskVaultView(_host);
                rv.ApplyTheme(!IsDarkTheme, BackdropMode != "solid");
                _ = rv.RefreshAsync(false);
                content = rv;
                break;
            case "inst_research":
                var ip = new PrismQuantDesktop.Views.Research.InstitutionalResearchPanel(_host);
                ip.ApplyTheme(!IsDarkTheme);
                _ = ip.RefreshAsync(false);
                content = ip;
                break;
            case "time_machine":
                var tm = new LumenTimeMachineControl(_host);
                tm.ApplyTheme(!IsDarkTheme, BackdropMode != "solid");
                _ = tm.LoadHistoryAsync(autoPlay: false);
                content = tm;
                break;
            default:
                var tv = new TradeView(_host);
                tv.ApplyTheme(!IsDarkTheme, BackdropMode != "solid");
                _ = tv.RefreshAsync(false);
                content = tv;
                linkHandler = (mkt, sym) => tv.SelectMarketAndSymbol(mkt, sym);
                break;
        }

        var win = new TearOffWindow(moduleKey, title, content, IsDarkTheme, BackdropMode, linkHandler);
        win.Closed += (_, _) => _tearOffWindows.Remove(moduleKey);
        _tearOffWindows[moduleKey] = win;
        win.Show();
        win.Activate();
    }

    private void ApplyUiMode(string mode)
    {
        bool isBeginner = string.Equals(mode, "beginner", StringComparison.OrdinalIgnoreCase);
        bool changed = !string.Equals(CurrentUiMode, isBeginner ? "beginner" : "dev", StringComparison.OrdinalIgnoreCase);
        CurrentUiMode = isBeginner ? "beginner" : "dev";
        MotionEngine.PlayBannerReveal(_beginnerBanner, isBeginner);
        if (changed && isBeginner)
        {
            ShowToast("已进入新手引导模式，已展开顶部引导条并启动 5 步配置向导", "ok");
            Dispatcher.UIThread.Post(() => _ = ShowOnboardingWizardAsync(0), DispatcherPriority.Background);
        }
        else if (changed)
        {
            ShowToast("已切换至专业量化模式", "ok");
        }
    }

    public void SetGlobalBusy(bool busy, string? text)
    {
        _busyBar.IsVisible = busy;
        _statusBusyTxt.Text = busy ? LocaleService.Tr(text ?? "处理中…") : "";
    }

    public void ShowToast(string message, string level = "ok")
    {
        _toastText.Text = LocaleService.Tr(message);
        _toastBorder.BorderBrush = new SolidColorBrush(Color.Parse(level == "error" ? "#EF4444" : "#3B82F6"));
        MotionEngine.PlayToastIn(_toastBorder);
        _toastTimer.Stop();
        _toastTimer.Start();
    }

    public void OpenKillDialog() => _ = OpenKillDialogAsync();

    public async Task OpenKillDialogAsync()
    {
        try
        {
            var dlg = new KillResumeDialog(Api, isKill: true);
            await ModalBlurHost.ShowDialogWithBlurAsync(dlg, this);
            if (dlg.Succeeded)
            {
                NotificationCenterService.Push("紧急停止已触发", "全部未成交开仓单已撤消，系统进入熔断保护。", "risk", "error");
                ShowToast("已触发紧急停止：全部未成交开仓单已撤消", "error");
                await RefreshCurrentViewAsync();
            }
        }
        catch (Exception ex) { App.LogCrash("OpenKillDialog", ex); }
    }

    public void OpenResumeDialog() => _ = OpenResumeDialogAsync();

    public async Task OpenResumeDialogAsync()
    {
        try
        {
            var dlg = new KillResumeDialog(Api, isKill: false);
            await ModalBlurHost.ShowDialogWithBlurAsync(dlg, this);
            if (dlg.Succeeded)
            {
                NotificationCenterService.Push("紧急停止已解除", "量化引擎已恢复正常监控与巡航。", "risk", "ok");
                ShowToast("已解除紧急停止状态", "ok");
                await RefreshCurrentViewAsync();
            }
        }
        catch (Exception ex) { App.LogCrash("OpenResumeDialog", ex); }
    }

    public void ToggleNotificationCenter()
    {
        if (_notifOpen) CloseNotificationCenter();
        else OpenNotificationCenter();
    }

    private void UpdateNotifPanelTheme(bool dark)
    {
        if (dark)
        {
            _notifPanelBorder.Background = new SolidColorBrush(Color.FromArgb(0xDC, 0x10, 0x16, 0x22));
            _notifPanelBorder.BorderBrush = new SolidColorBrush(Color.FromArgb(0x36, 0xFF, 0xFF, 0xFF));
            _notifPanelBorder.BoxShadow = BoxShadows.Parse("0 16 40 0 #75000000");
            _notifTint.Background = new LinearGradientBrush
            {
                StartPoint = new RelativePoint(0, 0, RelativeUnit.Relative),
                EndPoint = new RelativePoint(0, 1, RelativeUnit.Relative),
                GradientStops =
                {
                    new GradientStop(Color.FromArgb(0x88, 0x13, 0x19, 0x26), 0.0),
                    new GradientStop(Color.FromArgb(0xA4, 0x0D, 0x12, 0x1C), 1.0),
                },
            };
        }
        else
        {
            _notifPanelBorder.Background = new SolidColorBrush(Color.FromArgb(0xE8, 0xF4, 0xF7, 0xFC));
            _notifPanelBorder.BorderBrush = new SolidColorBrush(Color.FromArgb(0x2E, 0x0F, 0x17, 0x2A));
            _notifPanelBorder.BoxShadow = BoxShadows.Parse("0 14 34 0 #260F172A");
            _notifTint.Background = new LinearGradientBrush
            {
                StartPoint = new RelativePoint(0, 0, RelativeUnit.Relative),
                EndPoint = new RelativePoint(0, 1, RelativeUnit.Relative),
                GradientStops =
                {
                    new GradientStop(Color.FromArgb(0x9C, 0xF4, 0xF7, 0xFC), 0.0),
                    new GradientStop(Color.FromArgb(0xB8, 0xE7, 0xEE, 0xF7), 1.0),
                },
            };
        }
    }

    private (double Left, double Top, double Width, double MaxH) PositionNotificationPanel()
    {
        double rootW = _topRoot.Bounds.Width > 0 ? _topRoot.Bounds.Width : ClientSize.Width;
        double rootH = _topRoot.Bounds.Height > 0 ? _topRoot.Bounds.Height : ClientSize.Height;
        double panelW = 396;
        double bellRight = rootW - 220;
        double bellBottom = 38;
        var pt = _btnNotifBell.TranslatePoint(new Point(_btnNotifBell.Bounds.Width, _btnNotifBell.Bounds.Height), _topRoot);
        if (pt.HasValue)
        {
            bellRight = pt.Value.X;
            bellBottom = pt.Value.Y;
        }
        double left = Math.Clamp(bellRight - panelW + 34, 10, Math.Max(10, rootW - panelW - 12));
        double top = Math.Clamp(bellBottom + 6, 44, Math.Max(44, rootH - 140));
        double maxH = Math.Min(468, Math.Max(160, rootH - top - 16));

        _notifPanelBorder.Margin = new Thickness(left, top, 0, 0);
        _notifPanelBorder.MaxHeight = maxH;
        _notifBlurImg.Width = panelW - 2;
        _notifBlurImg.Height = 466;
        return (left, top, panelW, maxH);
    }

    /// <summary>
    /// 局部真高斯近似毛玻璃底图（Win32 Screen DC 降采样 + 3-pass 纯托管盒式模糊）：
    /// 严禁对含自定义 SKCanvas 的 _mainBlurGrid 调用 RenderTargetBitmap.Render（会引发渲染栈防护页耗尽崩溃）。
    /// 固定按 466px 高采样并由外层圆角容器裁剪，切换分类改变面板高度时毛玻璃光影 1:1 对齐零拉伸。
    /// </summary>
    private void RefreshNotificationPanelBlur(double left, double top, double panelW, double maxH)
    {
        try
        {
            if (_notifPanelBorder.IsVisible) return;
            double rootW = _mainBlurGrid.Bounds.Width;
            double rootH = _mainBlurGrid.Bounds.Height;
            if (rootW < 120 || rootH < 120) return;

            double imgW = Math.Max(64, panelW - 2);
            double imgH = 466;
            double capH = Math.Min(imgH, Math.Max(120, Math.Max(maxH, rootH - top - 1)));
            var outWb = FrostedGlassCapture.CaptureBlurredRegion(this, _mainBlurGrid, left + 1, top + 1, imgW, capH, blurRadius: 5, maxSampleSide: 160);
            if (outWb != null)
            {
                _notifBlurImg.Height = capH;
                var old = _notifBlurBmp;
                _notifBlurBmp = outWb;
                _notifBlurImg.Source = outWb;
                old?.Dispose();
            }
        }
        catch
        {
            // 回退到 Border 半透明纯色底，不崩不白屏
        }
    }

    private void OpenNotificationCenter()
    {
        CloseSearchDrop();
        NotificationCenterService.MarkAllRead();
        RefreshNotificationCenterUi(forceListRebuild: false);
        if (!LocaleService.IsDefaultChinese)
            LocaleService.ApplyToTree(_notifPanelBorder);

        bool wasHidden = !_notifPanelBorder.IsVisible;
        var (left, top, panelW, maxH) = PositionNotificationPanel();
        if (wasHidden)
        {
            _notifPanelBorder.Opacity = 0.0;
            _notifTranslate.Y = -10.0;
            _notifScale.ScaleX = 0.955;
            _notifScale.ScaleY = 0.955;
            RefreshNotificationPanelBlur(left, top, panelW, maxH);
            _notifOverlayScrim.IsVisible = true;
            _notifPanelBorder.IsVisible = true;
        }
        else
        {
            _notifOverlayScrim.IsVisible = true;
        }

        _notifOpen = true;
        RunNotifTransition(open: true);
    }

    private void CloseNotificationCenter()
    {
        if (!_notifOpen && !_notifPanelBorder.IsVisible) return;
        _notifOpen = false;
        _notifOverlayScrim.IsVisible = false;
        RunNotifTransition(open: false);
    }

    /// <summary>原生 VSync 120fps+ 丝滑展开/收起动画，代次号打断反转零跳帧、零 HWND 闪烁。</summary>
    private void RunNotifTransition(bool open)
    {
        int gen = ++_notifAnimGen;
        double startOp = _notifPanelBorder.Opacity;
        double startY = _notifTranslate.Y;
        double startS = _notifScale.ScaleX;
        double endOp = open ? 1.0 : 0.0;
        double endY = open ? 0.0 : -8.0;
        double endS = open ? 1.0 : 0.96;
        double durationMs = open ? 185.0 : 125.0;
        var sw = Stopwatch.StartNew();

        void Step(TimeSpan _)
        {
            if (gen != _notifAnimGen) return;
            double raw = Math.Clamp(sw.Elapsed.TotalMilliseconds / durationMs, 0.0, 1.0);
            double ease = open
                ? 1.0 - Math.Pow(1.0 - raw, 3.0) // CubicEaseOut
                : raw * raw * raw;                // CubicEaseIn

            _notifPanelBorder.Opacity = startOp + (endOp - startOp) * ease;
            _notifTranslate.Y = startY + (endY - startY) * ease;
            double sc = startS + (endS - startS) * ease;
            _notifScale.ScaleX = sc;
            _notifScale.ScaleY = sc;

            if (raw < 1.0)
            {
                RequestAnimationFrame(Step);
            }
            else if (!open)
            {
                _notifPanelBorder.IsVisible = false;
            }
        }

        RequestAnimationFrame(Step);
    }

    private void RefreshNotificationCenterUi() => RefreshNotificationCenterUi(forceListRebuild: false);

    private void RefreshNotificationCenterUi(bool forceListRebuild)
    {
        int unread = NotificationCenterService.UnreadCount;
        bool newArrived = unread > _lastUnreadNotifCount && unread > 0;
        _lastUnreadNotifCount = unread;
        _notifBadgeBorder.IsVisible = unread > 0;
        _notifBadgeTxt.Text = unread > 99 ? "99+" : unread.ToString();
        // DawnUI `01/bell-toggle`：新通知到达时铃铛物理阻尼摇摆 + 未读红点弹性弹出
        if (newArrived) MotionEngine.PlayBellRing(_notifBellIcon, _notifBadgeBorder);

        foreach (var (ck, btn) in _notifCatBtns)
            UiFactory.SetExclusiveClass(btn, "seg-active", "seg", string.Equals(ck, _activeNotifCat, StringComparison.OrdinalIgnoreCase));

        var items = NotificationCenterService.GetSnapshot(_activeNotifCat);
        string firstKey = items.Count > 0 ? $"{items[0].Id}:{items[0].CreatedAt.Ticks}" : "empty";
        string sig = $"{_activeNotifCat}|{LocaleService.CurrentLanguage}|{items.Count}|{firstKey}";
        if (!forceListRebuild && _notifListSp.Children.Count > 0 && string.Equals(sig, _lastNotifRenderSig, StringComparison.Ordinal))
            return;
        _lastNotifRenderSig = sig;

        _notifListSp.Children.Clear();
        if (items.Count == 0)
        {
            _notifListSp.Children.Add(new TextBlock
            {
                Text = LocaleService.T("当前分类暂无通知记录", "No notifications in this category"),
                FontSize = 12,
                Classes = { "muted" },
                HorizontalAlignment = HorizontalAlignment.Center,
                Margin = new Thickness(0, 28),
            });
            return;
        }

        foreach (var it in items.Take(40))
        {
            string accentHex = it.Level switch
            {
                "error" => "#EF4444",
                "warn" => "#F59E0B",
                "ok" => "#22C55E",
                _ => "#3B82F6",
            };
            string catLbl = it.Category switch
            {
                "trade" => LocaleService.T("交易", "Trade"),
                "risk" => LocaleService.T("风控", "Risk"),
                _ => LocaleService.T("系统", "System"),
            };
            var hdr = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*,Auto"), ColumnSpacing = 6 };
            hdr.Children.Add(UiFactory.Badge(catLbl, out _, accentHex, $"#24{accentHex.TrimStart('#')}"));
            var tTxt = new TextBlock { Text = LocaleService.Tr(it.Title), FontSize = 12, FontWeight = FontWeight.SemiBold, VerticalAlignment = VerticalAlignment.Center, TextTrimming = TextTrimming.CharacterEllipsis };
            var tsTxt = new TextBlock { Text = it.CreatedAt.ToString("HH:mm:ss"), FontSize = 10.5, Classes = { "caption", "mono" }, VerticalAlignment = VerticalAlignment.Center, Tag = "keep_locale" };
            Grid.SetColumn(tTxt, 1); Grid.SetColumn(tsTxt, 2);
            hdr.Children.Add(tTxt); hdr.Children.Add(tsTxt);

            var body = new StackPanel { Spacing = 4 };
            body.Children.Add(hdr);
            body.Children.Add(new TextBlock { Text = LocaleService.Tr(it.Message), FontSize = 11.5, Classes = { "muted" }, TextWrapping = TextWrapping.Wrap });

            var card = new Border
            {
                CornerRadius = new CornerRadius(8),
                BorderThickness = new Thickness(1),
                Padding = new Thickness(10, 8),
                Child = body,
            };
            card.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceCardBrush"));
            card.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));
            _notifListSp.Children.Add(card);
        }
    }

    public async Task ShowOnboardingWizardAsync(int startStep = 0)
    {
        try
        {
            CloseSearchDrop();
            var wiz = new OnboardingWindow(_host, startStep);
            await ModalBlurHost.ShowDialogWithBlurAsync(wiz, this);
            if (wiz.Completed)
            {
                ShowToast("出厂引导配置已完成", "ok");
                if (wiz.OpenManualAfter) NavigateToSettingsSection("manuals");
                else await RefreshCurrentViewAsync();
            }
        }
        catch (Exception ex)
        {
            App.LogCrash("ShowOnboardingWizard", ex);
            ShowToast($"打开新手引导向导失败：{ex.Message}", "error");
        }
    }

    public void ShowCodeDialog(string title, string code) => _ = ShowCodeDialogAsync(title, code);

    public async Task ShowCodeDialogAsync(string title, string code)
    {
        try
        {
            var dlg = new CodeViewerDialog(title, code);
            await ModalBlurHost.ShowDialogWithBlurAsync(dlg, this);
        }
        catch (Exception ex) { App.LogCrash("ShowCodeDialog", ex); }
    }

    // ─── 顶部内嵌精准搜索 ────────────────────────────────────────────

    private void BuildQuickSearchItems()
    {
        _searchItems =
        [
            new("NVDA", "英伟达 · 美股 K 线与嘉信 L1 报价", "美股", "IconTrade", "nvda nvidia 英伟达", () => OpenSymbolInTerminal("tradfi", "NVDA")),
            new("QQQ", "纳指 100 ETF · 美股 K 线", "美股", "IconTrade", "qqq nasdaq 纳指", () => OpenSymbolInTerminal("tradfi", "QQQ")),
            new("SPY", "标普 500 ETF · 美股 K 线", "美股", "IconTrade", "spy sp500 标普", () => OpenSymbolInTerminal("tradfi", "SPY")),
            new("MU", "美光科技 · 持仓标的 K 线", "美股", "IconTrade", "mu micron 美光", () => OpenSymbolInTerminal("tradfi", "MU")),
            new("AVGO", "博通 · 持仓标的 K 线", "美股", "IconTrade", "avgo broadcom 博通", () => OpenSymbolInTerminal("tradfi", "AVGO")),
            new("AAPL", "苹果 · 美股 K 线", "美股", "IconTrade", "aapl apple 苹果", () => OpenSymbolInTerminal("tradfi", "AAPL")),
            new("BTCUSDT", "比特币永续 · 实时 K 线与 L2 盘口", "加密", "IconCrypto", "btc btcusdt 比特币", () => OpenSymbolInTerminal("crypto", "BTCUSDT")),
            new("ETHUSDT", "以太坊永续 · 实时 K 线与 L2 盘口", "加密", "IconCrypto", "eth ethusdt 以太坊", () => OpenSymbolInTerminal("crypto", "ETHUSDT")),
            new("SOLUSDT", "Solana 永续 · 实时 K 线", "加密", "IconCrypto", "sol solusdt", () => OpenSymbolInTerminal("crypto", "SOLUSDT")),
            new("总览", "投资工作台、策略监控与市场脉冲", "Ctrl+1", "IconHome", "home 总览 首页 策略监控", () => NavigateTo("home")),
            new("市场", "美股三大指数、12大板块热力图与H19基本面", "Ctrl+2", "IconMarket", "market 市场 热力图 板块 指数 基本面", () => NavigateTo("market")),
            new("图表", "K 线图、MACD/RSI、盘口与下单", "Ctrl+3", "IconTrade", "trade 图表 k线 macd rsi 下单", () => NavigateTo("trade")),
            new("合约", "Alpha-X 净值、持仓与归因", "Ctrl+4", "IconCrypto", "crypto alpha 加密 合约", () => NavigateTo("crypto")),
            new("研究", "截面、因子、回测、策略与 AI 调度", "Ctrl+5", "IconResearch", "research 研究 因子 回测 llm", () => NavigateTo("research")),
            new("预测", "事件盘口卡片、持仓、套利与实盘门禁", "Ctrl+6", "IconPrediction", "prediction 预测 polymarket 套利", () => NavigateTo("prediction")),
            new("风控", "组合资产配置、风险归因与密钥金库", "Ctrl+7", "IconShield", "risk vault 风控 组合 归因 金库", () => NavigateTo("risk")),
            new("日志", "复现矩阵与系统事件流", "Ctrl+8", "IconJournal", "journal 日志 证据", () => NavigateTo("journal")),
            new("设置", "全部 15 项系统配置", "Ctrl+9", "IconSettings", "settings 设置 配置", () => NavigateTo("settings")),
            new("设置 · 美股券商设置", "Schwab 嘉信 / IBKR / Alpaca / Tradier 与美股行情源", "设置", "IconBank", "美股 券商 schwab 嘉信 ibkr alpaca tradier", () => NavigateToSettingsSection("tradfi-broker")),
            new("设置 · 加密市场交易平台设置", "Binance / Bybit / OKX / Bitget / Gate / KuCoin / HL", "设置", "IconCrypto", "加密 交易所 binance bybit okx bitget gate kucoin hyperliquid", () => NavigateToSettingsSection("crypto-exchange")),
            new("设置 · 预测市场设置", "Polymarket CLOB / Binance 预测轨道与凯利风控", "设置", "IconPrediction", "预测 市场 polymarket 币安 clob 凯利 私钥", () => NavigateToSettingsSection("prediction")),
            new("设置 · 模型网关", "Ollama / DeepSeek / OpenAI 模型与预算", "设置", "IconBrain", "llm 大模型 ollama deepseek", () => NavigateToSettingsSection("llm")),
            new("设置 · 策略与进化", "研究台自动进化开关与 CTA 参数", "设置", "IconSpark", "策略 自动进化 cta", () => NavigateToSettingsSection("strategy")),
            new("设置 · 交易风控 (18 项)", "持仓/止损/熔断/点差与扩展时段全参", "设置", "IconShield", "风控 止损 熔断 扩展时段", () => NavigateToSettingsSection("risk")),
            new("设置 · 加密合约参数", "逐仓杠杆/保本止损/追踪止盈/Maker", "设置", "IconCrypto", "合约 杠杆 maker alpha-x", () => NavigateToSettingsSection("crypto-ops")),
            new("设置 · 金库与登录安全", "PrismVault 解封/密封与管理员密码", "设置", "IconLock", "金库 vault 密码 安全", () => NavigateToSettingsSection("security-vault")),
            new("设置 · Agent 审批中心", "MCP 导出、插件脚手架与工具试跑", "设置", "IconBot", "agent mcp 插件 审批", () => NavigateToSettingsSection("agent-hub")),
            new("> 弹出独立副窗 · 美股期权链与 Greeks", "独立亚克力副窗，红组联动切标的", "多屏", "IconTrade", "options greeks iv skew 期权 副窗 多屏", () => OpenTearOffModule("options_desk", "美股期权链 & IV Skew")),
            new("> 弹出独立副窗 · 组合风控与实时对账", "独立亚克力副窗查看 VaR/CVaR 与对账", "多屏", "IconShield", "reconcile var cvar 风险 对账 副窗", () => OpenTearOffModule("risk_desk", "组合风控 & 实时对账")),
            new("> 弹出独立副窗 · Multi-Pod & TCA 治理台", "查看 HRP 蓝图、假说注册表与 TCA 执行", "多屏", "IconBank", "multipod tca hypothesis 机构 副窗", () => OpenTearOffModule("inst_research", "机构治理 · Multi-Pod & TCA")),
            new("> 打开通知中心", "查看实时成交、风控熔断与价格预警历史", "指令", "IconBell", "notif notification 通知 预警 消息", () => ToggleNotificationCenter()),
            new("> 启动 5 步出厂引导向导", "重跑开箱向导：运行模式、外观材质与首个策略", "向导", "IconSpark", "onboarding wizard 引导 出厂 向导 新手", () => _ = ShowOnboardingWizardAsync(0)),
            new("> 弹出 / 隐藏迷你悬浮盯盘条", "置顶亚克力实时行情浮窗", "指令", "IconTrade", "ticker mini 悬浮 盯盘条 置顶", () => ToggleMiniTicker()),
            new("> 呼出 Lumen AI Co-Pilot 指挥官", "居中可自由拖动的大模型对话与审批窗", "Ctrl+J", "IconBrain", "ai copilot 指挥官 诊断 对话", () => ToggleCopilotDrawer()),
            new("> 切换语言 / Switch Language", "支持 简体中文 / 繁體中文 / English / 日本語 / 한국어 / Deutsch / Français / Español", "指令", "IconGlobe", "lang language 英文 中文 繁体 日语 韩语 德语 法语 西班牙语 english chinese japanese korean german french spanish", () =>
            {
                var langs = LocaleService.SupportedLanguages;
                int idx = Array.FindIndex(langs, x => string.Equals(x.Code, LocaleService.CurrentLanguage, StringComparison.OrdinalIgnoreCase));
                var next = langs[(idx + 1) % langs.Length];
                LocaleService.SetLanguage(next.Code, true);
                ShowToast($"{next.NativeLabel} ({next.Code})");
            }),
            new("> 语言: 简体中文", "zh-CN", "语言", "IconGlobe", "zh-cn simplified chinese 简体中文", () => LocaleService.SetLanguage("zh-CN", true)),
            new("> 语言: 繁體中文", "zh-TW", "语言", "IconGlobe", "zh-tw traditional chinese 繁體中文 繁体", () => LocaleService.SetLanguage("zh-TW", true)),
            new("> Language: English", "en-US", "语言", "IconGlobe", "en-us english 英文 英语", () => LocaleService.SetLanguage("en-US", true)),
            new("> 言語: 日本語", "ja-JP", "语言", "IconGlobe", "ja-jp japanese 日本語 日语", () => LocaleService.SetLanguage("ja-JP", true)),
            new("> 언어: 한국어", "ko-KR", "语言", "IconGlobe", "ko-kr korean 한국어 韩语", () => LocaleService.SetLanguage("ko-KR", true)),
            new("> Sprache: Deutsch", "de-DE", "语言", "IconGlobe", "de-de german deutsch 德语", () => LocaleService.SetLanguage("de-DE", true)),
            new("> Langue: Français", "fr-FR", "语言", "IconGlobe", "fr-fr french francais 法语", () => LocaleService.SetLanguage("fr-FR", true)),
            new("> Idioma: Español", "es-ES", "语言", "IconGlobe", "es-es spanish espanol 西班牙语", () => LocaleService.SetLanguage("es-ES", true)),
            new("> 最小化到系统托盘后台运行", "隐藏主窗并弹出托盘提示，量化引擎继续后台驻留", "指令", "IconServer", "tray 托盘 后台 隐藏", () => MinimizeToTrayWithNotice()),
            new("> 紧急停止全部交易", "打开 Kill Switch 撤销活动开仓单", "Alt+Shift+K", "IconKill", "kill stop 紧急停止 熔断", () => OpenKillDialog()),
        ];
    }

    private void FocusTopSearch()
    {
        if (_isLocked) return;
        _topSearchBox.Focus();
        _topSearchBox.SelectAll();
        OpenSearchDrop(_topSearchBox.Text ?? "");
    }

    private void OpenSearchDrop(string query)
    {
        string q = query.Trim();
        var matched = string.IsNullOrEmpty(q)
            ? _searchItems.Take(10).ToList()
            : _searchItems.Where(i =>
                i.Title.Contains(q, StringComparison.OrdinalIgnoreCase)
                || i.Subtitle.Contains(q, StringComparison.OrdinalIgnoreCase)
                || i.Keywords.Contains(q, StringComparison.OrdinalIgnoreCase)).Take(10).ToList();

        string upper = q.ToUpperInvariant().Replace("/", "").Replace("-", "");
        if (!string.IsNullOrEmpty(upper) && upper.Length is >= 1 and <= 12 && upper.All(char.IsLetterOrDigit))
        {
            if (!matched.Any(m => string.Equals(m.Title, upper, StringComparison.OrdinalIgnoreCase)))
            {
                bool looksCrypto = upper.EndsWith("USDT") || upper.EndsWith("USDC") || upper is "BTC" or "ETH" or "SOL" or "BNB" or "XRP" or "DOGE" or "SUI" or "LINK" or "ADA";
                if (looksCrypto)
                {
                    string pair = upper.EndsWith("USDT") || upper.EndsWith("USDC") ? upper : upper + "USDT";
                    matched.Insert(0, new(pair, "直达加密永续 K 线与 100ms 盘口", "加密", "IconCrypto", pair, () => OpenSymbolInTerminal("crypto", pair)));
                }
                else
                {
                    matched.Insert(0, new(upper, "直达美股 K 线与嘉信 L1 报价", "美股", "IconTrade", upper, () => OpenSymbolInTerminal("tradfi", upper)));
                    matched.Add(new(upper + "USDT", "作为加密货币交易对打开", "加密", "IconCrypto", upper, () => OpenSymbolInTerminal("crypto", upper + "USDT")));
                }
            }
        }

        _searchDropList.Items.Clear();
        foreach (var item in matched)
        {
            var row = new Grid { ColumnDefinitions = new ColumnDefinitions("24,Auto,*,Auto") };
            var ico = UiFactory.MakeIcon(item.IconKey, 14, UiFactory.ResBrush("AccentBlueTextBrush", "#60A5FA"));
            var t1 = new TextBlock { Text = item.Title, FontSize = 12.5, FontWeight = FontWeight.Medium, Margin = new Thickness(4, 0, 10, 0), VerticalAlignment = VerticalAlignment.Center };
            var t2 = new TextBlock { Text = item.Subtitle, FontSize = 11.5, Classes = { "muted" }, TextTrimming = TextTrimming.CharacterEllipsis, VerticalAlignment = VerticalAlignment.Center };
            var pill = new Border { CornerRadius = new CornerRadius(4), Padding = new Thickness(6, 1.5), Margin = new Thickness(8, 0, 0, 0), VerticalAlignment = VerticalAlignment.Center, Child = new TextBlock { Text = item.Shortcut, FontSize = 10, Classes = { "caption", "mono" } } };
            pill.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceSubtleBrush"));
            Grid.SetColumn(ico, 0); Grid.SetColumn(t1, 1); Grid.SetColumn(t2, 2); Grid.SetColumn(pill, 3);
            row.Children.Add(ico); row.Children.Add(t1); row.Children.Add(t2); row.Children.Add(pill);
            _searchDropList.Items.Add(new ListBoxItem { Content = row, Tag = item, Padding = new Thickness(8, 6) });
        }
        if (_searchDropList.Items.Count > 0) _searchDropList.SelectedIndex = 0;
        _searchHintTxt.Text = $"匹配 {matched.Count} 项 · ↑↓ 选择 · Enter 直达 · Esc 收起";

        if (!_searchPopup.IsOpen)
        {
            _searchPopup.IsOpen = true;
            MotionEngine.PlayCommandPaletteIn(_searchDropBorder);
        }
    }

    private void CloseSearchDrop()
    {
        if (!_searchPopup.IsOpen) return;
        Dispatcher.UIThread.Post(() =>
        {
            try { _searchPopup.IsOpen = false; } catch { }
        }, DispatcherPriority.Background);
    }

    private void ExecuteSelectedSearch()
    {
        if (_searchDropList.SelectedItem is ListBoxItem li && li.Tag is QuickSearchItem item)
        {
            _topSearchBox.Text = "";
            CloseSearchDrop();
            item.Execute();
        }
    }

    private void TopSearch_KeyDown(object? sender, KeyEventArgs e)
    {
        if (e.Key == Key.Escape) { e.Handled = true; CloseSearchDrop(); }
        else if (e.Key == Key.Down && _searchDropList.Items.Count > 0)
        {
            e.Handled = true;
            _searchDropList.SelectedIndex = Math.Min(_searchDropList.Items.Count - 1, _searchDropList.SelectedIndex + 1);
        }
        else if (e.Key == Key.Up && _searchDropList.Items.Count > 0)
        {
            e.Handled = true;
            _searchDropList.SelectedIndex = Math.Max(0, _searchDropList.SelectedIndex - 1);
        }
        else if (e.Key == Key.Enter) { e.Handled = true; ExecuteSelectedSearch(); }
    }

    public void ToggleSpotlight()
    {
        if (_isLocked) return;
        _spotlight ??= new LumenSpotlightWindow(_host, q =>
        {
            RestoreFromTray();
            OpenCopilotWithPrompt(q);
        });
        _spotlight.ToggleAndFocus();
    }

    private LumenCopilotWindow EnsureCopilotWindow()
    {
        _copilotWin ??= new LumenCopilotWindow(_host, () => $"{_activeKey.ToUpperInvariant()} · {_host.ActiveTradfiVenue}/{_host.ActiveCryptoVenue}");
        return _copilotWin;
    }

    public void ToggleCopilotDrawer()
    {
        var win = EnsureCopilotWindow();
        if (win.IsVisible)
            win.Hide();
        else
        {
            CloseSearchDrop();
            CloseNotificationCenter();
            win.ShowCentered(this);
        }
    }

    public void OpenCopilotWithPrompt(string question)
    {
        CloseSearchDrop();
        CloseNotificationCenter();
        EnsureCopilotWindow().AskExternally(question, this);
    }

    public void ToggleWallboardMode()
    {
        _wallboardMode = !_wallboardMode;
        _topBarBorder.IsVisible = !_wallboardMode;
        _navRailBorder.IsVisible = !_wallboardMode;
        _statusBarBorder.IsVisible = !_wallboardMode;
        if (_wallboardMode)
        {
            WindowState = WindowState.FullScreen;
            ShowToast("已进入 Lumen F11 大屏墙模式（按 F11 或 Esc 退出）", "ok");
        }
        else
        {
            WindowState = WindowState.Normal;
        }
    }

    public void ToggleBossKeyStealth()
    {
        if (!_bossStealthHidden)
        {
            _bossStealthHidden = true;
            ShowInTaskbar = false;
            Hide();
            _miniTicker?.Hide();
            _spotlight?.Hide();
            _copilotWin?.Hide();
            foreach (var tw in _tearOffWindows.Values) tw.Hide();
        }
        else
        {
            _bossStealthHidden = false;
            RestoreFromTray();
            foreach (var tw in _tearOffWindows.Values) tw.Show();
        }
    }

    private async void OnGlobalFileDropped(object? sender, DragEventArgs e)
    {
        try
        {
            var files = e.Data.GetFiles();
            if (files == null) return;
            foreach (var f in files)
            {
                string? localPath = f.Path?.LocalPath;
                if (string.IsNullOrWhiteSpace(localPath) || !localPath.EndsWith(".py", StringComparison.OrdinalIgnoreCase))
                    continue;
                string name = System.IO.Path.GetFileName(localPath);
                string code = await System.IO.File.ReadAllTextAsync(localPath);
                bool ok = await PrismDialog.ShowConfirmAsync(
                    $"检测到拖入策略文件：{name}",
                    $"文件大小 {code.Length:N0} 字符。是否立即提交至 6 关 AST 安全沙箱审计并导入策略库？",
                    PrismDialogTone.Info,
                    "AST 沙箱审计并导入",
                    "取消");
                if (!ok) return;
                var res = await Api.PostAsync("/api/strategies/custom/upload", new { filename = name, code });
                if (res.Ok && res.Data.GetBool(true, "ok"))
                {
                    AudioRadarService.PlayTradeFill();
                    ShowToast($"策略 {name} 通过 6 关 AST 安全沙箱并已导入！", "ok");
                }
                else
                {
                    AudioRadarService.PlayRiskSiren();
                    await PrismDialog.ShowInfoAsync($"AST 安全沙箱拦截 · {name}", res.Error);
                }
                return;
            }
        }
        catch (Exception ex)
        {
            App.LogCrash("GlobalFileDrop", ex);
        }
    }

    private void MainWindow_KeyDown(object? sender, KeyEventArgs e)
    {
        if (e.Key == Key.F11) { e.Handled = true; ToggleWallboardMode(); return; }
        if (e.Key == Key.Escape)
        {
            if (_wallboardMode) { ToggleWallboardMode(); e.Handled = true; return; }
            if (_copilotWin?.IsVisible == true) { _copilotWin.Hide(); e.Handled = true; return; }
            if (_notifOpen) { CloseNotificationCenter(); e.Handled = true; return; }
            if (_searchPopup.IsOpen) { CloseSearchDrop(); e.Handled = true; return; }
            if (_navExpanded) { SetNavDrawerOpen(false); e.Handled = true; return; }
        }
        bool ctrl = e.KeyModifiers.HasFlag(KeyModifiers.Control);
        bool alt = e.KeyModifiers.HasFlag(KeyModifiers.Alt);
        bool shift = e.KeyModifiers.HasFlag(KeyModifiers.Shift);
        if (ctrl && e.Key == Key.K) { e.Handled = true; FocusTopSearch(); }
        else if (ctrl && e.Key == Key.J) { e.Handled = true; ToggleCopilotDrawer(); }
        else if (!ctrl && !alt && !shift && e.Key == Key.OemQuestion && FocusManager?.GetFocusedElement() is not TextBox)
        {
            e.Handled = true;
            FocusTopSearch();
        }
        else if (ctrl && e.Key == Key.R) { e.Handled = true; _ = RefreshCurrentViewAsync(); }
        else if (alt && shift && e.Key == Key.K) { e.Handled = true; OpenKillDialog(); }
        else if (ctrl && e.Key == Key.Oem3) { e.Handled = true; _engineDrawer?.Toggle(); }
        else if (ctrl && e.Key == Key.D0) { e.Handled = true; NavigateTo("mission"); }
        else if (ctrl && e.Key == Key.D1) { e.Handled = true; NavigateTo("home"); }
        else if (ctrl && e.Key == Key.D2) { e.Handled = true; NavigateTo("live"); }
        else if (ctrl && e.Key == Key.D3) { e.Handled = true; NavigateTo("terminal"); }
        else if (ctrl && e.Key == Key.D4) { e.Handled = true; NavigateTo("engine"); }
        else if (ctrl && e.Key == Key.D5) { e.Handled = true; NavigateTo("trade"); }
        else if (ctrl && e.Key == Key.D6) { e.Handled = true; NavigateTo("research"); }
        else if (ctrl && e.Key == Key.D7) { e.Handled = true; NavigateTo("prediction"); }
        else if (ctrl && e.Key == Key.D8) { e.Handled = true; NavigateTo("risk"); }
        else if (ctrl && e.Key == Key.D9) { e.Handled = true; NavigateTo("journal"); }
    }

    private static string GetFallbackUsSessionPhase()
    {
        try
        {
            TimeZoneInfo etZone;
            try { etZone = TimeZoneInfo.FindSystemTimeZoneById("Eastern Standard Time"); }
            catch { etZone = TimeZoneInfo.FindSystemTimeZoneById("America/New_York"); }
            DateTime et = TimeZoneInfo.ConvertTimeFromUtc(DateTime.UtcNow, etZone);
            int mins = et.Hour * 60 + et.Minute;
            if (et.DayOfWeek == DayOfWeek.Saturday) return "closed";
            if (et.DayOfWeek == DayOfWeek.Sunday) return mins >= 20 * 60 ? "overnight" : "closed";
            if (mins >= 9 * 60 + 30 && mins < 16 * 60) return "regular";
            if (mins >= 4 * 60 && mins < 9 * 60 + 30) return "pre_market";
            if (mins >= 16 * 60 && mins < 20 * 60) return "after_hours";
            if (et.DayOfWeek == DayOfWeek.Friday && mins >= 20 * 60) return "closed";
            if (mins >= 20 * 60 && mins < 21 * 60) return "maintenance";
            return "overnight";
        }
        catch { return "closed"; }
    }
}

