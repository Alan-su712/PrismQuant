using System.Diagnostics;
using System.IO;
using System.Text.Json;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Input;
using Avalonia.Layout;
using Avalonia.Media;
using Avalonia.Platform.Storage;
using Avalonia.Threading;
using PrismQuantDesktop.Controls;
using PrismQuantDesktop.Dialogs;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Views;

/// <summary>
/// 系统设置中心（Avalonia 11 + Skia 4K 原生渲染 · 15 大全量分区 · 120fps 折叠卡片与图标微动效 · 1:1 椒盐音乐风关于页）。
/// </summary>
public sealed class SettingsView : UserControl, IWorkstationView, IDisposable
{
    private sealed record CategoryDef(string Key, string Title, string IconKey, string Keywords);

    private readonly WorkstationHost _host;
    private readonly List<CategoryDef> _categories;
    private readonly Dictionary<string, Control> _panes = new();
    private readonly Dictionary<string, Button> _catBtns = new();
    private readonly Dictionary<string, Control> _catIcons = new();
    private readonly StackPanel _catStack = new() { Spacing = 2 };
    private readonly ScrollViewer _rightScroll;
    private readonly Grid _manualsPane;
    private readonly TextBox _searchBox;
    private readonly TextBlock _envMetaTxt = new() { Text = "系统配置 · 16 模块", FontSize = 11, Classes = { "caption" } };

    private string _currentKey = "general";
    private bool _suppressAutoSave = true;
    private bool _loadedOnce;
    private bool _syncingLangCombo;
    private bool _saving;
    private readonly DispatcherTimer _autoSaveTimer = new() { Interval = TimeSpan.FromMilliseconds(450) };

    // ─── 核心表单控件（100% 1:1 复刻 Web 看板全部设置 + 桌面独占设置） ────
    // 1. General
    private readonly ComboBox _backdropCombo;
    private readonly ComboBox _fontFamilyCombo;
    private readonly ComboBox _uiModeCombo;
    private readonly ComboBox _langCombo;
    private readonly ComboBox _tzCombo;
    private readonly TextBox _pollSecBox;
    private readonly ToggleSwitch _compactTablesChk;
    private readonly ToggleSwitch _showCoreBarsChk;
    private readonly ComboBox _closeActionCombo;
    private readonly ToggleSwitch _miniTickerChk;
    private readonly TextBlock _hostStatusTxt;

    // 2A. Tradfi Broker (4 大美股券商卡片网格 + OAuth2 + IBKR + Alpaca + Tradier + K-Line Source)
    private readonly ComboBox _tradfiVenueCombo;
    private readonly ComboBox _partitionCombo;
    private readonly ComboBox _usSessionCombo;
    private readonly TextBox _schwabKeyBox, _schwabSecBox, _schwabCbBox, _schwabOauthRespBox;
    private string _schwabOauthSessionId = "";
    private readonly TextBlock _schwabTokenStatusTxt = new() { Text = "正在检测嘉信 7 天令牌状态…", FontSize = 11.5, FontWeight = FontWeight.SemiBold };
    private readonly TextBlock _schwabTokenCountdownTxt = new() { Text = "-- / 7 天", FontSize = 11, Classes = { "mono", "muted" } };
    private readonly ProgressBar _schwabTokenProg = new() { Minimum = 0, Maximum = 168, Value = 0, Height = 6, CornerRadius = new CornerRadius(3), Foreground = new SolidColorBrush(Color.Parse("#00A0DF")) };
    private readonly ToggleSwitch _schwabReauthRemindChk;
    private readonly TextBox _alpacaKeyBox, _alpacaSecBox;
    private readonly TextBox _ibkrHostBox, _ibkrPortBox, _ibkrGwUrlBox, _ibkrAccountBox;
    private readonly TextBox _tradierTokenBox, _tradierAcctBox;
    private readonly TextBox _moomooHostBox, _moomooPortBox, _moomooAcctBox, _moomooPwdBox;
    private readonly ComboBox _moomooEnvCombo;
    private readonly ToggleSwitch _ibkrVerifySslChk;
    private readonly ComboBox _tradfiKlineSrcCombo;
    private readonly ToggleSwitch _klineFallbackChk;
    private readonly TextBox _tradfiKlineUrlBox, _tradfiKlineAuthBox, _tradfiKlineKeyBox;
    private readonly Dictionary<string, Border> _usVenueCards = new(StringComparer.OrdinalIgnoreCase);
    private readonly Dictionary<string, Control> _usVenueDetailPanes = new(StringComparer.OrdinalIgnoreCase);
    private readonly Dictionary<string, TextBlock> _usVenueBadges = new(StringComparer.OrdinalIgnoreCase);
    private string _selectedUsCard = "schwab";

    // 2B. Crypto Exchange (7 大加密交易所卡片网格 + Custom Universe + K-Line Source)
    private readonly ComboBox _cryptoVenueCombo;
    private readonly TextBox _cryptoUniverseBox, _cryptoBaseUrlBox;
    private readonly TextBox _binanceKeyBox, _binanceSecBox;
    private readonly TextBox _bybitKeyBox, _bybitSecBox;
    private readonly TextBox _okxKeyBox, _okxSecBox, _okxPassBox;
    private readonly TextBox _bitgetKeyBox, _bitgetSecBox, _bitgetPassBox;
    private readonly TextBox _gateKeyBox, _gateSecBox;
    private readonly TextBox _kucoinKeyBox, _kucoinSecBox, _kucoinPassBox;
    private readonly TextBox _hlWalletBox, _hlPrivKeyBox;
    private readonly ComboBox _cryptoKlineSrcCombo;
    private readonly TextBox _cryptoKlineUrlBox, _cryptoKlineAuthBox, _cryptoKlineKeyBox;
    private readonly Dictionary<string, Border> _cryptoVenueCards = new(StringComparer.OrdinalIgnoreCase);
    private readonly Dictionary<string, Control> _cryptoVenueDetailPanes = new(StringComparer.OrdinalIgnoreCase);
    private readonly Dictionary<string, TextBlock> _cryptoVenueBadges = new(StringComparer.OrdinalIgnoreCase);
    private string _selectedCryptoCard = "binance";

    // 3. LLM (8 大服务商全联动 + 独立平台密钥名)
    private readonly ToggleSwitch _llmEnabledChk;
    private readonly ComboBox _llmProvCombo;
    private readonly TextBox _llmModelBox, _llmUrlBox, _llmKeyBox, _llmBudgetBox, _llmTempBox, _llmTokensBox, _llmTimeoutBox;
    private readonly TextBox _llmRefreshMinBox, _llmMaxAgeMinBox, _llmLookbackBox;
    private readonly ToggleSwitch _llmJsonStrictChk;
    private readonly TextBlock _llmKeyStateTxt = new() { Text = "本地 Ollama 免密钥", FontSize = 11, Classes = { "caption" }, VerticalAlignment = VerticalAlignment.Center };
    private readonly WrapPanel _llmModelChipsWrap = new() { Orientation = Orientation.Horizontal, Margin = new Thickness(0, 0, 0, 8) };
    private Dictionary<string, bool> _savedSecretsPresence = new(StringComparer.OrdinalIgnoreCase);

    // 4. Strategy & Auto Evolution + CTA 预设 + 自定义 .py 策略工作台 + 策略库
    private readonly ComboBox _usStrategyCombo, _cryptoStrategyCombo, _benchCombo;
    private readonly ToggleSwitch _autoEvoChk, _autoIncubChk, _autoShadowChk, _dynPoolChk, _unlockAllStratChk;
    private readonly TextBox _customPoolBox;
    private readonly TextBox _ctaLookbackBox, _ctaTargetVolBox, _ctaRebalBarsBox, _ctaTurnBufBox, _ctaCorrDampBox;
    private readonly Border _freezeBanner;
    private readonly TextBlock _freezeBannerTxt = new() { FontSize = 11.5, TextWrapping = TextWrapping.Wrap };
    private readonly TextBox _customPyNameBox, _customPyCodeBox;
    private readonly StackPanel _customAstResultSp = new() { Spacing = 4 };
    private readonly StackPanel _strategyCatalogSp = new() { Spacing = 6 };
    private string _lockedTradfiStrategy = "";
    private bool _strategiesLoaded;

    // 5. Crypto Ops (完整 11 项)
    private readonly TextBox _cryptoPaperCapBox, _futuresLiveCapBox, _cryptoLevBox, _futuresRiskPctBox;
    private readonly TextBox _cryptoStopBox, _cryptoDailyDdBox, _cryptoBeRBox, _cryptoTrailAtrBox;
    private readonly ToggleSwitch _cryptoMakerOnlyChk, _cryptoWsFastChk;
    private readonly ComboBox _cryptoMarginCombo;

    // 6. Prediction (完整 10 项 + Polymarket & Binance 双平台品牌卡片)
    private readonly ComboBox _predProvCombo;
    private readonly TextBox _predCapBox, _predKellyBox, _predMinEdgeBox, _predDailyLossCapBox, _predEarlyTpBox, _predRfRateBox;
    private readonly TextBox _polyKeyBox, _polyFunderBox;
    private readonly ToggleSwitch _predAutoChk, _predReqClobChk, _predAllowMidSlChk, _predShortShadowChk;
    private readonly TextBlock _predBnProbeTxt = new() { Text = "点击探测可只读查询币安预测钱包与可用合约", FontSize = 11.5, Classes = { "muted" }, TextWrapping = TextWrapping.Wrap };
    private readonly Dictionary<string, Border> _predVenueCards = new(StringComparer.OrdinalIgnoreCase);
    private readonly Dictionary<string, Control> _predVenueDetailPanes = new(StringComparer.OrdinalIgnoreCase);
    private readonly Dictionary<string, TextBlock> _predVenueBadges = new(StringComparer.OrdinalIgnoreCase);
    private string _selectedPredCard = "polymarket";

    // 7. Risk (完整 18 项：核心 + 微观执行 + 盘前盘后夜盘扩展)
    private readonly TextBox _riskCapitalBox, _riskMaxPosBox, _riskMaxPosPctBox, _riskStopLossBox, _riskDailyLossBox;
    private readonly TextBox _riskMaxOrdersDayBox, _riskLoopSecBox, _riskMaxSpreadBox;
    private readonly TextBox _riskLimitOffsetBox, _riskMaxLimitDevBox, _riskMaxQuoteAgeBox, _riskStaleCyclesBox, _riskPaperFeeBox, _riskPaperSlipBox;
    private readonly ComboBox _riskTifCombo;
    private readonly TextBox _riskCancelCyclesBox;
    private readonly TextBox _riskExtSpreadBox, _riskOvernightSpreadBox, _riskExtPosScaleBox, _riskOvernightPosScaleBox, _riskExtLimitOffBox;
    private readonly ToggleSwitch _riskExtAuctionBufChk;

    // 8. Alerts
    private readonly TextBox _webhookUrlBox;
    private readonly ToggleSwitch _webhookEnabledChk;

    // 9. Engine (云端节点 + 5 大市场测速)
    private readonly ToggleSwitch _cloudEnabledChk;
    private readonly TextBox _cloudUrlBox, _cloudTokenBox;
    private readonly TextBlock _netBenchResultTxt = new() { Text = "点击「实测 5 大市场延迟」评估当前网络到各交易所/券商延迟", FontSize = 11.5, Classes = { "mono", "muted" }, TextWrapping = TextWrapping.Wrap };

    // 10. Vault & Admin Auth + 安全体检
    private readonly TextBlock _vaultInfoTxt;
    private readonly ToggleSwitch _adminAuthEnabledChk;
    private readonly TextBox _vaultPwBox, _vaultTotpBox, _adminUserBox, _adminDisplayBox, _adminCurPwBox, _adminNewPwBox, _adminNewPw2Box;
    private readonly TextBlock _secAuditTxt = new() { Text = "点击「执行一键安全审计」校验金库状态、哈希链与凭据隔离", FontSize = 11.5, Classes = { "mono", "muted" }, TextWrapping = TextWrapping.Wrap };

    // 11. Agent Hub (4 真实 KPI + 审批提案队列 + 13 端 MCP + 插件启停/脚手架 + 工具下拉试跑 + 审计流)
    private readonly ToggleSwitch _agentConfirmChk, _ahAllowWriteChk;
    private readonly TextBlock _ahKpiAgents = new() { Text = "--", FontSize = 17, FontWeight = FontWeight.Bold, Classes = { "mono" } };
    private readonly TextBlock _ahKpiTools = new() { Text = "--", FontSize = 17, FontWeight = FontWeight.Bold, Classes = { "mono" } };
    private readonly TextBlock _ahKpiPlugins = new() { Text = "--", FontSize = 17, FontWeight = FontWeight.Bold, Classes = { "mono" } };
    private readonly TextBlock _ahKpiHw = new() { Text = "--", FontSize = 15, FontWeight = FontWeight.Bold, Classes = { "mono" } };
    private readonly ComboBox _ahClientCombo, _ahScaffKindCombo, _ahToolCombo;
    private readonly TextBlock _ahClientHintTxt = new() { Text = "", FontSize = 11, Classes = { "caption" }, TextWrapping = TextWrapping.Wrap };
    private readonly TextBox _ahConfigPreBox;
    private readonly TextBox _ahScaffNameBox, _ahScaffDescBox;
    private readonly TextBox _ahToolArgsBox;
    private readonly TextBlock _ahToolOutTxt = new() { Text = "选择上方 Tier-0 只读工具后点击「在线试跑」查看返回结果", FontSize = 11.5, Classes = { "mono", "muted" }, TextWrapping = TextWrapping.Wrap };
    private readonly StackPanel _ahProposalsSp = new() { Spacing = 6 };
    private readonly StackPanel _ahPluginsSp = new() { Spacing = 6 };
    private readonly StackPanel _ahAuditSp = new() { Spacing = 4 };
    private readonly TextBlock _ahHwDetailTxt = new() { Text = "等待读取硬件算力与节流保护摘要…", FontSize = 11.5, Classes = { "muted" }, TextWrapping = TextWrapping.Wrap };
    private JsonElement _lastAgentOverview;

    // 12. Developer (69 项全参数分组控台 + 代理/调试 + 运行环境透视 + REST API 实时探针 + JSON 热应用)
    private readonly TextBox _dashPortBox, _proxyBox, _apiTimeoutBox, _apiRetriesBox, _rawJsonBox, _devParamSearchBox;
    private readonly ComboBox _cliLangCombo;
    private readonly ToggleSwitch _dryRunChk, _debugTraceChk;
    private readonly Dictionary<string, Button> _devParamGrpBtns = new(StringComparer.OrdinalIgnoreCase);
    private readonly StackPanel _devParamListSp = new() { Spacing = 6 };
    private readonly Dictionary<string, (string Group, string Type, Control Input)> _devParamInputs = new(StringComparer.OrdinalIgnoreCase);
    private readonly StackPanel _devEnvGridSp = new() { Spacing = 5 };
    private readonly TextBlock _devProbeMetaTxt = new() { Text = "点击上方任意接口按钮发起实时只读探测", FontSize = 11, Classes = { "caption", "mono" } };
    private readonly TextBox _devProbeOutBox;
    private string _activeDevParamGroup = "strategy";
    private JsonElement _lastSettingsSnapshot;

    // 13. Manuals (原生 MarkdownViewerControl 富文本阅读器，默认新手快速入门)
    private readonly MarkdownViewerControl _markdownViewer;
    private readonly TextBox _manualSearchBox;
    private readonly Dictionary<string, string> _manualDocs = new();
    private readonly Dictionary<string, Button> _manualTabBtns = new();
    private List<(string Group, string GroupEn, List<(string Label, string LabelEn, string Cmd, string Desc, string DescEn)> Items)> _cliGroups = [];
    private string _activeManualKey = "tutorial_md";
    private bool _manualsLoaded;

    // 14. About & GitHub Auto Update
    private readonly TextBlock _aboutVerTxt;
    private readonly TextBlock _aboutBuildTxt;
    private readonly TextBlock _updateStatusTxt;
    private readonly TextBox _ghRepoBox, _ghBranchBox, _ghPollMinBox, _ghTokenBox;
    private readonly ToggleSwitch _ghUpdEnabledChk, _ghUpdNotifyChk;

    public SettingsView(WorkstationHost host)
    {
        _host = host;

        _categories =
        [
            new("overview", "设置总览", "IconHome", "总览 导航 概览 hub overview"),
            new("general", "通用", "IconSettings", "通用 外观 主题 毛玻璃 字体 语言 时区 托盘 后台 悬浮 盯盘条 引擎"),
            new("tradfi-broker", "美股券商设置", "IconBank", "美股 券商 schwab 嘉信 oauth ibkr 盈透 alpaca tradier k线源"),
            new("crypto-exchange", "加密市场交易平台设置", "IconCrypto", "加密 交易所 binance 币安 bybit okx bitget gate kucoin hyperliquid k线源 标的池"),
            new("prediction", "预测市场设置", "IconPrediction", "预测 市场 polymarket 币安 凯利 优势 clob 私钥"),
            new("llm", "模型网关", "IconBrain", "llm 大模型 ollama deepseek openai gemini 预算 温度"),
            new("strategy", "策略与进化", "IconSpark", "策略 自动进化 孵化 影子盘 cta 宽池 回看 波动率 换手"),
            new("crypto-ops", "加密合约", "IconLeverage", "合约 杠杆 逐仓 止损 保本 追踪止盈 maker alpha-x"),
            new("risk", "交易风控", "IconShield", "风控 止损 熔断 仓位 点差 滑点 手续费 夜盘 扩展时段"),
            new("alerts", "通知推送", "IconBell", "通知 webhook 飞书 钉钉 discord"),
            new("engine", "云端节点", "IconCloud", "云端 节点 远程 测速 延迟"),
            new("security-vault", "金库与密码", "IconLock", "金库 vault 密码 管理员 审计 安全"),
            new("agent-hub", "Agent 审批", "IconBot", "agent mcp claude cursor 插件 审批 工具"),
            new("developer", "开发者", "IconCode", "开发者 端口 代理 proxy dry-run debug json"),
            new("manuals", "使用手册", "IconBook", "手册 文档 教程 cli"),
            new("about", "关于与更新", "IconInfo", "关于 版本 更新 日志 github token"),
        ];

        // ─── 0. 设置总览 (overview · 与 Web 看板一致的一键导航网格) ────
        var hubWrap = new WrapPanel { Orientation = Orientation.Horizontal };
        foreach (var cat in _categories.Skip(1))
        {
            string capK = cat.Key;
            var cardSp = new StackPanel { Spacing = 4, Width = 200 };
            var headRow = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8, VerticalAlignment = VerticalAlignment.Center };
            headRow.Children.Add(UiFactory.MakeIcon(cat.IconKey, 16, UiFactory.ResBrush("AccentBlueTextBrush", "#60A5FA")));
            headRow.Children.Add(new TextBlock { Text = cat.Title, FontSize = 13, FontWeight = FontWeight.SemiBold, VerticalAlignment = VerticalAlignment.Center });
            cardSp.Children.Add(headRow);
            cardSp.Children.Add(new TextBlock { Text = cat.Keywords.Split(' ').Take(4).Aggregate((a, b) => $"{a} · {b}"), FontSize = 11, Classes = { "muted" }, TextTrimming = TextTrimming.CharacterEllipsis });
            var btnCard = new Button
            {
                Content = cardSp,
                Classes = { "ghost" },
                Padding = new Thickness(14, 12),
                Margin = new Thickness(0, 0, 10, 10),
                CornerRadius = new CornerRadius(10),
                BorderThickness = new Thickness(1),
                HorizontalContentAlignment = HorizontalAlignment.Left,
                Cursor = new Cursor(StandardCursorType.Hand),
            };
            btnCard.Bind(Button.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceCardBrush"));
            btnCard.Bind(Button.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));
            btnCard.Click += (_, _) => SelectSection(capK, animateIcon: true);
            hubWrap.Children.Add(btnCard);
        }
        var paneOverview = new StackPanel { Spacing = 10 };
        paneOverview.Children.Add(new TextBlock { Text = "交易平台与通道快捷入口", FontSize = 14, FontWeight = FontWeight.SemiBold, Margin = new Thickness(2, 0, 0, 2) });
        var channelGrid = new Grid { ColumnDefinitions = new ColumnDefinitions("*,10,*,10,*"), Margin = new Thickness(0, 0, 0, 8) };
        Border MakeChannelHero(string key, string title, string sub, string countBadge, string hex, VenueBrandLogos.VenueMeta logoMeta)
        {
            var topR = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*,Auto"), ColumnSpacing = 10 };
            var logo = VenueBrandLogos.CreateBadge(logoMeta, 34);
            var txtSp = new StackPanel { VerticalAlignment = VerticalAlignment.Center, Spacing = 2 };
            txtSp.Children.Add(new TextBlock { Text = title, FontSize = 13.5, FontWeight = FontWeight.SemiBold });
            txtSp.Children.Add(new TextBlock { Text = sub, FontSize = 11, Classes = { "muted" }, TextTrimming = TextTrimming.CharacterEllipsis });
            var bg = UiFactory.Badge(countBadge, out _, hex, $"#22{hex.TrimStart('#')}");
            Grid.SetColumn(logo, 0); Grid.SetColumn(txtSp, 1); Grid.SetColumn(bg, 2);
            topR.Children.Add(logo); topR.Children.Add(txtSp); topR.Children.Add(bg);
            var b = new Border
            {
                CornerRadius = new CornerRadius(10),
                BorderThickness = new Thickness(1),
                Padding = new Thickness(13, 11),
                Cursor = new Cursor(StandardCursorType.Hand),
                Child = topR,
            };
            b.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceCardBrush"));
            b.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));
            b.PointerPressed += (_, _) => SelectSection(key, animateIcon: true);
            return b;
        }
        var chUs = MakeChannelHero("tradfi-broker", "美股券商设置", "Schwab / IBKR / Alpaca / Tradier / Moomoo", "5 平台", "#00A0DF", VenueBrandLogos.UsBrokers[0]);
        var chCr = MakeChannelHero("crypto-exchange", "加密市场交易平台", "Binance / Bybit / OKX / Bitget / Gate / KuCoin / HL", "7 平台", "#F0B90B", VenueBrandLogos.CryptoExchanges[0]);
        var chPr = MakeChannelHero("prediction", "预测市场设置", "Polymarket CLOB / Binance 预测轨道", "2 平台", "#3B82F6", VenueBrandLogos.PredictionVenues[0]);
        Grid.SetColumn(chUs, 0); Grid.SetColumn(chCr, 2); Grid.SetColumn(chPr, 4);
        channelGrid.Children.Add(chUs); channelGrid.Children.Add(chCr); channelGrid.Children.Add(chPr);
        paneOverview.Children.Add(channelGrid);
        paneOverview.Children.Add(new TextBlock { Text = "全部系统配置模块", FontSize = 14, FontWeight = FontWeight.SemiBold, Margin = new Thickness(2, 4, 0, 2) });
        paneOverview.Children.Add(hubWrap);
        _panes["overview"] = paneOverview;

        // ─── 1. General ─────────────────────────────────────────────
        _backdropCombo = UiFactory.MakeCombo([("亚克力毛玻璃（推荐）", "acrylic"), ("Mica 云母材质", "mica"), ("经典纯色背景", "solid")], 252, 0);
        _fontFamilyCombo = UiFactory.MakeCombo([("MiSans（小米兰亭·推荐）", "misans"), ("微软雅黑 UI", "yahei_ui"), ("微软雅黑标准", "yahei"), ("思源黑体", "noto_sc"), ("Win11 默认", "win11_default")], 252, 0);
        _uiModeCombo = UiFactory.MakeCombo([("专业量化模式", "dev"), ("新手引导模式", "beginner")], 224, 0);
        _langCombo = UiFactory.MakeCombo(
            LocaleService.SupportedLanguages.Select(l => (l.NativeLabel, l.Code)).ToArray(),
            172, 0);
        _langCombo.Tag = "keep_locale";
        _tzCombo = UiFactory.MakeCombo([("北京时间 (Shanghai)", "Asia/Shanghai"), ("美东时间 (New_York)", "America/New_York"), ("协调世界时 (UTC)", "UTC")], 238, 0);
        _pollSecBox = UiFactory.MakeInput("5", 76, mono: true);
        _pollSecBox.Text = "5";
        _compactTablesChk = UiFactory.MakeToggle("紧凑", "标准", false);
        _showCoreBarsChk = UiFactory.MakeToggle("显示", "隐藏", true);
        _closeActionCombo = UiFactory.MakeCombo([
            ("每次关闭时询问（推荐）", "ask"),
            ("最小化到系统托盘留存后台", "tray"),
            ("直接彻底退出软件", "exit"),
        ], 238, 0);
        UiFactory.SelectComboTag(_closeActionCombo, TrayHostService.CloseAction);
        _miniTickerChk = UiFactory.MakeToggle("开启浮窗", "关闭", TrayHostService.AutoShowMiniTicker);

        UiFactory.SelectComboTag(_backdropCombo, _host.BackdropMode);
        UiFactory.SelectComboTag(_fontFamilyCombo, _host.FontPreset);
        UiFactory.SelectComboTag(_uiModeCombo, _host.UiMode);
        _syncingLangCombo = true;
        UiFactory.SelectComboTag(_langCombo, LocaleService.CurrentLanguage);
        _syncingLangCombo = false;

        _backdropCombo.SelectionChanged += (_, _) => { if (!_suppressAutoSave) _host.ApplyBackdrop(UiFactory.GetComboTag(_backdropCombo, "acrylic")); };
        _fontFamilyCombo.SelectionChanged += (_, _) => { if (!_suppressAutoSave) _host.ApplyFont(UiFactory.GetComboTag(_fontFamilyCombo, "misans"), "smooth"); };
        _uiModeCombo.SelectionChanged += (_, _) => { if (!_suppressAutoSave) { _host.ApplyUiModeAction(UiFactory.GetComboTag(_uiModeCombo, "dev")); ScheduleAutoSave(); } };
        _langCombo.SelectionChanged += (_, _) =>
        {
            if (_syncingLangCombo) return;
            string lang = UiFactory.GetComboTag(_langCombo, "zh-CN");
            LocaleService.SetLanguage(lang, persist: true);
            if (!_suppressAutoSave) ScheduleAutoSave();
        };
        _tzCombo.SelectionChanged += (_, _) => ScheduleAutoSave();
        _compactTablesChk.IsCheckedChanged += (_, _) => ScheduleAutoSave();
        _showCoreBarsChk.IsCheckedChanged += (_, _) => ScheduleAutoSave();
        _pollSecBox.LostFocus += (_, _) => ScheduleAutoSave();
        _closeActionCombo.SelectionChanged += (_, _) =>
        {
            if (_suppressAutoSave) return;
            string act = UiFactory.GetComboTag(_closeActionCombo, "ask");
            TrayHostService.SetCloseAction(act);
            string msg = act switch
            {
                "tray" => "已设定：点击右上角 × 将最小化至系统托盘留存后台并弹出气泡提示",
                "exit" => "已设定：点击右上角 × 将直接彻底退出软件与托盘进程",
                _ => "已设定：每次点击右上角 × 时弹出确认窗口，自由选择留存后台或彻底退出",
            };
            _host.Toast(msg, "ok");
        };
        TrayHostService.PrefsChanged += () => Avalonia.Threading.Dispatcher.UIThread.Post(() =>
        {
            bool prev = _suppressAutoSave;
            _suppressAutoSave = true;
            try
            {
                UiFactory.SelectComboTag(_closeActionCombo, TrayHostService.CloseAction);
            }
            finally { _suppressAutoSave = prev; }
        });
        _miniTickerChk.IsCheckedChanged += (_, _) =>
        {
            if (_suppressAutoSave) return;
            bool on = _miniTickerChk.IsChecked == true;
            TrayHostService.SetAutoShowMiniTicker(on);
            _host.ToggleMiniTicker(on);
        };

        var paneGeneral = new StackPanel();
        paneGeneral.Children.Add(UiFactory.SettingsCard("IconServer", "点击右上角 × 关闭窗口时的行为", "支持「每次询问」「留存系统托盘后台（带气泡通知）」「直接彻底退出软件」三档精准控制", _closeActionCombo));
        paneGeneral.Children.Add(UiFactory.SettingsCard("IconTrade", "迷你悬浮盯盘条（屏幕置顶）", "独立亚克力置顶行情条，随时盯盘核心指数与账户净值", _miniTickerChk));

        paneGeneral.Children.Add(UiFactory.SettingsCard("IconSpark", "窗口毛玻璃材质（旗舰深色碳墨）", "Windows 11 原生亚克力毛玻璃 / Mica 云母 / 经典纯色", _backdropCombo));
        paneGeneral.Children.Add(UiFactory.SettingsCard("IconFont", "界面字体（Skia 4K 原生渲染）", "内置规范化 4 档正版小米 MiSans，支持与微软雅黑/思源黑体即时切换，同步应用至界面、表格与图表", _fontFamilyCombo));
        paneGeneral.Children.Add(UiFactory.SettingsCard("IconUser", "用户工作模式", "新手模式聚焦核心监控；专业模式开放全部科研与底层执行参数", _uiModeCombo));

        var langTz = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8, VerticalAlignment = VerticalAlignment.Center };
        langTz.Children.Add(_langCombo); langTz.Children.Add(_tzCombo);
        paneGeneral.Children.Add(UiFactory.SettingsCard("IconGlobe", "界面语言与展示时区", "实时热切全站控件与 Skia 图表语言，同步统一日志时间轴基准", langTz));

        var pollSp = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 14, VerticalAlignment = VerticalAlignment.Center };
        pollSp.Children.Add(_pollSecBox); pollSp.Children.Add(_compactTablesChk); pollSp.Children.Add(_showCoreBarsChk);
        paneGeneral.Children.Add(UiFactory.SettingsCard("IconTimer", "轮询间隔（秒）、紧凑表格与核心状态条", "同步 Web 看板刷新节律、表格密度与顶部状态条开关", pollSp));

        var hostBtns = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8, VerticalAlignment = VerticalAlignment.Center };
        var bProbe = new Button { Content = "立即探活", Classes = { "ghost" } };
        bProbe.Click += async (_, _) => await ProbeBackendAsync();
        var bRestart = new Button { Content = "重启托管引擎", Classes = { "ghost" } };
        bRestart.Click += async (_, _) =>
        {
            await _host.RunBusyAsync("重启本地 8770 引擎…", async () =>
            {
                var st = await _host.Backend.RestartManagedAsync();
                if (_hostStatusTxt != null) _hostStatusTxt.Text = $"{st.LaunchSource} · {st.Message}";
                _host.Notify(st.Message, !st.Ready);
            });
        };
        var bBrowser = new Button { Content = "浏览器打开看板", Classes = { "ghost" } };
        bBrowser.Click += (_, _) => OpenUrl(BackendEndpointService.CurrentBaseUrl);
        hostBtns.Children.Add(bProbe); hostBtns.Children.Add(bRestart); hostBtns.Children.Add(bBrowser);
        paneGeneral.Children.Add(UiFactory.SettingsCard("IconServer", "本机 / 远程 PrismQuant 引擎连接", $"当前端点 · {BackendEndpointService.CurrentBaseUrl}", hostBtns, out _hostStatusTxt));

        var txtEndpoint = UiFactory.MakeInput("http://127.0.0.1:8770 或 https://cloud-node:8770", 260, mono: true);
        txtEndpoint.Text = BackendEndpointService.CurrentBaseUrl;
        var txtWsProxy = UiFactory.MakeInput("WS 代理 (可选, http://127.0.0.1:7890)", 210, mono: true);
        txtWsProxy.Text = BackendEndpointService.ProxyUrl;
        var bApplyEndpoint = new Button { Content = "切换端点", Classes = { "primary" } };
        bApplyEndpoint.Click += async (_, _) =>
        {
            string url = (txtEndpoint.Text ?? "").Trim();
            string prx = (txtWsProxy.Text ?? "").Trim();
            BackendEndpointService.SetActiveEndpoint(url, proxyUrl: prx);
            bool alive = await BackendHostService.ProbeHealthAsync(2000, BackendEndpointService.CurrentBaseUrl);
            if (_hostStatusTxt != null)
                _hostStatusTxt.Text = alive ? $"节点在线 · {BackendEndpointService.CurrentBaseUrl}" : $"节点未响应 · {BackendEndpointService.CurrentBaseUrl}";
            _host.Notify(alive ? $"已切换至引擎节点：{BackendEndpointService.CurrentBaseUrl}" : $"已保存端点，但探活失败：{BackendEndpointService.CurrentBaseUrl}", !alive);
        };
        var epRow = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 6, VerticalAlignment = VerticalAlignment.Center };
        epRow.Children.Add(txtEndpoint); epRow.Children.Add(txtWsProxy); epRow.Children.Add(bApplyEndpoint);
        paneGeneral.Children.Add(UiFactory.SettingsCard("IconCloud", "云端执行节点与桌面 WS 代理路由", "支持切换本地托管端口或远程 deploy/cloud-executor 节点，配置原子落盘至 LocalAppData", epRow));

        var gCfg = EngineGuardianService.Config;
        var togAutoStart = UiFactory.MakeToggle("自动拉起全栈", "仅连接已有", gCfg.AutoStartFullStack);
        var togAutoHeal = UiFactory.MakeToggle("掉线自动自愈", "手动恢复", gCfg.AutoHealOnDrop);
        var togKeepAlive = UiFactory.MakeToggle("退出保留引擎", "随桌面关闭", gCfg.KeepEngineAliveOnExit);
        void PersistGuardian()
        {
            EngineGuardianService.SaveConfig(new GuardianConfig
            {
                AutoStartFullStack = togAutoStart.IsChecked == true,
                AutoHealOnDrop = togAutoHeal.IsChecked == true,
                KeepEngineAliveOnExit = togKeepAlive.IsChecked == true,
            });
            _host.Toast("桌面优先守护策略已保存", "ok");
        }
        togAutoStart.IsCheckedChanged += (_, _) => PersistGuardian();
        togAutoHeal.IsCheckedChanged += (_, _) => PersistGuardian();
        togKeepAlive.IsCheckedChanged += (_, _) => PersistGuardian();
        var bGuardianHeal = new Button { Content = "立即拉起全栈", Classes = { "primary" }, Padding = new Thickness(10, 4), FontSize = 11.5 };
        bGuardianHeal.Click += async (_, _) =>
        {
            await _host.RunBusyAsync("拉起全栈量化引擎与看板…", async () =>
            {
                var st = _host.Guardian != null
                    ? await _host.Guardian.TriggerManualHealAsync(preferFullStack: true)
                    : await _host.Backend.EnsureFullStackReadyAsync(preferFullStack: true);
                _host.Notify(st.Message, !st.Ready);
            });
        };
        var bGuardianLog = new Button { Content = "守护日志", Classes = { "ghost" }, Padding = new Thickness(9, 4), FontSize = 11.5 };
        bGuardianLog.Click += (_, _) => _host.ShowCode("本地引擎守护日志 (backend_managed.log)", BackendHostService.ReadRecentManagedLog(160));
        var gCtrlWrap = new WrapPanel { Orientation = Orientation.Horizontal, VerticalAlignment = VerticalAlignment.Center };
        foreach (Control c in new Control[] { togAutoStart, togAutoHeal, togKeepAlive, bGuardianHeal, bGuardianLog })
        {
            c.Margin = new Thickness(0, 0, 8, 2);
            gCtrlWrap.Children.Add(c);
        }
        paneGeneral.Children.Add(UiFactory.SettingsCard("IconShield", "桌面优先 · 引擎与看板 7×24 自动拉起与自愈守护", "启动自动检测并拉起全栈 (up --all-markets)，运行中引擎意外掉线桌面端不跟着掉并自动在后台自愈恢复", gCtrlWrap));

        var togAudio = UiFactory.MakeToggle("开启音效", "静音", AudioRadarService.Enabled);
        togAudio.IsCheckedChanged += (_, _) =>
        {
            AudioRadarService.Enabled = togAudio.IsChecked == true;
            if (AudioRadarService.Enabled) AudioRadarService.PlayTradeFill();
            _host.Toast(AudioRadarService.Enabled ? "交易大厅声效雷达已开启" : "声效雷达已静音", "ok");
        };
        var bTestChime = new Button { Content = "试听提示音", Classes = { "ghost" }, Padding = new Thickness(9, 4), FontSize = 11.5 };
        bTestChime.Click += (_, _) => AudioRadarService.PlayPriceAlert();
        var audioSp = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8, VerticalAlignment = VerticalAlignment.Center };
        audioSp.Children.Add(togAudio); audioSp.Children.Add(bTestChime);
        paneGeneral.Children.Add(UiFactory.SettingsCard("IconBell", "Lumen OS 交易大厅声效雷达 & 全局系统热键", "成交/预警/风控熔断专属音效 · 全局热键 Alt+Space (Lumen Spotlight)、Ctrl+Shift+H (隐身老板键)、Ctrl+J (AI 指挥官)、F11 (大屏墙)", audioSp));

        var bOnboarding = new Button { Content = "启动 5 步出厂引导", Classes = { "primary" } };
        bOnboarding.Click += (_, _) => _host.OpenOnboardingWizard(0);
        paneGeneral.Children.Add(UiFactory.SettingsCard("IconSpark", "交互式 5 步出厂配置引导向导", "随时重跑开箱向导：切换 0 API 体验模式、定制外观字体、查看官方渠道或配置首个 CTA 策略", bOnboarding));
        _panes["general"] = paneGeneral;

        // ─── 2A. 美股券商设置 (tradfi-broker · 5 大美股券商 Brand Logo 卡片网格 + 专属配置工作区) ──
        _tradfiVenueCombo = UiFactory.MakeCombo([("Charles Schwab 嘉信", "schwab"), ("Interactive Brokers 盈透", "ibkr"), ("Alpaca Markets", "alpaca"), ("Tradier Brokerage", "tradier"), ("Moomoo 富途牛牛", "moomoo")], 210, 0);
        _partitionCombo = UiFactory.MakeCombo([("美股传统金融", "us_equity"), ("加密合约 Alpha-X", "crypto_omni"), ("预测市场", "prediction")], 176, 0);
        _usSessionCombo = UiFactory.MakeCombo([("23h 全时段（盘前/盘中/盘后/夜盘）", "23h"), ("仅常规交易时段", "regular"), ("常规 + 盘前盘后", "extended")], 260, 0);
        _schwabKeyBox = UiFactory.MakeInput("留空保持已存 App Key", isPassword: true);
        _schwabSecBox = UiFactory.MakeInput("留空保持已存 App Secret", isPassword: true);
        _schwabCbBox = UiFactory.MakeInput("https://127.0.0.1:8182", mono: true);
        _schwabOauthRespBox = UiFactory.MakeInput("完成嘉信登录后粘贴浏览器回调完整 URL（含 code=...）", mono: true);
        _alpacaKeyBox = UiFactory.MakeInput("Alpaca API Key ID", isPassword: true);
        _alpacaSecBox = UiFactory.MakeInput("Alpaca API Secret Key", isPassword: true);
        _ibkrHostBox = UiFactory.MakeInput("127.0.0.1", mono: true); _ibkrHostBox.Text = "127.0.0.1";
        _ibkrPortBox = UiFactory.MakeInput("7497", mono: true); _ibkrPortBox.Text = "7497";
        _ibkrGwUrlBox = UiFactory.MakeInput("https://127.0.0.1:5000/v1/api", mono: true);
        _ibkrAccountBox = UiFactory.MakeInput("IBKR Account ID（可选）", mono: true);
        _ibkrVerifySslChk = UiFactory.MakeToggle("校验 SSL", "跳过自签", false);
        _tradierTokenBox = UiFactory.MakeInput("Tradier Bearer Access Token（留空保持已存）", isPassword: true);
        _tradierAcctBox = UiFactory.MakeInput("Tradier Account ID（可选）", mono: true);
        _moomooHostBox = UiFactory.MakeInput("127.0.0.1", mono: true); _moomooHostBox.Text = "127.0.0.1";
        _moomooPortBox = UiFactory.MakeInput("11111", mono: true); _moomooPortBox.Text = "11111";
        _moomooEnvCombo = UiFactory.MakeCombo([("模拟交易 (SIMULATE)", "SIMULATE"), ("实盘交易 (REAL)", "REAL")], 200, 0);
        _moomooAcctBox = UiFactory.MakeInput("Moomoo / 富途账户 ID（可选）", mono: true);
        _moomooPwdBox = UiFactory.MakeInput("交易解锁密码（可选 · 仅实盘需要 · 留空保持已存）", isPassword: true);
        _tradfiKlineSrcCombo = UiFactory.MakeCombo([("自动优选 (Schwab/Yahoo)", "auto"), ("Charles Schwab", "schwab"), ("Yahoo Finance", "yahoo"), ("Polygon.io", "polygon"), ("自定义 HTTP 模板", "custom")], 214, 0);
        _klineFallbackChk = UiFactory.MakeToggle("自动降级", "关闭", true);
        _tradfiKlineUrlBox = UiFactory.MakeInput("https://api.example.com/klines?symbol={symbol}&interval={interval}&limit={limit}", mono: true);
        _tradfiKlineAuthBox = UiFactory.MakeInput("Authorization / X-API-Key / query:apikey", mono: true); _tradfiKlineAuthBox.Text = "Authorization";
        _tradfiKlineKeyBox = UiFactory.MakeInput("留空保持已存 K 线源 API Key", isPassword: true);

        var paneTradfi = new StackPanel { Spacing = 10 };
        var usGrid = new Grid { ColumnDefinitions = new ColumnDefinitions("*,10,*"), RowDefinitions = new RowDefinitions("Auto,10,Auto,10,Auto") };
        for (int i = 0; i < VenueBrandLogos.UsBrokers.Length; i++)
        {
            var meta = VenueBrandLogos.UsBrokers[i];
            var card = BuildVenueSelectorCard(meta, _usVenueBadges, () => SelectUsVenueCard(meta.Id));
            _usVenueCards[meta.Id] = card;
            Grid.SetRow(card, (i / 2) * 2);
            Grid.SetColumn(card, (i % 2) * 2);
            usGrid.Children.Add(card);
        }
        paneTradfi.Children.Add(usGrid);

        // 4 个美股券商各自的专属配置工作面板（点击上方任意品牌卡片即时切换）
        _schwabReauthRemindChk = UiFactory.MakeToggle("到期提醒", "关闭", true);
        var schwabHealthGrid = new StackPanel { Spacing = 6 };
        var schwabHealthTop = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto,Auto"), ColumnSpacing = 10 };
        var schwabHealthLeft = new StackPanel { Spacing = 2, VerticalAlignment = VerticalAlignment.Center };
        schwabHealthLeft.Children.Add(_schwabTokenStatusTxt);
        schwabHealthLeft.Children.Add(_schwabTokenCountdownTxt);
        var bSchwabQuickRenew = new Button { Content = "立即重新授权（续期 7 天）", Classes = { "primary" }, Padding = new Thickness(11, 5), FontSize = 11.5, VerticalAlignment = VerticalAlignment.Center };
        bSchwabQuickRenew.Click += async (_, _) => await StartSchwabOauthAsync();
        Grid.SetColumn(schwabHealthLeft, 0); Grid.SetColumn(_schwabReauthRemindChk, 1); Grid.SetColumn(bSchwabQuickRenew, 2);
        schwabHealthTop.Children.Add(schwabHealthLeft); schwabHealthTop.Children.Add(_schwabReauthRemindChk); schwabHealthTop.Children.Add(bSchwabQuickRenew);
        schwabHealthGrid.Children.Add(schwabHealthTop);
        schwabHealthGrid.Children.Add(_schwabTokenProg);
        var schwabHealthCard = new Border
        {
            CornerRadius = new CornerRadius(9),
            BorderThickness = new Thickness(1),
            BorderBrush = new SolidColorBrush(Color.Parse("#4400A0DF")),
            Background = new SolidColorBrush(Color.Parse("#1600A0DF")),
            Padding = new Thickness(12, 10),
            Child = schwabHealthGrid,
        };

        var schwabDetail = new StackPanel { Spacing = 8 };
        schwabDetail.Children.Add(BuildVenueDetailHeader(VenueBrandLogos.UsBrokers[0], "设为默认美股主券商", () => SetPrimaryUsVenue("schwab"), () => TestEndpointAsync("/api/test-venue", new { market = "tradfi", venue = "schwab" }, "Charles Schwab 连通测试")));
        schwabDetail.Children.Add(schwabHealthCard);
        schwabDetail.Children.Add(TwoCol(UiFactory.FieldGroup("Schwab App Key（留空保持已存）", _schwabKeyBox, 0), UiFactory.FieldGroup("Schwab App Secret（留空保持已存）", _schwabSecBox, 0)));
        schwabDetail.Children.Add(UiFactory.FieldGroup("OAuth2 Callback URL", _schwabCbBox, 0));
        var oauthBtns = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8, VerticalAlignment = VerticalAlignment.Center };
        var bOauthStart = new Button { Content = "1. 生成并打开嘉信登录页", Classes = { "primary" } };
        bOauthStart.Click += async (_, _) => await StartSchwabOauthAsync();
        var bOauthDone = new Button { Content = "2. 完成授权并校验连通", Classes = { "ghost" } };
        bOauthDone.Click += async (_, _) => await CompleteSchwabOauthAsync();
        var bRefreshTok = new Button { Content = "刷新 7 天倒计时", Classes = { "ghost" } };
        bRefreshTok.Click += async (_, _) => await LoadSchwabTokenHealthAsync();
        oauthBtns.Children.Add(bOauthStart); oauthBtns.Children.Add(bOauthDone); oauthBtns.Children.Add(bRefreshTok);
        schwabDetail.Children.Add(UiFactory.FieldGroup("授权回调 URL（登录成功后粘贴）", _schwabOauthRespBox, 0));
        schwabDetail.Children.Add(oauthBtns);
        _usVenueDetailPanes["schwab"] = WrapVenueDetailCard(schwabDetail);

        var ibkrDetail = new StackPanel { Spacing = 8 };
        ibkrDetail.Children.Add(BuildVenueDetailHeader(VenueBrandLogos.UsBrokers[1], "设为默认美股主券商", () => SetPrimaryUsVenue("ibkr"), () => TestEndpointAsync("/api/test-venue", new { market = "tradfi", venue = "ibkr" }, "Interactive Brokers 连通测试")));
        ibkrDetail.Children.Add(TwoCol(UiFactory.FieldGroup("Client Portal Gateway URL", _ibkrGwUrlBox, 0), UiFactory.FieldGroup("Account ID（可选）", _ibkrAccountBox, 0)));
        ibkrDetail.Children.Add(TwoCol(UiFactory.FieldGroup("IBKR TWS Host", _ibkrHostBox, 0), UiFactory.FieldGroup("IBKR TWS Port", _ibkrPortBox, 0)));
        ibkrDetail.Children.Add(UiFactory.SettingsCard("IconLock", "校验 Gateway HTTPS 证书", "本地自签证书请保持关闭", _ibkrVerifySslChk));
        _usVenueDetailPanes["ibkr"] = WrapVenueDetailCard(ibkrDetail);

        var alpacaDetail = new StackPanel { Spacing = 8 };
        alpacaDetail.Children.Add(BuildVenueDetailHeader(VenueBrandLogos.UsBrokers[2], "设为默认美股主券商", () => SetPrimaryUsVenue("alpaca"), () => TestEndpointAsync("/api/test-venue", new { market = "tradfi", venue = "alpaca" }, "Alpaca Markets 连通测试")));
        alpacaDetail.Children.Add(TwoCol(UiFactory.FieldGroup("Alpaca API Key ID（留空保持已存）", _alpacaKeyBox, 0), UiFactory.FieldGroup("Alpaca API Secret Key（留空保持已存）", _alpacaSecBox, 0)));
        _usVenueDetailPanes["alpaca"] = WrapVenueDetailCard(alpacaDetail);

        var tradierDetail = new StackPanel { Spacing = 8 };
        tradierDetail.Children.Add(BuildVenueDetailHeader(VenueBrandLogos.UsBrokers[3], "设为默认美股主券商", () => SetPrimaryUsVenue("tradier"), () => TestEndpointAsync("/api/test-venue", new { market = "tradfi", venue = "tradier" }, "Tradier Brokerage 连通测试")));
        tradierDetail.Children.Add(TwoCol(UiFactory.FieldGroup("Tradier Bearer Access Token（留空保持已存）", _tradierTokenBox, 0), UiFactory.FieldGroup("Tradier Account ID（可选）", _tradierAcctBox, 0)));
        _usVenueDetailPanes["tradier"] = WrapVenueDetailCard(tradierDetail);

        var moomooDetail = new StackPanel { Spacing = 8 };
        moomooDetail.Children.Add(BuildVenueDetailHeader(VenueBrandLogos.UsBrokers[4], "设为默认美股主券商", () => SetPrimaryUsVenue("moomoo"), () => TestEndpointAsync("/api/test-venue", new { market = "tradfi", venue = "moomoo" }, "Moomoo / 富途牛牛 OpenD 连通测试")));
        moomooDetail.Children.Add(new TextBlock
        {
            Text = "通过本机 Moomoo OpenD / FutuOpenD 网关直连美股/港股与期权通道（默认 127.0.0.1:11111，测试连通为 $0 只读探针）。",
            FontSize = 11.5,
            Classes = { "muted" },
            TextWrapping = TextWrapping.Wrap,
        });
        moomooDetail.Children.Add(TwoCol(UiFactory.FieldGroup("OpenD 网关地址 (Host)", _moomooHostBox, 0), UiFactory.FieldGroup("OpenD 端口 (Port)", _moomooPortBox, 0)));
        moomooDetail.Children.Add(TwoCol(UiFactory.FieldGroup("交易环境 (SIMULATE / REAL)", _moomooEnvCombo, 0), UiFactory.FieldGroup("Moomoo / 富途账户 ID（可选）", _moomooAcctBox, 0)));
        moomooDetail.Children.Add(UiFactory.FieldGroup("交易解锁密码（留空保持已存，仅实盘解锁用）", _moomooPwdBox, 0));
        _usVenueDetailPanes["moomoo"] = WrapVenueDetailCard(moomooDetail);

        var usDetailHost = new Grid();
        foreach (var p in _usVenueDetailPanes.Values) usDetailHost.Children.Add(p);
        paneTradfi.Children.Add(usDetailHost);
        SelectUsVenueCard("schwab");

        var usPair = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8, VerticalAlignment = VerticalAlignment.Center };
        usPair.Children.Add(_partitionCombo); usPair.Children.Add(_usSessionCombo);
        paneTradfi.Children.Add(UiFactory.SettingsCard("IconTimer", "默认启动市场与美股交易时段", "设置默认展示分区与 23h 扩展时段策略", usPair));

        var usKlineBody = new StackPanel { Spacing = 8 };
        var usKRow = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 10, VerticalAlignment = VerticalAlignment.Center };
        var bTestUsK = new Button { Content = "测美股 K 线源", Classes = { "primary" }, VerticalAlignment = VerticalAlignment.Center };
        bTestUsK.Click += async (_, _) => await TestEndpointAsync("/api/test-kline-source", new { market = "tradfi", symbol = "NVDA" }, "美股 K 线源实测");
        usKRow.Children.Add(_tradfiKlineSrcCombo); usKRow.Children.Add(_klineFallbackChk); usKRow.Children.Add(bTestUsK);
        usKlineBody.Children.Add(UiFactory.SettingsCard("IconTrade", "美股主 K 线源与自动降级兜底", "主源受限或超频时自动无感切换至备用数据源", usKRow));
        usKlineBody.Children.Add(UiFactory.FieldGroup("自定义美股 K 线 URL 模板", _tradfiKlineUrlBox, 0));
        usKlineBody.Children.Add(TwoCol(UiFactory.FieldGroup("鉴权头 / 查询参数名", _tradfiKlineAuthBox, 0), UiFactory.FieldGroup("美股 K 线 API Key（留空保持）", _tradfiKlineKeyBox, 0)));
        var bClrUsK = new Button { Content = "清除美股 K 线密钥", Classes = { "ghost" }, HorizontalAlignment = HorizontalAlignment.Left };
        bClrUsK.Click += async (_, _) => await ClearSecretAsync("tradfi_kline_api_key", "美股 K 线密钥");
        usKlineBody.Children.Add(bClrUsK);
        paneTradfi.Children.Add(UiFactory.SettingsExpander("IconTrade", "美股自定义 K 线数据源与回退链", usKlineBody));
        _panes["tradfi-broker"] = paneTradfi;

        // ─── 2B. 加密市场交易平台设置 (crypto-exchange · 7 大交易所 Brand Logo 卡片网格 + 专属凭据配置) ──
        _cryptoVenueCombo = UiFactory.MakeCombo([("Binance 币安", "binance"), ("Bybit", "bybit"), ("OKX 欧易", "okx"), ("Bitget", "bitget"), ("Gate.io", "gateio"), ("KuCoin 库币", "kucoin"), ("Hyperliquid DEX", "hyperliquid")], 210, 0);
        _cryptoUniverseBox = UiFactory.MakeInput("BTCUSDT, ETHUSDT, SOLUSDT, BNBUSDT", mono: true);
        _cryptoBaseUrlBox = UiFactory.MakeInput("留空使用官方主网", mono: true);
        _binanceKeyBox = UiFactory.MakeInput("留空保持已存 Binance API Key", isPassword: true);
        _binanceSecBox = UiFactory.MakeInput("留空保持已存 Binance API Secret", isPassword: true);
        _bybitKeyBox = UiFactory.MakeInput("留空保持已存 Bybit API Key", isPassword: true);
        _bybitSecBox = UiFactory.MakeInput("留空保持已存 Bybit API Secret", isPassword: true);
        _okxKeyBox = UiFactory.MakeInput("留空保持已存 OKX API Key", isPassword: true);
        _okxSecBox = UiFactory.MakeInput("留空保持已存 OKX Secret", isPassword: true);
        _okxPassBox = UiFactory.MakeInput("留空保持已存 OKX Passphrase", isPassword: true);
        _bitgetKeyBox = UiFactory.MakeInput("留空保持已存 Bitget API Key", isPassword: true);
        _bitgetSecBox = UiFactory.MakeInput("留空保持已存 Bitget Secret", isPassword: true);
        _bitgetPassBox = UiFactory.MakeInput("留空保持已存 Bitget Passphrase", isPassword: true);
        _gateKeyBox = UiFactory.MakeInput("留空保持已存 Gate.io API Key (v4)", isPassword: true);
        _gateSecBox = UiFactory.MakeInput("留空保持已存 Gate.io API Secret (v4)", isPassword: true);
        _kucoinKeyBox = UiFactory.MakeInput("留空保持已存 KuCoin API Key", isPassword: true);
        _kucoinSecBox = UiFactory.MakeInput("留空保持已存 KuCoin Secret", isPassword: true);
        _kucoinPassBox = UiFactory.MakeInput("留空保持已存 KuCoin Passphrase", isPassword: true);
        _hlWalletBox = UiFactory.MakeInput("0x... 钱包地址（只读查账 · 可选）", mono: true);
        _hlPrivKeyBox = UiFactory.MakeInput("API Agent Private Key（实盘签名 · 可选）", isPassword: true);
        _cryptoKlineSrcCombo = UiFactory.MakeCombo([("自动优选 (Binance/Bybit/OKX)", "auto"), ("Binance Futures", "binance"), ("Bybit", "bybit"), ("OKX", "okx"), ("自定义 HTTP 模板", "custom")], 230, 0);
        _cryptoKlineUrlBox = UiFactory.MakeInput("https://api.example.com/klines?symbol={symbol}&interval={interval}&limit={limit}", mono: true);
        _cryptoKlineAuthBox = UiFactory.MakeInput("Authorization / X-API-Key", mono: true); _cryptoKlineAuthBox.Text = "Authorization";
        _cryptoKlineKeyBox = UiFactory.MakeInput("留空保持已存加密 K 线源 Key", isPassword: true);

        var paneCryptoEx = new StackPanel { Spacing = 10 };
        var crGrid = new Grid { ColumnDefinitions = new ColumnDefinitions("*,10,*,10,*"), RowSpacing = 10 };
        int crRows = (VenueBrandLogos.CryptoExchanges.Length + 2) / 3;
        for (int r = 0; r < crRows; r++) crGrid.RowDefinitions.Add(new RowDefinition(GridLength.Auto));
        for (int i = 0; i < VenueBrandLogos.CryptoExchanges.Length; i++)
        {
            var meta = VenueBrandLogos.CryptoExchanges[i];
            var card = BuildVenueSelectorCard(meta, _cryptoVenueBadges, () => SelectCryptoVenueCard(meta.Id));
            _cryptoVenueCards[meta.Id] = card;
            Grid.SetRow(card, i / 3);
            Grid.SetColumn(card, (i % 3) * 2);
            crGrid.Children.Add(card);
        }
        paneCryptoEx.Children.Add(crGrid);

        Control MakeCryptoDetail(int idx, params Control[] fields)
        {
            var m = VenueBrandLogos.CryptoExchanges[idx];
            var sp = new StackPanel { Spacing = 8 };
            sp.Children.Add(BuildVenueDetailHeader(m, "设为默认加密主平台", () => SetPrimaryCryptoVenue(m.Id), () => TestEndpointAsync("/api/test-venue", new { market = "crypto", venue = m.Id }, $"{m.NameCn} 连通测试")));
            foreach (var f in fields) sp.Children.Add(f);
            return WrapVenueDetailCard(sp);
        }

        _cryptoVenueDetailPanes["binance"] = MakeCryptoDetail(0, TwoCol(UiFactory.FieldGroup("Binance API Key", _binanceKeyBox, 0), UiFactory.FieldGroup("Binance API Secret", _binanceSecBox, 0)));
        _cryptoVenueDetailPanes["bybit"] = MakeCryptoDetail(1, TwoCol(UiFactory.FieldGroup("Bybit API Key", _bybitKeyBox, 0), UiFactory.FieldGroup("Bybit API Secret", _bybitSecBox, 0)));
        _cryptoVenueDetailPanes["okx"] = MakeCryptoDetail(2, TwoCol(UiFactory.FieldGroup("OKX API Key", _okxKeyBox, 0), UiFactory.FieldGroup("OKX API Secret", _okxSecBox, 0)), UiFactory.FieldGroup("OKX Passphrase", _okxPassBox, 0));
        _cryptoVenueDetailPanes["bitget"] = MakeCryptoDetail(3, TwoCol(UiFactory.FieldGroup("Bitget API Key", _bitgetKeyBox, 0), UiFactory.FieldGroup("Bitget API Secret", _bitgetSecBox, 0)), UiFactory.FieldGroup("Bitget Passphrase", _bitgetPassBox, 0));
        _cryptoVenueDetailPanes["gateio"] = MakeCryptoDetail(4, TwoCol(UiFactory.FieldGroup("Gate.io API Key (v4)", _gateKeyBox, 0), UiFactory.FieldGroup("Gate.io API Secret (v4)", _gateSecBox, 0)));
        _cryptoVenueDetailPanes["kucoin"] = MakeCryptoDetail(5, TwoCol(UiFactory.FieldGroup("KuCoin API Key", _kucoinKeyBox, 0), UiFactory.FieldGroup("KuCoin API Secret", _kucoinSecBox, 0)), UiFactory.FieldGroup("KuCoin Passphrase", _kucoinPassBox, 0));
        _cryptoVenueDetailPanes["hyperliquid"] = MakeCryptoDetail(6, TwoCol(UiFactory.FieldGroup("Hyperliquid Wallet Address (0x...)", _hlWalletBox, 0), UiFactory.FieldGroup("API Agent Private Key", _hlPrivKeyBox, 0)));

        var crDetailHost = new Grid();
        foreach (var p in _cryptoVenueDetailPanes.Values) crDetailHost.Children.Add(p);
        paneCryptoEx.Children.Add(crDetailHost);
        SelectCryptoVenueCard("binance");

        paneCryptoEx.Children.Add(UiFactory.SettingsExpander("IconSettings", "自定义加密标的池与交易所 Base URL",
            TwoCol(UiFactory.FieldGroup("默认加密观察池（逗号分隔）", _cryptoUniverseBox, 0), UiFactory.FieldGroup("自定义交易所 Base URL（留空主网）", _cryptoBaseUrlBox, 0))));

        var crKlineBody = new StackPanel { Spacing = 8 };
        var crKRow = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8, VerticalAlignment = VerticalAlignment.Center };
        var bTestCrK = new Button { Content = "测加密 K 线源", Classes = { "primary" }, VerticalAlignment = VerticalAlignment.Center };
        bTestCrK.Click += async (_, _) => await TestEndpointAsync("/api/test-kline-source", new { market = "crypto", symbol = "BTCUSDT" }, "加密 K 线源实测");
        crKRow.Children.Add(_cryptoKlineSrcCombo); crKRow.Children.Add(bTestCrK);
        crKlineBody.Children.Add(UiFactory.SettingsCard("IconTrade", "加密主 K 线数据源", "可切换主交易所或配置私有加速代理", crKRow));
        crKlineBody.Children.Add(UiFactory.FieldGroup("自定义加密 K 线 URL 模板", _cryptoKlineUrlBox, 0));
        crKlineBody.Children.Add(TwoCol(UiFactory.FieldGroup("鉴权头 / 参数名", _cryptoKlineAuthBox, 0), UiFactory.FieldGroup("加密 K 线 API Key（留空保持）", _cryptoKlineKeyBox, 0)));
        var bClrCrK = new Button { Content = "清除加密 K 线密钥", Classes = { "ghost" }, HorizontalAlignment = HorizontalAlignment.Left };
        bClrCrK.Click += async (_, _) => await ClearSecretAsync("crypto_kline_api_key", "加密 K 线密钥");
        crKlineBody.Children.Add(bClrCrK);
        paneCryptoEx.Children.Add(UiFactory.SettingsExpander("IconTrade", "加密自定义 K 线数据源", crKlineBody));
        _panes["crypto-exchange"] = paneCryptoEx;

        // ─── 3. LLM 模型网关 (llm · 完整 8 大服务商联动 + 独立密钥名 + 实时表单实测) ─
        _llmEnabledChk = UiFactory.MakeToggle("已启用", "已停用", true);
        _llmProvCombo = UiFactory.MakeCombo([
            ("Ollama（本地免费）", "ollama"),
            ("DeepSeek 深度求索", "deepseek"),
            ("OpenAI", "openai"),
            ("Google Gemini", "gemini"),
            ("OpenRouter 聚合网关", "openrouter"),
            ("通义千问 Qwen", "qwen"),
            ("硅基流动 SiliconFlow", "siliconflow"),
            ("自定义 OpenAI 兼容", "custom"),
        ], 210, 0);
        _llmModelBox = UiFactory.MakeInput("qwen3.5:9b", 200, mono: true); _llmModelBox.Text = "qwen3.5:9b";
        _llmUrlBox = UiFactory.MakeInput("留空自动使用该服务商官方默认端点", mono: true);
        _llmKeyBox = UiFactory.MakeInput("输入该服务商 API Key（留空保持已存）", isPassword: true);
        _llmBudgetBox = UiFactory.MakeInput("15", mono: true); _llmBudgetBox.Text = "15";
        _llmTempBox = UiFactory.MakeInput("0.1", mono: true); _llmTempBox.Text = "0.1";
        _llmTokensBox = UiFactory.MakeInput("1024", mono: true); _llmTokensBox.Text = "1024";
        _llmTimeoutBox = UiFactory.MakeInput("30", mono: true); _llmTimeoutBox.Text = "30";
        _llmRefreshMinBox = UiFactory.MakeInput("30", mono: true); _llmRefreshMinBox.Text = "30";
        _llmMaxAgeMinBox = UiFactory.MakeInput("60", mono: true); _llmMaxAgeMinBox.Text = "60";
        _llmLookbackBox = UiFactory.MakeInput("48", mono: true); _llmLookbackBox.Text = "48";
        _llmJsonStrictChk = UiFactory.MakeToggle("开启", "关闭", true);

        _llmProvCombo.SelectionChanged += (_, _) =>
        {
            if (_suppressAutoSave) return;
            ApplyLlmProviderDefaults(UiFactory.GetComboTag(_llmProvCombo, "ollama"), overwriteModel: true);
            ScheduleAutoSave();
        };

        var paneLlm = new StackPanel();
        var llmTopRight = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 10, VerticalAlignment = VerticalAlignment.Center };
        var bTestLlm = new Button { Content = "测试大模型连通", Classes = { "primary" } };
        bTestLlm.Click += async (_, _) => await TestLlmWithCurrentFormAsync();
        llmTopRight.Children.Add(_llmEnabledChk); llmTopRight.Children.Add(bTestLlm);
        paneLlm.Children.Add(UiFactory.SettingsCard("IconBrain", "LLM 大模型推理网关总开关", "用于研究台因子挖掘、策略审稿官与新闻催化复核（严禁替代数学下单）", llmTopRight));

        var llmPair = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8, VerticalAlignment = VerticalAlignment.Center };
        llmPair.Children.Add(_llmProvCombo); llmPair.Children.Add(_llmModelBox);
        paneLlm.Children.Add(UiFactory.SettingsCard("IconBrain", "推理服务商与模型名称", "切换服务商自动联动推荐模型、官方端点与对应独立加密密钥位", llmPair));

        var llmBody = new StackPanel { Spacing = 10 };
        var keyMetaRow = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 10, VerticalAlignment = VerticalAlignment.Center };
        keyMetaRow.Children.Add(_llmKeyStateTxt);
        var bClrLlmKey = new Button { Content = "清除当前服务商密钥", Classes = { "ghost" }, Padding = new Thickness(9, 3), FontSize = 11 };
        bClrLlmKey.Click += async (_, _) =>
        {
            string sk = GetLlmSecretKeyForProvider(UiFactory.GetComboTag(_llmProvCombo, "ollama"));
            if (string.IsNullOrEmpty(sk)) { _host.Notify("Ollama 本地模型无需密钥"); return; }
            await ClearSecretAsync(sk, $"LLM 密钥 ({sk})");
            _savedSecretsPresence[sk] = false;
            ApplyLlmProviderDefaults(UiFactory.GetComboTag(_llmProvCombo, "ollama"), overwriteModel: false);
        };
        keyMetaRow.Children.Add(bClrLlmKey);
        llmBody.Children.Add(_llmModelChipsWrap);
        llmBody.Children.Add(TwoCol(UiFactory.FieldGroup("自定义 Base URL（留空自动路由官方端点）", _llmUrlBox, 0), UiFactory.FieldGroup("当前服务商 API Key（按平台独立加密保存）", _llmKeyBox, 0)));
        llmBody.Children.Add(keyMetaRow);
        llmBody.Children.Add(FourCol(
            UiFactory.FieldGroup("月度预算上限 ($)", _llmBudgetBox, 0),
            UiFactory.FieldGroup("采样温度 Temp", _llmTempBox, 0),
            UiFactory.FieldGroup("最大输出 Tokens", _llmTokensBox, 0),
            UiFactory.FieldGroup("请求超时 (秒)", _llmTimeoutBox, 0)));
        llmBody.Children.Add(FourCol(
            UiFactory.FieldGroup("催化刷新间隔 (分)", _llmRefreshMinBox, 0),
            UiFactory.FieldGroup("缓存最大时效 (分)", _llmMaxAgeMinBox, 0),
            UiFactory.FieldGroup("新闻回看小时数", _llmLookbackBox, 0),
            UiFactory.SettingsCard("IconCode", "JSON 容错回退", "严格结构化解析", _llmJsonStrictChk)));
        paneLlm.Children.Add(UiFactory.SettingsExpander("IconSettings", "快捷模型预设、独立端点密钥与全部推理超参", llmBody, isExpanded: true));
        RebuildLlmModelChips("ollama");
        _panes["llm"] = paneLlm;

        // ─── 4. 策略与进化 (strategy · 1:1 对齐并超越 Web 看板：冻结守护 + 3 预设卡 + 基准/槽位 + 自定义 .py 工作台 + 策略库) ──
        _usStrategyCombo = UiFactory.MakeCombo([
            ("全天候 HRP 双动量 (锁定基准)", "allweather_hrp_dual_mom"),
            ("美股纯数学 CTA", "pure_math_cta"),
            ("机构宽基 50 股", "broad_quant_50"),
            ("多因子截面轮动", "cross_sectional"),
            ("质量动量融合", "quality_momentum"),
        ], 224, 0);
        _cryptoStrategyCombo = UiFactory.MakeCombo([("Alpha-X 资金费率动量", "meta_carry_4h"), ("加密纯数学 CTA", "pure_math_cta")], 196, 0);
        _benchCombo = UiFactory.MakeCombo([("标普 500 (SPY)", "SPY"), ("纳指 100 (QQQ)", "QQQ"), ("比特币 (BTCUSDT)", "BTCUSDT")], 170, 0);
        _autoEvoChk = UiFactory.MakeToggle("已开启", "手动模式", true);
        _autoIncubChk = UiFactory.MakeToggle("自动孵化", "关闭", true);
        _autoShadowChk = UiFactory.MakeToggle("自动影子盘", "关闭", true);
        _dynPoolChk = UiFactory.MakeToggle("开启", "关闭", true);
        _unlockAllStratChk = UiFactory.MakeToggle("全部解锁", "标准", true);
        _customPoolBox = UiFactory.MakeInput("如：NVDA, MU, AVGO, TSM, PLTR, META, AMZN", mono: true);
        _ctaLookbackBox = UiFactory.MakeInput("20", mono: true); _ctaLookbackBox.Text = "20";
        _ctaTargetVolBox = UiFactory.MakeInput("15", mono: true); _ctaTargetVolBox.Text = "15";
        _ctaRebalBarsBox = UiFactory.MakeInput("8", mono: true); _ctaRebalBarsBox.Text = "8";
        _ctaTurnBufBox = UiFactory.MakeInput("0.30", mono: true); _ctaTurnBufBox.Text = "0.30";
        _ctaCorrDampBox = UiFactory.MakeInput("0.65", mono: true); _ctaCorrDampBox.Text = "0.65";
        _customPyNameBox = UiFactory.MakeInput("my_alpha_strategy.py", mono: true); _customPyNameBox.Text = "my_alpha_strategy.py";
        _customPyCodeBox = new TextBox { AcceptsReturn = true, Height = 170, FontSize = 11.5, VerticalContentAlignment = VerticalAlignment.Top, Watermark = "点击「载入官方模板」或直接粘贴自定义 .py 策略源码，提交后自动经过 6 关 AST 安全沙箱审计…" };
        _customPyCodeBox.Bind(TextBox.FontFamilyProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("FontMono"));

        _autoEvoChk.IsCheckedChanged += async (_, _) => await SaveDispatcherConfigAsync();
        _autoIncubChk.IsCheckedChanged += async (_, _) => await SaveDispatcherConfigAsync();
        _autoShadowChk.IsCheckedChanged += async (_, _) => await SaveDispatcherConfigAsync();

        var paneStrat = new StackPanel { Spacing = 10 };
        _freezeBanner = new Border
        {
            CornerRadius = new CornerRadius(10),
            BorderThickness = new Thickness(1),
            BorderBrush = new SolidColorBrush(Color.Parse("#66F59E0B")),
            Background = new SolidColorBrush(Color.Parse("#1AF59E0B")),
            Padding = new Thickness(13, 9),
            IsVisible = false,
            Child = _freezeBannerTxt,
        };
        paneStrat.Children.Add(_freezeBanner);

        // 3 套 CTA 策略风格快捷预设卡
        var ctaPresetGrid = new Grid { ColumnDefinitions = new ColumnDefinitions("*,10,*,10,*") };
        var ctaPresets = new[]
        {
            ("保守防御", "低回撤 · 慢换手", "#10B981", "30", "10", "12", "0.40", "0.75"),
            ("均衡全天候", "股债商品动态均衡（推荐）", "#3B82F6", "20", "15", "8", "0.30", "0.65"),
            ("积极动量", "高灵敏度趋势捕捉", "#F59E0B", "12", "22", "5", "0.20", "0.50"),
        };
        for (int i = 0; i < ctaPresets.Length; i++)
        {
            var pr = ctaPresets[i];
            var cSp = new StackPanel { Spacing = 4 };
            var h = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
            h.Children.Add(new TextBlock { Text = pr.Item1, FontSize = 13, FontWeight = FontWeight.SemiBold, VerticalAlignment = VerticalAlignment.Center });
            var bg = UiFactory.Badge($"波动 {pr.Item5}%", out _, pr.Item3, $"#22{pr.Item3.TrimStart('#')}");
            Grid.SetColumn(bg, 1); h.Children.Add(bg);
            cSp.Children.Add(h);
            cSp.Children.Add(new TextBlock { Text = pr.Item2, FontSize = 11, Classes = { "muted" } });
            cSp.Children.Add(new TextBlock { Text = $"回看 {pr.Item4}d · 再平衡 {pr.Item6} 根 · 阻尼 {pr.Item8}", FontSize = 10.5, Classes = { "caption", "mono" } });
            var pCard = new Border { CornerRadius = new CornerRadius(10), BorderThickness = new Thickness(1), Padding = new Thickness(12, 10), Cursor = new Cursor(StandardCursorType.Hand), Child = cSp };
            pCard.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceCardBrush"));
            pCard.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));
            pCard.PointerPressed += (_, _) =>
            {
                _ctaLookbackBox.Text = pr.Item4;
                _ctaTargetVolBox.Text = pr.Item5;
                _ctaRebalBarsBox.Text = pr.Item6;
                _ctaTurnBufBox.Text = pr.Item7;
                _ctaCorrDampBox.Text = pr.Item8;
                ScheduleAutoSave();
                _host.Toast($"已应用「{pr.Item1}」CTA 参数预设并保存", "ok");
            };
            Grid.SetColumn(pCard, i * 2);
            ctaPresetGrid.Children.Add(pCard);
        }
        paneStrat.Children.Add(ctaPresetGrid);

        var sPair = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8, VerticalAlignment = VerticalAlignment.Center };
        sPair.Children.Add(_usStrategyCombo); sPair.Children.Add(_cryptoStrategyCombo);
        paneStrat.Children.Add(UiFactory.SettingsCard("IconSpark", "美股与加密主执行策略", "分别指定传统美股与加密合约的默认策略引擎（左轨冻结期自动保护基准策略）", sPair));

        var ctaBody = new StackPanel { Spacing = 8 };
        ctaBody.Children.Add(FourCol(
            UiFactory.FieldGroup("CTA 回看天数 (5~252)", _ctaLookbackBox, 0),
            UiFactory.FieldGroup("目标年化波动 (%)", _ctaTargetVolBox, 0),
            UiFactory.FieldGroup("再平衡周期 (根)", _ctaRebalBarsBox, 0),
            UiFactory.FieldGroup("换手死区缓冲", _ctaTurnBufBox, 0)));
        ctaBody.Children.Add(TwoCol(
            UiFactory.FieldGroup("组合相关性去拥挤阻尼 (0~1)", _ctaCorrDampBox, 0),
            UiFactory.SettingsCard("IconMarket", "业绩大盘基准", "收益与超额对比基线", _benchCombo)));
        var slotRow = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 6, VerticalAlignment = VerticalAlignment.Center };
        slotRow.Children.Add(new TextBlock { Text = "并发槽位快捷档：", FontSize = 11.5, Classes = { "muted" }, VerticalAlignment = VerticalAlignment.Center });
        foreach (var (slots, pct) in new[] { (3, "0.58"), (10, "0.20"), (20, "0.12"), (50, "0.06"), (100, "0.03") })
        {
            int cs = slots; string cp = pct;
            var sb = new Button { Content = $"{cs} 槽", Classes = { "ghost" }, Padding = new Thickness(9, 3), FontSize = 11 };
            sb.Click += async (_, _) =>
            {
                if (_riskMaxPosBox != null) _riskMaxPosBox.Text = cs.ToString();
                if (_riskMaxPosPctBox != null) _riskMaxPosPctBox.Text = cp;
                await SaveScopedPatchAsync(new Dictionary<string, object?>
                {
                    ["risk_overrides"] = new Dictionary<string, object?> { ["max_positions"] = cs, ["max_position_pct"] = double.Parse(cp, System.Globalization.CultureInfo.InvariantCulture) },
                }, null, $"已切换为 {cs} 并发槽位（单票上限 {double.Parse(cp, System.Globalization.CultureInfo.InvariantCulture) * 100:0}%）");
            };
            slotRow.Children.Add(sb);
        }
        ctaBody.Children.Add(slotRow);
        paneStrat.Children.Add(UiFactory.SettingsExpander("IconSpark", "CTA 组合核心参数、大盘基准与并发槽位", ctaBody, isExpanded: true));

        var evoRight = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 10, VerticalAlignment = VerticalAlignment.Center };
        evoRight.Children.Add(_autoEvoChk); evoRight.Children.Add(_autoIncubChk); evoRight.Children.Add(_autoShadowChk);
        var bGoDisp = new Button { Content = "前往 AI 调度台 →", Classes = { "ghost" }, Padding = new Thickness(10, 4), FontSize = 11.5 };
        bGoDisp.Click += (_, _) => _host.Navigate("research");
        evoRight.Children.Add(bGoDisp);
        paneStrat.Children.Add(UiFactory.SettingsCard("IconResearch", "Research OS 自动策略进化、孵化与影子盘", "达标候选自动进入模拟影子盘验真，绝不未经审批接入实盘", evoRight));

        var poolBody = new StackPanel { Spacing = 8 };
        poolBody.Children.Add(UiFactory.SettingsCard("IconSpark", "启用月度动态宽池选股", "自动从高流动性龙头池滚动更新研究样本", _dynPoolChk));
        poolBody.Children.Add(UiFactory.SettingsCard("IconKey", "解锁全部已注册策略库", "在研究台开放全部内置数学与自定义策略", _unlockAllStratChk));
        poolBody.Children.Add(UiFactory.FieldGroup("自定义美股标的池（逗号分隔，留空使用系统宽池）", _customPoolBox, 0));
        paneStrat.Children.Add(UiFactory.SettingsExpander("IconSettings", "动态宽池与自定义美股标的池", poolBody));

        // 自定义 / 第三方 .py 策略插件工作台（默认展开 · 支持浏览本地 .py 文件 + 6 关 AST 安全沙箱 + 已注册策略目录）
        var pyBody = new StackPanel { Spacing = 8 };
        var pyBar = new WrapPanel { Orientation = Orientation.Horizontal };
        _customPyNameBox.Width = 210;
        _customPyNameBox.Margin = new Thickness(0, 0, 8, 4);
        var bBrowsePy = new Button { Content = "浏览本地 .py 文件", Classes = { "primary" }, Margin = new Thickness(0, 0, 8, 4) };
        bBrowsePy.Click += async (_, _) => await BrowseLocalPyStrategyAsync();
        var bLoadTpl = new Button { Content = "载入官方模板", Classes = { "ghost" }, Margin = new Thickness(0, 0, 8, 4) };
        bLoadTpl.Click += async (_, _) => await LoadCustomStrategyTemplateAsync();
        var bUploadPy = new Button { Content = "AST 6 关沙箱校验并导入", Classes = { "success" }, Margin = new Thickness(0, 0, 8, 4) };
        bUploadPy.Click += async (_, _) => await UploadCustomStrategyAsync();
        var bReloadStrat = new Button { Content = "重扫策略目录", Classes = { "ghost" }, Margin = new Thickness(0, 0, 0, 4) };
        bReloadStrat.Click += async (_, _) => { await _host.Api.PostAsync("/api/strategies/custom/reload", new { }); await LoadStrategiesCatalogAsync(); _host.Toast("策略目录已重新扫描", "ok"); };
        pyBar.Children.Add(_customPyNameBox); pyBar.Children.Add(bBrowsePy); pyBar.Children.Add(bLoadTpl); pyBar.Children.Add(bUploadPy); pyBar.Children.Add(bReloadStrat);
        pyBody.Children.Add(pyBar);
        pyBody.Children.Add(_customPyCodeBox);
        pyBody.Children.Add(_customAstResultSp);
        pyBody.Children.Add(new TextBlock { Text = "已注册内置与自定义策略目录", FontSize = 12, FontWeight = FontWeight.SemiBold, Margin = new Thickness(0, 6, 0, 2) });
        pyBody.Children.Add(_strategyCatalogSp);
        paneStrat.Children.Add(UiFactory.SettingsExpander("IconCode", "自定义 / 第三方 .py 策略工作台（本地文件导入 · 6 关 AST 沙箱）与策略目录", pyBody, isExpanded: true));
        _panes["strategy"] = paneStrat;

        // ─── 5. 加密合约 (crypto-ops · 完整 11 项参数 · 去掉定宽让 4 列自适应撑满) ─
        _cryptoPaperCapBox = UiFactory.MakeInput("10000", 0, mono: true); _cryptoPaperCapBox.Text = "10000";
        _futuresLiveCapBox = UiFactory.MakeInput("100", 0, mono: true); _futuresLiveCapBox.Text = "100";
        _cryptoLevBox = UiFactory.MakeInput("3", 0, mono: true); _cryptoLevBox.Text = "3";
        _futuresRiskPctBox = UiFactory.MakeInput("1.5", 0, mono: true); _futuresRiskPctBox.Text = "1.5";
        _cryptoStopBox = UiFactory.MakeInput("4.5", 0, mono: true); _cryptoStopBox.Text = "4.5";
        _cryptoDailyDdBox = UiFactory.MakeInput("5.0", 0, mono: true); _cryptoDailyDdBox.Text = "5.0";
        _cryptoBeRBox = UiFactory.MakeInput("1.2", 0, mono: true); _cryptoBeRBox.Text = "1.2";
        _cryptoTrailAtrBox = UiFactory.MakeInput("2.2", 0, mono: true); _cryptoTrailAtrBox.Text = "2.2";
        _cryptoMakerOnlyChk = UiFactory.MakeToggle("Maker 优先", "混合", true);
        _cryptoWsFastChk = UiFactory.MakeToggle("WS 极速", "轮询", true);
        _cryptoMarginCombo = UiFactory.MakeCombo([("逐仓隔离 (Isolated·推荐)", "isolated"), ("全仓 (Cross)", "cross")], 210, 0);

        var paneCrOps = new StackPanel { Spacing = 10 };
        paneCrOps.Children.Add(UiFactory.SettingsCard("IconShield", "保证金隔离模式", "推荐逐仓隔离（Isolated），单币种极端插针只亏该仓保证金，防止连环穿仓", _cryptoMarginCombo));

        _cryptoLevBox.LostFocus += async (_, _) =>
        {
            if (_suppressAutoSave) return;
            if (int.TryParse((_cryptoLevBox.Text ?? "").Trim(), out int lv) && lv >= 5)
            {
                bool ok = await PrismDialog.ShowConfirmAsync(
                    $"高杠杆风险警告 ({lv}x 逐仓)",
                    $"将最大允许杠杆设为 {lv}x 后，仅需约 ±{100.0 / lv:F1}% 的反向波动就可能触发强平！\n机构风控建议保持 ≤ 3x。确认保留 {lv}x 吗？",
                    lv >= 10 ? PrismDialogTone.Danger : PrismDialogTone.Warning,
                    $"确认保留 {lv}x",
                    "恢复安全 3x");
                if (!ok) _cryptoLevBox.Text = "3";
            }
        };

        var crCapBody = new StackPanel { Spacing = 10 };
        crCapBody.Children.Add(FourCol(
            UiFactory.ParamTile("模拟盘资金上限", "USD ($)", "纸面仿真账户的最大虚拟本金基数", _cryptoPaperCapBox),
            UiFactory.ParamTile("实盘资金硬顶", "USD ($)", "真实合约单账户允许动用的绝对资金上限", _futuresLiveCapBox),
            UiFactory.ParamTile("最大允许杠杆", "1~30x", "超过 5x 属高危强平区，实盘推荐 ≤ 3x", _cryptoLevBox),
            UiFactory.ParamTile("单笔最大风险", "% NAV", "单笔交易触发止损时允许亏损的净值比例", _futuresRiskPctBox)));
        crCapBody.Children.Add(FourCol(
            UiFactory.ParamTile("单笔硬止损", "% 价差", "开仓即挂交易所条件硬止损防插针", _cryptoStopBox),
            UiFactory.ParamTile("单日最大回撤", "% 日亏", "当日亏损触及红线自动熔断停止新开仓", _cryptoDailyDdBox),
            UiFactory.ParamTile("保本止损触发", "R 倍数", "浮盈达到 N 倍初始风险后自动上移至成本价", _cryptoBeRBox),
            UiFactory.ParamTile("移动止盈回撤", "× ATR", "盈利趋势中按波动率倍数动态追踪锁盈", _cryptoTrailAtrBox)));
        paneCrOps.Children.Add(UiFactory.SettingsExpander("IconCrypto", "资金上限、逐仓杠杆、保本止损与 ATR 追踪止盈", crCapBody, isExpanded: true));
        paneCrOps.Children.Add(UiFactory.SettingsCard("IconTrade", "Maker Post-Only 优先挂单", "降低合约双边手续费磨损（Maker 0.02% vs Taker 0.05%）", _cryptoMakerOnlyChk));
        paneCrOps.Children.Add(UiFactory.SettingsCard("IconSpark", "启用 100ms WebSocket 极速盯市", "实时监听深度与标记价变化触发保本/止损", _cryptoWsFastChk));
        _panes["crypto-ops"] = paneCrOps;

        // ─── 6. 预测市场 (prediction · 完整 10 项 + 币安预测探测 · 去掉定宽撑满 4 列) ─
        _predProvCombo = UiFactory.MakeCombo([("Polymarket CLOB", "polymarket"), ("Binance 预测轨道", "binance_prediction")], 210, 0);
        _predCapBox = UiFactory.MakeInput("500", 0, mono: true); _predCapBox.Text = "500";
        _predKellyBox = UiFactory.MakeInput("0.25", 0, mono: true); _predKellyBox.Text = "0.25";
        _predMinEdgeBox = UiFactory.MakeInput("4.0", 0, mono: true); _predMinEdgeBox.Text = "4.0";
        _predDailyLossCapBox = UiFactory.MakeInput("50", 0, mono: true); _predDailyLossCapBox.Text = "50";
        _predEarlyTpBox = UiFactory.MakeInput("0.88", 0, mono: true); _predEarlyTpBox.Text = "0.88";
        _predRfRateBox = UiFactory.MakeInput("4.5", 0, mono: true); _predRfRateBox.Text = "4.5";
        _predAutoChk = UiFactory.MakeToggle("开启", "关闭", false);
        _predReqClobChk = UiFactory.MakeToggle("强制校验", "关闭", true);
        _predAllowMidSlChk = UiFactory.MakeToggle("允许", "仅到期", true);
        _predShortShadowChk = UiFactory.MakeToggle("开启", "关闭", false);
        _polyKeyBox = UiFactory.MakeInput("0x...（Polymarket 私钥，留空保持已存）", isPassword: true);
        _polyFunderBox = UiFactory.MakeInput("0x...（EOA 直连可留空）", mono: true);

        var panePred = new StackPanel { Spacing = 10 };
        var predCardGrid = new Grid { ColumnDefinitions = new ColumnDefinitions("*,10,*") };
        for (int i = 0; i < VenueBrandLogos.PredictionVenues.Length; i++)
        {
            var pm = VenueBrandLogos.PredictionVenues[i];
            var pCard = BuildVenueSelectorCard(pm, _predVenueBadges, () => SelectPredVenueCard(pm.Id));
            _predVenueCards[pm.Id] = pCard;
            Grid.SetColumn(pCard, i * 2);
            predCardGrid.Children.Add(pCard);
        }
        panePred.Children.Add(predCardGrid);

        var polyDetail = new StackPanel { Spacing = 8 };
        polyDetail.Children.Add(BuildVenueDetailHeader(VenueBrandLogos.PredictionVenues[0], "设为默认预测实盘轨道", () => SetPrimaryPredVenue("polymarket"), null));
        polyDetail.Children.Add(TwoCol(UiFactory.FieldGroup("Polymarket Private Key（EIP-712）", _polyKeyBox, 0), UiFactory.FieldGroup("Funder Proxy Address（可选）", _polyFunderBox, 0)));
        var bClrPoly = new Button { Content = "清除已存 Polymarket 私钥", Classes = { "ghost" }, HorizontalAlignment = HorizontalAlignment.Left };
        bClrPoly.Click += async (_, _) => await ClearSecretAsync("polymarket_private_key", "Polymarket 私钥");
        polyDetail.Children.Add(bClrPoly);
        _predVenueDetailPanes["polymarket"] = WrapVenueDetailCard(polyDetail);

        var bnPredDetail = new StackPanel { Spacing = 8 };
        bnPredDetail.Children.Add(BuildVenueDetailHeader(VenueBrandLogos.PredictionVenues[1], "设为默认预测实盘轨道", () => SetPrimaryPredVenue("binance_prediction"), () => ProbeBinancePredAsync()));
        bnPredDetail.Children.Add(_predBnProbeTxt);
        _predVenueDetailPanes["binance_prediction"] = WrapVenueDetailCard(bnPredDetail);

        var predDetailHost = new Grid();
        foreach (var pd in _predVenueDetailPanes.Values) predDetailHost.Children.Add(pd);
        panePred.Children.Add(predDetailHost);
        SelectPredVenueCard("polymarket");

        panePred.Children.Add(UiFactory.SettingsCard("IconPrediction", "预测事件自动巡航", "仅扫描真实宏观/加密/政治事件，自动过滤纯短线涨跌噪音", _predAutoChk));
        var predParamsBody = new StackPanel { Spacing = 10 };
        var predGrid1 = new Grid { ColumnDefinitions = new ColumnDefinitions("*,10,*,10,*") };
        var pTile1 = UiFactory.ParamTile("预测资金上限", "USD ($)", "预测市场独立分配的总本金预算上限", _predCapBox);
        var pTile2 = UiFactory.ParamTile("凯利仓位系数", "0.1~0.5", "相对满凯利的折扣比例，推荐 0.25 控波动", _predKellyBox);
        var pTile3 = UiFactory.ParamTile("最小概率优势", "Edge %", "模型校准概率扣除滑点后的最低出手门槛", _predMinEdgeBox);
        Grid.SetColumn(pTile1, 0); Grid.SetColumn(pTile2, 2); Grid.SetColumn(pTile3, 4);
        predGrid1.Children.Add(pTile1); predGrid1.Children.Add(pTile2); predGrid1.Children.Add(pTile3);

        var predGrid2 = new Grid { ColumnDefinitions = new ColumnDefinitions("*,10,*,10,*") };
        var pTile4 = UiFactory.ParamTile("单日亏损熔断", "% / 日", "单日回撤触发红线后自动冻结当日新下注", _predDailyLossCapBox);
        var pTile5 = UiFactory.ParamTile("提前止盈概率", "0.55~0.99", "持仓事件隐含胜率涨至该值时提前落袋", _predEarlyTpBox);
        var pTile6 = UiFactory.ParamTile("无风险年化基准", "APR %", "用于折算长期锁仓事件的机会成本门槛", _predRfRateBox);
        Grid.SetColumn(pTile4, 0); Grid.SetColumn(pTile5, 2); Grid.SetColumn(pTile6, 4);
        predGrid2.Children.Add(pTile4); predGrid2.Children.Add(pTile5); predGrid2.Children.Add(pTile6);

        predParamsBody.Children.Add(predGrid1);
        predParamsBody.Children.Add(predGrid2);
        predParamsBody.Children.Add(UiFactory.SettingsCard("IconShield", "强制 CLOB 实时盘口深度校验", "仅对具备真实买卖盘深度的事件合约放行", _predReqClobChk));
        predParamsBody.Children.Add(UiFactory.SettingsCard("IconShield", "允许盘中动态止损退出", "事件概率大幅逆转时提前平仓止损", _predAllowMidSlChk));
        predParamsBody.Children.Add(UiFactory.SettingsCard("IconResearch", "启用做空影子盘对照跟踪", "同步记录反向概率套利影子账本", _predShortShadowChk));
        panePred.Children.Add(UiFactory.SettingsExpander("IconPrediction", "凯利仓位、止盈止损与盘口门禁全参数", predParamsBody, isExpanded: true));
        _panes["prediction"] = panePred;

        // ─── 7. 交易风控 (risk · 完整 18 项全参) ──────────────────────
        _riskCapitalBox = UiFactory.MakeInput("10000", mono: true); _riskCapitalBox.Text = "10000";
        _riskMaxPosBox = UiFactory.MakeInput("3", mono: true); _riskMaxPosBox.Text = "3";
        _riskMaxPosPctBox = UiFactory.MakeInput("0.58", mono: true); _riskMaxPosPctBox.Text = "0.58";
        _riskStopLossBox = UiFactory.MakeInput("0.085", mono: true); _riskStopLossBox.Text = "0.085";
        _riskDailyLossBox = UiFactory.MakeInput("0.08", mono: true); _riskDailyLossBox.Text = "0.08";
        _riskMaxOrdersDayBox = UiFactory.MakeInput("0", mono: true); _riskMaxOrdersDayBox.Text = "0";
        _riskLoopSecBox = UiFactory.MakeInput("60", mono: true); _riskLoopSecBox.Text = "60";
        _riskMaxSpreadBox = UiFactory.MakeInput("45", mono: true); _riskMaxSpreadBox.Text = "45";
        _riskLimitOffsetBox = UiFactory.MakeInput("5", mono: true); _riskLimitOffsetBox.Text = "5";
        _riskMaxLimitDevBox = UiFactory.MakeInput("0.50", mono: true); _riskMaxLimitDevBox.Text = "0.50";
        _riskMaxQuoteAgeBox = UiFactory.MakeInput("45", mono: true); _riskMaxQuoteAgeBox.Text = "45";
        _riskStaleCyclesBox = UiFactory.MakeInput("2", mono: true); _riskStaleCyclesBox.Text = "2";
        _riskPaperFeeBox = UiFactory.MakeInput("0", mono: true); _riskPaperFeeBox.Text = "0";
        _riskPaperSlipBox = UiFactory.MakeInput("0", mono: true); _riskPaperSlipBox.Text = "0";
        _riskTifCombo = UiFactory.MakeCombo([("DAY (当日有效)", "DAY"), ("GTC (撤单前有效)", "GTC"), ("IOC (立即成交否则取消)", "IOC")], 200, 0);
        _riskCancelCyclesBox = UiFactory.MakeInput("2", mono: true); _riskCancelCyclesBox.Text = "2";
        _riskExtSpreadBox = UiFactory.MakeInput("35", mono: true); _riskExtSpreadBox.Text = "35";
        _riskOvernightSpreadBox = UiFactory.MakeInput("50", mono: true); _riskOvernightSpreadBox.Text = "50";
        _riskExtPosScaleBox = UiFactory.MakeInput("0.75", mono: true); _riskExtPosScaleBox.Text = "0.75";
        _riskOvernightPosScaleBox = UiFactory.MakeInput("0.50", mono: true); _riskOvernightPosScaleBox.Text = "0.50";
        _riskExtLimitOffBox = UiFactory.MakeInput("2", mono: true); _riskExtLimitOffBox.Text = "2";
        _riskExtAuctionBufChk = UiFactory.MakeToggle("开启缓冲", "关闭", true);

        var paneRisk = new StackPanel { Spacing = 10 };
        var immGrid = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), ColumnSpacing = 12 };
        immGrid.Children.Add(new TextBlock
        {
            Text = "实盘硬门禁已底层锁死：试水上限 ≤$100 · 1.0× 零融资 · 仅整股 · 3 个月 (90/60 天) 模拟验收",
            FontSize = 11.5,
            Classes = { "muted" },
            VerticalAlignment = VerticalAlignment.Center,
            TextWrapping = TextWrapping.Wrap,
        });
        var immBadge = UiFactory.Badge("IMMUTABLE", out _, "#22C55E", "#2222C55E");
        Grid.SetColumn(immBadge, 1); immGrid.Children.Add(immBadge);
        paneRisk.Children.Add(new Border
        {
            CornerRadius = new CornerRadius(9),
            BorderThickness = new Thickness(1),
            BorderBrush = new SolidColorBrush(Color.Parse("#4422C55E")),
            Background = new SolidColorBrush(Color.Parse("#1422C55E")),
            Padding = new Thickness(13, 9),
            Child = immGrid,
        });

        var rCoreBody = new StackPanel { Spacing = 8 };
        rCoreBody.Children.Add(FourCol(
            UiFactory.FieldGroup("模拟盘初始资金 ($)", _riskCapitalBox, 0),
            UiFactory.FieldGroup("最大同时持仓数", _riskMaxPosBox, 0),
            UiFactory.FieldGroup("单股最大仓位比例", _riskMaxPosPctBox, 0),
            UiFactory.FieldGroup("单标的止损比例", _riskStopLossBox, 0)));
        rCoreBody.Children.Add(FourCol(
            UiFactory.FieldGroup("单日最大亏损熔断", _riskDailyLossBox, 0),
            UiFactory.FieldGroup("单日最大委托 (0不限)", _riskMaxOrdersDayBox, 0),
            UiFactory.FieldGroup("引擎循环间隔 (秒)", _riskLoopSecBox, 0),
            UiFactory.FieldGroup("最大允许点差 (bps)", _riskMaxSpreadBox, 0)));
        paneRisk.Children.Add(UiFactory.SettingsExpander("IconShield", "账户资金、持仓上限与熔断红线（8 项核心参数）", rCoreBody, isExpanded: true));

        var rMicroBody = new StackPanel { Spacing = 8 };
        rMicroBody.Children.Add(FourCol(
            UiFactory.FieldGroup("限价保护偏移 (bps)", _riskLimitOffsetBox, 0),
            UiFactory.FieldGroup("最大限价偏离 (%)", _riskMaxLimitDevBox, 0),
            UiFactory.FieldGroup("报价最大过期 (秒)", _riskMaxQuoteAgeBox, 0),
            UiFactory.FieldGroup("连续过期停机周期", _riskStaleCyclesBox, 0)));
        rMicroBody.Children.Add(FourCol(
            UiFactory.FieldGroup("委托有效期 (TIF)", _riskTifCombo, 0),
            UiFactory.FieldGroup("未成交撤单周期数", _riskCancelCyclesBox, 0),
            UiFactory.FieldGroup("模拟盘双边手续费 (bps)", _riskPaperFeeBox, 0),
            UiFactory.FieldGroup("模拟盘冲击滑点 (bps)", _riskPaperSlipBox, 0)));
        paneRisk.Children.Add(UiFactory.SettingsExpander("IconTrade", "微观限价保护、委托有效期、行情鲜度与模拟损耗（8 项）", rMicroBody, isExpanded: true));

        var rExtBody = new StackPanel { Spacing = 8 };
        rExtBody.Children.Add(FourCol(
            UiFactory.FieldGroup("盘前盘后点差上限 (bps)", _riskExtSpreadBox, 0),
            UiFactory.FieldGroup("夜盘点差上限 (bps)", _riskOvernightSpreadBox, 0),
            UiFactory.FieldGroup("盘前盘后仓位缩放", _riskExtPosScaleBox, 0),
            UiFactory.FieldGroup("夜盘仓位缩放", _riskOvernightPosScaleBox, 0)));
        rExtBody.Children.Add(TwoCol(
            UiFactory.FieldGroup("扩展时段限价偏移 (bps)", _riskExtLimitOffBox, 0),
            UiFactory.SettingsCard("IconTimer", "开收盘集合竞价防抖缓冲", "避开开盘前 2 分钟高滑点脉冲", _riskExtAuctionBufChk)));
        paneRisk.Children.Add(UiFactory.SettingsExpander("IconTimer", "美股盘前盘后 & 夜盘 23h 扩展时段专属风控（6 项）", rExtBody));
        _panes["risk"] = paneRisk;

        // ─── 8. 通知推送 (alerts) ─────────────────────────────────────
        _webhookEnabledChk = UiFactory.MakeToggle("开启", "关闭", false);
        _webhookUrlBox = UiFactory.MakeInput("https://open.feishu.cn/open-apis/bot/v2/hook/... 或 Discord/钉钉", mono: true);
        var alBtns = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8, VerticalAlignment = VerticalAlignment.Center };
        var bTestWh = new Button { Content = "发送测试推送", Classes = { "primary" } };
        bTestWh.Click += async (_, _) => await TestEndpointAsync("/api/test-webhook", new { url = (_webhookUrlBox.Text ?? "").Trim() }, "Webhook 通知测试");
        var bClrWh = new Button { Content = "清除地址", Classes = { "ghost" } };
        bClrWh.Click += async (_, _) => { _webhookUrlBox.Text = ""; await ClearSecretAsync("alert_webhook_url", "Webhook 地址"); };
        alBtns.Children.Add(bTestWh); alBtns.Children.Add(bClrWh);

        var paneAlerts = new StackPanel();
        paneAlerts.Children.Add(UiFactory.SettingsCard("IconBell", "启用实时风控与成交推送", "支持飞书 / 钉钉 / Discord / 企业微信机器人", _webhookEnabledChk));
        paneAlerts.Children.Add(UiFactory.SettingsCard("IconBell", "Webhook 连通性测试与清理", "立即发送一条测试消息或清除已保存的回调密钥", alBtns));
        paneAlerts.Children.Add(UiFactory.SettingsExpander("IconKey", "Webhook 回调地址配置", UiFactory.FieldGroup("Webhook URL", _webhookUrlBox, 0), isExpanded: true));
        _panes["alerts"] = paneAlerts;

        // ─── 9. 云端节点 (engine · 含 5 大市场延迟测速) ────────────────
        _cloudEnabledChk = UiFactory.MakeToggle("已启用", "仅本地", false);
        _cloudUrlBox = UiFactory.MakeInput("http://127.0.0.1:18770 或 https://tokyo-exec.ts.net", mono: true);
        _cloudTokenBox = UiFactory.MakeInput("输入 ≥16 位共享 HMAC-SHA256 密钥（留空保留）", isPassword: true);
        var bNetBench = new Button { Content = "实测 5 大市场延迟", Classes = { "primary" } };
        bNetBench.Click += async (_, _) => await RunNetBenchAsync();

        var paneEngine = new StackPanel();
        paneEngine.Children.Add(UiFactory.SettingsCard("IconCloud", "云端执行节点中继开关", "开启后将实盘签发指令转发至低延迟东京/新加坡节点", _cloudEnabledChk));
        paneEngine.Children.Add(UiFactory.SettingsCard("IconTimer", "5 大金融市场实测网络延迟", "一键并行探测 Binance / Bybit / OKX / Schwab / Polymarket 连通耗时", bNetBench));
        paneEngine.Children.Add(new Border { Classes = { "bento-pane" }, Padding = new Thickness(12, 9), Margin = new Thickness(0, 0, 0, 8), Child = _netBenchResultTxt });
        paneEngine.Children.Add(UiFactory.SettingsExpander("IconCloud", "远程云端执行节点地址与 HMAC-SHA256 密钥",
            TwoCol(UiFactory.FieldGroup("远程节点地址", _cloudUrlBox, 0), UiFactory.FieldGroup("HMAC-SHA256 共享密钥", _cloudTokenBox, 0)), isExpanded: true));
        _panes["engine"] = paneEngine;

        // ─── 10. 金库与密码 (security-vault · 含管理员账号保护 + 安全体检) ─
        _vaultPwBox = UiFactory.MakeInput("输入金库主密码", 180, isPassword: true);
        _vaultTotpBox = UiFactory.MakeInput("6位 TOTP", 104, mono: true);
        _adminAuthEnabledChk = UiFactory.MakeToggle("已保护", "免登录", true);
        _adminUserBox = UiFactory.MakeInput("admin", mono: true); _adminUserBox.Text = "admin";
        _adminDisplayBox = UiFactory.MakeInput("主理人 / Admin"); _adminDisplayBox.Text = "Admin";
        _adminCurPwBox = UiFactory.MakeInput("验证当前管理员密码", isPassword: true);
        _adminNewPwBox = UiFactory.MakeInput("新密码（至少 6 位，留空不改密）", isPassword: true);
        _adminNewPw2Box = UiFactory.MakeInput("再次确认新密码", isPassword: true);

        var paneVault = new StackPanel();
        var vBtns = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8, VerticalAlignment = VerticalAlignment.Center };
        var bVUnseal = new Button { Content = "解封金库", Classes = { "primary" } };
        bVUnseal.Click += async (_, _) => await VaultOpAsync("/api/security/unseal");
        var bVSeal = new Button { Content = "立即密封", Classes = { "danger" } };
        bVSeal.Click += async (_, _) => await VaultOpAsync("/api/security/seal");
        vBtns.Children.Add(_vaultPwBox); vBtns.Children.Add(_vaultTotpBox); vBtns.Children.Add(bVUnseal); vBtns.Children.Add(bVSeal);
        paneVault.Children.Add(UiFactory.SettingsCard("IconLock", "PrismVault 实盘密钥金库", "检测状态中…", vBtns, out _vaultInfoTxt));

        var admBody = new StackPanel { Spacing = 8 };
        admBody.Children.Add(UiFactory.SettingsCard("IconLock", "启用本地管理员密码登录保护", "保护实盘密钥与高敏配置访问", _adminAuthEnabledChk));
        admBody.Children.Add(TwoCol(UiFactory.FieldGroup("管理员用户名", _adminUserBox, 0), UiFactory.FieldGroup("显示昵称", _adminDisplayBox, 0)));
        admBody.Children.Add(TwoCol(UiFactory.FieldGroup("新管理员密码", _adminNewPwBox, 0), UiFactory.FieldGroup("确认新密码", _adminNewPw2Box, 0)));
        admBody.Children.Add(UiFactory.FieldGroup("当前密码（改密或关闭保护时必填）", _adminCurPwBox, 0));
        var bChgPw = new Button { Content = "保存管理员账号与密码", Classes = { "primary" }, HorizontalAlignment = HorizontalAlignment.Left };
        bChgPw.Click += async (_, _) => await ChangeAdminPasswordAsync();
        admBody.Children.Add(bChgPw);
        paneVault.Children.Add(UiFactory.SettingsExpander("IconKey", "本地管理员登录账号与改密", admBody, isExpanded: true));

        var bSecAudit = new Button { Content = "执行一键安全审计", Classes = { "ghost" } };
        bSecAudit.Click += async (_, _) => await RunSecurityAuditAsync();
        paneVault.Children.Add(UiFactory.SettingsCard("IconShield", "防篡改审计链与系统安全体检", "核验审计哈希链完整性与密钥隔离状态", bSecAudit));
        paneVault.Children.Add(new Border { Classes = { "bento-pane" }, Padding = new Thickness(12, 9), Child = _secAuditTxt });
        _panes["security-vault"] = paneVault;

        // ─── 11. Agent 审批 (agent-hub · 1:1 对齐 Web 看板：4 KPI + 审批提案队列 + 13 端 MCP + 插件启停/脚手架 + 工具下拉试跑 + 算力压测 + 审计流) ─
        _agentConfirmChk = UiFactory.MakeToggle("强制确认", "自动", true);
        _ahAllowWriteChk = UiFactory.MakeToggle("Tier-1 模拟写", "Tier-0 仅只读", false);
        _ahClientCombo = UiFactory.MakeCombo([("Claude Desktop", "claude_desktop"), ("Cursor IDE", "cursor"), ("Windsurf", "windsurf"), ("Antigravity", "antigravity")], 220, 0);
        _ahConfigPreBox = new TextBox { IsReadOnly = true, AcceptsReturn = true, Height = 128, FontSize = 11.5, VerticalContentAlignment = VerticalAlignment.Top };
        _ahConfigPreBox.Bind(TextBox.FontFamilyProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("FontMono"));
        _ahScaffNameBox = UiFactory.MakeInput("插件标识符，如 my_alpha_factor", 0, mono: true);
        _ahScaffKindCombo = UiFactory.MakeCombo([("因子插件 (factor)", "factor"), ("策略插件 (strategy)", "strategy"), ("数据源 (data_source)", "data_source"), ("风控监控 (monitor)", "monitor")], 180, 0);
        _ahScaffDescBox = UiFactory.MakeInput("一句话说明该插件用途（可选）", 0);
        _ahToolCombo = UiFactory.MakeCombo([("get_market_overview", "get_market_overview")], 230, 0);
        _ahToolArgsBox = UiFactory.MakeInput("{}", 0, mono: true); _ahToolArgsBox.Text = "{}";
        _ahClientCombo.SelectionChanged += (_, _) => RenderAgentMcpPreview();
        _ahAllowWriteChk.IsCheckedChanged += (_, _) => RenderAgentMcpPreview();

        var paneAgent = new StackPanel { Spacing = 10 };
        var ahKpiGrid = new Grid { ColumnDefinitions = new ColumnDefinitions("*,8,*,8,*,8,*") };
        var ak1 = UiFactory.KpiGlassCard("已接入 Agent 客户端", _ahKpiAgents, new TextBlock { Text = "STDIO JSON-RPC 2.0", FontSize = 10.5, Classes = { "caption" } });
        var ak2 = UiFactory.KpiGlassCard("MCP 开放工具", _ahKpiTools, new TextBlock { Text = "Tier-0 / 1 / 2 分级", FontSize = 10.5, Classes = { "caption" } });
        var ak3 = UiFactory.KpiGlassCard("热插拔插件", _ahKpiPlugins, new TextBlock { Text = "workspace/plugins/", FontSize = 10.5, Classes = { "caption" } });
        var ak4 = UiFactory.KpiGlassCard("硬件算力守护", _ahKpiHw, new TextBlock { Text = "CPU / GPU 节流门禁", FontSize = 10.5, Classes = { "caption" } });
        Grid.SetColumn(ak1, 0); Grid.SetColumn(ak2, 2); Grid.SetColumn(ak3, 4); Grid.SetColumn(ak4, 6);
        ahKpiGrid.Children.Add(ak1); ahKpiGrid.Children.Add(ak2); ahKpiGrid.Children.Add(ak3); ahKpiGrid.Children.Add(ak4);
        paneAgent.Children.Add(ahKpiGrid);

        var gateRight = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8, VerticalAlignment = VerticalAlignment.Center };
        var bRefreshAh = new Button { Content = "刷新态势", Classes = { "ghost" }, Padding = new Thickness(10, 4) };
        bRefreshAh.Click += async (_, _) => await LoadAgentHubAsync();
        var bBenchHw = new Button { Content = "算力压测", Classes = { "ghost" }, Padding = new Thickness(10, 4) };
        bBenchHw.Click += async (_, _) => await RunComputeBenchmarkAsync();
        gateRight.Children.Add(_agentConfirmChk); gateRight.Children.Add(bBenchHw); gateRight.Children.Add(bRefreshAh);
        paneAgent.Children.Add(UiFactory.SettingsCard("IconBot", "Agent 写操作人工审批门禁", "任何 Agent 发起的实盘、改密或改风控提案均须经下方队列人工批准", gateRight));

        // 1) 本机 AI IDE / Agent 客户端生态卡片墙 + 待人工审批提案双栏
        var ahDetectedWrap = new WrapPanel { Orientation = Orientation.Horizontal, Margin = new Thickness(0, 2, 0, 2) };
        _ahClientHintTxt.FontSize = 11.5;

        var ahTopSplit = new Grid { ColumnDefinitions = new ColumnDefinitions("1.25*,10,0.75*") };
        var propWrap = new StackPanel { Spacing = 8 };
        propWrap.Children.Add(new TextBlock { Text = "待人工审批提案队列（Tier-1 / Tier-2 写操作 · 固定区滚动）", FontSize = 12.5, FontWeight = FontWeight.SemiBold });
        propWrap.Children.Add(new ScrollViewer { Height = 310, VerticalScrollBarVisibility = Avalonia.Controls.Primitives.ScrollBarVisibility.Auto, Padding = new Thickness(0, 0, 6, 0), Content = _ahProposalsSp });
        var propCard = new Border { Classes = { "card" }, Child = propWrap };

        var hwCardSp = new StackPanel { Spacing = 8 };
        hwCardSp.Children.Add(new TextBlock { Text = "本地算力路由 & 审计动态", FontSize = 12.5, FontWeight = FontWeight.SemiBold });
        hwCardSp.Children.Add(_ahHwDetailTxt);
        var auditSep = new Border { Height = 1, Margin = new Thickness(0, 2) };
        auditSep.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));
        hwCardSp.Children.Add(auditSep);
        hwCardSp.Children.Add(new ScrollViewer { Height = 256, VerticalScrollBarVisibility = Avalonia.Controls.Primitives.ScrollBarVisibility.Auto, Padding = new Thickness(0, 0, 4, 0), Content = _ahAuditSp });
        var hwCard = new Border { Classes = { "card" }, Child = hwCardSp };

        Grid.SetColumn(propCard, 0); Grid.SetColumn(hwCard, 2);
        ahTopSplit.Children.Add(propCard); ahTopSplit.Children.Add(hwCard);
        paneAgent.Children.Add(ahTopSplit);

        // 2) 13 大 AI IDE / Agent 客户端 MCP 一键配置与 SKILL.md 导出
        var mcpBody = new StackPanel { Spacing = 8 };
        var mcpTop = new WrapPanel { Orientation = Orientation.Horizontal };
        _ahClientCombo.Margin = new Thickness(0, 0, 8, 4);
        _ahAllowWriteChk.Margin = new Thickness(0, 0, 8, 4);
        var bCopyMcp = new Button { Content = "复制 JSON 配置", Classes = { "primary" }, Margin = new Thickness(0, 0, 6, 4) };
        bCopyMcp.Click += async (_, _) =>
        {
            var cb = TopLevel.GetTopLevel(this)?.Clipboard;
            if (cb != null) { await cb.SetTextAsync(_ahConfigPreBox.Text ?? ""); _host.Toast("已复制 MCP 配置 JSON", "ok"); }
        };
        var bExportOne = new Button { Content = "导出当前 SKILL.md", Classes = { "ghost" }, Margin = new Thickness(0, 0, 6, 4) };
        bExportOne.Click += async (_, _) => await ExportAgentSkillAsync(UiFactory.GetComboTag(_ahClientCombo, "claude_desktop"));
        var bExportAll = new Button { Content = "一键导出全端", Classes = { "ghost" }, Margin = new Thickness(0, 0, 0, 4) };
        bExportAll.Click += async (_, _) => await ExportAgentSkillAsync("all");
        mcpTop.Children.Add(_ahClientCombo); mcpTop.Children.Add(_ahAllowWriteChk); mcpTop.Children.Add(bCopyMcp); mcpTop.Children.Add(bExportOne); mcpTop.Children.Add(bExportAll);
        mcpBody.Children.Add(mcpTop);
        mcpBody.Children.Add(_ahClientHintTxt);
        mcpBody.Children.Add(_ahConfigPreBox);
        paneAgent.Children.Add(UiFactory.SettingsExpander("IconCode", "主流 AI IDE / Agent 客户端 MCP 一键接入与 SKILL.md 导出", mcpBody, isExpanded: true));

        // 3) 热插拔插件矩阵与脚手架
        var plugBody = new StackPanel { Spacing = 8 };
        var plugTop = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8, VerticalAlignment = VerticalAlignment.Center };
        var bRescanPlug = new Button { Content = "重扫插件目录", Classes = { "ghost" } };
        bRescanPlug.Click += async (_, _) => { await _host.Api.PostAsync("/api/harness/plugins/rescan", new { }); await LoadAgentHubAsync(); _host.Toast("热插拔插件目录已重新扫描", "ok"); };
        plugTop.Children.Add(new TextBlock { Text = "已安装热插拔插件（支持实时启停）", FontSize = 12, FontWeight = FontWeight.SemiBold, VerticalAlignment = VerticalAlignment.Center });
        plugTop.Children.Add(bRescanPlug);
        plugBody.Children.Add(plugTop);
        plugBody.Children.Add(_ahPluginsSp);
        var scaffRow = new Grid { ColumnDefinitions = new ColumnDefinitions("*,8,Auto,8,1.2*,8,Auto"), Margin = new Thickness(0, 4, 0, 0) };
        var gSn = UiFactory.FieldGroup("新插件标识符", _ahScaffNameBox, 0);
        var gSk = UiFactory.FieldGroup("插件类型", _ahScaffKindCombo, 0);
        var gSd = UiFactory.FieldGroup("功能简介", _ahScaffDescBox, 0);
        var bScaff = new Button { Content = "生成脚手架", Classes = { "primary" }, VerticalAlignment = VerticalAlignment.Bottom, Margin = new Thickness(0, 0, 0, 1) };
        bScaff.Click += async (_, _) => await ScaffoldPluginAsync();
        Grid.SetColumn(gSn, 0); Grid.SetColumn(gSk, 2); Grid.SetColumn(gSd, 4); Grid.SetColumn(bScaff, 6);
        scaffRow.Children.Add(gSn); scaffRow.Children.Add(gSk); scaffRow.Children.Add(gSd); scaffRow.Children.Add(bScaff);
        plugBody.Children.Add(scaffRow);
        paneAgent.Children.Add(UiFactory.SettingsExpander("IconSpark", "热插拔插件管理与新插件脚手架", plugBody));

        // 4) MCP 只读工具在线试跑台
        var toolBody = new StackPanel { Spacing = 8 };
        var toolBar = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,8,*,8,Auto") };
        var bRunTool = new Button { Content = "在线试跑", Classes = { "primary" }, VerticalAlignment = VerticalAlignment.Bottom };
        bRunTool.Click += async (_, _) => await RunAgentToolAsync();
        var gTn = UiFactory.FieldGroup("Tier-0 只读工具", _ahToolCombo, 0);
        var gTa = UiFactory.FieldGroup("JSON 参数", _ahToolArgsBox, 0);
        Grid.SetColumn(gTn, 0); Grid.SetColumn(gTa, 2); Grid.SetColumn(bRunTool, 4);
        toolBar.Children.Add(gTn); toolBar.Children.Add(gTa); toolBar.Children.Add(bRunTool);
        toolBody.Children.Add(toolBar);
        toolBody.Children.Add(new Border { Classes = { "card" }, Padding = new Thickness(10, 8), Child = new ScrollViewer { MaxHeight = 170, Content = _ahToolOutTxt } });
        paneAgent.Children.Add(UiFactory.SettingsExpander("IconCode", "MCP 工具在线试跑台", toolBody));
        RenderAgentMcpPreview();
        _panes["agent-hub"] = paneAgent;

        // ─── 12. 开发者 (developer · 1:1 对齐 Web 看板：69 项全参数分组控台 + 代理调试 + 环境透视 + REST 实时探针 + JSON 热应用) ──
        _dashPortBox = UiFactory.MakeInput("8770", 96, mono: true); _dashPortBox.Text = "8770";
        _proxyBox = UiFactory.MakeInput("http://127.0.0.1:7890（留空直连）", 260, mono: true);
        _apiTimeoutBox = UiFactory.MakeInput("15", 80, mono: true); _apiTimeoutBox.Text = "15";
        _apiRetriesBox = UiFactory.MakeInput("3", 80, mono: true); _apiRetriesBox.Text = "3";
        _cliLangCombo = UiFactory.MakeCombo([("简体中文 (zh-CN)", "zh-CN"), ("English (en-US)", "en-US")], 160, 0);
        _dryRunChk = UiFactory.MakeToggle("开启", "关闭", false);
        _debugTraceChk = UiFactory.MakeToggle("开启", "关闭", false);
        _devParamSearchBox = UiFactory.MakeInput("过滤参数名或说明关键词…", 220);
        _devParamSearchBox.TextChanged += (_, _) => RenderDevParamGroup();
        _devProbeOutBox = new TextBox { IsReadOnly = true, AcceptsReturn = true, Height = 170, FontSize = 11.5, VerticalContentAlignment = VerticalAlignment.Top, Text = "// 选择上方接口点击探测以查看实时返回 JSON" };
        _devProbeOutBox.Bind(TextBox.FontFamilyProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("FontMono"));
        _rawJsonBox = new TextBox { AcceptsReturn = true, Height = 240, FontSize = 11.5, VerticalContentAlignment = VerticalAlignment.Top };
        _rawJsonBox.Bind(TextBox.FontFamilyProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("FontMono"));

        var paneDev = new StackPanel { Spacing = 10 };

        // 1) 69 项全参数分组自由控制中心
        var paramCtrlBody = new StackPanel { Spacing = 8 };
        var pGrpRow = new WrapPanel { Orientation = Orientation.Horizontal };
        foreach (var (gk, gl) in new[]
        {
            ("strategy", "策略 (18)"),
            ("risk", "风控 (22)"),
            ("alpha_x", "Alpha-X (12)"),
            ("hardware", "硬件 (6)"),
            ("network", "网络 (6)"),
            ("llm", "大模型 (5)"),
        })
        {
            string capG = gk;
            var gb = new Button { Content = gl, Classes = { gk == _activeDevParamGroup ? "primary" : "ghost" }, Padding = new Thickness(10, 4), FontSize = 11.5, Margin = new Thickness(0, 0, 6, 4) };
            gb.Click += (_, _) => { _activeDevParamGroup = capG; RenderDevParamGroup(); };
            _devParamGrpBtns[gk] = gb;
            pGrpRow.Children.Add(gb);
        }
        var pActBar = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto,Auto,Auto"), ColumnSpacing = 8 };
        var bSaveGrp = new Button { Content = "保存当前分组参数", Classes = { "primary" }, Padding = new Thickness(11, 5) };
        bSaveGrp.Click += async (_, _) => await SaveActiveDevParamGroupAsync();
        var bResetGrp = new Button { Content = "恢复本组默认", Classes = { "ghost" }, Padding = new Thickness(10, 5) };
        bResetGrp.Click += async (_, _) => await ResetActiveDevParamGroupAsync();
        Grid.SetColumn(pGrpRow, 0); Grid.SetColumn(_devParamSearchBox, 1); Grid.SetColumn(bSaveGrp, 2); Grid.SetColumn(bResetGrp, 3);
        pActBar.Children.Add(pGrpRow); pActBar.Children.Add(_devParamSearchBox); pActBar.Children.Add(bSaveGrp); pActBar.Children.Add(bResetGrp);
        paramCtrlBody.Children.Add(pActBar);
        paramCtrlBody.Children.Add(new ScrollViewer { MaxHeight = 290, Content = _devParamListSp });
        paneDev.Children.Add(UiFactory.SettingsExpander("IconSettings", "全参数自由控制中心（69 项 · 6 大分组精准覆写与单组还原）", paramCtrlBody, isExpanded: true));

        // 2) 本地服务、代理与底层调试卡片（彻底修复此前 bottomMargin=88 畸形错位）
        var netDevBody = new StackPanel { Spacing = 8 };
        netDevBody.Children.Add(UiFactory.SettingsCard("IconServer", "本地看板监听端口", "默认 8770（重启托管后端后生效）", _dashPortBox));
        netDevBody.Children.Add(UiFactory.SettingsCard("IconCode", "HTTP / SOCKS5 网络代理", "用于境外券商与交易所行情连通（http_proxy_url）", _proxyBox));
        var netRetryRow = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 12, VerticalAlignment = VerticalAlignment.Center };
        netRetryRow.Children.Add(new TextBlock { Text = "超时(秒)", FontSize = 11.5, Classes = { "muted" }, VerticalAlignment = VerticalAlignment.Center });
        netRetryRow.Children.Add(_apiTimeoutBox);
        netRetryRow.Children.Add(new TextBlock { Text = "重试次数", FontSize = 11.5, Classes = { "muted" }, VerticalAlignment = VerticalAlignment.Center });
        netRetryRow.Children.Add(_apiRetriesBox);
        netDevBody.Children.Add(UiFactory.SettingsCard("IconTimer", "API 请求超时与重试策略", "控制上游行情与交易接口容错参数", netRetryRow));
        var dbgRow = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 12, VerticalAlignment = VerticalAlignment.Center };
        var bClrCache = new Button { Content = "清理本地缓存", Classes = { "ghost" }, Padding = new Thickness(10, 4) };
        bClrCache.Click += (_, _) => { DesktopCacheService.ClearAll(); _host.Toast("已清空本地桌面 L1/L2 渲染缓存", "ok"); };
        dbgRow.Children.Add(_cliLangCombo); dbgRow.Children.Add(_dryRunChk); dbgRow.Children.Add(_debugTraceChk); dbgRow.Children.Add(bClrCache);
        netDevBody.Children.Add(UiFactory.SettingsCard("IconCode", "CLI 语言、Dry-Run 演练与 Debug Trace", "排查行情解析与策略链路时按需开启，不发真实委托", dbgRow));
        paneDev.Children.Add(UiFactory.SettingsExpander("IconServer", "本地服务、网络代理与底层调试开关", netDevBody, isExpanded: true));

        // 3) 运行环境透视 + 本地 REST API 实时探针
        var probeBody = new StackPanel { Spacing = 8 };
        probeBody.Children.Add(new Border { Classes = { "card" }, Padding = new Thickness(12, 9), Child = _devEnvGridSp });
        var probeBtns = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 6, VerticalAlignment = VerticalAlignment.Center };
        foreach (var (epLbl, epPath) in new[]
        {
            ("探测 /api/status", "/api/status"),
            ("探测 /api/settings", "/api/settings"),
            ("探测 /api/curves", "/api/curves"),
            ("探测 /api/prediction/overview", "/api/prediction/overview"),
        })
        {
            string capP = epPath;
            var pb = new Button { Content = epLbl, Classes = { "ghost" }, Padding = new Thickness(10, 4), FontSize = 11.5 };
            pb.Click += async (_, _) => await RunDevApiProbeAsync(capP);
            probeBtns.Children.Add(pb);
        }
        var bCopyProbe = new Button { Content = "复制响应", Classes = { "ghost" }, Padding = new Thickness(9, 4), FontSize = 11.5 };
        bCopyProbe.Click += async (_, _) => { var cb = TopLevel.GetTopLevel(this)?.Clipboard; if (cb != null) { await cb.SetTextAsync(_devProbeOutBox.Text ?? ""); _host.Toast("已复制探针 JSON", "ok"); } };
        probeBtns.Children.Add(bCopyProbe);
        probeBody.Children.Add(probeBtns);
        probeBody.Children.Add(_devProbeMetaTxt);
        probeBody.Children.Add(_devProbeOutBox);
        paneDev.Children.Add(UiFactory.SettingsExpander("IconSpark", "运行环境透视与本地 REST API 实时探针", probeBody));

        // 4) 原始 user_config.json 高级编辑器
        var rawBody = new StackPanel { Spacing = 8 };
        rawBody.Children.Add(_rawJsonBox);
        var rawBtns = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8, VerticalAlignment = VerticalAlignment.Center };
        var bApplyJson = new Button { Content = "校验并热应用 JSON", Classes = { "primary" } };
        bApplyJson.Click += async (_, _) => await ApplyRawConfigJsonAsync();
        var bFmtJson = new Button { Content = "格式化", Classes = { "ghost" } };
        bFmtJson.Click += (_, _) =>
        {
            try { var el = JsonSerializer.Deserialize<JsonElement>(_rawJsonBox.Text ?? "{}"); _rawJsonBox.Text = JsonSerializer.Serialize(el, new JsonSerializerOptions { WriteIndented = true }); }
            catch (Exception ex) { _host.Notify($"JSON 格式有误：{ex.Message}", true); }
        };
        var bCopyJson = new Button { Content = "复制 JSON", Classes = { "ghost" } };
        bCopyJson.Click += async (_, _) => { var cb = TopLevel.GetTopLevel(this)?.Clipboard; if (cb != null) { await cb.SetTextAsync(_rawJsonBox.Text ?? ""); _host.Toast("已复制配置 JSON", "ok"); } };
        var bResetCfg = new Button { Content = "重置全部覆写配置", Classes = { "danger" } };
        bResetCfg.Click += async (_, _) => await ResetOverridesAsync();
        rawBtns.Children.Add(bApplyJson); rawBtns.Children.Add(bFmtJson); rawBtns.Children.Add(bCopyJson); rawBtns.Children.Add(bResetCfg);
        rawBody.Children.Add(rawBtns);
        paneDev.Children.Add(UiFactory.SettingsExpander("IconCode", "原始 user_config.json 高级编辑器", rawBody));
        _panes["developer"] = paneDev;

        // ─── 13. 使用手册 (manuals · 原生 MarkdownViewerControl 富文本阅读器 · 首屏默认「新手快速入门」) ──
        var manTabs = new WrapPanel { Orientation = Orientation.Horizontal, Margin = new Thickness(0, 0, 0, 4) };
        var manDefs = new[]
        {
            ("tutorial_md", "新手快速入门"),
            ("quant_guide_md", "量化科普指南"),
            ("user_manual_md", "工作台与操作手册"),
            ("live_manual_md", "实盘安全手册"),
            ("cli_commands", "CLI 命令速查"),
        };
        foreach (var (mk, mlbl) in manDefs)
        {
            var mb = new Button { Content = mlbl, Classes = { mk == _activeManualKey ? "primary" : "ghost" }, Padding = new Thickness(12, 5), Margin = new Thickness(0, 0, 6, 4) };
            string capK = mk;
            mb.Click += (_, _) => SelectManualDoc(capK);
            _manualTabBtns[mk] = mb;
            manTabs.Children.Add(mb);
        }
        _manualSearchBox = UiFactory.MakeInput("检索手册段落或 CLI 命令关键词…", 220);
        _manualSearchBox.TextChanged += (_, _) => ApplyManualFilter();
        var btnReopenOb = new Button { Content = "重开 5 步出厂引导", Classes = { "ghost" }, Padding = new Thickness(10, 5) };
        btnReopenOb.Click += (_, _) => _host.OpenOnboardingWizard(0);
        var btnReloadMan = new Button { Content = "刷新文档", Classes = { "ghost" }, Padding = new Thickness(10, 5) };
        btnReloadMan.Click += (_, _) => { _manualsLoaded = false; _ = LoadManualsAsync(); };
        var manToolRow = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto,Auto,Auto"), ColumnSpacing = 8, Margin = new Thickness(0, 0, 0, 10) };
        Grid.SetColumn(manTabs, 0); Grid.SetColumn(_manualSearchBox, 1); Grid.SetColumn(btnReopenOb, 2); Grid.SetColumn(btnReloadMan, 3);
        manToolRow.Children.Add(manTabs); manToolRow.Children.Add(_manualSearchBox); manToolRow.Children.Add(btnReopenOb); manToolRow.Children.Add(btnReloadMan);

        _markdownViewer = new MarkdownViewerControl(msg => _host.Toast(msg, "ok"));
        var manualsCard = new Border
        {
            Classes = { "bento-pane" },
            Padding = new Thickness(16, 12),
            VerticalAlignment = VerticalAlignment.Stretch,
            HorizontalAlignment = HorizontalAlignment.Stretch,
            Child = _markdownViewer,
        };

        // 使用独立自适应 Grid 撑满右栏全部可用高度（不再写死 Height=590 导致大屏底部空出一大片）
        _manualsPane = new Grid
        {
            RowDefinitions = new RowDefinitions("Auto,*"),
            Margin = new Thickness(22, 18, 22, 16),
            IsVisible = _currentKey == "manuals",
        };
        Grid.SetRow(manToolRow, 0);
        Grid.SetRow(manualsCard, 1);
        _manualsPane.Children.Add(manToolRow);
        _manualsPane.Children.Add(manualsCard);
        _panes["manuals"] = _manualsPane;

        // ─── 14. 关于与更新 (about · 1:1 复刻椒盐音乐 + GitHub 更新配置) ─
        _ghRepoBox = UiFactory.MakeInput("Alan-su712/PrismQuant", mono: true); _ghRepoBox.Text = "Alan-su712/PrismQuant";
        _ghBranchBox = UiFactory.MakeInput("master", mono: true); _ghBranchBox.Text = "master";
        _ghPollMinBox = UiFactory.MakeInput("30", mono: true); _ghPollMinBox.Text = "30";
        _ghTokenBox = UiFactory.MakeInput("粘贴 github_pat_...（留空保持已存 Token）", isPassword: true);
        _ghUpdEnabledChk = UiFactory.MakeToggle("自动检查", "手动", true);
        _ghUpdNotifyChk = UiFactory.MakeToggle("弹窗通知", "静默", true);
        (_panes["about"], _aboutVerTxt, _aboutBuildTxt, _updateStatusTxt) = BuildSaltAboutPane();

        // ─── 左侧搜索 + 15 分区导航栏（无竖条 + 全图标 120fps 微动效） ──
        _searchBox = UiFactory.MakeInput("搜索设置分区 / 关键词…");
        _searchBox.TextChanged += (_, _) => RebuildCategoryButtons(_searchBox.Text ?? "");
        RebuildCategoryButtons("");

        var leftGrid = new Grid { RowDefinitions = new RowDefinitions("Auto,Auto,*,Auto") };
        var leftTitle = new TextBlock { Text = "系统设置", FontSize = 17, FontWeight = FontWeight.SemiBold, Margin = new Thickness(8, 0, 6, 10) };
        _searchBox.Margin = new Thickness(2, 0, 2, 10);
        var catScroll = new ScrollViewer
        {
            Content = _catStack,
            VerticalScrollBarVisibility = Avalonia.Controls.Primitives.ScrollBarVisibility.Hidden,
            HorizontalScrollBarVisibility = Avalonia.Controls.Primitives.ScrollBarVisibility.Disabled,
        };
        var envFooter = new Border { Classes = { "card" }, Padding = new Thickness(10, 7), Margin = new Thickness(2, 10, 2, 4), Child = _envMetaTxt };
        Grid.SetRow(leftTitle, 0); Grid.SetRow(_searchBox, 1); Grid.SetRow(catScroll, 2); Grid.SetRow(envFooter, 3);
        leftGrid.Children.Add(leftTitle); leftGrid.Children.Add(_searchBox); leftGrid.Children.Add(catScroll); leftGrid.Children.Add(envFooter);

        var leftBar = new Border { BorderThickness = new Thickness(0, 0, 1, 0), Padding = new Thickness(10, 16, 10, 10), Child = leftGrid };
        leftBar.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceSubtleBrush"));
        leftBar.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));

        var rightStack = new StackPanel();
        foreach (var (k, p) in _panes)
        {
            if (k == "manuals") continue;
            p.IsVisible = k == _currentKey;
            rightStack.Children.Add(p);
        }
        _rightScroll = new ScrollViewer { Padding = new Thickness(22, 18, 22, 28), Content = rightStack };

        var rightHost = new Grid();
        rightHost.Children.Add(_rightScroll);
        rightHost.Children.Add(_manualsPane);

        var root = new Grid { ColumnDefinitions = new ColumnDefinitions("216,*") };
        Grid.SetColumn(leftBar, 0); Grid.SetColumn(rightHost, 1);
        root.Children.Add(leftBar); root.Children.Add(rightHost);
        Content = root;

        _autoSaveTimer.Tick += async (_, _) => { _autoSaveTimer.Stop(); await SaveAllAsync(); };
        WireAutoSaveHandlers();
        SelectSection("general", animateIcon: false);
        _suppressAutoSave = false;
    }

    private (Control, TextBlock, TextBlock, TextBlock) BuildSaltAboutPane()
    {
        var sp = new StackPanel { Spacing = 14, MaxWidth = 980, HorizontalAlignment = HorizontalAlignment.Stretch };
        sp.Children.Add(new TextBlock { Text = "关于 PrismQuant", FontSize = 22, FontWeight = FontWeight.SemiBold, Margin = new Thickness(2, 0, 0, 2) });

        // 顶部宽幅流光棱镜 Hero 玻璃卡（告别左侧窄条 + 右侧大片空白）
        var bannerBg = new LinearGradientBrush
        {
            StartPoint = new RelativePoint(0, 0, RelativeUnit.Relative),
            EndPoint = new RelativePoint(1, 1, RelativeUnit.Relative),
            GradientStops =
            {
                new GradientStop(Color.Parse("#0A1022"), 0),
                new GradientStop(Color.Parse("#172C64"), 0.50),
                new GradientStop(Color.Parse("#2563EB"), 1),
            },
        };
        var heroGrid = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*,Auto"), Margin = new Thickness(26, 24) };
        var bLogo = UiFactory.MakePrismLogo(60);
        bLogo.VerticalAlignment = VerticalAlignment.Center;
        bLogo.Margin = new Thickness(0, 0, 20, 0);

        var titleRow = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 10, VerticalAlignment = VerticalAlignment.Center };
        var verTxt = new TextBlock { Text = "PrismQuant v0.41.0", FontSize = 20, FontWeight = FontWeight.Bold, Foreground = Brushes.White, VerticalAlignment = VerticalAlignment.Center, Tag = "keep_locale" };
        var previewPill = new Border
        {
            CornerRadius = new CornerRadius(10),
            Padding = new Thickness(9, 2.5),
            Background = new SolidColorBrush(Color.Parse("#38F59E0B")),
            BorderBrush = new SolidColorBrush(Color.Parse("#AAFBBF24")),
            BorderThickness = new Thickness(1),
            VerticalAlignment = VerticalAlignment.Center,
            Child = new TextBlock { Text = "PREVIEW 预览版", FontSize = 10.5, FontWeight = FontWeight.Bold, Foreground = new SolidColorBrush(Color.Parse("#FDE68A")), Tag = "keep_locale" },
        };
        titleRow.Children.Add(verTxt);
        titleRow.Children.Add(previewPill);

        var buildTxt = new TextBlock { Text = "Windows 11 原生量化研究与执行工作台 · Lumen OS 2.0 · Prism Studio", FontSize = 12.5, Foreground = new SolidColorBrush(Color.Parse("#CBD5E1")) };
        var updStatus = new TextBlock { Text = "", FontSize = 11.5, Foreground = new SolidColorBrush(Color.Parse("#E0F2FE")), IsVisible = false };

        var tagRow = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 6, Margin = new Thickness(0, 8, 0, 0) };
        tagRow.Children.Add(UiFactory.Badge(".NET 10 Native", out _, "#E0F2FE", "#28FFFFFF"));
        tagRow.Children.Add(UiFactory.Badge("Avalonia 11 + Skia GPU", out _, "#E0F2FE", "#28FFFFFF"));
        tagRow.Children.Add(UiFactory.Badge("Win11 Acrylic 120fps", out _, "#E0F2FE", "#28FFFFFF"));
        tagRow.Children.Add(UiFactory.Badge("Preview Channel", out _, "#FDE68A", "#26F59E0B"));

        var midInfo = new StackPanel { VerticalAlignment = VerticalAlignment.Center, Spacing = 5 };
        midInfo.Children.Add(titleRow); midInfo.Children.Add(buildTxt); midInfo.Children.Add(tagRow); midInfo.Children.Add(updStatus);

        var updBtns = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8, VerticalAlignment = VerticalAlignment.Center };
        var bChk = new Button { Content = "检查更新", Classes = { "ghost" }, Padding = new Thickness(14, 7) };
        bChk.Click += async (_, _) => await CheckUpdateAsync();
        var bPull = new Button { Content = "一键安全拉取", Classes = { "primary" }, Padding = new Thickness(14, 7) };
        bPull.Click += async (_, _) => await ApplyUpdateAsync();
        updBtns.Children.Add(bChk); updBtns.Children.Add(bPull);

        Grid.SetColumn(bLogo, 0); Grid.SetColumn(midInfo, 1); Grid.SetColumn(updBtns, 2);
        heroGrid.Children.Add(bLogo); heroGrid.Children.Add(midInfo); heroGrid.Children.Add(updBtns);
        var heroCard = new Border { CornerRadius = new CornerRadius(14), BorderThickness = new Thickness(1), BorderBrush = new SolidColorBrush(Color.Parse("#2CFFFFFF")), Background = bannerBg, Child = heroGrid };
        sp.Children.Add(heroCard);

        // Preview 预览版说明 + GitHub Issues 反馈引导卡
        var pvGrid = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), ColumnSpacing = 12 };
        var pvSp = new StackPanel { Spacing = 3 };
        pvSp.Children.Add(new TextBlock { Text = "关于 v0.41.0 Preview 预览版与问题反馈", FontSize = 13, FontWeight = FontWeight.SemiBold, Foreground = new SolidColorBrush(Color.Parse("#FDE68A")) });
        pvSp.Children.Add(new TextBlock
        {
            Text = "本版本由 Prism Studio 持续高频迭代。Preview 预览版用于第一时间交付最新量化研究、多市场通道与 Win11 原生亚克力特性；如您遇到任何 Bug、渲染异常、券商适配或功能建议，请及时前往 GitHub Issues 提出议题。",
            FontSize = 11.5,
            Classes = { "muted" },
            TextWrapping = TextWrapping.Wrap,
            LineHeight = 18,
        });
        var bGhIssue = new Button { Content = "提交 GitHub Issue ↗", Classes = { "primary" }, Padding = new Thickness(12, 6), FontSize = 11.5, VerticalAlignment = VerticalAlignment.Center };
        bGhIssue.Click += (_, _) => OpenUrl("https://github.com/Alan-su712/PrismQuant/issues");
        Grid.SetColumn(pvSp, 0); Grid.SetColumn(bGhIssue, 1);
        pvGrid.Children.Add(pvSp); pvGrid.Children.Add(bGhIssue);
        sp.Children.Add(new Border
        {
            CornerRadius = new CornerRadius(10),
            BorderThickness = new Thickness(1),
            BorderBrush = new SolidColorBrush(Color.Parse("#55F59E0B")),
            Background = new SolidColorBrush(Color.Parse("#18F59E0B")),
            Padding = new Thickness(14, 11),
            Child = pvGrid,
        });

        // 双栏信息卡片：左栏（制作人员/架构/日志/开源/通道）+ 右栏（运行环境矩阵 + 快捷入口）
        var cols = new Grid { ColumnDefinitions = new ColumnDefinitions("1.15*,14,0.85*") };

        var grp1 = new StackPanel();
        grp1.Children.Add(SaltRow("制作人员与核心架构", "IconChevronRight", () =>
            _ = PrismDialog.ShowInfoAsync(
                "制作人员与核心架构",
                "PrismQuant Desktop v0.41.0 Preview · Lumen OS 2.0\n\n"
                + "【制作团队】\n"
                + "• 出品工作室：Prism Studio\n"
                + "• 官方仓库：https://github.com/Alan-su712/PrismQuant\n\n"
                + "【核心技术架构】\n"
                + "• UI 渲染引擎：.NET 10 + Avalonia 11 + Skia + HarfBuzz（4K PerMonitorV2 纯灰度抗锯齿）\n"
                + "• 视觉可视化：120fps 共享 GPU SKCanvas（多股四屏共振、12 板块热力图、蒙特卡洛压力扇形图与欧拉风险图）\n"
                + "• 表格与文档：零拷贝 GPU SkiaMarketGrid + 原生 Markdown 富文本渲染引擎\n"
                + "• 量化后端：Python / DuckDB / Pure Math CTA / Alpha-X / Route A / PrismVault")));
        grp1.Children.Add(SaltSep());
        grp1.Children.Add(SaltRow("更新日志 (CHANGELOG)", "IconExternal", OpenChangelog));
        grp1.Children.Add(SaltSep());
        grp1.Children.Add(SaltRow("使用开源项目与致谢", "IconChevronRight", () =>
            _ = PrismDialog.ShowInfoAsync("使用开源项目", "本软件使用以下优秀开源组件：\n• Avalonia UI (MIT)\n• FluentAvaloniaUI (MIT)\n• SkiaSharp / Google Skia (MIT / BSD)\n• DuckDB & Python 生态\n• Xiaomi MiSans 字体（官方免费商用）")));
        grp1.Children.Add(SaltSep());
        grp1.Children.Add(SaltRow("更新与发布通道校验", "IconChevronRight", async () => await CheckUpdateAsync()));
        var leftCard = new Border { Classes = { "card" }, Padding = new Thickness(0, 4), Child = grp1 };

        // 右栏：运行环境指标卡 + 快捷外链卡
        var envSp = new StackPanel { Spacing = 8, Margin = new Thickness(14, 12) };
        envSp.Children.Add(new TextBlock { Text = "本地工作站运行环境", FontSize = 13, FontWeight = FontWeight.SemiBold, Margin = new Thickness(0, 0, 0, 2) });
        void AddEnv(string k, string v)
        {
            var g = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*"), ColumnSpacing = 14 };
            g.Children.Add(new TextBlock { Text = k, FontSize = 11.5, Classes = { "muted" }, VerticalAlignment = VerticalAlignment.Center });
            var tv = new TextBlock { Text = v, FontSize = 11.5, FontWeight = FontWeight.Medium, Classes = { "mono" }, HorizontalAlignment = HorizontalAlignment.Right, TextTrimming = TextTrimming.CharacterEllipsis, VerticalAlignment = VerticalAlignment.Center };
            Grid.SetColumn(tv, 1); g.Children.Add(tv);
            envSp.Children.Add(g);
        }
        AddEnv("出品工作室", "Prism Studio");
        AddEnv("软件版本", "v0.41.0 Preview (Lumen OS 2.0)");
        AddEnv("运行时框架", $".NET {Environment.Version.Major}.{Environment.Version.Minor} (win-x64)");
        AddEnv("图形渲染管线", "Skia GPU · WinUIComposition");
        AddEnv("桌面材质引擎", "Win11 Acrylic / Mica 亚克力");
        AddEnv("量化引擎接口", BackendEndpointService.CurrentBaseUrl);
        AddEnv("用户数据目录", DesktopPaths.DataRoot);
        AddEnv("高分屏适配", "PerMonitorV2 4K 矢量锐化");
        var envCard = new Border { Classes = { "card" }, Child = envSp };

        var grp2 = new StackPanel();
        grp2.Children.Add(SaltLinkRow("IconCode", "GitHub 仓库", "Alan-su712/PrismQuant · 官方源码仓库", () => OpenUrl("https://github.com/Alan-su712/PrismQuant")));
        grp2.Children.Add(SaltSep());
        grp2.Children.Add(SaltLinkRow("IconGlobe", "网页看板镜像", $"{BackendEndpointService.CurrentBaseUrl} · 浏览器同步", () => OpenUrl(BackendEndpointService.CurrentBaseUrl)));
        var linkCard = new Border { Classes = { "card" }, Padding = new Thickness(0, 4), Child = grp2 };

        var rightCol = new StackPanel { Spacing = 12 };
        rightCol.Children.Add(envCard);
        rightCol.Children.Add(linkCard);

        Grid.SetColumn(leftCard, 0); Grid.SetColumn(rightCol, 2);
        cols.Children.Add(leftCard); cols.Children.Add(rightCol);
        sp.Children.Add(cols);

        // GitHub 仓库与自动更新策略折叠卡（1:1 补齐 Web 看板）
        var ghBody = new StackPanel { Spacing = 8 };
        ghBody.Children.Add(FourCol(
            UiFactory.FieldGroup("GitHub 仓库 (owner/repo)", _ghRepoBox, 0),
            UiFactory.FieldGroup("跟踪分支", _ghBranchBox, 0),
            UiFactory.FieldGroup("轮询检查间隔 (分)", _ghPollMinBox, 0),
            UiFactory.FieldGroup("GitHub PAT（可选）", _ghTokenBox, 0)));
        var ghTogs = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 14, VerticalAlignment = VerticalAlignment.Center };
        ghTogs.Children.Add(_ghUpdEnabledChk); ghTogs.Children.Add(_ghUpdNotifyChk);
        ghBody.Children.Add(UiFactory.SettingsCard("IconBell", "自动检查更新与推送通知", "发现新版本时自动提示一键安全拉取", ghTogs));
        sp.Children.Add(UiFactory.SettingsExpander("IconCloud", "GitHub 发布通道与自动更新策略", ghBody));

        var foot = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), Margin = new Thickness(4, 4, 4, 0) };
        var fL = new TextBlock { Text = "Powered by Lumen OS · Avalonia Skia Fluent 120fps", FontSize = 11.5, Classes = { "caption" } };
        var fR = new TextBlock { Text = "Copyright © 2025-2026 PrismQuant. All Rights Reserved.", FontSize = 11.5, Classes = { "caption" } };
        Grid.SetColumn(fL, 0); Grid.SetColumn(fR, 1);
        foot.Children.Add(fL); foot.Children.Add(fR);
        sp.Children.Add(foot);

        return (sp, verTxt, buildTxt, updStatus);
    }

    private static Button SaltRow(string title, string rightIconKey, Action onClick)
    {
        var g = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
        var t = new TextBlock { Text = title, FontSize = 13.5, VerticalAlignment = VerticalAlignment.Center };
        var ico = UiFactory.MakeIcon(rightIconKey, 13);
        Grid.SetColumn(t, 0); Grid.SetColumn(ico, 1);
        g.Children.Add(t); g.Children.Add(ico);
        var btn = new Button { Content = g, Classes = { "salt-row" } };
        btn.Click += (_, _) => onClick();
        return btn;
    }

    private static Button SaltLinkRow(string iconKey, string title, string sub, Action onClick)
    {
        var g = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*,Auto") };
        var icoBadge = new Border
        {
            Width = 30, Height = 30, CornerRadius = new CornerRadius(7),
            Margin = new Thickness(0, 0, 12, 0),
            Child = UiFactory.MakeIcon(iconKey, 15, UiFactory.ResBrush("AccentBlueTextBrush", "#60A5FA")),
        };
        icoBadge.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("AccentBlueBgBrush"));
        var txtSp = new StackPanel { VerticalAlignment = VerticalAlignment.Center };
        txtSp.Children.Add(new TextBlock { Text = title, FontSize = 13.5 });
        txtSp.Children.Add(new TextBlock { Text = sub, FontSize = 11.5, Classes = { "muted" } });
        var ext = UiFactory.MakeIcon("IconExternal", 13);
        Grid.SetColumn(icoBadge, 0); Grid.SetColumn(txtSp, 1); Grid.SetColumn(ext, 2);
        g.Children.Add(icoBadge); g.Children.Add(txtSp); g.Children.Add(ext);
        var btn = new Button { Content = g, Classes = { "salt-row" } };
        btn.Click += (_, _) => onClick();
        return btn;
    }

    private static Border SaltSep()
    {
        var b = new Border { Height = 1, Margin = new Thickness(14, 0) };
        b.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));
        return b;
    }

    private static string CategoryAccentHex(string key) => key switch
    {
        "overview" => "#38BDF8",
        "general" => "#60A5FA",
        "tradfi-broker" => "#0EA5E9",
        "crypto-exchange" => "#F59E0B",
        "prediction" => "#A78BFA",
        "llm" => "#C084FC",
        "strategy" => "#34D399",
        "crypto-ops" => "#FBBF24",
        "risk" => "#FB7185",
        "alerts" => "#F472B6",
        "engine" => "#22D3EE",
        "security-vault" => "#10B981",
        "agent-hub" => "#818CF8",
        "developer" => "#94A3B8",
        "manuals" => "#38BDF8",
        _ => "#60A5FA",
    };

    private void RebuildCategoryButtons(string query)
    {
        _catStack.Children.Clear();
        _catBtns.Clear();
        _catIcons.Clear();
        string q = query.Trim();
        var filtered = string.IsNullOrEmpty(q)
            ? _categories
            : _categories.Where(c => c.Title.Contains(q, StringComparison.OrdinalIgnoreCase) || c.Keywords.Contains(q, StringComparison.OrdinalIgnoreCase)).ToList();

        foreach (var cat in filtered)
        {
            string hex = CategoryAccentHex(cat.Key);
            var icoInner = UiFactory.MakeIcon(cat.IconKey, 13.5, new SolidColorBrush(Color.Parse(hex)), thickness: 1.75);
            var icoPill = new Border
            {
                Width = 24,
                Height = 24,
                CornerRadius = new CornerRadius(6),
                Background = new SolidColorBrush(Color.Parse($"#20{hex.TrimStart('#')}")),
                Child = icoInner,
                VerticalAlignment = VerticalAlignment.Center,
            };
            var row = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 9, VerticalAlignment = VerticalAlignment.Center };
            row.Children.Add(icoPill);
            row.Children.Add(new TextBlock { Text = cat.Title, FontSize = 12.5, VerticalAlignment = VerticalAlignment.Center, TextTrimming = TextTrimming.CharacterEllipsis });
            var btn = new Button { Content = row, Classes = { cat.Key == _currentKey ? "set-nav-active" : "set-nav" } };
            string k = cat.Key;
            btn.Click += (_, _) => SelectSection(k, animateIcon: true);
            _catBtns[k] = btn;
            _catIcons[k] = icoPill;
            _catStack.Children.Add(btn);
        }
    }

    public void SelectSection(string key, bool animateIcon = true)
    {
        if (!_panes.ContainsKey(key)) key = "general";
        // 切换分区前若存在未落盘的防抖保存，立即刷盘，防止修改后切页丢失
        if (_autoSaveTimer.IsEnabled)
        {
            _autoSaveTimer.Stop();
            _ = SaveAllAsync();
        }
        _currentKey = key;
        bool isManuals = key == "manuals";
        _rightScroll.IsVisible = !isManuals;
        _manualsPane.IsVisible = isManuals;
        foreach (var (k, p) in _panes) p.IsVisible = k == key;
        foreach (var (k, b) in _catBtns)
            UiFactory.SetExclusiveClass(b, "set-nav-active", "set-nav", k == key);
        if (animateIcon && _catIcons.TryGetValue(key, out var ico))
            MotionEngine.PlayIconMicroAnimation(ico, key);
        if (_panes.TryGetValue(key, out var pane))
        {
            MotionEngine.PlayPageEntrance(pane);
            if (pane is Visual pVis)
                LocaleService.ApplyToTree(pVis);
        }
        _rightScroll.ScrollToHome();

        if (key == "manuals" && !_manualsLoaded) _ = LoadManualsAsync();
        else if (key == "agent-hub") _ = LoadAgentHubAsync();
        else if (key == "security-vault") _ = LoadVaultStatusAsync();
        else if (key == "tradfi-broker") _ = LoadSchwabTokenHealthAsync();
        else if (key == "about") _ = LoadUpdateStatusAsync();
        else if (key == "strategy" && !_strategiesLoaded) _ = LoadStrategiesCatalogAsync();
        else if (key == "developer" && _lastSettingsSnapshot.ValueKind == JsonValueKind.Object)
        {
            RenderDevParamGroup();
            RenderDevRuntimeEnv();
        }
    }

    private void WireAutoSaveHandlers()
    {
        foreach (var cb in new[] { _tradfiVenueCombo, _partitionCombo, _usSessionCombo, _moomooEnvCombo, _riskTifCombo, _tradfiKlineSrcCombo, _cryptoVenueCombo, _cryptoKlineSrcCombo, _predProvCombo, _usStrategyCombo, _cryptoStrategyCombo, _benchCombo, _cryptoMarginCombo, _cliLangCombo })
            cb.SelectionChanged += (_, _) => ScheduleAutoSave();
        foreach (var tg in new[] { _ibkrVerifySslChk, _klineFallbackChk, _llmEnabledChk, _llmJsonStrictChk, _dynPoolChk, _unlockAllStratChk, _cryptoMakerOnlyChk, _cryptoWsFastChk, _predAutoChk, _predReqClobChk, _predAllowMidSlChk, _predShortShadowChk, _riskExtAuctionBufChk, _webhookEnabledChk, _cloudEnabledChk, _agentConfirmChk, _dryRunChk, _debugTraceChk, _ghUpdEnabledChk, _ghUpdNotifyChk })
            tg.IsCheckedChanged += (_, _) => ScheduleAutoSave();
        foreach (var tb in new[]
        {
            _schwabKeyBox, _schwabSecBox, _schwabCbBox, _alpacaKeyBox, _alpacaSecBox, _ibkrHostBox, _ibkrPortBox, _ibkrGwUrlBox, _ibkrAccountBox, _tradierTokenBox, _tradierAcctBox, _moomooHostBox, _moomooPortBox, _moomooAcctBox, _moomooPwdBox,
            _tradfiKlineUrlBox, _tradfiKlineAuthBox, _tradfiKlineKeyBox,
            _cryptoUniverseBox, _cryptoBaseUrlBox, _binanceKeyBox, _binanceSecBox, _bybitKeyBox, _bybitSecBox, _okxKeyBox, _okxSecBox, _okxPassBox,
            _bitgetKeyBox, _bitgetSecBox, _bitgetPassBox, _gateKeyBox, _gateSecBox, _kucoinKeyBox, _kucoinSecBox, _kucoinPassBox, _hlWalletBox, _hlPrivKeyBox,
            _cryptoKlineUrlBox, _cryptoKlineAuthBox, _cryptoKlineKeyBox,
            _llmModelBox, _llmUrlBox, _llmKeyBox, _llmBudgetBox, _llmTempBox, _llmTokensBox, _llmTimeoutBox, _llmRefreshMinBox, _llmMaxAgeMinBox, _llmLookbackBox,
            _customPoolBox, _ctaLookbackBox, _ctaTargetVolBox, _ctaRebalBarsBox, _ctaTurnBufBox, _ctaCorrDampBox,
            _cryptoPaperCapBox, _futuresLiveCapBox, _cryptoLevBox, _futuresRiskPctBox, _cryptoStopBox, _cryptoDailyDdBox, _cryptoBeRBox, _cryptoTrailAtrBox,
            _predCapBox, _predKellyBox, _predMinEdgeBox, _predDailyLossCapBox, _predEarlyTpBox, _predRfRateBox, _polyKeyBox, _polyFunderBox,
            _riskCapitalBox, _riskMaxPosBox, _riskMaxPosPctBox, _riskStopLossBox, _riskDailyLossBox, _riskMaxOrdersDayBox, _riskLoopSecBox, _riskMaxSpreadBox,
            _riskLimitOffsetBox, _riskMaxLimitDevBox, _riskMaxQuoteAgeBox, _riskStaleCyclesBox, _riskCancelCyclesBox, _riskPaperFeeBox, _riskPaperSlipBox,
            _riskExtSpreadBox, _riskOvernightSpreadBox, _riskExtPosScaleBox, _riskOvernightPosScaleBox, _riskExtLimitOffBox,
            _webhookUrlBox, _cloudUrlBox, _cloudTokenBox, _dashPortBox, _proxyBox, _apiTimeoutBox, _apiRetriesBox,
            _ghRepoBox, _ghBranchBox, _ghPollMinBox, _ghTokenBox,
        })
            tb.LostFocus += (_, _) => ScheduleAutoSave();
    }

    private void ScheduleAutoSave()
    {
        if (_suppressAutoSave) return;
        _autoSaveTimer.Stop();
        _autoSaveTimer.Start();
    }

    public async Task RefreshAsync(bool silent = false)
    {
        if (_saving) return;
        // 静默轮询期间不覆写用户正在浏览或编辑的设置项（彻底防止 10s 轮询吞掉语言切换或清空输入）
        if (silent && _loadedOnce) return;
        _suppressAutoSave = true;
        try
        {
            UiFactory.SelectComboTag(_closeActionCombo, TrayHostService.CloseAction);
            _miniTickerChk.IsChecked = _host.IsMiniTickerVisible || TrayHostService.AutoShowMiniTicker;

            // 0ms 秒开：首次进入设置页先从持久化快照即刻渲染全部参数与渠道徽章，后台静默校准
            if (!_loadedOnce && DesktopCacheService.TryGet("settings_v1", out var cachedSettings, out _))
            {
                ApplySettingsPayload(cachedSettings);
            }

            var res = await _host.Api.GetSwrAsync("/api/settings", TimeSpan.FromSeconds(20), forceNetwork: !silent);
            if (res.Ok)
            {
                _loadedOnce = true;
                DesktopCacheService.Set("settings_v1", res.Data);
                ApplySettingsPayload(res.Data);
            }

            var disp = await _host.Api.GetSwrAsync("/api/research/dispatcher/status", TimeSpan.FromSeconds(25), forceNetwork: !silent);
            if (disp.Ok)
            {
                var dCfg = disp.Data.GetObj("config");
                var dSrc = dCfg.ValueKind == JsonValueKind.Object ? dCfg : disp.Data;
                _autoEvoChk.IsChecked = dSrc.GetBool("auto_enabled");
                _autoIncubChk.IsChecked = dSrc.GetBool("allow_factor_incubation");
                _autoShadowChk.IsChecked = dSrc.GetBool("auto_shadow_sync");
            }
            if (_currentKey == "agent-hub") _ = LoadAgentHubAsync();
            _ = ProbeBackendAsync(quiet: true);
            _ = LoadSchwabTokenHealthAsync();
        }
        finally
        {
            _suppressAutoSave = false;
        }
    }

    private void ApplySettingsPayload(JsonElement d)
    {
                _lastSettingsSnapshot = d;
                var cfg = d.GetObj("config").ValueKind == JsonValueKind.Object ? d.GetObj("config") : d;

                // 记录已存密钥状态（供 LLM 等展示是否已加密托管）
                _savedSecretsPresence.Clear();
                var secSt = d.GetObj("secrets_status");
                if (secSt.ValueKind == JsonValueKind.Object)
                {
                    foreach (var kv in secSt.EnumerateObject())
                        _savedSecretsPresence[kv.Name] = kv.Value.ValueKind == JsonValueKind.True
                            || (kv.Value.ValueKind == JsonValueKind.Object && kv.Value.GetBool("configured"));
                }

                // 同步美股/加密主渠道到全局 Host（修复总览分域拉取 /api/status?venue=...）
                string savedVenue = cfg.GetStr("venue", "broker", "tradfi_venue");
                string savedCryptoVenue = cfg.GetStr("crypto_venue");
                if (savedVenue is "schwab" or "ibkr" or "alpaca" or "tradier" or "moomoo")
                    _host.ActiveTradfiVenue = savedVenue;
                if (!string.IsNullOrWhiteSpace(savedCryptoVenue))
                    _host.ActiveCryptoVenue = savedCryptoVenue;
                else if (savedVenue is "binance" or "bybit" or "okx" or "bitget" or "gateio" or "kucoin" or "hyperliquid")
                    _host.ActiveCryptoVenue = savedVenue;

                UiFactory.SelectComboTag(_uiModeCombo, cfg.GetStr("ui_mode", "user_mode"));
                _syncingLangCombo = true;
                UiFactory.SelectComboTag(_langCombo, LocaleService.CurrentLanguage);
                _syncingLangCombo = false;
                UiFactory.SelectComboTag(_tzCombo, cfg.GetStr("display_timezone", "timezone"));
                if (cfg.GetDouble("dashboard_poll_seconds", "poll_interval_sec") is double ps && ps > 0) _pollSecBox.Text = $"{ps:0}";
                _compactTablesChk.IsChecked = cfg.GetBool("compact_tables");
                _showCoreBarsChk.IsChecked = cfg.GetBool(true, "show_core_bars");

                UiFactory.SelectComboTag(_tradfiVenueCombo, _host.ActiveTradfiVenue);
                SyncUsVenueBadges(_host.ActiveTradfiVenue);
                UiFactory.SelectComboTag(_partitionCombo, cfg.GetStr("workspace_partition", "default_partition"));
                UiFactory.SelectComboTag(_usSessionCombo, cfg.GetStr("us_session_mode"));
                UiFactory.SelectComboTag(_cryptoVenueCombo, _host.ActiveCryptoVenue);
                SyncCryptoVenueBadges(_host.ActiveCryptoVenue);
                UiFactory.SelectComboTag(_predProvCombo, cfg.GetStr("prediction_live_provider"));
                SyncPredVenueBadges(cfg.GetStr("prediction_live_provider"));
                if (cfg.GetDouble("prediction_paper_capital_usd") is double pCap) _predCapBox.Text = $"{pCap:0}";
                if (cfg.GetDouble("prediction_kelly_fraction") is double pKel) _predKellyBox.Text = $"{pKel:0.##}";
                if (cfg.GetDouble("prediction_min_edge_pct") is double pEdg) _predMinEdgeBox.Text = $"{pEdg:0.##}";
                if (cfg.GetDouble("prediction_daily_loss_cap_pct") is double pDlc) _predDailyLossCapBox.Text = $"{pDlc:0.#}";
                if (cfg.GetDouble("prediction_early_tp_prob") is double pEtp) _predEarlyTpBox.Text = $"{pEtp:0.##}";
                if (cfg.GetDouble("prediction_risk_free_rate_pct") is double pRf) _predRfRateBox.Text = $"{pRf:0.##}";
                _predAutoChk.IsChecked = cfg.GetBool("prediction_auto_enabled");
                _predReqClobChk.IsChecked = cfg.GetBool(true, "prediction_require_clob_l2");
                _predAllowMidSlChk.IsChecked = cfg.GetBool(true, "prediction_allow_mid_sl");
                _predShortShadowChk.IsChecked = cfg.GetBool("prediction_short_shadow_only");
                if (!string.IsNullOrEmpty(cfg.GetStr("ibkr_gateway_url"))) _ibkrGwUrlBox.Text = cfg.GetStr("ibkr_gateway_url");
                if (!string.IsNullOrEmpty(cfg.GetStr("ibkr_account_id"))) _ibkrAccountBox.Text = cfg.GetStr("ibkr_account_id");
                _ibkrVerifySslChk.IsChecked = cfg.GetBool("ibkr_verify_ssl");
                if (!string.IsNullOrEmpty(cfg.GetStr("moomoo_host"))) _moomooHostBox.Text = cfg.GetStr("moomoo_host");
                if (cfg.GetDouble("moomoo_port") is double mpPort && mpPort > 0) _moomooPortBox.Text = $"{mpPort:0}";
                if (!string.IsNullOrEmpty(cfg.GetStr("moomoo_trade_env"))) UiFactory.SelectComboTag(_moomooEnvCombo, cfg.GetStr("moomoo_trade_env"));
                if (!string.IsNullOrEmpty(cfg.GetStr("moomoo_account_id"))) _moomooAcctBox.Text = cfg.GetStr("moomoo_account_id");
                if (!string.IsNullOrEmpty(cfg.GetStr("crypto_universe"))) _cryptoUniverseBox.Text = cfg.GetStr("crypto_universe");
                if (!string.IsNullOrEmpty(cfg.GetStr("venue_base_url"))) _cryptoBaseUrlBox.Text = cfg.GetStr("venue_base_url");
                _klineFallbackChk.IsChecked = cfg.GetBool(true, "kline_fallback_enabled");
                UiFactory.SelectComboTag(_tradfiKlineSrcCombo, cfg.GetStr("tradfi_kline_source"));
                UiFactory.SelectComboTag(_cryptoKlineSrcCombo, cfg.GetStr("crypto_kline_source"));
                if (!string.IsNullOrEmpty(cfg.GetStr("tradfi_kline_custom_url"))) _tradfiKlineUrlBox.Text = cfg.GetStr("tradfi_kline_custom_url");
                if (!string.IsNullOrEmpty(cfg.GetStr("crypto_kline_custom_url"))) _cryptoKlineUrlBox.Text = cfg.GetStr("crypto_kline_custom_url");

                // LLM (兼容后端正确键名 llm_cost_cap_usd / llm_timeout_seconds)
                _llmEnabledChk.IsChecked = cfg.GetBool(true, "llm_enabled");
                var llm = cfg.GetObj("llm");
                var llmSrc = llm.ValueKind == JsonValueKind.Object ? llm : cfg;
                string llmProv = llmSrc.GetStr("llm_provider", "provider");
                if (string.IsNullOrWhiteSpace(llmProv)) llmProv = "ollama";
                UiFactory.SelectComboTag(_llmProvCombo, llmProv);
                ApplyLlmProviderDefaults(llmProv, overwriteModel: false);
                string savedMdl = llmSrc.GetStr("llm_model", "model");
                if (!string.IsNullOrEmpty(savedMdl)) _llmModelBox.Text = savedMdl;
                _llmUrlBox.Text = llmSrc.GetStr("llm_base_url", "base_url");
                if (llmSrc.GetDouble("llm_cost_cap_usd", "monthly_budget_usd", "llm_monthly_budget_usd") is double mb) _llmBudgetBox.Text = $"{mb:0.##}";
                if (llmSrc.GetDouble("llm_temperature", "temperature") is double tp) _llmTempBox.Text = $"{tp:0.##}";
                if (llmSrc.GetDouble("llm_max_tokens", "max_tokens") is double mt) _llmTokensBox.Text = $"{mt:0}";
                if (llmSrc.GetDouble("llm_timeout_seconds", "timeout_sec", "llm_timeout_sec") is double to) _llmTimeoutBox.Text = $"{to:0}";
                if (cfg.GetDouble("llm_refresh_minutes") is double lrm) _llmRefreshMinBox.Text = $"{lrm:0}";
                if (cfg.GetDouble("llm_max_age_minutes") is double lma) _llmMaxAgeMinBox.Text = $"{lma:0}";
                if (cfg.GetDouble("llm_news_lookback_hours") is double llb) _llmLookbackBox.Text = $"{llb:0}";
                _llmJsonStrictChk.IsChecked = cfg.GetBool(true, "llm_json_fallback");

                // Strategy & CTA（兼容 strategy_overrides 嵌套 + 左轨冻结守卫感知）
                string stratMode = cfg.GetStr("strategy_mode");
                if (!string.IsNullOrWhiteSpace(stratMode)) UiFactory.SelectComboTag(_usStrategyCombo, stratMode);
                string bench = cfg.GetStr("benchmark_symbol");
                if (!string.IsNullOrWhiteSpace(bench)) UiFactory.SelectComboTag(_benchCombo, bench);
                var freezeInfo = d.GetObj("left_track_freeze");
                if (freezeInfo.ValueKind == JsonValueKind.Object && freezeInfo.GetBool(false, "active", "frozen"))
                {
                    _lockedTradfiStrategy = freezeInfo.GetStr("tradfi_strategy_locked");
                    string targetUtc = freezeInfo.GetStr("gate_90d_target_utc");
                    _freezeBanner.IsVisible = true;
                    _freezeBannerTxt.Text = $"90 天左轨冻结保护期生效中：当前美股锁定策略为 {_lockedTradfiStrategy}（解锁目标 {targetUtc}）。您可以自由调整 LLM、交易平台、风控预览与研究台策略，核心基准策略将被自动保护。";
                }
                else
                {
                    _lockedTradfiStrategy = "";
                    _freezeBanner.IsVisible = false;
                }
                _dynPoolChk.IsChecked = cfg.GetBool(true, "dynamic_universe_enabled");
                _unlockAllStratChk.IsChecked = cfg.GetBool(true, "live_unlock_all_strategies");
                if (!string.IsNullOrEmpty(cfg.GetStr("us_custom_universe", "custom_universe"))) _customPoolBox.Text = cfg.GetStr("us_custom_universe", "custom_universe");
                var sOv = cfg.GetObj("strategy_overrides");
                var sSrc = sOv.ValueKind == JsonValueKind.Object ? sOv : cfg;
                if (sSrc.GetDouble("cta_lookback_days") is double clb) _ctaLookbackBox.Text = $"{clb:0}";
                if (sSrc.GetDouble("cta_target_vol_pct") is double ctv) _ctaTargetVolBox.Text = $"{ctv:0.#}";
                if (sSrc.GetDouble("cta_rebalance_bars") is double crb) _ctaRebalBarsBox.Text = $"{crb:0}";
                if (sSrc.GetDouble("cta_turnover_buffer") is double ctb) _ctaTurnBufBox.Text = $"{ctb:0.##}";
                if (sSrc.GetDouble("cta_corr_cluster_damping", "cta_corr_damping") is double ccd) _ctaCorrDampBox.Text = $"{ccd:0.##}";

                // Crypto Ops（对齐真实键名）
                if (cfg.GetDouble("crypto_paper_capital_usd") is double cpc) _cryptoPaperCapBox.Text = $"{cpc:0}";
                if (cfg.GetDouble("futures_live_cap_usd") is double flc) _futuresLiveCapBox.Text = $"{flc:0}";
                if (cfg.GetDouble("futures_leverage", "futures_max_leverage") is double flv) _cryptoLevBox.Text = $"{flv:0}";
                if (cfg.GetDouble("futures_max_risk_per_trade_pct", "futures_risk_pct") is double frp) _futuresRiskPctBox.Text = $"{frp:0.##}";
                if (cfg.GetDouble("crypto_breakeven_r") is double cbr) _cryptoBeRBox.Text = $"{cbr:0.#}";
                if (cfg.GetDouble("crypto_trailing_atr_mult", "crypto_trail_atr") is double cta) _cryptoTrailAtrBox.Text = $"{cta:0.#}";
                _cryptoMakerOnlyChk.IsChecked = cfg.GetBool(true, "crypto_maker_only_entry", "crypto_maker_only");
                _cryptoWsFastChk.IsChecked = cfg.GetBool(true, "crypto_ws_fast_mode", "crypto_ws_fast");

                // Risk（兼容 risk_overrides 嵌套与扁平）
                var risk = cfg.GetObj("risk_overrides");
                if (risk.ValueKind != JsonValueKind.Object) risk = cfg.GetObj("risk");
                var rSrc = risk.ValueKind == JsonValueKind.Object ? risk : cfg;
                if (cfg.GetDouble("paper_capital_usd", "paper_initial_capital") is double ic) _riskCapitalBox.Text = $"{ic:0}";
                if (rSrc.GetDouble("max_positions") is double mp) _riskMaxPosBox.Text = $"{mp:0}";
                if (rSrc.GetDouble("max_position_pct") is double mpp) _riskMaxPosPctBox.Text = $"{mpp:0.##}";
                if (rSrc.GetDouble("stop_loss_pct") is double sl) _riskStopLossBox.Text = $"{sl:0.###}";
                if (rSrc.GetDouble("daily_loss_limit_pct") is double dl) _riskDailyLossBox.Text = $"{dl:0.###}";
                if (rSrc.GetDouble("max_orders_per_day") is double mod) _riskMaxOrdersDayBox.Text = $"{mod:0}";
                if (rSrc.GetDouble("loop_seconds") is double ls) _riskLoopSecBox.Text = $"{ls:0}";
                if (rSrc.GetDouble("max_spread_bps") is double ms) _riskMaxSpreadBox.Text = $"{ms:0}";
                if (rSrc.GetDouble("limit_offset_bps") is double lob) _riskLimitOffsetBox.Text = $"{lob:0.#}";
                if (rSrc.GetDouble("max_limit_deviation_pct") is double mld) _riskMaxLimitDevBox.Text = $"{mld:0.##}";
                if (rSrc.GetDouble("max_quote_age_sec") is double mqa) _riskMaxQuoteAgeBox.Text = $"{mqa:0}";
                if (rSrc.GetDouble("stale_quote_cycles") is double sqc) _riskStaleCyclesBox.Text = $"{sqc:0}";
                if (!string.IsNullOrEmpty(rSrc.GetStr("order_tif", "tif"))) UiFactory.SelectComboTag(_riskTifCombo, rSrc.GetStr("order_tif", "tif").ToUpperInvariant());
                if (rSrc.GetDouble("unfilled_cancel_cycles", "order_cancel_cycles") is double ucc) _riskCancelCyclesBox.Text = $"{ucc:0}";
                if (rSrc.GetDouble("paper_fee_bps") is double pfb) _riskPaperFeeBox.Text = $"{pfb:0.#}";
                if (rSrc.GetDouble("paper_slippage_bps") is double psb) _riskPaperSlipBox.Text = $"{psb:0.#}";
                if (rSrc.GetDouble("extended_max_spread_bps") is double ems) _riskExtSpreadBox.Text = $"{ems:0}";
                if (rSrc.GetDouble("overnight_max_spread_bps") is double oms) _riskOvernightSpreadBox.Text = $"{oms:0}";
                if (rSrc.GetDouble("extended_position_scale") is double eps) _riskExtPosScaleBox.Text = $"{eps:0.##}";
                if (rSrc.GetDouble("overnight_position_scale") is double ops) _riskOvernightPosScaleBox.Text = $"{ops:0.##}";
                if (rSrc.GetDouble("extended_limit_offset_bps") is double elo) _riskExtLimitOffBox.Text = $"{elo:0.#}";
                _riskExtAuctionBufChk.IsChecked = rSrc.GetBool(true, "extended_auction_buffer");

                // Cloud / Alerts / Developer / GitHub（对齐真实后端键名）
                _webhookEnabledChk.IsChecked = cfg.GetBool(false, "webhook_enabled", "alert_webhook_enabled");
                _cloudEnabledChk.IsChecked = cfg.GetBool(false, "cloud_executor_enabled", "cloud_exec_enabled");
                if (!string.IsNullOrEmpty(cfg.GetStr("cloud_executor_url", "cloud_exec_url"))) _cloudUrlBox.Text = cfg.GetStr("cloud_executor_url", "cloud_exec_url");
                if (cfg.GetDouble("dashboard_port") is double dp) _dashPortBox.Text = $"{dp:0}";
                if (!string.IsNullOrEmpty(cfg.GetStr("http_proxy_url", "http_proxy", "proxy_url"))) _proxyBox.Text = cfg.GetStr("http_proxy_url", "http_proxy", "proxy_url");
                if (cfg.GetDouble("api_timeout_seconds", "api_timeout_sec") is double ats) _apiTimeoutBox.Text = $"{ats:0}";
                if (cfg.GetDouble("api_max_retries", "api_retries") is double ar) _apiRetriesBox.Text = $"{ar:0}";
                UiFactory.SelectComboTag(_cliLangCombo, cfg.GetStr("cli_language"));
                _dryRunChk.IsChecked = cfg.GetBool(false, "dry_run_orders", "dry_run");
                _debugTraceChk.IsChecked = cfg.GetBool(false, "debug_trace_payloads", "debug_trace");
                if (!string.IsNullOrEmpty(cfg.GetStr("github_update_repo"))) _ghRepoBox.Text = cfg.GetStr("github_update_repo");
                if (!string.IsNullOrEmpty(cfg.GetStr("github_update_branch"))) _ghBranchBox.Text = cfg.GetStr("github_update_branch");
                if (cfg.GetDouble("github_update_poll_minutes") is double gpm) _ghPollMinBox.Text = $"{gpm:0}";
                _ghUpdEnabledChk.IsChecked = cfg.GetBool(true, "github_update_enabled");
                _ghUpdNotifyChk.IsChecked = cfg.GetBool(true, "github_update_notify");

                _rawJsonBox.Text = JsonSerializer.Serialize(cfg, new JsonSerializerOptions { WriteIndented = true });
                if (_currentKey == "developer")
                {
                    RenderDevParamGroup();
                    RenderDevRuntimeEnv();
                }
    }

    private static double ParseDbl(TextBox tb, double fb) => double.TryParse((tb.Text ?? "").Trim(), out var v) ? v : fb;
    private static int ParseInt(TextBox tb, int fb) => int.TryParse((tb.Text ?? "").Trim(), out var v) ? v : fb;

    /// <summary>按当前所在设置分区精准增量提交（Scoped Patch），彻底避免无关字段撞上 90 天左轨冻结守卫 403。</summary>
    private async Task SaveAllAsync()
    {
        if (_saving || _suppressAutoSave) return;
        var cfgMap = new Dictionary<string, object?>();
        var secrets = new Dictionary<string, string>();
        void PutSec(string k, TextBox tb) { string v = (tb.Text ?? "").Trim(); if (!string.IsNullOrEmpty(v)) secrets[k] = v; }

        switch (_currentKey)
        {
            case "general":
                cfgMap["ui_mode"] = UiFactory.GetComboTag(_uiModeCombo, "dev");
                cfgMap["language"] = UiFactory.GetComboTag(_langCombo, "zh-CN");
                cfgMap["display_timezone"] = UiFactory.GetComboTag(_tzCombo, "Asia/Shanghai");
                cfgMap["dashboard_poll_seconds"] = ParseInt(_pollSecBox, 5);
                cfgMap["compact_tables"] = _compactTablesChk.IsChecked == true;
                cfgMap["show_core_bars"] = _showCoreBarsChk.IsChecked == true;
                break;

            case "tradfi-broker":
            {
                string usV = UiFactory.GetComboTag(_tradfiVenueCombo, "schwab");
                _host.ActiveTradfiVenue = usV;
                cfgMap["venue"] = usV;
                cfgMap["workspace_partition"] = UiFactory.GetComboTag(_partitionCombo, "us_equity");
                cfgMap["us_session_mode"] = UiFactory.GetComboTag(_usSessionCombo, "23h");
                cfgMap["ibkr_gateway_url"] = (_ibkrGwUrlBox.Text ?? "").Trim();
                cfgMap["ibkr_account_id"] = (_ibkrAccountBox.Text ?? "").Trim();
                cfgMap["ibkr_verify_ssl"] = _ibkrVerifySslChk.IsChecked == true;
                cfgMap["moomoo_host"] = string.IsNullOrWhiteSpace(_moomooHostBox.Text) ? "127.0.0.1" : _moomooHostBox.Text.Trim();
                cfgMap["moomoo_port"] = ParseInt(_moomooPortBox, 11111);
                cfgMap["moomoo_trade_env"] = UiFactory.GetComboTag(_moomooEnvCombo, "SIMULATE");
                cfgMap["moomoo_account_id"] = (_moomooAcctBox.Text ?? "").Trim();
                cfgMap["kline_fallback_enabled"] = _klineFallbackChk.IsChecked == true;
                cfgMap["tradfi_kline_source"] = UiFactory.GetComboTag(_tradfiKlineSrcCombo, "auto");
                cfgMap["tradfi_kline_custom_url"] = (_tradfiKlineUrlBox.Text ?? "").Trim();
                cfgMap["tradfi_kline_custom_auth"] = (_tradfiKlineAuthBox.Text ?? "").Trim();
                PutSec("schwab_client_id", _schwabKeyBox);
                PutSec("schwab_client_secret", _schwabSecBox);
                PutSec("alpaca_api_key", _alpacaKeyBox);
                PutSec("alpaca_api_secret", _alpacaSecBox);
                PutSec("tradier_access_token", _tradierTokenBox);
                PutSec("tradier_account_id", _tradierAcctBox);
                PutSec("moomoo_account_id", _moomooAcctBox);
                PutSec("moomoo_unlock_pwd", _moomooPwdBox);
                PutSec("kline_tradfi_api_key", _tradfiKlineKeyBox);
                break;
            }

            case "crypto-exchange":
            {
                string crV = UiFactory.GetComboTag(_cryptoVenueCombo, "binance");
                _host.ActiveCryptoVenue = crV;
                cfgMap["crypto_venue"] = crV;
                cfgMap["crypto_universe"] = (_cryptoUniverseBox.Text ?? "").Trim();
                cfgMap["venue_base_url"] = (_cryptoBaseUrlBox.Text ?? "").Trim();
                cfgMap["crypto_kline_source"] = UiFactory.GetComboTag(_cryptoKlineSrcCombo, "auto");
                cfgMap["crypto_kline_custom_url"] = (_cryptoKlineUrlBox.Text ?? "").Trim();
                cfgMap["crypto_kline_custom_auth"] = (_cryptoKlineAuthBox.Text ?? "").Trim();
                PutSec("binance_api_key", _binanceKeyBox);
                PutSec("binance_api_secret", _binanceSecBox);
                PutSec("bybit_api_key", _bybitKeyBox);
                PutSec("bybit_api_secret", _bybitSecBox);
                PutSec("okx_api_key", _okxKeyBox);
                PutSec("okx_api_secret", _okxSecBox);
                PutSec("okx_api_passphrase", _okxPassBox);
                PutSec("bitget_api_key", _bitgetKeyBox);
                PutSec("bitget_api_secret", _bitgetSecBox);
                PutSec("bitget_api_passphrase", _bitgetPassBox);
                PutSec("gateio_api_key", _gateKeyBox);
                PutSec("gateio_api_secret", _gateSecBox);
                PutSec("kucoin_api_key", _kucoinKeyBox);
                PutSec("kucoin_api_secret", _kucoinSecBox);
                PutSec("kucoin_api_passphrase", _kucoinPassBox);
                PutSec("hyperliquid_wallet_address", _hlWalletBox);
                PutSec("hyperliquid_private_key", _hlPrivKeyBox);
                PutSec("kline_crypto_api_key", _cryptoKlineKeyBox);
                break;
            }

            case "prediction":
                cfgMap["prediction_live_provider"] = UiFactory.GetComboTag(_predProvCombo, "polymarket");
                cfgMap["prediction_auto_enabled"] = _predAutoChk.IsChecked == true;
                cfgMap["prediction_paper_capital_usd"] = ParseDbl(_predCapBox, 1000);
                cfgMap["prediction_kelly_fraction"] = ParseDbl(_predKellyBox, 0.25);
                cfgMap["prediction_min_edge_pct"] = ParseDbl(_predMinEdgeBox, 4.0);
                cfgMap["prediction_daily_loss_cap_pct"] = ParseDbl(_predDailyLossCapBox, 15.0);
                cfgMap["prediction_early_tp_prob"] = ParseDbl(_predEarlyTpBox, 0.88);
                cfgMap["prediction_risk_free_rate_pct"] = ParseDbl(_predRfRateBox, 4.5);
                cfgMap["prediction_require_clob_l2"] = _predReqClobChk.IsChecked == true;
                cfgMap["prediction_allow_mid_sl"] = _predAllowMidSlChk.IsChecked == true;
                cfgMap["prediction_short_shadow_only"] = _predShortShadowChk.IsChecked == true;
                PutSec("polymarket_private_key", _polyKeyBox);
                PutSec("polymarket_funder_address", _polyFunderBox);
                break;

            case "llm":
            {
                string prov = UiFactory.GetComboTag(_llmProvCombo, "ollama");
                cfgMap["llm_enabled"] = _llmEnabledChk.IsChecked == true;
                cfgMap["llm_provider"] = prov;
                cfgMap["llm_model"] = (_llmModelBox.Text ?? "").Trim();
                cfgMap["llm_base_url"] = (_llmUrlBox.Text ?? "").Trim();
                cfgMap["llm_cost_cap_usd"] = ParseDbl(_llmBudgetBox, 15);
                cfgMap["llm_temperature"] = ParseDbl(_llmTempBox, 0.1);
                cfgMap["llm_max_tokens"] = ParseInt(_llmTokensBox, 1024);
                cfgMap["llm_timeout_seconds"] = ParseInt(_llmTimeoutBox, 30);
                cfgMap["llm_refresh_minutes"] = ParseInt(_llmRefreshMinBox, 30);
                cfgMap["llm_max_age_minutes"] = ParseInt(_llmMaxAgeMinBox, 60);
                cfgMap["llm_news_lookback_hours"] = ParseInt(_llmLookbackBox, 48);
                cfgMap["llm_json_fallback"] = _llmJsonStrictChk.IsChecked == true;
                string secKey = GetLlmSecretKeyForProvider(prov);
                if (!string.IsNullOrEmpty(secKey)) PutSec(secKey, _llmKeyBox);
                break;
            }

            case "strategy":
            {
                string chosenStrat = UiFactory.GetComboTag(_usStrategyCombo, "allweather_hrp_dual_mom");
                if (string.IsNullOrEmpty(_lockedTradfiStrategy) || string.Equals(chosenStrat, _lockedTradfiStrategy, StringComparison.OrdinalIgnoreCase))
                    cfgMap["strategy_mode"] = chosenStrat;
                cfgMap["benchmark_symbol"] = UiFactory.GetComboTag(_benchCombo, "SPY");
                cfgMap["dynamic_universe_enabled"] = _dynPoolChk.IsChecked == true;
                cfgMap["live_unlock_all_strategies"] = _unlockAllStratChk.IsChecked == true;
                cfgMap["us_custom_universe"] = (_customPoolBox.Text ?? "").Trim();
                cfgMap["strategy_overrides"] = new Dictionary<string, object?>
                {
                    ["cta_lookback_days"] = ParseInt(_ctaLookbackBox, 20),
                    ["cta_target_vol_pct"] = ParseDbl(_ctaTargetVolBox, 15),
                    ["cta_rebalance_bars"] = ParseInt(_ctaRebalBarsBox, 8),
                    ["cta_turnover_buffer"] = ParseDbl(_ctaTurnBufBox, 0.30),
                    ["cta_corr_cluster_damping"] = ParseDbl(_ctaCorrDampBox, 0.65),
                };
                break;
            }

            case "crypto-ops":
            {
                int levVal = ParseInt(_cryptoLevBox, 3);
                cfgMap["crypto_margin_mode"] = UiFactory.GetComboTag(_cryptoMarginCombo, "isolated");
                cfgMap["crypto_paper_capital_usd"] = ParseDbl(_cryptoPaperCapBox, 10000);
                cfgMap["futures_live_cap_usd"] = ParseDbl(_futuresLiveCapBox, 100);
                cfgMap["futures_leverage"] = levVal;
                cfgMap["futures_allow_high_leverage_sandbox"] = levVal > 20;
                cfgMap["futures_max_risk_per_trade_pct"] = ParseDbl(_futuresRiskPctBox, 1.5);
                cfgMap["futures_stop_loss_pct"] = ParseDbl(_cryptoStopBox, 4.5);
                cfgMap["futures_daily_max_dd_pct"] = ParseDbl(_cryptoDailyDdBox, 5.0);
                cfgMap["crypto_breakeven_r"] = ParseDbl(_cryptoBeRBox, 1.2);
                cfgMap["crypto_trailing_atr_mult"] = ParseDbl(_cryptoTrailAtrBox, 2.2);
                cfgMap["crypto_maker_only_entry"] = _cryptoMakerOnlyChk.IsChecked == true;
                cfgMap["crypto_ws_fast_mode"] = _cryptoWsFastChk.IsChecked == true;
                break;
            }

            case "agent-hub":
                cfgMap["agent_require_human_approval"] = _agentConfirmChk.IsChecked == true;
                break;

            case "risk":
                cfgMap["paper_capital_usd"] = ParseDbl(_riskCapitalBox, 10000);
                cfgMap["risk_overrides"] = new Dictionary<string, object?>
                {
                    ["max_positions"] = ParseInt(_riskMaxPosBox, 3),
                    ["max_position_pct"] = ParseDbl(_riskMaxPosPctBox, 0.58),
                    ["stop_loss_pct"] = ParseDbl(_riskStopLossBox, 0.085),
                    ["daily_loss_limit_pct"] = ParseDbl(_riskDailyLossBox, 0.08),
                    ["max_orders_per_day"] = ParseInt(_riskMaxOrdersDayBox, 0),
                    ["loop_seconds"] = ParseInt(_riskLoopSecBox, 60),
                    ["max_spread_bps"] = ParseDbl(_riskMaxSpreadBox, 45),
                    ["limit_offset_bps"] = ParseDbl(_riskLimitOffsetBox, 5),
                    ["max_limit_deviation_pct"] = ParseDbl(_riskMaxLimitDevBox, 0.5),
                    ["max_quote_age_sec"] = ParseInt(_riskMaxQuoteAgeBox, 45),
                    ["stale_quote_cycles"] = ParseInt(_riskStaleCyclesBox, 2),
                    ["order_tif"] = UiFactory.GetComboTag(_riskTifCombo, "DAY"),
                    ["unfilled_cancel_cycles"] = ParseInt(_riskCancelCyclesBox, 2),
                    ["paper_fee_bps"] = ParseDbl(_riskPaperFeeBox, 0),
                    ["paper_slippage_bps"] = ParseDbl(_riskPaperSlipBox, 0),
                    ["extended_max_spread_bps"] = ParseDbl(_riskExtSpreadBox, 35),
                    ["overnight_max_spread_bps"] = ParseDbl(_riskOvernightSpreadBox, 50),
                    ["extended_position_scale"] = ParseDbl(_riskExtPosScaleBox, 0.75),
                    ["overnight_position_scale"] = ParseDbl(_riskOvernightPosScaleBox, 0.50),
                    ["extended_limit_offset_bps"] = ParseDbl(_riskExtLimitOffBox, 2),
                    ["extended_auction_buffer"] = _riskExtAuctionBufChk.IsChecked == true,
                };
                break;

            case "alerts":
                cfgMap["webhook_enabled"] = _webhookEnabledChk.IsChecked == true;
                PutSec("alert_webhook_url", _webhookUrlBox);
                break;

            case "engine":
                cfgMap["cloud_executor_enabled"] = _cloudEnabledChk.IsChecked == true;
                cfgMap["cloud_executor_url"] = (_cloudUrlBox.Text ?? "").Trim();
                PutSec("cloud_executor_secret", _cloudTokenBox);
                break;

            case "developer":
                cfgMap["dashboard_port"] = ParseInt(_dashPortBox, 8770);
                cfgMap["http_proxy_url"] = (_proxyBox.Text ?? "").Trim();
                cfgMap["api_timeout_seconds"] = ParseInt(_apiTimeoutBox, 15);
                cfgMap["api_max_retries"] = ParseInt(_apiRetriesBox, 3);
                cfgMap["cli_language"] = UiFactory.GetComboTag(_cliLangCombo, "zh-CN");
                cfgMap["dry_run_orders"] = _dryRunChk.IsChecked == true;
                cfgMap["debug_trace_payloads"] = _debugTraceChk.IsChecked == true;
                break;

            case "about":
                cfgMap["github_update_repo"] = (_ghRepoBox.Text ?? "").Trim();
                cfgMap["github_update_branch"] = (_ghBranchBox.Text ?? "").Trim();
                cfgMap["github_update_poll_minutes"] = ParseInt(_ghPollMinBox, 30);
                cfgMap["github_update_enabled"] = _ghUpdEnabledChk.IsChecked == true;
                cfgMap["github_update_notify"] = _ghUpdNotifyChk.IsChecked == true;
                PutSec("github_update_token", _ghTokenBox);
                break;

            default:
                return;
        }

        await SaveScopedPatchAsync(cfgMap, secrets.Count > 0 ? secrets : null, "设置已自动加密保存");
        if (_currentKey == "llm" && secrets.Count > 0)
        {
            _llmKeyBox.Text = "";
            foreach (var k in secrets.Keys) _savedSecretsPresence[k] = true;
            ApplyLlmProviderDefaults(UiFactory.GetComboTag(_llmProvCombo, "ollama"), overwriteModel: false);
        }
    }

    private async Task SaveScopedPatchAsync(Dictionary<string, object?> cfgMap, Dictionary<string, string>? secrets, string okMsg)
    {
        if (_saving) return;
        _saving = true;
        try
        {
            object payload = secrets != null && secrets.Count > 0 ? new { config = cfgMap, secrets } : new { config = cfgMap };
            var res = await _host.Api.PostAsync("/api/settings", payload);
            if (res.Ok)
            {
                _host.Notify(okMsg);
            }
            else
            {
                _host.Notify($"保存失败：{res.Error}", isError: true);
            }
        }
        catch (Exception ex)
        {
            _host.Notify($"保存异常：{ex.Message}", isError: true);
        }
        finally { _saving = false; }
    }

    private static string GetLlmSecretKeyForProvider(string provider) => provider.ToLowerInvariant() switch
    {
        "deepseek" => "deepseek_api_key",
        "openai" => "openai_api_key",
        "gemini" => "gemini_api_key",
        "openrouter" => "openrouter_api_key",
        "qwen" => "qwen_api_key",
        "siliconflow" => "siliconflow_api_key",
        "custom" => "custom_llm_api_key",
        _ => string.Empty,
    };

    /// <summary>优先动态读取后端 /api/settings 返回的最新 2026 llm_presets（含 Gemini 4 Neon / GPT-6.2 Astra / DeepSeek V4 Pro / Claude 5.5 / Qwen4），离线兜底同步最新清单。</summary>
    private (string DefaultModel, string DefaultUrl, string[] Models, string CostHint, string MaskedKey) GetLlmPresetInfo(string provider)
    {
        string key = (provider ?? "ollama").Trim().ToLowerInvariant();
        if (_lastSettingsSnapshot.ValueKind == JsonValueKind.Object)
        {
            var lp = _lastSettingsSnapshot.GetObj("llm_presets").GetObj(key);
            if (lp.ValueKind == JsonValueKind.Object)
            {
                string defM = lp.GetStr("default_model");
                string defU = lp.GetStr("base_url");
                var models = lp.GetArr("recommended_models")
                    .Select(x => x.ValueKind == JsonValueKind.String ? (x.GetString() ?? "") : x.ToString())
                    .Where(x => !string.IsNullOrWhiteSpace(x))
                    .ToArray();
                string hint = lp.GetObj("guide").GetStr("cost_hint");
                var ks = lp.GetObj("key_status");
                string masked = ks.ValueKind == JsonValueKind.Object && ks.GetBool("configured")
                    ? $"{ks.GetStr("masked")} ({ks.GetStr("source")})"
                    : "";
                if (!string.IsNullOrWhiteSpace(defM) || models.Length > 0)
                    return (defM, defU, models, hint, masked);
            }
        }
        return key switch
        {
            "ollama" => ("qwen3.5:9b", "http://127.0.0.1:11434/v1/chat/completions", ["qwen3.5:9b", "qwen3.8:27b", "qwen3.6:27b"], "本机零费用无限推理", ""),
            "deepseek" => ("deepseek-flash", "https://api.deepseek.com/v1/chat/completions", ["deepseek-flash", "deepseek-v4-pro"], "DeepSeek V4 官方直连", ""),
            "openai" => ("gpt-6-luna", "https://api.openai.com/v1/chat/completions", ["gpt-6-luna", "gpt-6.1-terra", "gpt-6.2-sol", "gpt-6.2-astra"], "OpenAI GPT-6 旗舰系列", ""),
            "gemini" => ("gemini-3.8-flash", "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions", ["gemini-3.8-flash", "gemini-3.5-flash-lite", "gemini-4-hydrogen", "gemini-4-neon"], "Google Gemini 3.8 / 4 Neon 旗舰系列", ""),
            "openrouter" => ("anthropic/claude-haiku-5.5", "https://openrouter.ai/api/v1/chat/completions", ["anthropic/claude-haiku-5.5", "anthropic/claude-sonnet-5.5", "anthropic/claude-fable-5.2", "anthropic/claude-opus-5.5", "openai/gpt-6.2-astra"], "Claude 5.5 / GPT-6.2 聚合网关", ""),
            "qwen" => ("qwen3.8-flash", "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions", ["qwen3.8-flash", "qwen3.7-plus", "qwen3.8-max", "qwen4-max"], "阿里百炼 Qwen3.8 / Qwen4 系列", ""),
            "siliconflow" => ("deepseek-ai/DeepSeek-V4.1-Flash", "https://api.siliconflow.cn/v1/chat/completions", ["deepseek-ai/DeepSeek-V4.1-Flash", "deepseek-ai/DeepSeek-V4-Pro", "Qwen/Qwen3.8-27B"], "硅基流动 DeepSeek-V4.1 系列", ""),
            _ => ("", "https://your-openai-compatible-host/v1/chat/completions", Array.Empty<string>(), "自定义 OpenAI 兼容网关", ""),
        };
    }

    private void ApplyLlmProviderDefaults(string provider, bool overwriteModel)
    {
        var (defModel, defUrl, _, costHint, maskedKey) = GetLlmPresetInfo(provider);
        if (overwriteModel)
        {
            _llmModelBox.Text = defModel;
            _llmUrlBox.Text = "";
        }
        _llmUrlBox.Watermark = $"留空自动路由：{defUrl}";
        string secKey = GetLlmSecretKeyForProvider(provider);
        string suffix = string.IsNullOrWhiteSpace(costHint) ? "" : $" · {costHint}";
        if (string.IsNullOrEmpty(secKey))
        {
            _llmKeyStateTxt.Text = $"当前选择 Ollama 本地免费模型，无需 API Key{suffix}";
            _llmKeyStateTxt.Foreground = UiFactory.ResBrush("GainBrush", "#22C55E");
        }
        else
        {
            bool saved = !string.IsNullOrEmpty(maskedKey) || (_savedSecretsPresence.TryGetValue(secKey, out var ok) && ok);
            _llmKeyStateTxt.Text = saved
                ? $"✓ {provider.ToUpperInvariant()} 密钥已就绪 {(string.IsNullOrEmpty(maskedKey) ? $"({secKey})" : maskedKey)}{suffix}"
                : $"未配置 {provider.ToUpperInvariant()} 密钥（将加密保存至 {secKey}）{suffix}";
            _llmKeyStateTxt.Foreground = UiFactory.ResBrush(saved ? "GainBrush" : "WarnBrush", saved ? "#22C55E" : "#F59E0B");
        }
        RebuildLlmModelChips(provider);
    }

    private void RebuildLlmModelChips(string provider)
    {
        _llmModelChipsWrap.Children.Clear();
        var (_, _, models, _, _) = GetLlmPresetInfo(provider);
        foreach (var mdl in models)
        {
            string cm = mdl;
            var mb = new Button { Content = cm, Classes = { "ghost" }, Padding = new Thickness(9, 3), FontSize = 11, Margin = new Thickness(0, 0, 6, 4), Tag = "keep_locale" };
            mb.Click += (_, _) => { _llmModelBox.Text = cm; ScheduleAutoSave(); };
            _llmModelChipsWrap.Children.Add(mb);
        }
    }

    private async Task BrowseLocalPyStrategyAsync()
    {
        var top = TopLevel.GetTopLevel(this);
        if (top?.StorageProvider == null) return;
        var files = await top.StorageProvider.OpenFilePickerAsync(new FilePickerOpenOptions
        {
            Title = "选择第三方或自定义 Python (.py) 策略文件",
            AllowMultiple = false,
            FileTypeFilter = [new FilePickerFileType("Python 策略脚本") { Patterns = ["*.py"] }],
        });
        if (files == null || files.Count == 0) return;
        try
        {
            await using var stream = await files[0].OpenReadAsync();
            using var reader = new StreamReader(stream);
            _customPyNameBox.Text = files[0].Name;
            _customPyCodeBox.Text = await reader.ReadToEndAsync();
            _host.Toast($"已载入本地策略文件 {files[0].Name}，请点击「AST 6 关沙箱校验并导入」完成审计注册", "ok");
        }
        catch (Exception ex)
        {
            _host.Notify($"读取文件失败：{ex.Message}", true);
        }
    }

    private async Task LoadSchwabTokenHealthAsync()
    {
        var res = await _host.Api.GetAsync("/api/status?venue=schwab", suppressAuthEvent: true, timeoutSec: 12);
        if (!res.Ok) return;
        var th = res.Data.GetObj("system").GetObj("schwab_token_health");
        if (th.ValueKind != JsonValueKind.Object) return;

        bool configured = th.GetBool("configured");
        bool needsReauth = th.GetBool("needs_reauth");
        double hrs = th.GetDbl("hours_remaining");
        double ttlDays = th.GetDbl("ttl_days", 7);
        double maxHrs = Math.Max(24, ttlDays * 24.0);
        string expUtc = th.GetStr("expires_utc");
        string expLocal = expUtc;
        if (DateTimeOffset.TryParse(expUtc, out var dto))
            expLocal = dto.ToLocalTime().ToString("yyyy-MM-dd HH:mm");

        _schwabTokenProg.Maximum = maxHrs;
        if (!configured)
        {
            _schwabTokenStatusTxt.Text = "尚未完成嘉信 OAuth2 首次授权（每 7 天需重新授权一次）";
            _schwabTokenStatusTxt.Foreground = UiFactory.ResBrush("WarnBrush", "#F59E0B");
            _schwabTokenCountdownTxt.Text = "未授权 · 0 / 7 天";
            _schwabTokenProg.Value = 0;
            return;
        }

        int days = (int)(Math.Max(0, hrs) / 24.0);
        double remH = Math.Max(0, hrs) - days * 24.0;
        _schwabTokenProg.Value = Math.Clamp(hrs, 0, maxHrs);
        if (needsReauth || hrs <= 0)
        {
            _schwabTokenStatusTxt.Text = "嘉信 7 天 OAuth2 令牌已过期或即将失效，请立即重新授权";
            _schwabTokenStatusTxt.Foreground = UiFactory.ResBrush("LossBrush", "#EF4444");
            _schwabTokenProg.Foreground = new SolidColorBrush(Color.Parse("#EF4444"));
            _schwabTokenCountdownTxt.Text = $"剩余 {days} 天 {remH:F1} 小时 · 到期时间 {expLocal}（周期 {ttlDays:0} 天）";
            if (_schwabReauthRemindChk.IsChecked == true)
                _host.PushAlert("嘉信 7 天令牌需重新授权", $"当前剩余 {days} 天 {remH:F1} 小时（到期 {expLocal}），请前往美股券商设置续期。", "risk", "warn", "schwab:reauth");
        }
        else if (hrs <= 24)
        {
            _schwabTokenStatusTxt.Text = "嘉信 OAuth2 令牌剩余不足 24 小时，建议提前续期 7 天";
            _schwabTokenStatusTxt.Foreground = UiFactory.ResBrush("WarnBrush", "#F59E0B");
            _schwabTokenProg.Foreground = new SolidColorBrush(Color.Parse("#F59E0B"));
            _schwabTokenCountdownTxt.Text = $"剩余 {days} 天 {remH:F1} 小时 · 到期时间 {expLocal}（周期 {ttlDays:0} 天）";
        }
        else
        {
            _schwabTokenStatusTxt.Text = "✓ 嘉信 OAuth2 7 天令牌有效在线（自动维护盘中与 23h 行情）";
            _schwabTokenStatusTxt.Foreground = UiFactory.ResBrush("GainBrush", "#22C55E");
            _schwabTokenProg.Foreground = new SolidColorBrush(Color.Parse("#00A0DF"));
            _schwabTokenCountdownTxt.Text = $"剩余 {days} 天 {remH:F1} 小时 · 到期时间 {expLocal}（每 {ttlDays:0} 天需重新授权）";
        }
    }

    private async Task TestLlmWithCurrentFormAsync()
    {
        string prov = UiFactory.GetComboTag(_llmProvCombo, "ollama");
        var payload = new Dictionary<string, object?>
        {
            ["config"] = new Dictionary<string, object?>
            {
                ["llm_provider"] = prov,
                ["llm_model"] = (_llmModelBox.Text ?? "").Trim(),
                ["llm_base_url"] = (_llmUrlBox.Text ?? "").Trim(),
                ["llm_enabled"] = true,
                ["llm_cost_cap_usd"] = ParseDbl(_llmBudgetBox, 15),
            },
        };
        string rawKey = (_llmKeyBox.Text ?? "").Trim();
        if (!string.IsNullOrEmpty(rawKey)) payload["api_key"] = rawKey;
        await _host.RunBusyAsync($"实测 {prov.ToUpperInvariant()} 大模型连通…", async () =>
        {
            var res = await _host.Api.PostAsync("/api/test-llm", payload, timeoutSec: 45);
            string msg = res.Data.ValueKind == JsonValueKind.Object ? res.Data.GetStr("message", "error") : res.Error;
            _host.Notify(res.Ok ? (string.IsNullOrEmpty(msg) ? $"{prov} 连通正常" : msg) : $"连通失败：{msg}", !res.Ok);
        });
    }

    private async Task LoadCustomStrategyTemplateAsync()
    {
        var res = await _host.Api.GetAsync("/api/strategies/custom/template");
        if (res.Ok)
        {
            _customPyCodeBox.Text = res.Data.GetStr("code", "template");
            string fn = res.Data.GetStr("filename");
            if (!string.IsNullOrEmpty(fn)) _customPyNameBox.Text = fn;
            _host.Toast("已载入官方自定义策略模板", "ok");
        }
        else _host.Notify($"载入模板失败：{res.Error}", true);
    }

    private async Task UploadCustomStrategyAsync()
    {
        string fn = (_customPyNameBox.Text ?? "").Trim();
        string code = _customPyCodeBox.Text ?? "";
        if (string.IsNullOrWhiteSpace(fn) || string.IsNullOrWhiteSpace(code))
        {
            _host.Notify("请先填写文件名并输入或载入 .py 策略源码", true);
            return;
        }
        await _host.RunBusyAsync("执行 6 关 AST 安全沙箱审计…", async () =>
        {
            var res = await _host.Api.PostAsync("/api/strategies/custom/upload", new { filename = fn, code });
            _customAstResultSp.Children.Clear();
            if (res.Data.ValueKind == JsonValueKind.Object)
            {
                foreach (var g in res.Data.GetArr("gates", "checks", "audit_gates"))
                {
                    bool passed = g.GetBool(false, "passed", "ok");
                    string name = g.GetStr("name", "gate", "title");
                    string detail = g.GetStr("detail", "message");
                    var row = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8 };
                    row.Children.Add(UiFactory.Badge(passed ? "PASS" : "BLOCK", out _, passed ? "#22C55E" : "#EF4444", passed ? "#2222C55E" : "#22EF4444"));
                    row.Children.Add(new TextBlock { Text = $"{name}：{detail}", FontSize = 11.5, VerticalAlignment = VerticalAlignment.Center, TextWrapping = TextWrapping.Wrap });
                    _customAstResultSp.Children.Add(row);
                }
            }
            _host.Notify(res.Ok ? $"策略 {fn} 已通过 6 关 AST 审计并注册" : $"审计未通过：{res.Error}", !res.Ok);
            if (res.Ok) await LoadStrategiesCatalogAsync();
        });
    }

    private async Task LoadStrategiesCatalogAsync()
    {
        _strategyCatalogSp.Children.Clear();
        var tAll = _host.Api.GetAsync("/api/strategies");
        var tCus = _host.Api.GetAsync("/api/strategies/custom");
        await Task.WhenAll(tAll, tCus);
        _strategiesLoaded = true;

        var items = new List<(string Id, string Name, string Desc, bool IsCustom)>();
        if (tAll.Result.Ok)
        {
            foreach (var s in tAll.Result.Data.GetArr("strategies", "items"))
                items.Add((s.GetStr("id", "key"), s.GetStr("name", "label", "id"), s.GetStr("description", "summary"), s.GetBool(false, "is_custom", "custom")));
        }
        if (tCus.Result.Ok)
        {
            foreach (var c in tCus.Result.Data.GetArr("strategies", "items"))
            {
                string cid = c.GetStr("id", "strategy_id");
                if (items.All(x => !string.Equals(x.Id, cid, StringComparison.OrdinalIgnoreCase)))
                    items.Add((cid, c.GetStr("name", "id"), c.GetStr("description", "summary"), true));
            }
        }

        if (items.Count == 0)
        {
            _strategyCatalogSp.Children.Add(new TextBlock { Text = "暂无已注册策略目录数据", FontSize = 11.5, Classes = { "muted" } });
            return;
        }

        foreach (var it in items.Take(20))
        {
            var row = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), ColumnSpacing = 8 };
            var left = new StackPanel { Spacing = 2 };
            var head = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 6, VerticalAlignment = VerticalAlignment.Center };
            head.Children.Add(new TextBlock { Text = it.Name, FontSize = 12.5, FontWeight = FontWeight.SemiBold });
            head.Children.Add(UiFactory.Badge(it.IsCustom ? "自定义 .py" : "内置数学", out _, it.IsCustom ? "#A78BFA" : "#38BDF8", it.IsCustom ? "#22A78BFA" : "#2238BDF8"));
            left.Children.Add(head);
            if (!string.IsNullOrWhiteSpace(it.Desc))
                left.Children.Add(new TextBlock { Text = it.Desc, FontSize = 11, Classes = { "muted" }, TextTrimming = TextTrimming.CharacterEllipsis });

            var right = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 6, VerticalAlignment = VerticalAlignment.Center };
            if (it.IsCustom)
            {
                string capId = it.Id;
                var bSrc = new Button { Content = "源码", Classes = { "ghost" }, Padding = new Thickness(8, 3), FontSize = 11 };
                bSrc.Click += async (_, _) =>
                {
                    var sr = await _host.Api.GetAsync($"/api/strategies/custom/source?id={Uri.EscapeDataString(capId)}");
                    if (sr.Ok) _host.ShowCode($"自定义策略源码 · {capId}", sr.Data.GetStr("code", "source"));
                };
                var bDel = new Button { Content = "删除", Classes = { "danger" }, Padding = new Thickness(8, 3), FontSize = 11 };
                bDel.Click += async (_, _) =>
                {
                    var dr = await _host.Api.PostAsync("/api/strategies/custom/delete", new { strategy_id = capId });
                    _host.Notify(dr.Ok ? $"已删除自定义策略 {capId}" : dr.Error, !dr.Ok);
                    if (dr.Ok) await LoadStrategiesCatalogAsync();
                };
                right.Children.Add(bSrc); right.Children.Add(bDel);
            }
            Grid.SetColumn(left, 0); Grid.SetColumn(right, 1);
            row.Children.Add(left); row.Children.Add(right);
            var card = new Border { Classes = { "card" }, Padding = new Thickness(11, 8), Child = row };
            _strategyCatalogSp.Children.Add(card);
        }
    }

    private async Task ClearSecretAsync(string secretKey, string label)
    {
        var res = await _host.Api.PostAsync("/api/settings", new { clear_secrets = new[] { secretKey } });
        _host.Notify(res.Ok ? $"已清除 {label}" : res.Error, !res.Ok);
    }

    private async Task StartSchwabOauthAsync()
    {
        await _host.RunBusyAsync("生成嘉信 OAuth2 授权链接…", async () =>
        {
            var res = await _host.Api.PostAsync("/api/schwab/oauth/start", new
            {
                client_id = (_schwabKeyBox.Text ?? "").Trim(),
                client_secret = (_schwabSecBox.Text ?? "").Trim(),
                callback_url = (_schwabCbBox.Text ?? "").Trim(),
            });
            if (res.Ok)
            {
                _schwabOauthSessionId = res.Data.GetStr("session_id");
                string url = res.Data.GetStr("authorization_url", "auth_url", "url");
                if (!string.IsNullOrEmpty(url)) OpenUrl(url);
                _host.Notify("已打开嘉信登录页，登录完成后请粘贴回调 URL");
            }
            else _host.Notify($"生成失败：{res.Error}", true);
        });
    }

    private async Task CompleteSchwabOauthAsync()
    {
        string cbUrl = (_schwabOauthRespBox.Text ?? "").Trim();
        if (string.IsNullOrEmpty(_schwabOauthSessionId)) { _host.Notify("请先点击「1. 生成并打开嘉信登录页」获取授权会话", true); return; }
        if (string.IsNullOrEmpty(cbUrl)) { _host.Notify("请先粘贴浏览器回调完整 URL", true); return; }
        await _host.RunBusyAsync("校验嘉信授权码…", async () =>
        {
            var res = await _host.Api.PostAsync("/api/schwab/oauth/complete", new
            {
                session_id = _schwabOauthSessionId,
                callback_url = cbUrl,
                verify_connectivity = true,
            });
            _host.Notify(res.Ok ? "嘉信 OAuth2 授权成功并已落库加密" : $"授权失败：{res.Error}", !res.Ok);
            if (res.Ok)
            {
                _schwabOauthSessionId = "";
                await LoadSchwabTokenHealthAsync();
            }
        });
    }

    private async Task ProbeBinancePredAsync()
    {
        await _host.RunBusyAsync("探测币安预测钱包与市场…", async () =>
        {
            var res = await _host.Api.PostAsync("/api/prediction/binance/probe", new { });
            _predBnProbeTxt.Text = res.Ok
                ? JsonSerializer.Serialize(res.Data, new JsonSerializerOptions { WriteIndented = true })
                : $"探测失败：{res.Error}";
        });
    }

    private async Task RunNetBenchAsync()
    {
        await _host.RunBusyAsync("实测 5 大市场延迟中…", async () =>
        {
            var res = await _host.Api.PostAsync("/api/cloud/net-bench", new { });
            if (res.Ok)
            {
                _netBenchResultTxt.Text = JsonSerializer.Serialize(res.Data, new JsonSerializerOptions { WriteIndented = true });
            }
            else
            {
                var sw = Stopwatch.StartNew();
                bool ok = await BackendHostService.ProbeHealthAsync();
                sw.Stop();
                _netBenchResultTxt.Text = $"本地引擎回环：{(ok ? $"{sw.ElapsedMilliseconds} ms" : "离线")}（若需跨区实测请确认网络直连或代理可用）";
            }
        });
    }

    private async Task RunSecurityAuditAsync()
    {
        await _host.RunBusyAsync("执行系统安全审计…", async () =>
        {
            var res = await _host.Api.PostAsync("/api/security/audit-verify", new { check_network_clock = false });
            _secAuditTxt.Text = res.Ok
                ? JsonSerializer.Serialize(res.Data, new JsonSerializerOptions { WriteIndented = true })
                : $"安全审计失败：{res.Error}";
        });
    }

    private void RenderAgentMcpPreview()
    {
        string clientId = UiFactory.GetComboTag(_ahClientCombo, "claude_desktop");
        bool allowWrite = _ahAllowWriteChk.IsChecked == true;
        if (_lastAgentOverview.ValueKind == JsonValueKind.Object)
        {
            foreach (var c in _lastAgentOverview.GetArr("clients"))
            {
                if (string.Equals(c.GetStr("id"), clientId, StringComparison.OrdinalIgnoreCase))
                {
                    string hint = c.GetStr("config_path_hint");
                    bool detected = c.GetBool("detected_on_path");
                    _ahClientHintTxt.Text = $"{(detected ? "✓ 本机已检测到该客户端" : "未在 PATH 检测到")} · 配置路径提示：{hint}";
                    var cfgEl = allowWrite ? c.GetObj("config_paper_write") : c.GetObj("config_readonly");
                    if (cfgEl.ValueKind == JsonValueKind.Object)
                    {
                        _ahConfigPreBox.Text = JsonSerializer.Serialize(cfgEl, new JsonSerializerOptions { WriteIndented = true });
                        return;
                    }
                    string cfgStr = allowWrite ? c.GetStr("config_paper_write") : c.GetStr("config_readonly");
                    if (!string.IsNullOrEmpty(cfgStr)) { _ahConfigPreBox.Text = cfgStr; return; }
                }
            }
        }
        _ahConfigPreBox.Text = $$"""
        {
          "mcpServers": {
            "prismquant": {
              "command": "python",
              "args": ["-m", "quant_system", "mcp"{{(allowWrite ? ", \"--allow-paper-write\"" : "")}}]
            }
          }
        }
        """;
    }

    private async Task ExportAgentSkillAsync(string clientId)
    {
        await _host.RunBusyAsync("导出 Agent SKILL.md 与配置包…", async () =>
        {
            var res = await _host.Api.PostAsync("/api/agent-hub/export-skill", new
            {
                client = clientId,
                allow_paper_write = _ahAllowWriteChk.IsChecked == true,
            });
            _host.Notify(res.Ok ? $"已成功导出 SKILL.md ({clientId})" : $"导出失败：{res.Error}", !res.Ok);
        });
    }

    private async Task RunComputeBenchmarkAsync()
    {
        await _host.RunBusyAsync("执行本地 CPU / GPU 算力基准压测…", async () =>
        {
            var res = await _host.Api.PostAsync("/api/compute/benchmark", new { });
            if (res.Ok)
            {
                _ahHwDetailTxt.Text = $"算力压测完成：{JsonSerializer.Serialize(res.Data)}";
                _host.Notify("算力基准压测完成");
                await LoadAgentHubAsync();
            }
            else _host.Notify($"压测失败：{res.Error}", true);
        });
    }

    private async Task ScaffoldPluginAsync()
    {
        string name = (_ahScaffNameBox.Text ?? "").Trim();
        if (string.IsNullOrEmpty(name)) { _host.Notify("请先输入插件名称", true); return; }
        string kind = UiFactory.GetComboTag(_ahScaffKindCombo, "factor");
        var res = await _host.Api.PostAsync("/api/harness/plugins/scaffold", new
        {
            name,
            kind,
            author = "desktop",
            description = (_ahScaffDescBox.Text ?? "").Trim(),
        });
        _host.Notify(res.Ok ? $"已生成 {kind} 插件脚手架：{name}" : $"生成失败：{res.Error}", !res.Ok);
        if (res.Ok) await LoadAgentHubAsync();
    }

    private async Task RunAgentToolAsync()
    {
        string tool = UiFactory.GetComboTag(_ahToolCombo, "");
        if (string.IsNullOrEmpty(tool)) { _host.Notify("请先选择 MCP 只读工具", true); return; }
        await _host.RunBusyAsync($"试跑 MCP 工具 {tool}…", async () =>
        {
            object argsObj = new { };
            try { argsObj = JsonSerializer.Deserialize<JsonElement>(_ahToolArgsBox.Text ?? "{}"); } catch { }
            var res = await _host.Api.PostAsync("/api/agent-hub/invoke-tool", new { tool, arguments = argsObj });
            _ahToolOutTxt.Text = res.Ok
                ? JsonSerializer.Serialize(res.Data, new JsonSerializerOptions { WriteIndented = true })
                : $"调用失败：{res.Error}";
        });
    }

    private async Task DecideAgentProposalAsync(string proposalId, bool approve)
    {
        var res = await _host.Api.PostAsync("/api/agent-hub/proposals/decide", new
        {
            proposal_id = proposalId,
            approve,
            note = approve ? "Desktop approved" : "Desktop rejected",
        });
        _host.Notify(res.Ok ? (approve ? $"已批准提案 {proposalId}" : $"已驳回提案 {proposalId}") : res.Error, !res.Ok);
        await LoadAgentHubAsync();
    }

    private void RenderDevParamGroup()
    {
        foreach (var (k, b) in _devParamGrpBtns)
            UiFactory.SetExclusiveClass(b, "primary", "ghost", string.Equals(k, _activeDevParamGroup, StringComparison.OrdinalIgnoreCase));

        _devParamListSp.Children.Clear();
        _devParamInputs.Clear();
        if (_lastSettingsSnapshot.ValueKind != JsonValueKind.Object)
        {
            _devParamListSp.Children.Add(new TextBlock { Text = "等待加载 69 项参数定义…", FontSize = 11.5, Classes = { "muted" } });
            return;
        }

        string q = (_devParamSearchBox.Text ?? "").Trim();
        var resolved = _lastSettingsSnapshot.GetObj("resolved_param_groups").GetObj(_activeDevParamGroup);
        int shown = 0;

        // 后端 param_specs 为 JSON Object (dict: key -> spec)，同时向下兼容数组格式
        var specEntries = new List<(string Key, JsonElement Spec)>();
        var specsObj = _lastSettingsSnapshot.GetObj("param_specs");
        if (specsObj.ValueKind == JsonValueKind.Object)
        {
            foreach (var kv in specsObj.EnumerateObject())
                if (kv.Value.ValueKind == JsonValueKind.Object)
                    specEntries.Add((kv.Name, kv.Value));
        }
        else
        {
            foreach (var sp in _lastSettingsSnapshot.GetArr("param_specs"))
                specEntries.Add((sp.GetStr("key"), sp));
        }

        foreach (var (key, sp) in specEntries)
        {
            string grp = sp.GetStr("group");
            if (!string.Equals(grp, _activeDevParamGroup, StringComparison.OrdinalIgnoreCase)) continue;
            string label = sp.GetStr("label", "title");
            if (string.IsNullOrWhiteSpace(label)) label = key;
            string desc = sp.GetStr("desc", "description");
            string pType = sp.GetStr("type").ToLowerInvariant();
            if (!string.IsNullOrEmpty(q) && !key.Contains(q, StringComparison.OrdinalIgnoreCase) && !label.Contains(q, StringComparison.OrdinalIgnoreCase) && !desc.Contains(q, StringComparison.OrdinalIgnoreCase))
                continue;

            shown++;
            Control input;
            if (pType is "bool" or "boolean")
            {
                bool curB = resolved.ValueKind == JsonValueKind.Object ? resolved.GetBool(sp.GetBool("default"), key) : sp.GetBool("default");
                input = UiFactory.MakeToggle("开启", "关闭", curB);
            }
            else
            {
                string curV = resolved.ValueKind == JsonValueKind.Object && resolved.TryProp(key, out var rv) ? rv.ToString() : sp.GetStr("default");
                var tb = UiFactory.MakeInput(curV, 128, mono: true);
                tb.Text = curV;
                input = tb;
            }
            _devParamInputs[key] = (grp, pType, input);

            string rangeHint = (sp.TryProp("min", out var mn) && sp.TryProp("max", out var mx))
                ? $"  [{mn} ~ {mx} · 默认 {sp.GetStr("default")}]"
                : "";
            var row = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), ColumnSpacing = 12 };
            var left = new StackPanel { Spacing = 2, VerticalAlignment = VerticalAlignment.Center };
            var h = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 6, VerticalAlignment = VerticalAlignment.Center };
            h.Children.Add(new TextBlock { Text = label, FontSize = 12, FontWeight = FontWeight.SemiBold });
            h.Children.Add(new TextBlock { Text = key + rangeHint, FontSize = 10.5, Classes = { "caption", "mono" }, Tag = "keep_locale" });
            left.Children.Add(h);
            if (!string.IsNullOrWhiteSpace(desc))
                left.Children.Add(new TextBlock { Text = desc, FontSize = 10.5, Classes = { "muted" }, TextWrapping = TextWrapping.Wrap });
            Grid.SetColumn(left, 0); Grid.SetColumn(input, 1);
            row.Children.Add(left); row.Children.Add(input);
            _devParamListSp.Children.Add(new Border { Classes = { "card" }, Padding = new Thickness(11, 7), Child = row });
        }

        if (shown == 0)
            _devParamListSp.Children.Add(new TextBlock { Text = "当前分组无匹配参数项", FontSize = 11.5, Classes = { "muted" }, Margin = new Thickness(4, 10) });
    }

    private async Task SaveActiveDevParamGroupAsync()
    {
        var grpValues = new Dictionary<string, object?>();
        foreach (var (k, info) in _devParamInputs)
        {
            if (info.Input is ToggleSwitch tg) grpValues[k] = tg.IsChecked == true;
            else if (info.Input is TextBox tb)
            {
                string raw = (tb.Text ?? "").Trim();
                if (info.Type is "int" or "integer" && int.TryParse(raw, out int iv)) grpValues[k] = iv;
                else if (info.Type is "float" or "number" or "double" && double.TryParse(raw, System.Globalization.NumberStyles.Float, System.Globalization.CultureInfo.InvariantCulture, out double dv)) grpValues[k] = dv;
                else grpValues[k] = raw;
            }
        }
        var cfgPatch = _activeDevParamGroup == "llm"
            ? grpValues
            : new Dictionary<string, object?> { [$"{_activeDevParamGroup}_overrides"] = grpValues };
        await SaveScopedPatchAsync(cfgPatch, null, $"已保存 {_activeDevParamGroup} 分组 {grpValues.Count} 项参数");
        _loadedOnce = false;
        await RefreshAsync(true);
    }

    private async Task ResetActiveDevParamGroupAsync()
    {
        var res = await _host.Api.PostAsync("/api/settings", new { reset_param_group = _activeDevParamGroup, config = new { } });
        _host.Notify(res.Ok ? $"已还原 {_activeDevParamGroup} 分组为出厂默认值" : res.Error, !res.Ok);
        if (res.Ok) { _loadedOnce = false; await RefreshAsync(true); }
    }

    private void RenderDevRuntimeEnv()
    {
        _devEnvGridSp.Children.Clear();
        _devEnvGridSp.Children.Add(new TextBlock { Text = "运行环境与工作区路径透视", FontSize = 12, FontWeight = FontWeight.SemiBold, Margin = new Thickness(0, 0, 0, 4) });
        var env = _lastSettingsSnapshot.ValueKind == JsonValueKind.Object ? _lastSettingsSnapshot.GetObj("runtime_env") : default;
        if (env.ValueKind != JsonValueKind.Object)
        {
            _devEnvGridSp.Children.Add(new TextBlock { Text = $"工作台二进制：{AppContext.BaseDirectory} · 后端接口：http://127.0.0.1:8770", FontSize = 11, Classes = { "mono", "muted" }, TextWrapping = TextWrapping.Wrap });
            return;
        }
        foreach (var kv in env.EnumerateObject().Take(12))
        {
            var g = new Grid { ColumnDefinitions = new ColumnDefinitions("190,*"), ColumnSpacing = 8 };
            g.Children.Add(new TextBlock { Text = kv.Name, FontSize = 11, Classes = { "muted", "mono" }, Tag = "keep_locale" });
            var vTxt = new TextBlock { Text = kv.Value.ToString(), FontSize = 11, Classes = { "mono" }, TextWrapping = TextWrapping.Wrap, Tag = "keep_locale" };
            Grid.SetColumn(vTxt, 1); g.Children.Add(vTxt);
            _devEnvGridSp.Children.Add(g);
        }
    }

    private async Task RunDevApiProbeAsync(string path)
    {
        var res = await _host.Api.GetAsync(path, suppressAuthEvent: true);
        _devProbeMetaTxt.Text = $"GET {path} · HTTP {res.StatusCode} · {res.LatencyMs} ms · {(res.Ok ? "OK" : res.Error)}";
        if (res.Data.ValueKind is JsonValueKind.Object or JsonValueKind.Array)
        {
            string pretty = JsonSerializer.Serialize(res.Data, new JsonSerializerOptions { WriteIndented = true });
            _devProbeOutBox.Text = pretty.Length > 12000 ? pretty[..12000] + "\n... (已截断)" : pretty;
        }
        else _devProbeOutBox.Text = res.RawText;
    }

    private async Task ApplyRawConfigJsonAsync()
    {
        try
        {
            var parsed = JsonSerializer.Deserialize<JsonElement>(_rawJsonBox.Text ?? "{}");
            var res = await _host.Api.PostAsync("/api/settings", new { config = parsed, replace_overrides = true });
            _host.Notify(res.Ok ? "原始配置 JSON 已校验并热应用" : $"热应用失败：{res.Error}", !res.Ok);
            if (res.Ok) await RefreshAsync(true);
        }
        catch (Exception ex)
        {
            _host.Notify($"JSON 语法错误：{ex.Message}", true);
        }
    }

    private async Task ResetOverridesAsync()
    {
        bool ok = await PrismDialog.ShowConfirmAsync("重置用户覆写配置", "确定清空所有自定义覆写并恢复默认系统参数？", PrismDialogTone.Warning, "确认重置");
        if (!ok) return;
        var res = await _host.Api.PostAsync("/api/settings", new { reset_overrides = true });
        _host.Notify(res.Ok ? "已恢复默认系统配置" : res.Error, !res.Ok);
        if (res.Ok) await RefreshAsync(true);
    }

    private async Task SaveDispatcherConfigAsync()
    {
        if (_suppressAutoSave) return;
        var res = await _host.Api.PostAsync("/api/research/dispatcher/config", new
        {
            auto_enabled = _autoEvoChk.IsChecked == true,
            allow_factor_incubation = _autoIncubChk.IsChecked == true,
            auto_shadow_sync = _autoShadowChk.IsChecked == true,
        });
        _host.Notify(res.Ok ? "自动策略进化配置已生效" : res.Error, !res.Ok);
    }

    private async Task ProbeBackendAsync(bool quiet = false)
    {
        var sw = Stopwatch.StartNew();
        bool ok = await BackendHostService.ProbeHealthAsync();
        sw.Stop();
        _hostStatusTxt.Text = ok ? $"本地引擎在线 · API {sw.ElapsedMilliseconds} ms" : "本地引擎离线 · 请检查 8770 端口";
        if (!quiet) _host.Notify(ok ? $"后端在线 ({sw.ElapsedMilliseconds} ms)" : "后端未响应", !ok);
    }

    private async Task TestEndpointAsync(string route, object body, string label)
    {
        await _host.RunBusyAsync($"{label}中…", async () =>
        {
            var res = await _host.Api.PostAsync(route, body);
            _host.Notify(res.Ok ? $"{label}成功" : $"{label}失败：{res.Error}", !res.Ok);
        });
    }

    private async Task LoadVaultStatusAsync()
    {
        var res = await _host.Api.GetAsync("/api/security/status");
        if (!res.Ok) return;
        var vn = res.Data.GetObj("vault");
        bool unsealed = vn.ValueKind == JsonValueKind.Object ? vn.GetBool("unsealed") : res.Data.GetBool("unsealed");
        _vaultInfoTxt.Text = unsealed ? "状态：已解封可用（当前会话有效）" : "状态：已密封锁定";
    }

    private async Task VaultOpAsync(string route)
    {
        ApiResult res;
        if (route == "/api/security/unseal")
        {
            string pw = _vaultPwBox.Text ?? "";
            string totp = (_vaultTotpBox.Text ?? "").Trim();
            if (string.IsNullOrEmpty(pw) || string.IsNullOrEmpty(totp))
            {
                _host.Notify("解封金库需同时输入主密码与 6 位 TOTP 动态码", true);
                return;
            }
            res = await _host.Api.PostAsync(route, new
            {
                master_password = pw,
                totp_code = totp,
                auth_method = "password",
                ttl_seconds = 86400,
            });
            _vaultPwBox.Text = "";
            _vaultTotpBox.Text = "";
        }
        else
        {
            res = await _host.Api.PostAsync(route, new { });
        }
        _host.Notify(res.Ok ? "金库状态已更新" : res.Error, !res.Ok);
        await LoadVaultStatusAsync();
    }

    private async Task ChangeAdminPasswordAsync()
    {
        string np = _adminNewPwBox.Text ?? "";
        string np2 = _adminNewPw2Box.Text ?? "";
        if (!string.IsNullOrEmpty(np) && np.Length < 6) { _host.Notify("新密码至少 6 位", true); return; }
        if (np != np2) { _host.Notify("两次输入的新密码不一致", true); return; }
        var res = await _host.Api.PostAsync("/api/auth/setup", new
        {
            enabled = _adminAuthEnabledChk.IsChecked == true,
            username = (_adminUserBox.Text ?? "admin").Trim(),
            display_name = (_adminDisplayBox.Text ?? "Admin").Trim(),
            current_password = _adminCurPwBox.Text ?? "",
            password = np,
        });
        _adminCurPwBox.Text = "";
        _adminNewPwBox.Text = "";
        _adminNewPw2Box.Text = "";
        _host.Notify(res.Ok ? "管理员账号与密码已更新" : res.Error, !res.Ok);
    }

    private async Task LoadAgentHubAsync()
    {
        var res = await _host.Api.GetAsync("/api/agent-hub/overview");
        if (!res.Ok)
        {
            _ahToolOutTxt.Text = $"读取 Agent Hub 失败：{res.Error}";
            return;
        }
        var d = res.Data;
        _lastAgentOverview = d;

        var clients = d.GetArr("clients");
        var tools = d.GetArr("tools");
        var plugins = d.GetArr("plugins");
        var allProps = d.GetArr("proposals");
        var pending = allProps.Where(p =>
            string.Equals(p.GetStr("status"), "PENDING_HUMAN_APPROVAL", StringComparison.OrdinalIgnoreCase)
            || string.Equals(p.GetStr("status"), "pending", StringComparison.OrdinalIgnoreCase)).ToList();
        var audits = d.GetArr("recent_audit");
        var hw = d.GetObj("hardware");
        var pSum = d.GetObj("plugin_summary");

        int detectedClients = clients.Count(c => c.GetBool("detected_on_path"));
        _ahKpiAgents.Text = $"{detectedClients} / {clients.Count} 端";
        _ahKpiTools.Text = $"{tools.Count} 工具";
        int enPlug = (int)pSum.GetNum("enabled", plugins.Count(p => p.GetBool(true, "enabled")));
        _ahKpiPlugins.Text = $"{enPlug} / {plugins.Count}";
        string hwBackend = hw.GetObj("sample_route").GetStr("backend");
        string hwTier = !string.IsNullOrWhiteSpace(hwBackend) ? hwBackend : hw.GetStr("tier", "profile", "status");
        _ahKpiHw.Text = string.IsNullOrWhiteSpace(hwTier) ? "CPU/AUTO" : hwTier.ToUpperInvariant();
        if (hw.ValueKind == JsonValueKind.Object)
        {
            double cores = hw.GetDbl("cpu_cores", hw.GetDbl("cpu_count", Environment.ProcessorCount));
            double ram = hw.GetDbl("ram_gb", hw.GetDbl("memory_gb", 0));
            string routeReason = hw.GetObj("sample_route").GetStrOr("reason", hw.GetStr("recommendation", "summary"));
            _ahHwDetailTxt.Text = $"硬件节流守卫：CPU {cores:0} 核{(ram > 0 ? $" · 内存 {ram:0.#} GB" : "")} · 路由：{routeReason}";
        }

        // 动态填充 13 大 Agent 客户端下拉框
        if (clients.Count > 0)
        {
            string prevClient = UiFactory.GetComboTag(_ahClientCombo, "claude_desktop");
            _ahClientCombo.Items.Clear();
            foreach (var c in clients)
            {
                string cid = c.GetStr("id");
                string cname = c.GetStr("name", "label", "id");
                bool det = c.GetBool("detected_on_path");
                _ahClientCombo.Items.Add(new ComboBoxItem { Content = det ? $"{cname}  ✓已检测" : cname, Tag = cid });
            }
            UiFactory.SelectComboTag(_ahClientCombo, prevClient);
            if (_ahClientCombo.SelectedIndex < 0 && _ahClientCombo.Items.Count > 0) _ahClientCombo.SelectedIndex = 0;
            RenderAgentMcpPreview();
        }

        // 动态填充 Tier-0 工具下拉框
        if (tools.Count > 0)
        {
            string prevTool = UiFactory.GetComboTag(_ahToolCombo, "");
            _ahToolCombo.Items.Clear();
            foreach (var t in tools)
            {
                string tn = t.GetStr("name");
                string tier = t.GetStr("tier");
                _ahToolCombo.Items.Add(new ComboBoxItem { Content = string.IsNullOrEmpty(tier) ? tn : $"[{tier}] {tn}", Tag = tn });
            }
            UiFactory.SelectComboTag(_ahToolCombo, prevTool);
            if (_ahToolCombo.SelectedIndex < 0 && _ahToolCombo.Items.Count > 0) _ahToolCombo.SelectedIndex = 0;
        }

        // 渲染待审批提案队列（完整解析后端真实字段：side/symbol/venue/notional_usd/actor/rationale/created_utc）
        _ahProposalsSp.Children.Clear();
        if (pending.Count == 0)
        {
            _ahProposalsSp.Children.Add(new TextBlock { Text = "当前无待人工审批的 Agent 写操作提案（全系统安全待命）", FontSize = 11.5, Classes = { "muted" } });
        }
        else
        {
            foreach (var p in pending.Take(40))
            {
                string pid = p.GetStr("proposal_id", "id");
                string side = p.GetStr("side").ToUpperInvariant();
                string sym = p.GetStr("symbol").ToUpperInvariant();
                string venue = p.GetStr("venue").ToUpperInvariant();
                double notional = p.GetNum("notional_usd", 0);
                string actor = p.GetStr("actor");
                string rationale = p.GetStr("rationale", "summary", "reason");
                string created = p.GetStr("created_utc", "created_at");
                if (created.Length >= 16) created = created[5..16].Replace('T', ' ');

                bool isSell = side == "SELL" || side == "SHORT";
                string sideHex = string.IsNullOrEmpty(side) ? "#60A5FA" : (isSell ? "#EF4444" : "#22C55E");
                string sideLbl = side switch { "BUY" => "买入 BUY", "SELL" => "卖出 SELL", "" => "策略提案", _ => side };
                string headline = !string.IsNullOrEmpty(sym)
                    ? $"{sym}{(notional > 0 ? $" · ${notional:N0}" : "")}{(!string.IsNullOrEmpty(venue) ? $" · {venue}" : "")}"
                    : p.GetStrOr("action", p.GetStrOr("tool", p.GetStrOr("title", pid)));

                var hdrRow = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), ColumnSpacing = 8 };
                var titleSp = new WrapPanel { Orientation = Orientation.Horizontal, VerticalAlignment = VerticalAlignment.Center };
                var sBadge = UiFactory.Badge(sideLbl, out _, sideHex, $"#24{sideHex.TrimStart('#')}");
                sBadge.Margin = new Thickness(0, 0, 6, 2);
                titleSp.Children.Add(sBadge);
                titleSp.Children.Add(new TextBlock { Text = headline, FontSize = 12.5, FontWeight = FontWeight.SemiBold, VerticalAlignment = VerticalAlignment.Center, Margin = new Thickness(0, 0, 8, 2) });
                titleSp.Children.Add(new TextBlock { Text = $"{pid}{(string.IsNullOrEmpty(created) ? "" : $" · {created}")}", FontSize = 10.5, Classes = { "caption", "mono" }, VerticalAlignment = VerticalAlignment.Center, Margin = new Thickness(0, 0, 0, 2) });

                var btns = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 6, VerticalAlignment = VerticalAlignment.Center };
                var bOk = new Button { Content = "批准", Classes = { "success" }, Padding = new Thickness(10, 3.5), FontSize = 11 };
                bOk.Click += async (_, _) => await DecideAgentProposalAsync(pid, true);
                var bNo = new Button { Content = "驳回", Classes = { "danger" }, Padding = new Thickness(10, 3.5), FontSize = 11 };
                bNo.Click += async (_, _) => await DecideAgentProposalAsync(pid, false);
                btns.Children.Add(bOk); btns.Children.Add(bNo);
                Grid.SetColumn(titleSp, 0); Grid.SetColumn(btns, 1);
                hdrRow.Children.Add(titleSp); hdrRow.Children.Add(btns);

                var cardBody = new StackPanel { Spacing = 4 };
                cardBody.Children.Add(hdrRow);
                if (!string.IsNullOrWhiteSpace(rationale))
                    cardBody.Children.Add(new TextBlock { Text = rationale, FontSize = 11.5, Classes = { "muted" }, TextWrapping = TextWrapping.Wrap, LineHeight = 16 });
                if (!string.IsNullOrWhiteSpace(actor))
                    cardBody.Children.Add(new TextBlock { Text = $"发起方：{actor}", FontSize = 10.5, Classes = { "caption", "mono" } });

                var pCard = new Border { CornerRadius = new CornerRadius(8), BorderThickness = new Thickness(1), Padding = new Thickness(11, 8), Child = cardBody };
                pCard.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceSubtleBrush"));
                pCard.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));
                _ahProposalsSp.Children.Add(pCard);
            }
        }

        // 渲染热插拔插件列表（带真实启停开关）
        _ahPluginsSp.Children.Clear();
        if (plugins.Count == 0)
        {
            _ahPluginsSp.Children.Add(new TextBlock { Text = "workspace/plugins/ 目录暂无热插拔插件，可在下方一键生成脚手架。", FontSize = 11.5, Classes = { "muted" } });
        }
        else
        {
            foreach (var pl in plugins)
            {
                string plId = pl.GetStr("id", "plugin_id", "name");
                bool enabled = pl.GetBool(true, "enabled");
                var row = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), ColumnSpacing = 10 };
                var left = new StackPanel { Spacing = 2 };
                var h = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 6, VerticalAlignment = VerticalAlignment.Center };
                h.Children.Add(new TextBlock { Text = pl.GetStr("name", "id"), FontSize = 12.5, FontWeight = FontWeight.SemiBold });
                h.Children.Add(UiFactory.Badge(pl.GetStr("kind", "type"), out _, "#38BDF8", "#2238BDF8"));
                left.Children.Add(h);
                left.Children.Add(new TextBlock { Text = pl.GetStr("description", "path"), FontSize = 11, Classes = { "muted" }, TextTrimming = TextTrimming.CharacterEllipsis });
                var tg = UiFactory.MakeToggle("启用", "停用", enabled);
                tg.IsCheckedChanged += async (_, _) =>
                {
                    var tr = await _host.Api.PostAsync("/api/harness/plugins/toggle", new { plugin_id = plId, enabled = tg.IsChecked == true });
                    _host.Notify(tr.Ok ? $"插件 {plId} 已{(tg.IsChecked == true ? "启用" : "停用")}" : tr.Error, !tr.Ok);
                };
                Grid.SetColumn(left, 0); Grid.SetColumn(tg, 1);
                row.Children.Add(left); row.Children.Add(tg);
                _ahPluginsSp.Children.Add(new Border { Classes = { "card" }, Padding = new Thickness(11, 8), Child = row });
            }
        }

        // 渲染最近 HMAC 审计日志流（完整解析 event / severity / timestamp_utc / details）
        _ahAuditSp.Children.Clear();
        if (audits.Count == 0)
        {
            _ahAuditSp.Children.Add(new TextBlock { Text = "暂无 Agent 审计记录", FontSize = 11, Classes = { "caption" } });
        }
        else
        {
            foreach (var a in audits.Take(20))
            {
                string evName = a.GetStrOr("event", a.GetStrOr("action", "AUDIT_EVENT"));
                string sev = a.GetStrOr("severity", a.GetStrOr("level", "INFO")).ToUpperInvariant();
                string ts = a.GetStr("timestamp_utc", "timestamp", "ts");
                if (ts.Length >= 19) ts = ts[11..19];
                var detObj = a.GetObj("details");
                string detStr = detObj.ValueKind == JsonValueKind.Object
                    ? string.Join(" · ", detObj.EnumerateObject().Take(3).Select(kv => $"{kv.Name}={kv.Value}"))
                    : a.GetStr("actor");
                string sevHex = sev.Contains("ERR") || sev.Contains("CRIT") ? "#EF4444" : (sev.Contains("WARN") ? "#F59E0B" : "#60A5FA");

                var aRow = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*,Auto"), ColumnSpacing = 6, Margin = new Thickness(0, 0, 0, 4) };
                var bd = UiFactory.Badge(sev, out _, sevHex, $"#22{sevHex.TrimStart('#')}");
                var infoSp = new StackPanel { Spacing = 1 };
                infoSp.Children.Add(new TextBlock { Text = evName, FontSize = 11, FontWeight = FontWeight.SemiBold, Classes = { "mono" }, TextTrimming = TextTrimming.CharacterEllipsis });
                if (!string.IsNullOrWhiteSpace(detStr))
                    infoSp.Children.Add(new TextBlock { Text = detStr, FontSize = 10, Classes = { "caption", "mono" }, TextTrimming = TextTrimming.CharacterEllipsis });
                var tsTb = new TextBlock { Text = ts, FontSize = 10, Classes = { "caption", "mono" }, VerticalAlignment = VerticalAlignment.Top };
                Grid.SetColumn(bd, 0); Grid.SetColumn(infoSp, 1); Grid.SetColumn(tsTb, 2);
                aRow.Children.Add(bd); aRow.Children.Add(infoSp); aRow.Children.Add(tsTb);
                _ahAuditSp.Children.Add(aRow);
            }
        }
    }

    public void OnLocaleChanged()
    {
        _syncingLangCombo = true;
        UiFactory.SelectComboTag(_langCombo, LocaleService.CurrentLanguage);
        _syncingLangCombo = false;
        LocaleService.ApplyToTree(this);
        foreach (var p in _panes.Values)
            if (p is Visual vis) LocaleService.ApplyToTree(vis);
        if (_manualsLoaded) SelectManualDoc(_activeManualKey);
    }

    private void SelectManualDoc(string key)
    {
        _activeManualKey = key;
        foreach (var (k, btn) in _manualTabBtns)
            UiFactory.SetExclusiveClass(btn, "primary", "ghost", k == key);
        ApplyManualFilter();
    }

    private void ApplyManualFilter()
    {
        string q = (_manualSearchBox.Text ?? "").Trim();
        if (_activeManualKey == "cli_commands")
        {
            bool en = LocaleService.IsEnglish;
            var groups = _cliGroups.Select(g => (
                en && !string.IsNullOrEmpty(g.GroupEn) ? g.GroupEn : g.Group,
                g.Items.Select(it => (
                    it.Cmd,
                    $"{(en && !string.IsNullOrEmpty(it.LabelEn) ? it.LabelEn : it.Label)} — {(en && !string.IsNullOrEmpty(it.DescEn) ? it.DescEn : it.Desc)}"
                )).ToList()
            )).ToList();
            _markdownViewer.RenderCliCommandGroups(groups, q);
            return;
        }

        string lookupKey = _activeManualKey;
        if (!LocaleService.IsDefaultChinese)
        {
            if (lookupKey == "tutorial_md" && _manualDocs.TryGetValue("tutorial_md_en", out var te) && !string.IsNullOrWhiteSpace(te)) lookupKey = "tutorial_md_en";
            else if (lookupKey == "live_manual_md" && _manualDocs.TryGetValue("live_manual_md_en", out var le) && !string.IsNullOrWhiteSpace(le)) lookupKey = "live_manual_md_en";
        }

        if (_manualDocs.TryGetValue(lookupKey, out var md) && !string.IsNullOrWhiteSpace(md))
        {
            _markdownViewer.RenderMarkdown(md, q);
        }
        else if (!_manualsLoaded)
        {
            _markdownViewer.RenderMarkdown(LocaleService.T("正在加载使用手册…", "Loading manuals..."));
        }
        else
        {
            _markdownViewer.RenderMarkdown(LocaleService.T("该章节文档暂无内容，请确认本地 docs/ 目录完整。", "No content available for this section."));
        }
    }

    private async Task LoadManualsAsync()
    {
        _markdownViewer.RenderMarkdown(LocaleService.T("正在加载使用手册…", "Loading manuals..."));
        var res = await _host.Api.GetAsync("/api/docs/manuals");
        if (res.Ok)
        {
            _manualsLoaded = true;
            var d = res.Data;
            _manualDocs["user_manual_md"] = d.GetStr("user_manual_md", "content");
            _manualDocs["tutorial_md"] = d.GetStr("tutorial_md");
            _manualDocs["tutorial_md_en"] = d.GetStr("tutorial_md_en", "tutorial_en_md");
            _manualDocs["quant_guide_md"] = d.GetStr("quant_guide_md");
            _manualDocs["live_manual_md"] = d.GetStr("live_manual_md");
            _manualDocs["live_manual_md_en"] = d.GetStr("live_manual_md_en", "live_manual_en_md");

            _cliGroups = [];
            foreach (var g in d.GetArr("cli_commands"))
            {
                var items = new List<(string, string, string, string, string)>();
                foreach (var it in g.GetArr("items"))
                    items.Add((it.GetStr("label"), it.GetStr("label_en"), it.GetStr("cmd"), it.GetStr("desc"), it.GetStr("desc_en")));
                _cliGroups.Add((g.GetStr("group"), g.GetStr("group_en"), items));
            }
            SelectManualDoc(_activeManualKey);
        }
        else
        {
            _manualsLoaded = false;
            _markdownViewer.RenderMarkdown(LocaleService.T(
                "> PrismQuant 使用手册加载失败，请确认本地 `127.0.0.1:8770` 后端引擎在线。",
                "> Failed to load PrismQuant manuals. Please verify local backend `127.0.0.1:8770` is running."));
        }
    }

    private void OpenChangelog() => _ = OpenChangelogAsync();

    private async Task OpenChangelogAsync()
    {
        string md = "# 更新日志 (CHANGELOG)\n\n## v0.41.0 Preview · Lumen OS 2.0\n- AlphaForge (CADS) 自主科研内核、Deribit 障碍期权双向偏度纠偏与近端插针护栏、29 项 P0 实盘/预测/安全/桌面端零信任缺陷清零、Windows 内嵌独立 Python 引擎一体机打包与二留二冻三砍开源宪章。";
        try
        {
            var dir = new DirectoryInfo(AppContext.BaseDirectory);
            while (dir != null)
            {
                string f = Path.Combine(dir.FullName, "CHANGELOG.md");
                if (File.Exists(f))
                {
                    md = File.ReadAllText(f);
                    break;
                }
                dir = dir.Parent;
            }
        }
        catch { }

        var viewer = new MarkdownViewerControl(msg => _host.Toast(msg, "ok"));
        viewer.RenderMarkdown(md);
        var hdr = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto,Auto"), ColumnSpacing = 8, Margin = new Thickness(18, 14, 14, 10) };
        hdr.Children.Add(new TextBlock { Text = "PrismQuant 更新日志 (CHANGELOG)", FontSize = 15, FontWeight = FontWeight.SemiBold, VerticalAlignment = VerticalAlignment.Center });
        var btnCopy = new Button { Content = "复制全文", Classes = { "ghost" }, Padding = new Thickness(10, 4) };
        var btnClose = new Button { Content = "关闭", Classes = { "primary" }, Padding = new Thickness(12, 4) };
        Grid.SetColumn(btnCopy, 1); Grid.SetColumn(btnClose, 2);
        hdr.Children.Add(btnCopy); hdr.Children.Add(btnClose);

        var bodyGrid = new Grid { RowDefinitions = new RowDefinitions("Auto,*") };
        Grid.SetRow(hdr, 0);
        var padViewer = new Border { Padding = new Thickness(14, 0, 14, 14), Child = viewer };
        Grid.SetRow(padViewer, 1);
        bodyGrid.Children.Add(hdr); bodyGrid.Children.Add(padViewer);

        var card = new Border { CornerRadius = new CornerRadius(8), BorderThickness = new Thickness(0), ClipToBounds = true, Child = bodyGrid };
        card.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfacePopupGlassBrush"));

        var win = new Window
        {
            Title = LocaleService.Tr("PrismQuant 更新日志"),
            Width = 860,
            Height = 620,
            WindowStartupLocation = WindowStartupLocation.CenterOwner,
            SystemDecorations = SystemDecorations.None,
            Background = Brushes.Transparent,
            Content = card,
        };
        win.Opened += (_, _) =>
        {
            NativeWindowChrome.ApplyWin11Acrylic(win);
            LocaleService.ApplyToTree(win);
            MotionEngine.PlayDialogIn(card);
        };
        win.KeyDown += (_, e) => { if (e.Key == Key.Escape) win.Close(); };
        hdr.PointerPressed += (_, e) => { if (e.Source is not Button && e.GetCurrentPoint(win).Properties.IsLeftButtonPressed) win.BeginMoveDrag(e); };
        btnCopy.Click += async (_, _) => { var cb = TopLevel.GetTopLevel(win)?.Clipboard; if (cb != null) { await cb.SetTextAsync(md); _host.Toast("已复制更新日志", "ok"); } };
        btnClose.Click += (_, _) => win.Close();
        await ModalBlurHost.ShowDialogWithBlurAsync(win, _host.OwnerWindow);
    }

    private async Task LoadUpdateStatusAsync()
    {
        var res = await _host.Api.GetAsync("/api/system/update/status", suppressAuthEvent: true, timeoutSec: 12);
        if (!res.Ok) return;
        _updateStatusTxt.IsVisible = true;
        string msg = res.Data.GetStr("message");
        string localSha = res.Data.GetStr("local_commit", "current_commit");
        string remoteSha = res.Data.GetStr("remote_commit", "latest_commit");
        bool hasUpd = res.Data.GetBool("update_available") || res.Data.GetBool("has_update");
        if (!string.IsNullOrWhiteSpace(msg)) _updateStatusTxt.Text = msg;
        else if (hasUpd) _updateStatusTxt.Text = $"发现新版本更新 ({(localSha.Length >= 7 ? localSha[..7] : localSha)} → {(remoteSha.Length >= 7 ? remoteSha[..7] : remoteSha)})";
        else if (!string.IsNullOrWhiteSpace(localSha)) _updateStatusTxt.Text = $"发布通道就绪 · 当前提交 {(localSha.Length >= 7 ? localSha[..7] : localSha)}";
    }

    private async Task CheckUpdateAsync()
    {
        await _host.RunBusyAsync("正在连接 GitHub 发布通道校验更新…", async () =>
        {
            var res = await _host.Api.PostAsync("/api/system/update/check", new { force = true }, timeoutSec: 30);
            _updateStatusTxt.IsVisible = true;
            if (res.Ok)
            {
                bool hasUpd = res.Data.GetBool("update_available") || res.Data.GetBool("has_update");
                string msg = res.Data.GetStr("message");
                _updateStatusTxt.Text = !string.IsNullOrWhiteSpace(msg)
                    ? msg
                    : (hasUpd ? "发现远程新提交，可点击「一键安全拉取」更新" : "当前已是该分支最新版本");
                _host.Notify(_updateStatusTxt.Text);
            }
            else
            {
                _updateStatusTxt.Text = $"检查失败：{res.Error}";
                _host.Notify(_updateStatusTxt.Text, true);
            }
        });
    }

    private async Task ApplyUpdateAsync()
    {
        var res = await _host.Api.PostAsync("/api/system/update/apply", new { });
        _host.Notify(res.Ok ? "安全拉取已完成" : res.Error, !res.Ok);
    }

    private static Grid TwoCol(Control a, Control b)
    {
        var g = new Grid { ColumnDefinitions = new ColumnDefinitions("*,10,*") };
        Grid.SetColumn(a, 0); Grid.SetColumn(b, 2);
        g.Children.Add(a); g.Children.Add(b);
        return g;
    }

    private static Grid FourCol(Control a, Control b, Control c, Control d)
    {
        var g = new Grid { ColumnDefinitions = new ColumnDefinitions("*,8,*,8,*,8,*") };
        Grid.SetColumn(a, 0); Grid.SetColumn(b, 2); Grid.SetColumn(c, 4); Grid.SetColumn(d, 6);
        g.Children.Add(a); g.Children.Add(b); g.Children.Add(c); g.Children.Add(d);
        return g;
    }

    private static Border BuildVenueSelectorCard(VenueBrandLogos.VenueMeta meta, Dictionary<string, TextBlock> badgeMap, Action onSelect)
    {
        var logo = VenueBrandLogos.CreateBadge(meta, 42);
        var txtSp = new StackPanel { VerticalAlignment = VerticalAlignment.Center, Spacing = 2 };
        // 主品牌名保持英文官方原貌 (Charles Schwab / Interactive Brokers / Moomoo)，绝不被翻译回写造成上下两行重复
        txtSp.Children.Add(new TextBlock { Text = meta.NameCn, FontSize = 13.5, FontWeight = FontWeight.SemiBold, TextTrimming = TextTrimming.CharacterEllipsis, Tag = "keep_locale" });
        txtSp.Children.Add(new TextBlock { Text = meta.NameEn, FontSize = 11, Classes = { "muted" }, TextTrimming = TextTrimming.CharacterEllipsis });

        var statusBadge = UiFactory.Badge("可选", out var statusLbl, "#94A3B8", "#1E94A3B8");
        badgeMap[meta.Id] = statusLbl;

        var topGrid = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*,Auto"), ColumnSpacing = 10 };
        Grid.SetColumn(logo, 0); Grid.SetColumn(txtSp, 1); Grid.SetColumn(statusBadge, 2);
        topGrid.Children.Add(logo); topGrid.Children.Add(txtSp); topGrid.Children.Add(statusBadge);

        var tagTxt = new TextBlock { Text = meta.Tagline, FontSize = 10.5, Classes = { "caption" }, TextTrimming = TextTrimming.CharacterEllipsis, Margin = new Thickness(0, 7, 0, 0) };
        var body = new StackPanel();
        body.Children.Add(topGrid);
        body.Children.Add(tagTxt);

        var card = new Border
        {
            CornerRadius = new CornerRadius(10),
            BorderThickness = new Thickness(1),
            Padding = new Thickness(13, 11),
            Cursor = new Cursor(StandardCursorType.Hand),
            Child = body,
        };
        card.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceCardBrush"));
        card.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));
        card.PointerPressed += (_, _) => onSelect();
        return card;
    }

    private static Grid BuildVenueDetailHeader(VenueBrandLogos.VenueMeta meta, string primaryBtnText, Action onSetPrimary, Func<Task>? onTest)
    {
        var logo = VenueBrandLogos.CreateBadge(meta, 36);
        var info = new StackPanel { VerticalAlignment = VerticalAlignment.Center, Spacing = 1 };
        var headSp = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 6, VerticalAlignment = VerticalAlignment.Center };
        headSp.Children.Add(new TextBlock { Text = meta.NameCn, FontSize = 13.5, FontWeight = FontWeight.SemiBold, Tag = "keep_locale" });
        headSp.Children.Add(new TextBlock { Text = "·", FontSize = 13.5, Classes = { "muted" }, Tag = "keep_locale" });
        headSp.Children.Add(new TextBlock { Text = meta.NameEn, FontSize = 13, Classes = { "muted" } });
        info.Children.Add(headSp);
        info.Children.Add(new TextBlock { Text = meta.Tagline, FontSize = 11, Classes = { "muted" } });

        var leftSp = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 10, VerticalAlignment = VerticalAlignment.Center };
        leftSp.Children.Add(logo); leftSp.Children.Add(info);

        var rightSp = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8, VerticalAlignment = VerticalAlignment.Center };
        var bPri = new Button { Content = primaryBtnText, Classes = { "primary" }, Padding = new Thickness(11, 5), FontSize = 11.5 };
        bPri.Click += (_, _) => onSetPrimary();
        rightSp.Children.Add(bPri);
        if (onTest != null)
        {
            var bTst = new Button { Content = "测试连通 ($0)", Classes = { "ghost" }, Padding = new Thickness(11, 5), FontSize = 11.5 };
            bTst.Click += async (_, _) => await onTest();
            rightSp.Children.Add(bTst);
        }

        var hdr = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), Margin = new Thickness(0, 0, 0, 6) };
        Grid.SetColumn(leftSp, 0); Grid.SetColumn(rightSp, 1);
        hdr.Children.Add(leftSp); hdr.Children.Add(rightSp);
        return hdr;
    }

    private static Border WrapVenueDetailCard(Control content)
    {
        var b = new Border
        {
            CornerRadius = new CornerRadius(10),
            BorderThickness = new Thickness(1),
            Padding = new Thickness(14, 12),
            Child = content,
        };
        b.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceCardBrush"));
        b.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderStrongBrush"));
        return b;
    }

    private void SelectUsVenueCard(string id)
    {
        _selectedUsCard = id;
        foreach (var (k, pane) in _usVenueDetailPanes) pane.IsVisible = string.Equals(k, id, StringComparison.OrdinalIgnoreCase);
        HighlightVenueCards(_usVenueCards, VenueBrandLogos.UsBrokers, id);
    }

    private void SetPrimaryUsVenue(string id)
    {
        UiFactory.SelectComboTag(_tradfiVenueCombo, id);
        SyncUsVenueBadges(id);
        SelectUsVenueCard(id);
        ScheduleAutoSave();
        _host.Toast($"已将 {id.ToUpperInvariant()} 设为默认美股主券商", "ok");
    }

    private void SyncUsVenueBadges(string? primaryId)
    {
        string p = string.IsNullOrWhiteSpace(primaryId) ? "schwab" : primaryId.Trim().ToLowerInvariant();
        foreach (var (k, lbl) in _usVenueBadges)
        {
            bool isP = string.Equals(k, p, StringComparison.OrdinalIgnoreCase);
            lbl.Text = isP ? "主券商" : "备用";
            lbl.Foreground = new SolidColorBrush(Color.Parse(isP ? "#22C55E" : "#94A3B8"));
            if (lbl.Parent is Border bd) bd.Background = new SolidColorBrush(Color.Parse(isP ? "#2222C55E" : "#1E94A3B8"));
        }
        if (_usVenueCards.ContainsKey(p)) SelectUsVenueCard(p);
    }

    private void SelectCryptoVenueCard(string id)
    {
        _selectedCryptoCard = id;
        foreach (var (k, pane) in _cryptoVenueDetailPanes) pane.IsVisible = string.Equals(k, id, StringComparison.OrdinalIgnoreCase);
        HighlightVenueCards(_cryptoVenueCards, VenueBrandLogos.CryptoExchanges, id);
    }

    private void SetPrimaryCryptoVenue(string id)
    {
        UiFactory.SelectComboTag(_cryptoVenueCombo, id);
        SyncCryptoVenueBadges(id);
        SelectCryptoVenueCard(id);
        ScheduleAutoSave();
        _host.Toast($"已将 {id.ToUpperInvariant()} 设为默认加密主平台", "ok");
    }

    private void SyncCryptoVenueBadges(string? primaryId)
    {
        string p = string.IsNullOrWhiteSpace(primaryId) ? "binance" : primaryId.Trim().ToLowerInvariant();
        foreach (var (k, lbl) in _cryptoVenueBadges)
        {
            bool isP = string.Equals(k, p, StringComparison.OrdinalIgnoreCase);
            lbl.Text = isP ? "主平台" : "备用";
            lbl.Foreground = new SolidColorBrush(Color.Parse(isP ? "#22C55E" : "#94A3B8"));
            if (lbl.Parent is Border bd) bd.Background = new SolidColorBrush(Color.Parse(isP ? "#2222C55E" : "#1E94A3B8"));
        }
        if (_cryptoVenueCards.ContainsKey(p)) SelectCryptoVenueCard(p);
    }

    private void SelectPredVenueCard(string id)
    {
        _selectedPredCard = id;
        foreach (var (k, pane) in _predVenueDetailPanes) pane.IsVisible = string.Equals(k, id, StringComparison.OrdinalIgnoreCase);
        HighlightVenueCards(_predVenueCards, VenueBrandLogos.PredictionVenues, id);
    }

    private void SetPrimaryPredVenue(string id)
    {
        UiFactory.SelectComboTag(_predProvCombo, id);
        SyncPredVenueBadges(id);
        SelectPredVenueCard(id);
        ScheduleAutoSave();
        _host.Toast($"已将 {(id == "binance_prediction" ? "Binance 预测轨道" : "Polymarket CLOB")} 设为默认预测实盘平台", "ok");
    }

    private void SyncPredVenueBadges(string? primaryId)
    {
        string p = string.IsNullOrWhiteSpace(primaryId) ? "polymarket" : primaryId.Trim().ToLowerInvariant();
        foreach (var (k, lbl) in _predVenueBadges)
        {
            bool isP = string.Equals(k, p, StringComparison.OrdinalIgnoreCase);
            lbl.Text = isP ? "主轨道" : "备用";
            lbl.Foreground = new SolidColorBrush(Color.Parse(isP ? "#22C55E" : "#94A3B8"));
            if (lbl.Parent is Border bd) bd.Background = new SolidColorBrush(Color.Parse(isP ? "#2222C55E" : "#1E94A3B8"));
        }
        if (_predVenueCards.ContainsKey(p)) SelectPredVenueCard(p);
    }

    private static void HighlightVenueCards(Dictionary<string, Border> map, VenueBrandLogos.VenueMeta[] metas, string selectedId)
    {
        foreach (var m in metas)
        {
            if (!map.TryGetValue(m.Id, out var card)) continue;
            bool active = string.Equals(m.Id, selectedId, StringComparison.OrdinalIgnoreCase);
            if (active)
            {
                // 沉稳机构级选中态：去掉刺眼彩色外圈描边，改为细腻中性亮边 + 柔和提亮底色
                card.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceElevatedBrush"));
                card.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderHoverBrush"));
                card.BorderThickness = new Thickness(1);
            }
            else
            {
                card.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceCardBrush"));
                card.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));
                card.BorderThickness = new Thickness(1);
            }
        }
    }

    private static void OpenUrl(string url)
    {
        try { Process.Start(new ProcessStartInfo(url) { UseShellExecute = true }); } catch { }
    }

    public void Dispose()
    {
        _autoSaveTimer.Stop();
    }
}
