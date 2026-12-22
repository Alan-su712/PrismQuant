using System.Text.Json;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Input;
using Avalonia.Layout;
using Avalonia.Media;
using Avalonia.Styling;
using Avalonia.Threading;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Dialogs;

public sealed record FirstRunSetupResult(
    bool Completed,
    string Persona,
    string DefaultWorkspace,
    bool ThemeDark,
    string Language,
    bool BackendReady,
    bool Authenticated);

/// <summary>
/// 独立纯新手首次启动引导窗 (OOBE · 无需 WorkstationHost 即可在 MainWindow/LoginWindow 之前独立运行)：
/// - Step 1: 欢迎 + 嵌入式 Python 3.12 一体机引擎实时自检与后台静默拉起
/// - Step 2: 身份与默认启动工作区（纯新手模拟护航 / 市场分析终端 / 专业量化引擎）
/// - Step 3: 语言、主题与可选本地管理员密码（默认 127.0.0.1 免密直通，若开启则自动承接登录态不再弹登录框）
/// - Step 4: 配置总览与一键启动工作站
/// </summary>
public sealed class FirstRunSetupWindow : Window
{
    private readonly PrismApiClient _api;
    private readonly BackendHostService _backend;
    private readonly EmbeddedEngineInfo _engineInfo;

    private readonly Border _stepHost;
    private readonly TextBlock _stepTitle;
    private readonly TextBlock _stepSub;
    private readonly TextBlock _stepCounter;
    private readonly Button _btnPrev;
    private readonly Button _btnNext;
    private readonly Button _btnSkip;
    private readonly Border[] _stepDots = new Border[4];

    // 引擎实时自检状态条
    private readonly Avalonia.Controls.Shapes.Ellipse _engDot;
    private readonly TextBlock _engStatusTxt;
    private readonly Button _btnRetryEngine;

    // 交互选择态
    private int _step;
    private string _persona = "novice";          // novice | trader | engineer
    private string _defaultWorkspace = "market"; // market | engine | research
    private bool _themeDark = true;
    private string _language = "zh-CN";
    private bool _enableAdminPass;
    private string _adminUser = "admin";
    private string _adminPass = string.Empty;
    private string _adminPassConfirm = string.Empty;
    private bool _backendReady;
    private bool _authenticated = true;
    private bool _busy;
    private CancellationTokenSource? _probeCts;

    private readonly TextBlock _errBanner;

    public FirstRunSetupResult? Result { get; private set; }

    public FirstRunSetupWindow(PrismApiClient api, BackendHostService backend, EmbeddedEngineInfo engineInfo)
    {
        _api = api;
        _backend = backend;
        _engineInfo = engineInfo;

        Title = "PrismQuant · 首次启动向导";
        Width = 860;
        Height = 580;
        MinWidth = 760;
        MinHeight = 520;
        CanResize = false;
        WindowStartupLocation = WindowStartupLocation.CenterScreen;
        SystemDecorations = SystemDecorations.BorderOnly;
        ExtendClientAreaToDecorationsHint = true;
        ExtendClientAreaChromeHints = Avalonia.Platform.ExtendClientAreaChromeHints.NoChrome;
        RequestedThemeVariant = ThemeVariant.Dark;
        Background = Brushes.Transparent;

        var outer = new Border
        {
            CornerRadius = new CornerRadius(14),
            ClipToBounds = true,
            BorderThickness = new Thickness(1),
            BorderBrush = new SolidColorBrush(Color.Parse("#243045")),
            Background = new SolidColorBrush(Color.Parse("#0B111B")),
        };

        var shell = new Grid { ColumnDefinitions = new ColumnDefinitions("248,*") };

        // ─── 左侧：极简科技品牌与 4 步进度轨 ────────────────────────────────
        var leftPanel = new Grid
        {
            Background = new LinearGradientBrush
            {
                StartPoint = new RelativePoint(0, 0, RelativeUnit.Relative),
                EndPoint = new RelativePoint(1, 1, RelativeUnit.Relative),
                GradientStops =
                {
                    new GradientStop(Color.Parse("#090F1A"), 0),
                    new GradientStop(Color.Parse("#0F1B2E"), 0.55),
                    new GradientStop(Color.Parse("#080D16"), 1),
                },
            },
            RowDefinitions = new RowDefinitions("Auto,*,Auto"),
        };
        leftPanel.PointerPressed += (_, e) =>
        {
            if (e.GetCurrentPoint(this).Properties.IsLeftButtonPressed) BeginMoveDrag(e);
        };

        var brandStack = new StackPanel { Spacing = 8, Margin = new Thickness(22, 26, 18, 12) };
        var brandRow = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 10, VerticalAlignment = VerticalAlignment.Center };
        brandRow.Children.Add(UiFactory.MakePrismLogo(34));
        var brandTextStack = new StackPanel { VerticalAlignment = VerticalAlignment.Center };
        brandTextStack.Children.Add(new TextBlock { Text = "PrismQuant", FontSize = 18, FontWeight = FontWeight.Bold, Foreground = Brushes.White });
        brandTextStack.Children.Add(new TextBlock { Text = "Lumen OS 2.0 · Workstation", FontSize = 10.5, Foreground = new SolidColorBrush(Color.Parse("#64748B")) });
        brandRow.Children.Add(brandTextStack);
        brandStack.Children.Add(brandRow);

        brandStack.Children.Add(new TextBlock
        {
            Text = "双核原生量化工作站\n市场分析终端 × 量化引擎",
            FontSize = 11.5,
            Foreground = new SolidColorBrush(Color.Parse("#94A3B8")),
            LineHeight = 18,
            Margin = new Thickness(0, 6, 0, 0),
        });
        Grid.SetRow(brandStack, 0);
        leftPanel.Children.Add(brandStack);

        // 4 步导航指示器
        var stepsStack = new StackPanel { Spacing = 12, Margin = new Thickness(22, 14, 18, 10), VerticalAlignment = VerticalAlignment.Center };
        string[] stepLabels =
        [
            "1. 一体机引擎自检",
            "2. 选择身份与工作区",
            "3. 外观与安全策略",
            "4. 启动量化工作站",
        ];
        for (int i = 0; i < 4; i++)
        {
            var row = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 10, VerticalAlignment = VerticalAlignment.Center };
            var dot = new Border
            {
                Width = 22,
                Height = 22,
                CornerRadius = new CornerRadius(11),
                Background = new SolidColorBrush(Color.Parse("#1E293B")),
                BorderThickness = new Thickness(1),
                BorderBrush = new SolidColorBrush(Color.Parse("#334155")),
                Child = new TextBlock
                {
                    Text = (i + 1).ToString(),
                    FontSize = 11,
                    FontWeight = FontWeight.SemiBold,
                    Foreground = new SolidColorBrush(Color.Parse("#94A3B8")),
                    HorizontalAlignment = HorizontalAlignment.Center,
                    VerticalAlignment = VerticalAlignment.Center,
                },
            };
            _stepDots[i] = dot;
            row.Children.Add(dot);
            row.Children.Add(new TextBlock
            {
                Text = stepLabels[i],
                FontSize = 12,
                Foreground = new SolidColorBrush(Color.Parse("#CBD5E1")),
                VerticalAlignment = VerticalAlignment.Center,
            });
            stepsStack.Children.Add(row);
        }
        Grid.SetRow(stepsStack, 1);
        leftPanel.Children.Add(stepsStack);

        var footerLeft = new StackPanel { Spacing = 4, Margin = new Thickness(22, 0, 18, 18) };
        footerLeft.Children.Add(new TextBlock
        {
            Text = engineInfo.IsBundled ? $"内嵌 Python {engineInfo.PythonVersion}" : "本地托管 Python 引擎",
            FontSize = 10.5,
            Foreground = new SolidColorBrush(Color.Parse("#38BDF8")),
        });
        footerLeft.Children.Add(new TextBlock
        {
            Text = "© 2025-2026 Prism Studio",
            FontSize = 10,
            Foreground = new SolidColorBrush(Color.Parse("#475569")),
        });
        Grid.SetRow(footerLeft, 2);
        leftPanel.Children.Add(footerLeft);

        Grid.SetColumn(leftPanel, 0);
        shell.Children.Add(leftPanel);

        // ─── 右侧：主步骤内容区 ─────────────────────────────────────────────
        var rightGrid = new Grid
        {
            Background = new SolidColorBrush(Color.Parse("#0D131F")),
            RowDefinitions = new RowDefinitions("Auto,Auto,*,Auto,Auto"),
        };

        // 顶部拖拽栏 + 引擎实时状态胶囊 + 关闭按钮
        var topBar = new Grid
        {
            ColumnDefinitions = new ColumnDefinitions("*,Auto,Auto"),
            Margin = new Thickness(24, 16, 16, 8),
        };
        topBar.PointerPressed += (_, e) =>
        {
            if (e.GetCurrentPoint(this).Properties.IsLeftButtonPressed) BeginMoveDrag(e);
        };

        _engDot = new Avalonia.Controls.Shapes.Ellipse
        {
            Width = 8,
            Height = 8,
            Fill = new SolidColorBrush(Color.Parse("#F59E0B")),
            VerticalAlignment = VerticalAlignment.Center,
        };
        _engStatusTxt = new TextBlock
        {
            Text = "正在检测并自动唤醒本地量化引擎…",
            FontSize = 11.5,
            Foreground = new SolidColorBrush(Color.Parse("#CBD5E1")),
            VerticalAlignment = VerticalAlignment.Center,
        };
        _btnRetryEngine = new Button
        {
            Content = "重试",
            FontSize = 11,
            Padding = new Thickness(8, 2),
            CornerRadius = new CornerRadius(5),
            Background = new SolidColorBrush(Color.Parse("#1E293B")),
            Foreground = new SolidColorBrush(Color.Parse("#93C5FD")),
            BorderThickness = new Thickness(0),
            IsVisible = false,
            Cursor = new Cursor(StandardCursorType.Hand),
        };
        _btnRetryEngine.Click += (_, _) => StartEngineBootstrapProbe();

        var engPill = new Border
        {
            CornerRadius = new CornerRadius(999),
            Padding = new Thickness(10, 5),
            Background = new SolidColorBrush(Color.Parse("#131C2E")),
            BorderThickness = new Thickness(1),
            BorderBrush = new SolidColorBrush(Color.Parse("#1E2D45")),
            HorizontalAlignment = HorizontalAlignment.Left,
            Child = new StackPanel
            {
                Orientation = Orientation.Horizontal,
                Spacing = 7,
                Children = { _engDot, _engStatusTxt, _btnRetryEngine },
            },
        };
        Grid.SetColumn(engPill, 0);
        topBar.Children.Add(engPill);

        _stepCounter = new TextBlock
        {
            Text = "1 / 4",
            FontSize = 11,
            Foreground = new SolidColorBrush(Color.Parse("#64748B")),
            VerticalAlignment = VerticalAlignment.Center,
            Margin = new Thickness(8, 0, 12, 0),
        };
        Grid.SetColumn(_stepCounter, 1);
        topBar.Children.Add(_stepCounter);

        var btnClose = new Button
        {
            Content = UiFactory.MakeIcon("IconClose", 12, new SolidColorBrush(Color.Parse("#94A3B8"))),
            Width = 28,
            Height = 28,
            Background = Brushes.Transparent,
            BorderThickness = new Thickness(0),
            Cursor = new Cursor(StandardCursorType.Hand),
        };
        btnClose.Click += (_, _) =>
        {
            Result = new FirstRunSetupResult(false, _persona, _defaultWorkspace, _themeDark, _language, _backendReady, false);
            Close();
        };
        Grid.SetColumn(btnClose, 2);
        topBar.Children.Add(btnClose);
        Grid.SetRow(topBar, 0);
        rightGrid.Children.Add(topBar);

        // 标题头
        var hdr = new StackPanel { Spacing = 4, Margin = new Thickness(24, 4, 24, 12) };
        _stepTitle = new TextBlock { FontSize = 20, FontWeight = FontWeight.Bold, Foreground = Brushes.White };
        _stepSub = new TextBlock { FontSize = 12, Foreground = new SolidColorBrush(Color.Parse("#94A3B8")), TextWrapping = TextWrapping.Wrap };
        hdr.Children.Add(_stepTitle);
        hdr.Children.Add(_stepSub);
        Grid.SetRow(hdr, 1);
        rightGrid.Children.Add(hdr);

        // 步骤主体容器
        _stepHost = new Border { Margin = new Thickness(24, 0, 24, 8) };
        Grid.SetRow(_stepHost, 2);
        rightGrid.Children.Add(_stepHost);

        // 错误提示条
        _errBanner = new TextBlock
        {
            FontSize = 11.5,
            Foreground = new SolidColorBrush(Color.Parse("#F87171")),
            Margin = new Thickness(24, 0, 24, 6),
            TextWrapping = TextWrapping.Wrap,
            IsVisible = false,
        };
        Grid.SetRow(_errBanner, 3);
        rightGrid.Children.Add(_errBanner);

        // 底部操作栏
        var bottomBar = new Grid
        {
            ColumnDefinitions = new ColumnDefinitions("Auto,*,Auto,Auto"),
            Margin = new Thickness(24, 8, 24, 20),
        };
        _btnSkip = new Button
        {
            Content = "稍后配置，直接以新手模拟模式进入",
            FontSize = 11.5,
            Background = Brushes.Transparent,
            BorderThickness = new Thickness(0),
            Foreground = new SolidColorBrush(Color.Parse("#64748B")),
            Cursor = new Cursor(StandardCursorType.Hand),
            VerticalAlignment = VerticalAlignment.Center,
        };
        _btnSkip.Click += async (_, _) => await FinishOobeAsync(quickSkip: true);
        Grid.SetColumn(_btnSkip, 0);
        bottomBar.Children.Add(_btnSkip);

        _btnPrev = new Button
        {
            Content = "上一步",
            Padding = new Thickness(16, 8),
            CornerRadius = new CornerRadius(8),
            Background = new SolidColorBrush(Color.Parse("#1A2334")),
            Foreground = new SolidColorBrush(Color.Parse("#CBD5E1")),
            BorderThickness = new Thickness(1),
            BorderBrush = new SolidColorBrush(Color.Parse("#2A364B")),
            Margin = new Thickness(0, 0, 10, 0),
            Cursor = new Cursor(StandardCursorType.Hand),
        };
        _btnPrev.Click += (_, _) =>
        {
            if (_step > 0) RenderStep(_step - 1);
        };
        Grid.SetColumn(_btnPrev, 2);
        bottomBar.Children.Add(_btnPrev);

        _btnNext = new Button
        {
            Content = "下一步 →",
            Padding = new Thickness(20, 8),
            CornerRadius = new CornerRadius(8),
            Background = new SolidColorBrush(Color.Parse("#2563EB")),
            Foreground = Brushes.White,
            FontWeight = FontWeight.SemiBold,
            BorderThickness = new Thickness(0),
            Cursor = new Cursor(StandardCursorType.Hand),
        };
        _btnNext.Click += async (_, _) =>
        {
            if (_step < 3) RenderStep(_step + 1);
            else await FinishOobeAsync(quickSkip: false);
        };
        Grid.SetColumn(_btnNext, 3);
        bottomBar.Children.Add(_btnNext);

        Grid.SetRow(bottomBar, 4);
        rightGrid.Children.Add(bottomBar);

        Grid.SetColumn(rightGrid, 1);
        shell.Children.Add(rightGrid);
        outer.Child = shell;
        Content = outer;

        Opened += (_, _) =>
        {
            RenderStep(0);
            StartEngineBootstrapProbe();
        };
        Closed += (_, _) =>
        {
            try { _probeCts?.Cancel(); _probeCts?.Dispose(); } catch { }
        };
    }

    private void StartEngineBootstrapProbe()
    {
        try { _probeCts?.Cancel(); _probeCts?.Dispose(); } catch { }
        _probeCts = new CancellationTokenSource();
        var ct = _probeCts.Token;

        _engDot.Fill = new SolidColorBrush(Color.Parse("#F59E0B"));
        _engStatusTxt.Text = _engineInfo.IsBundled
            ? $"正在唤醒内置一体机引擎 (Python {_engineInfo.PythonVersion})…"
            : "正在唤醒本地 PrismQuant 量化引擎…";
        _btnRetryEngine.IsVisible = false;

        _ = Task.Run(async () =>
        {
            bool ready = await BackendHostService.ProbeHealthAsync(900);
            if (!ready && !ct.IsCancellationRequested)
            {
                var st = await _backend.EnsureFullStackReadyAsync(preferFullStack: true);
                ready = st.Ready;
            }
            if (ct.IsCancellationRequested) return;
            _backendReady = ready;
            Dispatcher.UIThread.Post(() =>
            {
                if (ready)
                {
                    _engDot.Fill = new SolidColorBrush(Color.Parse("#22C55E"));
                    _engStatusTxt.Text = _engineInfo.IsBundled
                        ? $"内置一体机引擎已在线 · 127.0.0.1 ({_engineInfo.PythonVersion})"
                        : "本地量化引擎与看板已在线 (127.0.0.1)";
                    _btnRetryEngine.IsVisible = false;
                }
                else
                {
                    _engDot.Fill = new SolidColorBrush(Color.Parse("#EF4444"));
                    _engStatusTxt.Text = "引擎仍在初始化中（可继续配置，进入主窗后会自动续连）";
                    _btnRetryEngine.IsVisible = true;
                }
            });
        }, ct);
    }

    private void RenderStep(int idx)
    {
        _step = Math.Clamp(idx, 0, 3);
        _errBanner.IsVisible = false;
        _stepCounter.Text = $"{_step + 1} / 4";
        _btnPrev.IsVisible = _step > 0;
        _btnNext.Content = _step == 3 ? "启动 PrismQuant 工作站" : "下一步 →";

        for (int i = 0; i < 4; i++)
        {
            var dot = _stepDots[i];
            if (i < _step)
            {
                dot.Background = new SolidColorBrush(Color.Parse("#14532D"));
                dot.BorderBrush = new SolidColorBrush(Color.Parse("#22C55E"));
                if (dot.Child is TextBlock tb) { tb.Text = "✓"; tb.Foreground = new SolidColorBrush(Color.Parse("#4ADE80")); }
            }
            else if (i == _step)
            {
                dot.Background = new SolidColorBrush(Color.Parse("#2563EB"));
                dot.BorderBrush = new SolidColorBrush(Color.Parse("#60A5FA"));
                if (dot.Child is TextBlock tb) { tb.Text = (i + 1).ToString(); tb.Foreground = Brushes.White; }
            }
            else
            {
                dot.Background = new SolidColorBrush(Color.Parse("#1E293B"));
                dot.BorderBrush = new SolidColorBrush(Color.Parse("#334155"));
                if (dot.Child is TextBlock tb) { tb.Text = (i + 1).ToString(); tb.Foreground = new SolidColorBrush(Color.Parse("#94A3B8")); }
            }
        }

        _stepHost.Child = _step switch
        {
            0 => BuildStep1Welcome(),
            1 => BuildStep2Persona(),
            2 => BuildStep3PrefsAndSecurity(),
            _ => BuildStep4Summary(),
        };
    }

    private Control BuildStep1Welcome()
    {
        _stepTitle.Text = "欢迎使用 PrismQuant 桌面工作站";
        _stepSub.Text = "检测到这是你首次启动本机桌面端。已完成零配置安全隔离：所有实盘通道默认上锁，全程可零资金风险体验完整引擎。";

        var sp = new StackPanel { Spacing = 12, VerticalAlignment = VerticalAlignment.Center };

        sp.Children.Add(MakeFeatureCard(
            "内置一体机引擎与零依赖运行",
            _engineInfo.Summary + "。数据隔离保存在本机用户目录，无需手动配置 Python 环境变量。",
            "#38BDF8"));

        sp.Children.Add(MakeFeatureCard(
            "双核专业工作区：市场终端 × 量化引擎",
            "融合 FlowSurface 风格可分屏停靠 + 4 色标联动看板，与 VeighNa 风格策略生命周期主控台 + Ctrl+~ 实时底部引擎抽屉。",
            "#22C55E"));

        sp.Children.Add(MakeFeatureCard(
            "AlphaForge 抗过拟合与零未来函数护城河",
            "内置多截断点前缀不变性安检仪、Purged-WF / CPCV-PBO / DSR 门禁、AST 因子尸检墓地与 3 槽位影子盲测竞技场。",
            "#A78BFA"));

        return sp;
    }

    private Control BuildStep2Persona()
    {
        _stepTitle.Text = "选择你的使用身份与默认首屏";
        _stepSub.Text = "进入主窗后随时可在顶栏一键切换全部工作区，这里仅决定你的首屏起点与护航级别。";

        var sp = new StackPanel { Spacing = 10, VerticalAlignment = VerticalAlignment.Center };

        sp.Children.Add(MakePersonaCard(
            "novice", "market",
            "纯新手模拟护航（推荐首次体验）",
            "默认进入「市场终端」并展开顶部新手任务条，全程锁定 $10,000 模拟盘，支持零 API 体验行情与策略演练。",
            "#22C55E"));

        sp.Children.Add(MakePersonaCard(
            "trader", "market",
            "市场分析与订单流交易员",
            "默认进入「Market Terminal」多面板停靠工作区（K线 / L1-L2 盘口 / OPRA 期权链 / 12 板块热力图色标联动）。",
            "#38BDF8"));

        sp.Children.Add(MakePersonaCard(
            "engineer", "engine",
            "专业量化引擎与科研开发者",
            "默认进入「Quant Engine」策略运行主控台 + 底部委托/持仓/日志抽屉，直连 AlphaForge 防泄漏与影子竞技场。",
            "#A78BFA"));

        return sp;
    }

    private Control BuildStep3PrefsAndSecurity()
    {
        _stepTitle.Text = "界面外观与本地安全策略";
        _stepSub.Text = "本机 127.0.0.1 默认免密直通，避免繁琐登录弹窗；如电脑为多人共用，也可在此一键开启管理员密码保护。";

        var sp = new StackPanel { Spacing = 14 };

        // 主题与语言行
        var rowPref = new Grid { ColumnDefinitions = new ColumnDefinitions("*,12,*") };

        var themeCard = new Border
        {
            CornerRadius = new CornerRadius(10),
            Padding = new Thickness(14),
            Background = new SolidColorBrush(Color.Parse("#121B2B")),
            BorderThickness = new Thickness(1),
            BorderBrush = new SolidColorBrush(Color.Parse("#1F2D42")),
        };
        var tStack = new StackPanel { Spacing = 8 };
        tStack.Children.Add(new TextBlock { Text = "视觉主题", FontSize = 12, FontWeight = FontWeight.SemiBold, Foreground = Brushes.White });
        var tBtns = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8 };
        var bDark = MakeToggleChip("深色碳墨 (推荐)", _themeDark, () => { _themeDark = true; RenderStep(2); });
        var bLight = MakeToggleChip("浅色云雾", !_themeDark, () => { _themeDark = false; RenderStep(2); });
        tBtns.Children.Add(bDark);
        tBtns.Children.Add(bLight);
        tStack.Children.Add(tBtns);
        themeCard.Child = tStack;
        Grid.SetColumn(themeCard, 0);
        rowPref.Children.Add(themeCard);

        var langCard = new Border
        {
            CornerRadius = new CornerRadius(10),
            Padding = new Thickness(14),
            Background = new SolidColorBrush(Color.Parse("#121B2B")),
            BorderThickness = new Thickness(1),
            BorderBrush = new SolidColorBrush(Color.Parse("#1F2D42")),
        };
        var lStack = new StackPanel { Spacing = 8 };
        lStack.Children.Add(new TextBlock { Text = "界面语言", FontSize = 12, FontWeight = FontWeight.SemiBold, Foreground = Brushes.White });
        var lBtns = new WrapPanel { Orientation = Orientation.Horizontal };
        foreach (var opt in LocaleService.SupportedLanguages)
        {
            string code = opt.Code;
            var chip = MakeToggleChip(opt.NativeLabel, string.Equals(_language, code, StringComparison.OrdinalIgnoreCase), () => { _language = code; RenderStep(2); });
            chip.Margin = new Thickness(0, 0, 6, 6);
            lBtns.Children.Add(chip);
        }
        lStack.Children.Add(lBtns);
        langCard.Child = lStack;
        Grid.SetColumn(langCard, 2);
        rowPref.Children.Add(langCard);
        sp.Children.Add(rowPref);

        // 本地管理员密码（可选）
        var secCard = new Border
        {
            CornerRadius = new CornerRadius(10),
            Padding = new Thickness(14),
            Background = new SolidColorBrush(Color.Parse("#121B2B")),
            BorderThickness = new Thickness(1),
            BorderBrush = new SolidColorBrush(Color.Parse("#1F2D42")),
        };
        var secStack = new StackPanel { Spacing = 10 };
        var chk = new CheckBox
        {
            IsChecked = _enableAdminPass,
            Content = "为本机工作站启用本地管理员密码保护（开启后下次启动将要求登录，本次自动登录直进主窗）",
            FontSize = 12,
            Foreground = new SolidColorBrush(Color.Parse("#E2E8F0")),
        };
        chk.IsCheckedChanged += (_, _) =>
        {
            _enableAdminPass = chk.IsChecked == true;
            RenderStep(2);
        };
        secStack.Children.Add(chk);

        if (_enableAdminPass)
        {
            var uBox = new TextBox { Text = _adminUser, Watermark = "管理员用户名 (如 admin)", FontSize = 12 };
            uBox.TextChanged += (_, _) => _adminUser = uBox.Text ?? "admin";
            var pBox = new TextBox { Text = _adminPass, PasswordChar = '●', Watermark = "设置密码（至少 8 位）", FontSize = 12 };
            pBox.TextChanged += (_, _) => _adminPass = pBox.Text ?? string.Empty;
            var p2Box = new TextBox { Text = _adminPassConfirm, PasswordChar = '●', Watermark = "确认密码", FontSize = 12 };
            p2Box.TextChanged += (_, _) => _adminPassConfirm = p2Box.Text ?? string.Empty;
            secStack.Children.Add(uBox);
            secStack.Children.Add(pBox);
            secStack.Children.Add(p2Box);
        }
        else
        {
            secStack.Children.Add(new TextBlock
            {
                Text = "当前策略：本机 127.0.0.1 免密直通（随时可在「设置 → 安全金库与账户」中开启密码与 2FA 保护）。",
                FontSize = 11.5,
                Foreground = new SolidColorBrush(Color.Parse("#64748B")),
                TextWrapping = TextWrapping.Wrap,
            });
        }

        secCard.Child = secStack;
        sp.Children.Add(secCard);

        return sp;
    }

    private Control BuildStep4Summary()
    {
        _stepTitle.Text = "一切准备就绪";
        _stepSub.Text = "确认以下初始配置，点击下方按钮立即进入 PrismQuant 原生双核工作站。";

        string personaLabel = _persona switch
        {
            "trader" => "市场分析交易员 → 默认开启 Market Terminal 多面板停靠画布",
            "engineer" => "专业量化工程师 → 默认开启 Quant Engine 策略运行台 + AlphaForge",
            _ => "纯新手模拟护航 → 默认开启 Market Terminal + 新手护航条 + 模拟盘锁定",
        };

        var card = new Border
        {
            CornerRadius = new CornerRadius(12),
            Padding = new Thickness(18),
            Background = new SolidColorBrush(Color.Parse("#121B2B")),
            BorderThickness = new Thickness(1),
            BorderBrush = new SolidColorBrush(Color.Parse("#23324A")),
            VerticalAlignment = VerticalAlignment.Center,
        };
        var sp = new StackPanel { Spacing = 10 };
        sp.Children.Add(MakeSummaryRow("运行引擎", _engineInfo.IsBundled ? $"嵌入式一体机 Python {_engineInfo.PythonVersion}" : "本地托管量化引擎"));
        sp.Children.Add(MakeSummaryRow("工作区视角", personaLabel));
        sp.Children.Add(MakeSummaryRow("外观与语言", $"{(_themeDark ? "深色碳墨" : "浅色云雾")} · {LocaleService.GetLanguageNativeLabel(_language)}"));
        sp.Children.Add(MakeSummaryRow("安全门禁", _enableAdminPass ? $"启用管理员密码 ({_adminUser}) · 本次自动承接会话" : "本机 127.0.0.1 免密直通（模拟盘安全锁开启）"));
        sp.Children.Add(MakeSummaryRow("快捷提示", "顶栏随时切「市场终端 / 量化引擎 / AlphaForge」· 按 Ctrl+~ 随时展开底部委托与日志抽屉"));
        card.Child = sp;
        return card;
    }

    private async Task FinishOobeAsync(bool quickSkip)
    {
        if (_busy) return;
        _errBanner.IsVisible = false;

        if (!quickSkip && _enableAdminPass)
        {
            if (_adminPass.Length < 8)
            {
                _errBanner.Text = "管理员密码长度至少需要 8 位。";
                _errBanner.IsVisible = true;
                return;
            }
            if (!string.Equals(_adminPass, _adminPassConfirm, StringComparison.Ordinal))
            {
                _errBanner.Text = "两次输入的管理员密码不一致，请核对。";
                _errBanner.IsVisible = true;
                return;
            }
        }

        _busy = true;
        _btnNext.IsEnabled = false;
        _btnSkip.IsEnabled = false;
        try
        {
            // 若用户开启管理员密码保护，且后端已在线，则一步配置并自动登录承接 Cookie（绝不回头弹登录框）
            if (!quickSkip && _enableAdminPass)
            {
                bool up = _backendReady || await BackendHostService.ProbeHealthAsync(1500);
                if (!up)
                {
                    var st = await _backend.EnsureFullStackReadyAsync(preferFullStack: true);
                    up = st.Ready;
                    _backendReady = up;
                }
                if (up)
                {
                    await _api.EnsureCsrfTokenAsync(forceRefresh: true);
                    var setupRes = await _api.PostAsync("/api/auth/setup", new
                    {
                        enabled = true,
                        username = string.IsNullOrWhiteSpace(_adminUser) ? "admin" : _adminUser.Trim(),
                        password = _adminPass,
                        display_name = string.IsNullOrWhiteSpace(_adminUser) ? "Admin" : _adminUser.Trim(),
                    });
                    if (!setupRes.Ok)
                    {
                        _errBanner.Text = $"设置管理员密码失败：{setupRes.Error}";
                        _errBanner.IsVisible = true;
                        _busy = false;
                        _btnNext.IsEnabled = true;
                        _btnSkip.IsEnabled = true;
                        return;
                    }
                    _authenticated = true;
                }
            }

            // 通知后端标记新手引导完成（若后端尚在冷启也不阻塞进入主窗）
            if (_backendReady)
            {
                _ = Task.Run(async () =>
                {
                    try
                    {
                        await _api.PostAsync("/api/onboarding/complete", new
                        {
                            persona = _persona,
                            default_workspace = _defaultWorkspace,
                            mode = _persona == "novice" ? "sandbox" : "pro",
                        });
                    }
                    catch { }
                });
            }

            // 落盘语言与 OOBE 偏好
            LocaleService.SetLanguage(_language);
            var prefs = new OobePreferences
            {
                Completed = true,
                Persona = quickSkip ? "novice" : _persona,
                DefaultWorkspace = quickSkip ? "market" : _defaultWorkspace,
                ThemeDark = _themeDark,
                Language = _language,
                CompletedAtUtc = DateTime.UtcNow.ToString("O"),
            };
            FirstRunDetector.SaveCompleted(prefs);

            Result = new FirstRunSetupResult(
                Completed: true,
                Persona: prefs.Persona,
                DefaultWorkspace: prefs.DefaultWorkspace,
                ThemeDark: prefs.ThemeDark,
                Language: prefs.Language,
                BackendReady: _backendReady,
                Authenticated: _authenticated);
            Close();
        }
        finally
        {
            _busy = false;
            _btnNext.IsEnabled = true;
            _btnSkip.IsEnabled = true;
        }
    }

    private Border MakeFeatureCard(string title, string desc, string accentHex)
    {
        return new Border
        {
            CornerRadius = new CornerRadius(10),
            Padding = new Thickness(14, 12),
            Background = new SolidColorBrush(Color.Parse("#121B2B")),
            BorderThickness = new Thickness(1),
            BorderBrush = new SolidColorBrush(Color.Parse("#1F2D42")),
            Child = new Grid
            {
                ColumnDefinitions = new ColumnDefinitions("4,12,*"),
                Children =
                {
                    new Border { Width = 4, CornerRadius = new CornerRadius(2), Background = new SolidColorBrush(Color.Parse(accentHex)) },
                    new StackPanel
                    {
                        Spacing = 4,
                        [Grid.ColumnProperty] = 2,
                        Children =
                        {
                            new TextBlock { Text = title, FontSize = 13, FontWeight = FontWeight.SemiBold, Foreground = Brushes.White },
                            new TextBlock { Text = desc, FontSize = 11.5, Foreground = new SolidColorBrush(Color.Parse("#94A3B8")), TextWrapping = TextWrapping.Wrap },
                        },
                    },
                },
            },
        };
    }

    private Border MakePersonaCard(string personaKey, string workspaceKey, string title, string desc, string accentHex)
    {
        bool selected = _persona == personaKey;
        var card = new Border
        {
            CornerRadius = new CornerRadius(10),
            Padding = new Thickness(14, 12),
            Background = new SolidColorBrush(Color.Parse(selected ? "#16253E" : "#121B2B")),
            BorderThickness = new Thickness(selected ? 1.5 : 1),
            BorderBrush = new SolidColorBrush(Color.Parse(selected ? accentHex : "#1F2D42")),
            Cursor = new Cursor(StandardCursorType.Hand),
            Child = new StackPanel
            {
                Spacing = 4,
                Children =
                {
                    new StackPanel
                    {
                        Orientation = Orientation.Horizontal,
                        Spacing = 8,
                        Children =
                        {
                            new Border
                            {
                                Width = 8,
                                Height = 8,
                                CornerRadius = new CornerRadius(4),
                                Background = new SolidColorBrush(Color.Parse(accentHex)),
                                VerticalAlignment = VerticalAlignment.Center,
                            },
                            new TextBlock { Text = title, FontSize = 13, FontWeight = FontWeight.SemiBold, Foreground = Brushes.White },
                        },
                    },
                    new TextBlock { Text = desc, FontSize = 11.5, Foreground = new SolidColorBrush(Color.Parse("#94A3B8")), TextWrapping = TextWrapping.Wrap },
                },
            },
        };
        card.PointerPressed += (_, _) =>
        {
            _persona = personaKey;
            _defaultWorkspace = workspaceKey;
            RenderStep(1);
        };
        return card;
    }

    private static Button MakeToggleChip(string text, bool active, Action onClick)
    {
        var btn = new Button
        {
            Content = text,
            FontSize = 12,
            Padding = new Thickness(12, 6),
            CornerRadius = new CornerRadius(7),
            Background = new SolidColorBrush(Color.Parse(active ? "#2563EB" : "#1A2334")),
            Foreground = active ? Brushes.White : new SolidColorBrush(Color.Parse("#CBD5E1")),
            BorderThickness = new Thickness(1),
            BorderBrush = new SolidColorBrush(Color.Parse(active ? "#3B82F6" : "#2A364B")),
            Cursor = new Cursor(StandardCursorType.Hand),
        };
        btn.Click += (_, _) => onClick();
        return btn;
    }

    private static Grid MakeSummaryRow(string k, string v)
    {
        var g = new Grid { ColumnDefinitions = new ColumnDefinitions("108,*") };
        g.Children.Add(new TextBlock { Text = k, FontSize = 12, Foreground = new SolidColorBrush(Color.Parse("#64748B")), VerticalAlignment = VerticalAlignment.Top });
        var val = new TextBlock { Text = v, FontSize = 12, Foreground = new SolidColorBrush(Color.Parse("#E2E8F0")), TextWrapping = TextWrapping.Wrap };
        Grid.SetColumn(val, 1);
        g.Children.Add(val);
        return g;
    }
}
