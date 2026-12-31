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

/// <summary>桌面工作台、全局命令和页面生命周期。</summary>
public sealed partial class MainWindow : Window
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
    private WindowState _beforeWallboard;
    private bool _bossStealthHidden;
    private readonly bool _preBackendReady;
    private readonly string _initialViewKey;
    private readonly string? _initialUiMode;
    private readonly bool? _initialThemeDark;
    private readonly WorkspaceLinkBroker _linkBroker = new();
    private EngineDockDrawer? _engineDrawer;

    public string CurrentUiMode { get; private set; } = "dev";
    public bool IsDarkTheme { get; private set; } = true;
    public string BackdropMode { get; private set; } = "acrylic";

    private readonly Dictionary<string, IWorkstationView> _views = new();
    private readonly LinkedList<string> _viewLru = new();
    // 瘦身计划：保留首页（常驻）+ 当前页 + 最近 3 个活跃非首页（共最多 4 个非首页缓存视图）
    private const int MaxNonHomeCachedViews = 8;
    private readonly Dictionary<string, TearOffWindow> _tearOffWindows = new(StringComparer.OrdinalIgnoreCase);
    private readonly WorkspaceNavigation _navigation;
    private readonly WorkspaceNavigation _drawerNavigation;
    private FirstRunSetupWindow? _setupPreview;

    private readonly DispatcherTimer _clockTimer = new() { Interval = TimeSpan.FromSeconds(1) };
    private readonly DispatcherTimer _pollTimer = new() { Interval = TimeSpan.FromSeconds(5) };
    private readonly DispatcherTimer _toastTimer = new() { Interval = TimeSpan.FromSeconds(3.2) };
    private readonly DispatcherTimer _resizeGuardTimer = new() { Interval = TimeSpan.FromMilliseconds(120) };
    private readonly List<TextBlock> _compactTopBarLabels = [];
    private bool? _railCollapsed;
    private bool _pollInFlight;
    private long _nextOverviewRefresh;

    private WorkstationHost _host = null!;
    private List<QuickSearchItem> _searchItems = [];
    private string _activeKey = "home";
    internal object? ResearchPage => _views.GetValueOrDefault(_activeKey);
    internal void OpenResearchAssistant()
    {
        if (WorkspaceBlocked || _host.PrivacyMasked) return;
        var win = EnsureCopilotWindow();
        if (!win.IsVisible) win.ShowCentered(this);
        win.Activate();
        win.ReviewEvent();
    }
    private bool _navExpanded;
    private bool _isLocked;
    private bool _forceExit;
    private bool _closePromptOpen;
    private bool _backendOnline;
    private int _consecutiveHealthMisses;

    // UI elements
    private readonly Border _outerChrome;
    private readonly Grid _topRoot;
    private GuideSky? _liquidSky;
    private readonly LayoutTransformControl _scaleHost = new();
    private readonly ScrollViewer _scaleViewport = new();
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
    private readonly ActivityIndicator _busyPulse = new() { IsVisible = false };
    private int _busyDepth, _pageVisit;
    private bool _pageWaiting;
    private string? _busyLabel;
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
    private readonly TextBlock _tickerEquityTxt = new() { Tag = "keep_locale", Text = LocaleService.Tr("美股") + " —", FontSize = UiScale.Caption, Classes = { "mono" }, VerticalAlignment = VerticalAlignment.Center };
    private readonly TextBlock _tickerCryptoTxt = new() { Tag = "keep_locale", Text = LocaleService.Tr("加密") + " —", FontSize = UiScale.Caption, Classes = { "muted", "mono" }, VerticalAlignment = VerticalAlignment.Center };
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
    private readonly StackPanel _notifListSp = new() { Spacing = UiScale.Unit };
    private readonly Dictionary<string, Button> _notifCatBtns = new(StringComparer.OrdinalIgnoreCase);
    private readonly ToggleSwitch _notifDndChk;
    private string _activeNotifCat = "all";
    private bool? _lastKillState;
    private readonly List<NotificationCenterService.NotifItem> _pendingNotices = [];
    private readonly DispatcherTimer _noticeTimer = new() { Interval = TimeSpan.FromMilliseconds(90) };
    private bool _onboardingChecked;
    private readonly Border _beginnerBanner;

    private string BackendStatusLabel => _backendOnline
        ? (BackendEndpointService.IsLocalManaged ? "本地引擎" : "远程引擎")
        : "引擎离线";

    public MainWindow(
        PrismApiClient? sharedApi = null,
        BackendHostService? sharedBackend = null,
        bool preBackendReady = false,
        string? initialViewKey = null,
        string? initialUiMode = null,
        bool? initialThemeDark = null)
    {
        ApplyReadingOptions();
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
        BackendEndpointService.EndpointChanged += profile => Dispatcher.UIThread.Post(() => _ = OnNodeChangedAsync());
        PriceAlertService.AlertTriggered += (rule, px, pct) => Dispatcher.UIThread.Post(() =>
        {
            if (_isLocked) return;
            string change = pct.HasValue ? " · " + QuoteDisplay.Change(pct) : "";
            string msg = $"{PriceAlertService.DescribeRule(rule)}（成交价 {QuoteDisplay.Price(px)}{change}）";
            NotificationCenterService.Push("价格异动预警", msg, "trade", "warn", dedupKey: $"alert:{rule.Id}", dedupSeconds: 60);
            AudioRadarService.PlayPriceAlert();

        });
        NotificationCenterService.OnChanged += NoticesChanged;
        NotificationCenterService.OnPushed += NoticeAdded;
        _noticeTimer.Tick += (_, _) => FlushNotices();
        Closed += (_, _) =>
        {
            NotificationCenterService.OnChanged -= NoticesChanged;
            NotificationCenterService.OnPushed -= NoticeAdded;
            _noticeTimer.Stop();
        };
        _preBackendReady = preBackendReady;
        Title = "PrismQuant · 量化工作台";
        Width = Screens.Primary is { } screen
            ? Math.Min(UiScale.Full, screen.WorkingArea.Width / screen.Scaling) : UiScale.Full;
        Height = 920;
        // 严格缩放边界保护：防止窗口被拖过小时布局溢出导致整屏内容坍塌消失
        MinWidth = 1160;
        MinHeight = 720;
        WindowStartupLocation = WindowStartupLocation.CenterScreen;
        ExtendClientAreaToDecorationsHint = true;
        ExtendClientAreaChromeHints = ExtendClientAreaChromeHints.NoChrome;
        ExtendClientAreaTitleBarHeightHint = UiScale.TitleBar;
        Background = Brushes.Transparent;

        try
        {
            using var s = AssetLoader.Open(new Uri("avares://PrismQuant/Assets/app.ico"));
            Icon = new WindowIcon(s);
        }
        catch { }

        (IsDarkTheme, BackdropMode, MotionEngine.ReduceMotion) = ReadAppearance();
        if (_initialThemeDark.HasValue) IsDarkTheme = _initialThemeDark.Value;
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
            OpenExecutionModeAction = () => _ = ShowExecutionModeAsync(),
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
        var topRoot = new Grid { [!Panel.BackgroundProperty] = UiFactory.DynRes("WorkspaceTintBrush") };
        _topRoot = topRoot;
        _mainBlurGrid = new Grid { RowDefinitions = new RowDefinitions("Auto,Auto,*,Auto") };

        var topBar = new Border
        {
            Height = UiScale.TitleBar,
        };
        _topBarBorder = topBar;
        topBar.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceSidebarBrush"));

        var topGrid = new Grid
        {
            ColumnDefinitions = new ColumnDefinitions("*,Auto,*"),
            Background = Brushes.Transparent,
            ClipToBounds = true,
        };
        topBar.PointerPressed += (_, e) =>
        {
            if (IsTopBarInteractiveTarget(e.Source as Visual, topBar)) return;
            if (e.ClickCount == 2) ToggleMaximize();
            else if (e.GetCurrentPoint(this).Properties.IsLeftButtonPressed) BeginMoveDrag(e);
        };

        // 两侧等分剩余宽度，工具增减不影响中央标志。
        var leftTools = new StackPanel { Orientation = Orientation.Horizontal, VerticalAlignment = VerticalAlignment.Center, Margin = UiScale.FieldPadding, Spacing = UiScale.Unit };
        var btnMenu = new Button { Content = UiFactory.MakeIcon("IconMenu", UiScale.Heading), Classes = { "icon-btn" }, Width = UiScale.Control, Height = UiScale.Control };
        ToolTip.SetTip(btnMenu, "展开 / 收起左侧导航");
        btnMenu.Click += (_, _) => ToggleNavExpand();

        var btnRefresh = new Button { Content = UiFactory.MakeIcon("IconRefresh", UiScale.Heading), Classes = { "icon-btn" }, Width = UiScale.Control, Height = UiScale.Control };
        ToolTip.SetTip(btnRefresh, "刷新当前视图 (Ctrl+R)");
        btnRefresh.Click += (_, _) =>
        {
            MotionEngine.PlayIconMicroAnimation(btnRefresh.Content as Control, "refresh");
            _ = RefreshCurrentViewAsync();
        };

        _topSearchBox = UiFactory.MakeSearch("搜索代码 / 页面", UiScale.SearchWidth, shortcut: "Ctrl+K");
        _topSearchBox.GotFocus += (_, _) => OpenSearchDrop(_topSearchBox.Text ?? "");
        _topSearchBox.TextChanging += (_, _) =>
        {
            if (_topSearchBox.IsFocused) OpenSearchDrop(_topSearchBox.Text ?? "");
        };
        _topSearchBox.KeyDown += TopSearch_KeyDown;

        _topSearchBorder = new Border
        {
            VerticalAlignment = VerticalAlignment.Center,
            Margin = new Thickness(UiScale.Gap, 0, 0, 0),
            Child = _topSearchBox,
        };

        leftTools.Children.Add(btnMenu);
        leftTools.Children.Add(_topSearchBorder);
        leftTools.Children.Add(btnRefresh);

        var brand = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Gap, IsHitTestVisible = false,
            Name = "WindowBrand", VerticalAlignment = VerticalAlignment.Center, HorizontalAlignment = HorizontalAlignment.Center };
        brand.Children.Add(UiFactory.MakePrismLogo(UiScale.Group));
        brand.Children.Add(new TextBlock { Text = "PrismQuant", FontSize = UiScale.Heading, FontWeight = FontWeight.SemiBold,
            VerticalAlignment = VerticalAlignment.Center, Tag = "keep_locale" });
        Grid.SetColumn(brand, 1);
        // 右：通知中心铃铛 + 迷你悬浮盯盘条 + 主题切换 + 锁屏 + Win11 三键
        var rightTools = new StackPanel { Orientation = Orientation.Horizontal, HorizontalAlignment = HorizontalAlignment.Right, VerticalAlignment = VerticalAlignment.Center };

        _notifBadgeTxt = new TextBlock { Text = "0", FontSize = UiScale.Micro, FontWeight = FontWeight.Bold, Foreground = Brushes.White, HorizontalAlignment = HorizontalAlignment.Center, VerticalAlignment = VerticalAlignment.Center, Tag = "keep_locale" };
        _notifBadgeBorder = new Border
        {
            MinWidth = 15,
            Height = 15,
            CornerRadius = UiScale.Medium,
            Padding = new Thickness(3, 0),
            Background = new SolidColorBrush(Color.Parse("#EF4444")),
            HorizontalAlignment = HorizontalAlignment.Right,
            VerticalAlignment = VerticalAlignment.Top,
            Margin = new Thickness(0, 1, 1, 0),
            IsVisible = false,
            Child = _notifBadgeTxt,
        };
        var bellGrid = new Grid { Width = 28, Height = 26 };
        _notifBellIcon = UiFactory.MakeIcon("IconBell", UiScale.Heading);
        bellGrid.Children.Add(_notifBellIcon);
        bellGrid.Children.Add(_notifBadgeBorder);
        _btnNotifBell = new Button { Content = bellGrid, Classes = { "icon-btn" }, Width = UiScale.Control, Height = UiScale.Control, Margin = new Thickness(0, 0, 2, 0) };
        ToolTip.SetTip(_btnNotifBell, "通知中心（实时成交、风控熔断与价格预警）");
        _btnNotifBell.Click += (_, _) => ToggleNotificationCenter();

        // DawnUI `06/private-balance`：一键隐私掩码按钮（遮蔽全部净值、现金与实盘余额）
        var privTxt = new TextBlock { Text = "隐匿", FontSize = UiScale.Caption, VerticalAlignment = VerticalAlignment.Center };
        var privInner = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Unit, VerticalAlignment = VerticalAlignment.Center };
        privInner.Children.Add(UiFactory.MakeIcon("IconShield", UiScale.Heading));
        privInner.Children.Add(privTxt);
        var btnPrivacy = new Button { Content = privInner, Classes = { "icon-btn" }, Height = UiScale.Control, Padding = new Thickness(UiScale.Gap, 0), Margin = new Thickness(0, 0, 2, 0) };
        ToolTip.SetTip(btnPrivacy, "隐私模式：一键遮蔽所有账户净值与资金余额");
        btnPrivacy.Click += (_, _) => _host.TogglePrivacyMask();
        _host.PrivacyMaskChanged += masked =>
        {
            if (masked)
            {
                _engineDrawer?.SetExpanded(false);
                UiFactory.HideActionFlyout();
                _copilotWin?.Hide();
            }
            privTxt.Text = masked ? LocaleService.T("已隐匿", "Masked") : LocaleService.T("隐匿", "Privacy");
            ClearTicker();
            RefreshNotificationCenterUi(true);
            MotionEngine.PlayPrivacyMaskMorph(_tickerEquityTxt);
            MotionEngine.PlayPrivacyMaskMorph(_tickerCryptoTxt);
            if (!masked && _backendOnline) _ = RefreshAccountTickerAsync();
        };
        _host.AccountChanged += ClearTicker;
        _host.OverviewChanged += () =>
        {
            if (!_isLocked && !_host.PrivacyMasked) _ = RefreshAccountTickerAsync();
        };
        _host.ChannelChanged += market =>
        {
            ClearMarketQuotes();
            if (_miniTicker?.IsVisible == true && _host.PublicStreamsEnabled) _ = RefreshMarketTickerAsync();
        };


        var copInner = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Unit, VerticalAlignment = VerticalAlignment.Center };
        copInner.Children.Add(UiFactory.MakeIcon("IconAssistant", UiScale.Heading));
        var assistantLabel = new TextBlock { Text = "Copilot", FontSize = UiScale.Caption, VerticalAlignment = VerticalAlignment.Center };
        copInner.Children.Add(assistantLabel);
        _btnCopilot = new Button { Content = copInner, Classes = { "icon-btn" }, Height = UiScale.Control, Padding = new Thickness(8, 0), Margin = new Thickness(0, 0, 2, 0) };
        ToolTip.SetTip(_btnCopilot, "智能助手 (Ctrl+J)");
        _btnCopilot.Click += (_, _) => ToggleCopilotDrawer();

        var wsTxt = new TextBlock { Text = "多屏", FontSize = UiScale.Caption, VerticalAlignment = VerticalAlignment.Center };
        _compactTopBarLabels.Add(wsTxt);
        var wsInner = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Unit, VerticalAlignment = VerticalAlignment.Center };
        wsInner.Children.Add(UiFactory.MakeIcon("IconMarket", UiScale.Heading));
        wsInner.Children.Add(wsTxt);
        var btnWorkspace = new Button { Content = wsInner, Classes = { "icon-btn" }, Height = UiScale.Control, Padding = new Thickness(8, 0), Margin = new Thickness(0, 0, 2, 0) };
        ToolTip.SetTip(btnWorkspace, "机构多屏副窗弹出 (Tear-Off) 与工作区预设模板切换");
        btnWorkspace.Click += (_, _) => ShowWorkspaceMenu(btnWorkspace);

        var tickerTxt = new TextBlock { Text = "盯盘条", FontSize = UiScale.Caption, VerticalAlignment = VerticalAlignment.Center };
        _compactTopBarLabels.Add(tickerTxt);
        var tickerInner = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Unit, VerticalAlignment = VerticalAlignment.Center };
        tickerInner.Children.Add(UiFactory.MakeIcon("IconTrade", UiScale.Heading));
        tickerInner.Children.Add(tickerTxt);
        var btnMiniTicker = new Button { Content = tickerInner, Classes = { "icon-btn" }, Height = UiScale.Control, Padding = new Thickness(8, 0), Margin = new Thickness(0, 0, 2, 0) };
        ToolTip.SetTip(btnMiniTicker, "弹出 / 隐藏桌面端专属亚克力置顶悬浮盯盘条");
        btnMiniTicker.Click += (_, _) => ToggleMiniTicker();

        var lockTxt = new TextBlock { Text = "锁屏", FontSize = UiScale.Caption, VerticalAlignment = VerticalAlignment.Center };
        var lockInner = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Unit, VerticalAlignment = VerticalAlignment.Center };
        lockInner.Children.Add(UiFactory.MakeIcon("IconLock", UiScale.Heading));
        lockInner.Children.Add(lockTxt);
        var btnLock = new Button { Content = lockInner, Classes = { "icon-btn" }, Height = UiScale.Control, Padding = new Thickness(UiScale.Gap, 0), Margin = new Thickness(2, 0, 6, 0) };
        ToolTip.SetTip(btnLock, "锁定终端并返回登录门户");
        btnLock.Click += (_, _) => _ = LockAndShowLoginWindowAsync(callLogout: true);

        var btnMin = new Button { Content = UiFactory.MakeIcon("IconMin", 11), Classes = { "win-cap" } };
        btnMin.Click += (_, _) => WindowState = WindowState.Minimized;
        var btnMax = new Button { Content = UiFactory.MakeIcon("IconMax", 10.5), Classes = { "win-cap" } };
        btnMax.Click += (_, _) => ToggleMaximize();
        var btnClose = new Button { Content = UiFactory.MakeIcon("IconClose", 11), Classes = { "win-cap", "win-close" } };
        btnClose.Click += (_, _) => HandleCloseRequested();

        rightTools.Children.Add(_btnCopilot);
        rightTools.Children.Add(_btnNotifBell);
        rightTools.Children.Add(btnPrivacy);
        rightTools.Children.Add(btnLock);
        rightTools.Children.Add(btnMin);
        rightTools.Children.Add(btnMax);
        rightTools.Children.Add(btnClose);
        Grid.SetColumn(rightTools, 2);

        topGrid.Children.Add(leftTools);
        topGrid.Children.Add(brand);
        topGrid.Children.Add(rightTools);
        topBar.Child = topGrid;
        Grid.SetRow(topBar, 0);


        // 2.5 桌面优先守护恢复横幅（仅在引擎/看板掉线自愈时非阻塞展开，绝不中断桌面端操作）
        _guardianBannerTitle = new TextBlock { Text = "检测到量化引擎/看板离线 · 桌面守护正在后台自动拉起…", FontSize = UiScale.Caption, FontWeight = FontWeight.SemiBold, Foreground = new SolidColorBrush(Color.Parse("#FDE68A")), VerticalAlignment = VerticalAlignment.Center };
        _guardianBannerSub = new TextBlock { Text = "桌面端优先保持独立可用", FontSize = UiScale.Caption, Classes = { "muted" }, VerticalAlignment = VerticalAlignment.Center, Margin = new Thickness(8, 0, 0, 0) };
        var gLeft = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Unit, VerticalAlignment = VerticalAlignment.Center };
        gLeft.Children.Add(UiFactory.MakeIcon("IconShield", 14, new SolidColorBrush(Color.Parse("#F59E0B"))));
        gLeft.Children.Add(_guardianBannerTitle);
        gLeft.Children.Add(_guardianBannerSub);

        var bHealNow = new Button { Content = "立即拉起全栈引擎", Classes = { "primary" }, Padding = new Thickness(10, 3), FontSize = UiScale.Caption };
        bHealNow.Click += async (_, _) =>
        {
            var st = await Guardian.TriggerManualHealAsync(preferFullStack: true);
            ShowToast(st.Message, st.Ready ? "ok" : "error");
        };
        var bHealLog = new Button { Content = "查看守护日志", Classes = { "ghost" }, Padding = new Thickness(9, 3), FontSize = UiScale.Caption };
        bHealLog.Click += (_, _) => ShowCodeDialog("本地引擎守护日志 (backend_managed.log)", BackendHostService.ReadRecentManagedLog(160));
        var gRight = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Unit, VerticalAlignment = VerticalAlignment.Center };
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
        var bgLeft = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Gap, VerticalAlignment = VerticalAlignment.Center };
        bgLeft.Children.Add(UiFactory.MakeIcon("IconSpark", 14, new SolidColorBrush(Color.Parse("#60A5FA"))));
        bgLeft.Children.Add(new TextBlock { Text = "新手引导模式已开启", FontSize = UiScale.Caption, FontWeight = FontWeight.SemiBold, Foreground = new SolidColorBrush(Color.Parse("#93C5FD")), VerticalAlignment = VerticalAlignment.Center });
        bgLeft.Children.Add(new TextBlock { Text = "推荐按顺序完成：5步开箱向导 → 绑定券商/加密 → 配置大模型 → 查看总览风控", FontSize = UiScale.Caption, Classes = { "muted" }, VerticalAlignment = VerticalAlignment.Center });

        var bgBtns = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Unit, VerticalAlignment = VerticalAlignment.Center };
        Button GuideStepBtn(string text, string cls, Action act)
        {
            var b = new Button { Content = text, Classes = { cls }, Padding = new Thickness(9, 3), FontSize = UiScale.Caption };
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

        var bodyGrid = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*") };
        _bodyGrid = bodyGrid;

        var navRail = new Border { ClipToBounds = true };
        _navRailBorder = navRail;
        navRail.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceSidebarBrush"));

        _navigation = new WorkspaceNavigation(NavigateTo, OpenKillDialog);
        navRail.Child = _navigation;
        navRail.Width = UiScale.Rail;
        Grid.SetColumn(navRail, 0);

        // 右侧主内容 + 全局底部可停靠引擎监控抽屉 (Ctrl+~) + Toast
        var hostGrid = new Grid { RowDefinitions = new RowDefinitions("*,Auto"), ClipToBounds = true };
        _viewHost = new ContentControl { ClipToBounds = true };
        Grid.SetRow(_viewHost, 0);
        _engineDrawer = new EngineDockDrawer(_host, btnWorkspace, btnMiniTicker);
        var shade = new Border { Background = Brushes.Transparent, IsVisible = false };
        shade.PointerPressed += (_, e) => { e.Handled = true; _engineDrawer.SetExpanded(false); };
        var frost = new Border
        {
            IsHitTestVisible = false, VerticalAlignment = VerticalAlignment.Bottom, ClipToBounds = true,
            [!Border.BackgroundProperty] = UiFactory.DynRes("SurfaceDialogBrush")
        };
        var blurredPage = new Image { Stretch = Stretch.Fill };
        frost.Child = blurredPage;
        Grid.SetRowSpan(frost, 2);
        void ClearFrost()
        {
            var previous = blurredPage.Source;
            blurredPage.Source = null;
            (previous as IDisposable)?.Dispose();
        }
        _engineDrawer.SizeChanged += (_, _) => frost.Height = _engineDrawer.Bounds.Height;
        Closed += (_, _) => ClearFrost();
        void PlaceMonitor()
        {
            bool overlay = hostGrid.Bounds.Height < 890;
            hostGrid.RowDefinitions[1].Height = overlay ? new GridLength(UiScale.BottomBar + 1) : GridLength.Auto;
            _engineDrawer.VerticalAlignment = VerticalAlignment.Bottom;
            Grid.SetRow(_engineDrawer, overlay ? 0 : 1);
            Grid.SetRowSpan(_engineDrawer, overlay ? 2 : 1);
            shade.IsVisible = overlay && _engineDrawer.IsExpanded;
            _viewHost.IsHitTestVisible = !shade.IsVisible;
            if (!shade.IsVisible) ClearFrost();
            else if (!frost.IsVisible && IsActive && !_isLocked && !_host.PrivacyMasked)
            {
                double h = Math.Min(_engineDrawer.ExpandedBodyHeight, _viewHost.Bounds.Height);
                blurredPage.Source = FrostedGlassCapture.CaptureBlurredRegion(this, _viewHost,
                    0, _viewHost.Bounds.Height - h, _viewHost.Bounds.Width, h, blurRadius: 5);
            }
            frost.IsVisible = shade.IsVisible;
        }
        hostGrid.SizeChanged += (_, _) => PlaceMonitor();
        _engineDrawer.ExpandedChanged += _ => PlaceMonitor();
        PlaceMonitor();
        _toastText = new TextBlock { FontSize = UiScale.Caption, FontWeight = FontWeight.Medium, TextWrapping = TextWrapping.Wrap };
        _toastBorder = new Border
        {
            IsVisible = false,
            HorizontalAlignment = HorizontalAlignment.Right,
            VerticalAlignment = VerticalAlignment.Bottom,
            Margin = new Thickness(0, 0, 18, 18),
            Padding = new Thickness(14, 9),
            CornerRadius = UiScale.Medium,
            BorderThickness = new Thickness(1),
            MaxWidth = 440,
            Child = _toastText,
        };
        _toastBorder.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceDialogBrush"));
        _toastBorder.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("AccentBlueBrush"));
        Grid.SetRow(_toastBorder, 0);

        hostGrid.Children.Add(_viewHost);
        hostGrid.Children.Add(shade);
        hostGrid.Children.Add(frost);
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

        _drawerNavigation = new WorkspaceNavigation(NavigateTo, () =>
        {
            SetNavDrawerOpen(false);
            OpenKillDialog();
        });

        _navDrawerBlurImg = new Image
        {
            Stretch = Stretch.Fill,
            IsHitTestVisible = false,
        };
        _navDrawerTint = new Border { IsHitTestVisible = false };
        var drawerLayerHost = new Grid { ClipToBounds = true };
        drawerLayerHost.Children.Add(_navDrawerBlurImg);
        drawerLayerHost.Children.Add(_navDrawerTint);
        drawerLayerHost.Children.Add(_drawerNavigation);

        _navOverlayDrawer = new Border
        {
            Width = UiScale.Navigation,
            HorizontalAlignment = HorizontalAlignment.Left,
            IsVisible = false,
            ZIndex = 65,
            ClipToBounds = true,
            Background = new SolidColorBrush(Color.FromArgb(0xD8, 0x10, 0x15, 0x20)),
            BorderThickness = new Thickness(0, 0, 1, 0),
            BorderBrush = new SolidColorBrush(Color.FromArgb(0x38, 0xFF, 0xFF, 0xFF)),
            BoxShadow = BoxShadows.Parse("12 0 32 0 #66000000"),
            RenderTransform = new TranslateTransform(-UiScale.Navigation, 0),
            Child = drawerLayerHost,
        };
        Grid.SetColumnSpan(_navOverlayDrawer, 2);

        bodyGrid.Children.Add(navRail);
        bodyGrid.Children.Add(hostGrid);
        bodyGrid.Children.Add(_navOverlayScrim);
        bodyGrid.Children.Add(_navOverlayDrawer);
        Grid.SetRow(bodyGrid, 2);

        var statusBar = new Border { Height = UiScale.DenseRow, Padding = UiScale.FieldPadding, ClipToBounds = true };
        _statusBarBorder = statusBar;
        statusBar.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceSidebarBrush"));

        var stGrid = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*,Auto,Auto,Auto"), VerticalAlignment = VerticalAlignment.Center, ClipToBounds = true };
        _healthDot = new Avalonia.Controls.Shapes.Ellipse { Width = 7, Height = 7, Fill = new SolidColorBrush(Color.Parse("#EAB308")), Margin = new Thickness(0, 0, 8, 0), VerticalAlignment = VerticalAlignment.Center };

        var tickerRow = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Gap, ClipToBounds = true, VerticalAlignment = VerticalAlignment.Center };
        _tickerMarketTxt = new TextBlock { Text = "美股", FontSize = UiScale.Caption, Classes = { "muted" }, VerticalAlignment = VerticalAlignment.Center };
        _statusPingTxt = new TextBlock { Text = "引擎连接中", FontSize = UiScale.Caption, Classes = { "caption" }, VerticalAlignment = VerticalAlignment.Center };
        tickerRow.Children.Add(_tickerMarketTxt);
        tickerRow.Children.Add(new TextBlock { Text = "·", Classes = { "caption" }, VerticalAlignment = VerticalAlignment.Center });
        tickerRow.Children.Add(_tickerEquityTxt);
        tickerRow.Children.Add(new TextBlock { Text = "·", Classes = { "caption" }, VerticalAlignment = VerticalAlignment.Center });
        tickerRow.Children.Add(_tickerCryptoTxt);
        tickerRow.Children.Add(new TextBlock { Text = "·", Classes = { "caption" }, VerticalAlignment = VerticalAlignment.Center });
        tickerRow.Children.Add(_statusPingTxt);

        _statusBusyTxt = new TextBlock
        {
            FontSize = UiScale.Caption,
            Margin = new Thickness(UiScale.Gap, 0, UiScale.Inset, 0), MaxWidth = 300,
            HorizontalAlignment = HorizontalAlignment.Right,
            VerticalAlignment = VerticalAlignment.Center,
            TextTrimming = TextTrimming.CharacterEllipsis,
        };
        _statusBusyTxt.Bind(TextBlock.ForegroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("AccentBlueTextBrush"));

        _statusClockTxt = new TextBlock { Tag = "keep_locale", Text = $"{LocaleService.Tr(DisplayClock.Label)} {DisplayClock.Now:MM/dd HH:mm:ss}", FontSize = UiScale.Caption, Classes = { "muted", "mono" }, VerticalAlignment = VerticalAlignment.Center };
        Grid.SetColumn(_healthDot, 0);
        Grid.SetColumn(tickerRow, 1);
        var status = new StackPanel { Orientation = Orientation.Horizontal, Children = { _busyPulse, _statusBusyTxt } };
        Grid.SetColumn(_indices, 2);
        stGrid.Children.Add(_indices);
        Grid.SetColumn(status, 3);
        Grid.SetColumn(_statusClockTxt, 4);
        stGrid.Children.Add(_healthDot);
        stGrid.Children.Add(tickerRow);
        stGrid.Children.Add(status);
        stGrid.Children.Add(_statusClockTxt);
        statusBar.Child = stGrid;
        Grid.SetRow(statusBar, 3);

        // 5. 顶层内嵌实时搜索浮层（精准左对齐搜索框下方、绝不飘出窗外）
        _searchDropList = new ListBox
        {
            Background = Brushes.Transparent,
            BorderThickness = new Thickness(0),
            MaxHeight = 380,
            Padding = UiScale.CompactPadding,
        };
        _searchDropList.DoubleTapped += (_, _) => Dispatcher.UIThread.Post(ExecuteSelectedSearch, DispatcherPriority.Background);
        _searchDropList.PointerReleased += (_, _) => Dispatcher.UIThread.Post(ExecuteSelectedSearch, DispatcherPriority.Background);

        _searchHintTxt = new TextBlock { Text = "输入任意美股或币种代码按 Enter 直达 · ↑↓ 选择 · Esc 收起", FontSize = UiScale.Caption, Classes = { "caption" } };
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
            CornerRadius = UiScale.Medium,
            BorderThickness = new Thickness(1),
            [!Border.BorderBrushProperty] = UiFactory.DynRes("BorderSubtleBrush"),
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
        var notifHdr = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto,Auto,Auto"), ColumnSpacing = UiScale.Unit, Margin = new Thickness(12, 10, 10, 6) };
        notifHdr.Children.Add(new TextBlock { Text = "通知中心", FontSize = UiScale.Label, FontWeight = FontWeight.SemiBold, VerticalAlignment = VerticalAlignment.Center });
        var bReadAll = new Button { Content = "全部已读", Classes = { "ghost" }, Padding = new Thickness(8, 3), FontSize = UiScale.Caption };
        bReadAll.Click += (_, _) => NotificationCenterService.MarkAllRead();
        var bClearNotif = new Button { Content = "清空", Classes = { "ghost" }, Padding = new Thickness(8, 3), FontSize = UiScale.Caption };
        bClearNotif.Click += (_, _) => NotificationCenterService.ClearAll();
        Grid.SetColumn(_notifDndChk, 1); Grid.SetColumn(bReadAll, 2); Grid.SetColumn(bClearNotif, 3);
        notifHdr.Children.Add(_notifDndChk); notifHdr.Children.Add(bReadAll); notifHdr.Children.Add(bClearNotif);

        var notifCatRow = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Unit, Margin = new Thickness(12, 0, 12, 8) };
        foreach (var (ck, cl) in new[] { ("all", "全部"), ("trade", "交易与预警"), ("risk", "风控"), ("system", "系统") })
        {
            string capC = ck;
            var cb = new Button { Content = cl, Classes = { ck == _activeNotifCat ? "seg-active" : "seg" }, Padding = new Thickness(9, 3), FontSize = UiScale.Caption };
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
            CornerRadius = UiScale.Medium,
            ClipToBounds = true,
            Child = notifLayerHost,
        };

        _notifPanelBorder = new Border
        {
            Width = 396,
            MaxHeight = 468,
            CornerRadius = UiScale.Medium,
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

        _scaleHost.Child = topRoot;
        _scaleViewport.Content = _scaleHost;
        _scaleViewport.SizeChanged += (_, _) => FitWorkspace();
        _outerChrome = new Border { Child = _scaleViewport };
        FitWorkspace();
        _outerChrome.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceBaseBrush"));
        Content = _outerChrome;

        ModalBlurHost.Register(this, _mainBlurGrid, _modalScrim, () => IsDarkTheme);

        Api.OnAuthRequired += () => Dispatcher.UIThread.Post(() =>
        {
            if (Api.AuthRequired) _ = LockAndShowLoginWindowAsync(callLogout: false);
        });
        _clockTimer.Tick += (_, _) =>
        {
            if (!IsVisible || WindowState == WindowState.Minimized) return;
            RefreshStatusClock();
        };
        Activated += (_, _) => ApplyPowerMode();
        Deactivated += (_, _) => ApplyPowerMode();
        _clockTimer.Start();
        _pollTimer.Tick += async (_, _) =>
        {
            if (_pollInFlight || _isLocked) return;
            bool background = !IsVisible || WindowState == WindowState.Minimized;
            if (background && (_bossStealthHidden || !_host.PublicStreamsEnabled || _setupPreview != null)) return;
            _pollInFlight = true;
            try
            {
                if (Options.SavePower && Options.Battery) ApplyPowerMode();
                long now = Environment.TickCount64;
                bool deferVisuals = SavingPower && now < _nextOverviewRefresh;
                if (!background && !deferVisuals)
                {
                    _nextOverviewRefresh = now + 15_000;
                    _ = RefreshPublicIndicesAsync();
                }
                await RefreshHeartbeatAndTickerAsync();
                if (!background && !deferVisuals && !_isLocked && _host.PublicStreamsEnabled && IsVisible && _activeKey is not ("settings" or "research" or "trade"))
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
        PositionChanged += (_, _) => UpdateScreenInsets();
        PropertyChanged += (_, ev) =>
        {
            if (ev.Property == ClientSizeProperty || ev.Property == WindowStateProperty || ev.Property == OffScreenMarginProperty)
                UpdateScreenInsets();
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
                    UpdateScreenInsets();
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

    private void UpdateScreenInsets()
    {
        // 无系统边框时，最大化仍会越过工作区。按当前显示器物理像素计算，避免缩放舍入裁掉末行。
        if (WindowState != WindowState.Maximized || !IsVisible || Screens.ScreenFromWindow(this) is not { } screen)
        {
            _outerChrome.Padding = default;
            return;
        }
        var area = screen.WorkingArea;
        var start = this.PointToScreen(default);
        var end = this.PointToScreen(new Point(ClientSize.Width, ClientSize.Height));
        double Dip(int pixels, double limit) => Math.Clamp(pixels / RenderScaling, 0, limit + 1 / RenderScaling);
        var edge = OffScreenMargin;
        _outerChrome.Padding = new Thickness(Dip(area.X - start.X, edge.Left), Dip(area.Y - start.Y, edge.Top),
            Dip(end.X - area.Right, edge.Right), Dip(end.Y - area.Bottom, edge.Bottom));
    }

    private void FitWorkspace()
    {
        double scale = WorkstationTheme.TextPercent / 100d;
        if ((_scaleHost.LayoutTransform as ScaleTransform)?.ScaleX != scale)
            _scaleHost.LayoutTransform = new ScaleTransform(scale, scale);
        var size = _scaleViewport.Bounds.Size;
        bool scrollX = scale > 1 && size.Width < MinWidth * scale;
        bool scrollY = scale > 1 && size.Height < MinHeight * scale;
        _scaleViewport.HorizontalScrollBarVisibility = scrollX ? ScrollBarVisibility.Auto : ScrollBarVisibility.Disabled;
        _scaleViewport.VerticalScrollBarVisibility = scrollY ? ScrollBarVisibility.Auto : ScrollBarVisibility.Disabled;
        _topRoot.Width = scrollX ? MinWidth : double.NaN;
        _topRoot.Height = scrollY ? MinHeight : double.NaN;
    }

    internal void SetAccessibility(int percent, bool contrast, bool persist = true)
    {
        WorkstationTheme.TextPercent = percent;
        WorkstationTheme.HighContrast = contrast;
        FitWorkspace();
        ApplyResponsiveChromeLayout(ClientSize.Width);
        ApplyTheme(IsDarkTheme, persist);
    }

    private void ApplyResponsiveChromeLayout(double width)
    {
        width /= WorkstationTheme.TextPercent / 100d;
        if (width <= 0) return;
        _topSearchBox.Width = width >= UiScale.Full ? UiScale.WideSearchWidth : UiScale.SearchWidth;
        foreach (var label in _compactTopBarLabels)
            label.IsVisible = width >= UiScale.Full;
        bool compact = width < UiScale.Wide || (_railCollapsed ?? width < UiScale.Full);
        _navRailBorder.Width = compact ? UiScale.Rail : UiScale.Navigation;
        _navigation.SetCompact(compact);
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
        Opened -= MainWindow_Opened;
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
        _sessionPending = true;
        MemoryRazorService.MarkMilestone("MainWindowOpened");
        ApplyTheme(IsDarkTheme, persist: _initialThemeDark.HasValue);
        // 首次设置已经完成，新手模式仅显示操作栏，不再弹第二次向导。
        if (_initialUiMode == "novice")
        {
            CurrentUiMode = "beginner";
            _beginnerBanner.IsVisible = true;
        }
        else if (!string.IsNullOrWhiteSpace(_initialUiMode))
            ApplyUiMode(_initialUiMode);

        // 剃刀计划：冷启仅实例化默认首屏视图（总览 HomeView 为第一首屏，其余按需懒加载）
        string bootKey = string.IsNullOrWhiteSpace(_initialViewKey) ? "home" : _initialViewKey;
        _activeKey = bootKey;
        ShowConnectionPage();
        ApplyFontSettings(FontManagerService.CurrentFontPreset, FontManagerService.CurrentRenderMode, persist: false);
        BuildQuickSearchItems();
        SelectNavVisuals(bootKey, animateIcon: false);
        MemoryRazorService.MarkMilestone("FirstFrameMounted");

        LocaleService.LanguageChanged += language => Dispatcher.UIThread.Post(() =>
        {
            LocaleService.ApplyToTree(this);
            RefreshStatusLanguage();
            _navigation.TranslateLabels();
            _drawerNavigation.TranslateLabels();
            _topSearchBox.Watermark = LocaleService.Tr("搜索代码 / 页面");
            foreach (var v in _views.Values)
            {
                if (v is Visual vis) LocaleService.ApplyToTree(vis);
            }
            if (_views.TryGetValue("home", out var hv) && hv is HomeView hvObj && !ReferenceEquals(_viewHost.Content, hvObj))
                hvObj.OnLocaleChanged();
            if (_views.TryGetValue("trade", out var tv) && tv is TradeView tvObj)
                tvObj.OnLocaleChanged();
            if (_views.TryGetValue("prediction", out var pv) && pv is PredictionView pvObj)
                pvObj.OnLocaleChanged();
            if (_views.TryGetValue("settings", out var sv) && sv is SettingsView svObj)
                svObj.OnLocaleChanged();
            LocaleService.ApplyToTree(_copilotWin);
            if (!_isLocked && !_host.PrivacyMasked) _ = RefreshAccountTickerAsync();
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

        Guardian.Start();
        if (ok) await VerifySessionAsync();
        else
        {
            MemoryRazorService.MarkMilestone("OfflineBootReady", flushToDisk: true);
            _connectionPulse.IsVisible = false;
            _connectionState.Text = "引擎暂未就绪，正在重连";
        }
    }

    internal (long Version, Task<ApiResult> Read)? StartupSettings { get; set; }

    private async Task SyncInitialVenueConfigAsync()
    {
        try
        {
            long version = DesktopCacheService.SessionVersion;
            var initial = StartupSettings;
            StartupSettings = null;
            var setRes = initial is { } pending && pending.Version == version
                ? await pending.Read : await Api.GetAsync("/api/settings", suppressAuthEvent: true, timeoutSec: 8);
            if (!setRes.Ok || version != DesktopCacheService.SessionVersion) return;
            var cfg0 = setRes.Data.GetObj("config").ValueKind == System.Text.Json.JsonValueKind.Object ? setRes.Data.GetObj("config") : setRes.Data;
            DisplayClock.Select(cfg0.GetStr("display_timezone"));
            MarketChannel.SessionMode = cfg0.GetStrOr("us_session_mode", "23h");
            string v0 = MarketChannel.Normalize(cfg0.GetStr("venue", "broker"));
            string cv0 = MarketChannel.Normalize(cfg0.GetStr("crypto_venue"));
            if (v0 is "schwab" or "ibkr" or "alpaca" or "tradier" or "moomoo") _host.ActiveTradfiVenue = v0;
            _host.StartWithCrypto = v0 is "binance" or "bybit" or "okx" or "bitget" or "gateio" or "kucoin" or "hyperliquid";
            if (_host.StartWithCrypto) cv0 = v0;
            if (cv0 is "binance" or "bybit" or "okx" or "bitget" or "gateio" or "kucoin" or "hyperliquid")
                _host.ActiveCryptoVenue = cv0;
            string proxyUrl = cfg0.GetStr("proxy_url", "http_proxy", "https_proxy");
            if (BackendEndpointService.IsLocalManaged && !string.IsNullOrWhiteSpace(proxyUrl) && !proxyUrl.Contains('*'))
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
                case QuantEngineView engine: engine.ApplyTheme(!IsDarkTheme, glass); break;
                case PredictionView prediction: prediction.ApplyTheme(!IsDarkTheme, glass); break;
                case LumenMissionControlView ms: ms.ApplyTheme(!IsDarkTheme); ms.ApplyFont(cssFont); break;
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

    internal static (bool Dark, string Backdrop, bool Reduced) ReadAppearance()
    {
        static string Backdrop(string? value) => value?.Trim().ToLowerInvariant() switch
        {
            "mica" => "mica",
            "solid" => "solid",
            "liquid" => "liquid",
            _ => "acrylic",
        };

        try
        {
            string? raw = DesktopPaths.TryReadConfigText(AppearanceConfigFile);
            if (!string.IsNullOrWhiteSpace(raw))
            {
                using var doc = JsonDocument.Parse(raw);
                var root = doc.RootElement;
                bool dark = !root.TryGetProperty("theme_dark", out var flag) || flag.ValueKind != JsonValueKind.False;
                WorkstationTheme.TextPercent = root.GetDouble("text_percent") switch { 110 => 110, 120 => 120, 125 => 125, _ => 100 };
                WorkstationTheme.HighContrast = root.GetBool("high_contrast");
                WorkstationTheme.AcrylicDepth = (int)Math.Clamp(root.GetDouble("acrylic_depth") ?? 50, 0, 100);
                return (dark, Backdrop(root.GetStr("backdrop_mode")), root.GetBool("reduce_motion"));
            }
        }
        catch (Exception e) when (e is JsonException or InvalidOperationException) { }
        try
        {
            using var key = Registry.CurrentUser.OpenSubKey(DesktopPrefRegPath, writable: false);
            return (key?.GetValue("ThemeDark") is not 0, Backdrop(key?.GetValue("BackdropMode")?.ToString()), false);
        }
        catch { return (true, "acrylic", false); }
    }

    internal void SetReducedMotion(bool reduce)
    {
        MotionEngine.ReduceMotion = reduce;
        SaveAppearancePrefs();
    }

    private void SaveAppearancePrefs()
    {
        DesktopPaths.WriteJsonAtomic(AppearanceConfigFile, new { theme_dark = IsDarkTheme, backdrop_mode = BackdropMode, acrylic_depth = WorkstationTheme.AcrylicDepth, reduce_motion = MotionEngine.ReduceMotion, text_percent = WorkstationTheme.TextPercent, high_contrast = WorkstationTheme.HighContrast }, indented: false);
        try
        {
            if (Application.Current?.ApplicationLifetime is not IClassicDesktopStyleApplicationLifetime) return;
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
        try { if (_views.TryGetValue("mission", out var msv) && msv is LumenMissionControlView ms) ms.ApplyFont(cssFont); } catch { }
    }

    internal void SetAcrylicDepth(int depth)
    {
        if (WorkstationTheme.AcrylicDepth == depth) return;
        WorkstationTheme.AcrylicDepth = Math.Clamp(depth, 0, 100);
        if (Application.Current is { } app && BackdropMode == "acrylic")
            WorkstationTheme.Apply(app, IsDarkTheme, WindowBackdropKind.Acrylic);
        SaveAppearancePrefs();
    }

    public void ApplyBackdrop(string mode, bool persist = true)
    {
        string norm = (mode ?? "acrylic").Trim().ToLowerInvariant();
        if (norm is not ("acrylic" or "mica" or "solid" or "liquid")) norm = "acrylic";
        BackdropMode = norm;
        if (persist) SaveAppearancePrefs();
        ApplyTheme(IsDarkTheme, persist: false);
    }

    public void ApplyTheme(bool dark, bool persist = true)
    {
        IsDarkTheme = dark;
        if (_views.TryGetValue("settings", out var settings) && settings is SettingsView view) view.SyncTheme(dark);
        _navDrawerTint.Background = new SolidColorBrush(dark ? Color.FromArgb(228, 16, 22, 32) : Color.FromArgb(238, 246, 249, 252));
        if (persist) SaveAppearancePrefs();

        var backdropKind = NativeWindowChrome.ParseBackdrop(BackdropMode);
        bool glass = backdropKind is WindowBackdropKind.Acrylic or WindowBackdropKind.Mica;

        if (Application.Current is { } app) WorkstationTheme.Apply(app, dark, backdropKind);

        if (BackdropMode == "liquid" && !WorkstationTheme.HighContrast)
        {
            _liquidSky ??= new GuideSky(this);
            _liquidSky.Apply(dark, WindowBackdropKind.Solid);
            if (!_topRoot.Children.Contains(_liquidSky)) _topRoot.Children.Insert(0, _liquidSky);
        }
        else if (_liquidSky != null) _topRoot.Children.Remove(_liquidSky);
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
        try { if (_views.TryGetValue("engine", out var ev) && ev is QuantEngineView engine) engine.ApplyTheme(!dark, glass); } catch { }
        try { if (_views.TryGetValue("prediction", out var pv) && pv is PredictionView prediction) prediction.ApplyTheme(!dark, glass); } catch { }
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
        if (WorkspaceBlocked) return;
        string targetKey = key is "home" or "live" or "terminal" or "engine" or "mission" or "market" or "trade" or "crypto" or "research" or "prediction" or "risk" or "journal" or "settings" ? key : "home";
        bool samePage = string.Equals(_activeKey, targetKey, StringComparison.OrdinalIgnoreCase) && _viewHost.Content != null;
        if (!samePage && _engineDrawer?.IsExpanded == true && Grid.GetRowSpan(_engineDrawer) == 2)
            _engineDrawer.SetExpanded(false);
        _viewHost.Margin = targetKey == "settings" ? default : new Thickness(UiScale.Gap, UiScale.Unit);
        _activeKey = targetKey;
        if (_navExpanded) SetNavDrawerOpen(false);
        SelectNavVisuals(targetKey, animateIcon: true);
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
        _ = RefreshOnEntryAsync();
    }

    public void NavigateToSettingsSection(string sectionKey)
    {
        if (WorkspaceBlocked) return;
        NavigateTo("settings");
        if (GetOrCreateView("settings") is SettingsView sv) sv.SelectSection(sectionKey);
    }

    private void SelectNavVisuals(string key, bool animateIcon)
    {
        _navigation.Select(key, animateIcon);
        _drawerNavigation.Select(key, false);
    }

    private void ToggleNavExpand()
    {
        if (_topRoot.Bounds.Width < UiScale.Wide || _navExpanded)
        {
            SetNavDrawerOpen(!_navExpanded);
            return;
        }
        _railCollapsed = _navRailBorder.Width == UiScale.Navigation;
        ApplyResponsiveChromeLayout(ClientSize.Width);
        MotionEngine.PlayTabCrossFade(_navigation, 0);
    }

    private void SetNavDrawerOpen(bool open)
    {
        if (_navExpanded == open) return;
        _navExpanded = open;
        if (open) RefreshNavDrawerBlur();
        MotionEngine.PlayDrawerSlide(_navOverlayDrawer, _navOverlayScrim, open, hiddenOffsetX: -UiScale.Navigation);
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
        if (WorkspaceBlocked || _bossStealthHidden) return;
        if (_miniTicker == null)
        {
            _miniTicker = new MiniTickerWindow(
                onRestoreMain: RestoreFromTray,
                onOpenSymbol: (mkt, sym) => OpenSymbolInTerminal(mkt, sym));
        }
        bool want = show ?? !_miniTicker.IsVisible;
        if (want)
        {
            _miniTicker.UpdateEquity(_tickerEquityTxt.Text!, _backendOnline);
            ClearMarketQuotes();
            _miniTicker.Show();
            if (_host.PublicStreamsEnabled) _ = RefreshMarketTickerAsync();
        }
        else
        {
            _miniTicker.Hide();
        }
    }

    internal FirstRunSetupWindow ShowSetupPreview()
    {
        if (_setupPreview != null) return _setupPreview;
        var window = new FirstRunSetupWindow(null, null, new EmbeddedEngineInfo(false, "", "", "", "只读预览")) { PreviewHost = _host };
        _setupPreview = window;
        window.Closed += (_, _) =>
        {
            _setupPreview = null;
            if (!_bossStealthHidden && !_isLocked && !_closingPreview)
            {
                Show();
                Activate();
            }
        };
        window.Show();
        Hide();
        return window;
    }

    private bool _closingPreview;

    public void RestoreFromTray()
    {
        if (_isLocked) return;
        if (_setupPreview != null) { _setupPreview.Show(); _setupPreview.Activate(); return; }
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
        _closingPreview = true;
        _setupPreview?.Close();
        DesktopCacheService.ClearSession();
        _host.PublicStreamsEnabled = false;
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
                _ = RefreshPublicIndicesAsync();
                await RefreshHeartbeatAndTickerAsync();
                await RefreshCurrentViewAsync(silent: true);
            }
        }
        finally { SetGlobalBusy(false, null); }
    }

    private async Task RefreshHeartbeatAndTickerAsync()
    {
        if (_isLocked) return;
        if (Api.AuthRequired)
        {
            await LockAndShowLoginWindowAsync(callLogout: false);
            return;
        }
        long session = DesktopCacheService.SessionVersion;
        var sw = Stopwatch.StartNew();
        bool ok = await BackendHostService.ProbeHealthAsync(2500);
        sw.Stop();
        if (_isLocked || session != DesktopCacheService.SessionVersion) return;
        if (ok)
        {
            _consecutiveHealthMisses = 0;
            UpdateBackendBadge(true);
            Api.RecordExternalEnginePing(sw.ElapsedMilliseconds);
        }
        else
        {
            _consecutiveHealthMisses++;
            // 单次引擎繁忙抖动不立刻标红，连续 2 次探活失败才判定离线
            if (_consecutiveHealthMisses >= 2 || !_backendOnline)
            {
                UpdateBackendBadge(false);
                ClearTicker();
                ClearMarketQuotes();
                _engineDrawer?.ClearDisplay();
            }
            return;
        }

        if (_sessionPending)
        {
            await VerifySessionAsync();
            return;
        }
        if (!_host.PublicStreamsEnabled || WorkspaceBlocked) return;
        await Task.WhenAll(RefreshAccountTickerAsync(), RefreshMarketTickerAsync());
        if (Api.AuthRequired) await LockAndShowLoginWindowAsync(callLogout: false);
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
            if (_isLocked || _forceExit) return;
            _guardianBanner.IsVisible = false;
            UpdateBackendBadge(true);
            if (!_sessionPending)
            {
                SuspendWorkspace();
                ShowConnectionPage();
            }
            await VerifySessionAsync();
            if (!WorkspaceBlocked) ShowToast("引擎已重新连接，已核实当前会话", "ok");
        }
        catch { }
    }

    private void OnBackendSseEvent(BackendStreamEvent ev)
    {
        long version = DesktopCacheService.SessionVersion;
        Dispatcher.UIThread.Post(() =>
        {
            if (_isLocked || version != DesktopCacheService.SessionVersion || !_host.PublicStreamsEnabled) return;
            _engineDrawer?.AppendStreamEvent(ev.EventType, ev.Data);
            if (_host.PrivacyMasked || _bossStealthHidden) return;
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
        bool changed = _backendOnline != online;
        _backendOnline = online;
        _statusPingTxt.Text = LocaleService.Tr(BackendStatusLabel);
        _healthDot.Fill = new SolidColorBrush(Color.Parse(online ? "#22C55E" : "#EF4444"));
        if (changed || !online) _tickerMarketTxt.Text = LocaleService.Tr(online ? _marketPhase : "连接失败");
    }

    public async Task RefreshCurrentViewAsync(bool silent = false)
    {
        if (WorkspaceBlocked || !_views.TryGetValue(_activeKey, out var view)) return;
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
        if (WorkspaceBlocked) return;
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
        if (WorkspaceBlocked) return;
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
        win.Closed += (_, _) =>
        {
            if (content is IDisposable disposable) disposable.Dispose();
            _tearOffWindows.Remove(moduleKey);
        };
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

    // 进入页面后仅在等待超过短暂过渡时展示，轮询不打扰阅读。
    private async Task RefreshOnEntryAsync()
    {
        int visit = ++_pageVisit;
        _pageWaiting = false;
        UpdateActivity();
        var work = RefreshCurrentViewAsync(silent: true);
        if (!work.IsCompleted && await Task.WhenAny(work, Task.Delay(160)) != work && visit == _pageVisit && !WorkspaceBlocked)
        {
            _pageWaiting = true;
            UpdateActivity();
        }
        try { await work; }
        finally
        {
            if (visit == _pageVisit && _pageWaiting) { _pageWaiting = false; UpdateActivity(); }
        }
    }

    public void SetGlobalBusy(bool busy, string? text)
    {
        _busyDepth = Math.Max(0, _busyDepth + (busy ? 1 : -1));
        _busyLabel = busy ? text : null;
        UpdateActivity();
    }

    private void UpdateActivity()
    {
        bool active = _busyDepth > 0 || _pageWaiting;
        _busyPulse.IsVisible = active;
        _statusBusyTxt.Text = !active ? "" : LocaleService.Tr(_busyLabel ?? (_pageWaiting ? "加载页面数据…" : "处理中…"));
    }

    private void NoticesChanged() => Dispatcher.UIThread.Post(() =>
    {
        if (NotificationCenterService.DoNotDisturb) ClearNoticePopup();
        RefreshNotificationCenterUi();
    });

    private bool AllowNotice => !WorkspaceBlocked && !_host.PrivacyMasked && !_bossStealthHidden &&
        _setupPreview == null && !NotificationCenterService.DoNotDisturb;

    private void NoticeAdded(NotificationCenterService.NotifItem item)
    {
        long session = DesktopCacheService.SessionVersion;
        if (NotificationCenterService.DoNotDisturb) return;
        Dispatcher.UIThread.Post(() =>
        {
            if (!AllowNotice || session != DesktopCacheService.SessionVersion) return;
            _pendingNotices.Add(item);
            _noticeTimer.Start();
        });
    }

    private void ClearNoticePopup()
    {
        _noticeTimer.Stop();
        _pendingNotices.Clear();
        _toastTimer.Stop();
        _toastBorder.IsVisible = false;
        _toastText.Text = "";
    }

    private void FlushNotices()
    {
        _noticeTimer.Stop();
        var batch = _pendingNotices.OrderByDescending(i => i.Category == "risk").ToList();
        _pendingNotices.Clear();
        if (!AllowNotice || batch.Count == 0) return;
        var first = batch[0];
        if (!IsVisible || WindowState == WindowState.Minimized || !IsActive && ShowInTaskbar)
        {
            App.ShowTrayBalloon(first.Category == "risk" ? "风控提醒" : "交易终端提醒",
                $"收到 {batch.Count} 条新消息，请在通知中心查看。");
            return;
        }
        var text = string.Join("\n", batch.Take(4).Select(i => $"{i.Title}   {i.Message}"));
        if (batch.Count > 4) text += $"\n另有 {batch.Count - 4} 条，请查看通知中心";
        ShowToast(text, first.Level);
    }

    public void ShowToast(string message, string level = "ok")
    {
        _toastText.Text = LocaleService.Tr(message);
        _toastBorder.BorderBrush = new SolidColorBrush(Color.Parse(level == "error" ? "#EF4444" : "#3B82F6"));
        MotionEngine.PlayToastIn(_toastBorder);
        _toastTimer.Stop();
        _toastTimer.Start();
    }

    private bool _executionDialogOpen;

    private async Task ShowExecutionModeAsync()
    {
        if (_executionDialogOpen || WorkspaceBlocked || Api.AuthRequired) return;
        if (_host.PrivacyMasked) { ShowToast("请先退出隐私模式再核对实盘权限", "warn"); return; }
        long session = DesktopCacheService.SessionVersion;
        _executionDialogOpen = true;
        try
        {
            var dialog = new ExecutionModeWindow(_host);
            await ModalBlurHost.ShowDialogWithBlurAsync(dialog, this);
            if (WorkspaceBlocked || Api.AuthRequired || session != DesktopCacheService.SessionVersion) return;
            if (dialog.Requested)
            {
                _host.InvalidateAccounts();
                await SyncInitialVenueConfigAsync();
                if (WorkspaceBlocked || session != DesktopCacheService.SessionVersion) return;
                await Task.WhenAll(RefreshCurrentViewAsync(), RefreshHeartbeatAndTickerAsync());
            }
            if (dialog.OpenVault && session == DesktopCacheService.SessionVersion)
                NavigateToSettingsSection("security-vault");
        }
        catch { ShowToast("未能核实实盘状态，请重新打开检查", "error"); }
        finally { _executionDialogOpen = false; }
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
                NotificationCenterService.Push("紧急停止", dlg.ResultMessage, "risk", "error");
                ShowToast(dlg.ResultMessage, "error");
                await RefreshCurrentViewAsync();
            }
        }
        catch (Exception ex) { App.LogCrash("OpenKillDialog", ex); }
    }

    public void OpenResumeDialog() => _ = OpenResumeDialogAsync();

    public async Task OpenResumeDialogAsync()
    {
        if (WorkspaceBlocked) return;
        try
        {
            var dlg = new KillResumeDialog(Api, isKill: false);
            await ModalBlurHost.ShowDialogWithBlurAsync(dlg, this);
            if (dlg.Succeeded)
            {
                NotificationCenterService.Push("解除急停", dlg.ResultMessage, "risk", "ok");
                ShowToast(dlg.ResultMessage, "ok");
                await RefreshCurrentViewAsync();
            }
        }
        catch (Exception ex) { App.LogCrash("OpenResumeDialog", ex); }
    }

    public void ToggleNotificationCenter()
    {
        if (WorkspaceBlocked) return;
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
        if (!MotionEngine.Enabled)
        {
            _notifPanelBorder.IsVisible = open;
            _notifPanelBorder.Opacity = open ? 1 : 0;
            _notifTranslate.Y = 0;
            _notifScale.ScaleX = _notifScale.ScaleY = 1;
            return;
        }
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

        var items = _host.PrivacyMasked ? new List<NotificationCenterService.NotifItem>() : NotificationCenterService.GetSnapshot(_activeNotifCat);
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
                FontSize = UiScale.Caption,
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
            var hdr = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*,Auto"), ColumnSpacing = UiScale.Unit };
            hdr.Children.Add(UiFactory.Badge(catLbl, out _, accentHex, $"#24{accentHex.TrimStart('#')}"));
            var tTxt = new TextBlock { Text = LocaleService.Tr(it.Title), FontSize = UiScale.Caption, FontWeight = FontWeight.SemiBold, VerticalAlignment = VerticalAlignment.Center, TextTrimming = TextTrimming.CharacterEllipsis };
            var tsTxt = new TextBlock { Text = it.CreatedAt.ToString("HH:mm:ss"), FontSize = UiScale.Micro, Classes = { "caption", "mono" }, VerticalAlignment = VerticalAlignment.Center, Tag = "keep_locale" };
            Grid.SetColumn(tTxt, 1); Grid.SetColumn(tsTxt, 2);
            hdr.Children.Add(tTxt); hdr.Children.Add(tsTxt);

            var body = new StackPanel { Spacing = UiScale.Unit };
            body.Children.Add(hdr);
            body.Children.Add(new TextBlock { Text = LocaleService.Tr(it.Message), FontSize = UiScale.Caption, Classes = { "muted" }, TextWrapping = TextWrapping.Wrap });

            var card = new Border
            {
                CornerRadius = UiScale.Medium,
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
        if (WorkspaceBlocked) return;
        try
        {
            CloseSearchDrop();
            long previous = DesktopCacheService.SessionVersion;
            string endpoint = Api.BaseUrl;
            var wiz = new OnboardingWindow(_host, startStep);
            await ModalBlurHost.ShowDialogWithBlurAsync(wiz, this);
            if (previous != DesktopCacheService.SessionVersion &&
                !await RefreshAfterSetupAsync(previous, endpoint)) return;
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
            new("NVDA", "英伟达 · 美股行情与盘口", "美股", "IconTrade", "nvda nvidia 英伟达", () => OpenSymbolInTerminal("tradfi", "NVDA")),
            new("QQQ", "纳指 100 ETF · 美股 K 线", "美股", "IconTrade", "qqq nasdaq 纳指", () => OpenSymbolInTerminal("tradfi", "QQQ")),
            new("SPY", "标普 500 ETF · 美股 K 线", "美股", "IconTrade", "spy sp500 标普", () => OpenSymbolInTerminal("tradfi", "SPY")),
            new("MU", "美光科技 · 美股 K 线", "美股", "IconTrade", "mu micron 美光", () => OpenSymbolInTerminal("tradfi", "MU")),
            new("AVGO", "博通 · 美股 K 线", "美股", "IconTrade", "avgo broadcom 博通", () => OpenSymbolInTerminal("tradfi", "AVGO")),
            new("AAPL", "苹果 · 美股 K 线", "美股", "IconTrade", "aapl apple 苹果", () => OpenSymbolInTerminal("tradfi", "AAPL")),
            new("BTCUSDT", "比特币 · 加密行情与盘口", "加密", "IconCrypto", "btc btcusdt 比特币", () => OpenSymbolInTerminal("crypto", "BTCUSDT")),
            new("ETHUSDT", "以太坊 · 加密行情与盘口", "加密", "IconCrypto", "eth ethusdt 以太坊", () => OpenSymbolInTerminal("crypto", "ETHUSDT")),
            new("SOLUSDT", "Solana · 加密行情", "加密", "IconCrypto", "sol solusdt", () => OpenSymbolInTerminal("crypto", "SOLUSDT")),
            .. WorkspaceNavigation.Pages.Select(page => new QuickSearchItem(page.Label, page.Detail,
                page.Keycap.Length > 0 ? $"Ctrl+{page.Keycap}" : "", page.Icon,
                $"{page.Key} {page.Short} {page.Label} {page.Detail}" + (page.Key == "home" ? " 首页" : ""),
                () => NavigateTo(page.Key))),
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
            new("> 打开 AI Copilot", "账户来源、持仓集中度、对账与模型问答", "Ctrl+J", "IconAssistant", "ai copilot 指挥官 诊断 对话", () => ToggleCopilotDrawer()),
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
            new("> 量化实盘", "核对实盘授权、自动下单上限或切回模拟", "指令", "IconShield", "实盘 自动下单 模拟 授权 live", () => _ = ShowExecutionModeAsync()),
            new("> 紧急停止全部交易", "核对急停影响并确认", "Alt+Shift+K", "IconKill", "kill stop 紧急停止 熔断", () => OpenKillDialog()),
        ];
    }

    private void FocusTopSearch()
    {
        if (WorkspaceBlocked) return;
        _topSearchBox.Focus();
        _topSearchBox.SelectAll();
        OpenSearchDrop(_topSearchBox.Text ?? "");
    }

    private void OpenSearchDrop(string query)
    {
        string q = query.Trim();
        var matched = string.IsNullOrEmpty(q)
            ? _searchItems.Where(i => i.Shortcut.StartsWith("Ctrl+", StringComparison.Ordinal)).Take(10).ToList()
            : _searchItems.Where(i =>
                i.Title.Contains(q, StringComparison.OrdinalIgnoreCase)
                || i.Subtitle.Contains(q, StringComparison.OrdinalIgnoreCase)
                || i.Keywords.Contains(q, StringComparison.OrdinalIgnoreCase)).Take(10).ToList();

        string upper = q.ToUpperInvariant().Replace("/", "").Replace("-", "");
        if (upper.Length is >= 1 and <= 12 && upper.All(char.IsAsciiLetterOrDigit))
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
            var t1 = new TextBlock { Text = item.Title, FontSize = UiScale.Body, FontWeight = FontWeight.Medium, Margin = new Thickness(4, 0, 10, 0), VerticalAlignment = VerticalAlignment.Center };
            var t2 = new TextBlock { Text = item.Subtitle, FontSize = UiScale.Caption, Classes = { "muted" }, TextTrimming = TextTrimming.CharacterEllipsis, VerticalAlignment = VerticalAlignment.Center };
            var pill = new Border { CornerRadius = UiScale.Small, Padding = new Thickness(6, 1.5), Margin = new Thickness(8, 0, 0, 0), VerticalAlignment = VerticalAlignment.Center, Child = new TextBlock { Text = item.Shortcut, FontSize = UiScale.Micro, Classes = { "caption", "mono" } } };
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
        if (_searchPopup.IsOpen) _searchPopup.IsOpen = false;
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
        if (WorkspaceBlocked) return;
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
        if (WorkspaceBlocked) return;
        if (_host.PrivacyMasked) { ShowToast("请先退出隐匿模式再打开助手", "warn"); return; }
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

    internal void PreparePositionQuestion(string question)
    {
        if (!WorkspaceBlocked && !_host.PrivacyMasked) EnsureCopilotWindow().PrepareQuestion(question, this);
    }

    public void OpenCopilotWithPrompt(string question)
    {
        if (WorkspaceBlocked || _host.PrivacyMasked) return;
        CloseSearchDrop();
        CloseNotificationCenter();
        EnsureCopilotWindow().AskExternally(question, this);
    }

    public void ToggleWallboardMode()
    {
        if (_navExpanded) SetNavDrawerOpen(false);
        _wallboardMode = !_wallboardMode;
        _topBarBorder.IsVisible = !_wallboardMode;
        _navRailBorder.IsVisible = !_wallboardMode;
        _statusBarBorder.IsVisible = !_wallboardMode;
        if (_wallboardMode)
        {
            _beforeWallboard = WindowState;
            WindowState = WindowState.FullScreen;
            ShowToast("已进入 Lumen F11 大屏墙模式（按 F11 或 Esc 退出）", "ok");
        }
        else
        {
            WindowState = _beforeWallboard;
        }
    }

    public void ToggleBossKeyStealth()
    {
        if (_isLocked) return;
        if (!_bossStealthHidden)
        {
            _bossStealthHidden = true;
            _setupPreview?.Hide();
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
        if (WorkspaceBlocked) return;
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
        if (RunShortcut(e)) { e.Handled = true; return; }
        if (e.Key == Key.F11) { e.Handled = true; ToggleWallboardMode(); return; }
        if (e.Key == Key.Escape)
        {
            if (_copilotWin?.IsVisible == true) { _copilotWin.Hide(); e.Handled = true; return; }
            if (_notifOpen) { CloseNotificationCenter(); e.Handled = true; return; }
            if (_searchPopup.IsOpen) { CloseSearchDrop(); e.Handled = true; return; }
            if (_navExpanded) { SetNavDrawerOpen(false); e.Handled = true; return; }
            if (_engineDrawer?.IsExpanded == true) { _engineDrawer.SetExpanded(false); e.Handled = true; return; }
            if (_wallboardMode) { ToggleWallboardMode(); e.Handled = true; return; }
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
        else if (ctrl && e.Key == Key.OemComma) { e.Handled = true; NavigateTo("settings"); }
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
}

