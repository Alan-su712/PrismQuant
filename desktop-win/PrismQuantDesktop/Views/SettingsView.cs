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

public sealed partial class SettingsView : UserControl, IWorkstationView, IDisposable
{
    private sealed record CategoryDef(string Key, string Title, string IconKey, string Keywords);

    private readonly WorkstationHost _host;
    private readonly List<CategoryDef> _categories;
    private readonly Dictionary<string, Control> _panes = new();
    private readonly Dictionary<string, Button> _catBtns = new();
    private readonly Dictionary<string, Control> _catIcons = new();
    private readonly StackPanel _catStack = new();
    private readonly ScrollViewer _rightScroll;
    private readonly Grid _manualsPane;
    private readonly TextBox _searchBox;

    private string _currentKey = "general";
    private bool _applying = true;
    private bool _loadedOnce;
    private bool _syncingLangCombo;
    private bool _saving;

    // 1. General
    private readonly ComboBox _backdropCombo;
    private readonly ComboBox _themeCombo;
    internal void SyncTheme(bool dark) => UiFactory.SelectComboTag(_themeCombo, dark ? "dark" : "light");
    private readonly ComboBox _fontFamilyCombo;
    private readonly List<(Control Control, string Label)> _readingControls = [];
    private readonly ComboBox _uiModeCombo;
    private readonly ComboBox _langCombo;
    private readonly ComboBox _tzCombo;
    private readonly TextBox _pollSecBox;
    private readonly ToggleSwitch _compactTablesChk;

    private readonly ComboBox _closeActionCombo;
    private readonly ToggleSwitch _miniTickerChk;
    private readonly TextBlock _hostStatusTxt;

    // 2A. Tradfi Broker (4 大美股券商卡片网格 + OAuth2 + IBKR + Alpaca + Tradier + K-Line Source)

    private readonly ComboBox _partitionCombo;
    private readonly ComboBox _usSessionCombo;
    private readonly TextBox _schwabKeyBox, _schwabSecBox, _schwabCbBox, _schwabOauthRespBox;
    private string _schwabOauthSessionId = "", _oauthEndpoint = "";
    private Uri? _loginUri;
    private long _loginExpiry;
    private readonly TextBlock _oauthHint = new() { TextWrapping = TextWrapping.Wrap, Classes = { "muted" } };
    private readonly Button _alternateLogin = new() { Content = "备用入口", Classes = { "ghost" }, IsVisible = false };
    private readonly Button _reopenLogin = new() { Content = "重新打开本次登录页", Classes = { "ghost" }, IsVisible = false };
    private readonly Button _openLogin = new() { Content = "打开嘉信登录页", Classes = { "primary" } };
    private readonly Button _finishLogin = new() { Content = "完成授权并验证连接", Classes = { "ghost" } };
    private readonly TextBlock _schwabTokenStatusTxt = new() { Text = "嘉信授权待核实", FontSize = UiScale.Body, FontWeight = FontWeight.SemiBold, TextWrapping = TextWrapping.Wrap };
    private readonly TextBlock _schwabTokenCountdownTxt = new() { FontSize = UiScale.Caption, Classes = { "muted" }, TextWrapping = TextWrapping.Wrap };
    private readonly ProgressBar _schwabTokenProg = new() { Height = UiScale.Unit, CornerRadius = UiScale.Small, IsVisible = false };
    private readonly ToggleSwitch _schwabReauthRemindChk;
    private readonly TextBox _alpacaKeyBox, _alpacaSecBox;
    private readonly TextBox _ibkrGwUrlBox, _ibkrAccountBox;
    private readonly TextBox _tradierTokenBox, _tradierAcctBox;
    private readonly TextBox _moomooAcctBox, _moomooPwdBox;
    private readonly ToggleSwitch _ibkrVerifySslChk;
    private readonly ComboBox _tradfiKlineSrcCombo;
    private readonly ToggleSwitch _klineFallbackChk;
    private readonly TextBox _tradfiKlineUrlBox, _tradfiKlineAuthBox, _tradfiKlineKeyBox;
    private readonly Dictionary<string, Border> _usVenueCards = new(StringComparer.OrdinalIgnoreCase);
    private readonly Dictionary<string, Control> _usVenueDetailPanes = new(StringComparer.OrdinalIgnoreCase);
    private readonly Dictionary<string, TextBlock> _usVenueBadges = new(StringComparer.OrdinalIgnoreCase);
    private string _selectedUsCard = "schwab";

    // 2B. Crypto Exchange (7 大加密交易所卡片网格 + Custom Universe + K-Line Source)

    private readonly TextBox _cryptoUniverseBox, _cryptoBaseUrlBox;
    private readonly Control _cryptoAddress;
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
    private readonly TextBlock _llmKeyStateTxt = new() { Text = "本地 Ollama 免密钥", FontSize = UiScale.Caption, Classes = { "caption" }, VerticalAlignment = VerticalAlignment.Center };
    private readonly WrapPanel _llmModelChipsWrap = new() { Orientation = Orientation.Horizontal, Margin = new Thickness(0, 0, 0, 8) };

    // 4. Strategy & Auto Evolution + CTA 预设 + 自定义 .py 策略工作台 + 策略库
    private readonly ComboBox _benchCombo;
    private readonly TextBlock _strategyCurrent = new() { Classes = { "mono", "muted" }, VerticalAlignment = VerticalAlignment.Center };
    private readonly ToggleSwitch _autoEvoChk, _autoIncubChk, _autoShadowChk, _dynPoolChk, _unlockAllStratChk;
    private readonly TextBox _customPoolBox;
    private readonly TextBox _ctaLookbackBox, _ctaTargetVolBox, _ctaRebalBarsBox, _ctaTurnBufBox, _ctaCorrDampBox;
    private readonly Border _freezeBanner;
    private readonly TextBlock _freezeBannerTxt = new() { FontSize = UiScale.Caption, TextWrapping = TextWrapping.Wrap };
    private readonly TextBox _customPyNameBox, _customPyCodeBox;
    private readonly StackPanel _customAstResultSp = new() { Spacing = UiScale.Unit };
    private readonly StackPanel _strategyCatalogSp = new() { Spacing = UiScale.Unit };

    private bool _strategiesLoaded;

    // 5. Crypto Ops (完整 11 项)
    private readonly TextBox _cryptoPaperCapBox, _futuresLiveCapBox, _cryptoLevBox, _futuresRiskPctBox;
    private readonly TextBox _cryptoDailyDdBox, _cryptoBeRBox, _cryptoTrailAtrBox;
    private readonly ToggleSwitch _cryptoMakerOnlyChk, _cryptoWsFastChk;
    private readonly ComboBox _leverageModeCombo;

    // 6. Prediction (完整 10 项 + Polymarket & Binance 双平台品牌卡片)
    private readonly ComboBox _predProvCombo;
    private readonly TextBox _predCapBox, _predKellyBox, _predMinEdgeBox, _predDailyLossCapBox, _predEarlyTpBox, _predRfRateBox;
    private readonly TextBox _polyKeyBox, _polyFunderBox;
    private readonly ToggleSwitch _predReqClobChk, _predShortShadowChk;
    private readonly TextBox _predMaxStakeBox;
    private readonly TextBlock _predBnProbeTxt = new() { Text = "点击探测可只读查询币安预测钱包与可用合约", FontSize = UiScale.Caption, Classes = { "muted" }, TextWrapping = TextWrapping.Wrap };
    private readonly Dictionary<string, Border> _predVenueCards = new(StringComparer.OrdinalIgnoreCase);
    private readonly Dictionary<string, Control> _predVenueDetailPanes = new(StringComparer.OrdinalIgnoreCase);
    private readonly Dictionary<string, TextBlock> _predVenueBadges = new(StringComparer.OrdinalIgnoreCase);
    private string _selectedPredCard = "polymarket";

    // 7. Risk (完整 18 项：核心 + 微观执行 + 盘前盘后夜盘扩展)
    private readonly TextBox _riskCapitalBox, _riskMaxPosBox, _riskMaxPosPctBox, _riskStopLossBox, _riskDailyLossBox;
    private readonly TextBox _riskMaxOrdersDayBox, _riskLoopSecBox, _riskMaxSpreadBox;
    private readonly TextBox _riskLimitOffsetBox, _riskMaxLimitDevBox, _riskMaxQuoteAgeBox, _riskExtSlipBox, _riskPaperFeeBox, _riskPaperSlipBox;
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
    private readonly Button _testMarkets = new() { Content = "实测 5 大市场延迟", Classes = { "primary" } };
    private readonly StackPanel _marketTiming = new() { Spacing = UiScale.Fine, Margin = UiScale.PanelPadding };

    private readonly VaultPane _vault;
    private readonly TextBlock _adminInfo = new() { Classes = { "muted" }, FontSize = UiScale.Caption };
    private readonly StackPanel _adminBody = new() { Spacing = UiScale.Gap, IsEnabled = false };
    private readonly ToggleSwitch _adminAuthEnabledChk;
    private readonly TextBox _adminUserBox, _adminDisplayBox, _adminCurPwBox, _adminNewPwBox, _adminNewPw2Box;
    private readonly TextBlock _secAuditTxt = new() { Text = "点击「执行一键安全审计」校验金库状态、哈希链与凭据隔离", FontSize = UiScale.Caption, Classes = { "mono", "muted" }, TextWrapping = TextWrapping.Wrap };

    // 11. Agent Hub (4 真实 KPI + 审批提案队列 + 13 端 MCP + 插件启停/脚手架 + 工具下拉试跑 + 审计流)
    private readonly ToggleSwitch _ahAllowWriteChk;
    private readonly TextBlock _ahKpiAgents = new() { Text = "--", FontSize = UiScale.Heading, FontWeight = FontWeight.Bold, Classes = { "mono" } };
    private readonly TextBlock _ahKpiTools = new() { Text = "--", FontSize = UiScale.Heading, FontWeight = FontWeight.Bold, Classes = { "mono" } };
    private readonly TextBlock _ahKpiPlugins = new() { Text = "--", FontSize = UiScale.Heading, FontWeight = FontWeight.Bold, Classes = { "mono" } };
    private readonly TextBlock _ahKpiHw = new() { Text = "--", FontSize = UiScale.Heading, FontWeight = FontWeight.Bold, Classes = { "mono" } };
    private readonly ComboBox _ahClientCombo, _ahScaffKindCombo, _ahToolCombo;
    private readonly TextBlock _ahClientHintTxt = new() { Text = "", FontSize = UiScale.Caption, Classes = { "caption" }, TextWrapping = TextWrapping.Wrap };
    private readonly TextBox _ahConfigPreBox;
    private readonly TextBox _ahScaffNameBox, _ahScaffDescBox;
    private readonly TextBox _ahToolArgsBox;
    private readonly TextBlock _ahToolOutTxt = new() { Text = "选择上方 Tier-0 只读工具后点击「在线试跑」查看返回结果", FontSize = UiScale.Caption, Classes = { "mono", "muted" }, TextWrapping = TextWrapping.Wrap };
    private readonly TextBlock _reviewHint;
    private readonly ToggleSwitch _autoReview = UiFactory.MakeToggle("自动", "人工", false);
    private readonly StackPanel _ahProposalsSp = new() { Spacing = UiScale.Unit };
    private readonly StackPanel _ahPluginsSp = new() { Spacing = UiScale.Unit };
    private readonly StackPanel _ahAuditSp = new() { Margin = new Thickness(0, 0, UiScale.Inset, 0) };
    private readonly TextBlock _ahHwDetailTxt = new() { Text = "等待读取硬件算力与节流保护摘要…", FontSize = UiScale.Caption, Classes = { "muted" }, TextWrapping = TextWrapping.Wrap };
    private JsonElement _lastAgentOverview;

    // 12. Developer (69 项全参数分组控台 + 代理/调试 + 运行环境透视 + REST API 实时探针 + JSON 热应用)
    private readonly TextBox _dashPortBox, _proxyBox, _apiTimeoutBox, _apiRetriesBox, _rawJsonBox, _devParamSearchBox;
    private readonly ComboBox _cliLangCombo;
    private readonly ToggleSwitch _dryRunChk, _debugTraceChk;
    private readonly Dictionary<string, Button> _devParamGrpBtns = new(StringComparer.OrdinalIgnoreCase);
    private readonly StackPanel _devParamListSp = new();
    private readonly StackPanel _devEnvGridSp = new() { Spacing = UiScale.Unit };
    private readonly TextBlock _devProbeMetaTxt = new() { Text = "点击上方任意接口按钮发起实时只读探测", FontSize = UiScale.Caption, Classes = { "caption", "mono" } };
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
    private bool _manualFailed;
    private int _manualRevision;
    private readonly StackPanel _manualTools = new() { Orientation = Orientation.Horizontal, Spacing = UiScale.Gap, HorizontalAlignment = HorizontalAlignment.Right };
    private readonly ComboBox _ghChannel;

    private readonly TextBlock _updateStatusTxt = new() { Classes = { "muted" }, TextWrapping = TextWrapping.Wrap };
    private readonly TextBox _ghRepoBox, _ghBranchBox, _ghPollMinBox, _ghTokenBox;
    private readonly ToggleSwitch _ghUpdEnabledChk, _ghUpdNotifyChk;

    public SettingsView(WorkstationHost host)
    {
        _host = host;
        _launchUri = OpenInBrowser;

        _categories =
        [
            new("general", "外观与通用", "IconSettings", "通用 外观 主题 毛玻璃 字体 语言 时区 托盘 后台 悬浮 盯盘条 引擎 引导模式 首次设置"),
            new("tradfi-broker", "美股券商", "IconBank", "美股 券商 schwab 嘉信 oauth ibkr 盈透 futu moomoo 富途 alpaca tradier k线源"),
            new("crypto-exchange", "加密交易所", "IconCrypto", "加密 交易所 binance 币安 bybit okx bitget gate kucoin hyperliquid k线源 标的池"),
            new("prediction", "预测市场", "IconPrediction", "预测 市场 polymarket 币安 凯利 优势 clob 私钥"),
            new("llm", "模型网关", "IconBrain", "llm 大模型 ollama deepseek openai gemini 预算 温度"),
            new("strategy", "策略与进化", "IconSpark", "策略 自动进化 孵化 影子盘 cta 宽池 回看 波动率 换手"),
            new("crypto-ops", "加密合约", "IconLeverage", "合约 杠杆 逐仓 止损 保本 追踪止盈 maker alpha-x"),
            new("risk", "交易风控", "IconShield", "风控 止损 熔断 仓位 点差 滑点 手续费 夜盘 扩展时段"),
            new("alerts", "通知推送", "IconBell", "通知 webhook 飞书 钉钉 discord"),
            new("engine", "云端节点", "IconCloud", "云端 节点 远程 测速 延迟"),
            new("security-vault", "金库与密码", "IconLock", "金库 vault 密码 管理员 审计 安全"),
            new("agent-hub", "智能体审批", "IconBot", "agent mcp claude cursor 插件 审批 工具"),
            new("workshop", "创意工坊", "IconWorkshop", "模组 创意工坊 插件 指标 workshop mod"),
            new("news", "新闻与翻译", "IconJournal", "新闻源 新闻翻译 谷歌 微软 雅虎 Google Azure Yahoo"),
            new("research-os", "研究台", "IconCandles", "研究台 样本 默认 周期 因子 前瞻 趋势 调仓 算法 Research OS Lumen"),
            new("keyboard", "键盘快捷键", "IconKeyboard", "热键 快捷键 键盘 shortcut"),
            new("energy", "节能", "IconLeaf", "后台 省电 电池 最小化"),
            new("accessibility", "无障碍", "IconAccess", "缩放 高对比度 读屏 减少动效 焦点 滚动条 NVDA"),
            new("labs", "实验室", "IconResearch", "影子策略 复现记录 压力模拟 回放 秒线 UTC"),
            new("apps", "第三方 App", "IconApps", "连接 应用 联动 TradingView 雅虎 研究工具"),
            new("developer", "开发者", "IconCode", "开发者 端口 代理 proxy dry-run debug json"),
            new("manuals", "使用手册", "IconBook", "手册 文档 教程 cli"),
            new("about", "关于与更新", "IconInfo", "关于 版本 更新 日志 制作人员 开源 环境检测 github token"),
        ];


        // ─── 1. General ─────────────────────────────────────────────
        _themeCombo = UiFactory.MakeCombo([("深色", "dark"), ("浅色", "light")], 252, 0);
        SyncTheme(_host.IsDarkTheme);
        _themeCombo.SelectionChanged += (_, _) =>
        {
            bool dark = UiFactory.GetComboTag(_themeCombo) == "dark";
            if (_themeCombo.SelectedIndex >= 0 && dark != _host.IsDarkTheme) _host.ApplyTheme(dark);
        };
        _backdropCombo = UiFactory.MakeCombo([("亚克力毛玻璃（推荐）", "acrylic"), ("Mica 云母材质", "mica"), ("经典纯色背景", "solid"), ("Apple Liquid Glass", "liquid")], 252, 0);
        _fontFamilyCombo = UiFactory.MakeCombo(FontManagerService.Presets, 252, 0);
        _uiModeCombo = UiFactory.MakeCombo([("专业量化模式", "dev"), ("新手引导模式", "beginner")], 224, 0);
        _langCombo = UiFactory.MakeCombo(
            LocaleService.SupportedLanguages.Select(l => (LocaleService.Tr(l.NativeLabel), l.Code)).ToArray(),
            172, 0);
        _langCombo.Tag = "keep_locale";
        _tzCombo = UiFactory.MakeCombo([("北京时间 (Shanghai)", "Asia/Shanghai"), ("美东时间 (New_York)", "America/New_York"), ("协调世界时 (UTC)", "UTC")], 238, 0);
        _pollSecBox = UiFactory.MakeInput("5", 76, mono: true);
        _pollSecBox.Text = "5";
        _compactTablesChk = UiFactory.MakeToggle("紧凑", "标准", false);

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

        _backdropCombo.SelectionChanged += (_, _) => { if (!_applying) _host.ApplyBackdrop(UiFactory.GetComboTag(_backdropCombo, "acrylic")); };
        _fontFamilyCombo.SelectionChanged += (_, _) => { if (!_applying) _host.ApplyFont(UiFactory.GetComboTag(_fontFamilyCombo, "misans"), "smooth"); };
        _uiModeCombo.SelectionChanged += (_, _) => { if (!_applying) { _host.ApplyUiModeAction(UiFactory.GetComboTag(_uiModeCombo, "dev")); } };
        _langCombo.SelectionChanged += (_, _) =>
        {
            if (_syncingLangCombo) return;
            string lang = UiFactory.GetComboTag(_langCombo, "zh-CN");
            LocaleService.SetLanguage(lang, persist: true);

        };

        _closeActionCombo.SelectionChanged += (_, _) =>
        {
            if (_applying) return;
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
        TrayHostService.PrefsChanged += OnTrayPreferencesChanged;
        _miniTickerChk.IsCheckedChanged += (_, _) =>
        {
            if (_applying) return;
            bool on = _miniTickerChk.IsChecked == true;
            TrayHostService.SetAutoShowMiniTicker(on);
            _host.ToggleMiniTicker(on);
        };

        var paneGeneral = new StackPanel { Spacing = UiScale.Inset, MaxWidth = UiScale.Wide };
        StackPanel Section()
        {
            var rows = new StackPanel();
            paneGeneral.Children.Add(new Border { Classes = { "settings-group" }, Child = rows });
            return rows;
        }
        var section = Section();
        var motion = UiFactory.MakeToggle("跟随系统", "减少动效", !MotionEngine.ReduceMotion);
        motion.IsCheckedChanged += (_, _) =>
        {
            if (_host.OwnerWindow is MainWindow owner) owner.SetReducedMotion(motion.IsChecked != true);
        };
        section.Children.Add(UiFactory.SettingsCard("IconSpark", "界面动效", "开启后跟随系统动画设置，关闭后减少切页、加载和行情动效", motion));
        section.Children.Add(UiFactory.SettingsCard("IconTheme", "界面主题", "", _themeCombo));
        section.Children.Add(UiFactory.SettingsCard("IconTheme", "窗口材质", "", _backdropCombo));
        var depth = new Slider { Minimum = 0, Maximum = 100, TickFrequency = 5, IsSnapToTickEnabled = true,
            Width = _uiModeCombo.Width, Value = WorkstationTheme.AcrylicDepth };
        var depthLabel = new TextBlock { Text = $"{depth.Value:0}%", Classes = { "mono" }, VerticalAlignment = VerticalAlignment.Center };
        var material = UiFactory.SettingsCard("IconTheme", "毛玻璃深度", "调高可减弱背景干扰，默认 50%",
            new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Gap, Children = { depth, depthLabel } });
        material.IsVisible = _host.BackdropMode == "acrylic";
        _backdropCombo.SelectionChanged += (_, _) => material.IsVisible = UiFactory.GetComboTag(_backdropCombo) == "acrylic";
        depth.ValueChanged += (_, _) =>
        {
            depthLabel.Text = $"{depth.Value:0}%";
            if (_host.OwnerWindow is MainWindow window) window.SetAcrylicDepth((int)Math.Round(depth.Value));
        };
        section.Children.Add(material);
        string FontCredit() => FontManagerService.Credits(UiFactory.GetComboTag(_fontFamilyCombo, "misans"));
        section.Children.Add(UiFactory.SettingsCard("IconFont", "界面字体", FontCredit(), _fontFamilyCombo, out var credit));
        credit.Tag = "keep_locale";
        credit.TextAlignment = TextAlignment.Left;
        _fontFamilyCombo.SelectionChanged += (_, _) => credit.Text = FontCredit();
        var size = UiFactory.MakeCombo([("100%", "100"), ("110%", "110"), ("120%", "120"), ("125%", "125")], _fontFamilyCombo.Width, 0);
        UiFactory.SelectComboTag(size, WorkstationTheme.TextPercent.ToString());
        var contrast = UiFactory.MakeToggle("开启", "关闭", WorkstationTheme.HighContrast);
        _readingControls.Add((size, "字体大小"));
        _readingControls.Add((contrast, "高对比度"));
        UpdateReadingLabels();
        void ApplyReading()
        {
            if (_host.OwnerWindow is MainWindow window && int.TryParse(UiFactory.GetComboTag(size), out int percent))
                window.SetAccessibility(percent, contrast.IsChecked == true);
        }
        size.SelectionChanged += (_, _) => ApplyReading();
        contrast.IsCheckedChanged += (_, _) => ApplyReading();
        section.Children.Add(UiFactory.SettingsCard("IconFont", "字体大小", "同步缩放文字、图表和控件", size));
        section.Children.Add(UiFactory.SettingsCard("IconTheme", "高对比度", "增强文字对比，减少背景干扰", contrast));
        section = Section();
        section.Children.Add(UiFactory.SettingsCard("IconServer", "关闭主窗口", "选择保留在系统托盘、直接退出或每次询问", _closeActionCombo));
        section.Children.Add(UiFactory.SettingsCard("IconTrade", "悬浮盯盘条", "在其他窗口上方查看指数与账户净值", _miniTickerChk));
        section.Children.Add(UiFactory.SettingsCard("IconUser", "工作模式", "新手模式提供设置引导，专业模式直接打开工作台", _uiModeCombo));

        var langTz = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Gap, VerticalAlignment = VerticalAlignment.Center };
        langTz.Children.Add(_langCombo); langTz.Children.Add(_tzCombo);
        section.Children.Add(UiFactory.SettingsCard("IconGlobe", "界面语言与时区", "用于图表、表格和日志的时间显示", langTz));

        var pollSp = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Inset, VerticalAlignment = VerticalAlignment.Center };
        pollSp.Children.Add(_pollSecBox); pollSp.Children.Add(_compactTablesChk);
        section.Children.Add(UiFactory.SettingsCard("IconTimer", "网页看板轮询与表格密度", "轮询间隔以秒为单位", pollSp));

        var hostBtns = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Gap, VerticalAlignment = VerticalAlignment.Center };
        var bProbe = new Button { Content = "测试连接", Classes = { "ghost" } };
        bProbe.Click += async (_, _) => await ProbeBackendAsync();
        var bRestart = new Button { Content = "重启托管引擎", Classes = { "ghost" } };
        bRestart.Click += async (_, _) =>
        {
            if (!Current || !BackendEndpointService.IsLocalManaged || !await PrismDialog.ShowConfirmAsync(
                "重启本机引擎", "重启期间，行情和任务处理可能中断。请确认没有正在执行的交易操作。", PrismDialogTone.Warning, "重启", "取消") ||
                !Current || !BackendEndpointService.IsLocalManaged) return;
            await _host.RunBusyAsync("正在重启本地引擎…", async () =>
            {
                var st = await _host.Backend.RestartManagedAsync();
                if (_hostStatusTxt != null) _hostStatusTxt.Text = $"{st.LaunchSource} · {st.Message}";
                _host.Notify(st.Message, !st.Ready);
            });
        };
        var bBrowser = new Button { Content = "浏览器打开看板", Classes = { "ghost" } };
        bBrowser.Click += (_, _) => OpenUrl(BackendEndpointService.CurrentBaseUrl);
        hostBtns.Children.Add(bProbe); hostBtns.Children.Add(bRestart); hostBtns.Children.Add(bBrowser);
        string endpoint = BackendEndpointService.CurrentUri.GetComponents(UriComponents.SchemeAndServer, UriFormat.UriEscaped);
        bRestart.IsEnabled = BackendEndpointService.IsLocalManaged;
        section = Section();
        section.Children.Add(UiFactory.SettingsCard("IconServer", "引擎连接", endpoint, hostBtns, out _hostStatusTxt));

        var txtEndpoint = UiFactory.MakeInput("引擎地址", 252, mono: true);
        txtEndpoint.Text = endpoint;
        var txtWsProxy = UiFactory.MakeInput("行情代理（可选）", 192, isPassword: true, mono: true);
        ToolTip.SetTip(txtWsProxy, "代理示例  http://127.0.0.1:7890");
        txtWsProxy.Text = BackendEndpointService.ProxyUrl;
        var bApplyEndpoint = new Button { Content = "切换端点", Classes = { "primary" } };
        bApplyEndpoint.Click += async (_, _) =>
        {
            string url = (txtEndpoint.Text ?? "").Trim();
            string prx = (txtWsProxy.Text ?? "").Trim();
            if (!url.Contains("://")) url = "http://" + url;
            if (!Uri.TryCreate(url, UriKind.Absolute, out var uri) || uri.Scheme is not ("http" or "https") ||
                uri.UserInfo.Length > 0 || uri.AbsolutePath != "/" || uri.Query.Length > 0 || uri.Fragment.Length > 0)
            {
                _host.Notify("请填写引擎地址和端口，省略路径、凭据与参数。", true);
                return;
            }
            if (_fields.Any(f => f.Dirty) || RawDraft)
            {
                _host.Notify("请先保存或撤销修改。", true);
                return;
            }
            string notice = "切换后会结束当前会话。请核对目标节点。";
            if (!uri.IsLoopback && uri.Scheme != "https") notice += "\n远程连接未加密，请改用安全地址。";
            if (!Current || !await PrismDialog.ShowConfirmAsync("切换引擎节点", $"{uri.Authority}\n{notice}",
                PrismDialogTone.Warning, "确认切换", "取消") || !Current) return;
            BackendEndpointService.SetActiveEndpoint(url, proxyUrl: prx);
        };
        var epRow = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Unit, VerticalAlignment = VerticalAlignment.Center };
        epRow.Children.Add(txtEndpoint); epRow.Children.Add(txtWsProxy); epRow.Children.Add(bApplyEndpoint);
        section.Children.Add(UiFactory.SettingsCard("IconCloud", "节点与行情代理", "引擎地址和连接行情用的代理", epRow));

        var gCfg = EngineGuardianService.Config;
        var togAutoStart = UiFactory.MakeToggle("自动启动", "手动启动", gCfg.AutoStartFullStack);
        var togAutoHeal = UiFactory.MakeToggle("自动恢复", "手动恢复", gCfg.AutoHealOnDrop);
        var togKeepAlive = UiFactory.MakeToggle("退出保留引擎", "随桌面关闭", gCfg.KeepEngineAliveOnExit);
        void PersistGuardian()
        {
            EngineGuardianService.SaveConfig(new GuardianConfig
            {
                AutoStartFullStack = togAutoStart.IsChecked == true,
                AutoHealOnDrop = togAutoHeal.IsChecked == true,
                KeepEngineAliveOnExit = togKeepAlive.IsChecked == true,
            });
            _host.Toast("已保存引擎启动与恢复选项", "ok");
        }
        togAutoStart.IsCheckedChanged += (_, _) => PersistGuardian();
        togAutoHeal.IsCheckedChanged += (_, _) => PersistGuardian();
        togKeepAlive.IsCheckedChanged += (_, _) => PersistGuardian();
        var bGuardianHeal = new Button { Content = "启动本机服务", Classes = { "primary" }, Padding = new Thickness(10, 4), FontSize = UiScale.Caption };
        bGuardianHeal.Click += async (_, _) =>
        {
            await _host.RunBusyAsync("正在启动本机引擎和看板…", async () =>
            {
                var st = _host.Guardian != null
                    ? await _host.Guardian.TriggerManualHealAsync(preferFullStack: true)
                    : await _host.Backend.EnsureFullStackReadyAsync(preferFullStack: true);
                _host.Notify(st.Message, !st.Ready);
            });
        };
        var bGuardianLog = new Button { Content = "守护日志", Classes = { "ghost" }, Padding = new Thickness(9, 4), FontSize = UiScale.Caption };
        bGuardianLog.Click += (_, _) => _host.ShowCode("本地引擎守护日志 (backend_managed.log)", BackendHostService.ReadRecentManagedLog(160));
        var gCtrlWrap = new WrapPanel { Orientation = Orientation.Horizontal, VerticalAlignment = VerticalAlignment.Center };
        foreach (Control c in new Control[] { togAutoStart, togAutoHeal, togKeepAlive, bGuardianHeal, bGuardianLog })
        {
            c.Margin = new Thickness(0, 0, 8, 2);
            gCtrlWrap.Children.Add(c);
        }
        section.Children.Add(UiFactory.SettingsCard("IconShield", "本机后台服务", "控制引擎启动、断线恢复和退出行为", gCtrlWrap));

        var togAudio = UiFactory.MakeToggle("开启音效", "静音", AudioRadarService.Enabled);
        togAudio.IsCheckedChanged += (_, _) =>
        {
            AudioRadarService.Enabled = togAudio.IsChecked == true;
            if (AudioRadarService.Enabled) AudioRadarService.PlayTradeFill();
            _host.Toast(AudioRadarService.Enabled ? "已启用提示音" : "已静音", "ok");
        };
        var bTestChime = new Button { Content = "试听提示音", Classes = { "ghost" }, Padding = new Thickness(9, 4), FontSize = UiScale.Caption };
        bTestChime.Click += (_, _) => AudioRadarService.PlayPriceAlert();
        var audioSp = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Gap, VerticalAlignment = VerticalAlignment.Center };
        audioSp.Children.Add(togAudio); audioSp.Children.Add(bTestChime);
        section = Section();
        section.Children.Add(UiFactory.SettingsCard("IconBell", "交易提示音", "用于成交、价格预警和风控提示", audioSp));

        var bOnboarding = new Button { Content = LocaleService.T("配置向导", "Configure"), Classes = { "ghost" } };
        bOnboarding.Click += (_, _) => _host.OpenOnboardingWizard(0);
        var replay = new Button { Content = LocaleService.T("进入引导模式", "Preview setup"), Classes = { "primary" } };
        replay.Click += (_, _) =>
        {
            if (TopLevel.GetTopLevel(this) is MainWindow owner) owner.ShowSetupPreview();
        };
        var guides = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Gap, Children = { replay, bOnboarding } };
        paneGeneral.Children.Insert(0, UiFactory.SettingsCard("IconBook", LocaleService.T("首次设置", "Getting started"), LocaleService.T("体验引导不会更改现有设置", "Preview without saving changes"), guides));
        foreach (var group in paneGeneral.Children.OfType<Border>())
            if (group.Child is StackPanel rows)
                foreach (var row in rows.Children.OfType<Border>())
                    row.Classes.Remove("settings-group");
        _panes["general"] = paneGeneral;
        BuildLocalPages(size, contrast, motion);

        // ─── 2A. 美股券商 (tradfi-broker · 5 大美股券商 Brand Logo 卡片网格 + 专属配置工作区) ──

        _partitionCombo = UiFactory.MakeCombo([("美股传统金融", "us_equity"), ("加密合约 Alpha-X", "crypto_omni"), ("预测市场", "prediction")], 176, 0);
        _usSessionCombo = UiFactory.MakeCombo([("23h 全时段（盘前/盘中/盘后/夜盘）", "23h"), ("仅常规交易时段", "regular"), ("常规 + 盘前盘后", "extended")], 260, 0);
        _schwabKeyBox = UiFactory.MakeInput("留空保持已存 App Key", isPassword: true);
        _schwabSecBox = UiFactory.MakeInput("留空保持已存 App Secret", isPassword: true);
        _schwabCbBox = UiFactory.MakeInput("由节点返回", mono: true);
        _schwabCbBox.Text = "https://127.0.0.1";
        _schwabCbBox.IsReadOnly = true;
        _schwabOauthRespBox = UiFactory.MakeInput("粘贴浏览器返回的完整回调地址", isPassword: true, mono: true);
        _schwabOauthRespBox.Classes.Add("settings-field");
        _schwabCbBox.Classes.Add("settings-field");
        _alpacaKeyBox = UiFactory.MakeInput("Alpaca API Key ID", isPassword: true);
        _alpacaSecBox = UiFactory.MakeInput("Alpaca API Secret Key", isPassword: true);

        _ibkrGwUrlBox = UiFactory.MakeInput("https://127.0.0.1:5000/v1/api", mono: true);
        _ibkrAccountBox = UiFactory.MakeInput("IBKR Account ID（可选）", mono: true);
        _ibkrVerifySslChk = UiFactory.MakeToggle("校验 SSL", "跳过自签", false);
        _tradierTokenBox = UiFactory.MakeInput("Tradier Bearer Access Token（留空保持已存）", isPassword: true);
        _tradierAcctBox = UiFactory.MakeInput("Tradier Account ID（可选）", mono: true);

        _moomooAcctBox = UiFactory.MakeInput("Moomoo / 富途账户 ID（可选）", mono: true);
        _moomooPwdBox = UiFactory.MakeInput("交易解锁密码（可选 · 仅实盘需要 · 留空保持已存）", isPassword: true);
        _tradfiKlineSrcCombo = UiFactory.MakeCombo([("自动优选 (Schwab/Yahoo)", "auto"), ("Charles Schwab", "schwab"), ("Yahoo Finance", "yahoo"), ("Polygon.io", "polygon"), ("自定义 HTTP 模板", "custom")], 214, 0);
        _klineFallbackChk = UiFactory.MakeToggle("自动降级", "关闭", true);
        _tradfiKlineUrlBox = UiFactory.MakeInput("https://api.example.com/klines?symbol={symbol}&interval={interval}&limit={limit}", mono: true);
        _tradfiKlineAuthBox = UiFactory.MakeInput("Authorization / X-API-Key / query:apikey", mono: true); _tradfiKlineAuthBox.Text = "Authorization";
        _tradfiKlineKeyBox = UiFactory.MakeInput("留空保持已存 K 线源 API Key", isPassword: true);

        var paneTradfi = new StackPanel { Spacing = UiScale.Gap };
        paneTradfi.Children.Add(VenueGrid(VenueBrandLogos.UsBrokers, 3, _usVenueCards, _usVenueBadges, SelectUsVenueCard));

        _schwabReauthRemindChk = UiFactory.MakeToggle("到期提醒", "关闭", true);
        var schwabHealthGrid = new StackPanel { Spacing = UiScale.Unit };
        var schwabHealthTop = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto,Auto"), ColumnSpacing = UiScale.Gap };
        var schwabHealthLeft = new StackPanel { Spacing = UiScale.Fine, VerticalAlignment = VerticalAlignment.Center };
        schwabHealthLeft.Children.Add(_schwabTokenStatusTxt);
        schwabHealthLeft.Children.Add(_schwabTokenCountdownTxt);
        var bSchwabQuickRenew = new Button { Content = "重新授权", Classes = { "ghost" }, Padding = UiScale.ButtonPadding, FontSize = UiScale.Caption, VerticalAlignment = VerticalAlignment.Center };
        bSchwabQuickRenew.Click += async (_, _) => await StartSchwabOauthAsync();
        Grid.SetColumn(schwabHealthLeft, 0); Grid.SetColumn(_schwabReauthRemindChk, 1); Grid.SetColumn(bSchwabQuickRenew, 2);
        schwabHealthTop.Children.Add(schwabHealthLeft); schwabHealthTop.Children.Add(_schwabReauthRemindChk); schwabHealthTop.Children.Add(bSchwabQuickRenew);
        schwabHealthGrid.Children.Add(schwabHealthTop);
        schwabHealthGrid.Children.Add(_schwabTokenProg);
        var schwabHealthCard = new Border
        {
            CornerRadius = UiScale.Medium, Padding = UiScale.TabPadding,
            [!Border.BackgroundProperty] = UiFactory.DynRes("SurfaceBarBrush"),
            Child = schwabHealthGrid,
        };

        var schwabDetail = new StackPanel { Spacing = UiScale.Gap };
        schwabDetail.Children.Add(BuildVenueDetailHeader(VenueBrandLogos.UsBrokers[0], "切换交易渠道", () => SetPrimaryUsVenue("schwab"), () => TestVenueAsync("schwab", false)));
        schwabDetail.Children.Add(schwabHealthCard);
        schwabDetail.Children.Add(TwoCol(UiFactory.FieldGroup("应用标识（App Key）", _schwabKeyBox, 0), UiFactory.FieldGroup("应用密钥（App Secret）", _schwabSecBox, 0)));
        schwabDetail.Children.Add(UiFactory.FieldGroup("授权回调地址", _schwabCbBox, 0));
        var oauthBtns = new WrapPanel();
        _openLogin.Click += async (_, _) => await StartSchwabOauthAsync();
        _finishLogin.Click += async (_, _) => await CompleteSchwabOauthAsync();
        var bRefreshTok = new Button { Content = "刷新授权状态", Classes = { "ghost" } };
        bRefreshTok.Click += async (_, _) => await LoadSchwabTokenHealthAsync();
        foreach (var action in new[] { _openLogin, _finishLogin, bRefreshTok })
        {
            action.Margin = new Thickness(0, 0, UiScale.Gap, UiScale.Unit);
            oauthBtns.Children.Add(action);
        }
        _reopenLogin.Click += (_, _) => OpenLogin();
        _alternateLogin.Click += async (_, _) =>
        {
            if (!LoginCurrent || _loginUri == null || Environment.TickCount64 >= _loginExpiry) { OpenLogin(); return; }
            var link = _loginUri;
            if (TopLevel.GetTopLevel(this) is not { } window) { OpenLogin(); return; }
            bool sent;
            try { sent = await window.Launcher.LaunchUriAsync(link); }
            catch (Exception) { sent = false; }
            if (!LoginCurrent || _loginUri != link) return;
            if (sent) _oauthHint.Text = "已通过系统备用入口请求打开浏览器。请登录后粘贴完整回调地址。";
            else OpenLogin();
        };
        oauthBtns.Children.Add(_reopenLogin);
        oauthBtns.Children.Add(_alternateLogin);
        schwabDetail.Children.Add(UiFactory.FieldGroup("登录后返回的完整地址", _schwabOauthRespBox, 0));
        schwabDetail.Children.Add(_oauthHint);
        schwabDetail.Children.Add(oauthBtns);
        _oauthHint.Text = "已有应用凭据可留空。首次连接请同时填写应用标识和密钥，生成链接时节点会保存这对凭据。";
        _usVenueDetailPanes["schwab"] = WrapVenueDetailCard(schwabDetail);

        var ibkrDetail = new StackPanel { Spacing = UiScale.Gap };
        ibkrDetail.Children.Add(BuildVenueDetailHeader(VenueBrandLogos.UsBrokers[1], "切换交易渠道", () => SetPrimaryUsVenue("ibkr"), () => TestVenueAsync("ibkr", false)));
        ibkrDetail.Children.Add(TwoCol(UiFactory.FieldGroup("Client Portal Gateway URL", _ibkrGwUrlBox, 0), UiFactory.FieldGroup("Account ID（可选）", _ibkrAccountBox, 0)));

        ibkrDetail.Children.Add(UiFactory.SettingsCard("IconLock", "验证网关证书", "请使用可信的网关地址和证书", _ibkrVerifySslChk));
        _usVenueDetailPanes["ibkr"] = WrapVenueDetailCard(ibkrDetail);

        var alpacaDetail = new StackPanel { Spacing = UiScale.Gap };
        alpacaDetail.Children.Add(BuildVenueDetailHeader(VenueBrandLogos.UsBrokers[2], "切换交易渠道", () => SetPrimaryUsVenue("alpaca"), () => TestVenueAsync("alpaca", false)));
        alpacaDetail.Children.Add(TwoCol(UiFactory.FieldGroup("Alpaca API Key ID（留空保持已存）", _alpacaKeyBox, 0), UiFactory.FieldGroup("Alpaca API Secret Key（留空保持已存）", _alpacaSecBox, 0)));
        _usVenueDetailPanes["alpaca"] = WrapVenueDetailCard(alpacaDetail);

        var tradierDetail = new StackPanel { Spacing = UiScale.Gap };
        tradierDetail.Children.Add(BuildVenueDetailHeader(VenueBrandLogos.UsBrokers[3], "切换交易渠道", () => SetPrimaryUsVenue("tradier"), () => TestVenueAsync("tradier", false)));
        tradierDetail.Children.Add(TwoCol(UiFactory.FieldGroup("Tradier Bearer Access Token（留空保持已存）", _tradierTokenBox, 0), UiFactory.FieldGroup("Tradier Account ID（可选）", _tradierAcctBox, 0)));
        _usVenueDetailPanes["tradier"] = WrapVenueDetailCard(tradierDetail);

        var moomooDetail = new StackPanel { Spacing = UiScale.Gap };
        moomooDetail.Children.Add(BuildVenueDetailHeader(VenueBrandLogos.UsBrokers[4], "切换交易渠道", () => SetPrimaryUsVenue("moomoo"), () => TestVenueAsync("moomoo", false)));
        moomooDetail.Children.Add(new TextBlock
        {
            Text = "行情读取使用本机已连接的富途 OpenD 和已有订阅。档位由实际返回决定，网关地址与交易环境请在服务端管理。",
            FontSize = UiScale.Caption,
            Classes = { "muted" },
            TextWrapping = TextWrapping.Wrap,
        });
        moomooDetail.Children.Add(TwoCol(UiFactory.FieldGroup("富途账户标识（可选）", _moomooAcctBox, 0),
            UiFactory.FieldGroup("交易解锁密码（留空保留）", _moomooPwdBox, 0)));
        _usVenueDetailPanes["moomoo"] = WrapVenueDetailCard(moomooDetail);

        var usDetailHost = new Grid();
        foreach (var p in _usVenueDetailPanes.Values) usDetailHost.Children.Add(p);
        paneTradfi.Children.Add(usDetailHost);
        SelectUsVenueCard("schwab");

        var usPair = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Gap, VerticalAlignment = VerticalAlignment.Center };
        usPair.Children.Add(_partitionCombo); usPair.Children.Add(_usSessionCombo);
        paneTradfi.Children.Add(UiFactory.SettingsCard("IconTimer", "默认启动市场与美股交易时段", "设置默认展示分区与 23h 扩展时段策略", usPair));

        var usKlineBody = new StackPanel { Spacing = UiScale.Gap };
        var usKRow = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Gap, VerticalAlignment = VerticalAlignment.Center };
        var bTestUsK = new Button { Content = "测美股 K 线源", Classes = { "primary" }, VerticalAlignment = VerticalAlignment.Center };
        bTestUsK.Click += async (_, _) => await TestEndpointAsync("/api/test-kline-source", new { market = "tradfi", symbol = "NVDA" }, "美股 K 线源实测");
        usKRow.Children.Add(_tradfiKlineSrcCombo); usKRow.Children.Add(_klineFallbackChk); usKRow.Children.Add(bTestUsK);
        usKlineBody.Children.Add(UiFactory.SettingsCard("IconTrade", "美股主 K 线源与自动降级兜底", "主源受限或超频时自动无感切换至备用数据源", usKRow));
        usKlineBody.Children.Add(UiFactory.FieldGroup("自定义美股 K 线 URL 模板", _tradfiKlineUrlBox, 0));
        usKlineBody.Children.Add(TwoCol(UiFactory.FieldGroup("鉴权头 / 查询参数名", _tradfiKlineAuthBox, 0), UiFactory.FieldGroup("美股 K 线 API Key（留空保持）", _tradfiKlineKeyBox, 0)));
        var bClrUsK = new Button { Content = "清除美股 K 线密钥", Classes = { "ghost" }, HorizontalAlignment = HorizontalAlignment.Left };
        bClrUsK.Click += async (_, _) => await ClearSecretAsync("kline_tradfi_api_key", "美股 K 线密钥");
        usKlineBody.Children.Add(bClrUsK);
        paneTradfi.Children.Add(UiFactory.SettingsExpander("IconTrade", "美股自定义 K 线数据源与回退链", usKlineBody));
        _panes["tradfi-broker"] = paneTradfi;

        // ─── 2B. 加密交易所 (crypto-exchange · 7 大交易所 Brand Logo 卡片网格 + 专属凭据配置) ──

        _cryptoUniverseBox = UiFactory.MakeInput("BTCUSDT, ETHUSDT, SOLUSDT, BNBUSDT", mono: true);
        _cryptoBaseUrlBox = UiFactory.MakeInput("留空使用官方主网", mono: true);
        _cryptoAddress = UiFactory.FieldGroup("当前交易所网关（留空使用官方地址）", _cryptoBaseUrlBox, 0);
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

        var paneCryptoEx = new StackPanel { Spacing = UiScale.Gap };
        paneCryptoEx.Children.Add(VenueGrid(VenueBrandLogos.CryptoExchanges, 4, _cryptoVenueCards, _cryptoVenueBadges, SelectCryptoVenueCard));

        Control MakeCryptoDetail(int idx, params Control[] fields)
        {
            var m = VenueBrandLogos.CryptoExchanges[idx];
            var sp = new StackPanel { Spacing = UiScale.Gap };
            sp.Children.Add(BuildVenueDetailHeader(m, "切换交易渠道", () => SetPrimaryCryptoVenue(m.Id), () => TestVenueAsync(m.Id, true)));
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

        paneCryptoEx.Children.Add(UiFactory.SettingsExpander("IconSettings", "观察池与交易所网关",
            TwoCol(UiFactory.FieldGroup("加密观察池（逗号分隔）", _cryptoUniverseBox, 0), _cryptoAddress)));

        var crKlineBody = new StackPanel { Spacing = UiScale.Gap };
        var crKRow = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Gap, VerticalAlignment = VerticalAlignment.Center };
        var bTestCrK = new Button { Content = "测加密 K 线源", Classes = { "primary" }, VerticalAlignment = VerticalAlignment.Center };
        bTestCrK.Click += async (_, _) => await TestEndpointAsync("/api/test-kline-source", new { market = "crypto", symbol = "BTCUSDT" }, "加密 K 线源实测");
        crKRow.Children.Add(_cryptoKlineSrcCombo); crKRow.Children.Add(bTestCrK);
        crKlineBody.Children.Add(UiFactory.SettingsCard("IconTrade", "加密主 K 线数据源", "可切换主交易所或配置私有加速代理", crKRow));
        crKlineBody.Children.Add(UiFactory.FieldGroup("自定义加密 K 线 URL 模板", _cryptoKlineUrlBox, 0));
        crKlineBody.Children.Add(TwoCol(UiFactory.FieldGroup("鉴权头 / 参数名", _cryptoKlineAuthBox, 0), UiFactory.FieldGroup("加密 K 线 API Key（留空保持）", _cryptoKlineKeyBox, 0)));
        var bClrCrK = new Button { Content = "清除加密 K 线密钥", Classes = { "ghost" }, HorizontalAlignment = HorizontalAlignment.Left };
        bClrCrK.Click += async (_, _) => await ClearSecretAsync("kline_crypto_api_key", "加密 K 线密钥");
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
            if (_applying) return;
            _llmKeyBox.Text = "";
            ApplyLlmProviderDefaults(UiFactory.GetComboTag(_llmProvCombo, "ollama"), overwriteModel: true);
        };

        var paneLlm = new StackPanel { Spacing = UiScale.Gap };
        var llmTopRight = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Gap, VerticalAlignment = VerticalAlignment.Center };
        var bTestLlm = new Button { Content = "测试大模型连通", Classes = { "primary" } };
        bTestLlm.Click += async (_, _) => await TestLlmWithCurrentFormAsync();
        llmTopRight.Children.Add(_llmEnabledChk); llmTopRight.Children.Add(bTestLlm);
        paneLlm.Children.Add(UiFactory.SettingsCard("IconBrain", "模型服务", "用于研究分析、策略复核与新闻摘要", llmTopRight));

        var llmPair = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Gap, VerticalAlignment = VerticalAlignment.Center };
        llmPair.Children.Add(_llmProvCombo); llmPair.Children.Add(_llmModelBox);
        paneLlm.Children.Add(UiFactory.SettingsCard("IconBrain", "推理服务商与模型名称", "切换服务商自动联动推荐模型、官方端点与对应独立加密密钥位", llmPair));

        var llmBody = new StackPanel { Spacing = UiScale.Gap };
        var keyMetaRow = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Gap, VerticalAlignment = VerticalAlignment.Center };
        keyMetaRow.Children.Add(_llmKeyStateTxt);
        var bClrLlmKey = new Button { Content = "清除当前服务商密钥", Classes = { "ghost" }, Padding = new Thickness(9, 3), FontSize = UiScale.Caption };
        bClrLlmKey.Click += async (_, _) =>
        {
            string sk = GetLlmSecretKeyForProvider(UiFactory.GetComboTag(_llmProvCombo, "ollama"));
            if (string.IsNullOrEmpty(sk)) { _host.Notify("Ollama 本地模型无需密钥"); return; }
            await ClearSecretAsync(sk, $"{UiFactory.GetComboTag(_llmProvCombo)} 密钥");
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
        llmBody.Children.Add(ThreeCol(
            UiFactory.FieldGroup("催化刷新间隔 (分)", _llmRefreshMinBox, 0),
            UiFactory.FieldGroup("缓存最大时效 (分)", _llmMaxAgeMinBox, 0),
            UiFactory.FieldGroup("新闻回看小时数", _llmLookbackBox, 0)));
        llmBody.Children.Add(UiFactory.SettingsCard("IconCode", "JSON 容错回退", "严格结构化解析", _llmJsonStrictChk));
        paneLlm.Children.Add(UiFactory.SettingsExpander("IconSettings", "快捷模型预设、独立端点密钥与全部推理超参", llmBody, isExpanded: true));
        RebuildLlmModelChips("ollama");
        _panes["llm"] = paneLlm;

        // ─── 4. 策略与进化 (strategy · 1:1 对齐并超越 Web 看板：冻结守护 + 3 预设卡 + 基准/槽位 + 自定义 .py 工作台 + 策略库) ──

        _benchCombo = UiFactory.MakeCombo([("标普 500 (SPY)", "SPY"), ("纳指 100 (QQQ)", "QQQ"), ("比特币 (BTCUSDT)", "BTCUSDT")], 170, 0);
        _autoEvoChk = UiFactory.MakeToggle("已开启", "手动模式", true);
        _autoIncubChk = UiFactory.MakeToggle("自动孵化", "关闭", true);
        _autoShadowChk = UiFactory.MakeToggle("自动影子盘", "关闭", true);
        _dynPoolChk = UiFactory.MakeToggle("开启", "关闭", true);
        _unlockAllStratChk = UiFactory.MakeToggle("全部策略", "限定策略", false);
        _unlockAllStratChk.IsEnabled = false;
        _customPoolBox = UiFactory.MakeInput("如：NVDA, MU, AVGO, TSM, PLTR, META, AMZN", mono: true);
        _ctaLookbackBox = UiFactory.MakeInput("20", mono: true); _ctaLookbackBox.Text = "20";
        _ctaTargetVolBox = UiFactory.MakeInput("15", mono: true); _ctaTargetVolBox.Text = "15";
        _ctaRebalBarsBox = UiFactory.MakeInput("8", mono: true); _ctaRebalBarsBox.Text = "8";
        _ctaTurnBufBox = UiFactory.MakeInput("0.30", mono: true); _ctaTurnBufBox.Text = "0.30";
        _ctaCorrDampBox = UiFactory.MakeInput("0.65", mono: true); _ctaCorrDampBox.Text = "0.65";
        _customPyNameBox = UiFactory.MakeInput("my_alpha_strategy.py", mono: true); _customPyNameBox.Text = "my_alpha_strategy.py";
        _customPyCodeBox = new TextBox { AcceptsReturn = true, Height = 170, FontSize = UiScale.Caption, VerticalContentAlignment = VerticalAlignment.Top, Watermark = "粘贴策略源码，或选择本地文件、载入示例模板" };
        _customPyCodeBox.Bind(TextBox.FontFamilyProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("FontMono"));
        _customPyNameBox.PropertyChanged += OnStrategyDraftChanged;
        _customPyCodeBox.PropertyChanged += OnStrategyDraftChanged;

        foreach (var (_, toggle) in DispatcherFields())
        {
            toggle.IsEnabled = false;
            toggle.IsChecked = false;
            toggle.IsCheckedChanged += async (_, _) => await SaveDispatcherConfigAsync(toggle);
        }

        var paneStrat = new StackPanel { Spacing = UiScale.Gap };
        _freezeBanner = new Border
        {
            CornerRadius = UiScale.Medium,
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
            var cSp = new StackPanel { Spacing = UiScale.Unit };
            var h = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
            h.Children.Add(new TextBlock { Text = pr.Item1, FontSize = UiScale.Body, FontWeight = FontWeight.SemiBold, VerticalAlignment = VerticalAlignment.Center });
            var bg = UiFactory.Badge($"波动 {pr.Item5}%", out _, pr.Item3, $"#22{pr.Item3.TrimStart('#')}");
            Grid.SetColumn(bg, 1); h.Children.Add(bg);
            cSp.Children.Add(h);
            cSp.Children.Add(new TextBlock { Text = pr.Item2, FontSize = UiScale.Caption, Classes = { "muted" } });
            cSp.Children.Add(new TextBlock { Text = $"回看 {pr.Item4}d · 再平衡 {pr.Item6} · 阻尼 {pr.Item8}", FontSize = UiScale.Micro, Classes = { "caption", "mono" } });
            var pCard = new Border { CornerRadius = UiScale.Medium, BorderThickness = new Thickness(1), Padding = new Thickness(12, 10), Cursor = new Cursor(StandardCursorType.Hand), Child = cSp };
            pCard.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceGroupBrush"));
            pCard.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderGroupBrush"));
            pCard.PointerPressed += (_, _) =>
            {
                _ctaLookbackBox.Text = pr.Item4;
                _ctaTargetVolBox.Text = pr.Item5;
                _ctaRebalBarsBox.Text = pr.Item6;
                _ctaTurnBufBox.Text = pr.Item7;
                _ctaCorrDampBox.Text = pr.Item8;
                _host.Toast($"已填入「{pr.Item1}」参数，请核对后保存");
            };
            Grid.SetColumn(pCard, i * 2);
            ctaPresetGrid.Children.Add(pCard);
        }
        paneStrat.Children.Add(ctaPresetGrid);

        var sPair = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Gap };
        var strategies = new Button { Content = "前往引擎", Classes = { "ghost" } };
        strategies.Click += (_, _) => _host.Navigate("engine");
        sPair.Children.Add(_strategyCurrent);
        sPair.Children.Add(strategies);
        var reloadCatalog = new Button { Content = "刷新目录", Classes = { "ghost" } };
        reloadCatalog.Click += async (_, _) => await LoadStrategiesCatalogAsync();
        sPair.Children.Add(reloadCatalog);
        paneStrat.Children.Add(UiFactory.SettingsCard("IconSpark", "当前策略", "美股模拟盘每次启用一个策略，切换保留原有持仓", sPair));
        paneStrat.Children.Add(UiFactory.SettingsExpander("IconSpark", "策略目录",
            _strategyCatalogSp, isExpanded: true));

        var ctaBody = new StackPanel { Spacing = UiScale.Gap };
        ctaBody.Children.Add(FourCol(
            UiFactory.FieldGroup("CTA 回看天数 (5~252)", _ctaLookbackBox, 0),
            UiFactory.FieldGroup("目标年化波动 (%)", _ctaTargetVolBox, 0),
            UiFactory.FieldGroup("再平衡周期 (根)", _ctaRebalBarsBox, 0),
            UiFactory.FieldGroup("换手死区缓冲", _ctaTurnBufBox, 0)));
        ctaBody.Children.Add(TwoCol(
            UiFactory.FieldGroup("组合相关性去拥挤阻尼 (0~1)", _ctaCorrDampBox, 0),
            UiFactory.SettingsCard("IconMarket", "业绩大盘基准", "收益与超额对比基线", _benchCombo)));
        var slotRow = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Unit, VerticalAlignment = VerticalAlignment.Center };
        slotRow.Children.Add(new TextBlock { Text = "并发槽位快捷档：", FontSize = UiScale.Caption, Classes = { "muted" }, VerticalAlignment = VerticalAlignment.Center });
        foreach (var (slots, pct) in new[] { (3, "0.58"), (10, "0.20"), (20, "0.12"), (50, "0.06"), (100, "0.03") })
        {
            int cs = slots; string cp = pct;
            var sb = new Button { Content = cs.ToString(), Classes = { "ghost" }, Padding = new Thickness(9, 3), FontSize = UiScale.Caption };
            sb.Click += (_, _) =>
            {
                SelectSection("risk");
                _riskMaxPosBox!.Text = cs.ToString();
                _riskMaxPosPctBox!.Text = cp;
                _host.Notify("已填入仓位草稿，请核对后保存。");
            };
            slotRow.Children.Add(sb);
        }
        ctaBody.Children.Add(slotRow);
        paneStrat.Children.Add(UiFactory.SettingsExpander("IconSpark", "CTA 组合核心参数、大盘基准与并发槽位", ctaBody, isExpanded: true));

        var evoRight = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Gap, VerticalAlignment = VerticalAlignment.Center };
        evoRight.Children.Add(_autoEvoChk); evoRight.Children.Add(_autoIncubChk); evoRight.Children.Add(_autoShadowChk);
        var bGoDisp = new Button { Content = "前往 AI 调度台 →", Classes = { "ghost" }, Padding = new Thickness(10, 4), FontSize = UiScale.Caption };
        bGoDisp.Click += (_, _) => _host.Navigate("research");
        evoRight.Children.Add(bGoDisp);
        paneStrat.Children.Add(UiFactory.SettingsCard("IconResearch", "Research OS 自动策略进化、孵化与影子盘", "达标候选自动进入模拟影子盘验真，绝不未经审批接入实盘", evoRight));

        var poolBody = new StackPanel { Spacing = UiScale.Gap };
        poolBody.Children.Add(UiFactory.SettingsCard("IconSpark", "启用月度动态宽池选股", "自动从高流动性龙头池滚动更新研究样本", _dynPoolChk));
        poolBody.Children.Add(UiFactory.SettingsCard("IconKey", "实盘策略范围", "显示节点当前授权范围。可在总览或引擎页核对实盘授权。", _unlockAllStratChk));
        poolBody.Children.Add(UiFactory.FieldGroup("自定义美股标的池（逗号分隔，留空使用系统宽池）", _customPoolBox, 0));
        paneStrat.Children.Add(UiFactory.SettingsExpander("IconSettings", "动态宽池与自定义美股标的池", poolBody));

        // 自定义 / 第三方 .py 策略插件工作台（默认展开 · 支持浏览本地 .py 文件 + 6 关 AST 安全沙箱 + 已注册策略目录）
        var pyBody = new StackPanel { Spacing = UiScale.Gap };
        var pyBar = new WrapPanel { Orientation = Orientation.Horizontal };
        _customPyNameBox.Width = 210;
        _customPyNameBox.Margin = new Thickness(0, 0, 8, 4);
        var bBrowsePy = new Button { Content = "选择文件", Classes = { "ghost" }, Margin = new Thickness(0, 0, 8, 4) };
        bBrowsePy.Click += async (_, _) => await BrowseLocalPyStrategyAsync();
        var bLoadTpl = new Button { Content = "载入模板", Classes = { "ghost" }, Margin = new Thickness(0, 0, 8, 4) };
        bLoadTpl.Click += async (_, _) => await LoadCustomStrategyTemplateAsync();
        var bUploadPy = new Button { Content = "检查并导入", Classes = { "primary" }, Margin = new Thickness(0, 0, 8, 4) };
        bUploadPy.Click += async (_, _) => await UploadCustomStrategyAsync();
        pyBar.Children.Add(_customPyNameBox); pyBar.Children.Add(bBrowsePy); pyBar.Children.Add(bLoadTpl); pyBar.Children.Add(bUploadPy);
        pyBody.Children.Add(pyBar);
        pyBody.Children.Add(_customPyCodeBox);
        pyBody.Children.Add(_customAstResultSp);
        paneStrat.Children.Add(UiFactory.SettingsExpander("IconCode", "自定义策略", pyBody, isExpanded: true));
        _panes["strategy"] = paneStrat;

        // ─── 5. 加密合约 (crypto-ops · 完整 11 项参数 · 去掉定宽让 4 列自适应撑满) ─
        _cryptoPaperCapBox = UiFactory.MakeInput("10000", 0, mono: true); _cryptoPaperCapBox.Text = "10000";
        _futuresLiveCapBox = UiFactory.MakeInput("100", 0, mono: true); _futuresLiveCapBox.Text = "100";
        _cryptoLevBox = UiFactory.MakeInput("3", 0, mono: true); _cryptoLevBox.Text = "3";
        _futuresRiskPctBox = UiFactory.MakeInput("1.5", 0, mono: true); _futuresRiskPctBox.Text = "1.5";
        _cryptoDailyDdBox = UiFactory.MakeInput("1 至 100", 0, mono: true);
        _cryptoBeRBox = UiFactory.MakeInput("1.2", 0, mono: true); _cryptoBeRBox.Text = "1.2";
        _cryptoTrailAtrBox = UiFactory.MakeInput("2.2", 0, mono: true); _cryptoTrailAtrBox.Text = "2.2";
        _cryptoMakerOnlyChk = UiFactory.MakeToggle("Maker 优先", "混合", true);
        _cryptoWsFastChk = UiFactory.MakeToggle("行情推送", "轮询", true);
        _leverageModeCombo = UiFactory.MakeCombo([("自动", "auto"), ("固定", "fixed")], 190, 0);

        var paneCrOps = new StackPanel { Spacing = UiScale.Gap };
        var autoPerps = UiFactory.MakeToggle("自动切换", "关闭", host.AutoTradfiPerps);
        autoPerps.IsCheckedChanged += (_, _) => host.SetAutoTradfiPerps(autoPerps.IsChecked == true);
        paneCrOps.Children.Add(UiFactory.SettingsCard("IconSpark", "传统资产永续行情",
            "币安现货下查看传统资产永续时，自动读取币安永续行情。仅看盘，不切换交易账户。", autoPerps));
        paneCrOps.Children.Add(UiFactory.SettingsCard("IconLeverage", "杠杆模式", "固定模式使用下方的杠杆倍数，自动模式由引擎决定。", _leverageModeCombo));

        var crCapBody = new StackPanel { Spacing = UiScale.Gap };
        crCapBody.Children.Add(FourCol(
            UiFactory.ParamTile("模拟本金上限", "USD ($)", "模拟账户的本金上限", _cryptoPaperCapBox),
            UiFactory.ParamTile("实盘资金硬顶", "USD ($)", "真实合约单账户允许动用的绝对资金上限", _futuresLiveCapBox),
            UiFactory.ParamTile("杠杆倍数", "1 至 30", "超过 20 倍仅适用于模拟沙盒", _cryptoLevBox),
            UiFactory.ParamTile("单笔最大风险", "% NAV", "单笔交易触发止损时允许亏损的净值比例", _futuresRiskPctBox)));
        crCapBody.Children.Add(ThreeCol(
            UiFactory.ParamTile("实盘回撤上限", "%", "合约实盘策略的回撤停止阈值", _cryptoDailyDdBox),
            UiFactory.ParamTile("保本止损触发", "R 倍数", "浮盈达到 N 倍初始风险后自动上移至成本价", _cryptoBeRBox),
            UiFactory.ParamTile("移动止盈回撤", "× ATR", "盈利趋势中按波动率倍数动态追踪锁盈", _cryptoTrailAtrBox)));
        paneCrOps.Children.Add(UiFactory.SettingsExpander("IconCrypto", "资金上限、杠杆与止损", crCapBody, isExpanded: true));
        paneCrOps.Children.Add(UiFactory.SettingsCard("IconTrade", "优先限价挂单", "尽量提供流动性，成交与费率以交易所为准", _cryptoMakerOnlyChk));
        paneCrOps.Children.Add(UiFactory.SettingsCard("IconSpark", "行情推送", "按当前渠道支持情况刷新盘口与标记价格", _cryptoWsFastChk));
        _panes["crypto-ops"] = paneCrOps;

        // ─── 6. 预测市场 (prediction · 完整 10 项 + 币安预测探测 · 去掉定宽撑满 4 列) ─
        _predProvCombo = UiFactory.MakeCombo([("Polymarket CLOB", "polymarket"), ("Binance 预测轨道", "binance_prediction")], 210, 0);
        _predCapBox = UiFactory.MakeInput("500", 0, mono: true); _predCapBox.Text = "500";
        _predKellyBox = UiFactory.MakeInput("0.25", 0, mono: true); _predKellyBox.Text = "0.25";
        _predMinEdgeBox = UiFactory.MakeInput("4.0", 0, mono: true); _predMinEdgeBox.Text = "4.0";
        _predDailyLossCapBox = UiFactory.MakeInput("50", 0, mono: true); _predDailyLossCapBox.Text = "50";
        _predEarlyTpBox = UiFactory.MakeInput("0.88", 0, mono: true); _predEarlyTpBox.Text = "0.88";
        _predRfRateBox = UiFactory.MakeInput("4.5", 0, mono: true); _predRfRateBox.Text = "4.5";
        _predMaxStakeBox = UiFactory.MakeInput("单笔预算", 160, mono: true);
        _predReqClobChk = UiFactory.MakeToggle("强制校验", "关闭", true);

        _predShortShadowChk = UiFactory.MakeToggle("开启", "关闭", false);
        _polyKeyBox = UiFactory.MakeInput("0x...（Polymarket 私钥，留空保持已存）", isPassword: true);
        _polyFunderBox = UiFactory.MakeInput("0x...（EOA 直连可留空）", mono: true);

        var panePred = new StackPanel { Spacing = UiScale.Gap };
        panePred.Children.Add(VenueGrid(VenueBrandLogos.PredictionVenues, 2, _predVenueCards, _predVenueBadges, SelectPredVenueCard));

        var polyDetail = new StackPanel { Spacing = UiScale.Gap };
        polyDetail.Children.Add(BuildVenueDetailHeader(VenueBrandLogos.PredictionVenues[0], "选择预测平台", () => SetPrimaryPredVenue("polymarket"), null));
        polyDetail.Children.Add(TwoCol(UiFactory.FieldGroup("签名私钥（EIP-712）", _polyKeyBox, 0), UiFactory.FieldGroup("资金代理地址（可选）", _polyFunderBox, 0)));
        var bClrPoly = new Button { Content = "清除已存私钥", Classes = { "ghost" }, HorizontalAlignment = HorizontalAlignment.Left };
        bClrPoly.Click += async (_, _) => await ClearSecretAsync("polymarket_private_key", "Polymarket 私钥");
        polyDetail.Children.Add(bClrPoly);
        _predVenueDetailPanes["polymarket"] = WrapVenueDetailCard(polyDetail);

        var bnPredDetail = new StackPanel { Spacing = UiScale.Gap };
        bnPredDetail.Children.Add(BuildVenueDetailHeader(VenueBrandLogos.PredictionVenues[1], "选择预测平台", () => SetPrimaryPredVenue("binance_prediction"), () => ProbeBinancePredAsync()));
        bnPredDetail.Children.Add(_predBnProbeTxt);
        _predVenueDetailPanes["binance_prediction"] = WrapVenueDetailCard(bnPredDetail);

        var predDetailHost = new Grid();
        foreach (var pd in _predVenueDetailPanes.Values) predDetailHost.Children.Add(pd);
        panePred.Children.Add(predDetailHost);
        var sources = PredictionSources.Read();
        ComboBox Source(bool binance) => UiFactory.MakeCombo([("Polymarket", "poly"), ("币安预测", "binance")], UiScale.Navigation, binance ? 1 : 0);
        var depthSource = Source(sources.Binance);
        var paperSource = Source(sources.Paper);
        depthSource.SelectionChanged += (_, _) => (PredictionSources.Read() with { Binance = depthSource.SelectedIndex == 1 }).Save();
        paperSource.SelectionChanged += (_, _) => (PredictionSources.Read() with { Paper = paperSource.SelectedIndex == 1 }).Save();
        panePred.AttachedToVisualTree += (_, _) => paperSource.SelectedIndex = PredictionSources.Read().Paper ? 1 : 0;
        panePred.Children.Add(UiFactory.SettingsCard("IconPrediction", "预测盘口来源", "切换事件列表与盘口，不改变实盘渠道。", depthSource));
        panePred.Children.Add(UiFactory.SettingsCard("IconPrediction", "手动模拟盘口", "币安使用独立会话模拟，不影响原账本或自动调度。", paperSource));
        SelectPredVenueCard("polymarket");

        var prediction = new Button { Content = "前往预测市场", Classes = { "ghost" } };
        prediction.Click += (_, _) => _host.Navigate("prediction");
        panePred.Children.Add(UiFactory.SettingsCard("IconPrediction", "自动巡航", "在预测市场核对事件范围、运行状态及模拟模式。", prediction));
        var predParamsBody = new StackPanel { Spacing = UiScale.Gap };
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
        predParamsBody.Children.Add(UiFactory.SettingsCard("IconShield", "单笔金额上限", "单位为美元，实际额度还受准入规则约束", _predMaxStakeBox));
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
        _riskExtSlipBox = UiFactory.MakeInput("0 至 30", mono: true);
        _riskPaperFeeBox = UiFactory.MakeInput("0", mono: true); _riskPaperFeeBox.Text = "0";
        _riskPaperSlipBox = UiFactory.MakeInput("0", mono: true); _riskPaperSlipBox.Text = "0";
        _riskTifCombo = UiFactory.MakeCombo([("当日有效", "day"), ("撤销前有效", "gtc")], 0, 0);
        _riskCancelCyclesBox = UiFactory.MakeInput("2", mono: true); _riskCancelCyclesBox.Text = "2";
        _riskExtSpreadBox = UiFactory.MakeInput("35", mono: true); _riskExtSpreadBox.Text = "35";
        _riskOvernightSpreadBox = UiFactory.MakeInput("50", mono: true); _riskOvernightSpreadBox.Text = "50";
        _riskExtPosScaleBox = UiFactory.MakeInput("0.75", mono: true); _riskExtPosScaleBox.Text = "0.75";
        _riskOvernightPosScaleBox = UiFactory.MakeInput("0.50", mono: true); _riskOvernightPosScaleBox.Text = "0.50";
        _riskExtLimitOffBox = UiFactory.MakeInput("2", mono: true); _riskExtLimitOffBox.Text = "2";
        _riskExtAuctionBufChk = UiFactory.MakeToggle("开启缓冲", "关闭", true);

        var paneRisk = new StackPanel { Spacing = UiScale.Gap };
        paneRisk.Children.Add(new TextBlock { Text = "仓位、止损和日亏损按小数比例填写，0.08 表示 8%。点差与滑点按基点填写。",
            Classes = { "muted" }, TextWrapping = TextWrapping.Wrap, Margin = new Thickness(2, 0, 0, 4) });

        var rCoreBody = new StackPanel { Spacing = UiScale.Gap };
        rCoreBody.Children.Add(FourCol(
            UiFactory.FieldGroup("模拟盘初始资金 ($)", _riskCapitalBox, 0),
            UiFactory.FieldGroup("最大同时持仓数", _riskMaxPosBox, 0),
            UiFactory.FieldGroup("单股最大仓位比例", _riskMaxPosPctBox, 0),
            UiFactory.FieldGroup("日内止损比例", _riskStopLossBox, 0)));
        rCoreBody.Children.Add(FourCol(
            UiFactory.FieldGroup("单日最大亏损熔断", _riskDailyLossBox, 0),
            UiFactory.FieldGroup("单日最大委托 (0不限)", _riskMaxOrdersDayBox, 0),
            UiFactory.FieldGroup("引擎循环间隔 (秒)", _riskLoopSecBox, 0),
            UiFactory.FieldGroup("最大允许点差 (bps)", _riskMaxSpreadBox, 0)));
        paneRisk.Children.Add(UiFactory.SettingsExpander("IconShield", "账户资金、持仓上限与熔断红线（8 项核心参数）", rCoreBody, isExpanded: true));

        var rMicroBody = new StackPanel { Spacing = UiScale.Gap };
        rMicroBody.Children.Add(FourCol(
            UiFactory.FieldGroup("限价保护偏移 (bps)", _riskLimitOffsetBox, 0),
            UiFactory.FieldGroup("最大限价偏离 (%)", _riskMaxLimitDevBox, 0),
            UiFactory.FieldGroup("报价最大过期 (秒)", _riskMaxQuoteAgeBox, 0),
            UiFactory.FieldGroup("延长时段额外滑点 (bps)", _riskExtSlipBox, 0)));
        rMicroBody.Children.Add(FourCol(
            UiFactory.FieldGroup("委托有效期 (TIF)", _riskTifCombo, 0),
            UiFactory.FieldGroup("未成交撤单周期数", _riskCancelCyclesBox, 0),
            UiFactory.FieldGroup("模拟盘双边手续费 (bps)", _riskPaperFeeBox, 0),
            UiFactory.FieldGroup("模拟盘冲击滑点 (bps)", _riskPaperSlipBox, 0)));
        paneRisk.Children.Add(UiFactory.SettingsExpander("IconTrade", "微观限价保护、委托有效期、行情鲜度与模拟损耗（8 项）", rMicroBody, isExpanded: true));

        var rExtBody = new StackPanel { Spacing = UiScale.Gap };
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
        var alBtns = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Gap, VerticalAlignment = VerticalAlignment.Center };
        var bTestWh = new Button { Content = "发送测试推送", Classes = { "primary" } };
        bTestWh.Click += async (_, _) => await TestEndpointAsync("/api/test-webhook", new { webhook_url = (_webhookUrlBox.Text ?? "").Trim() }, "Webhook 通知测试");
        var bClrWh = new Button { Content = "清除地址", Classes = { "ghost" } };
        bClrWh.Click += async (_, _) => await ClearSecretAsync("alert_webhook_url", "通知地址");
        alBtns.Children.Add(bTestWh); alBtns.Children.Add(bClrWh);

        var paneAlerts = new StackPanel { Spacing = UiScale.Gap };
        paneAlerts.Children.Add(UiFactory.SettingsCard("IconBell", "启用实时风控与成交推送", "支持飞书 / 钉钉 / Discord / 企业微信机器人", _webhookEnabledChk));
        paneAlerts.Children.Add(UiFactory.SettingsCard("IconBell", "Webhook 连通性测试与清理", "立即发送一条测试消息或清除已保存的回调密钥", alBtns));
        paneAlerts.Children.Add(UiFactory.SettingsExpander("IconKey", "Webhook 回调地址配置", UiFactory.FieldGroup("Webhook URL", _webhookUrlBox, 0), isExpanded: true));
        _panes["alerts"] = paneAlerts;

        // ─── 9. 云端节点 (engine · 含 5 大市场延迟测速) ────────────────
        _cloudEnabledChk = UiFactory.MakeToggle("已启用", "仅本地", false);
        _cloudUrlBox = UiFactory.MakeInput("http://127.0.0.1:18770 或 https://tokyo-exec.ts.net", mono: true);
        _cloudTokenBox = UiFactory.MakeInput("输入 ≥16 位共享 HMAC-SHA256 密钥（留空保留）", isPassword: true);
        var bNetBench = _testMarkets;
        var results = UiFactory.BentoPane("市场连接诊断", _marketTiming);
        results.IsVisible = false;
        bNetBench.Click += async (_, _) =>
        {
            if (!bNetBench.IsEnabled) return;
            results.IsVisible = true;
            bNetBench.IsEnabled = false;
            try { await RunNetBenchAsync(); }
            finally { bNetBench.IsEnabled = true; }
        };

        var paneEngine = new StackPanel { Spacing = UiScale.Gap };
        paneEngine.Children.Add(UiFactory.SettingsCard("IconCloud", "云端执行节点中继开关", "开启后将实盘签发指令转发至低延迟东京/新加坡节点", _cloudEnabledChk));
        paneEngine.Children.Add(UiFactory.SettingsCard("IconTimer", "5 大金融市场实测网络延迟", "一键并行探测 Binance / Bybit / OKX / Schwab / Polymarket 连通耗时", bNetBench));
        paneEngine.Children.Add(results);
        paneEngine.Children.Add(UiFactory.SettingsExpander("IconCloud", "远程云端执行节点地址与 HMAC-SHA256 密钥",
            TwoCol(UiFactory.FieldGroup("远程节点地址", _cloudUrlBox, 0), UiFactory.FieldGroup("HMAC-SHA256 共享密钥", _cloudTokenBox, 0)), isExpanded: true));
        _panes["engine"] = paneEngine;

        // ─── 10. 金库与密码 (security-vault · 含管理员账号保护 + 安全体检) ─
        _vault = new VaultPane(_host);
        _adminAuthEnabledChk = UiFactory.MakeToggle("启用", "关闭", false);
        _adminUserBox = UiFactory.MakeInput("用户名", mono: true);
        _adminDisplayBox = UiFactory.MakeInput("显示昵称");
        _adminCurPwBox = UiFactory.MakeInput("验证当前管理员密码", isPassword: true);
        _adminNewPwBox = UiFactory.MakeInput("新密码（至少 6 位，留空不改密）", isPassword: true);
        _adminNewPw2Box = UiFactory.MakeInput("再次确认新密码", isPassword: true);

        var paneVault = new StackPanel { Spacing = UiScale.Unit };
        paneVault.Children.Add(_vault);

        paneVault.Children.Add(_adminInfo);
        _adminBody.Children.Add(UiFactory.SettingsCard("IconLock", "管理员密码登录", "修改密码或关闭保护需要当前密码", _adminAuthEnabledChk));
        _adminBody.Children.Add(TwoCol(UiFactory.FieldGroup("管理员用户名", _adminUserBox, 0), UiFactory.FieldGroup("显示昵称", _adminDisplayBox, 0)));
        _adminBody.Children.Add(TwoCol(UiFactory.FieldGroup("新管理员密码", _adminNewPwBox, 0), UiFactory.FieldGroup("确认新密码", _adminNewPw2Box, 0)));
        _adminBody.Children.Add(UiFactory.FieldGroup("当前密码", _adminCurPwBox, 0));
        var bChgPw = new Button { Content = "保存登录设置", Classes = { "primary" }, HorizontalAlignment = HorizontalAlignment.Left };
        bChgPw.Click += async (_, _) => await ChangeAdminPasswordAsync();
        _adminBody.Children.Add(bChgPw);
        paneVault.Children.Add(UiFactory.SettingsExpander("IconKey", "管理员账户", _adminBody, isExpanded: true));

        var bSecAudit = new Button { Content = "执行一键安全审计", Classes = { "ghost" } };
        bSecAudit.Click += async (_, _) => await RunSecurityAuditAsync();
        paneVault.Children.Add(UiFactory.SettingsCard("IconShield", "防篡改审计链与系统安全体检", "核验审计哈希链完整性与密钥隔离状态", bSecAudit));
        paneVault.Children.Add(new Border { Classes = { "bento-pane" }, Padding = new Thickness(12, 9), Child = _secAuditTxt });
        _panes["security-vault"] = paneVault;

        // ─── 11. Agent 审批 (agent-hub · 1:1 对齐 Web 看板：4 KPI + 审批提案队列 + 13 端 MCP + 插件启停/脚手架 + 工具下拉试跑 + 算力压测 + 审计流) ─

        _ahAllowWriteChk = UiFactory.MakeToggle("Tier-1 模拟写", "Tier-0 仅只读", false);
        _ahClientCombo = UiFactory.MakeCombo([("Claude Desktop", "claude_desktop"), ("Cursor IDE", "cursor"), ("Windsurf", "windsurf"), ("Antigravity", "antigravity")], 220, 0);
        _ahConfigPreBox = new TextBox { IsReadOnly = true, AcceptsReturn = true, Height = 128, FontSize = UiScale.Caption, VerticalContentAlignment = VerticalAlignment.Top };
        _ahConfigPreBox.Bind(TextBox.FontFamilyProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("FontMono"));
        _ahScaffNameBox = UiFactory.MakeInput("插件标识符，如 my_alpha_factor", 0, mono: true);
        _ahScaffKindCombo = UiFactory.MakeCombo([("因子插件 (factor)", "factor"), ("策略插件 (strategy)", "strategy"), ("数据源 (data_source)", "data_source"), ("风控监控 (monitor)", "monitor")], 180, 0);
        _ahScaffDescBox = UiFactory.MakeInput("一句话说明该插件用途（可选）", 0);
        _ahToolCombo = UiFactory.MakeCombo([("get_market_overview", "get_market_overview")], 230, 0);
        _ahToolArgsBox = UiFactory.MakeInput("{}", 0, mono: true); _ahToolArgsBox.Text = "{}";
        _ahClientCombo.SelectionChanged += (_, _) => RenderAgentMcpPreview();
        _ahAllowWriteChk.IsCheckedChanged += (_, _) => RenderAgentMcpPreview();

        var paneAgent = new StackPanel { Spacing = UiScale.Gap };
        var actions = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Gap };
        var bench = new Button { Content = "算力压测", Classes = { "ghost" } };
        bench.Click += async (_, _) => await RunComputeBenchmarkAsync();
        var refreshHub = new Button { Content = "刷新态势", Classes = { "ghost" } };
        refreshHub.Click += async (_, _) => await LoadAgentHubAsync();
        actions.Children.Add(bench);
        actions.Children.Add(refreshHub);

        var metrics = new Grid { ColumnDefinitions = new("*,*,*,*"), Margin = UiScale.PanelPadding };
        void AddMetric(string title, TextBlock value, string hint)
        {
            var cell = new StackPanel { Spacing = UiScale.Unit, Margin = UiScale.FieldPadding };
            cell.Children.Add(new TextBlock { Text = title, FontSize = UiScale.Caption, Classes = { "caption" }, TextWrapping = TextWrapping.Wrap });
            cell.Children.Add(value);
            ToolTip.SetTip(cell, hint);
            int index = metrics.Children.Count;
            var column = new Border { Child = cell, BorderThickness = new Thickness(index == 0 ? 0 : 1, 0, 0, 0),
                [!Border.BorderBrushProperty] = UiFactory.DynRes("BorderSubtleBrush") };
            Grid.SetColumn(column, index);
            metrics.Children.Add(column);
        }
        AddMetric("已连接的智能体", _ahKpiAgents, "STDIO JSON-RPC 2.0");
        AddMetric("MCP 开放工具", _ahKpiTools, "Tier-0 / 1 / 2 分级");
        AddMetric("热插拔插件", _ahKpiPlugins, "workspace/plugins/");
        AddMetric("计算后端", _ahKpiHw, "处理器与显卡限速");
        paneAgent.Children.Add(UiFactory.BentoPane("审批与工具", actions, metrics));
        paneAgent.Children.Add(UiFactory.SettingsCard("IconShield", "研究提案自动审批",
            "正在核对研究服务…", _autoReview, out _reviewHint));

        var ahDetectedWrap = new WrapPanel { Orientation = Orientation.Horizontal, Margin = new Thickness(0, UiScale.Fine) };
        _ahClientHintTxt.FontSize = UiScale.Caption;
        var audit = new StackPanel { Spacing = UiScale.Gap, Margin = new Thickness(UiScale.Inset, UiScale.Gap, 0, UiScale.Gap) };
        _ahHwDetailTxt.Margin = new Thickness(0, 0, UiScale.Inset, 0);
        _ahAuditSp.Margin = _ahHwDetailTxt.Margin;
        audit.Children.Add(_ahHwDetailTxt);
        audit.Children.Add(new ScrollViewer { MaxHeight = UiScale.DenseRow * 5, Content = _ahAuditSp });
        paneAgent.Children.Add(UiFactory.BentoPane("审计动态", audit));

        // 2) 13 大 AI IDE / Agent 客户端 MCP 一键配置与 SKILL.md 导出
        var mcpBody = new StackPanel { Spacing = UiScale.Gap };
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
        paneAgent.Children.Add(UiFactory.SettingsExpander("IconCode", "主流 AI IDE / Agent 客户端 MCP 一键接入与 SKILL.md 导出", mcpBody));

        // 3) 热插拔插件矩阵与脚手架
        var plugBody = new StackPanel { Spacing = UiScale.Gap };
        var plugTop = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Gap, VerticalAlignment = VerticalAlignment.Center };
        var bRescanPlug = new Button { Content = "重扫插件目录", Classes = { "ghost" } };
        bRescanPlug.Click += async (_, _) => { await _host.Api.PostAsync("/api/harness/plugins/rescan", new { }); await LoadAgentHubAsync(); _host.Toast("热插拔插件目录已重新扫描", "ok"); };
        plugTop.Children.Add(new TextBlock { Text = "已安装热插拔插件（支持实时启停）", FontSize = UiScale.Caption, FontWeight = FontWeight.SemiBold, VerticalAlignment = VerticalAlignment.Center });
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
        var toolBody = new StackPanel { Spacing = UiScale.Gap };
        var toolBar = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,8,*,8,Auto") };
        var bRunTool = new Button { Content = "在线试跑", Classes = { "primary" }, VerticalAlignment = VerticalAlignment.Bottom };
        bRunTool.Click += async (_, _) => await RunAgentToolAsync();
        var gTn = UiFactory.FieldGroup("Tier-0 只读工具", _ahToolCombo, 0);
        var gTa = UiFactory.FieldGroup("JSON 参数", _ahToolArgsBox, 0);
        Grid.SetColumn(gTn, 0); Grid.SetColumn(gTa, 2); Grid.SetColumn(bRunTool, 4);
        toolBar.Children.Add(gTn); toolBar.Children.Add(gTa); toolBar.Children.Add(bRunTool);
        toolBody.Children.Add(toolBar);
        toolBody.Children.Add(new Border { Classes = { "card" }, Padding = new Thickness(10, 8), Child = _ahToolOutTxt });
        paneAgent.Children.Add(UiFactory.SettingsExpander("IconCode", "MCP 工具在线试跑台", toolBody));
        RenderAgentMcpPreview();
        paneAgent.Children.Add(UiFactory.BentoPane("研究审批记录",
            new Border { Padding = UiScale.PanelPadding, Child = _ahProposalsSp }));
        _panes["agent-hub"] = paneAgent;
        _panes["workshop"] = _workshop;

        // ─── 12. 开发者 (developer · 1:1 对齐 Web 看板：69 项全参数分组控台 + 代理调试 + 环境透视 + REST 实时探针 + JSON 热应用) ──
        _dashPortBox = UiFactory.MakeInput("8770", 96, mono: true); _dashPortBox.Text = "8770";
        _proxyBox = UiFactory.MakeInput("代理地址，留空直连", 260, isPassword: true, mono: true);
        _apiTimeoutBox = UiFactory.MakeInput("15", 80, mono: true); _apiTimeoutBox.Text = "15";
        _apiRetriesBox = UiFactory.MakeInput("3", 80, mono: true); _apiRetriesBox.Text = "3";
        _cliLangCombo = UiFactory.MakeCombo(LocaleService.SupportedLanguages.Select(l => (l.NativeLabel, l.Code)).ToArray(), 160, 0);
        _dryRunChk = UiFactory.MakeToggle("开启", "关闭", false);
        _debugTraceChk = UiFactory.MakeToggle("开启", "关闭", false);
        _devParamSearchBox = UiFactory.MakeSearch("搜索本组参数", 164);
        _devParamSearchBox.TextChanged += (_, _) => RenderDevParamGroup();
        _devProbeOutBox = new TextBox { IsReadOnly = true, AcceptsReturn = true, Height = 170, FontSize = UiScale.Caption, VerticalContentAlignment = VerticalAlignment.Top, Text = "// 选择上方接口点击探测以查看实时返回 JSON" };
        _devProbeOutBox.Bind(TextBox.FontFamilyProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("FontMono"));
        _rawJsonBox = new TextBox { AcceptsReturn = true, Height = 240, FontSize = UiScale.Caption, VerticalContentAlignment = VerticalAlignment.Top };
        _rawJsonBox.Bind(TextBox.FontFamilyProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("FontMono"));

        var paneDev = new StackPanel { Spacing = UiScale.Gap };

        // 参数分组与本页表单共用保存、撤销和范围校验。
        var paramCtrlBody = new StackPanel { Spacing = UiScale.Gap };
        var pGrpRow = new WrapPanel { Orientation = Orientation.Horizontal };
        foreach (var (gk, gl) in new[]
        {
            ("strategy", "策略"), ("risk", "风控"), ("alpha_x", "组合"),
            ("hardware", "硬件"), ("network", "网络"), ("llm", "模型"),
        })
        {
            string capG = gk;
            var gb = new Button { Content = gl, Classes = { gk == _activeDevParamGroup ? "primary" : "ghost" }, Padding = new Thickness(10, 4), FontSize = UiScale.Caption, Margin = new Thickness(0, 0, 6, 4) };
            gb.Click += (_, _) => { _activeDevParamGroup = capG; RenderDevParamGroup(); };
            _devParamGrpBtns[gk] = gb;
            pGrpRow.Children.Add(gb);
        }
        var pActBar = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto,Auto"), ColumnSpacing = UiScale.Gap };
        var bResetGrp = new Button { Content = "恢复本组默认值", Classes = { "ghost" }, Padding = new Thickness(10, 5) };
        bResetGrp.Click += async (_, _) => await ResetParametersAsync(false);
        Grid.SetColumn(_devParamSearchBox, 1);
        Grid.SetColumn(bResetGrp, 2);
        pActBar.Children.Add(pGrpRow);
        pActBar.Children.Add(_devParamSearchBox);
        pActBar.Children.Add(bResetGrp);
        paramCtrlBody.Children.Add(pActBar);
        paramCtrlBody.Children.Add(_devParamListSp);
        paneDev.Children.Add(UiFactory.SettingsExpander("IconSettings", "参数分组", paramCtrlBody, isExpanded: true));

        // 2) 本地服务、代理与底层调试卡片（彻底修复此前 bottomMargin=88 畸形错位）
        var netDevBody = new StackPanel { Spacing = UiScale.Gap };
        netDevBody.Children.Add(UiFactory.SettingsCard("IconServer", "本地看板监听端口", "默认 8770（重启托管后端后生效）", _dashPortBox));
        netDevBody.Children.Add(UiFactory.SettingsCard("IconCode", "HTTP / SOCKS5 网络代理", "用于境外券商与交易所行情连通（http_proxy_url）", _proxyBox));
        var netRetryRow = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Inset, VerticalAlignment = VerticalAlignment.Center };
        netRetryRow.Children.Add(new TextBlock { Text = "超时(秒)", FontSize = UiScale.Caption, Classes = { "muted" }, VerticalAlignment = VerticalAlignment.Center });
        netRetryRow.Children.Add(_apiTimeoutBox);
        netRetryRow.Children.Add(new TextBlock { Text = "重试次数", FontSize = UiScale.Caption, Classes = { "muted" }, VerticalAlignment = VerticalAlignment.Center });
        netRetryRow.Children.Add(_apiRetriesBox);
        netDevBody.Children.Add(UiFactory.SettingsCard("IconTimer", "API 请求超时与重试策略", "控制上游行情与交易接口容错参数", netRetryRow));
        var dbgRow = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Inset, VerticalAlignment = VerticalAlignment.Center };
        var bClrCache = new Button { Content = "清理本地缓存", Classes = { "ghost" }, Padding = new Thickness(10, 4) };
        bClrCache.Click += (_, _) => { DesktopCacheService.ClearAll(); _host.Toast("已清空本地桌面 L1/L2 渲染缓存", "ok"); };
        dbgRow.Children.Add(_cliLangCombo); dbgRow.Children.Add(_dryRunChk); dbgRow.Children.Add(_debugTraceChk); dbgRow.Children.Add(bClrCache);
        netDevBody.Children.Add(UiFactory.SettingsCard("IconCode", "命令行与订单演练", "关闭演练前请核对执行模式和授权。调试记录可能包含账户信息。", dbgRow));
        paneDev.Children.Add(UiFactory.SettingsExpander("IconServer", "本地服务、网络代理与底层调试开关", netDevBody, isExpanded: true));

        // 3) 运行环境透视 + 本地 REST API 实时探针
        var probeBody = new StackPanel { Spacing = UiScale.Gap };
        probeBody.Children.Add(new Border { Classes = { "card" }, Padding = new Thickness(12, 9), Child = _devEnvGridSp });
        var probeBtns = new WrapPanel { Orientation = Orientation.Horizontal, VerticalAlignment = VerticalAlignment.Center };
        foreach (var (epLbl, epPath) in new[]
        {
            ("探测 /api/status", "/api/status"),
            ("探测 /api/settings", "/api/settings"),
            ("探测 /api/curves", "/api/curves"),
            ("探测 /api/prediction/overview", "/api/prediction/overview"),
        })
        {
            string capP = epPath;
            var pb = new Button { Content = epLbl, Classes = { "ghost" }, Padding = new Thickness(10, 4), FontSize = UiScale.Caption };
            pb.Click += async (_, _) => await RunDevApiProbeAsync(capP);
            probeBtns.Children.Add(pb);
        }
        var bCopyProbe = new Button { Content = "复制摘要", Classes = { "ghost" }, Padding = new Thickness(9, 4), FontSize = UiScale.Caption };
        bCopyProbe.Click += async (_, _) =>
        {
            if (!Current || _host.PrivacyMasked) return;
            var cb = TopLevel.GetTopLevel(this)?.Clipboard;
            if (cb != null) await cb.SetTextAsync(_devProbeOutBox.Text ?? "");
        };
        probeBtns.Children.Add(bCopyProbe);
        probeBody.Children.Add(probeBtns);
        probeBody.Children.Add(_devProbeMetaTxt);
        probeBody.Children.Add(_devProbeOutBox);
        paneDev.Children.Add(UiFactory.SettingsExpander("IconServer", "环境与接口诊断", probeBody));

        // 4) 原始 user_config.json 高级编辑器
        var rawBody = new StackPanel { Spacing = UiScale.Gap };
        rawBody.Children.Add(new TextBlock
        {
            Text = "只更新列出的参数。删除文本不会清除已保存的值，恢复默认值请使用重置。", Classes = { "muted" }, TextWrapping = TextWrapping.Wrap,
        });
        rawBody.Children.Add(_rawJsonBox);
        var rawBtns = new WrapPanel { Orientation = Orientation.Horizontal };
        var bApplyJson = new Button { Content = "核对并保存", Classes = { "primary" } };
        bApplyJson.Click += async (_, _) => await ApplyRawConfigJsonAsync();
        var bFmtJson = new Button { Content = "格式化", Classes = { "ghost" } };
        bFmtJson.Click += (_, _) =>
        {
            if (ReadEditor(out var el, out _))
                _rawJsonBox.Text = JsonSerializer.Serialize(el, new JsonSerializerOptions { WriteIndented = true });
        };
        var bCopyJson = new Button { Content = "复制参数", Classes = { "ghost" } };
        bCopyJson.Click += async (_, _) =>
        {
            if (_host.PrivacyMasked || !ReadEditor(out var el, out _)) return;
            var cb = TopLevel.GetTopLevel(this)?.Clipboard;
            if (cb != null) await cb.SetTextAsync(el.GetRawText());
        };
        var revert = new Button { Content = "撤销文本", Classes = { "ghost" } };
        revert.Click += (_, _) => _rawJsonBox.Text = _rawInitial;
        var bResetCfg = new Button { Content = "重置五组参数", Classes = { "danger" } };
        bResetCfg.Click += async (_, _) => await ResetParametersAsync(true);
        foreach (var button in new[] { bApplyJson, bFmtJson, bCopyJson, revert, bResetCfg }) rawBtns.Children.Add(button);
        rawBody.Children.Add(rawBtns);
        paneDev.Children.Add(UiFactory.SettingsExpander("IconCode", "高级参数编辑", rawBody));
        _panes["developer"] = paneDev;

        // ─── 13. 使用手册 (manuals · 原生 MarkdownViewerControl 富文本阅读器 · 首屏默认「新手快速入门」) ──
        var manTabs = new WrapPanel();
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
            var mb = new Button { Content = mlbl, Classes = { mk == _activeManualKey ? "primary" : "ghost" }, Padding = UiScale.ButtonPadding, Margin = new Thickness(0, 0, UiScale.Unit, UiScale.Unit) };
            string capK = mk;
            mb.Click += (_, _) => SelectManualDoc(capK);
            _manualTabBtns[mk] = mb;
            manTabs.Children.Add(mb);
        }
        _manualSearchBox = UiFactory.MakeSearch("搜索本章或命令", UiScale.Navigation);
        _manualSearchBox.TextChanged += (_, _) => ApplyManualFilter();
        var reopen = new Button { Content = "重新打开引导", Classes = { "ghost" } };
        reopen.Click += (_, _) => _host.OpenOnboardingWizard(0);
        var reload = new Button { Content = "刷新文档", Classes = { "ghost" } };
        reload.Click += async (_, _) => await LoadManualsAsync();
        _manualTools.Children.Add(_manualSearchBox);
        _manualTools.Children.Add(reopen);
        _manualTools.Children.Add(reload);

        _markdownViewer = new MarkdownViewerControl(msg => _host.Toast(msg, "ok"));
        _manualsPane = new Grid
        {
            RowDefinitions = new RowDefinitions("Auto,*"), RowSpacing = UiScale.Gap,
            ColumnDefinitions = new ColumnDefinitions("*,Auto"), ColumnSpacing = UiScale.Gap,
            Margin = new Thickness(UiScale.Section, UiScale.Inset, 0, 0), IsVisible = _currentKey == "manuals",
        };
        _manualTools.Margin = new Thickness(0, 0, UiScale.Section, 0);
        _manualTools.VerticalAlignment = VerticalAlignment.Top;
        Grid.SetColumn(_manualTools, 1);
        _manualsPane.Children.Add(_manualTools);
        Grid.SetRow(_markdownViewer, 1);
        Grid.SetColumnSpan(_markdownViewer, 2);
        _manualsPane.Children.Add(manTabs);
        _manualsPane.Children.Add(_markdownViewer);
        _panes["manuals"] = _manualsPane;

        // 关于与更新
        _ghChannel = UiFactory.MakeCombo([("发布版本", "releases"), ("分支提交", "commits")], double.NaN);
        _ghChannel.HorizontalAlignment = HorizontalAlignment.Stretch;
        _ghRepoBox = UiFactory.MakeInput("留空自动识别仓库", mono: true);
        _ghBranchBox = UiFactory.MakeInput("master", mono: true);
        _ghPollMinBox = UiFactory.MakeInput("30", mono: true);
        _ghTokenBox = UiFactory.MakeInput("留空保留已保存的凭据", isPassword: true);
        _ghUpdEnabledChk = UiFactory.MakeToggle("自动检查", "手动", true);
        _ghUpdNotifyChk = UiFactory.MakeToggle("弹窗通知", "静默", true);
        _panes["about"] = BuildAboutPane();

        BindFields();
        (_searchBox, _rightScroll) = BuildSettingsLayout();
        OnSettingsPrivacy(_host.PrivacyMasked);
        _host.PrivacyMaskChanged += OnSettingsPrivacy;
        _host.AccountChanged += _vault.ResetInput;
        AttachedToVisualTree += (_, _) =>
        {
            if (_currentKey == "security-vault") _ = LoadSecurityAsync();
            if (_currentKey == "apps") RefreshAppSymbol();
        };
        DetachedFromVisualTree += (_, _) => ClearSecurity();
        SelectSection("general", animateIcon: false);
        _applying = false;
    }


    public void SelectSection(string key, bool animateIcon = false)
    {
        bool measure = key == "market-timing";
        if (measure) key = "engine";
        if (!_panes.ContainsKey(key)) key = "general";
        // 切换分区前若存在未落盘的防抖保存，立即刷盘，防止修改后切页丢失
        if (_saving) return;
        if (_currentKey == "security-vault" && _currentKey != key) ClearSecurity();
        if (_currentKey == "about") ((Border)_panes["about"]).Child = _aboutHome;
        _currentKey = key;
        if (key == "workshop") ShowWorkshop();
        if (key == "apps") RefreshAppSymbol();
        bool isManuals = key == "manuals";
        _rightScroll.IsVisible = !isManuals;
        _manualsPane.IsVisible = isManuals;
        foreach (var (k, p) in _panes) p.IsVisible = k == key;
        foreach (var (k, b) in _catBtns)
            UiFactory.SetExclusiveClass(b, "set-nav-active", "set-nav", k == key);
        if (animateIcon && _host.OwnerWindow is MainWindow { Options.CategoryMotion: true } && _catIcons.TryGetValue(key, out var ico))
            MotionEngine.PlayIconMicroAnimation(ico, key);
        if (_panes.TryGetValue(key, out var pane))
        {
            MotionEngine.PlayPageEntrance(pane);
            if (pane is Visual pVis)
                LocaleService.ApplyToTree(pVis);
        }
        if (measure) _testMarkets.RaiseEvent(new Avalonia.Interactivity.RoutedEventArgs(Button.ClickEvent));
        _rightScroll.ScrollToHome();
        UpdateSaveBar();

        if (key == "manuals" && !_manualsLoaded) _ = LoadManualsAsync();
        else if (key == "agent-hub") _ = LoadAgentHubAsync();
        else if (key == "security-vault") _ = LoadSecurityAsync();
        else if (key == "tradfi-broker") _ = LoadSchwabTokenHealthAsync();
        else if (key == "about") _ = LoadUpdateStatusAsync();
        else if (key == "strategy" && !_strategiesLoaded) _ = LoadStrategiesCatalogAsync();
        else if (key == "developer" && _lastSettingsSnapshot.ValueKind == JsonValueKind.Object)
        {
            RenderDevParamGroup();
            RenderDevRuntimeEnv();
        }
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

    private (string DefaultModel, string DefaultUrl, string[] Models, string CostHint) GetLlmPresetInfo(string provider)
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
                return (defM, defU, models, hint);
            }
        }
        return ("", "", [], "节点未提供模型列表");
    }

    private void ApplyLlmProviderDefaults(string provider, bool overwriteModel)
    {
        var (defModel, defUrl, _, costHint) = GetLlmPresetInfo(provider);
        if (overwriteModel)
        {
            _llmModelBox.Text = defModel;
            _llmUrlBox.Text = "";
        }
        _llmUrlBox.Watermark = defUrl.Length == 0 ? "服务地址" : $"默认地址  {defUrl}";
        string secKey = GetLlmSecretKeyForProvider(provider);
        string suffix = string.IsNullOrWhiteSpace(costHint) ? "" : $" · {costHint}";
        if (string.IsNullOrEmpty(secKey))
        {
            _llmKeyStateTxt.Text = $"当前选择 Ollama 本地免费模型，无需 API Key{suffix}";
            _llmKeyStateTxt.Foreground = UiFactory.ResBrush("GainBrush", "#22C55E");
        }
        else
        {
            bool saved = SecretRecorded(_lastSettingsSnapshot, secKey) == true;
            _llmKeyStateTxt.Text = $"{provider.ToUpperInvariant()}  ·  {(saved ? "已保存密钥" : "未核实凭据")}{suffix}";
            _llmKeyStateTxt.Foreground = UiFactory.ResBrush(saved ? "GainBrush" : "WarnBrush", saved ? "#22C55E" : "#F59E0B");
        }
        RebuildLlmModelChips(provider);
    }

    private void RebuildLlmModelChips(string provider)
    {
        _llmModelChipsWrap.Children.Clear();
        var (_, _, models, _) = GetLlmPresetInfo(provider);
        foreach (var mdl in models)
        {
            string cm = mdl;
            var mb = new Button { Content = cm, Classes = { "ghost" }, Padding = new Thickness(9, 3), FontSize = UiScale.Caption, Margin = new Thickness(0, 0, 6, 4), Tag = "keep_locale" };
            mb.Click += (_, _) => { _llmModelBox.Text = cm; };
            _llmModelChipsWrap.Children.Add(mb);
        }
    }

    private async Task BrowseLocalPyStrategyAsync()
    {
        if (!StrategyCurrent || _editingStrategy) return;
        int revision = _strategyDraft;
        var top = TopLevel.GetTopLevel(this);
        if (top?.StorageProvider == null) return;
        var files = await top.StorageProvider.OpenFilePickerAsync(new FilePickerOpenOptions
        {
            Title = "选择第三方或自定义 Python (.py) 策略文件",
            AllowMultiple = false,
            FileTypeFilter = [new FilePickerFileType("Python 策略脚本") { Patterns = ["*.py"] }],
        });
        if (files.Count != 1 || !StrategyCurrent || revision != _strategyDraft) return;
        try
        {
            await using var stream = await files[0].OpenReadAsync();
            if (stream.CanSeek && stream.Length > StrategyCatalog.MaxBytes)
            {
                _host.Notify("文件不能超过 256 KB。", true);
                return;
            }
            using var reader = new StreamReader(stream);
            string code = await reader.ReadToEndAsync();
            if (!StrategyCurrent || revision != _strategyDraft) return;
            if (!string.IsNullOrWhiteSpace(_customPyCodeBox.Text) &&
                !await PrismDialog.ShowConfirmAsync("替换当前草稿", "将用所选文件替换编辑区内容。", confirmText: "替换")) return;
            if (!StrategyCurrent || revision != _strategyDraft) return;
            _customPyNameBox.Text = files[0].Name;
            _customPyCodeBox.Text = code;
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
        {
            if (StrategyCurrent) _host.Notify("无法读取所选文件。", true);
        }
    }

    private int _schwabHealthRevision;

    private async Task LoadSchwabTokenHealthAsync()
    {
        int revision = ++_schwabHealthRevision;
        _schwabTokenStatusTxt.Text = "正在检测嘉信授权…";
        _schwabTokenCountdownTxt.Text = "";
        _schwabTokenProg.IsVisible = false;
        var res = await _host.Api.GetAsync("/api/status?venue=schwab", suppressAuthEvent: true, timeoutSec: 12);
        if (!Current || revision != _schwabHealthRevision) return;
        var health = res.Data.GetObj("system").GetObj("schwab_token_health");
        var configured = ExecutionAuthorization.Flag(health, "configured");
        var hours = health.GetDouble("hours_remaining");
        if (!res.Ok || res.FromCache || configured == null || configured == true && hours == null)
        {
            _schwabTokenStatusTxt.Text = "未能核实嘉信授权，请刷新重试";
            return;
        }
        if (configured == false)
        {
            _schwabTokenStatusTxt.Text = "尚未完成嘉信授权";
            _schwabTokenCountdownTxt.Text = "首次连接后每 7 天需重新授权";
            return;
        }
        double hrs = Math.Max(0, hours.GetValueOrDefault());
        var expiry = DateTimeOffset.TryParse(health.GetStr("expires_utc"), out var time)
            ? $" · 到期 {time.AtDisplayZone():yyyy-MM-dd HH:mm}" : "";
        bool renew = health.GetBool("needs_reauth") || hrs <= 24;
        _schwabTokenProg.IsVisible = true;
        _schwabTokenProg.Maximum = Math.Max(24, health.GetDbl("ttl_days", 7) * 24);
        _schwabTokenProg.Value = Math.Min(hrs, _schwabTokenProg.Maximum);
        _schwabTokenStatusTxt.Text = hrs <= 0 ? "嘉信授权已到期" : renew ? "嘉信授权即将到期，请重新授权" : "嘉信授权期限";
        _schwabTokenProg.Bind(ProgressBar.ForegroundProperty, UiFactory.DynRes(hrs <= 0 ? "LossBrush" : renew ? "WarnBrush" : "GainBrush"));
        _schwabTokenCountdownTxt.Text = $"剩余 {Math.Floor(hrs / 24)} 天 {hrs % 24:F1} 小时{expiry}";
        if (renew && _schwabReauthRemindChk.IsChecked == true)
            _host.PushAlert("嘉信授权需要续期", _schwabTokenCountdownTxt.Text, "risk", "warn", "schwab:reauth");
    }

    private async Task TestLlmWithCurrentFormAsync()
    {
        if (!double.TryParse(_llmBudgetBox.Text, System.Globalization.NumberStyles.Float, System.Globalization.CultureInfo.InvariantCulture,
            out double budget) || !double.IsFinite(budget) || budget < 0)
        {
            _host.Notify("请先填写有效的预算。", true);
            return;
        }
        string prov = UiFactory.GetComboTag(_llmProvCombo, "ollama");
        var payload = new Dictionary<string, object?>
        {
            ["config"] = new Dictionary<string, object?>
            {
                ["llm_provider"] = prov,
                ["llm_model"] = (_llmModelBox.Text ?? "").Trim(),
                ["llm_base_url"] = (_llmUrlBox.Text ?? "").Trim(),
                ["llm_enabled"] = true,
                ["llm_cost_cap_usd"] = budget,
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

    private bool _editingStrategy;
    private int _strategyLoad, _strategyDraft;
    private bool StrategyCurrent => Current && !_host.PrivacyMasked && _currentKey == "strategy";

    private void OnStrategyDraftChanged(object? sender, AvaloniaPropertyChangedEventArgs e)
    {
        if (e.Property != TextBox.TextProperty) return;
        _strategyDraft++;
        _customAstResultSp.Children.Clear();
    }

    private void OnSettingsPrivacy(bool masked)
    {
        if (masked && _currentKey == "about") ((Border)_panes["about"]).Child = _aboutHome;
        _moreButton.IsEnabled = !masked;
        if (_currentKey == "apps" || masked) RefreshAppSymbol();
        if (_currentKey == "workshop") ShowWorkshop();
        if (masked) { _aboutSheet?.Close(); ClearLogin(); _oauthHint.Text = "解除隐匿后请重新发起登录。"; }
        ClearSecurity();
        _adminBody.IsVisible = !masked;
        _adminInfo.Text = masked ? "管理员信息已隐匿" : "";
        if (!masked && _currentKey == "security-vault") _ = LoadSecurityAsync();
        _customPyCodeBox.IsVisible = !masked;
        _strategyDraft++;
        if (_currentKey == "about") UpdateSaveBar();
    }

    private async Task LoadCustomStrategyTemplateAsync()
    {
        if (!StrategyCurrent || _editingStrategy) return;
        int revision = _strategyDraft;
        if (!string.IsNullOrWhiteSpace(_customPyCodeBox.Text) &&
            !await PrismDialog.ShowConfirmAsync("替换当前草稿", "将用示例模板替换编辑区内容。", confirmText: "载入模板")) return;
        var res = await _host.Api.GetAsync("/api/strategies/custom/template");
        if (!StrategyCurrent || revision != _strategyDraft) return;
        if (!res.Ok || !Confirmed(res.Data) || res.Data.GetStr("code") is not { Length: > 0 } code)
        {
            _host.Notify("暂时无法读取策略模板。", true);
            return;
        }
        _customPyCodeBox.Text = code;
        _customPyNameBox.Text = res.Data.GetStrOr("filename", "example.py");
    }

    private async Task UploadCustomStrategyAsync()
    {
        if (_editingStrategy || !StrategyCurrent) return;
        int revision = _strategyDraft;
        _editingStrategy = true;
        try
        {
            var report = await StrategyCatalog.UploadAsync(_host, _customPyNameBox.Text?.Trim() ?? "",
                _customPyCodeBox.Text ?? "", () => StrategyCurrent && _strategyDraft == revision);
            if (!StrategyCurrent || report == null) return;
            if (revision == _strategyDraft)
            {
                _customAstResultSp.Children.Clear();
                foreach (var item in report.Value.GetArr("checks"))
                {
                    string status = item.GetStr("status") switch
                    {
                        "passed" => "通过", "failed" => "未通过", "skipped" => "跳过", _ => "未核实",
                    };
                    _customAstResultSp.Children.Add(new TextBlock { Text = $"{status}   {item.GetStr("title_cn")}",
                        FontSize = UiScale.Caption, TextWrapping = TextWrapping.Wrap });
                }
            }
            await LoadStrategiesCatalogAsync();
        }
        finally { _editingStrategy = false; }
    }

    private async Task LoadStrategiesCatalogAsync()
    {
        int revision = ++_strategyLoad;
        var rows = await StrategyCatalog.LoadAsync(_host);
        if (!Current || revision != _strategyLoad) return;
        _strategyCatalogSp.Children.Clear();
        _strategiesLoaded = rows != null;
        if (rows == null)
        {
            _strategyCatalogSp.Children.Add(new TextBlock { Text = "暂时无法核对策略目录。", Classes = { "muted" } });
            return;
        }
        foreach (var item in rows.OrderByDescending(row => row.IsCustom))
        {
            var row = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), ColumnSpacing = UiScale.Gap, Margin = new Thickness(0, 6) };
            var left = new StackPanel { Spacing = UiScale.Unit };
            left.Children.Add(new TextBlock { Text = item.Name, FontSize = UiScale.Body, FontWeight = FontWeight.SemiBold,
                TextTrimming = TextTrimming.CharacterEllipsis });
            string source = item.IsCustom ? item.Readable ? item.File : "自定义文件待核对" : "内置";
            var detail = new TextBlock { Text = $"{source}   {item.Id}   {item.Desc}", FontSize = UiScale.Caption, Classes = { "muted" },
                TextTrimming = TextTrimming.CharacterEllipsis };
            ToolTip.SetTip(detail, detail.Text);
            left.Children.Add(detail);
            row.Children.Add(left);
            var right = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Unit, VerticalAlignment = VerticalAlignment.Center };
            if (item.Readable)
            {
                var view = new Button { Content = "源码", Classes = { "ghost" } };
                var remove = new Button { IsEnabled = item.Editable, Content = "删除", Classes = { "ghost" } };
                if (!item.Editable) ToolTip.SetTip(remove, "节点未提供文件版本，无法安全删除");
                bool CurrentItem() => StrategyCurrent && revision == _strategyLoad;
                view.Click += async (_, _) =>
                {
                    if (!CurrentItem()) return;
                    var code = await StrategyCatalog.SourceAsync(_host, item.Id);
                    if (!CurrentItem()) return;
                    if (code.Length > 0) _host.ShowCode(item.Name, code);
                    else _host.Notify("无法核实策略源码。", true);
                };
                remove.Click += async (_, _) =>
                {
                    if (_editingStrategy || !CurrentItem()) return;
                    _editingStrategy = true;
                    try
                    {
                        if (await StrategyCatalog.DeleteAsync(_host, item, CurrentItem) && Current)
                            await LoadStrategiesCatalogAsync();
                    }
                    finally { _editingStrategy = false; }
                };
                right.Children.Add(view);
                right.Children.Add(remove);
            }
            bool active = Config.GetStr("strategy_mode") == item.Id;
            var select = UiFactory.MakeToggle("已启用", "启用", active);
            select.IsEnabled = !active;
            select.IsCheckedChanged += async (_, _) =>
            {
                if (select.IsChecked != true || active) return;
                select.IsChecked = false;
                var scope = _host.Accounts;
                bool Ready() => StrategyCurrent && revision == _strategyLoad && scope == _host.Accounts &&
                    !_saving && _loadedOnce && !RawDraft && !_fields.Any(f => f.Dirty);
                if (_editingStrategy) return;
                if (!Ready() || !Paper(Config))
                {
                    _host.Notify("请先保存或撤销修改，并确认当前为美股模拟模式。", true);
                    return;
                }
                _editingStrategy = true;
                try
                {
                    await QuantEngineView.SwitchPaperAsync(_host, Config.GetStr("strategy_mode"), item.Name, item.Id, default, Ready);
                    if (StrategyCurrent) await RefreshAsync();
                    if (StrategyCurrent) await LoadStrategiesCatalogAsync();
                }
                finally { _editingStrategy = false; }
            };
            right.Children.Add(select);
            Grid.SetColumn(right, 1);
            row.Children.Add(right);
            _strategyCatalogSp.Children.Add(row);
        }
    }

    private void ShowVenueAddress()
    {
        bool current = _loadedOnce && Config.GetStr("venue") == _selectedCryptoCard;
        _cryptoAddress.IsVisible = _cryptoBaseUrlBox.IsEnabled = current;
    }

    private static string FieldVenue(Field f) => f.Key switch
    {
        "venue_base_url" or "kline_crypto_api_key" or "kline_tradfi_api_key" => "",
        _ when f.Key.StartsWith("ibkr_") => "ibkr",
        _ when f.Type == Kind.Secret && f.Section is "tradfi-broker" or "crypto-exchange" or "prediction" => f.Key.Split('_')[0],
        _ => "",
    };

    private bool OnSelectedCard(Field field) => FieldVenue(field) switch
    {
        "" => true,
        var id when field.Section == "tradfi-broker" => id == _selectedUsCard,
        var id when field.Section == "crypto-exchange" => id == _selectedCryptoCard,
        var id => id == _selectedPredCard,
    };

    private bool CanBrowse(string section, string id)
    {
        if (!_loadedOnce || !_fields.Any(f => f.Section == section && f.Dirty &&
            (FieldVenue(f) is { Length: > 0 } pending && pending != id ||
            f.Key == "venue_base_url" && Config.GetStr("venue") != id))) return true;
        if (!_applying) _host.Notify("请先保存或撤销当前渠道的修改。", true);
        return false;
    }

    private string CredentialName(Field field) => field.Key switch
    {
        "kline_tradfi_api_key" => "美股行情源", "kline_crypto_api_key" => "加密行情源",
        "llm_secret" => UiFactory.GetComboTag(_llmProvCombo), "github_update_token" => "更新服务",
        "alert_webhook_url" => "通知服务", "cloud_executor_secret" => "云端节点",
        _ => VenueName(FieldVenue(field)),
    };

    private async Task TestVenueAsync(string venue, bool crypto)
    {
        if (!_loadedOnce || !Current || _host.PrivacyMasked || _saving ||
            (crypto ? _selectedCryptoCard : _selectedUsCard) != venue) return;
        if (_fields.Any(f => f.Dirty && (FieldVenue(f) == venue || crypto && f.Key == "venue_base_url")))
        {
            _host.Notify("连接测试使用已保存的配置，请先保存或撤销该渠道的修改。", true);
            return;
        }
        string address = Config.GetStr("venue") == venue ? Config.GetStr("venue_base_url") : "";
        var config = new Dictionary<string, object> { ["venue"] = venue, ["venue_base_url"] = address };
        if (venue == "ibkr")
        {
            config["ibkr_gateway_url"] = Config.GetStr("ibkr_gateway_url");
            config["ibkr_verify_ssl"] = Config.GetBool("ibkr_verify_ssl");
        }
        await TestEndpointAsync("/api/test-venue", new { market = crypto ? "crypto" : "tradfi", config }, VenueName(venue) + "连接测试");
    }

    private async Task ClearSecretAsync(string secretKey, string label)
    {
        if (_fields.Any(f => f.Section == _currentKey && f.Dirty))
        {
            _host.Notify("请先保存或撤销本页修改。", true);
            return;
        }
        if (SecretRecorded(_lastSettingsSnapshot, secretKey) != true)
        {
            _host.Notify("未核实有已保存的凭据，未执行清除。", true);
            return;
        }
        await SaveScopedPatchAsync([], $"清除{label}后，依赖它的连接可能中断。", clear: secretKey);
    }

    private void ClearLogin()
    {
        _schwabOauthSessionId = "";
        _oauthEndpoint = "";
        _reopenLogin.IsVisible = _alternateLogin.IsVisible = false;
        _loginUri = null;
        _schwabOauthRespBox.Text = "";
    }

    private bool LoginCurrent => Current && !_host.PrivacyMasked && _oauthEndpoint == _host.Api.BaseUrl;

    private void OpenLogin()
    {
        if (!LoginCurrent || _loginUri == null || Environment.TickCount64 >= _loginExpiry)
        {
            ClearLogin();
            _oauthHint.Text = "本次登录已失效，请重新生成登录页。";
            return;
        }
        _reopenLogin.IsVisible = _alternateLogin.IsVisible = true;
        _oauthHint.Text = OpenUrl(_loginUri.AbsoluteUri)
            ? "已请求默认浏览器打开登录页。未弹出时请点备用入口。登录后即使本地页面无法访问，也请粘贴完整回调地址。"
            : "系统未能打开浏览器。请检查默认浏览器后重新打开本次登录页。";
    }

    private async Task StartSchwabOauthAsync()
    {
        if (!Current || !_openLogin.IsEnabled) return;
        if (_host.PrivacyMasked) { _host.Notify("请解除隐匿后再打开嘉信登录页。", true); return; }
        ClearLogin();
        _oauthEndpoint = _host.Api.BaseUrl;
        var id = _schwabKeyBox.Text?.Trim() ?? "";
        var secret = _schwabSecBox.Text?.Trim() ?? "";
        if ((id.Length == 0) != (secret.Length == 0))
        {
            _oauthHint.Text = "应用标识与密钥需要同时填写，或同时留空以使用已保存的凭据。";
            return;
        }
        _openLogin.IsEnabled = _finishLogin.IsEnabled = false;
        _openLogin.Content = "正在申请登录页…";
        _oauthHint.Text = "正在向节点申请嘉信登录页…";
        try
        {
            var res = await _host.Api.PostAsync("/api/schwab/oauth/start", new { client_id = id, client_secret = secret }, timeoutSec: 15);
            if (!LoginCurrent) return;
            string sid = res.Data.GetStr("session_id");
            if (!res.Ok || !MarketChannel.Confirmed(res.Data, "ok") || string.IsNullOrWhiteSpace(sid))
            {
                _oauthHint.Text = res.StatusCode switch
                {
                    401 or 403 => "节点会话或权限已失效，请重新登录节点后重试。",
                    0 => "节点连接超时，请检查本机服务后重试。",
                    404 => "当前节点未提供嘉信登录接口，请更新并重启服务。",
                    400 when res.Error.Contains("schwab-py") => "节点缺少嘉信连接组件，请检查节点安装。",
                    400 when res.Error.Contains("尚未保存") => "节点还没有嘉信应用凭据，请在上方填写应用标识与密钥。",
                    400 => "无法读取嘉信应用凭据。请核对两项输入及金库解锁状态。",
                    _ => "节点未生成授权链接，请检查连接和节点版本。"
                };
                return;
            }
            if (!Uri.TryCreate(res.Data.GetStr("authorization_url"), UriKind.Absolute, out var uri) ||
                uri.Scheme != "https" || uri.Host != "api.schwabapi.com" || !uri.IsDefaultPort || uri.UserInfo.Length > 0 ||
                uri.AbsolutePath != "/v1/oauth/authorize" || uri.Query.Length == 0 || res.Data.GetStr("callback_url") is not ("https://127.0.0.1" or "https://127.0.0.1/") ||
                _schwabCbBox.Text != "https://127.0.0.1" || uri.Fragment.Length != 0)
            {
                _oauthHint.Text = "节点返回的嘉信登录页或回调地址不匹配，已停止打开。";
                return;
            }
            _loginUri = uri;
            _loginExpiry = Environment.TickCount64 + (long)Math.Clamp(res.Data.GetDouble("expires_in_sec") ?? 600, 0, 600) * 1000;
            _schwabOauthSessionId = sid;
            OpenLogin();
        }
        finally
        {
            _openLogin.Content = "打开嘉信登录页";
            _openLogin.IsEnabled = _finishLogin.IsEnabled = true;
            if (LoginCurrent && _loginUri == null) _host.Notify(_oauthHint.Text ?? "嘉信登录未开始", true);
        }
    }

    private async Task CompleteSchwabOauthAsync()
    {
        if (!_finishLogin.IsEnabled || _host.PrivacyMasked) return;
        if (!LoginCurrent || _loginUri == null || Environment.TickCount64 >= _loginExpiry)
        {
            _oauthHint.Text = "请先打开嘉信登录页，完成本次登录。";
            return;
        }
        string callback = (_schwabOauthRespBox.Text ?? "").Trim();
        if (!Uri.TryCreate(callback, UriKind.Absolute, out var uri) || uri.GetLeftPart(UriPartial.Authority) != _schwabCbBox.Text ||
            uri.AbsolutePath != "/" || uri.UserInfo.Length != 0 || !uri.Query.Contains("code="))
        {
            _oauthHint.Text = "请粘贴本次登录后返回的完整本地回调地址。";
            return;
        }
        _openLogin.IsEnabled = _finishLogin.IsEnabled = false;
        _oauthHint.Text = "正在验证账户连接…";
        try
        {
            var res = await _host.Api.PostAsync("/api/schwab/oauth/complete",
                new { session_id = _schwabOauthSessionId, callback_url = callback, verify_connectivity = true }, timeoutSec: 45);
            if (!LoginCurrent || _loginUri == null) return;
            ClearLogin();
            bool authorized = res.Ok && MarketChannel.Confirmed(res.Data, "ok") && MarketChannel.Confirmed(res.Data, "schwab_oauth_ready");
            _oauthHint.Text = !authorized ? "本次授权未确认，请重新打开登录页。" :
                MarketChannel.Confirmed(res.Data, "verified") ? "连接验证通过，可回到首页查看嘉信理财持仓。" : "授权已保存，但账户连接未通过验证，请检查账户权限。";
            if (authorized)
            {
                _host.InvalidateAccounts();
                await LoadSchwabTokenHealthAsync();
            }
        }
        finally { _openLogin.IsEnabled = _finishLogin.IsEnabled = true; }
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
        _marketTiming.Children.Clear();
        Grid Row(bool header, params string[] values)
        {
            var grid = new Grid { ColumnDefinitions = new ColumnDefinitions("1.3*,*,*,*,*,*,*"),
                ColumnSpacing = UiScale.Gap, MinHeight = UiScale.Tab };
            for (int i = 0; i < values.Length; i++)
            {
                var cell = new TextBlock { Text = LocaleService.Tr(values[i]), TextWrapping = TextWrapping.Wrap,
                    FontSize = UiScale.Caption, VerticalAlignment = VerticalAlignment.Center,
                    TextAlignment = i == 0 ? TextAlignment.Left : TextAlignment.Right };
                if (header) cell.Classes.Add("muted");
                else if (i == 0) cell.FontWeight = FontWeight.SemiBold;
                else if (i > 1) cell.Classes.Add("mono");
                Grid.SetColumn(cell, i);
                grid.Children.Add(cell);
            }
            _marketTiming.Children.Add(grid);
            return grid;
        }

        Row(true, "渠道", "状态", "样本数", "TCP 最低", "TCP 中位", "TCP 最高", "TLS 平均");
        async Task Probe(string id, string name)
        {
            var row = Row(false, name, "测速中", "—", "—", "—", "—", "—");
            var result = await _host.Api.PostAsync("/api/cloud/net-bench", new { venues = new[] { id }, samples = 3 }, timeoutSec: 32);
            if (!Current) return;
            var data = result.Data.GetObj("venues").GetObj(id);
            var count = data.GetDouble("samples");
            var times = new[] { "tcp_rtt_min_ms", "tcp_rtt_p50_ms", "tcp_rtt_max_ms", "tls_avg_ms" }.Select(k => data.GetDouble(k)).ToArray();
            bool valid = result.Ok && data.GetBool("ok") && count > 0 && times.All(v => v >= 0);
            var state = (TextBlock)row.Children[1];
            state.Text = LocaleService.Tr(!valid ? "未测得" : count < 3 ? "部分成功" : "已连接");
            state.Foreground = UiFactory.ResBrush(!valid ? "LossBrush" : count < 3 ? "WarnBrush" : "GainBrush");
            if (!valid) return;
            ((TextBlock)row.Children[2]).Text = $"{count:0}/3";
            for (int i = 0; i < times.Length; i++) ((TextBlock)row.Children[i + 3]).Text = $"{times[i]:N2}";
        }
        var probes = new[] { Probe("binance", "Binance"), Probe("bybit", "Bybit"), Probe("okx", "OKX"),
            Probe("schwab", "嘉信理财"), Probe("polymarket", "Polymarket") };
        _marketTiming.Children.Add(new TextBlock { Classes = { "muted" }, TextWrapping = TextWrapping.Wrap, FontSize = UiScale.Caption,
            Text = LocaleService.Tr("单位为毫秒。TCP 可能仅测到代理，TLS 为安全握手耗时，均不代表下单速度。") });
        await Task.WhenAll(probes);
    }

    private bool _auditing;

    private async Task RunSecurityAuditAsync()
    {
        if (!Current || _host.PrivacyMasked || _auditing) return;
        _auditing = true;
        try
        {
            _secAuditTxt.Text = "正在核验审计链与本机环境…";
            var result = await _host.Api.PostAsync("/api/security/audit-verify", new { check_network_clock = false });
            if (!Current || _host.PrivacyMasked) return;
            var (summary, _) = VaultPane.Audit(result);
            var machine = result.Data.GetObj("host_posture");
            if (result.Ok && Confirmed(result.Data) && Confirmed(machine) && machine.GetDouble("score") is double score)
            {
                var checks = machine.GetArr("checks");
                summary += $"\n本机环境 {score:0} / 100   ·   未通过 {checks.Count(c => c.GetStr("status") == "fail")} 项" +
                    $"   ·   需关注 {checks.Count(c => c.GetStr("status") == "warn")} 项";
            }
            _secAuditTxt.Text = summary;
        }
        finally { _auditing = false; }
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

    private int _probeRevision;

    private void RenderDevRuntimeEnv()
    {
        _devEnvGridSp.Children.Clear();
        var env = _lastSettingsSnapshot.GetObj("runtime_env");
        var system = env.GetStr("os_platform");
        var version = env.GetStr("python_version");
        string info = version.Length > 0 && system.Length > 0
            ? $"节点系统  {system}    ·    Python  {version}" : "节点未提供运行环境信息";
        _devEnvGridSp.Children.Add(new TextBlock { Text = info, TextWrapping = TextWrapping.Wrap, Classes = { "muted" } });
    }

    private async Task RunDevApiProbeAsync(string path)
    {
        if (!Current || _host.PrivacyMasked) return;
        var fields = path switch
        {
            "/api/status" => new[] { "system", "status", "risk_radar", "paper_ledger", "live_ledger" },
            "/api/settings" => ["config", "venue_presets", "param_specs", "security_vault"],
            "/api/curves" => ["curves", "equity", "points", "rows"],
            "/api/prediction/overview" => ["markets", "positions", "events", "rows"],
            _ => [],
        };
        if (fields.Length == 0) return;
        int revision = ++_probeRevision;
        _devProbeMetaTxt.Text = "正在检查响应…";
        _devProbeOutBox.Text = "";
        var res = await _host.Api.GetAsync(path, suppressAuthEvent: true);
        if (!Current || _host.PrivacyMasked || revision != _probeRevision) return;
        _devProbeMetaTxt.Text = $"GET {path}  ·  HTTP {res.StatusCode}  ·  {res.LatencyMs} ms";
        // 只显示预定义字段的结构和数量，账户、地址、凭据及错误原文不进入诊断摘要。
        var shape = new Dictionary<string, string>();
        foreach (var key in fields)
            if (res.Data.TryProp(key, out var item))
                shape[key] = item.ValueKind switch
                {
                    JsonValueKind.Array => $"数组，{item.GetArrayLength()} 项",
                    JsonValueKind.Object => $"对象，{item.EnumerateObject().Count()} 个字段",
                    JsonValueKind.Null => "空",
                    _ => "已返回",
                };
        _devProbeOutBox.Text = string.Join("\n", new[]
        {
            res.Ok ? res.FromCache ? "本地缓存" : "已收到响应" : "请求失败",
            $"检查范围  {string.Join("、", fields)}",
        }.Concat(shape.Select(x => $"{x.Key}    {x.Value}")));
    }

    private async Task ProbeBackendAsync(bool quiet = false)
    {
        var sw = Stopwatch.StartNew();
        var check = await _host.Api.GetAsync("/api/ping", suppressAuthEvent: true, timeoutSec: 5);
        sw.Stop();
        bool ok = check.Ok && check.Data.GetBool("ok");
        string service = BackendEndpointService.IsLocalManaged ? "本地引擎" : "远程引擎";
        _hostStatusTxt.Text = ok ? $"{service}在线  ·  {sw.ElapsedMilliseconds} ms" : $"{service}未响应";
        if (!quiet) _host.Notify(ok ? $"后端在线 ({sw.ElapsedMilliseconds} ms)" : "后端未响应", !ok);
    }

    private async Task TestEndpointAsync(string route, object body, string label)
    {
        if (!Current || _host.PrivacyMasked || _saving) return;
        await _host.RunBusyAsync($"正在测试{label}…", async () =>
        {
            if (!Current || _host.PrivacyMasked) return;
            var res = await _host.Api.PostAsync(route, body);
            if (!Current || _host.PrivacyMasked) return;
            bool ok = res.Ok && Confirmed(res.Data);
            _host.Notify(ok ? $"{label}成功" : $"{label}未通过，请检查连接与凭据。", !ok);
        });
    }

    private sealed record AdminState(string User, string Name, bool Enabled, bool HasPassword);
    private AdminState? _admin;
    private bool _changingAdmin;
    private int _securityRevision;
    private bool SecurityCurrent(int revision) => Current && revision == _securityRevision &&
        _currentKey == "security-vault" && !_host.PrivacyMasked;

    private void ClearAdminPasswords() =>
        _adminCurPwBox.Text = _adminNewPwBox.Text = _adminNewPw2Box.Text = "";

    private void ClearSecurity()
    {
        _securityRevision++;
        _vault.ResetInput();
        _admin = null;
        _adminBody.IsEnabled = false;
        _adminUserBox.Text = _adminDisplayBox.Text = "";
        ClearAdminPasswords();
        _secAuditTxt.Text = "尚未校验审计链和本机环境。";
    }

    private async Task<AdminState?> ReadAdminAsync()
    {
        var result = await _host.Api.GetAsync("/api/auth/status", suppressAuthEvent: true);
        var data = result.Data;
        if (!result.Ok || !Confirmed(data) || MarketChannel.Confirmed(data, "tamper_locked") ||
            !data.TryProp("enabled", out var flag) || flag.ValueKind is not (JsonValueKind.True or JsonValueKind.False)
            || flag.GetBoolean() && !MarketChannel.Confirmed(data, "authenticated")
            || data.GetStr("username") is not { Length: > 0 } user) return null;
        return new(user, data.GetStrOr("display_name", user), flag.GetBoolean(), MarketChannel.Confirmed(data, "has_password"));
    }

    private void ShowAdmin(AdminState? state)
    {
        _admin = state;
        _adminBody.IsEnabled = state != null;
        _adminInfo.Text = state == null ? "未核实管理员状态，暂时无法修改。"
            : state.Enabled ? "已启用登录保护" : "本机当前免登录";
        _adminAuthEnabledChk.IsChecked = state?.Enabled == true;
        _adminUserBox.Text = state?.User ?? "";
        _adminDisplayBox.Text = state?.Name ?? "";
    }

    private async Task LoadSecurityAsync()
    {
        if (_host.PrivacyMasked || !Current || _changingAdmin) return;
        int revision = ++_securityRevision;
        _adminBody.IsEnabled = false;
        _adminInfo.Text = "正在核实登录保护…";
        var vault = _vault.RefreshAsync();
        var account = await ReadAdminAsync();
        if (SecurityCurrent(revision)) ShowAdmin(account);
        await vault;
    }

    private async Task ChangeAdminPasswordAsync()
    {
        int revision = _securityRevision;
        if (!SecurityCurrent(revision) || _changingAdmin || _admin is not { } original) return;
        string password = _adminNewPwBox.Text ?? "", previous = _adminCurPwBox.Text ?? "";
        string user = _adminUserBox.Text?.Trim() ?? "", display = _adminDisplayBox.Text?.Trim() ?? "";
        bool enabled = _adminAuthEnabledChk.IsChecked == true;
        if (user.Length is < 2 or > 32 || user.Any(c => !char.IsAsciiLetterOrDigit(c) && c is not ('_' or '.' or '-')))
        { _host.Notify("用户名请用 2 至 32 位字母、数字、下划线、点或短横线", true); return; }
        if (display.Length > 40) { _host.Notify("显示昵称最多 40 个字符", true); return; }
        if (display.Length == 0) display = user;
        if (password.Length > 128 || password.Length is > 0 and < 6 || enabled && !original.HasPassword && password.Length == 0)
        { _host.Notify("请输入 6 至 128 位新密码", true); return; }
        if (password != (_adminNewPw2Box.Text ?? "")) { _host.Notify("两次输入的新密码不一致", true); return; }
        if (original.Enabled && (!enabled || password.Length > 0) && previous.Length == 0)
        { _host.Notify("请先输入当前管理员密码", true); return; }
        if (original.Enabled == enabled && original.User == user && original.Name == display && password.Length == 0)
        { _host.Notify("登录设置没有变化"); return; }
        _changingAdmin = true;
        _adminBody.IsEnabled = false;
        try
        {
            var message = enabled ? "保存后将启用管理员密码登录。" : "关闭登录保护后，访问此节点将不再需要管理员密码。";
            if (enabled && original.Enabled) message = "管理员登录信息将更新，其他会话可能需要重新登录。";
            if (!await PrismDialog.ShowConfirmAsync(enabled ? "保存登录设置" : "关闭登录保护", message,
                enabled ? PrismDialogTone.Warning : PrismDialogTone.Danger, enabled ? "保存" : "关闭保护")
                || !SecurityCurrent(revision)) return;
            var latest = await ReadAdminAsync();
            if (!SecurityCurrent(revision)) return;
            if (latest != original)
            {
                ShowAdmin(latest);
                _host.Notify("管理员状态已变化，请重新核对", true);
                return;
            }
            string endpoint = _host.Api.BaseUrl;
            var result = await _host.Api.PostAsync("/api/auth/setup", new
            {
                enabled, username = user, display_name = display, current_password = previous, password,
            });
            bool renewed = result.Ok && _host.Api.BaseUrl == endpoint &&
                DesktopCacheService.SessionVersion == _session + 1;
            if (renewed)
            {
                bool stay = !_disposed && revision == _securityRevision && _currentKey == "security-vault";
                if (_host.OwnerWindow is not MainWindow owner || !await owner.RefreshAfterSetupAsync(_session, endpoint)) return;
                if (stay && !_host.PrivacyMasked) owner.NavigateToSettingsSection("security-vault");
            }
            else if (!SecurityCurrent(revision)) return;
            var actual = await ReadAdminAsync();
            if (_host.Api.BaseUrl != endpoint || _host.PrivacyMasked ||
                (renewed ? DesktopCacheService.SessionVersion != _session + 1 : !SecurityCurrent(revision))) return;
            var data = result.Data;
            bool ok = renewed && Confirmed(data) && data.TryProp("enabled", out var flag)
                && flag.ValueKind == (enabled ? JsonValueKind.True : JsonValueKind.False)
                && data.GetStr("username") == user && data.GetStr("display_name") == display
                && actual?.User == user && actual.Name == display && actual.Enabled == enabled;
            if (!renewed) ShowAdmin(actual);
            _host.Notify(ok ? "已核实管理员登录设置" : "未能确认登录设置已更新，请核实当前状态", !ok);
        }
        finally
        {
            _changingAdmin = false;
            ClearAdminPasswords();
            _adminBody.IsEnabled = _admin != null;
        }
    }

    private int _proposalRead;
    private bool _showPending;

    private async Task LoadAgentHubAsync()
    {
        int snapshot = ++_proposalRead;
        var dispatcher = LoadDispatcherAsync();
        var res = await _host.Api.GetAsync("/api/agent-hub/overview");
        await dispatcher;
        if (!Current || snapshot != _proposalRead) return;
        if (!res.Ok || res.FromCache || !res.Data.GetBool("ok") || !res.Data.TryProp("proposals", out var items) || items.ValueKind != JsonValueKind.Array)
        {
            _lastAgentOverview = default;
            _ahProposalsSp.Children.Clear();
            _ahProposalsSp.Children.Add(new TextBlock { Text = "暂时无法核实智能体状态，请刷新重试。", TextWrapping = TextWrapping.Wrap });
            _ahToolOutTxt.Text = "暂时无法核实智能体状态，请刷新重试。";
            return;
        }
        var d = res.Data;
        _lastAgentOverview = d;

        var clients = d.GetArr("clients");
        var tools = d.GetArr("tools");
        var plugins = d.GetArr("plugins");
        var audits = d.GetArr("recent_audit");
        var hw = d.GetObj("hardware");
        var pSum = d.GetObj("plugin_summary");

        int detectedClients = clients.Count(c => c.GetBool("detected_on_path"));
        _ahKpiAgents.Text = $"{detectedClients} / {clients.Count}";
        _ahKpiTools.Text = tools.Count.ToString();
        int enPlug = (int)pSum.GetNum("enabled", plugins.Count(p => p.GetBool(true, "enabled")));
        _ahKpiPlugins.Text = $"{enPlug} / {plugins.Count}";
        string hwBackend = hw.GetObj("sample_route").GetStr("backend");
        string hwTier = !string.IsNullOrWhiteSpace(hwBackend) ? hwBackend : hw.GetStr("tier", "profile", "status");
        _ahKpiHw.Text = string.IsNullOrWhiteSpace(hwTier) ? "CPU/AUTO" : hwTier.ToUpperInvariant();
        _ahHwDetailTxt.IsVisible = hw.ValueKind == JsonValueKind.Object;
        if (_ahHwDetailTxt.IsVisible)
        {
            double cores = hw.GetDbl("cpu_cores", hw.GetDbl("cpu_count", Environment.ProcessorCount));
            double ram = hw.GetDbl("ram_gb", hw.GetDbl("memory_gb", 0));
            string routeReason = hw.GetObj("sample_route").GetStrOr("reason", hw.GetStr("recommendation", "summary"));
            _ahHwDetailTxt.Text = $"CPU   {cores:0}{(ram > 0 ? $"   ·   RAM   {ram:0.#} GB" : "")}   ·   {_ahKpiHw.Text}";
            ToolTip.SetTip(_ahHwDetailTxt, routeReason);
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
        RenderProposals(d);
        LocaleService.ApplyToTree(_ahProposalsSp);
        // 渲染热插拔插件列表（带真实启停开关）
        _ahPluginsSp.Children.Clear();
        if (plugins.Count == 0)
        {
            _ahPluginsSp.Children.Add(new TextBlock { Text = "workspace/plugins/ 目录暂无热插拔插件，可在下方一键生成脚手架。", FontSize = UiScale.Caption, Classes = { "muted" } });
        }
        else
        {
            foreach (var pl in plugins)
            {
                string plId = pl.GetStr("id", "plugin_id", "name");
                bool enabled = pl.GetBool(true, "enabled");
                var row = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), ColumnSpacing = UiScale.Gap };
                var left = new StackPanel { Spacing = UiScale.Fine };
                var h = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Unit, VerticalAlignment = VerticalAlignment.Center };
                h.Children.Add(new TextBlock { Text = pl.GetStr("name", "id"), FontSize = UiScale.Body, FontWeight = FontWeight.SemiBold });
                h.Children.Add(UiFactory.Badge(pl.GetStr("kind", "type"), out _, "#38BDF8", "#2238BDF8"));
                left.Children.Add(h);
                left.Children.Add(new TextBlock { Text = pl.GetStr("description", "path"), FontSize = UiScale.Caption, Classes = { "muted" }, TextTrimming = TextTrimming.CharacterEllipsis });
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
            _ahAuditSp.Children.Add(new TextBlock { Text = "暂无 Agent 审计记录", FontSize = UiScale.Caption, Classes = { "caption" } });
        }
        else
        {
            foreach (var a in audits.Take(20))
            {
                string evName = a.GetStrOr("event", a.GetStrOr("action", "AUDIT_EVENT"));
                string sev = a.GetStrOr("severity", a.GetStrOr("level", "INFO")).ToUpperInvariant();
                string ts = a.GetStr("timestamp_utc", "timestamp", "ts");
                ts = DisplayClock.Parse(ts)?.AtDisplayZone().ToString("HH:mm:ss") ?? ts;
                var detObj = a.GetObj("details");
                string detStr = detObj.ValueKind == JsonValueKind.Object
                    ? string.Join("   ·   ", detObj.EnumerateObject()
                        .Where(kv => kv.Name is "tool" or "tier" or "decision" or "symbol" or "ok" or "rtt_ms" or "proposal_id" or "actor")
                        .Take(3).Select(kv => kv.Name switch
                        {
                            "rtt_ms" => $"{kv.Value} ms",
                            "tier" => $"Tier {kv.Value}",
                            "ok" => kv.Value.ValueKind switch { JsonValueKind.True => "OK", JsonValueKind.False => "FAIL", _ => "—" },
                            _ => kv.Value.ToString(),
                        }))
                    : a.GetStr("actor");
                bool error = sev.Contains("ERR") || sev.Contains("CRIT");
                bool warn = sev.Contains("WARN");
                string eventLabel = evName switch
                {
                    "CLOUD_EXECUTOR_REMOTE_KILL" => "远程急停",
                    "CLOUD_EXECUTOR_PUSH_CONFIG" => "推送执行配置",
                    "CLOUD_EXECUTOR_PING" => "执行节点探测",
                    "AGENT_MCP_TOOL_CALL" => "调用 MCP 工具",
                    "HUMAN_PROPOSAL_DECISION" => "人工审批",
                    _ => evName,
                };
                var aRow = new Grid { ColumnDefinitions = new ColumnDefinitions($"{UiScale.BrandIcon},{UiScale.BrandIcon},2*,3*"),
                    ColumnSpacing = UiScale.Gap, MinHeight = UiScale.DenseRow };
                var level = new TextBlock { Text = error ? "错误" : warn ? "警告" : sev == "INFO" ? "信息" : sev,
                    VerticalAlignment = VerticalAlignment.Center, FontSize = UiScale.Caption, TextTrimming = TextTrimming.CharacterEllipsis,
                    [!TextBlock.ForegroundProperty] = UiFactory.DynRes(error ? "LossBrush" : warn ? "WarnBrush" : "AccentBlueTextBrush") };
                ToolTip.SetTip(level, sev);
                var name = new TextBlock { Text = eventLabel, FontSize = UiScale.Caption, FontWeight = FontWeight.SemiBold,
                    VerticalAlignment = VerticalAlignment.Center, TextTrimming = TextTrimming.CharacterEllipsis };
                ToolTip.SetTip(name, evName);
                var detail = new TextBlock { Tag = "keep_locale", Text = detStr, FontSize = UiScale.Caption,
                    Classes = { "caption", "mono" }, VerticalAlignment = VerticalAlignment.Center, TextTrimming = TextTrimming.CharacterEllipsis };
                aRow.Children.Add(new TextBlock { Text = ts, FontSize = UiScale.Caption, Classes = { "caption", "mono" },
                    TextTrimming = TextTrimming.CharacterEllipsis, VerticalAlignment = VerticalAlignment.Center });
                Grid.SetColumn(level, 1); Grid.SetColumn(name, 2); Grid.SetColumn(detail, 3);
                aRow.Children.Add(level); aRow.Children.Add(name); aRow.Children.Add(detail);
                _ahAuditSp.Children.Add(aRow);
            }
        }
    }


    private void RenderProposals(JsonElement data)
    {
        _ahProposalsSp.Children.Clear();
        var rows = data.GetArr("proposals");
        bool complete = data.TryProp("retained_proposals", out var size) && size.ValueKind == JsonValueKind.Number
            && size.TryGetInt32(out _) && data.TryProp("research_approvals", out var verified) && verified.ValueKind == JsonValueKind.Array
            && data.TryProp("pending_items", out var queue) && queue.ValueKind == JsonValueKind.Array;
        var approved = (complete ? data.GetArr("research_approvals") : rows).Where(p =>
            p.GetStr("status") == "APPROVED" && p.GetStr("reviewed_by") == "system:research_gate").ToList();
        var pending = (complete ? data.GetArr("pending_items") : rows).Where(p =>
            p.GetStr("status").ToUpperInvariant() is "PENDING_HUMAN_APPROVAL" or "PENDING").ToList();
        int total = (int)data.GetNum("pending_proposals", pending.Count);
        var summary = new Grid { ColumnDefinitions = new ColumnDefinitions("*,*,*"), ColumnSpacing = UiScale.Inset,
            Margin = new Thickness(0, 0, 0, UiScale.Gap) };
        void Metric(string name, int count)
        {
            var pair = new StackPanel { Spacing = UiScale.Unit };
            Grid.SetColumn(pair, summary.Children.Count);
            pair.Children.Add(new TextBlock { Text = name, Classes = { "caption" }, TextWrapping = TextWrapping.Wrap });
            pair.Children.Add(new TextBlock { Text = count.ToString("N0"), FontSize = UiScale.Value, Classes = { "mono" },
                Foreground = UiFactory.ResBrush(name == "待人工复核" && count > 0 ? "WarnBrush" : "TextPrimaryBrush") });
            summary.Children.Add(pair);
        }
        Metric(complete ? "保留记录" : "近期记录", complete ? size.GetInt32() : rows.Count);
        Metric("规则自动批准", approved.Count);
        Metric("待人工复核", total);
        _ahProposalsSp.Children.Add(summary);
        void Detail(string line) => _ahProposalsSp.Children.Add(new TextBlock { Text = line, TextWrapping = TextWrapping.Wrap,
            FontSize = UiScale.Caption, Classes = { "muted" } });
        if (approved.Count == 0)
            Detail(complete ? "保留记录中尚无自动批准。" : "近期记录中尚无自动批准。");
        else
        {
            var last = approved[0];
            if (!string.IsNullOrEmpty(last.GetStr("proposal_id")))
            {
                Detail("最近自动批准");
                Detail($"{last.GetStr("symbol")}  ·  {last.GetStr("proposal_id")}  ·  {DisplayClock.Parse(last.GetStr("reviewed_utc"))?.AtDisplayZone():yyyy-MM-dd HH:mm}");
            }
        }
        if (total == 0)
            Detail("暂无待审批提案");
        else
        {
            Detail("旧提案缺少本次核验，外部提案需人工复核。");
            if (total > pending.Count) Detail("当前看板只返回最近的记录，待审总数包含更早的提案。");
            if (pending.Count == 0) return;
            var expand = new Button { Content = _showPending ? "收起待审队列" : "查看待审队列", Classes = { "ghost" } };
            expand.Click += (_, _) =>
            {
                _showPending = !_showPending;
                RenderProposals(data);
                LocaleService.ApplyToTree(_ahProposalsSp);
                _ahProposalsSp.Children.OfType<Button>().First().Focus();
            };
            _ahProposalsSp.Children.Add(expand);
            if (!_showPending) return;
            foreach (var p in pending)
            {
                string pid = p.GetStr("proposal_id", "id");
                string side = p.GetStr("side").ToUpperInvariant();
                string sym = p.GetStr("symbol").ToUpperInvariant();
                string venue = p.GetStr("venue").ToUpperInvariant();
                double notional = p.GetNum("notional_usd", 0);
                string actor = p.GetStr("actor");
                string rationale = p.GetStr("rationale", "summary", "reason");
                string created = p.GetStr("created_utc", "created_at");
                created = DisplayClock.Parse(created)?.AtDisplayZone().ToString("yyyy-MM-dd HH:mm") ?? created;

                bool isSell = side == "SELL" || side == "SHORT";
                string sideHex = string.IsNullOrEmpty(side) ? "#60A5FA" : (isSell ? "#EF4444" : "#22C55E");
                string sideLbl = side switch { "BUY" => "买入", "SELL" => "卖出", "" => "策略提案", _ => side };
                string headline = !string.IsNullOrEmpty(sym)
                    ? $"{sym}{(notional > 0 ? $" · ${notional:N0}" : "")}{(!string.IsNullOrEmpty(venue) ? $" · {MarketChannel.VenueName(venue.ToLowerInvariant())}" : "")}"
                    : p.GetStrOr("action", p.GetStrOr("tool", p.GetStrOr("title", pid)));

                var hdrRow = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), ColumnSpacing = UiScale.Gap };
                var titleSp = new WrapPanel { Orientation = Orientation.Horizontal, VerticalAlignment = VerticalAlignment.Center };
                var sBadge = UiFactory.Badge(sideLbl, out _, sideHex, $"#24{sideHex.TrimStart('#')}");
                sBadge.Margin = new Thickness(0, 0, 6, 2);
                titleSp.Children.Add(sBadge);
                titleSp.Children.Add(new TextBlock { Text = headline, FontSize = UiScale.Body, FontWeight = FontWeight.SemiBold, VerticalAlignment = VerticalAlignment.Center, Margin = new Thickness(0, 0, 8, 2) });
                titleSp.Children.Add(new TextBlock { Text = $"{pid}{(string.IsNullOrEmpty(created) ? "" : $" · {created}")}", FontSize = UiScale.Micro, Classes = { "caption", "mono" }, VerticalAlignment = VerticalAlignment.Center, Margin = new Thickness(0, 0, 0, 2) });

                var btns = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Unit, VerticalAlignment = VerticalAlignment.Center };
                var bOk = new Button { Content = "批准", Classes = { "success" }, Padding = new Thickness(10, 3.5), FontSize = UiScale.Caption };
                bOk.Click += async (_, _) => await DecideAgentProposalAsync(pid, true);
                var bNo = new Button { Content = "驳回", Classes = { "danger" }, Padding = new Thickness(10, 3.5), FontSize = UiScale.Caption };
                bNo.Click += async (_, _) => await DecideAgentProposalAsync(pid, false);
                btns.Children.Add(bOk); btns.Children.Add(bNo);
                Grid.SetColumn(titleSp, 0); Grid.SetColumn(btns, 1);
                hdrRow.Children.Add(titleSp); hdrRow.Children.Add(btns);

                var cardBody = new StackPanel { Spacing = UiScale.Unit };
                cardBody.Children.Add(hdrRow);
                if (!string.IsNullOrWhiteSpace(rationale))
                    cardBody.Children.Add(new TextBlock { Text = rationale, FontSize = UiScale.Caption, Classes = { "muted" }, TextWrapping = TextWrapping.Wrap, LineHeight = 16 });
                if (!string.IsNullOrWhiteSpace(actor))
                    cardBody.Children.Add(new TextBlock { Text = $"发起方 · {actor}", FontSize = UiScale.Micro, Classes = { "caption", "mono" } });

                var pCard = new Border { CornerRadius = UiScale.Medium, BorderThickness = new Thickness(1), Padding = new Thickness(11, 8), Child = cardBody };
                pCard.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceBarBrush"));
                pCard.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderGroupBrush"));
                _ahProposalsSp.Children.Add(pCard);
            }
        }
    }

    private void UpdateReadingLabels()
    {
        foreach (var (control, label) in _readingControls)
            Avalonia.Automation.AutomationProperties.SetName(control, LocaleService.Tr(label));
    }

    public void OnLocaleChanged()
    {
        UpdateReadingLabels();
        _syncingLangCombo = true;
        _langCombo.SelectedIndex = -1;
        foreach (var item in _langCombo.Items.OfType<ComboBoxItem>())
            item.Content = LocaleService.Tr(LocaleService.GetLanguageNativeLabel(item.Tag?.ToString()));
        UiFactory.SelectComboTag(_langCombo, LocaleService.CurrentLanguage);
        _syncingLangCombo = false;
        if (_currentKey == "developer") RenderDevParamGroup();
        if (_currentKey == "workshop") ShowWorkshop();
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
        if (!_manualsLoaded)
        {
            _markdownViewer.RenderMarkdown(_manualFailed ? "> 手册加载失败，请检查当前节点连接后刷新文档。" : "正在加载使用手册…");
            return;
        }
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
        else
        {
            _markdownViewer.RenderMarkdown(LocaleService.T("该章节文档暂无内容，请确认本地 docs/ 目录完整。", "No content available for this section."));
        }
    }

    private async Task LoadManualsAsync()
    {
        int revision = ++_manualRevision;
        _manualsLoaded = _manualFailed = false;
        _manualDocs.Clear();
        _cliGroups.Clear();
        ApplyManualFilter();
        var res = await _host.Api.GetAsync("/api/docs/manuals");
        if (!Current || revision != _manualRevision) return;
        _manualFailed = !res.Ok || !Confirmed(res.Data);
        if (!_manualFailed)
        {
            _manualsLoaded = true;
            var d = res.Data;
            _manualDocs["user_manual_md"] = d.GetStr("user_manual_md", "content");
            _manualDocs["tutorial_md"] = d.GetStr("tutorial_md");
            _manualDocs["tutorial_md_en"] = d.GetStr("tutorial_md_en", "tutorial_en_md");
            _manualDocs["quant_guide_md"] = d.GetStr("quant_guide_md");
            _manualDocs["live_manual_md"] = d.GetStr("live_manual_md");
            _manualDocs["live_manual_md_en"] = d.GetStr("live_manual_md_en", "live_manual_en_md");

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
            ApplyManualFilter();
        }
    }

    private bool _showingChangelog;
    private async void OpenChangelog()
    {
        if (_showingChangelog) return;
        _showingChangelog = true;
        try { await OpenChangelogAsync(); }
        finally { _showingChangelog = false; }
    }

    private async Task OpenChangelogAsync()
    {
        var owner = _host.OwnerWindow;
        string md;
        try { md = await File.ReadAllTextAsync(Path.Combine(AppContext.BaseDirectory, "CHANGELOG.md")); }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
        {
            md = "# 更新日志\n\n无法读取本机更新日志，请在项目源码中查看 CHANGELOG.md。";
        }
        if (!Current || _currentKey != "about" || !owner.IsVisible) return;

        var viewer = new MarkdownViewerControl(msg => _host.Toast(msg, "ok"));
        var tools = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Gap };

        // 先绘制最新版本，历史记录按需渲染。全文保留文件原貌，便于检索和复制。
        var versions = System.Text.RegularExpressions.Regex.Matches(md, @"(?m)^## \[(v[\w.-]+)\]");
        if (versions.Count > 0)
        {
            var selector = UiFactory.MakeCombo(versions.Select(m => (m.Groups[1].Value, m.Groups[1].Value))
                .Append(("全部版本", "all")), UiScale.Navigation);
            void RenderVersion()
            {
                int i = selector.SelectedIndex;
                if (i < 0 || i >= versions.Count) { viewer.RenderMarkdown(md); return; }
                int end = i + 1 == versions.Count ? md.Length : versions[i + 1].Index;
                string entry = md[versions[i].Index..end];
                // 版本号和日期保留为标题，完整的双语发布说明按正文折行。
                int split = entry.IndexOf(" · ", StringComparison.Ordinal);
                int line = entry.IndexOf('\n');
                if (split > 0 && split < line)
                {
                    var summary = entry[(split + 3)..line].Replace("`", "");
                    entry = entry[..split] + "\n\n" + summary + entry[line..];
                }
                viewer.RenderMarkdown(entry);
            }
            selector.SelectionChanged += (_, _) => RenderVersion();
            tools.Children.Add(selector);
            RenderVersion();
        }
        else viewer.RenderMarkdown(md);
        var btnCopy = new Button { Content = "复制全文", Classes = { "ghost" }, Padding = UiScale.ButtonPadding };
        tools.Children.Add(btnCopy);
        btnCopy.Click += async (_, _) =>
        {
            try
            {
                if (owner.Clipboard is { } clipboard)
                {
                    await clipboard.SetTextAsync(md);
                    _host.Toast("已复制更新日志", "ok");
                    return;
                }
            }
            catch (System.Runtime.InteropServices.COMException) { }
            _host.Notify("暂时无法访问剪贴板，请稍后重试。", true);
        };
        await ShowAboutSheet("更新日志", viewer, tools, journal: true);
    }

    private int _updateRevision;
    private bool _checkingUpdate;
    private bool UpdateDraft => _fields.Any(f => f.Section == "about" && f.Dirty);

    private void ShowUpdateStatus(JsonElement data)
    {
        if (!Confirmed(data))
        {
            _updateStatusTxt.Text = "无法读取检查结果，请核对节点连接和更新来源。";
            return;
        }
        var repo = Config.GetStr("github_update_repo");
        if ((repo.Length != 0 && data.GetStr("repo") is { Length: > 0 } reported && !repo.Equals(reported, StringComparison.OrdinalIgnoreCase)) ||
            (_loadedOnce && data.GetStr("branch") is { Length: > 0 } branch && branch != Config.GetStr("github_update_branch")) ||
            (_loadedOnce && data.GetStr("channel") is { Length: > 0 } channel && channel != Config.GetStr("github_update_channel")))
        {
            _updateStatusTxt.Text = "检查来源与本页不同，请刷新设置后重试。";
            return;
        }
        var result = data.GetStr("last_check_status") switch
        {
            "ok" or "not_modified" or "webhook_ok" when data.TryProp("latest_id", out _) && data.GetStr("latest_id").Length == 0
                => "当前来源还没有版本记录，请重新检查",
            "ok" or "not_modified" or "webhook_ok" => ExecutionAuthorization.Flag(data, "update_available") switch
            {
                true => "检测到更新",
                false => "上次检查未发现更新",
                _ => "检查结果不完整，请重新检查",
            },
            "no_releases" => "仓库暂无发布版本",
            "error" => "检查失败，请核对仓库、分支与访问权限",
            _ => "尚未检查更新",
        };
        if (DateTimeOffset.TryParse(data.GetStr("last_checked_utc"), out var time))
            result += $" · {time.AtDisplayZone():yyyy-MM-dd HH:mm}";
        if (ExecutionAuthorization.Flag(data, "can_apply_update") == false)
        {
            var local = data.GetObj("local");
            result += ExecutionAuthorization.Flag(local, "dirty") == true ? " · 节点有本地改动，无法更新源码" :
                ExecutionAuthorization.Flag(local, "is_git_repo") == false ? " · 节点未使用源码仓库" : " · 请核对节点的仓库与分支，暂不能更新源码";
        }
        _updateStatusTxt.Text = result;
    }

    private async Task LoadUpdateStatusAsync()
    {
        if (_checkingUpdate || UpdateDraft) return;
        _updateStatusTxt.Text = "正在读取更新状态…";
        int revision = ++_updateRevision;
        var res = await _host.Api.GetAsync("/api/system/update-status", suppressAuthEvent: true, timeoutSec: 12);
        if (!Current || revision != _updateRevision) return;
        if (UpdateDraft) _updateStatusTxt.Text = "更新设置已更改，请保存后重新检查。";
        else ShowUpdateStatus(res.Ok && !res.FromCache ? res.Data : default);
    }

    private async Task CheckUpdateAsync()
    {
        if (_saving || _checkingUpdate || !Current || _currentKey != "about") return;
        if (UpdateDraft)
        {
            _updateStatusTxt.Text = "请先保存或撤销更新设置，再检查更新。";
            return;
        }
        int revision = ++_updateRevision;
        _checkingUpdate = true;
        _updateStatusTxt.Text = "正在检查更新…";
        try
        {
            var res = await _host.Api.PostAsync("/api/system/update/check", new { force = true }, timeoutSec: 30);
            if (!Current || revision != _updateRevision) return;
            if (UpdateDraft) _updateStatusTxt.Text = "更新设置已更改，请保存后重新检查。";
            else if (!res.Ok && res.Data.TryProp("repo", out _) && res.Data.GetStr("repo").Length == 0)
                _updateStatusTxt.Text = "节点未识别到仓库，请填写仓库名称并保存。";
            else ShowUpdateStatus(res.Ok ? res.Data : default);
        }
        finally { _checkingUpdate = false; }
    }

    private async Task ApplyUpdateAsync()
    {
        if (_saving || !Current || _currentKey != "about") return;
        if (_checkingUpdate || !_loadedOnce || _host.PrivacyMasked)
        {
            _host.Notify(_checkingUpdate ? "请等待检查完成。" : "请解除隐匿并同步节点设置后再操作。", true);
            return;
        }
        if (!Paper(Config) || RawDraft || _fields.Any(f => f.Dirty))
        {
            _host.Notify("请切回模拟模式，保存或撤销待处理的修改。", true);
            return;
        }
        async Task<(string Repo, string Branch, string Commit)?> Target()
        {
            if (!Current || _host.PrivacyMasked) return null;
            var res = await _host.Api.GetAsync("/api/system/update-status");
            var data = res.Data;
            var local = data.GetObj("local");
            if (!Current || _host.PrivacyMasked || !res.Ok || res.FromCache || !Confirmed(data) ||
                ExecutionAuthorization.Flag(data, "can_apply_update") != true ||
                ExecutionAuthorization.Flag(local, "is_git_repo") != true || ExecutionAuthorization.Flag(local, "dirty") != false) return null;
            string repo = data.GetStr("configured_repo"), branch = data.GetStr("branch"), commit = local.GetStr("head_sha");
            if (repo.Length == 0 || branch.Length == 0 || commit.Length < 7 || repo != data.GetStr("repo") ||
                repo != Config.GetStr("github_update_repo") || branch != Config.GetStr("github_update_branch")) return null;
            var fresh = await _host.Api.GetAsync("/api/settings");
            var cfg = fresh.Data.GetObj("config");
            if (!fresh.Ok || fresh.FromCache || !Paper(cfg) || !SameProperty(cfg, Config, "updated_at") ||
                cfg.GetStr("venue") != Config.GetStr("venue") || cfg.GetStr("github_update_repo") != repo ||
                cfg.GetStr("github_update_branch") != branch) return null;
            return (repo, branch, commit);
        }
        SetSaving(true);
        ++_updateRevision;
        try
        {
            if (await Target() is not { } target)
            {
                _updateStatusTxt.Text = "无法更新源码，请核对节点连接、仓库、分支和本地改动。";
                _host.Notify(_updateStatusTxt.Text, true);
                return;
            }
            if (!Current || _host.PrivacyMasked || !await PrismDialog.ShowConfirmAsync("更新节点源码",
                $"{BackendEndpointService.Host}  ·  {target.Repo}  ·  {target.Branch}\n将拉取并合并分支最新提交。不会更新桌面程序，也不会自动重启节点。",
                PrismDialogTone.Warning, "确认更新", "取消")) return;
            if (await Target() != target || !Current || _host.PrivacyMasked)
            {
                if (Current) _host.Notify("节点状态已变化，未执行更新。", true);
                return;
            }
            var result = await _host.Api.PostAsync("/api/system/update/apply", new { confirm = true }, timeoutSec: 60);
            if (!Current) return;
            var changed = ExecutionAuthorization.Flag(result.Data, "changed");
            if (!result.Ok || !Confirmed(result.Data) || changed == null)
            {
                _host.Notify("未能核实更新结果，请检查节点。", true);
                return;
            }
            _updateStatusTxt.Text = changed == true ? "节点源码已更新，请核对依赖并择时重启节点。" : "节点源码无变化";
        }
        finally { SetSaving(false); }
    }

    private static Grid ThreeCol(Control a, Control b, Control c)
    {
        var row = new Grid { ColumnDefinitions = new ColumnDefinitions("*,*,*"), ColumnSpacing = UiScale.Gap };
        Grid.SetColumn(b, 1);
        Grid.SetColumn(c, 2);
        row.Children.Add(a);
        row.Children.Add(b);
        row.Children.Add(c);
        return row;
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

    private static Grid VenueGrid(VenueBrandLogos.VenueMeta[] venues, int columns,
        Dictionary<string, Border> cards, Dictionary<string, TextBlock> badges, Action<string> select)
    {
        var grid = new Grid { ColumnSpacing = UiScale.Gap, RowSpacing = UiScale.Gap };
        for (int i = 0; i < columns; i++) grid.ColumnDefinitions.Add(new ColumnDefinition(GridLength.Star));
        for (int i = 0; i < venues.Length; i++)
        {
            if (i % columns == 0) grid.RowDefinitions.Add(new RowDefinition(GridLength.Auto));
            var meta = venues[i];
            var card = BuildVenueSelectorCard(meta, badges, () => select(meta.Id));
            cards[meta.Id] = card;
            Grid.SetRow(card, i / columns);
            Grid.SetColumn(card, i % columns);
            grid.Children.Add(card);
        }
        return grid;
    }

    private static Border BuildVenueSelectorCard(VenueBrandLogos.VenueMeta meta, Dictionary<string, TextBlock> badgeMap, Action onSelect)
    {
        // 历史渠道表的第二列存放英文商号，第三列存放本地化名称。
        bool stock = VenueBrandLogos.UsBrokers.Contains(meta);
        string subtitle = meta.Id switch
        {
            "binance" => "现货与永续",
            "bybit" or "okx" or "bitget" => "永续合约",
            "gateio" or "kucoin" or "hyperliquid" => "连接配置",
            "polymarket" => "订单簿与签名",
            "binance_prediction" => "预测钱包与合约",
            "alpaca" => "羊驼证券",
            "tradier" => "美股与期权经纪",
            "moomoo" => "富途证券",
            _ => meta.NameCn,
        };
        var title = new TextBlock { Text = stock ? meta.NameEn : VenueName(meta.Id), FontSize = UiScale.Label, FontWeight = FontWeight.SemiBold,
            TextTrimming = TextTrimming.CharacterEllipsis };
        var current = new TextBlock { Text = "当前", FontSize = UiScale.Micro, FontWeight = FontWeight.SemiBold,
            [!TextBlock.ForegroundProperty] = UiFactory.DynRes("GainBrush") };
        badgeMap[meta.Id] = current;
        var mark = new Border { Child = current, IsVisible = false, VerticalAlignment = VerticalAlignment.Center,
            Padding = UiScale.SegmentPadding, CornerRadius = UiScale.Small,
            [!Border.BackgroundProperty] = UiFactory.DynRes("GainBgBrush") };
        var row = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*,Auto"), ColumnSpacing = UiScale.Gap,
            VerticalAlignment = VerticalAlignment.Center };
        var logo = VenueBrandLogos.CreateBadge(meta, UiScale.Field);
        logo.VerticalAlignment = VerticalAlignment.Center;
        row.Children.Add(logo);
        Grid.SetColumn(mark, 2);
        row.Children.Add(mark);
        var hint = new TextBlock { Text = subtitle, FontSize = UiScale.Caption, Classes = { "muted" },
            TextTrimming = TextTrimming.CharacterEllipsis };
        var labels = new StackPanel { Spacing = UiScale.Fine, VerticalAlignment = VerticalAlignment.Center,
            Children = { title, hint } };
        Grid.SetColumn(labels, 1);
        row.Children.Add(labels);
        var button = new Button
        {
            Classes = { "ghost" }, Content = row, HorizontalAlignment = HorizontalAlignment.Stretch,
            CornerRadius = UiScale.Medium, HorizontalContentAlignment = HorizontalAlignment.Stretch, Padding = new Thickness(UiScale.Inset),
        };
        Avalonia.Automation.AutomationProperties.SetName(button, VenueName(meta.Id));
        ToolTip.SetTip(button, VenueHint(meta.Id));
        button.Click += (_, _) => onSelect();
        return new Border { ClipToBounds = true, CornerRadius = UiScale.Medium, Child = button };
    }

    private static string VenueHint(string venue) => venue switch
    {
        "schwab" => "美股一级报价与期权链，按授权区分实时和参考行情",
        "ibkr" => "通过本地网关读取一级报价",
        "moomoo" => "读取本地网关已订阅的盘口，档数取决于返回数据",
        "binance" => "现货与永续分开显示，模拟委托仅限默认现货",
        "bybit" or "bitget" => "终端提供永续合约行情，按合约代码匹配",
        "okx" => "永续合约盘口数量按张显示",
        "polymarket" or "binance_prediction" => "核对事件与结算规则后再配置",
        _ => "可保存连接设置，终端行情暂未接入",
    };

    private static Grid BuildVenueDetailHeader(VenueBrandLogos.VenueMeta meta, string primaryBtnText, Action onSetPrimary, Func<Task>? onTest)
    {
        var leftSp = new StackPanel { VerticalAlignment = VerticalAlignment.Center, Spacing = UiScale.Unit };
        leftSp.Children.Add(new TextBlock { Text = VenueName(meta.Id) + " 连接设置", FontSize = UiScale.Label, FontWeight = FontWeight.SemiBold });
        leftSp.Children.Add(new TextBlock { Text = VenueHint(meta.Id), FontSize = UiScale.Caption, Classes = { "muted" }, TextWrapping = TextWrapping.Wrap });

        var rightSp = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Gap, VerticalAlignment = VerticalAlignment.Center };
        var bPri = new Button { Content = primaryBtnText, Classes = { "primary" }, Padding = UiScale.ButtonPadding, FontSize = UiScale.Caption };
        bPri.Click += (_, _) => onSetPrimary();
        rightSp.Children.Add(bPri);
        if (onTest != null)
        {
            var bTst = new Button { Content = "测试已保存连接", Classes = { "ghost" }, Padding = UiScale.ButtonPadding, FontSize = UiScale.Caption };
            bTst.Click += async (_, _) => await onTest();
            rightSp.Children.Add(bTst);
        }

        var hdr = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), ColumnSpacing = UiScale.Inset, Margin = new Thickness(0, 0, 0, UiScale.Unit) };
        Grid.SetColumn(leftSp, 0); Grid.SetColumn(rightSp, 1);
        hdr.Children.Add(leftSp); hdr.Children.Add(rightSp);
        return hdr;
    }

    private static Border WrapVenueDetailCard(Control content)
    {
        return new Border { Classes = { "settings-group" }, Padding = new Thickness(UiScale.Section), Child = content };
    }

    private void SelectUsVenueCard(string id)
    {
        if (!CanBrowse("tradfi-broker", id)) return;
        _selectedUsCard = id;
        ShowVenue(_usVenueDetailPanes, _usVenueCards, id);
    }

    private void SyncUsVenueBadges(string? primaryId)
    {
        string p = MarketChannel.Normalize(primaryId ?? "");
        MarkCurrent(_usVenueBadges, p);
        if (_usVenueCards.ContainsKey(p)) SelectUsVenueCard(p);
    }

    private void SelectCryptoVenueCard(string id)
    {
        if (!CanBrowse("crypto-exchange", id)) return;
        _selectedCryptoCard = id;
        ShowVenueAddress();
        ShowVenue(_cryptoVenueDetailPanes, _cryptoVenueCards, id);
    }

    private void SyncCryptoVenueBadges(string? primaryId)
    {
        string p = MarketChannel.Normalize(primaryId ?? "");
        MarkCurrent(_cryptoVenueBadges, p);
        if (_cryptoVenueCards.ContainsKey(p)) SelectCryptoVenueCard(p);
    }

    private void SelectPredVenueCard(string id)
    {
        if (!CanBrowse("prediction", id)) return;
        _selectedPredCard = id;
        ShowVenue(_predVenueDetailPanes, _predVenueCards, id);
    }

    private void SetPrimaryPredVenue(string id)
    {
        if (_saving || !_loadedOnce || !CanBrowse("prediction", id)) return;
        UiFactory.SelectComboTag(_predProvCombo, id);
        SelectPredVenueCard(id);
        _host.Notify("已选择预测市场平台，请核对后保存。");
    }

    private void SyncPredVenueBadges(string? primaryId)
    {
        string p = primaryId ?? "";
        MarkCurrent(_predVenueBadges, p);
        if (_predVenueCards.ContainsKey(p)) SelectPredVenueCard(p);
    }

    private static void MarkCurrent(Dictionary<string, TextBlock> labels, string id)
    {
        foreach (var (key, label) in labels)
            if (label.Parent is Border mark) mark.IsVisible = key.Equals(id, StringComparison.OrdinalIgnoreCase);
    }

    private void ShowVenue(Dictionary<string, Control> panes, Dictionary<string, Border> cards, string selectedId)
    {
        foreach (var (id, card) in cards)
        {
            bool active = string.Equals(id, selectedId, StringComparison.OrdinalIgnoreCase);
            var pane = panes[id];
            if (pane.IsVisible == active && card.Background != null) continue;
            pane.IsVisible = active;
            if (active && !_applying && pane.IsEffectivelyVisible) MotionEngine.PlayFlyoutIn(pane, UiScale.Unit);
            card.Bind(Border.BackgroundProperty, UiFactory.DynRes(active ? "SurfaceSelectedBrush" : "SurfaceGroupBrush"));
        }
    }

    private Action<Uri> _launchUri;

    [System.Runtime.InteropServices.DllImport("shell32.dll", CharSet = System.Runtime.InteropServices.CharSet.Unicode, ExactSpelling = true)]
    private static extern nint ShellExecuteW(nint owner, string operation, string file, string? parameters, string? directory, int show);

    private void OpenInBrowser(Uri uri) => LaunchWebPage(this, uri);

    internal static void LaunchWebPage(Control anchor, Uri uri)
    {
        if (!uri.IsAbsoluteUri || uri.Scheme is not ("https" or "http") || uri.UserInfo.Length != 0 || uri.Host.Length == 0)
            throw new InvalidOperationException();
        // 默认浏览器已运行时，直接交给它创建前台标签页。
        try
        {
            using var choice = Microsoft.Win32.Registry.CurrentUser.OpenSubKey(
                $@"Software\Microsoft\Windows\Shell\Associations\UrlAssociations\{uri.Scheme}\UserChoice");
            string? app = (choice?.GetValue("ProgId") as string) switch
            {
                "ChromeHTML" => @"Google\Chrome\Application\chrome.exe",
                "MSEdgeHTM" => @"Microsoft\Edge\Application\msedge.exe",
                _ => null
            };
            if (app != null)
                foreach (var folder in new[] { Environment.SpecialFolder.ProgramFiles, Environment.SpecialFolder.ProgramFilesX86, Environment.SpecialFolder.LocalApplicationData })
                {
                    string path = System.IO.Path.Combine(Environment.GetFolderPath(folder), app);
                    if (!System.IO.File.Exists(path)) continue;
                    using var process = System.Diagnostics.Process.Start(new System.Diagnostics.ProcessStartInfo(path)
                        { UseShellExecute = false, ArgumentList = { "--new-tab", uri.AbsoluteUri } });
                    if (process != null) return;
                }
        }
        catch (Exception e) when (e is System.ComponentModel.Win32Exception or UnauthorizedAccessException or System.IO.IOException or System.Security.SecurityException) { }
        var owner = TopLevel.GetTopLevel(anchor)?.TryGetPlatformHandle()?.Handle ?? 0;
        nint result = ShellExecuteW(owner, "open", uri.AbsoluteUri, null, null, 1);
        if (result <= 32) throw new System.ComponentModel.Win32Exception((int)result);
    }

    private bool OpenUrl(string url)
    {
        if (Uri.TryCreate(url, UriKind.Absolute, out var uri) && uri.Scheme is "http" or "https" && uri.UserInfo.Length == 0)
        {
            try
            {
                _launchUri(uri);
                return true;
            }
            catch (Exception ex) when (ex is System.ComponentModel.Win32Exception or InvalidOperationException or NotSupportedException) { }
        }
        _host.Notify("未能打开链接，请检查地址和系统默认浏览器。", true);
        return false;
    }

    private void OnTrayPreferencesChanged() => Avalonia.Threading.Dispatcher.UIThread.Post(() =>
        {
            bool prev = _applying;
            _applying = true;
            try
            {
                UiFactory.SelectComboTag(_closeActionCombo, TrayHostService.CloseAction);
            }
            finally { _applying = prev; }
        });

    public void Dispose()
    {
        _aboutSheet?.Close();
        _applying = true;
        TrayHostService.PrefsChanged -= OnTrayPreferencesChanged;
        _host.PrivacyMaskChanged -= OnSettingsPrivacy;
        _host.AccountChanged -= _vault.ResetInput;
        _customPyNameBox.PropertyChanged -= OnStrategyDraftChanged;
        _customPyCodeBox.PropertyChanged -= OnStrategyDraftChanged;
        _customPyCodeBox.Text = "";
        _disposed = true;
        _rawJsonBox.PropertyChanged -= OnSettingChanged;
        foreach (var f in _fields)
        {
            f.Input.PropertyChanged -= OnSettingChanged;
            if (f.Type == Kind.Secret && f.Input is TextBox box) box.Text = "";
        }
        _schwabOauthRespBox.Text = "";
        _vault.Dispose();
        _adminCurPwBox.Text = _adminNewPwBox.Text = _adminNewPw2Box.Text = "";
    }
}
