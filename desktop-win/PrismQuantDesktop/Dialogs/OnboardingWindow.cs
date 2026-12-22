using System.Text.Json;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Input;
using Avalonia.Layout;
using Avalonia.Media;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Dialogs;

/// <summary>
/// Win11 原生 5 步出厂引导向导（OnboardingWindow）：
/// Step 1 运行模式（0 API 沙盒 / 券商实盘接入）→ Step 2 外观材质与管理员安全 → Step 3 官方渠道与大模型速览 → Step 4 创建首个 CTA 策略 → Step 5 工作台能力地图。
/// 对接 POST /api/auth/setup、POST /api/settings（遇 90 天冻结自动温和跳过）、POST /api/onboarding/complete。
/// </summary>
public sealed class OnboardingWindow : Window
{
    private readonly WorkstationHost _host;
    private readonly Border[] _stepBadges = new Border[5];
    private readonly TextBlock[] _stepLabels = new TextBlock[5];
    private readonly Control[] _stepPanes = new Control[5];
    private readonly PrismQuantDesktop.Controls.SkiaStepProgressRail _stepRail = new(5);
    private readonly ContentControl _bodyHost = new();
    private readonly Button _btnPrev;
    private readonly Button _btnNext;
    private readonly Button _btnFinishManual;
    private readonly TextBlock _statusTxt;

    private int _step;
    private string _launchMode = "zero_api";
    private string _ctaPreset = "balanced";
    private bool _busy;

    // Step 1 cards
    private readonly Border _cardZeroApi;
    private readonly Border _cardBrokerLive;

    // Step 2 auth & appearance
    private readonly TextBlock _authStateTxt;
    private readonly CheckBox _chkSetupAdmin;
    private readonly StackPanel _adminFormPanel;
    private readonly TextBox _adminUserBox;
    private readonly TextBox _adminPassBox;

    // Step 4 CTA form
    private readonly Dictionary<string, Border> _presetCards = [];
    private readonly TextBox _uniBox;
    private readonly TextBox _lookbackBox;
    private readonly TextBox _volBox;
    private readonly TextBox _slBox;

    public bool Completed { get; private set; }
    public bool OpenManualAfter { get; private set; }

    public OnboardingWindow(WorkstationHost host, int startStep = 0)
    {
        _host = host;
        Title = LocaleService.T("PrismQuant 出厂配置引导", "PrismQuant Setup Wizard");
        Width = 860;
        Height = 580;
        CanResize = false;
        WindowStartupLocation = WindowStartupLocation.CenterOwner;
        SystemDecorations = SystemDecorations.None;
        TransparencyLevelHint = [WindowTransparencyLevel.AcrylicBlur, WindowTransparencyLevel.Mica, WindowTransparencyLevel.None];
        Background = Brushes.Transparent;

        var outerBorder = new Border
        {
            CornerRadius = new CornerRadius(8),
            BorderThickness = new Thickness(0),
            ClipToBounds = true,
        };
        outerBorder.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfacePopupGlassBrush"));

        var split = new Grid { ColumnDefinitions = new ColumnDefinitions("248,*") };

        // ─── 左侧：品牌 + 5 步轨道 ────────────────────────────────────
        var leftBg = new LinearGradientBrush
        {
            StartPoint = new RelativePoint(0, 0, RelativeUnit.Relative),
            EndPoint = new RelativePoint(1, 1, RelativeUnit.Relative),
            GradientStops =
            {
                new GradientStop(Color.Parse("#0B1220"), 0),
                new GradientStop(Color.Parse("#13223D"), 0.55),
                new GradientStop(Color.Parse("#090E1A"), 1),
            },
        };
        var leftGrid = new Grid { Background = leftBg, RowDefinitions = new RowDefinitions("Auto,*,Auto") };
        leftGrid.PointerPressed += (_, e) => { if (e.GetCurrentPoint(this).Properties.IsLeftButtonPressed) BeginMoveDrag(e); };

        var brandSp = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 10, Margin = new Thickness(20, 22, 16, 18), VerticalAlignment = VerticalAlignment.Center };
        brandSp.Children.Add(UiFactory.MakePrismLogo(36));
        var brandTxtSp = new StackPanel { VerticalAlignment = VerticalAlignment.Center, Spacing = 1 };
        brandTxtSp.Children.Add(new TextBlock { Text = "PrismQuant", FontSize = 17, FontWeight = FontWeight.Bold, Foreground = Brushes.White, Tag = "keep_locale" });
        brandTxtSp.Children.Add(new TextBlock { Text = "v0.41.0 Preview · 出厂引导", FontSize = 11, Foreground = new SolidColorBrush(Color.Parse("#94A3B8")) });
        brandSp.Children.Add(brandTxtSp);

        var stepNames = new[]
        {
            ("1", "选择运行模式", "0 API 沙盒或券商直连"),
            ("2", "外观与账户安全", "材质字体与本地管理员"),
            ("3", "交易渠道与大模型", "14 家官方平台与网关"),
            ("4", "首个 CTA 策略", "3 套数学预设一键启航"),
            ("5", "工作台能力地图", "完成引导进入主工作台"),
        };
        var railSp = new StackPanel { Spacing = 8, Margin = new Thickness(16, 4) };
        for (int i = 0; i < 5; i++)
        {
            int cap = i;
            var numBadge = new Border
            {
                Width = 24,
                Height = 24,
                CornerRadius = new CornerRadius(12),
                Background = new SolidColorBrush(Color.Parse("#1E293B")),
                Child = new TextBlock { Text = stepNames[i].Item1, FontSize = 11, FontWeight = FontWeight.Bold, Foreground = Brushes.White, HorizontalAlignment = HorizontalAlignment.Center, VerticalAlignment = VerticalAlignment.Center, Tag = "keep_locale" },
            };
            _stepBadges[i] = numBadge;

            var lbl = new TextBlock { Text = stepNames[i].Item2, FontSize = 12.5, FontWeight = FontWeight.SemiBold, Foreground = new SolidColorBrush(Color.Parse("#CBD5E1")) };
            _stepLabels[i] = lbl;

            var tSp = new StackPanel { Spacing = 1, VerticalAlignment = VerticalAlignment.Center };
            tSp.Children.Add(lbl);
            tSp.Children.Add(new TextBlock { Text = stepNames[i].Item3, FontSize = 10.5, Foreground = new SolidColorBrush(Color.Parse("#64748B")) });

            var row = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 10, VerticalAlignment = VerticalAlignment.Center };
            row.Children.Add(numBadge);
            row.Children.Add(tSp);

            var stepBtn = new Button
            {
                Content = row,
                Background = Brushes.Transparent,
                BorderThickness = new Thickness(0),
                Padding = new Thickness(8, 7),
                HorizontalAlignment = HorizontalAlignment.Stretch,
                HorizontalContentAlignment = HorizontalAlignment.Left,
                CornerRadius = new CornerRadius(8),
                Cursor = new Cursor(StandardCursorType.Hand),
            };
            stepBtn.Click += (_, _) => SetStep(cap);
            railSp.Children.Add(stepBtn);
        }

        var leftFoot = new TextBlock
        {
            Text = "所有配置均保存在本机 .runtime 目录\n零云端密钥外发 · 随时可在设置页重开",
            FontSize = 10.5,
            Foreground = new SolidColorBrush(Color.Parse("#64748B")),
            Margin = new Thickness(20, 0, 16, 18),
            LineHeight = 16,
        };
        var railLayer = new Grid { Margin = new Thickness(16, 4) };
        _stepRail.HorizontalAlignment = HorizontalAlignment.Left;
        _stepRail.Margin = new Thickness(18, 12, 0, 12);
        railSp.Margin = new Thickness(0);
        railLayer.Children.Add(_stepRail);
        railLayer.Children.Add(railSp);

        Grid.SetRow(brandSp, 0);
        Grid.SetRow(railLayer, 1);
        Grid.SetRow(leftFoot, 2);
        leftGrid.Children.Add(brandSp);
        leftGrid.Children.Add(railLayer);
        leftGrid.Children.Add(leftFoot);

        // ─── 右侧：顶栏 + 步骤体 + 底栏 ──────────────────────────────
        var rightGrid = new Grid { RowDefinitions = new RowDefinitions("Auto,*,Auto") };

        var topBar = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto,Auto"), ColumnSpacing = 6, Margin = new Thickness(24, 14, 14, 6) };
        topBar.PointerPressed += (_, e) =>
        {
            if (e.Source is Button) return;
            if (e.GetCurrentPoint(this).Properties.IsLeftButtonPressed) BeginMoveDrag(e);
        };
        var topHint = new TextBlock { Text = "欢迎使用 PrismQuant Windows 11 原生量化工作台", FontSize = 12, Classes = { "muted" }, VerticalAlignment = VerticalAlignment.Center };
        var btnSkip = new Button { Content = "跳过引导", Classes = { "ghost" }, Padding = new Thickness(10, 4), FontSize = 11.5, Cursor = new Cursor(StandardCursorType.Hand) };
        btnSkip.Click += async (_, _) => await CompleteAsync(saveStrategy: false, openManual: false);
        var btnX = new Button { Content = UiFactory.MakeIcon("IconClose", 12), Classes = { "icon-btn" }, Width = 28, Height = 28, Cursor = new Cursor(StandardCursorType.Hand) };
        btnX.Click += (_, _) => Close(false);
        Grid.SetColumn(topHint, 0);
        Grid.SetColumn(btnSkip, 1);
        Grid.SetColumn(btnX, 2);
        topBar.Children.Add(topHint);
        topBar.Children.Add(btnSkip);
        topBar.Children.Add(btnX);

        // ══ Step 1: 运行模式 ══
        var s1 = new StackPanel { Spacing = 14 };
        s1.Children.Add(MakeStepHeader("第 1 步 · 选择工作台启动模式", "零门槛开箱即用，随时可在设置中无缝切换至券商实盘通道。"));
        _cardZeroApi = MakeSelectableOptionCard(
            "0 API 模拟沙盒模式（推荐首次体验）",
            "无需任何券商或交易所密钥，立即使用本地 $10,000 模拟盘、美股/加密免费行情、量化研究台与 Polymarket 概率校准。",
            "零风险 · 开箱即跑",
            "#10B981",
            () => SelectLaunchMode("zero_api"));
        _cardBrokerLive = MakeSelectableOptionCard(
            "券商与交易所 API 接入模式",
            "面向已有 Charles Schwab / IBKR / Alpaca / Binance / Bybit / OKX 账户的专业交易者，支持全通道实时行情与严格风控门禁。",
            "专业交易 · 多平台直连",
            "#3B82F6",
            () => SelectLaunchMode("broker_live"));
        s1.Children.Add(_cardZeroApi);
        s1.Children.Add(_cardBrokerLive);
        s1.Children.Add(MakePreviewNoticeBanner());
        _stepPanes[0] = s1;

        // ══ Step 2: 外观与本地管理员安全 ══
        var s2 = new StackPanel { Spacing = 12 };
        s2.Children.Add(MakeStepHeader("第 2 步 · 旗舰深色亚克力与本地安全保护", "实时调整 Win11 亚克力视觉与字体渲染，并确认本机管理员登录状态。"));

        var matCombo = UiFactory.MakeCombo([("亚克力毛玻璃（推荐）", "acrylic"), ("Mica 云母材质", "mica"), ("经典纯色背景", "solid")], 210, 0);
        UiFactory.SelectComboTag(matCombo, _host.BackdropMode);
        matCombo.SelectionChanged += (_, _) => _host.ApplyBackdrop(UiFactory.GetComboTag(matCombo, "acrylic"));
        s2.Children.Add(UiFactory.SettingsCard("IconSpark", "Windows 11 窗口材质", "支持原生 WinUI Composition 亚克力与云母通透背景", matCombo));

        var fontCombo = UiFactory.MakeCombo([("MiSans（推荐）", "misans"), ("微软雅黑 UI", "yahei_ui"), ("思源黑体", "noto_sc"), ("Win11 默认", "win11_default")], 210, 0);
        UiFactory.SelectComboTag(fontCombo, _host.FontPreset);
        fontCombo.SelectionChanged += (_, _) => _host.ApplyFont(UiFactory.GetComboTag(fontCombo, "misans"), _host.FontRenderMode);
        s2.Children.Add(UiFactory.SettingsCard("IconBook", "全局界面字体", "4K 高分屏原生锐利渲染字体方案", fontCombo));

        _authStateTxt = new TextBlock { Text = "正在检测本地管理员保护状态…", FontSize = 11.5, Classes = { "muted" } };
        _chkSetupAdmin = new CheckBox { Content = "现在启用本地管理员登录密码保护（可选）", IsChecked = false, FontSize = 12 };
        _adminUserBox = UiFactory.MakeInput("admin", 0, mono: true); _adminUserBox.Text = "admin";
        _adminPassBox = UiFactory.MakeInput("至少 6 位登录密码", 0, isPassword: true);
        _adminFormPanel = new StackPanel { Spacing = 8, IsVisible = false, Margin = new Thickness(0, 6, 0, 0) };
        var aGrid = new Grid { ColumnDefinitions = new ColumnDefinitions("*,10,*") };
        var gU = UiFactory.FieldGroup("管理员用户名", _adminUserBox, 0);
        var gP = UiFactory.FieldGroup("登录密码（≥6 位）", _adminPassBox, 0);
        Grid.SetColumn(gU, 0); Grid.SetColumn(gP, 2);
        aGrid.Children.Add(gU); aGrid.Children.Add(gP);
        _adminFormPanel.Children.Add(aGrid);
        _chkSetupAdmin.IsCheckedChanged += (_, _) => _adminFormPanel.IsVisible = _chkSetupAdmin.IsChecked == true;

        var secBox = new StackPanel { Spacing = 6 };
        secBox.Children.Add(_authStateTxt);
        secBox.Children.Add(_chkSetupAdmin);
        secBox.Children.Add(_adminFormPanel);
        s2.Children.Add(UiFactory.SettingsExpander("IconLock", "本地管理员账户与 PrismVault 安全门禁", secBox, isExpanded: true));
        _stepPanes[1] = s2;

        // ══ Step 3: 交易渠道与大模型 ══
        var s3 = new StackPanel { Spacing = 12 };
        s3.Children.Add(MakeStepHeader("第 3 步 · 官方交易平台与大模型网关", "已内置 14 家主流美股券商（含嘉信、盈透、Alpaca、Tradier、Moomoo 富途牛牛）、加密交易所与预测平台原生通道，全部凭据支持 AES-256-GCM 本地金库加密。"));

        var chRowUs = MakeLogoStrip("美股 5 大券商", VenueBrandLogos.UsBrokers);
        var chRowCr = MakeLogoStrip("加密 7 大交易平台", VenueBrandLogos.CryptoExchanges);
        var chRowPr = MakeLogoStrip("预测市场 2 大轨道", VenueBrandLogos.PredictionVenues);
        s3.Children.Add(chRowUs);
        s3.Children.Add(chRowCr);
        s3.Children.Add(chRowPr);

        var llmNote = new Border
        {
            CornerRadius = new CornerRadius(10),
            BorderThickness = new Thickness(1),
            Padding = new Thickness(14, 10),
            Child = new TextBlock
            {
                Text = "AI 模型网关支持 Ollama（本地免费）、DeepSeek、OpenAI、Gemini、OpenRouter、通义千问与硅基流动，可在完成引导后前往「设置 → 模型网关」随时切换。",
                FontSize = 11.5,
                Classes = { "muted" },
                TextWrapping = TextWrapping.Wrap,
            },
        };
        llmNote.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceCardBrush"));
        llmNote.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));
        s3.Children.Add(llmNote);
        _stepPanes[2] = s3;

        // ══ Step 4: 创建首个 CTA 策略 ══
        var s4 = new StackPanel { Spacing = 12 };
        s4.Children.Add(MakeStepHeader("第 4 步 · 选择首个纯数学 CTA 策略预设", "一键选配风控与波动目标（若当前处于 90 天左轨冻结保护期，系统将自动保留已锁定的基准策略，绝不中断模拟记录）。此外，用户也可随时在「设置 → 策略与进化」或直接拖拽 .py 文件到窗口，自行添加第三方/自定义量化策略（自动通过 6 关 AST 安全沙盒审计）。"));

        var presetGrid = new Grid { ColumnDefinitions = new ColumnDefinitions("*,10,*,10,*") };
        var presets = new[]
        {
            ("conservative", "保守防御", "低波动 · 严止损", "回看 30 天 · 10% 目标波动 · 5% 止损", "SPY, QQQ, TLT, GLD, SHY", "30", "10", "0.05"),
            ("balanced", "均衡全天候（推荐）", "股债商品动态均衡", "回看 20 天 · 15% 目标波动 · 8.5% 止损", "SPY, QQQ, NVDA, AAPL, MSFT, GLD, TLT", "20", "15", "0.085"),
            ("aggressive", "积极动量", "高弹性趋势捕捉", "回看 12 天 · 22% 目标波动 · 10% 止损", "NVDA, AVGO, MU, META, AMZN, TSLA, QQQ", "12", "22", "0.10"),
        };
        _uniBox = UiFactory.MakeInput("SPY, QQQ, NVDA, AAPL, MSFT, GLD, TLT", 0, mono: true);
        _lookbackBox = UiFactory.MakeInput("20", 0, mono: true);
        _volBox = UiFactory.MakeInput("15", 0, mono: true);
        _slBox = UiFactory.MakeInput("0.085", 0, mono: true);

        for (int i = 0; i < presets.Length; i++)
        {
            var pr = presets[i];
            var card = MakeSelectableOptionCard(pr.Item2, pr.Item4, pr.Item3, i == 1 ? "#3B82F6" : "#64748B", () =>
            {
                _ctaPreset = pr.Item1;
                _uniBox.Text = pr.Item5;
                _lookbackBox.Text = pr.Item6;
                _volBox.Text = pr.Item7;
                _slBox.Text = pr.Item8;
                RefreshPresetHighlights();
            });
            _presetCards[pr.Item1] = card;
            Grid.SetColumn(card, i * 2);
            presetGrid.Children.Add(card);
        }
        s4.Children.Add(presetGrid);

        s4.Children.Add(UiFactory.FieldGroup("美股观察标的池（逗号分隔）", _uniBox, 0));
        var paramGrid = new Grid { ColumnDefinitions = new ColumnDefinitions("*,10,*,10,*") };
        var p1 = UiFactory.FieldGroup("动量回看天数", _lookbackBox, 0);
        var p2 = UiFactory.FieldGroup("目标年化波动 (%)", _volBox, 0);
        var p3 = UiFactory.FieldGroup("单标的止损比例", _slBox, 0);
        Grid.SetColumn(p1, 0); Grid.SetColumn(p2, 2); Grid.SetColumn(p3, 4);
        paramGrid.Children.Add(p1); paramGrid.Children.Add(p2); paramGrid.Children.Add(p3);
        s4.Children.Add(paramGrid);
        _stepPanes[3] = s4;

        // ══ Step 5: 能力地图 ══
        var s5 = new StackPanel { Spacing = 12 };
        s5.Children.Add(MakeStepHeader("第 5 步 · 工作台核心能力地图", "所有配置已准备就绪，点击下方按钮立即开启 PrismQuant 专业量化研究与交易之旅。"));

        var mapGrid = new Grid { ColumnDefinitions = new ColumnDefinitions("*,10,*"), RowDefinitions = new RowDefinitions("Auto,10,Auto") };
        var cards = new[]
        {
            ("总览与市场分析 (Ctrl+1/2)", "自由拼装工作台、美股三大指数与 12 板块热力图、H19 基本面精选。", "IconHome"),
            ("图表与多股同列 (Ctrl+3)", "TradingView K 线、2×2 四屏共振矩阵、L1/L2 盘口与本地价格预警。", "IconTrade"),
            ("量化研究 OS (Ctrl+5)", "截面轮动、因子挖掘、高保真两阶段回测、HMM 体制与 AI 调度影子盘。", "IconResearch"),
            ("预测市场与风控金库 (Ctrl+6/7)", "Polymarket Route A + Deribit 隐波曲面、多支柱套利与 PrismVault 密钥金库。", "IconShield"),
        };
        for (int i = 0; i < cards.Length; i++)
        {
            var cSp = new StackPanel { Spacing = 5 };
            var h = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8, VerticalAlignment = VerticalAlignment.Center };
            h.Children.Add(UiFactory.MakeIcon(cards[i].Item3, 16, new SolidColorBrush(Color.Parse("#60A5FA"))));
            h.Children.Add(new TextBlock { Text = cards[i].Item1, FontSize = 13, FontWeight = FontWeight.SemiBold });
            cSp.Children.Add(h);
            cSp.Children.Add(new TextBlock { Text = cards[i].Item2, FontSize = 11.5, Classes = { "muted" }, TextWrapping = TextWrapping.Wrap });
            var cb = new Border { CornerRadius = new CornerRadius(10), BorderThickness = new Thickness(1), Padding = new Thickness(13, 11), Child = cSp };
            cb.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceCardBrush"));
            cb.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));
            Grid.SetRow(cb, (i / 2) * 2);
            Grid.SetColumn(cb, (i % 2) * 2);
            mapGrid.Children.Add(cb);
        }
        s5.Children.Add(mapGrid);
        s5.Children.Add(MakePreviewNoticeBanner());
        _stepPanes[4] = s5;

        // 内容滚动容器
        var bodyScroll = new ScrollViewer
        {
            Content = _bodyHost,
            Margin = new Thickness(24, 6, 20, 8),
            HorizontalScrollBarVisibility = Avalonia.Controls.Primitives.ScrollBarVisibility.Disabled,
        };

        // 底部导航栏
        var footGrid = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*,Auto,Auto"), ColumnSpacing = 10, Margin = new Thickness(24, 10, 20, 18) };
        _btnPrev = new Button { Content = "上一步", Classes = { "ghost" }, Padding = new Thickness(14, 7), Cursor = new Cursor(StandardCursorType.Hand) };
        _btnPrev.Click += (_, _) => SetStep(_step - 1);

        _statusTxt = new TextBlock { FontSize = 11.5, Classes = { "muted" }, VerticalAlignment = VerticalAlignment.Center, TextTrimming = TextTrimming.CharacterEllipsis };

        _btnFinishManual = new Button { Content = "完成并阅读新手教程", Classes = { "ghost" }, Padding = new Thickness(13, 7), IsVisible = false, Cursor = new Cursor(StandardCursorType.Hand) };
        _btnFinishManual.Click += async (_, _) => await CompleteAsync(saveStrategy: true, openManual: true);

        _btnNext = new Button { Content = "下一步 →", Classes = { "primary" }, Padding = new Thickness(18, 7), Cursor = new Cursor(StandardCursorType.Hand) };
        _btnNext.Click += async (_, _) => await OnNextClickedAsync();

        Grid.SetColumn(_btnPrev, 0);
        Grid.SetColumn(_statusTxt, 1);
        Grid.SetColumn(_btnFinishManual, 2);
        Grid.SetColumn(_btnNext, 3);
        footGrid.Children.Add(_btnPrev);
        footGrid.Children.Add(_statusTxt);
        footGrid.Children.Add(_btnFinishManual);
        footGrid.Children.Add(_btnNext);

        Grid.SetRow(topBar, 0);
        Grid.SetRow(bodyScroll, 1);
        Grid.SetRow(footGrid, 2);
        rightGrid.Children.Add(topBar);
        rightGrid.Children.Add(bodyScroll);
        rightGrid.Children.Add(footGrid);

        Grid.SetColumn(leftGrid, 0);
        Grid.SetColumn(rightGrid, 1);
        split.Children.Add(leftGrid);
        split.Children.Add(rightGrid);
        outerBorder.Child = split;
        Content = outerBorder;

        SelectLaunchMode("zero_api");
        _uniBox.Text = "SPY, QQQ, NVDA, AAPL, MSFT, GLD, TLT";
        _lookbackBox.Text = "20";
        _volBox.Text = "15";
        _slBox.Text = "0.085";
        RefreshPresetHighlights();
        SetStep(Math.Clamp(startStep, 0, 4));

        Opened += async (_, _) =>
        {
            NativeWindowChrome.ApplyWin11Acrylic(this);
            LocaleService.ApplyToTree(this);
            MotionEngine.PlayCommandPaletteIn(outerBorder);
            await LoadAuthStateAsync();
        };
        KeyDown += (_, e) => { if (e.Key == Key.Escape) { e.Handled = true; Close(false); } };
    }

    private async Task LoadAuthStateAsync()
    {
        try
        {
            var res = await _host.Api.GetAsync("/api/auth/status", suppressAuthEvent: true);
            if (res.Ok)
            {
                bool enabled = res.Data.GetBool("enabled");
                string user = res.Data.GetStr("username");
                if (enabled)
                {
                    _authStateTxt.Text = $"已启用本地管理员保护（账户：{user}），密码已通过高强度哈希安全托管。";
                    _chkSetupAdmin.IsVisible = false;
                    _adminFormPanel.IsVisible = false;
                }
                else
                {
                    _authStateTxt.Text = "当前处于本机免密模式，可按需勾选下方选项设置本地管理员密码。";
                    _chkSetupAdmin.IsVisible = true;
                }
            }
        }
        catch { }
    }

    private void SelectLaunchMode(string mode)
    {
        _launchMode = mode;
        var accent = new SolidColorBrush(Color.Parse("#3B82F6"));
        var subtle = UiFactory.ResBrush("BorderSubtleBrush", "#334155");
        _cardZeroApi.BorderBrush = mode == "zero_api" ? accent : subtle;
        _cardBrokerLive.BorderBrush = mode == "broker_live" ? accent : subtle;
    }

    private void RefreshPresetHighlights()
    {
        var accent = new SolidColorBrush(Color.Parse("#3B82F6"));
        var subtle = UiFactory.ResBrush("BorderSubtleBrush", "#334155");
        foreach (var (k, card) in _presetCards)
            card.BorderBrush = k == _ctaPreset ? accent : subtle;
    }

    private void SetStep(int idx)
    {
        _step = Math.Clamp(idx, 0, 4);
        _stepRail.SetStep(_step);
        _bodyHost.Content = _stepPanes[_step];
        MotionEngine.PlayTabCrossFade(_stepPanes[_step]);
        if (!LocaleService.IsDefaultChinese && _stepPanes[_step] is Visual sv)
            LocaleService.ApplyToTree(sv);
        _btnPrev.IsVisible = _step > 0;
        _btnFinishManual.IsVisible = _step == 4;
        _btnNext.Content = _step == 4 ? "完成并进入工作台" : "下一步 →";
        _statusTxt.Text = $"步骤 {_step + 1} / 5";

        for (int i = 0; i < 5; i++)
        {
            bool cur = i == _step;
            bool done = i < _step;
            _stepBadges[i].Background = cur
                ? new SolidColorBrush(Color.Parse("#2563EB"))
                : done ? new SolidColorBrush(Color.Parse("#10B981")) : new SolidColorBrush(Color.Parse("#1E293B"));
            _stepLabels[i].Foreground = cur
                ? Brushes.White
                : done ? new SolidColorBrush(Color.Parse("#A7F3D0")) : new SolidColorBrush(Color.Parse("#94A3B8"));
        }
    }

    private async Task OnNextClickedAsync()
    {
        if (_busy) return;
        if (_step == 1 && _chkSetupAdmin.IsVisible && _chkSetupAdmin.IsChecked == true)
        {
            string u = (_adminUserBox.Text ?? "").Trim();
            string p = _adminPassBox.Text ?? "";
            if (string.IsNullOrWhiteSpace(u) || p.Length < 6)
            {
                _statusTxt.Text = "请输入用户名及至少 6 位密码";
                return;
            }
            _busy = true;
            try
            {
                var r = await _host.Api.PostAsync("/api/auth/setup", new { enabled = true, username = u, display_name = u, password = p }, suppressAuthEvent: true);
                if (!r.Ok)
                {
                    _statusTxt.Text = $"设置管理员失败：{r.Error}";
                    return;
                }
                _chkSetupAdmin.IsChecked = false;
                _chkSetupAdmin.IsVisible = false;
                _adminFormPanel.IsVisible = false;
                _authStateTxt.Text = $"已成功创建本地管理员账户：{u}";
            }
            finally { _busy = false; }
        }

        if (_step < 4)
        {
            SetStep(_step + 1);
            return;
        }
        await CompleteAsync(saveStrategy: true, openManual: false);
    }

    private async Task CompleteAsync(bool saveStrategy, bool openManual)
    {
        if (_busy) return;
        _busy = true;
        _btnNext.IsEnabled = false;
        _btnFinishManual.IsEnabled = false;
        _statusTxt.Text = "正在保存向导配置…";
        try
        {
            if (saveStrategy)
            {
                double.TryParse(_lookbackBox.Text, out double lb);
                double.TryParse(_volBox.Text, out double vol);
                double.TryParse(_slBox.Text, out double sl);
                var cfg = new Dictionary<string, object?>
                {
                    ["us_custom_universe"] = (_uniBox.Text ?? "").Trim(),
                    ["strategy_overrides"] = new Dictionary<string, object?>
                    {
                        ["cta_lookback_days"] = lb > 0 ? (int)lb : 20,
                        ["cta_target_vol_pct"] = vol > 0 ? vol : 15.0,
                    },
                    ["risk_overrides"] = new Dictionary<string, object?>
                    {
                        ["stop_loss_pct"] = sl > 0 && sl < 1 ? sl : 0.085,
                    },
                };
                // 遇 90 天左轨冻结期自动温和跳过不阻断完成
                await _host.Api.PostAsync("/api/settings", new { config = cfg }, suppressAuthEvent: true);
            }

            await _host.Api.PostAsync("/api/onboarding/complete", new
            {
                completed = true,
                launch_mode = _launchMode,
            }, suppressAuthEvent: true);

            Completed = true;
            OpenManualAfter = openManual;
            Close(true);
        }
        catch
        {
            Completed = true;
            OpenManualAfter = openManual;
            Close(true);
        }
        finally
        {
            _busy = false;
        }
    }

    private static StackPanel MakeStepHeader(string title, string sub)
    {
        var sp = new StackPanel { Spacing = 4, Margin = new Thickness(0, 0, 0, 4) };
        sp.Children.Add(new TextBlock { Text = title, FontSize = 18, FontWeight = FontWeight.Bold });
        sp.Children.Add(new TextBlock { Text = sub, FontSize = 12, Classes = { "muted" }, TextWrapping = TextWrapping.Wrap });
        return sp;
    }

    private static Border MakeSelectableOptionCard(string title, string desc, string badge, string badgeHex, Action onClick)
    {
        var bg = UiFactory.Badge(badge, out _, badgeHex, $"#22{badgeHex.TrimStart('#')}");
        bg.HorizontalAlignment = HorizontalAlignment.Left;

        var sp = new StackPanel { Spacing = 6 };
        sp.Children.Add(new TextBlock
        {
            Text = title,
            FontSize = 13.5,
            FontWeight = FontWeight.SemiBold,
            TextWrapping = TextWrapping.Wrap,
            LineHeight = 19,
        });
        sp.Children.Add(bg);
        sp.Children.Add(new TextBlock { Text = desc, FontSize = 11.5, Classes = { "muted" }, TextWrapping = TextWrapping.Wrap, LineHeight = 18 });

        var card = new Border
        {
            CornerRadius = new CornerRadius(10),
            BorderThickness = new Thickness(1.5),
            Padding = new Thickness(13, 11),
            Cursor = new Cursor(StandardCursorType.Hand),
            Child = sp,
        };
        card.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceCardBrush"));
        card.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));
        card.PointerPressed += (_, _) => onClick();
        return card;
    }

    private static Border MakeLogoStrip(string title, VenueBrandLogos.VenueMeta[] venues)
    {
        var sp = new StackPanel { Spacing = 8 };
        sp.Children.Add(new TextBlock { Text = title, FontSize = 12, FontWeight = FontWeight.SemiBold });
        var wp = new WrapPanel { Orientation = Orientation.Horizontal };
        foreach (var v in venues)
        {
            var pill = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 6, Margin = new Thickness(0, 0, 12, 6), VerticalAlignment = VerticalAlignment.Center };
            pill.Children.Add(VenueBrandLogos.CreateBadge(v, 24));
            pill.Children.Add(new TextBlock { Text = v.NameCn, FontSize = 11.5, VerticalAlignment = VerticalAlignment.Center, Tag = "keep_locale" });
            wp.Children.Add(pill);
        }
        sp.Children.Add(wp);
        var card = new Border { CornerRadius = new CornerRadius(10), BorderThickness = new Thickness(1), Padding = new Thickness(12, 10), Child = sp };
        card.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceCardBrush"));
        card.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));
        return card;
    }

    private static Border MakePreviewNoticeBanner()
    {
        var g = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), ColumnSpacing = 12 };
        var sp = new StackPanel { Spacing = 3 };
        var titleRow = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 7, VerticalAlignment = VerticalAlignment.Center };
        titleRow.Children.Add(UiFactory.Badge("v0.41.0 PREVIEW", out _, "#FDE68A", "#30F59E0B"));
        titleRow.Children.Add(new TextBlock { Text = "预览版说明与问题反馈", FontSize = 12, FontWeight = FontWeight.SemiBold, Foreground = new SolidColorBrush(Color.Parse("#FDE68A")), VerticalAlignment = VerticalAlignment.Center });
        sp.Children.Add(titleRow);
        sp.Children.Add(new TextBlock
        {
            Text = "当前版本由 Prism Studio 持续高频迭代，部分实验性量化与多屏功能仍处于 Preview 预览验证期。如遇任何 Bug、界面错位或功能建议，欢迎及时前往 GitHub 提交 Issue！",
            FontSize = 11,
            Classes = { "muted" },
            TextWrapping = TextWrapping.Wrap,
            LineHeight = 16.5,
        });
        var bIssue = new Button { Content = "GitHub 提交 Issue ↗", Classes = { "ghost" }, Padding = new Thickness(10, 5), FontSize = 11, VerticalAlignment = VerticalAlignment.Center, Cursor = new Cursor(StandardCursorType.Hand) };
        bIssue.Click += (_, _) =>
        {
            try { System.Diagnostics.Process.Start(new System.Diagnostics.ProcessStartInfo("https://github.com/Alan-su712/PrismQuant/issues") { UseShellExecute = true }); }
            catch { }
        };
        Grid.SetColumn(sp, 0); Grid.SetColumn(bIssue, 1);
        g.Children.Add(sp); g.Children.Add(bIssue);
        return new Border
        {
            CornerRadius = new CornerRadius(10),
            BorderThickness = new Thickness(1),
            BorderBrush = new SolidColorBrush(Color.Parse("#55F59E0B")),
            Background = new SolidColorBrush(Color.Parse("#18F59E0B")),
            Padding = new Thickness(12, 9),
            Child = g,
        };
    }
}
