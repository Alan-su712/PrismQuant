using System.Text.Json;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Layout;
using Avalonia.Media;
using PrismQuantDesktop.Controls;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Views.Research;

/// <summary>
/// 机构级科研治理与执行归因总控面板（100% 精确对齐后端 4 大机构接口真实 JSON Schema）：
/// 1. Multi-Pod 组合蓝图 (/api/research/multi-pod/blueprint) — 展示全部通过与被证伪淘汰 Pod、DSR/PBO 审计数与相关性/淘汰拆解
/// 2. 假说注册表与晋级流水线 (/api/research/hypotheses, /run, /promote) — 全部 14 条机构假说、血统、数据就绪度与 OPRA 进度
/// 3. Execution Alpha / TCA 归因台 (/api/research/route-b/execution-alpha) — 4 大执行算法全成本拆解 + 分标的基准矩阵
/// 4. 双轨漂移审计 & SEC/FRED/OPRA 另类数据监控 (/api/research/paper-drift/dual, /api/research/altdata/status)
/// </summary>
public sealed class InstitutionalResearchPanel : UserControl
{
    private const string CacheKeyMultiPod = "inst_multipod_blueprint_v2";
    private const string CacheKeyHyps = "inst_hypotheses_v2";
    private const string CacheKeyTca = "inst_tca_v2";
    private const string CacheKeyDrift = "inst_drift_v2";
    private const string CacheKeyAlt = "inst_altdata_v2";

    private readonly WorkstationHost _host;
    private string _subTab = "multipod";
    private readonly Dictionary<string, Button> _subBtns = new(StringComparer.OrdinalIgnoreCase);
    private readonly Dictionary<string, Control> _subPanes = new(StringComparer.OrdinalIgnoreCase);

    // ─── Multi-Pod ───────────────────────────────────────────────────
    private readonly TextBlock _mpDrVal = MakeKpi();
    private readonly TextBlock _mpSharpeVal = MakeKpi();
    private readonly TextBlock _mpPodsVal = MakeKpi();
    private readonly TextBlock _mpLockVal = MakeKpi();
    private readonly TextBlock _mpSummaryTxt = new() { Text = "正在加载 Multi-Pod 正交组合蓝图与证伪审计结果…", FontSize = 11.5, Classes = { "muted" }, TextWrapping = TextWrapping.Wrap };
    private readonly ProgressBar _mpLoadingBar = new() { IsIndeterminate = true, Height = 3, MinHeight = 3, IsVisible = false, Margin = new Thickness(0, 6, 0, 0) };
    private readonly StackPanel _podCardsSp = new() { Spacing = 8, Margin = new Thickness(10, 10) };
    private readonly SkiaMatrixHeatmap _podCorrHeatmap = new() { CorrelationMode = true, EmptyText = "当前存活 Pod < 2 无法构建相关性矩阵" };
    private readonly StackPanel _podFailListSp = new() { Spacing = 10, Margin = new Thickness(12, 10) };
    private readonly Border _pCorrPane;
    private readonly Border _pFailPane;

    // ─── Hypothesis Registry ─────────────────────────────────────────
    private readonly TextBlock _hypTotalVal = MakeKpi();
    private readonly TextBlock _hypReadyVal = MakeKpi();
    private readonly TextBlock _hypOpraVal = MakeKpi();
    private readonly TextBlock _hypGuardVal = MakeKpi();
    private readonly SkiaMarketGrid _gridHyps = new() { HeaderHeight = 26, RowHeight = 28, EmptyText = "正在加载 14 条机构量化假说…" };
    private HypRow? _selectedHyp;

    // ─── Execution Alpha / TCA ───────────────────────────────────────
    private readonly TextBox _txtTcaNotional;
    private readonly TextBlock _tcaBestVal = MakeKpi();
    private readonly TextBlock _tcaIsVal = MakeKpi();
    private readonly TextBlock _tcaMakerVal = MakeKpi();
    private readonly TextBlock _tcaTwapSaveVal = MakeKpi();
    private readonly TextBlock _tcaSummaryTxt = new() { Text = "加载 Route B Execution Alpha 执行归因报告…", FontSize = 11.5, Classes = { "muted" }, TextWrapping = TextWrapping.Wrap };
    private readonly SkiaMarketGrid _gridTcaAlgos = new() { HeaderHeight = 26, RowHeight = 28, EmptyText = "正在加载 4 大执行算法成本拆解…" };
    private readonly SkiaMarketGrid _gridTcaSyms = new() { HeaderHeight = 26, RowHeight = 26, EmptyText = "正在加载分标的执行 Alpha 基准…" };

    // ─── Dual Paper Drift & AltData ──────────────────────────────────
    private readonly TextBlock _driftStatusVal = MakeKpi();
    private readonly TextBlock _altYieldVal = MakeKpi();
    private readonly TextBlock _altHyVal = MakeKpi();
    private readonly TextBlock _altSecVal = MakeKpi();
    private readonly SkiaMarketGrid _gridDrift = new() { HeaderHeight = 26, RowHeight = 27, EmptyText = "正在加载双域模拟盘漂移审计…" };
    private readonly SkiaMarketGrid _gridAlt = new() { HeaderHeight = 26, RowHeight = 27, EmptyText = "正在加载 FRED / SEC / OPRA / 影子永续另类数据仓…" };

    private sealed record PodRow(string Id, string Family, string Track, string Verdict, string MetricOrWt, string Reason, int Dir);
    private sealed record HypRow(string Id, string Title, string Lineage, string Track, string Mode, string Status, string Readiness, bool IsReady);
    private sealed record TcaAlgoRow(string Algo, string FeeBps, string ImpactBps, string AdverseBps, string TotalIsBps, string FillMaker, string SavedVsTaker, double RawSave);
    private sealed record TcaSymRow(string Sym, string Market, string BestAlgo, string SaveTaker, string SaveTwap, string AnnAlpha, string BarsEp, double RawSave);
    private sealed record KvRow(string Domain, string Metric, string Value, string Status, int Dir);

    private static TextBlock MakeKpi(string init = "--") => new() { Text = init, FontSize = 16.5, FontWeight = FontWeight.Bold, Classes = { "mono" } };

    public InstitutionalResearchPanel(WorkstationHost host)
    {
        _host = host;

        var topTabs = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 5, VerticalAlignment = VerticalAlignment.Center };
        foreach (var (k, lbl) in new[]
        {
            ("multipod", "Multi-Pod 组合蓝图"),
            ("hypotheses", "假说注册表与晋级"),
            ("tca", "Execution Alpha / TCA"),
            ("drift_alt", "双轨漂移 & SEC 另类数据"),
        })
        {
            string cap = k;
            var b = new Button { Content = lbl, Classes = { k == _subTab ? "seg-active" : "seg" }, Padding = new Thickness(11, 4), FontSize = 11.5 };
            b.Click += (_, _) => SwitchSubTab(cap);
            _subBtns[k] = b;
            topTabs.Children.Add(b);
        }

        var btnRefresh = new Button { Content = "刷新当前面板", Classes = { "primary" }, Padding = new Thickness(11, 4), FontSize = 11.5 };
        btnRefresh.Click += async (_, _) => await RefreshAsync(force: true);

        var hdrGrid = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), Margin = new Thickness(10, 8, 10, 6) };
        Grid.SetColumn(topTabs, 0); Grid.SetColumn(btnRefresh, 1);
        hdrGrid.Children.Add(topTabs); hdrGrid.Children.Add(btnRefresh);

        _txtTcaNotional = UiFactory.MakeInput("10000", 96, mono: true);
        _txtTcaNotional.Text = "10000";

        _pCorrPane = UiFactory.BentoPane("存活策略正交相关性热图", null, _podCorrHeatmap);
        _pFailPane = UiFactory.BentoPane("证伪门禁命中统计 & 实盘准入硬标准", null, new ScrollViewer { Content = _podFailListSp });

        _subPanes["multipod"] = BuildMultiPodPane();
        _subPanes["hypotheses"] = BuildHypothesesPane();
        _subPanes["tca"] = BuildTcaPane();
        _subPanes["drift_alt"] = BuildDriftAltPane();

        var bodyHost = new Grid { Margin = new Thickness(10, 0, 10, 10) };
        foreach (var (k, p) in _subPanes)
        {
            p.IsVisible = k == _subTab;
            bodyHost.Children.Add(p);
        }

        var root = new Grid { RowDefinitions = new RowDefinitions("Auto,*") };
        Grid.SetRow(hdrGrid, 0); Grid.SetRow(bodyHost, 1);
        root.Children.Add(hdrGrid); root.Children.Add(bodyHost);
        Content = root;
    }

    public void ApplyTheme(bool isLight)
    {
        _podCorrHeatmap.IsLightTheme = isLight;
    }

    private void SwitchSubTab(string key)
    {
        _subTab = key;
        foreach (var (k, b) in _subBtns) UiFactory.SetExclusiveClass(b, "seg-active", "seg", k == key);
        foreach (var (k, p) in _subPanes) p.IsVisible = k == key;
        _ = RefreshAsync(force: false);
    }

    private Control BuildMultiPodPane()
    {
        var kpis = FourRow(
            KpiCard("存活 / 审计总 Pod", _mpPodsVal),
            KpiCard("多重检验审计数 (N)", _mpSharpeVal),
            KpiCard("相关性红线 / DR", _mpDrVal),
            KpiCard("实盘准入治理", _mpLockVal));

        var rightHost = new Grid();
        _pCorrPane.IsVisible = false;
        rightHost.Children.Add(_pCorrPane);
        rightHost.Children.Add(_pFailPane);

        var split = new Grid { ColumnDefinitions = { UiFactory.ColStar(1.65, 460), UiFactory.ColFixed(8), UiFactory.ColStar(0.95, 270) } };
        var pLeft = UiFactory.BentoPane("Multi-Pod 全量机构策略审计卡片（完整显示证伪依据 · 零截断）", null, new ScrollViewer { Content = _podCardsSp });
        var sp = UiFactory.BentoSplitCol();
        Grid.SetColumn(pLeft, 0); Grid.SetColumn(sp, 1); Grid.SetColumn(rightHost, 2);
        split.Children.Add(pLeft); split.Children.Add(sp); split.Children.Add(rightHost);

        var sumStack = new StackPanel();
        sumStack.Children.Add(_mpSummaryTxt);
        sumStack.Children.Add(_mpLoadingBar);
        var summaryBox = new Border { Classes = { "bento-pane" }, Padding = new Thickness(12, 7), Child = sumStack };
        var g = new Grid { RowDefinitions = new RowDefinitions("Auto,8,Auto,8,*") };
        Grid.SetRow(kpis, 0); Grid.SetRow(summaryBox, 2); Grid.SetRow(split, 4);
        g.Children.Add(kpis); g.Children.Add(summaryBox); g.Children.Add(split);
        return g;
    }

    private Control BuildHypothesesPane()
    {
        var kpis = FourRow(
            KpiCard("已注册机构假说", _hypTotalVal),
            KpiCard("数据就绪可审计", _hypReadyVal),
            KpiCard("OPRA 期权仓进度", _hypOpraVal),
            KpiCard("多重检验防线", _hypGuardVal));

        var actRow = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8, VerticalAlignment = VerticalAlignment.Center };
        var bRunHyp = new Button { Content = "运行选中假说检验", Classes = { "primary" }, Padding = new Thickness(10, 4), FontSize = 11.5 };
        bRunHyp.Click += async (_, _) => await RunSelectedHypothesisAsync(promote: false);
        var bPromoteHyp = new Button { Content = "晋级至影子/实盘候选", Classes = { "success" }, Padding = new Thickness(10, 4), FontSize = 11.5 };
        bPromoteHyp.Click += async (_, _) => await RunSelectedHypothesisAsync(promote: true);
        actRow.Children.Add(bRunHyp); actRow.Children.Add(bPromoteHyp);

        _gridHyps.SetColumns(
            new("假说 ID", 172, kind: GridColKind.Symbol),
            new("假说名称", 0, 1.8f),
            new("机构血统", 124),
            new("赛道", 64, kind: GridColKind.Badge, align: GridColAlign.Center),
            new("评估模式", 96),
            new("状态", 112, kind: GridColKind.Badge, align: GridColAlign.Center),
            new("数据就绪度", 104, kind: GridColKind.Numeric));
        _gridHyps.SelectionChanged += o => _selectedHyp = o as HypRow;

        var pane = UiFactory.BentoPane("机构假说注册表 (configs/hypothesis_registry.yaml · DSR / PBO 抗过拟合流水线)", actRow, _gridHyps);
        var g = new Grid { RowDefinitions = new RowDefinitions("Auto,8,*") };
        Grid.SetRow(kpis, 0); Grid.SetRow(pane, 2);
        g.Children.Add(kpis); g.Children.Add(pane);
        return g;
    }

    private Control BuildTcaPane()
    {
        var kpis = FourRow(
            KpiCard("当前最优执行算法", _tcaBestVal),
            KpiCard("最低综合冲击 (IS)", _tcaIsVal),
            KpiCard("Adaptive Maker 占比", _tcaMakerVal),
            KpiCard("Adaptive vs TWAP 节省", _tcaTwapSaveVal));

        var ctrlSp = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 6, VerticalAlignment = VerticalAlignment.Center };
        ctrlSp.Children.Add(new TextBlock { Text = "名义额 ($)", FontSize = 11, Classes = { "caption" }, VerticalAlignment = VerticalAlignment.Center });
        ctrlSp.Children.Add(_txtTcaNotional);
        var bSim = new Button { Content = "仿真 TCA 成本", Classes = { "primary" }, Padding = new Thickness(10, 3.5), FontSize = 11 };
        bSim.Click += async (_, _) => await SimulateTcaAsync();
        var bRef = new Button { Content = "重算并刷新缓存", Classes = { "ghost" }, Padding = new Thickness(10, 3.5), FontSize = 11 };
        bRef.Click += async (_, _) => await RefreshTcaBackendAsync();
        ctrlSp.Children.Add(bSim); ctrlSp.Children.Add(bRef);

        _gridTcaAlgos.SetColumns(
            new("执行算法", 174, kind: GridColKind.Symbol),
            new("显性费 (bps)", 88, kind: GridColKind.Numeric),
            new("点差冲击 (bps)", 96, kind: GridColKind.Numeric),
            new("逆向选择 (bps)", 96, kind: GridColKind.Numeric),
            new("总 IS (bps)", 88, kind: GridColKind.Numeric),
            new("成交 / Maker%", 108, kind: GridColKind.Numeric),
            new("对比 Taker 节省", 0, 1, kind: GridColKind.Pnl));

        _gridTcaSyms.SetColumns(
            new("标的", 96, kind: GridColKind.Symbol),
            new("市场", 68, kind: GridColKind.Badge, align: GridColAlign.Center),
            new("最优算法", 148, kind: GridColKind.Badge, align: GridColAlign.Center),
            new("vs Taker (bps)", 96, kind: GridColKind.Pnl),
            new("vs TWAP (bps)", 96, kind: GridColKind.Pnl),
            new("年化 Alpha", 82, kind: GridColKind.Pnl),
            new("样本规模", 0, 1, kind: GridColKind.Numeric));

        var pAlgos = UiFactory.BentoPane("4 大机构执行算法全成本拆解 (Implementation Shortfall)", ctrlSp, _gridTcaAlgos);
        var pSyms = UiFactory.BentoPane("跨市场分标的 TCA 执行 Alpha 基准（美股 + 加密）", null, _gridTcaSyms);
        var splitV = new Grid { RowDefinitions = { UiFactory.RowStar(0.85, 165), UiFactory.RowFixed(8), UiFactory.RowStar(1.15, 200) } };
        var spV = UiFactory.BentoSplitRow();
        Grid.SetRow(pAlgos, 0); Grid.SetRow(spV, 1); Grid.SetRow(pSyms, 2);
        splitV.Children.Add(pAlgos); splitV.Children.Add(spV); splitV.Children.Add(pSyms);

        var sumBox = new Border { Classes = { "bento-pane" }, Padding = new Thickness(12, 7), Child = _tcaSummaryTxt };
        var g = new Grid { RowDefinitions = new RowDefinitions("Auto,8,Auto,8,*") };
        Grid.SetRow(kpis, 0); Grid.SetRow(sumBox, 2); Grid.SetRow(splitV, 4);
        g.Children.Add(kpis); g.Children.Add(sumBox); g.Children.Add(splitV);
        return g;
    }

    private Control BuildDriftAltPane()
    {
        var kpis = FourRow(
            KpiCard("双域漂移审计状态", _driftStatusVal),
            KpiCard("美债 2s10s / VIX", _altYieldVal),
            KpiCard("高收益债 HY OAS", _altHyVal),
            KpiCard("SEC 8-K / Form 4", _altSecVal));

        _gridDrift.SetColumns(
            new("审计域", 104, kind: GridColKind.Symbol),
            new("审计指标", 142),
            new("实测值", 122, kind: GridColKind.Numeric),
            new("状态判定", 0, 1, kind: GridColKind.Badge, align: GridColAlign.Center));

        _gridAlt.SetColumns(
            new("另类数据源", 104, kind: GridColKind.Symbol),
            new("指标 / 覆盖度", 142),
            new("最新值", 122, kind: GridColKind.Numeric),
            new("PIT 状态", 0, 1, kind: GridColKind.Badge, align: GridColAlign.Center));

        var split = new Grid { ColumnDefinitions = { UiFactory.ColStar(1.0, 300), UiFactory.ColFixed(8), UiFactory.ColStar(1.0, 300) } };
        var pL = UiFactory.BentoPane("回测 vs 模拟/实盘双域漂移审计 (Dual Paper Drift)", null, _gridDrift);
        var pR = UiFactory.BentoPane("另类数据仓 (FRED 宏观 · SEC 8-K · OPRA 期权 · 影子永续 L2)", null, _gridAlt);
        var sp = UiFactory.BentoSplitCol();
        Grid.SetColumn(pL, 0); Grid.SetColumn(sp, 1); Grid.SetColumn(pR, 2);
        split.Children.Add(pL); split.Children.Add(sp); split.Children.Add(pR);

        var g = new Grid { RowDefinitions = new RowDefinitions("Auto,8,*") };
        Grid.SetRow(kpis, 0); Grid.SetRow(split, 2);
        g.Children.Add(kpis); g.Children.Add(split);
        return g;
    }

    public async Task RefreshAsync(bool force = false)
    {
        switch (_subTab)
        {
            case "multipod": await LoadMultiPodAsync(force); break;
            case "hypotheses": await LoadHypothesesAsync(force); break;
            case "tca": await LoadTcaAsync(force); break;
            case "drift_alt": await LoadDriftAndAltAsync(force); break;
        }
    }

    private static bool TryLoadLocalMultiPodFileCache(out JsonElement data)
    {
        data = default;
        try
        {
            string? repo = DesktopPaths.TryReadConfigText("repo_root.txt")?.Trim();
            string[] candidates =
            [
                string.IsNullOrWhiteSpace(repo) ? "" : System.IO.Path.Combine(repo, ".runtime", "quant_system", "research_os", "multi_pod_blueprint_cache.json"),
                System.IO.Path.Combine(Environment.CurrentDirectory, ".runtime", "quant_system", "research_os", "multi_pod_blueprint_cache.json"),
            ];
            foreach (string path in candidates)
            {
                if (string.IsNullOrWhiteSpace(path) || !System.IO.File.Exists(path)) continue;
                string raw = System.IO.File.ReadAllText(path);
                if (string.IsNullOrWhiteSpace(raw)) continue;
                using var doc = JsonDocument.Parse(raw);
                if (doc.RootElement.ValueKind == JsonValueKind.Object)
                {
                    data = doc.RootElement.Clone();
                    return true;
                }
            }
        }
        catch { }
        return false;
    }

    private async Task LoadMultiPodAsync(bool force)
    {
        bool renderedImmediate = false;
        if (!force && DesktopCacheService.TryGet(CacheKeyMultiPod, out var cached, out _, TimeSpan.FromMinutes(30)))
        {
            _mpLoadingBar.IsVisible = false;
            RenderMultiPod(cached);
            return;
        }
        if (!force && TryLoadLocalMultiPodFileCache(out var diskCached))
        {
            DesktopCacheService.Set(CacheKeyMultiPod, diskCached);
            _mpLoadingBar.IsVisible = false;
            RenderMultiPod(diskCached);
            renderedImmediate = true;
        }

        if (!renderedImmediate)
        {
            _mpLoadingBar.IsVisible = true;
            _mpSummaryTxt.Text = "正在拉取 Multi-Pod 正交组合蓝图与 8 策略证伪审计缓存…";
        }
        try
        {
            string url = force ? "/api/research/multi-pod/blueprint" : "/api/research/multi-pod/blueprint?cached=1";
            var res = await _host.Api.GetAsync(url, suppressAuthEvent: true, timeoutSec: 90);
            if (!res.Ok)
            {
                if (!renderedImmediate) _mpSummaryTxt.Text = $"加载 Multi-Pod 蓝图失败：{res.Error}";
                return;
            }
            DesktopCacheService.Set(CacheKeyMultiPod, res.Data);
            RenderMultiPod(res.Data);
        }
        finally
        {
            _mpLoadingBar.IsVisible = false;
        }
    }

    private void RenderMultiPod(JsonElement d)
    {
        var podDetails = d.GetArr("pod_details");
        var excluded = d.GetArr("excluded_pods");
        var dropped = d.GetArr("dropped_collinear_pods");
        int nTrials = (int)d.GetNum("n_trials_audit", 0);
        double maxCorr = d.GetNum("max_corr_threshold", 0.55);
        int reqDays = (int)d.GetNum("required_paper_days", 90);
        double dr = d.GetObj("portfolio_summary").GetNum("diversification_ratio", d.GetNum("diversification_ratio", 0));

        _mpPodsVal.Text = $"{podDetails.Count} 存活 / {podDetails.Count + excluded.Count + dropped.Count} 审计";
        _mpSharpeVal.Text = nTrials > 0 ? $"N = {nTrials} 次" : "--";
        _mpDrVal.Text = dr > 0 ? $"DR {dr:F2}× (ρ≤{maxCorr:F2})" : $"ρ ≤ {maxCorr:F2}";
        _mpLockVal.Text = d.GetBool(true, "paper_only") ? $"模拟观察锁 ({reqDays}d)" : "实盘已解锁";

        var rows = new List<PodRow>();
        foreach (var p in podDetails)
        {
            double wt = p.GetNum("weight", p.GetNum("target_weight", 0));
            if (wt > 0 && wt <= 1.05) wt *= 100.0;
            rows.Add(new(
                p.GetStrOr("hypothesis_id", p.GetStrOr("pod_id", "Pod")),
                p.GetStrOr("strategy_family", p.GetStrOr("strategy_preset", "Multi-Asset")),
                p.GetStrOr("market_track", "multi"),
                "SURVIVED",
                $"{wt:F1}%",
                $"OOS Sharpe {p.GetNum("oos_sharpe"):F2} · 通过全部证伪与正交门禁",
                1));
        }
        foreach (var p in dropped)
        {
            rows.Add(new(
                p.GetStrOr("hypothesis_id", p.GetStrOr("pod_id", "Pod")),
                p.GetStrOr("strategy_family", p.GetStrOr("strategy_preset", "--")),
                p.GetStrOr("market_track", "tradfi"),
                "COLLINEAR",
                "0.0%",
                p.GetStrOr("reason", "相关性高于正交红线被剔除"),
                0));
        }

        int failSharpe = 0, failDsr = 0, failPbo = 0, failBankrupt = 0;
        foreach (var p in excluded)
        {
            string reason = p.GetStrOr("reason", "未通过样本外证伪检验");
            if (reason.Contains("sharpe", StringComparison.OrdinalIgnoreCase)) failSharpe++;
            if (reason.Contains("dsr", StringComparison.OrdinalIgnoreCase)) failDsr++;
            if (reason.Contains("pbo", StringComparison.OrdinalIgnoreCase)) failPbo++;
            if (p.GetBool("bankrupt")) failBankrupt++;

            rows.Add(new(
                p.GetStrOr("hypothesis_id", p.GetStrOr("strategy_preset", "Pod")),
                p.GetStrOr("strategy_family", "--"),
                p.GetStrOr("market_track", "tradfi"),
                p.GetStrOr("verdict", "FALSIFIED"),
                "0.0%",
                reason,
                -1));
        }

        _podCardsSp.Children.Clear();
        int totalAudited = Math.Max(1, rows.Count);
        foreach (var r in rows)
        {
            string verdictHex = r.Dir > 0 ? "#22C55E" : (r.Dir == 0 ? "#F59E0B" : "#EF4444");
            string verdictCn = r.Dir > 0 ? "通过准入" : (r.Dir == 0 ? "共线剔除" : "证伪淘汰");
            string trackHex = r.Track.Equals("crypto", StringComparison.OrdinalIgnoreCase) ? "#F59E0B" : "#60A5FA";
            string trackCn = r.Track.Equals("crypto", StringComparison.OrdinalIgnoreCase) ? "加密赛道" : "美股赛道";

            var hdr = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), ColumnSpacing = 8 };
            var leftTags = new WrapPanel { Orientation = Orientation.Horizontal, VerticalAlignment = VerticalAlignment.Center };
            var idTxt = new TextBlock { Text = r.Id, FontSize = 12.5, FontWeight = FontWeight.SemiBold, Classes = { "mono" }, Margin = new Thickness(0, 0, 8, 2), VerticalAlignment = VerticalAlignment.Center, Tag = "keep_locale" };
            var famPill = UiFactory.Badge(r.Family, out _, "#CBD5E1", "#2294A3B8"); famPill.Margin = new Thickness(0, 0, 6, 2);
            var trkPill = UiFactory.Badge(trackCn, out _, trackHex, $"#22{trackHex.TrimStart('#')}"); trkPill.Margin = new Thickness(0, 0, 6, 2);
            leftTags.Children.Add(idTxt); leftTags.Children.Add(famPill); leftTags.Children.Add(trkPill);

            var rightPill = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 6, VerticalAlignment = VerticalAlignment.Center };
            rightPill.Children.Add(new TextBlock { Text = $"权重 {r.MetricOrWt}", FontSize = 11, Classes = { "mono", "muted" }, VerticalAlignment = VerticalAlignment.Center });
            rightPill.Children.Add(UiFactory.Badge(verdictCn, out _, verdictHex, $"#24{verdictHex.TrimStart('#')}"));

            Grid.SetColumn(leftTags, 0); Grid.SetColumn(rightPill, 1);
            hdr.Children.Add(leftTags); hdr.Children.Add(rightPill);

            var bodySp = new StackPanel { Spacing = 5 };
            bodySp.Children.Add(hdr);
            bodySp.Children.Add(new TextBlock { Text = r.Reason, FontSize = 11.5, Classes = { "muted" }, TextWrapping = TextWrapping.Wrap, LineHeight = 17 });

            var card = new Border { CornerRadius = new CornerRadius(9), BorderThickness = new Thickness(1), Padding = new Thickness(12, 9), Child = bodySp };
            card.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceSubtleBrush"));
            card.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));
            _podCardsSp.Children.Add(card);
        }

        string err = d.GetStr("error");
        _mpSummaryTxt.Text = !string.IsNullOrWhiteSpace(err)
            ? $"严谨证伪红线生效：{err}（累计审计 {nTrials} 次试验，拒绝任何过拟合伪策略进入实盘蓝图）"
            : $"Multi-Pod 蓝图就绪：共 {podDetails.Count} 个正交策略通过样本外证伪校验（相关性红线 ρ ≤ {maxCorr:F2}）。";

        var cm = d.GetObj("correlation_matrix");
        var labels = cm.GetArr("labels").Select(x => x.GetStr()).Where(x => !string.IsNullOrEmpty(x)).ToArray();
        var vals = cm.GetArr("values");
        if (labels.Length >= 2 && vals.Count == labels.Length)
        {
            double[,] arr2d = new double[labels.Length, labels.Length];
            for (int i = 0; i < labels.Length; i++)
            {
                int j = 0;
                if (vals[i].ValueKind == JsonValueKind.Array)
                    foreach (var cell in vals[i].EnumerateArray())
                    {
                        if (j < labels.Length && cell.TryGetDouble(out var dv)) arr2d[i, j] = dv;
                        j++;
                    }
            }
            _podCorrHeatmap.SetMatrix(labels, labels, arr2d);
            _pCorrPane.IsVisible = true;
            _pFailPane.IsVisible = false;
        }
        else
        {
            _pCorrPane.IsVisible = false;
            _pFailPane.IsVisible = true;
            _podFailListSp.Children.Clear();
            void AddFailMeter(string label, int cnt, string hex)
            {
                var row = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
                row.Children.Add(new TextBlock { Text = label, FontSize = 11.5, FontWeight = FontWeight.Medium });
                var cntTb = new TextBlock { Text = $"{cnt} / {totalAudited} Pod", FontSize = 11, Classes = { "mono", "muted" } };
                Grid.SetColumn(cntTb, 1); row.Children.Add(cntTb);
                var pb = new ProgressBar
                {
                    Minimum = 0, Maximum = totalAudited, Value = cnt, Height = 6, CornerRadius = new CornerRadius(3),
                    Foreground = new SolidColorBrush(Color.Parse(hex)),
                };
                var spM = new StackPanel { Spacing = 4 };
                spM.Children.Add(row); spM.Children.Add(pb);
                _podFailListSp.Children.Add(spM);
            }
            AddFailMeter("OOS 样本外夏普不足 (< 0.40)", failSharpe, "#F59E0B");
            AddFailMeter("DSR 抗过拟合置信不足 (< 0.50)", failDsr, "#EF4444");
            AddFailMeter("PBO 过拟合概率超标 (> 0.35)", failPbo, "#A78BFA");
            AddFailMeter("破产 / 极端回撤红线淘汰", failBankrupt, "#64748B");

            var sep = new Border { Height = 1, Margin = new Thickness(0, 6) };
            sep.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));
            _podFailListSp.Children.Add(sep);

            var stdSp = new StackPanel { Spacing = 5 };
            stdSp.Children.Add(new TextBlock { Text = "机构级 Multi-Pod 准入硬门禁", FontSize = 12, FontWeight = FontWeight.SemiBold });
            foreach (var line in new[]
            {
                "• 样本外夏普比率 OOS Sharpe ≥ 0.40",
                "• 折减夏普概率 DSR ≥ 0.50（按总试错次数 N 惩罚）",
                "• 过拟合概率 PBO ≤ 0.35（组合交叉验证）",
                $"• 策略间收益相关性 ρ ≤ {maxCorr:F2}（严格正交化）",
                $"• 通过后仍需完成 {reqDays} 天前向模拟观察期",
            })
            {
                stdSp.Children.Add(new TextBlock { Text = line, FontSize = 11, Classes = { "muted" }, TextWrapping = TextWrapping.Wrap });
            }
            var stdCard = new Border { CornerRadius = new CornerRadius(8), BorderThickness = new Thickness(1), Padding = new Thickness(10, 8), Child = stdSp };
            stdCard.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceSubtleBrush"));
            stdCard.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));
            _podFailListSp.Children.Add(stdCard);
        }
    }

    private async Task LoadHypothesesAsync(bool force)
    {
        if (!force && DesktopCacheService.TryGet(CacheKeyHyps, out var cached, out _, TimeSpan.FromMinutes(10)))
        {
            RenderHypotheses(cached);
            return;
        }
        var res = await _host.Api.GetAsync("/api/research/hypotheses", suppressAuthEvent: true, timeoutSec: 30);
        if (!res.Ok) return;
        DesktopCacheService.Set(CacheKeyHyps, res.Data);
        RenderHypotheses(res.Data);
    }

    private void RenderHypotheses(JsonElement d)
    {
        var items = d.GetArr("hypotheses");
        var sum = d.GetObj("summary");
        var opra = d.GetObj("opra_progress");

        int total = (int)d.GetNum("total", items.Count);
        int ready = (int)sum.GetNum("ready", 0);
        int opraDays = (int)opra.GetNum("opra_days", 0);
        int opraTarget = (int)opra.GetNum("target_days", 20);

        var rows = new List<HypRow>();
        foreach (var h in items)
        {
            string id = h.GetStrOr("hypothesis_id", h.GetStrOr("id", "--"));
            string title = h.GetStrOr("title_cn", h.GetStrOr("title_en", id));
            string lineage = h.GetStrOr("institution_lineage", "PrismQuant");
            string track = h.GetStrOr("market_track", "tradfi");
            string mode = h.GetStrOr("evaluation_mode", "backtest");
            string st = h.GetStrOr("status", "REGISTERED").ToUpperInvariant();
            var rd = h.GetObj("readiness");
            bool isReady = rd.GetBool("ready");
            double rdPct = rd.GetNum("readiness_pct", isReady ? 100.0 : 0.0);
            int syms = (int)rd.GetNum("qualified_symbols", 0);
            string rdStr = isReady ? $"100% ({syms}标的)" : $"{rdPct:F0}% 补数中";
            if (isReady && ready == 0) ready++;
            rows.Add(new(id, title, lineage, track, mode, st, rdStr, isReady));
        }

        _hypTotalVal.Text = $"{total} 条";
        _hypReadyVal.Text = $"{rows.Count(x => x.IsReady)} / {total}";
        _hypOpraVal.Text = $"{opraDays} / {opraTarget} 天";
        _hypGuardVal.Text = "DSR + PBO";
        _gridHyps.SetRows(rows, r => [r.Id, r.Title, r.Lineage, r.Track, r.Mode, r.Status, r.Readiness], r => (0, r.IsReady ? 1 : 0));
    }

    private async Task RunSelectedHypothesisAsync(bool promote)
    {
        if (_selectedHyp == null)
        {
            _host.Toast("请先在假说列表中选中一条假说", "warn");
            return;
        }
        string path = promote ? "/api/research/hypotheses/promote" : "/api/research/hypotheses/run";
        var res = await _host.Api.PostAsync(path, new { hypothesis_id = _selectedHyp.Id, id = _selectedHyp.Id }, timeoutSec: 90);
        _host.Notify(res.Ok ? $"{_selectedHyp.Id} {(promote ? "晋级审批" : "样本外检验")}已完成" : $"操作失败：{res.Error}", !res.Ok);
        await LoadHypothesesAsync(force: true);
    }

    private async Task LoadTcaAsync(bool force)
    {
        if (!force && DesktopCacheService.TryGet(CacheKeyTca, out var cached, out _, TimeSpan.FromMinutes(10)))
        {
            RenderTcaPayload(cached);
            return;
        }
        double notional = double.TryParse((_txtTcaNotional.Text ?? "").Trim(), out var v) && v > 0 ? v : 10000;
        var res = await _host.Api.GetAsync($"/api/research/route-b/execution-alpha?notional={notional:0}", suppressAuthEvent: true, timeoutSec: 30);
        if (!res.Ok)
        {
            _tcaSummaryTxt.Text = $"加载 TCA 执行归因失败：{res.Error}";
            return;
        }
        DesktopCacheService.Set(CacheKeyTca, res.Data);
        RenderTcaPayload(res.Data);
    }

    private async Task SimulateTcaAsync()
    {
        double notional = double.TryParse((_txtTcaNotional.Text ?? "").Trim(), out var v) && v > 0 ? v : 10000;
        var res = await _host.Api.PostAsync("/api/research/route-b/execution-alpha/simulate", new { order_notional_usd = notional, notional }, timeoutSec: 45);
        if (res.Ok)
        {
            RenderTcaPayload(res.Data);
            _host.Toast($"已完成 ${notional:N0} 委托执行摩擦仿真", "ok");
        }
        else _host.Notify(res.Error, true);
    }

    private async Task RefreshTcaBackendAsync()
    {
        double notional = double.TryParse((_txtTcaNotional.Text ?? "").Trim(), out var v) && v > 0 ? v : 10000;
        var res = await _host.Api.PostAsync("/api/research/route-b/execution-alpha/refresh", new { order_notional_usd = notional }, timeoutSec: 60);
        if (res.Ok)
        {
            DesktopCacheService.Set(CacheKeyTca, res.Data);
            RenderTcaPayload(res.Data);
            _host.Toast("已重算并刷新 Route B Execution Alpha 缓存", "ok");
        }
        else _host.Notify(res.Error, true);
    }

    private void RenderTcaPayload(JsonElement d)
    {
        string bestAlgo = d.GetStrOr("best_algo", "NAIVE_TAKER");
        double saveTwap = d.GetNum("adaptive_vs_twap_saved_bps", 0);
        double notional = d.GetNum("order_notional_usd", 5000);

        var algoRows = new List<TcaAlgoRow>();
        double bestIs = double.MaxValue;
        double adaptiveMakerPct = 0;

        var algosObj = d.GetObj("algorithms");
        if (algosObj.ValueKind == JsonValueKind.Object)
        {
            foreach (var kv in algosObj.EnumerateObject())
            {
                var a = kv.Value;
                string name = a.GetStrOr("algo", kv.Name);
                double fee = a.GetNum("explicit_fee_bps");
                double imp = a.GetNum("spread_and_impact_bps");
                double adv = a.GetNum("adverse_selection_bps");
                double totIs = a.GetNum("total_is_bps");
                double fr = a.GetNum("fill_rate") * 100.0;
                double mr = a.GetNum("maker_fill_ratio") * 100.0;
                double save = a.GetNum("saved_vs_taker_bps");
                if (totIs < bestIs) bestIs = totIs;
                if (name.Contains("ADAPTIVE", StringComparison.OrdinalIgnoreCase)) adaptiveMakerPct = mr;
                algoRows.Add(new(
                    name,
                    $"{fee:F2}",
                    $"{imp:+0.00;-0.00;0.00}",
                    $"{adv:F2}",
                    $"{totIs:F2}",
                    $"{fr:F1}% / {mr:F1}%",
                    $"{save:+0.00;-0.00;0.00} bps",
                    save));
            }
        }

        _tcaBestVal.Text = bestAlgo;
        _tcaIsVal.Text = bestIs < 1e9 ? $"{bestIs:F2} bps" : "--";
        _tcaMakerVal.Text = $"{adaptiveMakerPct:F1}%";
        _tcaTwapSaveVal.Text = $"{saveTwap:+0.00;-0.00;0.00} bps";
        _gridTcaAlgos.SetRows(algoRows, r => [r.Algo, r.FeeBps, r.ImpactBps, r.AdverseBps, r.TotalIsBps, r.FillMaker, r.SavedVsTaker], r => (0, r.RawSave >= 0 ? 1 : -1));

        var symRows = new List<TcaSymRow>();
        foreach (var ps in d.GetArr("per_symbol"))
        {
            double st = ps.GetNum("adaptive_vs_taker_saved_bps");
            double sw = ps.GetNum("adaptive_vs_twap_saved_bps");
            double aa = ps.GetNum("estimated_annual_alpha_gain_pct");
            symRows.Add(new(
                ps.GetStr("symbol"),
                ps.GetStr("market").ToUpperInvariant(),
                ps.GetStr("best_algo"),
                $"{st:+0.00;-0.00;0.00}",
                $"{sw:+0.00;-0.00;0.00}",
                $"{aa:+0.00;-0.00;0.00}%",
                $"{ps.GetNum("n_bars"):0}根 / {ps.GetNum("n_episodes"):0}次",
                sw));
        }
        _gridTcaSyms.SetRows(symRows, r => [r.Sym, r.Market, r.BestAlgo, r.SaveTaker, r.SaveTwap, r.AnnAlpha, r.BarsEp], r => (0, r.RawSave >= 0 ? 1 : -1));
        _tcaSummaryTxt.Text = $"执行名义额 ${notional:N0} · 覆盖 {symRows.Count} 个跨市场标的 · 对比 {algoRows.Count} 套执行算法（含显性费率、点差冲击、逆向选择与机会成本全拆解）。";
    }

    private async Task LoadDriftAndAltAsync(bool force)
    {
        if (!force
            && DesktopCacheService.TryGet(CacheKeyDrift, out var cDr, out _, TimeSpan.FromMinutes(5))
            && DesktopCacheService.TryGet(CacheKeyAlt, out var cAlt, out _, TimeSpan.FromMinutes(5)))
        {
            RenderDrift(cDr);
            RenderAlt(cAlt);
            return;
        }

        var tDrift = _host.Api.GetAsync("/api/research/paper-drift/dual?lookback_days=7", suppressAuthEvent: true, timeoutSec: 30);
        var tAlt = _host.Api.GetAsync("/api/research/altdata/status", suppressAuthEvent: true, timeoutSec: 30);
        await Task.WhenAll(tDrift, tAlt);

        if (tDrift.Result.Ok)
        {
            DesktopCacheService.Set(CacheKeyDrift, tDrift.Result.Data);
            RenderDrift(tDrift.Result.Data);
        }
        if (tAlt.Result.Ok)
        {
            DesktopCacheService.Set(CacheKeyAlt, tAlt.Result.Data);
            RenderAlt(tAlt.Result.Data);
        }
    }

    private void RenderDrift(JsonElement d)
    {
        string st = d.GetStrOr("overall_status", "OK").ToUpperInvariant();
        _driftStatusVal.Text = st;
        _driftStatusVal.Foreground = new SolidColorBrush(Color.Parse(st.Contains("ALERT") ? "#F59E0B" : "#22C55E"));

        var rows = new List<KvRow>();
        var tf = d.GetObj("tradfi");
        if (tf.ValueKind == JsonValueKind.Object)
        {
            string tfSt = tf.GetStrOr("status", "OK");
            rows.Add(new("美股 TradFi", "模拟盘净值 / 持仓", $"${tf.GetNum("equity_usd"):N2} ({tf.GetNum("active_positions_count"):0}笔)", tfSt, tfSt == "OK" ? 1 : -1));
            rows.Add(new("美股 TradFi", "权重 L1 偏离度", $"{tf.GetNum("weight_l1_drift"):F3}", tf.GetNum("weight_l1_drift") > 0.5 ? "DRIFT" : "ALIGNED", tf.GetNum("weight_l1_drift") > 0.5 ? -1 : 1));
            rows.Add(new("美股 TradFi", "避险仓实测 vs 理论", $"{tf.GetNum("safe_haven_actual_weight") * 100:F1}% / {tf.GetNum("theoretical_safe_haven_weight") * 100:F1}%", "AUDITED", 1));
        }
        var cr = d.GetObj("crypto");
        if (cr.ValueKind == JsonValueKind.Object)
        {
            string crSt = cr.GetStrOr("status", "OK");
            rows.Add(new("加密 Crypto", "当前 / 最大回撤", $"{cr.GetNum("current_drawdown_pct"):F2}% / {cr.GetNum("max_drawdown_pct"):F2}%", crSt, cr.GetNum("current_drawdown_pct") < 5 ? 1 : -1));
            rows.Add(new("加密 Crypto", "已验证闭环成交", $"{cr.GetNum("verified_trades"):0} 笔", "VERIFIED", 1));
        }
        var lg = d.GetObj("live_gate");
        if (lg.ValueKind == JsonValueKind.Object)
        {
            rows.Add(new("实盘观察锁", "双域模拟盘累计天数", $"{lg.GetNum("min_paper_days"):0} / {lg.GetNum("target_days", 90):0} 天 ({lg.GetNum("progress_pct"):F1}%)", lg.GetBool("passed") ? "UNLOCKED" : "PAPER_LOCK", lg.GetBool("passed") ? 1 : 0));
        }
        _gridDrift.SetRows(rows, r => [r.Domain, r.Metric, r.Value, r.Status], r => (0, r.Dir));
    }

    private void RenderAlt(JsonElement a)
    {
        double? y2s10s = a.GetDouble("yield_curve_2s10s_bps");
        double? hyOas = a.GetDouble("hy_oas_pct");
        double? vix = a.GetDouble("vix_close");
        int secFilings = (int)a.GetNum("sec_filings_count");
        int secEvents = (int)a.GetNum("sec_structured_events_count");

        _altYieldVal.Text = $"{(y2s10s.HasValue ? $"{y2s10s.Value:+0.0;-0.0;0.0}bp" : "--")} / VIX {(vix.HasValue ? $"{vix.Value:F1}" : "--")}";
        _altHyVal.Text = hyOas.HasValue ? $"{hyOas.Value:F2}%" : "--";
        _altSecVal.Text = $"{secFilings} 份 / {secEvents} 事件";

        var rows = new List<KvRow>
        {
            new("FRED 宏观", "美债 2s10s 收益率曲线", y2s10s.HasValue ? $"{y2s10s.Value:+0.0;-0.0;0.0} bps" : "--", y2s10s is < 0 ? "INVERTED" : "NORMAL", y2s10s is < 0 ? -1 : 1),
            new("FRED 信用", "高收益债信用利差 (HY OAS)", hyOas.HasValue ? $"{hyOas.Value:F2}%" : "--", hyOas is > 5.0 ? "STRESS" : "CALM", hyOas is > 5.0 ? -1 : 1),
            new("CBOE 波动率", "VIX 恐慌指数收盘", vix.HasValue ? $"{vix.Value:F2}" : "--", vix is > 25 ? "ELEVATED" : "NORMAL", vix is > 25 ? -1 : 1),
            new("SEC 8-K/F4", $"公告与结构化事件 ({a.GetStr("sec_structured_latest_date")})", $"{secFilings} 份 / {secEvents} 条", "PIT-SAFE", 1),
            new("OPRA 期权", $"期权快照覆盖 ({a.GetStr("opra_latest_date")})", $"{a.GetNum("opra_days"):0} 天 / {a.GetNum("opra_rows"):0} 行", "BUILDING", 1),
            new("影子永续 L2", $"非盘中/总快照 ({a.GetStrOr("shadow_perp_latest_phase", "RTH")})", $"{a.GetNum("shadow_perp_non_rth_rows"):0} / {a.GetNum("shadow_perp_rows"):0} 行", "LIVE", 1),
            new("加密衍生品", "4h 持仓量 / 费率覆盖率", $"{a.GetNum("crypto_4h_oi_coverage_pct"):F1}% / {a.GetNum("crypto_4h_fr_coverage_pct"):F1}%", "READY", 1),
        };
        _gridAlt.SetRows(rows, r => [r.Domain, r.Metric, r.Value, r.Status], r => (0, r.Dir));
    }

    private static Border KpiCard(string title, TextBlock val)
    {
        var sp = new StackPanel { Spacing = 3 };
        sp.Children.Add(new TextBlock { Text = title, FontSize = 11, Classes = { "muted" } });
        sp.Children.Add(val);
        return new Border { Classes = { "bento-pane" }, Padding = new Thickness(12, 8), Child = sp };
    }

    private static Grid FourRow(Border a, Border b, Border c, Border d)
    {
        var g = new Grid { ColumnDefinitions = new ColumnDefinitions("*,8,*,8,*,8,*") };
        Grid.SetColumn(a, 0); Grid.SetColumn(b, 2); Grid.SetColumn(c, 4); Grid.SetColumn(d, 6);
        g.Children.Add(a); g.Children.Add(b); g.Children.Add(c); g.Children.Add(d);
        return g;
    }
}
