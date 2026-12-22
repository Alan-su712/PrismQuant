using System.Text.Json;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Layout;
using Avalonia.Media;
using PrismQuantDesktop.Controls;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Views;

/// <summary>
/// Win11 安全中心风格风控与金库（100% 对齐 /api/risk/overview · /api/security/status · /api/survival/discipline · /api/crypto/omni · /api/status）。
/// </summary>
public sealed class RiskVaultView : UserControl, IWorkstationView
{
    private readonly WorkstationHost _host;
    private readonly TextBlock _hdrTitle = new() { Text = "系统安全 · 所有交易红线正常", FontSize = 18, FontWeight = FontWeight.SemiBold };
    private readonly TextBlock _hdrSub = new() { Text = "六道硬风控防线正常护航", FontSize = 12, Classes = { "muted" } };
    private readonly TextBlock _kScore = new() { Text = "--", FontSize = 22, FontWeight = FontWeight.Bold, Classes = { "mono" } };
    private readonly TextBlock _kConc = new() { Text = "--", FontSize = 22, FontWeight = FontWeight.Bold, Classes = { "mono" } };
    private readonly TextBlock _kDd = new() { Text = "--", FontSize = 22, FontWeight = FontWeight.Bold, Classes = { "mono" } };
    private readonly TextBlock _kVault = new() { Text = "--", FontSize = 22, FontWeight = FontWeight.Bold };

    private readonly TextBlock[] _defSub = new TextBlock[6];
    private readonly SkiaDonutGauge _allocDonut = new() { Height = 195 };
    private readonly SkiaMetricBars _riskBars = new() { Height = 195, PrimaryLegend = "仓位权重%", SecondaryLegend = "欧拉风险贡献%", EmptyText = "当前空仓 · 零集中度风险" };
    private readonly SkiaDonutGauge _healthGauge = new() { Height = 195, ShowLegend = true };

    // 机构级真数学组合风控（VaR/CVaR · 敞口 · 相关性热图 · 压力测试 · PnL Explain · 实时对账中心）
    private readonly TextBlock _kVar95 = new() { Text = "--", FontSize = 18, FontWeight = FontWeight.Bold, Classes = { "mono" } };
    private readonly TextBlock _kCvar95 = new() { Text = "--", FontSize = 18, FontWeight = FontWeight.Bold, Classes = { "mono" } };
    private readonly TextBlock _kGrossNet = new() { Text = "--", FontSize = 16, FontWeight = FontWeight.Bold, Classes = { "mono" } };
    private readonly TextBlock _kPortBeta = new() { Text = "--", FontSize = 18, FontWeight = FontWeight.Bold, Classes = { "mono" } };
    private readonly TextBlock _txtPnlExplain = new() { Text = "PnL 归因同步中…", FontSize = 11.5, Classes = { "muted", "mono" }, TextWrapping = TextWrapping.Wrap };
    private readonly SkiaMatrixHeatmap _corrHeatmap = new() { CorrelationMode = true, Height = 215, EmptyText = "持仓 ≥2 项时生成跨市场相关性矩阵" };
    private readonly SkiaMarketGrid _gridStress = new() { HeaderHeight = 25, RowHeight = 26, Height = 215, EmptyText = "加载 5 大极端情景压力测试…" };
    private readonly SkiaMarketGrid _gridReconcile = new() { HeaderHeight = 25, RowHeight = 27, Height = 175, EmptyText = "点击「立即对账」比对本地账本与交易所真实状态" };
    private readonly TextBlock _txtReconcileMeta = new() { Text = "对账状态：待同步", FontSize = 11, Classes = { "caption", "mono" }, VerticalAlignment = VerticalAlignment.Center };

    private readonly SkiaMarketGrid _gridExp = new() { EmptyText = "当前全市场空仓，暂无持仓敞口" };
    private readonly TextBlock _vaultStatusTxt = new() { Text = "检测金库状态…", FontSize = 12, Classes = { "muted" }, TextWrapping = TextWrapping.Wrap };
    private readonly TextBox _vaultPassBox;
    private readonly TextBox _vaultTotpBox;
    private readonly TextBlock _obsTxt = new() { Text = "加载 14 天模拟盘观察期…", FontSize = 12, Classes = { "muted" }, TextWrapping = TextWrapping.Wrap };
    private readonly ProgressBar _obsBar = new() { Minimum = 0, Maximum = 100, Height = 6 };

    private sealed record ExpRow(string Sym, string Market, string Source, string Weight, string Pnl, string RiskLevel, double PnlVal, double RawWeight);
    private sealed record StressRow(string Scenario, string ImpactUsd, string ImpactPct, string Severity, double RawPct);
    private sealed record ReconRow(string Domain, string Venue, string LocalNav, string VenueNav, string DriftBps, string PosCmp, string Status, string Note, bool IsDrift);

    public RiskVaultView(WorkstationHost host)
    {
        _host = host;
        var stack = new StackPanel { Spacing = 14, Margin = new Thickness(20, 16, 20, 24) };

        var hdr = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
        var hl = new StackPanel { Spacing = 3 };
        hl.Children.Add(_hdrTitle); hl.Children.Add(_hdrSub);
        var hr = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8, VerticalAlignment = VerticalAlignment.Center };
        var bAudit = new Button { Content = "审计校验", Classes = { "ghost" } };
        bAudit.Click += async (_, _) => await VerifyAuditAsync();
        var bResume = new Button { Content = "解除急停", Classes = { "success" } };
        bResume.Click += (_, _) => _host.OpenResumeDialog();
        var bKill = new Button { Content = "紧急停止", Classes = { "danger" } };
        bKill.Click += (_, _) => _host.OpenKillDialog();
        hr.Children.Add(bAudit); hr.Children.Add(bResume); hr.Children.Add(bKill);
        Grid.SetColumn(hl, 0); Grid.SetColumn(hr, 1);
        hdr.Children.Add(hl); hdr.Children.Add(hr);
        stack.Children.Add(hdr);

        var kpiGrid = new Grid { ColumnDefinitions = new ColumnDefinitions("*,10,*,10,*,10,*") };
        var cards = new[] { ("风控安全分", _kScore), ("最大单仓占比", _kConc), ("当日回撤", _kDd), ("密钥金库", _kVault) };
        for (int i = 0; i < cards.Length; i++)
        {
            var sp = new StackPanel { Spacing = 4 };
            sp.Children.Add(new TextBlock { Text = cards[i].Item1, FontSize = 11.5, Classes = { "muted" } });
            sp.Children.Add(cards[i].Item2);
            var bd = new Border { Classes = { "card" }, Child = sp };
            Grid.SetColumn(bd, i * 2);
            kpiGrid.Children.Add(bd);
        }
        stack.Children.Add(kpiGrid);

        // 组合分析与风险归因 3 联纯 Skia 120fps 亚克力可视化卡片（后端真协方差欧拉分解）
        var vizGrid = new Grid { ColumnDefinitions = new ColumnDefinitions("1*,10,1.25*,10,1*") };
        var pAlloc = UiFactory.BentoPane("三市场资产配置分布", _allocDonut);
        var pRiskContrib = UiFactory.BentoPane("头寸权重 vs 协方差欧拉风险贡献 (MRC)", _riskBars);
        var pHealth = UiFactory.BentoPane("风控与系统健康度", _healthGauge);
        Grid.SetColumn(pAlloc, 0); Grid.SetColumn(pRiskContrib, 2); Grid.SetColumn(pHealth, 4);
        vizGrid.Children.Add(pAlloc); vizGrid.Children.Add(pRiskContrib); vizGrid.Children.Add(pHealth);
        stack.Children.Add(vizGrid);

        // 机构级 VaR / CVaR / 跨市场敞口 / PnL Explain 卡带
        var instKpiGrid = new Grid { ColumnDefinitions = new ColumnDefinitions("*,10,*,10,*,10,*") };
        var instCards = new[] { ("1D 95% VaR (尾部修正)", _kVar95), ("1D 95% CVaR (ES)", _kCvar95), ("三市场 Gross / Net 杠杆", _kGrossNet), ("组合 Beta / 分散度 DR", _kPortBeta) };
        for (int i = 0; i < instCards.Length; i++)
        {
            var sp = new StackPanel { Spacing = 3 };
            sp.Children.Add(new TextBlock { Text = instCards[i].Item1, FontSize = 11, Classes = { "muted" } });
            sp.Children.Add(instCards[i].Item2);
            var bd = new Border { Classes = { "card" }, Child = sp };
            Grid.SetColumn(bd, i * 2);
            instKpiGrid.Children.Add(bd);
        }
        stack.Children.Add(instKpiGrid);
        stack.Children.Add(new Border { Classes = { "card" }, Padding = new Thickness(12, 8), Child = _txtPnlExplain });

        // 5 大情景压力测试 + 跨市场相关性热图
        _gridStress.SetColumns(
            new("极端压力情景", 0, 1.8f),
            new("预估冲击 ($)", 96, kind: GridColKind.Pnl),
            new("净值回撤 (%)", 88, kind: GridColKind.Pnl),
            new("评级", 78, kind: GridColKind.Badge, align: GridColAlign.Center));
        var stressCorrGrid = new Grid { ColumnDefinitions = new ColumnDefinitions("1.25*,10,1*") };
        var pStress = UiFactory.BentoPane("机构级 5 大极端情景压力测试", null, _gridStress);
        var pCorr = UiFactory.BentoPane("三市场持仓收缩相关性矩阵 (Ledoit-Wolf)", null, _corrHeatmap);
        Grid.SetColumn(pStress, 0); Grid.SetColumn(pCorr, 2);
        stressCorrGrid.Children.Add(pStress); stressCorrGrid.Children.Add(pCorr);
        stack.Children.Add(stressCorrGrid);

        // 实时对账中心 (Reconciliation Center)
        _gridReconcile.SetColumns(
            new("市场域", 124, kind: GridColKind.Symbol),
            new("托管 / 渠道", 132),
            new("本地账本 NAV", 96, kind: GridColKind.Numeric),
            new("渠道快照 NAV", 96, kind: GridColKind.Numeric),
            new("偏差 (bps)", 74, kind: GridColKind.Numeric),
            new("持仓数比对", 82, kind: GridColKind.Text, align: GridColAlign.Center),
            new("状态", 78, kind: GridColKind.Badge, align: GridColAlign.Center),
            new("说明", 0, 1));
        var reconRight = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8, VerticalAlignment = VerticalAlignment.Center };
        var bRunRecon = new Button { Content = "立即全市场对账审计", Classes = { "primary" }, Padding = new Thickness(10, 3), FontSize = 11 };
        bRunRecon.Click += async (_, _) => await RunReconcileNowAsync();
        reconRight.Children.Add(_txtReconcileMeta); reconRight.Children.Add(bRunRecon);
        stack.Children.Add(UiFactory.BentoPane("实时账本对账中心 (Reconciliation Center · 本地引擎 vs 券商/交易所/链上)", reconRight, _gridReconcile));

        var defList = new StackPanel();
        var defs = new (string Title, string Section)[]
        {
            ("1. 止损与日亏红线", "risk"),
            ("2. 合约杠杆与爆仓缓冲", "crypto-ops"),
            ("3. 极端行情自动减仓", "strategy"),
            ("4. 资产结构与生存评分", "risk"),
            ("5. AI 模型与月度预算锁", "llm"),
            ("6. 密钥金库与实盘准入", "security-vault"),
        };
        for (int i = 0; i < defs.Length; i++)
        {
            var sub = new TextBlock { Text = "加载中…", FontSize = 11.5, Classes = { "muted" } };
            _defSub[i] = sub;
            var rowGrid = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
            var lp = new StackPanel { Spacing = 2 };
            lp.Children.Add(new TextBlock { Text = defs[i].Title, FontSize = 13 });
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
        stack.Children.Add(new Border { Classes = { "card" }, Padding = new Thickness(0, 4), Child = defList });

        _gridExp.SetColumns(
            new("标的", 88, kind: GridColKind.Symbol),
            new("来源", 76, kind: GridColKind.Badge, align: GridColAlign.Center),
            new("仓位占比", 78, kind: GridColKind.Numeric),
            new("实时盈亏", 94, kind: GridColKind.Pnl),
            new("风险状态", 0, 1, GridColKind.Badge, GridColAlign.Center));
        _gridExp.Height = 230;
        _gridExp.RowDoubleClicked += obj => { if (obj is ExpRow r) _host.OpenTrade(r.Market, r.Sym); };

        var expGrid = new Grid { RowDefinitions = new RowDefinitions("32,*") };
        var expHdr = new Border { Classes = { "pane-header" }, Child = new TextBlock { Text = "全市场实时持仓敞口（美股模拟 / 嘉信实盘 / Alpha-X 加密 · 双击看图）", FontSize = 12, FontWeight = FontWeight.Medium, VerticalAlignment = VerticalAlignment.Center } };
        Grid.SetRow(expHdr, 0); Grid.SetRow(_gridExp, 1);
        expGrid.Children.Add(expHdr); expGrid.Children.Add(_gridExp);
        var expBox = new Border { Classes = { "card" }, Padding = new Thickness(0), Child = expGrid };

        _vaultPassBox = UiFactory.MakeInput("输入金库主密码解封", isPassword: true);
        _vaultTotpBox = UiFactory.MakeInput("TOTP 选填", width: 100);
        var vBtns = new Grid { ColumnDefinitions = new ColumnDefinitions("*,6,Auto,6,Auto") };
        var bUnseal = new Button { Content = "解封", Classes = { "primary" } };
        bUnseal.Click += async (_, _) => await UnsealVaultAsync();
        var bSeal = new Button { Content = "密封锁定", Classes = { "danger" } };
        bSeal.Click += async (_, _) => await SealVaultAsync();
        Grid.SetColumn(_vaultPassBox, 0); Grid.SetColumn(_vaultTotpBox, 2); Grid.SetColumn(bUnseal, 4);
        vBtns.Children.Add(_vaultPassBox); vBtns.Children.Add(_vaultTotpBox); vBtns.Children.Add(bUnseal);

        var vHdr = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
        vHdr.Children.Add(new TextBlock { Text = "实盘密钥金库 (PrismVault)", FontSize = 13.5, FontWeight = FontWeight.Medium, VerticalAlignment = VerticalAlignment.Center });
        Grid.SetColumn(bSeal, 1); vHdr.Children.Add(bSeal);
        var vStack = new StackPanel { Spacing = 8 };
        vStack.Children.Add(vHdr); vStack.Children.Add(_vaultStatusTxt); vStack.Children.Add(vBtns);

        var oHdr = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
        oHdr.Children.Add(new TextBlock { Text = "14 天模拟盘观察期", FontSize = 13.5, FontWeight = FontWeight.Medium, VerticalAlignment = VerticalAlignment.Center });
        var oBtns = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 6 };
        var bObsStart = new Button { Content = "启动", Classes = { "primary" }, Padding = new Thickness(9, 3) };
        bObsStart.Click += async (_, _) => await ObsActionAsync("start");
        var bObsStop = new Button { Content = "停止", Classes = { "ghost" }, Padding = new Thickness(9, 3) };
        bObsStop.Click += async (_, _) => await ObsActionAsync("stop");
        oBtns.Children.Add(bObsStart); oBtns.Children.Add(bObsStop);
        Grid.SetColumn(oBtns, 1); oHdr.Children.Add(oBtns);
        var oStack = new StackPanel { Spacing = 8 };
        oStack.Children.Add(oHdr); oStack.Children.Add(_obsBar); oStack.Children.Add(_obsTxt);

        var rightCards = new StackPanel { Spacing = 10 };
        rightCards.Children.Add(new Border { Classes = { "card" }, Child = vStack });
        rightCards.Children.Add(new Border { Classes = { "card" }, Child = oStack });

        var bottomGrid = new Grid { ColumnDefinitions = new ColumnDefinitions("56*,12,44*") };
        Grid.SetColumn(expBox, 0); Grid.SetColumn(rightCards, 2);
        bottomGrid.Children.Add(expBox); bottomGrid.Children.Add(rightCards);
        stack.Children.Add(bottomGrid);

        Content = new ScrollViewer { Content = stack };
    }

    public void ApplyTheme(bool isLight, bool isGlass = true)
    {
        _allocDonut.IsLightTheme = isLight;
        _riskBars.IsLightTheme = isLight;
        _healthGauge.IsLightTheme = isLight;
        _corrHeatmap.IsLightTheme = isLight;
    }

    private bool _rvHydratedOnce;

    public async Task RefreshAsync(bool silent = false)
    {
        if (!_rvHydratedOnce)
        {
            bool any = false;
            any |= DesktopCacheService.TryGet("rv_overview_v1", out var cR, out _);
            any |= DesktopCacheService.TryGet("rv_sec_v1", out var cV, out _);
            any |= DesktopCacheService.TryGet("rv_surv_v1", out var cS, out _);
            any |= DesktopCacheService.TryGet("cr_omni_binance_all", out var cC, out _);
            any |= DesktopCacheService.TryGet("mkt_status_v1", out var cSt, out _);
            any |= DesktopCacheService.TryGet("rv_pa_v1", out var cPa, out _);
            any |= DesktopCacheService.TryGet("rv_rec_v1", out var cRec, out _);
            if (any)
            {
                _rvHydratedOnce = true;
                ApplyRiskSnapshot(cR, cV, cS, cC, cSt, cPa, cRec);
            }
        }

        bool forceNet = !silent;
        var ttl = TimeSpan.FromSeconds(20);
        var tR = _host.Api.GetSwrAsync("/api/risk/overview", ttl, forceNet);
        var tV = _host.Api.GetSwrAsync("/api/security/status", TimeSpan.FromSeconds(30), forceNet);
        var tS = _host.Api.GetSwrAsync("/api/survival/discipline", TimeSpan.FromSeconds(30), forceNet);
        var tC = _host.Api.GetSwrAsync("/api/crypto/omni", ttl, forceNet);
        var tSt = _host.Api.GetSwrAsync("/api/status", ttl, forceNet);
        var tPa = _host.Api.GetSwrAsync("/api/risk/portfolio-analytics", TimeSpan.FromSeconds(30), forceNet, suppressAuthEvent: true, timeoutSec: 20);
        var tRec = _host.Api.GetSwrAsync("/api/reconcile/status", TimeSpan.FromSeconds(30), forceNet, suppressAuthEvent: true, timeoutSec: 15);
        await Task.WhenAll(tR, tV, tS, tC, tSt, tPa, tRec);

        if (tR.Result.Ok) DesktopCacheService.Set("rv_overview_v1", tR.Result.Data);
        if (tV.Result.Ok) DesktopCacheService.Set("rv_sec_v1", tV.Result.Data);
        if (tS.Result.Ok) DesktopCacheService.Set("rv_surv_v1", tS.Result.Data);
        if (tC.Result.Ok) DesktopCacheService.Set("cr_omni_binance_all", tC.Result.Data);
        if (tSt.Result.Ok) DesktopCacheService.Set("mkt_status_v1", tSt.Result.Data);
        if (tPa.Result.Ok) DesktopCacheService.Set("rv_pa_v1", tPa.Result.Data);
        if (tRec.Result.Ok) DesktopCacheService.Set("rv_rec_v1", tRec.Result.Data);
        _rvHydratedOnce = true;

        ApplyRiskSnapshot(
            tR.Result.Ok ? tR.Result.Data : default,
            tV.Result.Ok ? tV.Result.Data : default,
            tS.Result.Ok ? tS.Result.Data : default,
            tC.Result.Ok ? tC.Result.Data : default,
            tSt.Result.Ok ? tSt.Result.Data : default,
            tPa.Result.Ok ? tPa.Result.Data : default,
            tRec.Result.Ok ? tRec.Result.Data : default);
    }

    private void ApplyRiskSnapshot(
        JsonElement dR, JsonElement dV, JsonElement dS, JsonElement dC,
        JsonElement dSt, JsonElement dPa, JsonElement dRec)
    {
        var tR = (Ok: dR.ValueKind == JsonValueKind.Object, Data: dR);
        var tV = (Ok: dV.ValueKind == JsonValueKind.Object, Data: dV);
        var tS = (Ok: dS.ValueKind == JsonValueKind.Object, Data: dS);
        var tC = (Ok: dC.ValueKind == JsonValueKind.Object, Data: dC);
        var tSt = (Ok: dSt.ValueKind == JsonValueKind.Object, Data: dSt);
        var tPa = (Ok: dPa.ValueKind == JsonValueKind.Object, Data: dPa);
        var tRec = (Ok: dRec.ValueKind == JsonValueKind.Object, Data: dRec);

        var expRows = new List<ExpRow>();
        var seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        double concLimit = tR.Ok ? tR.Data.GetObj("meters").GetObj("concentration").GetNum("limit_pct", 58.0) : 58.0;

        if (tR.Ok)
        {
            foreach (var e in tR.Data.GetArr("exposures"))
            {
                string sym = e.GetStr("symbol").ToUpperInvariant();
                if (string.IsNullOrWhiteSpace(sym)) continue;
                string srcCn = e.GetStr("source") == "live_readonly" ? "嘉信实盘" : "美股模拟";
                if (!seen.Add($"tradfi:{sym}:{srcCn}")) continue;
                double wt = e.GetNum("weight_pct", 0);
                double? pnlPct = e.GetDouble("unrealized_pnl_pct");
                expRows.Add(new(sym, "tradfi", srcCn, $"{wt:F1}%", pnlPct.HasValue ? $"{pnlPct.Value:+0.00;-0.00;0.00}%" : "--",
                    wt >= concLimit ? "超限" : (wt >= concLimit * 0.75 ? "偏重" : "正常"), pnlPct ?? 0, wt));
            }
        }

        if (tSt.Ok)
        {
            var st = tSt.Data.GetObj("status");
            double stEq = Math.Max(1, st.GetNum("equity", 10000));
            var posObj = st.GetObj("positions");
            if (posObj.ValueKind == JsonValueKind.Object)
            {
                foreach (var kv in posObj.EnumerateObject())
                {
                    var p = kv.Value;
                    double qty = p.GetNum("quantity", p.GetNum("qty", 0));
                    if (Math.Abs(qty) <= 1e-9) continue;
                    string sym = p.GetStrOr("symbol", kv.Name).ToUpperInvariant();
                    bool isCrypto = sym.EndsWith("USDT", StringComparison.OrdinalIgnoreCase);
                    string src = isCrypto ? "加密模拟" : "美股模拟";
                    if (!seen.Add($"{(isCrypto ? "crypto" : "tradfi")}:{sym}:{src}")) continue;
                    double mv = Math.Abs(p.GetNum("notional_usd", p.GetNum("market_value", qty * p.GetNum("mark_price", p.GetNum("entry_price", 0)))));
                    double wt = mv / stEq * 100.0;
                    double pnl = p.GetNum("unrealized_pnl_usd", p.GetNum("unrealized_pnl", 0));
                    expRows.Add(new(sym, isCrypto ? "crypto" : "tradfi", src, $"{wt:F1}%", $"{(pnl >= 0 ? "+" : "-")}${Math.Abs(pnl):N2}",
                        wt >= concLimit ? "超限" : (wt >= concLimit * 0.75 ? "偏重" : "正常"), pnl, wt));
                }
            }
            var radar = tSt.Data.GetObj("risk_radar");
            foreach (var rp in radar.GetArr("positions"))
            {
                string sym = rp.GetStr("symbol").ToUpperInvariant();
                if (string.IsNullOrWhiteSpace(sym) || !seen.Add($"tradfi:{sym}:嘉信实盘")) continue;
                double wt = rp.GetNum("weight_pct", 0);
                double pnl = rp.GetNum("open_pnl_usd", rp.GetNum("unrealized_pnl_usd", 0));
                expRows.Add(new(sym, "tradfi", "嘉信实盘", $"{wt:F1}%", $"{(pnl >= 0 ? "+" : "-")}${Math.Abs(pnl):N2}",
                    wt >= concLimit ? "超限" : (wt >= concLimit * 0.75 ? "偏重" : "正常"), pnl, wt));
            }
        }

        double cryptoDdPct = 0;
        if (tC.Ok)
        {
            var ax = tC.Data.GetObj("alpha_x");
            double axEq = Math.Max(1, ax.GetNum("equity_usd", 10000));
            cryptoDdPct = ax.GetNum("current_drawdown_pct", 0);
            var axPos = ax.GetObj("positions");
            if (axPos.ValueKind == JsonValueKind.Object)
            {
                foreach (var kv in axPos.EnumerateObject())
                {
                    var p = kv.Value;
                    double qty = p.GetNum("quantity", p.GetNum("qty", 0));
                    double notl = Math.Abs(p.GetNum("notional_usd", qty * p.GetNum("mark_price", p.GetNum("entry_price", 0))));
                    if (Math.Abs(qty) <= 1e-9 && notl <= 1e-6) continue;
                    string sym = p.GetStrOr("symbol", kv.Name).ToUpperInvariant();
                    string side = p.GetStrOr("side", "LONG").ToUpperInvariant();
                    string src = $"加密{(side == "SHORT" ? "空" : "多")} {p.GetNum("leverage", 1):0}x";
                    if (!seen.Add($"crypto:{sym}:{src}")) continue;
                    double wt = notl / axEq * 100.0;
                    double pnl = p.GetNum("unrealized_pnl_usd", p.GetNum("unrealized_pnl", 0));
                    expRows.Add(new(sym, "crypto", src, $"{wt:F1}%", $"{(pnl >= 0 ? "+" : "-")}${Math.Abs(pnl):N2}",
                        wt >= concLimit ? "超限" : (wt >= concLimit * 0.75 ? "偏重" : "正常"), pnl, wt));
                }
            }
        }

        expRows = expRows.OrderByDescending(x => x.RawWeight).ToList();
        _gridExp.SetRows(expRows, r => [r.Sym, r.Source, r.Weight, r.Pnl, r.RiskLevel], r => (0, r.PnlVal >= 0 ? 1 : -1));

        bool vaultEnrolled = false, vaultSealed = false;
        if (tV.Ok)
        {
            var rootV = tV.Data;
            var v = rootV.GetObj("vault");
            if (v.ValueKind != JsonValueKind.Object) v = rootV;
            vaultEnrolled = v.GetBool(false, "enrolled");
            vaultSealed = vaultEnrolled && v.GetBool(!v.GetBool(false, "unsealed"), "sealed");
            if (!vaultEnrolled)
            {
                _kVault.Text = "DPAPI"; _kVault.Foreground = new SolidColorBrush(Color.Parse("#60A5FA"));
                _vaultStatusTxt.Text = "Windows 本机硬件加密保护 · 未设独立主密码";
                _defSub[5].Text = "DPAPI 硬件加密 · 实盘凭据本机受保护";
            }
            else if (vaultSealed)
            {
                _kVault.Text = "已锁定"; _kVault.Foreground = new SolidColorBrush(Color.Parse("#EAB308"));
                _vaultStatusTxt.Text = "金库已密封锁定，实盘下单前需输入主密码解封。";
                _defSub[5].Text = "金库已锁定 · 实盘通道受保护隔离";
            }
            else
            {
                _kVault.Text = "已解封"; _kVault.Foreground = new SolidColorBrush(Color.Parse("#22C55E"));
                _vaultStatusTxt.Text = "PrismVault 已解封 · 当前会话实盘密钥可调用。";
                _defSub[5].Text = "金库已解封 · 实盘通道处于就绪状态";
            }
        }

        if (tR.Ok)
        {
            var r = tR.Data;
            var ov = r.GetObj("overall");
            var meters = r.GetObj("meters");
            var layers = r.GetObj("layers");
            bool ks = ov.GetBool("kill_switch");
            double? score = ov.GetDouble("score");
            _hdrTitle.Text = ks
                ? "紧急停止已激活 · 新开仓已冻结"
                : (score.HasValue ? $"系统安全 · 综合评分 {score.Value:0} 分" : "系统状态 · 评分待同步");
            _hdrSub.Text = ov.GetStrOr("venue_label", "六道硬风控防线正常护航");
            _kScore.Text = score.HasValue ? $"{score.Value:0} / 100" : "--";
            _kScore.Foreground = new SolidColorBrush(Color.Parse(ks || (score.HasValue && score.Value < 60) ? "#EF4444" : (score.HasValue ? "#22C55E" : "#94A3B8")));

            double maxWt = Math.Max(meters.GetObj("concentration").GetNum("max_weight_pct", 0), expRows.Count > 0 ? expRows[0].RawWeight : 0);
            _kConc.Text = $"{maxWt:F1}%";
            double ddPct = Math.Max(meters.GetObj("daily_drawdown").GetNum("current_pct", 0), cryptoDdPct);
            _kDd.Text = $"{ddPct:F2}%";

            var l1 = layers.GetObj("l1_gate");
            if (l1.ValueKind == JsonValueKind.Object)
                _defSub[0].Text = $"止损 {l1.GetNum("stop_loss_pct", 8.5):F1}% · 日亏上限 {l1.GetNum("daily_loss_limit_pct", 8):F1}% · 最大持仓 {l1.GetNum("max_positions", 3):0}";
            var l2 = layers.GetObj("l2_futures");
            if (l2.ValueKind == JsonValueKind.Object)
                _defSub[1].Text = $"当前 {l2.GetNum("current_leverage", 3):0}x · 建议 {l2.GetNum("recommended_leverage", 3):0}x · 强平缓冲 ≥{l2.GetNum("min_liq_stop_buffer_ratio", 2.2):F1}×";
            var l3 = layers.GetObj("l3_regime");
            if (l3.ValueKind == JsonValueKind.Object)
                _defSub[2].Text = $"仓位系数 {l3.GetNum("size_multiplier", 1.0):F2}× · 策略 {l3.GetStrOr("strategy_mode", "pure_math_cta")}";
            var l5 = layers.GetObj("l5_llm");
            if (l5.ValueKind == JsonValueKind.Object)
                _defSub[4].Text = $"{l5.GetStrOr("provider", "ollama")}/{l5.GetStrOr("model", "qwen3.5:9b")} · 已用 ${l5.GetNum("spent_usd", 0):F2} / ${l5.GetNum("cap_usd", 15):F0}";
        }

        if (tS.Ok)
        {
            var s = tS.Data;
            var obs = s.GetObj("observation_window");
            var bb = s.GetObj("barbell");
            double? survScore = s.GetDouble("room_for_error_score");
            double? corePct = bb.GetDouble("core_share_pct") ?? s.GetDouble("survival_floor_pct");
            _defSub[3].Text = $"生存评分 {(survScore.HasValue ? $"{survScore.Value:0} 分" : "--")} · 底仓 {(corePct.HasValue ? $"{corePct.Value:F1}%" : "--")} · 活跃敞口 {expRows.Count} 项";
            if (obs.ValueKind == JsonValueKind.Object)
            {
                bool active = obs.GetBool("active");
                double elapsed = obs.GetNum("elapsed_days", 0);
                double target = obs.GetNum("target_days", 14);
                double pct = Math.Clamp(obs.GetNum("progress_pct", target > 0 ? elapsed / target * 100.0 : 0), 0, 100);
                _obsBar.Value = pct;
                _obsTxt.Text = $"{(active ? "进行中" : "未启动")} · {elapsed:F1} / {target:F0} 天 ({pct:F1}%) · 成交 {s.GetObj("friction_audit").GetNum("total_trades", 0):0} 笔";
            }
        }

        // 更新 3 联 Skia 组合分析图（资产配置环形图 + 权重 vs 风险贡献 + 风控健康度仪表环）
        double tradfiWt = expRows.Where(x => x.Market == "tradfi").Sum(x => x.RawWeight);
        double cryptoWt = expRows.Where(x => x.Market == "crypto").Sum(x => x.RawWeight);
        double cashWt = Math.Max(0, 100.0 - tradfiWt - cryptoWt);
        double totalEq = tSt.Ok ? tSt.Data.GetObj("status").GetNum("equity", 10000) : 10000;
        var allocSlices = new List<DonutSlice>();
        if (tradfiWt > 0.1) allocSlices.Add(new("美股资产", tradfiWt, $"{tradfiWt:F1}%", Color.Parse("#3B82F6")));
        if (cryptoWt > 0.1) allocSlices.Add(new("加密合约", cryptoWt, $"{cryptoWt:F1}%", Color.Parse("#F59E0B")));
        if (cashWt > 0.1 || allocSlices.Count == 0) allocSlices.Add(new("现金缓冲", Math.Max(cashWt, 1), $"{cashWt:F1}%", Color.Parse("#22C55E")));
        _allocDonut.SetData(allocSlices, $"${totalEq:N0}", "组合净资产");

        // 优先使用后端真实协方差矩阵欧拉风险分解 (MRC / Component VaR)，彻底替代简单权重平方近似
        bool eulerRendered = false;
        if (tPa.Ok)
        {
            var pa = tPa.Data;
            var rm = pa.GetObj("risk_metrics");
            var ex = pa.GetObj("exposure");
            var pe = pa.GetObj("pnl_explain");
            bool modelReady = pa.GetBool("risk_model_available", false) && rm.GetBool("available", false);

            var varUsd = modelReady ? rm.GetDouble("var_95_1d_usd") : null;
            var varPct = modelReady ? rm.GetDouble("var_95_1d_pct") : null;
            var cvarUsd = modelReady ? rm.GetDouble("cvar_95_1d_usd") : null;
            var cvarPct = modelReady ? rm.GetDouble("cvar_95_1d_pct") : null;
            var grossLev = ex.GetDouble("gross_leverage");
            var netLev = ex.GetDouble("net_leverage");
            var portBeta = ex.GetDouble("portfolio_beta");
            var divRatio = ex.GetDouble("diversification_ratio");

            _kVar95.Text = varUsd.HasValue && varPct.HasValue ? $"{JsonExt.FmtUsd(varUsd)} ({varPct.Value:F2}%)" : "--";
            _kCvar95.Text = cvarUsd.HasValue && cvarPct.HasValue ? $"{JsonExt.FmtUsd(cvarUsd)} ({cvarPct.Value:F2}%)" : "--";
            _kGrossNet.Text = grossLev.HasValue && netLev.HasValue
                ? $"{grossLev.Value:F2}× / {netLev.Value:+0.00;-0.00;0.00}×"
                : "--";
            _kPortBeta.Text = portBeta.HasValue && divRatio.HasValue
                ? $"β={portBeta.Value:F2} · DR={divRatio.Value:F2}×"
                : "--";
            _txtPnlExplain.Text = $"PnL Explain · 价格 Delta {JsonExt.FmtUsd(pe.GetDouble("price_delta_usd"))} · 资金费率/Carry {JsonExt.FmtUsd(pe.GetDouble("funding_carry_usd"))} · 手续费 {JsonExt.FmtUsd(pe.GetDouble("fees_usd"))} · 预估滑点 {JsonExt.FmtUsd(pe.GetDouble("est_slippage_usd"))} · 净合计 {JsonExt.FmtUsd(pe.GetDouble("net_total_usd"))}";

            var euler = pa.GetArr("euler_risk_contributions");
            if (euler.Count > 0)
            {
                _riskBars.SetItems(euler.Take(6).Select(item =>
                {
                    string sym = item.GetStr("symbol");
                    double wt = item.GetNum("weight_pct");
                    double? rc = item.GetDouble("risk_contribution_pct");
                    return rc.HasValue
                        ? new MetricBarItem(sym, wt, $"{wt:F1}% / {rc.Value:F1}%", Math.Max(0, rc.Value))
                        : new MetricBarItem(sym, wt, $"{wt:F1}% / --", 0);
                }));
                eulerRendered = true;
            }

            var cm = pa.GetObj("correlation_matrix");
            var labels = cm.GetArr("labels").Select(x => x.GetStr()).Where(x => !string.IsNullOrEmpty(x)).ToArray();
            var vals = cm.GetArr("values");
            if (labels.Length > 0 && vals.Count == labels.Length)
            {
                double[,] mat = new double[labels.Length, labels.Length];
                for (int i = 0; i < labels.Length; i++)
                {
                    if (vals[i].ValueKind != JsonValueKind.Array) continue;
                    int j = 0;
                    foreach (var cell in vals[i].EnumerateArray())
                    {
                        if (j < labels.Length && cell.TryGetDouble(out var dv)) mat[i, j] = dv;
                        j++;
                    }
                }
                _corrHeatmap.SetMatrix(labels, labels, mat);
            }

            var stressRows = pa.GetArr("stress_tests").Select(st =>
            {
                double impPct = st.GetNum("impact_pct");
                return new StressRow(
                    st.GetStr("name"),
                    JsonExt.FmtUsd(st.GetDouble("impact_usd")),
                    $"{impPct:+0.00;-0.00;0.00}%",
                    st.GetStrOr("severity", "OK"),
                    impPct);
            }).ToList();
            _gridStress.SetRows(stressRows, r => [r.Scenario, r.ImpactUsd, r.ImpactPct, r.Severity], r => (0, r.RawPct >= -5.0 ? 1 : -1));
        }
        else
        {
            _kVar95.Text = "--";
            _kCvar95.Text = "--";
            _kGrossNet.Text = "--";
            _kPortBeta.Text = "--";
            _txtPnlExplain.Text = "PnL Explain · 组合风控接口暂不可用";
        }

        if (!eulerRendered)
        {
            _riskBars.SetItems(expRows.Take(6).Select(x => new MetricBarItem(x.Sym, x.RawWeight, $"{x.RawWeight:F1}%", x.RawWeight)));
        }

        if (tRec.Ok) RenderReconcile(tRec.Data);

        double? ovScore = tR.Ok ? tR.Data.GetObj("overall").GetDouble("score") : null;
        double? sScore = tS.Ok ? tS.Data.GetDouble("room_for_error_score") : null;
        if (!ovScore.HasValue && !sScore.HasValue)
        {
            _hdrTitle.Text = "风控状态未知 · 接口暂不可用";
            _kScore.Text = "--";
            _healthGauge.SetData([new("状态未知", 1, "--", Color.Parse("#64748B"))], "--", "风控健康度");
        }
        else
        {
            double health = Math.Clamp(
                ovScore.HasValue && sScore.HasValue ? (ovScore.Value + sScore.Value) * 0.5 : (ovScore ?? sScore)!.Value,
                0, 100);
            var hSlices = new List<DonutSlice>
            {
                new("安全余量", Math.Max(1, health), $"{health:0} 分", Color.Parse(health >= 75 ? "#22C55E" : health >= 50 ? "#F59E0B" : "#EF4444")),
            };
            if (100 - health > 0.5)
                hSlices.Add(new("风险消耗", 100 - health, $"{100 - health:0} 分", Color.Parse("#475569")));
            _healthGauge.SetData(hSlices, $"{health:0}%", "风控健康度");
        }
    }

    private void RenderReconcile(JsonElement d)
    {
        int drifts = (int)d.GetNum("drift_count", 0);
        string overall = d.GetStrOr("overall_status", "RECONCILED");
        _txtReconcileMeta.Text = drifts > 0
            ? $"⚠ 检测到 {drifts} 项账本漂移 ({overall})"
            : $"✓ 全市场已对齐 ({overall})";
        var rows = d.GetArr("rows").Select(r =>
        {
            string st = r.GetStrOr("status", "MATCHED");
            bool isDrift = string.Equals(st, "DRIFT", StringComparison.OrdinalIgnoreCase);
            return new ReconRow(
                r.GetStr("domain"),
                r.GetStr("venue"),
                JsonExt.FmtUsd(r.GetDouble("local_nav_usd")),
                JsonExt.FmtUsd(r.GetDouble("venue_nav_usd")),
                $"{r.GetNum("drift_bps"):F2}",
                $"{r.GetNum("local_positions"):0} / {r.GetNum("venue_positions"):0}",
                st,
                r.GetStr("note"),
                isDrift);
        }).ToList();
        _gridReconcile.SetRows(rows, r => [r.Domain, r.Venue, r.LocalNav, r.VenueNav, r.DriftBps, r.PosCmp, r.Status, r.Note], r => (0, r.IsDrift ? -1 : 1));
        if (drifts > 0)
            NotificationCenterService.Push("实时对账漂移告警", $"检测到 {drifts} 个市场域本地账本与渠道快照存在偏差，请立即核查。", "risk", "error", dedupKey: $"recon:drift:{drifts}", dedupSeconds: 60);
    }

    private async Task RunReconcileNowAsync()
    {
        var res = await _host.Api.PostAsync("/api/reconcile/run", new { });
        if (res.Ok)
        {
            RenderReconcile(res.Data);
            _host.Notify("已完成全市场对账审计并写入防篡改链");
        }
        else _host.Notify($"对账失败：{res.Error}", true);
    }

    private async Task VerifyAuditAsync()
    {
        var res = await _host.Api.PostAsync("/api/security/audit-verify");
        bool valid = res.Ok && res.Data.GetPathBool(false, "audit_chain", "verify", "valid");
        string msg = valid
            ? "防篡改审计链校验通过"
            : (!res.Ok
                ? (string.IsNullOrWhiteSpace(res.Error) ? "审计链校验请求失败" : res.Error)
                : $"防篡改审计链校验失败：{res.Data.GetPathStr("链校验未通过或缺少 audit_chain.verify.valid", "audit_chain", "verify", "error")}");
        _host.Notify(msg, !valid);
    }

    private async Task UnsealVaultAsync()
    {
        string pw = _vaultPassBox.Text ?? "";
        if (string.IsNullOrEmpty(pw)) { _host.Notify("请输入金库主密码", true); return; }
        var res = await _host.Api.PostAsync("/api/security/unseal", new { master_password = pw, totp_code = (_vaultTotpBox.Text ?? "").Trim(), ttl_seconds = 86400 });
        _host.Notify(res.Ok ? "金库已解封" : res.Error, !res.Ok);
        _vaultPassBox.Text = "";
        await RefreshAsync(true);
    }

    private async Task SealVaultAsync()
    {
        var res = await _host.Api.PostAsync("/api/security/seal");
        _host.Notify(res.Ok ? "金库已立即密封锁定" : res.Error, !res.Ok);
        await RefreshAsync(true);
    }

    private async Task ObsActionAsync(string action)
    {
        var res = await _host.Api.PostAsync("/api/survival/observation", new { action, days = 14, note = "Native Desktop" });
        _host.Notify(res.Ok ? $"观察期已{(action == "start" ? "启动" : "停止")}" : res.Error, !res.Ok);
        await RefreshAsync(true);
    }
}
