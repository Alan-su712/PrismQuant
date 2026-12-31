using System.Text.Json;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Layout;
using Avalonia.Media;
using PrismQuantDesktop.Controls;
using PrismQuantDesktop.Dialogs;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Views;

/// <summary>按账户展示风险、敞口及账本核对结果。</summary>
public sealed class RiskVaultView : UserControl, IWorkstationView, IDisposable
{
    private readonly WorkstationHost _host;
    private readonly WorkspaceTabs _tabs;
    private readonly TextBlock _hdrTitle = new() { Text = "组合风控", FontSize = UiScale.Body, TextTrimming = TextTrimming.CharacterEllipsis, FontWeight = FontWeight.SemiBold };
    private readonly TextBlock _hdrSub = new() { Text = "正在读取风险报告", FontSize = UiScale.Caption, TextTrimming = TextTrimming.CharacterEllipsis, Classes = { "muted" } };
    private readonly TextBlock _kScore = new() { Text = "--", FontSize = UiScale.Value, FontWeight = FontWeight.Bold, Classes = { "mono" } };
    private readonly TextBlock _kConc = new() { Text = "--", FontSize = UiScale.Value, FontWeight = FontWeight.Bold, Classes = { "mono" } };
    private readonly TextBlock _kDd = new() { Text = "--", FontSize = UiScale.Value, FontWeight = FontWeight.Bold, Classes = { "mono" } };
    private readonly TextBlock _kVault = new() { Text = "--", FontSize = UiScale.Value, FontWeight = FontWeight.Bold };

    private readonly TextBlock[] _defSub = new TextBlock[6];
    private readonly SkiaDonutGauge _allocDonut = new();
    private readonly SkiaMetricBars _riskBars = new() { MinimumScale = 100, PrimaryLegend = "仓位占比", EmptyText = "暂无可比较的持仓数据" };
    private readonly SkiaDonutGauge _healthGauge = new() { Height = 156, ShowLegend = true };

    private readonly TextBlock _kVar95 = new() { Text = "--", FontSize = UiScale.Heading, FontWeight = FontWeight.Bold, Classes = { "mono" } };
    private readonly TextBlock _kCvar95 = new() { Text = "--", FontSize = UiScale.Heading, FontWeight = FontWeight.Bold, Classes = { "mono" } };
    private readonly TextBlock _kGrossNet = new() { Text = "--", FontSize = UiScale.Heading, FontWeight = FontWeight.Bold, Classes = { "mono" } };
    private readonly TextBlock _kPortBeta = new() { Text = "--", FontSize = UiScale.Heading, FontWeight = FontWeight.Bold, Classes = { "mono" } };
    private readonly TextBlock _txtPnlExplain = new() { Text = "PnL 归因同步中…", FontSize = UiScale.Caption, Classes = { "muted", "mono" }, TextWrapping = TextWrapping.Wrap };
    private readonly SkiaMatrixHeatmap _corrHeatmap = new() { CorrelationMode = true, EmptyText = "暂无对齐的历史收益矩阵" };
    private readonly SkiaMarketGrid _gridStress = new() { HeaderHeight = 25, RowHeight = 26, EmptyText = "暂无可用压力测试结果" };
    private readonly SkiaMarketGrid _gridReconcile = new() { HeaderHeight = 25, RowHeight = 27, EmptyText = "暂无对账记录" };
    private readonly TextBlock _txtReconcileMeta = new() { Text = "对账状态：待同步", FontSize = UiScale.Caption, Classes = { "caption", "mono" }, VerticalAlignment = VerticalAlignment.Center };

    private readonly SkiaMarketGrid _gridExp = new() { EmptyText = "暂无可展示的持仓敞口" };
    private readonly VaultPane _vault;
    private readonly Button _obsStart, _obsStop, _audit, _run;
    private bool _observing, _disposed;
    private int _actionVersion;
    private readonly long _session = DesktopCacheService.SessionVersion;
    private readonly TextBlock _obsTxt = new() { Text = "正在读取观察记录…", FontSize = UiScale.Caption, Classes = { "muted" }, TextWrapping = TextWrapping.Wrap };
    private readonly ProgressBar _obsBar = new() { Minimum = 0, Maximum = 100, Height = 6 };

    private sealed record ExpRow(string Sym, string Market, string Source, string Weight, string Pnl, string RiskLevel, double? PnlVal, double? RawWeight);
    private sealed record StressRow(string Scenario, string ImpactUsd, string ImpactPct, string Severity, double RawPct);
    private sealed record ReconRow(string Domain, string Venue, string LocalNav, string VenueNav, string DriftBps, string PosCmp, string Status, string Note, bool IsDrift);

    public RiskVaultView(WorkstationHost host)
    {
        _host = host;

        var hdr = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*,Auto"), ColumnSpacing = UiScale.Section };
        var hl = new StackPanel { Spacing = UiScale.Fine, VerticalAlignment = VerticalAlignment.Center };
        hl.Children.Add(_hdrTitle); hl.Children.Add(_hdrSub);
        var hr = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Gap, VerticalAlignment = VerticalAlignment.Center };
        _audit = new Button { Content = "审计校验", Classes = { "ghost" } };
        _audit.Click += async (_, _) => await VerifyAuditAsync();
        _resume = new Button { Content = "解除急停", Classes = { "ghost" }, IsEnabled = false };
        var bResume = _resume;
        bResume.Click += (_, _) => _host.OpenResumeDialog();
        var bKill = new Button { Content = "紧急停止", Classes = { "danger" } };
        bKill.Click += (_, _) => _host.OpenKillDialog();
        hr.Children.Add(_audit); hr.Children.Add(bResume); hr.Children.Add(bKill);
        Grid.SetColumn(hl, 1); Grid.SetColumn(hr, 2);
        hdr.Children.Add(hl); hdr.Children.Add(hr);

        var kpiGrid = UiFactory.KpiStrip(
            UiFactory.KpiGlassCard("风控评分", _kScore), UiFactory.KpiGlassCard("账户最大单仓", _kConc),
            UiFactory.KpiGlassCard("日内回撤", _kDd), UiFactory.KpiGlassCard("密钥金库", _kVault));
        var vizGrid = new Grid { RowDefinitions = new RowDefinitions("*,*"), RowSpacing = UiScale.Unit };
        var refreshStock = new Button { Classes = { "ghost" }, Content = "读取美股快照" };
        refreshStock.Click += async (_, _) =>
        {
            if (_host.PrivacyMasked) { _host.Notify("隐匿模式下不读取账户。", true); return; }
            var scope = _host.Accounts;
            refreshStock.IsEnabled = false;
            try
            {
                var snapshot = await _host.RefreshStockAsync();
                if (_disposed || scope != _host.Accounts || _host.PrivacyMasked || _session != DesktopCacheService.SessionVersion) return;
                if (snapshot.ValueKind != JsonValueKind.Object)
                {
                    _host.Notify("未获取到当前券商的只读快照，请核对授权。", true);
                    return;
                }
                var r = _report;
                var status = scope.MatchesStatus(r.Status) ? r.Status : default;
                _report.Status = WithRadar(status, snapshot);
                RenderRisk();
                await RefreshAsync();
            }
            finally { refreshStock.IsEnabled = true; }
        };
        var split = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*"), Children = { _allocDonut } };
        _allocDonut.Width = UiScale.BrandIcon + UiScale.Rail;
        var list = new ScrollViewer { Content = _assetRows, Padding = UiScale.TabPadding, VerticalAlignment = VerticalAlignment.Center };
        Grid.SetColumn(list, 1);
        split.Children.Add(list);
        var pAlloc = UiFactory.BentoPane("账户资产分布", refreshStock, split);
        var pRiskContrib = UiFactory.BentoPane("单仓权重", _riskBars);
        Grid.SetRow(pRiskContrib, 1);
        vizGrid.Children.Add(pAlloc);
        vizGrid.Children.Add(pRiskContrib);

        var instKpiGrid = UiFactory.KpiStrip(
            UiFactory.KpiGlassCard("单日风险价值 · 95%", _kVar95), UiFactory.KpiGlassCard("预期尾部损失 · 95%", _kCvar95),
            UiFactory.KpiGlassCard("总杠杆 / 净杠杆", _kGrossNet), UiFactory.KpiGlassCard("市场敏感度 / 分散度", _kPortBeta));
        _gridStress.SetColumns(
            new("极端压力情景", 0, 1.8f),
            new("预估冲击 ($)", 96, kind: GridColKind.Pnl),
            new("净值回撤 (%)", 88, kind: GridColKind.Pnl),
            new("评级", 78, kind: GridColKind.Badge, align: GridColAlign.Center));
        var stressCorrGrid = new Grid { ColumnDefinitions = new ColumnDefinitions("1.25*,10,1*") };
        var pStress = UiFactory.BentoPane("情景损益", null, _gridStress);
        var pCorr = UiFactory.BentoPane("持仓相关性", null, _corrHeatmap);
        Grid.SetColumn(pStress, 0); Grid.SetColumn(pCorr, 2);
        stressCorrGrid.Children.Add(pStress); stressCorrGrid.Children.Add(pCorr);

        _gridReconcile.SetColumns(
            new("市场", 96), new("账本 / 渠道", 124),
            new("本地净值", 116, kind: GridColKind.Numeric),
            new("对方净值", 116, kind: GridColKind.Numeric),
            new("偏差基点", 86, kind: GridColKind.Numeric),
            new("持仓数", 92, align: GridColAlign.Center),
            new("核对结果", 100, kind: GridColKind.Badge, align: GridColAlign.Center),
            new("说明", 0, 1));
        var reconRight = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Gap, VerticalAlignment = VerticalAlignment.Center };
        _run = new Button { Content = "立即对账", Classes = { "primary" }, Padding = new Thickness(10, 3), FontSize = UiScale.Caption };
        _run.Click += async (_, _) => await RunReconcileNowAsync();
        reconRight.Children.Add(_txtReconcileMeta); reconRight.Children.Add(_run);
        var reconcile = UiFactory.BentoPane("本地账本与渠道快照", reconRight, _gridReconcile);

        var defList = new StackPanel();
        var defs = new (string Title, string Section)[]
        {
            ("止损与日亏红线", "risk"),
            ("合约杠杆与强平缓冲", "crypto-ops"),
            ("极端行情自动减仓", "strategy"),
            ("资产结构与生存评分", "risk"),
            ("模型与月度预算", "llm"),
            ("密钥金库与实盘准入", "security-vault"),
        };
        for (int i = 0; i < defs.Length; i++)
        {
            var sub = new TextBlock { Text = "等待同步", FontSize = UiScale.Caption, TextWrapping = TextWrapping.Wrap, Classes = { "muted" } };
            _defSub[i] = sub;
            var rowGrid = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
            var lp = new StackPanel { Spacing = UiScale.Fine };
            lp.Children.Add(new TextBlock { Text = defs[i].Title, FontSize = UiScale.Body });
            lp.Children.Add(sub);
            var arrow = UiFactory.MakeIcon("IconChevronRight", 13);
            Grid.SetColumn(lp, 0); Grid.SetColumn(arrow, 1);
            rowGrid.Children.Add(lp); rowGrid.Children.Add(arrow);
            var btn = new Button { Content = rowGrid, Classes = { "salt-row" } };
            string sec = defs[i].Section;
            btn.Click += (_, _) => _host.OpenSettingsSection(sec);
            defList.Children.Add(btn);
            if (i < defs.Length - 1)
            {
                var sep = new Border { Height = 1, Margin = new Thickness(14, 0) };
                sep.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));
                defList.Children.Add(sep);
            }
        }

        _gridExp.SetColumns(
            new("标的", 0, 1, kind: GridColKind.Symbol),
            new("账户", 128, align: GridColAlign.Center),
            new("仓位占比", 78, kind: GridColKind.Numeric),
            new("浮动盈亏", 112, kind: GridColKind.Pnl),
            new("集中度", 0, 1, GridColKind.Badge, GridColAlign.Center));
        _gridExp.RowDoubleClicked += obj =>
        {
            if (_host.PrivacyMasked || obj is not ExpRow r) return;
            if (r.Market == "prediction") { _host.Navigate("prediction"); return; }
            var feed = _host.Channel(r.Market);
            if (feed.Venue != (feed.IsEquity ? _host.ActiveTradfiVenue : _host.ActiveCryptoVenue)
                || (!feed.IsEquity && feed.Product != "perpetual"))
            {
                _host.Notify("请先选择该账户对应的行情渠道和产品", true);
                return;
            }
            _host.OpenTrade(r.Market, r.Sym);
        };
        var expBox = UiFactory.BentoPane("分账户持仓  ·  按各自净值计算占比", _gridExp);

        _vault = new VaultPane(_host);
        _vault.Updated += status =>
        {
            _revision++;
            _report.Security = status;
            RenderRisk();
        };

        var oHdr = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
        oHdr.Children.Add(new TextBlock { Text = "模拟盘观察期", FontSize = UiScale.Label, FontWeight = FontWeight.Medium, VerticalAlignment = VerticalAlignment.Center });
        var oBtns = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Unit };
        _obsStart = new Button { Content = "开始 14 天", Classes = { "primary" }, Padding = new Thickness(9, 3) };
        _obsStart.Click += async (_, _) => await ObsActionAsync("start");
        _obsStop = new Button { Content = "结束", Classes = { "ghost" }, Padding = new Thickness(9, 3) };
        _obsStop.Click += async (_, _) => await ObsActionAsync("stop");
        oBtns.Children.Add(_obsStart); oBtns.Children.Add(_obsStop);
        Grid.SetColumn(oBtns, 1); oHdr.Children.Add(oBtns);
        var oStack = new StackPanel { Spacing = UiScale.Gap };
        oStack.Children.Add(oHdr); oStack.Children.Add(_obsBar); oStack.Children.Add(_obsTxt);

        var rightCards = new StackPanel { Spacing = UiScale.Gap };
        rightCards.Children.Add(_vault);
        rightCards.Children.Add(new Border { Classes = { "card" }, Child = oStack });

        var rules = new Grid { ColumnDefinitions = new ColumnDefinitions("1.1*,1*"), ColumnSpacing = UiScale.Gap };
        var defBox = new Border { Classes = { "bento-pane" }, Padding = new Thickness(0, 4), Child = defList };
        rightCards.Children.Add(UiFactory.BentoPane("生存评分", _healthGauge));
        Grid.SetColumn(rightCards, 1);
        rules.Children.Add(defBox);
        rules.Children.Add(rightCards);

        var overview = new Grid { RowDefinitions = new RowDefinitions("Auto,*"), RowSpacing = UiScale.Unit };
        var positions = new Grid { ColumnDefinitions = new ColumnDefinitions("1.55*,1*"), ColumnSpacing = UiScale.Unit };
        Grid.SetColumn(vizGrid, 1);
        positions.Children.Add(expBox);
        positions.Children.Add(vizGrid);
        Grid.SetRow(positions, 1);
        overview.Children.Add(kpiGrid);
        overview.Children.Add(positions);
        BuildLedgers();
        var scenarios = new Grid { RowDefinitions = new RowDefinitions("*,Auto"), RowSpacing = UiScale.Unit };
        var attribution = new Border { Classes = { "bento-pane" }, Padding = new Thickness(12, 10), Child = _txtPnlExplain };
        Grid.SetRow(stressCorrGrid, 1);
        _model.Children.Add(instKpiGrid);
        _model.Children.Add(stressCorrGrid);
        Grid.SetRow(attribution, 1);
        scenarios.Children.Add(_ledgers);
        scenarios.Children.Add(_model);
        scenarios.Children.Add(attribution);

        var pages = new Dictionary<string, Control>
        {
            ["exposure"] = overview, ["scenarios"] = scenarios,
            ["reconcile"] = reconcile, ["rules"] = new ScrollViewer { Content = rules },
        };
        var body = new ContentControl
        {
            HorizontalContentAlignment = HorizontalAlignment.Stretch, VerticalContentAlignment = VerticalAlignment.Stretch,
            Content = overview,
        };
        _tabs = new WorkspaceTabs([("exposure", "持仓敞口"), ("scenarios", "账户与压力"),
            ("reconcile", "账本对账"), ("rules", "规则与金库")], "exposure", SwitchPage);
        void SwitchPage(string key)
        {
            if (body.Content == pages[key]) return;
            _tabs!.Select(key);
            body.Content = pages[key];
            MotionEngine.PlayTabCrossFade(body);
        }
        var root = new Grid
        {
            RowSpacing = UiScale.Gap,
            RowDefinitions = new RowDefinitions("Auto,*"),
        };
        hdr.Children.Add(_tabs);
        Grid.SetRow(body, 1);
        root.Children.Add(UiFactory.CommandBar(hdr));
        root.Children.Add(body);
        Content = root;
        _host.PrivacyMaskChanged += OnPrivacyChanged;
        _audit.IsEnabled = _run.IsEnabled = !_host.PrivacyMasked;
        UpdateObservation();
        _host.AccountChanged += OnAccountChanged;
    }

    public void ApplyTheme(bool isLight, bool isGlass = true)
    {
        _allocDonut.IsLightTheme = isLight;
        _riskBars.IsLightTheme = isLight;
        _healthGauge.IsLightTheme = isLight;
        _corrHeatmap.IsLightTheme = isLight;
    }

    private readonly Button _resume;
    private int _revision;
    private (JsonElement Overview, JsonElement Security, JsonElement Discipline, JsonElement Crypto,
             JsonElement Status, JsonElement Analytics, JsonElement Reconcile) _report;

    public async Task RefreshAsync(bool silent = false)
    {
        if (_disposed || _session != DesktopCacheService.SessionVersion) return;
        long session = DesktopCacheService.SessionVersion;
        var revision = ++_revision;
        var accounts = _host.Accounts;
        Task<ApiResult> Read(string path, int seconds = 20) => _host.Api.GetSwrAsync(path,
            TimeSpan.FromSeconds(seconds), !silent, suppressAuthEvent: true, timeoutSec: 20);
        var extra = Task.WhenAll(Read("/api/risk/portfolio-analytics", 30), Read("/api/reconcile/status", 30));
        var result = await Task.WhenAll(Read(accounts.RiskUrl), Read("/api/security/status", 30),
            Read("/api/survival/discipline", 30), Read(accounts.CryptoUrl), Read(accounts.StatusUrl()));
        if (_revision != revision || accounts != _host.Accounts || session != DesktopCacheService.SessionVersion) return;
        JsonElement Data(int index) => result[index].Ok ? result[index].Data : default;
        if (!extra.IsCompleted && (!silent || _report.Analytics.ValueKind == JsonValueKind.Undefined))
            ApplyRiskSnapshot(Data(0), Data(1), Data(2), Data(3), Data(4), default, default);
        var supplement = await extra;
        if (_disposed || _revision != revision || accounts != _host.Accounts || session != DesktopCacheService.SessionVersion) return;
        ApplyRiskSnapshot(Data(0), Data(1), Data(2), Data(3), Data(4),
            supplement[0].Ok ? supplement[0].Data : default, supplement[1].Ok ? supplement[1].Data : default);
    }

    private readonly StackPanel _assetRows = new() { Spacing = UiScale.Inset };

    private static JsonElement WithRadar(JsonElement status, JsonElement radar)
    {
        var fields = status.ValueKind == JsonValueKind.Object
            ? status.EnumerateObject().ToDictionary(x => x.Name, x => x.Value) : new Dictionary<string, JsonElement>();
        fields["risk_radar"] = radar;
        return JsonSerializer.SerializeToElement(fields);
    }

    private void ApplyRiskSnapshot(JsonElement overview, JsonElement security, JsonElement discipline, JsonElement crypto,
        JsonElement status, JsonElement analytics, JsonElement reconcile)
    {
        var accounts = _host.Accounts;
        var radar = _host.ReadStock(status);
        var verified = accounts.MatchesStatus(status) ? status : default;
        if (radar.ValueKind == JsonValueKind.Object && accounts.StatusIssue(status) == "无匹配账本")
            verified = WithRadar(default, radar);
        _report = (accounts.MatchesRisk(overview) ? overview : default, security, discipline,
            accounts.MatchesCrypto(crypto) ? crypto : default, verified,
            analytics, reconcile);
        RenderRisk();
    }

    private string Amount(double? value) => value.HasValue ? _host.MaskAmount(JsonExt.FmtUsd(value)) : "--";

    private static string Number(double? value, string format = "0.#", string unit = "") =>
        value.HasValue ? value.Value.ToString(format) + unit : "--";

    private void RenderRisk()
    {
        var (risk, security, discipline, crypto, status, analytics, reconcile) = _report;
        var overall = risk.GetObj("overall");
        var meters = risk.GetObj("meters");
        var layers = risk.GetObj("layers");
        bool stopped = overall.GetBool("kill_switch") || status.GetBool("kill_switch") || layers.GetObj("l1_gate").GetBool("kill_switch");
        double? score = overall.GetDouble("score");
        _resume.IsEnabled = stopped;
        _hdrTitle.Text = stopped ? "紧急停止已激活" : overall.GetStr("level") switch
        {
            "critical" => "存在高风险项",
            "warn" => "风险提醒",
            "ok" => "组合风险概览",
            _ => "风控状态待确认",
        };
        _hdrTitle.Foreground = UiFactory.ResBrush(stopped || overall.GetStr("level") == "critical" ? "LossBrush"
            : overall.GetStr("level") == "warn" ? "WarnBrush" : "TextPrimaryBrush", "#8798AC");
        _hdrSub.Text = stopped ? "请核实停机原因和当前委托，再决定是否解除急停"
            : overall.GetStrOr("venue_label", "尚未收到完整的风险报告");
        _kScore.Text = Number(score, "0", " / 100");
        _kScore.Foreground = UiFactory.ResBrush(stopped || score < 60 ? "LossBrush" : "TextPrimaryBrush", "#8798AC");
        if (_host.PrivacyMasked)
        {
            status = crypto = analytics = meters = default;
            _kScore.Text = "--";
        }
        if (!MarketChannel.Confirmed(analytics, "ok") || analytics.GetStr("source") != "actual_ledger_only")
            analytics = default;
        var accounts = ShowAccounts(analytics, out bool complete);
        _kDd.Text = Number(meters.GetObj("daily_drawdown").GetDouble("current_pct"), "0.00", "%");
        var concentration = meters.GetObj("concentration");
        var rows = _host.PrivacyMasked ? [] : ExposureRows(risk, status, crypto,
            concentration.GetDouble("limit_pct"), analytics, accounts);
        var maxWeight = rows.Max(r => r.RawWeight) ?? concentration.GetDouble("max_weight_pct");
        _kConc.Text = Number(maxWeight, "0.0", "%");
        _gridExp.SetRows(rows, r => [r.Sym, r.Source, r.Weight, r.Pnl, r.RiskLevel],
            r => (0, r.PnlVal > 0 ? 1 : r.PnlVal < 0 ? -1 : 0));
        var sources = rows.Select(row => row.Source).Distinct().ToArray();
        if (!stopped && sources.Length > 0)
        {
            string names = string.Join(LocaleService.IsDefaultChinese ? "、" : ", ", sources.Take(2).Select(LocaleService.Tr));
            _hdrSub.Text = sources.Length > 2
                ? string.Format(LocaleService.Tr("持仓来自 {0} 等 {1} 个账户"), names, sources.Length)
                : $"{LocaleService.Tr("持仓来自")} {names}";
        }
        _gridExp.EmptyText = _host.PrivacyMasked ? "持仓已隐匿" : "暂无可核实的持仓，请查看账户与压力";
        RenderAllocation(status, accounts, crypto);
        RenderDiscipline(layers, discipline, security);
        RenderAnalytics(analytics, rows, complete);
        RenderReconcile(reconcile);
    }

    internal readonly record struct LedgerKey(string Market, string Venue, string Mode, string Source)
    {
        public string Name => Market == "prediction" ? "预测" : MarketChannel.VenueName(Venue);
        public string Kind => Mode == "live" ? "实盘" : "模拟";
        public string Label => $"{Name} {Kind}";
        public static LedgerKey From(JsonElement row) => new(row.GetStr("market"),
            MarketChannel.Normalize(row.GetStr("venue")), row.GetStr("mode"), row.GetStr("source"));

        public bool Matches(AccountScope scope) => (Market, Mode, Source) switch
        {
            ("tradfi", "paper", "tradfi_paper") => Venue == scope.Stock,
            ("tradfi", "live", _) => Venue == scope.Stock && Source == $"{Venue}_live",
            ("crypto", "paper" or "live", "alpha_x") => Venue == scope.Crypto,
            ("prediction", "paper", "polymarket_paper") => Venue == "polymarket",
            _ => false,
        };
    }

    private readonly SkiaMarketGrid _gridAccounts = new() { EmptyText = "暂无已核实的账户" };
    private readonly SkiaMarketGrid _gridMoves = new() { EmptyText = "缺少可试算的净敞口" };
    private readonly Grid _ledgers = new() { RowDefinitions = new("*,*"), RowSpacing = UiScale.Unit };
    private readonly Grid _model = new() { RowDefinitions = new("Auto,*"), RowSpacing = UiScale.Unit, IsVisible = false };

    private void BuildLedgers()
    {
        _gridAccounts.SetColumns(
            new("账户", 0, 1), new("模式", 76, kind: GridColKind.Badge, align: GridColAlign.Center),
            new("净值", 0, 1.15f, GridColKind.Numeric), new("现金", 0, 1.15f, GridColKind.Numeric),
            new("总敞口", 0, 1.15f, GridColKind.Numeric), new("净敞口", 0, 1.15f, GridColKind.Numeric),
            new("净敞口 / 净值", 120, kind: GridColKind.Numeric));
        _gridMoves.SetColumns(
            new("账户", 0, 1.25f), new("−5%", 0, 1, GridColKind.Pnl), new("−3%", 0, 1, GridColKind.Pnl),
            new("−1%", 0, 1, GridColKind.Pnl), new("+1%", 0, 1, GridColKind.Pnl),
            new("+3%", 0, 1, GridColKind.Pnl), new("+5%", 0, 1, GridColKind.Pnl));
        _ledgers.Children.Add(UiFactory.BentoPane("分账户净值与敞口  ·  美元", _gridAccounts));
        var moves = UiFactory.BentoPane("价格同步变动时的估算损益  ·  美元", _gridMoves);
        Grid.SetRow(moves, 1);
        _ledgers.Children.Add(moves);
    }

    private Dictionary<LedgerKey, JsonElement> ShowAccounts(JsonElement data, out bool complete)
    {
        var all = data.GetArr("accounts").ToList();
        var accounts = all.GroupBy(LedgerKey.From)
            .Where(group => group.Key.Matches(_host.Accounts) && group.Count() == 1)
            .ToDictionary(group => group.Key, group => group.Single());
        complete = accounts.Count == all.Count && accounts.Keys.Select(k => k.Mode).Distinct().Count() == 1
            && accounts.Values.All(row => row.GetDouble("nav_usd") > 0 && row.GetDouble("gross_usd") >= 0
                && row.GetDouble("net_usd").HasValue)
            && data.GetArr("euler_risk_contributions").All(p => accounts.ContainsKey(LedgerKey.From(p)));
        _gridAccounts.SetRows(accounts, entry =>
        {
            var row = entry.Value;
            double? nav = row.GetDouble("nav_usd"), net = row.GetDouble("net_usd");
            return [entry.Key.Name, entry.Key.Kind, Amount(nav), Amount(row.GetDouble("cash_usd")),
                    Amount(row.GetDouble("gross_usd")), Amount(net),
                    Number(nav > 0 ? net / nav * 100 : null, "+0.0;-0.0;0.0", "%")];
        });
        _gridMoves.SetRows(accounts.Where(e => e.Key.Market != "prediction" && e.Value.GetDouble("net_usd").HasValue), entry =>
        {
            double? net = entry.Value.GetDouble("net_usd");
            string Move(int pct) => Amount(net * (pct / 100.0));
            return [entry.Key.Label, Move(-5), Move(-3), Move(-1), Move(1), Move(3), Move(5)];
        });
        return accounts;
    }

    private List<ExpRow> ExposureRows(JsonElement risk, JsonElement status, JsonElement crypto, double? limit,
        JsonElement analytics, Dictionary<LedgerKey, JsonElement> accounts)
    {
        var rows = new List<ExpRow>();
        var seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        void Add(string sym, LedgerKey key, double? weight, double? profit, bool ratio = false)
        {
            if (sym.Length == 0 || !seen.Add($"{key.Market}:{key.Label}:{sym}")) return;
            string level = !weight.HasValue || !(limit > 0) || key.Market != "tradfi" ? "--" :
                weight > limit ? "超限" : weight >= limit * .75 ? "偏重" : "限额内";
            var pnl = ratio ? Number(profit, "+0.00;-0.00;0.00", "%") : Amount(profit);
            rows.Add(new(sym.ToUpperInvariant(), key.Market, key.Label, Number(weight, "0.0", "%"), pnl, level, profit, weight));
        }
        foreach (var position in analytics.GetArr("euler_risk_contributions"))
        {
            var key = LedgerKey.From(position);
            if (!accounts.TryGetValue(key, out var account)) continue;
            var pct = account.GetDouble("nav_usd") > 0 ? position.GetDouble("weight_pct") : null;
            Add(position.GetStr("symbol"), key, pct, position.GetDouble("unrealized_pnl_usd"));
        }
        void Ledger(JsonElement ledger, LedgerKey key)
        {
            if (accounts.ContainsKey(key) && rows.Any(row => row.Source == key.Label)) return;
            if (!ledger.TryProp("positions", out var positions) ||
                positions.ValueKind is not (JsonValueKind.Object or JsonValueKind.Array)) return;
            double? nav = ledger.GetDouble("equity_usd", "equity");
            var holdings = positions.ValueKind == JsonValueKind.Object
                ? positions.EnumerateObject().Select(item => (item.Name, item.Value))
                : positions.EnumerateArray().Select(item => (item.GetStr("symbol"), item));
            foreach (var (symbol, p) in holdings)
            {
                if (MarketChannel.Normalize(p.GetStrOr("venue", key.Venue)) != key.Venue) continue;
                var qty = p.GetDouble("quantity", "qty");
                var value = p.GetDouble("notional_usd", "market_value_usd", "market_value") ?? qty * p.GetDouble("mark_price", "last_price");
                if (qty is null or 0 && value is null or 0) continue;
                double? weight = p.GetDouble("weight_pct") ?? (value.HasValue && nav > 0 ? Math.Abs(value.Value) * 100 / nav : null);
                Add(p.GetStrOr("symbol", symbol), key, weight, p.GetDouble("open_pnl_usd", "unrealized_pnl_usd", "unrealized_pnl"));
            }
        }
        var scope = _host.Accounts;
        var paper = new LedgerKey("tradfi", scope.Stock, "paper", "tradfi_paper");
        var real = new LedgerKey("tradfi", scope.Stock, "live", $"{scope.Stock}_live");
        bool simulated = AccountScope.StockMode(status) == "paper";
        if (simulated)
        {
            var snapshot = status.GetObj("status");
            Ledger(snapshot.GetObj("positions").ValueKind == JsonValueKind.Object ? snapshot : status.GetObj("paper_ledger"), paper);
        }
        if (!rows.Any(row => row.Source == real.Label))
        {
            foreach (var p in scope.StockRadar(status).GetArr("positions"))
                Add(p.GetStr("symbol"), real, p.GetDouble("weight_pct"), p.GetDouble("open_pnl_usd"));
        }
        foreach (var item in risk.GetArr("exposures"))
        {
            string sym = item.GetStr("symbol"), source = item.GetStr("source");
            if (!accounts.ContainsKey(real) && source is "live_readonly" or "paper+live")
                Add(sym, real, source == "paper+live" ? item.GetDouble("live_weight_pct") : item.GetDouble("weight_pct"),
                    source == "paper+live" ? null : item.GetDouble("unrealized_pnl_pct"), true);
            if (source == "paper" && simulated && !accounts.ContainsKey(paper))
                Add(sym, paper, item.GetDouble("weight_pct"), item.GetDouble("unrealized_pnl_pct"), true);
        }
        var alpha = crypto.GetObj("alpha_x");
        string mode = alpha.GetStrOr("execution_mode", alpha.GetStr("mode"));
        if (mode is "paper" or "live" && mode == alpha.GetStrOr("mode", mode)
            && MarketChannel.Normalize(alpha.GetStr("venue")) == scope.Crypto)
            Ledger(alpha, new LedgerKey("crypto", scope.Crypto, mode, "alpha_x"));
        return rows.OrderByDescending(r => r.RawWeight).ToList();
    }

    private void RenderAllocation(JsonElement status, Dictionary<LedgerKey, JsonElement> accounts, JsonElement crypto)
    {
        var mode = AccountScope.StockMode(status);
        var account = mode switch
        {
            "live" => status.GetObj("live_ledger"),
            "paper" when status.GetObj("status").GetDouble("equity").HasValue => status.GetObj("status"),
            "paper" => status.GetObj("paper_ledger"),
            _ => default,
        };
        var nav = account.GetDouble("equity");
        var cash = account.GetDouble("cash");
        string label = _host.Accounts.StockName + (mode == "live" ? " 实盘" : " 模拟");
        if (!nav.HasValue && _host.Accounts.StockRadar(status).ValueKind == JsonValueKind.Object)
        {
            var broker = status.GetObj("risk_radar").GetObj("account");
            nav = broker.GetDouble("liquidation_value_usd");
            cash = broker.GetDouble("cash_balance_usd");
            mode = "live";
            label = _host.Accounts.StockName + " 只读";
        }
        _assetRows.Children.Clear();
        void Asset(string venue, string text, double? equity)
        {
            var line = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*,Auto"), ColumnSpacing = UiScale.Gap };
            var name = new TextBlock { Text = text, VerticalAlignment = VerticalAlignment.Center,
                TextWrapping = TextWrapping.Wrap, FontSize = UiScale.Caption };
            var amount = new TextBlock { Text = equity.HasValue ? Amount(equity) : "待同步",
                VerticalAlignment = VerticalAlignment.Center, FontWeight = FontWeight.SemiBold, FontSize = UiScale.Body };
            Grid.SetColumn(name, 1);
            Grid.SetColumn(amount, 2);
            line.Children.Add(VenueBrandLogos.CreateBadge(VenueBrandLogos.FindById(venue), UiScale.DenseRow));
            line.Children.Add(name);
            line.Children.Add(amount);
            _assetRows.Children.Add(line);
        }
        if (!_host.PrivacyMasked)
        {
            if (nav.HasValue || !accounts.Keys.Any(k => k.Market == "tradfi"))
                Asset(_host.Accounts.Stock, nav.HasValue ? label : _host.Accounts.StockName + " 美股", nav);
            foreach (var pair in accounts.OrderByDescending(p => p.Key.Market == "tradfi"))
            {
                if (pair.Key.Market == "tradfi" && nav.HasValue && pair.Key.Mode == mode) continue;
                Asset(pair.Key.Venue, pair.Key.Label, pair.Value.GetDouble("nav_usd"));
            }
        }
        else _assetRows.Children.Add(new TextBlock { Text = "资产已隐匿" });
        if (!nav.HasValue && accounts.Count == 1)
        {
            var pair = accounts.Single();
            nav = pair.Value.GetDouble("nav_usd");
            cash = pair.Value.GetDouble("cash_usd");
            label = pair.Key.Label;
        }
        var slices = new List<DonutSlice>();
        if (nav > 0 && cash >= 0 && cash <= nav)
        {
            double ratio = cash.Value * 100 / nav.Value;
            if (ratio > 0) slices.Add(new("现金", ratio, $"{ratio:0.0}%", Color.Parse("#19B99D")));
            if (ratio < 100) slices.Add(new("其余净值", 100 - ratio, $"{100 - ratio:0.0}%", Color.Parse("#548FF8")));
        }
        _allocDonut.IsVisible = slices.Count > 0;
        _allocDonut.SetData(slices, Amount(nav), label);
        ToolTip.SetTip(_allocDonut, slices.Count == 0 ? null : $"{label}  ·  现金 {Amount(cash)}  /  净值 {Amount(nav)}");
        var alpha = crypto.GetObj("alpha_x");
        var kind = alpha.GetStrOr("execution_mode", alpha.GetStr("mode"));
        if (kind is "paper" or "live" && alpha.GetStrOr("mode", kind) == kind &&
            MarketChannel.Normalize(alpha.GetStr("venue")) == _host.Accounts.Crypto &&
            alpha.GetDouble("equity_usd") is double equity && !accounts.Keys.Any(k => k.Market == "crypto"))
            Asset(_host.Accounts.Crypto, $"{_host.Accounts.CryptoName} {(kind == "live" ? "实盘" : "模拟")}", equity);
    }

    private void RenderDiscipline(JsonElement layers, JsonElement discipline, JsonElement security)
    {
        var gate = layers.GetObj("l1_gate");
        var futures = layers.GetObj("l2_futures");
        var regime = layers.GetObj("l3_regime");
        var model = layers.GetObj("l5_llm");
        var score = discipline.GetDouble("room_for_error_score");
        var core = discipline.GetObj("barbell").GetDouble("core_share_pct") ?? discipline.GetDouble("survival_floor_pct");
        _defSub[0].Text = $"止损 {Number(gate.GetDouble("stop_loss_pct"), "0.0", "%")}  ·  日亏限额 {Number(gate.GetDouble("daily_loss_limit_pct"), "0.0", "%")}  ·  最多 {Number(gate.GetDouble("max_positions"))} 仓";
        _defSub[1].Text = $"当前 {Number(futures.GetDouble("current_leverage"), "0.#", "×")}  ·  强平缓冲 {Number(futures.GetDouble("min_liq_stop_buffer_ratio"), "0.0", "×")}";
        _defSub[2].Text = $"仓位系数 {Number(regime.GetDouble("size_multiplier"), "0.00", "×")}  ·  策略 {regime.GetStrOr("strategy_mode", "--")}";
        _defSub[3].Text = $"生存评分 {Number(score)}  ·  底仓比例 {Number(core, "0.0", "%")}";
        _defSub[4].Text = $"{model.GetStrOr("provider", "--")} / {model.GetStrOr("model", "--")}  ·  已用 {Amount(model.GetDouble("spent_usd"))} / {Amount(model.GetDouble("cap_usd"))}";

        _vault.Apply(security);
        _kVault.Text = _vault.State;
        _defSub[5].Text = _vault.Description;
        UpdateObservation();

        var obs = discipline.GetObj("observation_window");
        var elapsed = obs.GetDouble("elapsed_days");
        var target = obs.GetDouble("target_days");
        var pct = obs.GetDouble("progress_pct") ?? (target > 0 ? elapsed * 100 / target : null);
        _obsBar.IsVisible = pct.HasValue;
        _obsBar.Value = Math.Clamp(pct ?? 0, 0, 100);
        _obsTxt.Text = Observing(discipline) switch
        {
            true => $"进行中  ·  {Number(elapsed, "0.0")} / {Number(target)} 天",
            false when obs.GetStr("started_utc").Length > 0 => "观察期已结束",
            false => "尚未开始观察",
            null => "暂无观察期记录",
        };
        if (!_host.PrivacyMasked && discipline.GetObj("friction_audit").GetDouble("total_trades") is double count)
            _obsTxt.Text += $"  ·  成交 {count:0} 笔";

        var slices = new List<DonutSlice>();
        if (score is >= 0 and <= 100)
        {
            slices.Add(new("当前评分", score.Value, $"{score:0}", Color.Parse(score >= 75 ? "#19B99D" : score >= 50 ? "#DC9B36" : "#ED5265")));
            slices.Add(new("距满分", 100 - score.Value, $"{100 - score:0}", Color.Parse("#697A8F")));
        }
        _healthGauge.SetData(slices, Number(score, "0"), "生存评分");
    }

    private void RenderAnalytics(JsonElement data, List<ExpRow> rows, bool complete)
    {
        var metrics = data.GetObj("risk_metrics");
        var exposure = complete ? data.GetObj("exposure") : default;
        var pnl = complete ? data.GetObj("pnl_explain") : default;
        bool ready = complete && MarketChannel.Confirmed(data, "risk_model_available")
            && MarketChannel.Confirmed(metrics, "available");
        _model.IsVisible = ready;
        _ledgers.IsVisible = !ready;
        string Loss(string key)
        {
            double? amount = metrics.GetDouble($"{key}_95_1d_usd");
            double? ratio = metrics.GetDouble($"{key}_95_1d_pct");
            return ready && amount.HasValue && ratio.HasValue ? _host.MaskAmount($"{JsonExt.FmtUsd(amount)} ({ratio:0.00}%)") : "--";
        }
        _kVar95.Text = Loss("var");
        _kCvar95.Text = Loss("cvar");
        _kGrossNet.Text = exposure.GetDouble("gross_leverage") is double gross && exposure.GetDouble("net_leverage") is double net
            ? $"{gross:F2}× / {net:+0.00;-0.00;0.00}×" : "--";
        _kPortBeta.Text = exposure.GetDouble("portfolio_beta") is double beta && exposure.GetDouble("diversification_ratio") is double dr
            ? $"{beta:F2} / {dr:F2}×" : "--";
        _txtPnlExplain.Text = _host.PrivacyMasked ? "账户信息已隐匿"
            : !ready ? "试算按各账户净敞口乘以假设涨跌幅，未计入非线性、费用及强平。预测市场不参与，缺少数据以横线表示。"
            : pnl.ValueKind == JsonValueKind.Object
            ? $"损益归因   价格 {Amount(pnl.GetDouble("price_delta_usd"))}  ·  持有收益 {Amount(pnl.GetDouble("funding_carry_usd"))}  ·  手续费 {Amount(pnl.GetDouble("fees_usd"))}  ·  滑点 {Amount(pnl.GetDouble("est_slippage_usd"))}  ·  净额 {Amount(pnl.GetDouble("net_total_usd"))}"
            : "尚未收到组合损益归因";
        var contributions = data.GetArr("euler_risk_contributions")
            .Where(item => ready && item.GetDouble("weight_pct").HasValue && item.GetDouble("risk_contribution_pct").HasValue).ToList();
        _riskBars.SecondaryLegend = contributions.Count == 0 ? "" : "风险贡献";
        if (contributions.Count > 0)
        {
            _riskBars.PrimaryLegend = "仓位占比";
            _riskBars.SetItems(contributions.Take(6).Select(item =>
            {
                double weight = item.GetNum("weight_pct");
                double share = item.GetNum("risk_contribution_pct");
                return new MetricBarItem(item.GetStr("symbol"), weight, $"{weight:0.0}% / {share:0.0}%", share);
            }));
        }
        else
        {
            var exposureBySymbol = rows.Where(r => r.RawWeight.HasValue).GroupBy(r => r.Sym)
                .Select(group => group.First()).Take(6);
            _riskBars.PrimaryLegend = "各标的最大单账户占比";
            _riskBars.SetItems(exposureBySymbol.Select(r => new MetricBarItem(r.Sym, r.RawWeight!.Value,
                $"{r.Source}   {r.Weight}")));
        }

        _corrHeatmap.SetCorrelation(ready && MarketChannel.Confirmed(data, "cov_available")
            ? data.GetObj("correlation_matrix") : default);
        var stress = data.GetArr("stress_tests").Where(s => ready && s.GetDouble("impact_pct").HasValue).Select(s =>
        {
            double pct = s.GetNum("impact_pct");
            return new StressRow(s.GetStr("name"), Amount(s.GetDouble("impact_usd")),
                $"{pct:+0.00;-0.00;0.00}%", s.GetStrOr("severity", "--"), pct);
        }).ToList();
        _gridStress.SetRows(stress, row => [row.Scenario, row.ImpactUsd, row.ImpactPct, row.Severity],
            row => (0, Math.Sign(row.RawPct)));
    }

    private void RenderReconcile(JsonElement data)
    {
        var rows = new List<ReconRow>();
        if (!_host.PrivacyMasked && MarketChannel.Confirmed(data, "ok"))
        foreach (var row in data.GetArr("rows"))
        {
            string domain = row.GetStr("domain");
            bool paper = domain == "US Equities (Paper)";
            var venue = MarketChannel.Normalize(row.GetStr("account_venue"));
            var status = row.GetStr("status");
            if (row.GetStr("mode") is { Length: > 0 } mode && (domain switch
            {
                "US Equities (Live)" => mode != "live", "Crypto Perps" => mode is not ("live" or "paper"),
                _ => mode != "paper",
            })) continue;
            if (domain == "US Equities (Live)" && status != "UNAVAILABLE"
                && (venue.Length == 0 || row.GetStr("mode") != "live")) continue;
            if (venue.Length > 0 && venue != (domain switch
            {
                "Crypto Perps" => _host.ActiveCryptoVenue, "Prediction Markets" => "polymarket_paper",
                _ => _host.ActiveTradfiVenue,
            })) continue;
            var local = row.GetDouble("local_nav_usd");
            var remote = row.GetDouble("venue_nav_usd");
            var left = row.GetDouble("local_positions");
            var right = row.GetDouble("venue_positions");
            bool hasLocal = local.HasValue || left > 0, hasRemote = remote.HasValue || right > 0;
            bool drift = status == "DRIFT";
            string state = status switch
            {
                "DRIFT" => "有差异",
                "UNAVAILABLE" => "不可用",
                "MATCHED" when paper && venue.Length > 0 && row.GetStr("mode") == "paper"
                    && local > 0 && remote > 0 && left >= 0 && left == right => "一致",
                "UNVERIFIED" when hasLocal != hasRemote => "单边快照",
                _ => "待核实",
            };
            string market = domain switch
            {
                "US Equities (Paper)" => "美股模拟", "US Equities (Live)" => "美股实盘",
                "Crypto Perps" => "加密永续", "Prediction Markets" => "预测模拟", _ => "",
            };
            if (market.Length == 0) continue;
            string source = domain switch
            {
                "US Equities (Live)" => venue.Length > 0 ? MarketChannel.VenueName(venue) : "--",
                "Prediction Markets" => "本地账本",
                _ when venue.Length > 0 => MarketChannel.VenueName(venue) + (row.GetStr("mode") switch
                    { "live" => " 实盘", "paper" => " 模拟", _ => "" }),
                _ => paper ? "本地引擎" : "本地账本",
            };
            string note = state switch
            {
                "有差异" => row.GetStrOr("note", "两份记录有差异"),
                "一致" => "净值、现金与持仓一致，不含挂单",
                "单边快照" => hasLocal ? "缺渠道快照" : "缺本地账本",
                "不可用" => "无有效快照",
                _ => "比对依据不完整",
            };
            if (state == "不可用") local = remote = left = right = null;
            rows.Add(new(market, source, Amount(local), Amount(remote),
                paper && local != 0 && local.HasValue && remote.HasValue ? Number(row.GetDouble("drift_bps"), "0.00") : "--",
                $"{Number(left)} / {Number(right)}", state, note, drift));
        }
        int drifts = rows.Count(row => row.IsDrift);
        int matched = rows.Count(row => row.Status == "一致");
        _txtReconcileMeta.Text = _host.PrivacyMasked ? "已隐匿" : rows.Count == 0 ? "暂无可核对的记录"
            : $"一致 {matched}  ·  差异 {drifts}  ·  待核 {rows.Count - matched - drifts}";
        _gridReconcile.SetRows(rows, r => [r.Domain, r.Venue, r.LocalNav, r.VenueNav, r.DriftBps, r.PosCmp, r.Status, r.Note],
            r => (0, r.IsDrift ? -1 : r.Status == "一致" ? 1 : 0));
        if (drifts > 0)
            NotificationCenterService.Push("账本对账提醒", $"有 {drifts} 项差异需要核实", "risk", "error",
                dedupKey: $"recon:drift:{drifts}", dedupSeconds: 60);
    }

    private bool Accept(int generation) => !_disposed && !_host.PrivacyMasked && generation == _actionVersion
        && _session == DesktopCacheService.SessionVersion;

    private async Task RunReconcileNowAsync()
    {
        int generation = _actionVersion;
        if (!_run.IsEnabled || !Accept(generation)) return;
        _run.IsEnabled = false;
        try
        {
            var result = await _host.Api.PostAsync("/api/reconcile/run", new { });
            if (!Accept(generation)) return;
            _revision++;
            bool accepted = result.Ok && MarketChannel.Confirmed(result.Data, "ok");
            _report.Reconcile = accepted ? result.Data : default;
            RenderReconcile(_report.Reconcile);
            _host.Notify(accepted ? _txtReconcileMeta.Text! : "对账未完成，请刷新核对", !accepted);
        }
        finally { _run.IsEnabled = !_host.PrivacyMasked; }
    }

    private async Task VerifyAuditAsync()
    {
        int generation = _actionVersion;
        if (!_audit.IsEnabled || !Accept(generation)) return;
        _audit.IsEnabled = false;
        try
        {
            var result = await _host.Api.PostAsync("/api/security/audit-verify");
            if (!Accept(generation)) return;
            var (message, verified) = VaultPane.Audit(result);
            _host.Notify(message, !verified);
        }
        finally { _audit.IsEnabled = !_host.PrivacyMasked; }
    }

    private static bool? Observing(JsonElement data) =>
        data.GetObj("observation_window").TryProp("active", out var active)
        && active.ValueKind is JsonValueKind.True or JsonValueKind.False ? active.GetBoolean() : null;

    private void UpdateObservation()
    {
        bool? active = Observing(_report.Discipline);
        _obsStart.IsEnabled = !_observing && !_host.PrivacyMasked && active == false;
        _obsStop.IsEnabled = !_observing && !_host.PrivacyMasked && active == true;
    }

    private async Task ObsActionAsync(string action)
    {
        bool start = action == "start";
        int generation = _actionVersion;
        if (action is not ("start" or "stop") || _observing || !Accept(generation) ||
            Observing(_report.Discipline) != !start) return;
        string began = _report.Discipline.GetObj("observation_window").GetStr("started_utc");
        _observing = true;
        UpdateObservation();
        try
        {
            if (!start && !await PrismDialog.ShowConfirmAsync("结束本次模拟观察",
                "将清除本次观察的起始日期和备注。下次启动将重新计时。", confirmText: "结束观察")) return;
            if (!Accept(generation)) return;
            var latest = await _host.Api.GetAsync("/api/survival/discipline");
            if (!Accept(generation)) return;
            if (!latest.Ok || Observing(latest.Data) != !start ||
                latest.Data.GetObj("observation_window").GetStr("started_utc") != began)
            {
                _host.Notify("观察期状态已变化或未能核实，请重新确认", true);
                await RefreshAsync();
                return;
            }
            var res = await _host.Api.PostAsync("/api/survival/observation", new { action, days = 14 });
            if (!Accept(generation)) return;
            var receipt = res.Data.GetObj("survival_discipline");
            bool ok = res.Ok && MarketChannel.Confirmed(res.Data, "ok") && Observing(receipt) == start;
            await RefreshAsync();
            if (!Accept(generation)) return;
            ok &= Observing(_report.Discipline) == start;
            _host.Notify(ok ? start ? "已开始 14 天模拟观察" : "已结束本次模拟观察" : "未能确认观察期变更，请核实当前状态", !ok);
        }
        finally { _observing = false; UpdateObservation(); }
    }

    private void OnPrivacyChanged(bool masked)
    {
        _actionVersion++;
        _vault.ResetInput();
        _run.IsEnabled = _audit.IsEnabled = !masked;
        RenderRisk();
    }

    private void OnAccountChanged()
    {
        _revision++;
        _actionVersion++;
        _vault.ResetInput();
        _report = default;
        RenderRisk();
    }

    public void Dispose()
    {
        _disposed = true;
        _revision++;
        _report = default;
        _vault.Dispose();
        _host.PrivacyMaskChanged -= OnPrivacyChanged;
        _host.AccountChanged -= OnAccountChanged;
    }
}
