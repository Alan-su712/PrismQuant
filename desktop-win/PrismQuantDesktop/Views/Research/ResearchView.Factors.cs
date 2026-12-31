using System.Text.Json;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Layout;
using Avalonia.Media;
using PrismQuantDesktop.Controls;
using PrismQuantDesktop.Dialogs;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Views;

public sealed partial class ResearchView
{
    private const int FactorHorizon = BackgroundWarmupService.FactorHorizon;
    private int _factorVersion, _libraryVersion, _correlationVersion;
    private bool _writingFactor;
    private readonly TextBox _txtFacName = UiFactory.MakeInput("因子名称", 148);
    private readonly TextBox _txtFacFormula = UiFactory.MakeInput("输入公式", mono: true);
    private readonly TextBlock _txtFacDiag = new() { FontSize = UiScale.Caption, Classes = { "muted" },
        VerticalAlignment = VerticalAlignment.Center, TextTrimming = TextTrimming.CharacterEllipsis };
    private readonly TextBlock _facCompassScore = KpiVal(), _facVerdict = KpiSub();
    private readonly TextBlock _facM_Ic = KpiSub(), _facM_RankIc = KpiVal(), _facM_Icir = KpiVal(), _facM_Neff = KpiSub();
    private readonly TextBlock _facM_HitSpread = KpiSub(), _facM_LsBps = KpiVal();
    private readonly LineChartControl _facChart = new() { EmptyText = "暂无滚动样本" };
    private readonly SkiaRadarChart _facRadar = new();
    private readonly SkiaMatrixHeatmap _facCorrMatrix = new() { CorrelationMode = true, EmptyText = "选择相关性检验以比较当前公式与内置因子" };
    private readonly SkiaHistogramChart _facQHist = new() { ValueSuffix = "bp", EmptyText = "暂无分组结果" };
    private readonly SkiaHistogramChart _facDistHist = new() { UseSignColor = false, ShowBarValues = false, EmptyText = "暂无分布" };
    private readonly SkiaHistogramChart _facAcfChart = new() { EmptyText = "暂无自相关序列" };
    private readonly SkiaMarketGrid _gridSavedFac = new() { HeaderHeight = 26, FitRowHeight = 28, CellPadding = 8,
        EmptyText = "尚未载入因子库", CellTip = (item, _) => item is SavedFacRow r ? $"{r.Name}\n{r.Formula}" : null };
    private readonly SkiaMarketGrid _facRegimes = Table(), _facGroups = Table(), _facPeers = Table(),
        _facStats = Table(), _facLifecycle = Table(), _facRisk = Table();
    private readonly TextBlock _facDescription = new() { FontSize = UiScale.Caption, MaxLines = 2, TextTrimming = TextTrimming.CharacterEllipsis, TextWrapping = TextWrapping.Wrap, Margin = new Thickness(12, 4, 12, 10) };
    private readonly TextBlock _factorComparison = new() { Classes = { "muted" }, TextWrapping = TextWrapping.Wrap, Margin = new Thickness(8, 4) };
    private readonly Button _deleteFactor = new() { Content = "删除", Classes = { "ghost" }, IsEnabled = false };
    private readonly ContentControl _factorReports = new() { HorizontalContentAlignment = HorizontalAlignment.Stretch,
        VerticalContentAlignment = VerticalAlignment.Stretch };
    private readonly Dictionary<string, Control> _factorPages = [];
    private WorkspaceTabs _factorTabs = null!;
    private bool _cumulativeFactor;

    private static SkiaMarketGrid Table() => new() { HeaderHeight = 26, FitRowHeight = 27, CellPadding = 8, EmptyText = "无可用样本" };

    private Control BuildFactorPane()
    {
        var run = new Button { Content = "评测因子", Classes = { "primary" } };
        var correlate = new Button { Content = "相关性检验", Classes = { "ghost" } };
        var save = new Button { Content = "保存入库", Classes = { "ghost" } };
        var check = new Button { Content = "稳健性检验", Classes = { "ghost" } };
        check.Click += (_, _) =>
        {
            if (_host.PrivacyMasked || !ResearchCurrent || string.IsNullOrWhiteSpace(_txtFacFormula.Text)) return;
            _rigorPanel.SetSample(_txtFacFormula.Text, Market, Interval);
            SwitchTab("rigor");
        };
        run.Click += async (_, _) => await EvaluateFactorAsync(true);
        save.Click += async (_, _) => await SaveFactorAsync();
        correlate.Click += async (_, _) => { SelectFactorPage("correlation"); await CheckFactorCorrAsync(); };
        _txtFacFormula.Text = FactorPresets[0].Formula;
        _txtFacFormula.PropertyChanged += (_, e) => { if (e.Property == TextBox.TextProperty) ClearFactor(); };
        var fields = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto,Auto,Auto,Auto,Auto"), ColumnSpacing = UiScale.Gap };
        foreach (var item in new Control[] { _txtFacFormula, run, correlate, check, _txtFacName, save })
        {
            Grid.SetColumn(item, fields.Children.Count);
            fields.Children.Add(item);
        }
        var metrics = UiFactory.KpiStrip(
            UiFactory.KpiGlassCard("秩相关系数", _facM_RankIc, _facM_Ic),
            UiFactory.KpiGlassCard("秩相关信息比率", _facM_Icir, _facM_Neff),
            UiFactory.KpiGlassCard("五分位收益差 · 高减低 · 基点", _facM_LsBps, _facM_HitSpread),
            UiFactory.KpiGlassCard("六维评分 · 满分 100", _facCompassScore, _facVerdict));

        var rolling = new Button { Content = "滚动", Classes = { "apple-seg-active" } };
        var cumulative = new Button { Content = "累计", Classes = { "apple-seg" } };
        void Chart(bool sum)
        {
            _cumulativeFactor = sum;
            UiFactory.SetExclusiveClass(rolling, "apple-seg-active", "apple-seg", !sum);
            UiFactory.SetExclusiveClass(cumulative, "apple-seg-active", "apple-seg", sum);
            RenderFactorCurve();
        }
        rolling.Click += (_, _) => Chart(false);
        cumulative.Click += (_, _) => Chart(true);
        var chartActions = new StackPanel { Orientation = Orientation.Horizontal, Children = { rolling, cumulative } };
        _facRegimes.SetColumns(new("市场状态", 0, 1.35f), new("样本数", 0, 1, GridColKind.Numeric),
            new("相关系数", 0, 1, GridColKind.Pnl), new("秩相关系数", 0, 1, GridColKind.Pnl));
        _facGroups.SetColumns(new("组别"), new("样本数", kind: GridColKind.Numeric), new("区间下界", kind: GridColKind.Numeric),
            new("区间上界", kind: GridColKind.Numeric), new("收益 · 基点", kind: GridColKind.Pnl), new("上涨率", kind: GridColKind.Numeric));
        _facPeers.SetColumns(new("库内因子", 0, 2), new("相关系数", 0, 1, GridColKind.Pnl));
        foreach (var table in new[] { _facStats, _facRisk, _facLifecycle })
            table.SetColumns(new("指标", 0, 1.25f), new("结果", 0, 1, GridColKind.Numeric));
        _factorPages["rolling"] = SplitReport(UiFactory.BentoPane("秩相关系数", chartActions, _facChart), _facRegimes);
        _factorPages["groups"] = SplitReport(UiFactory.BentoPane("分组平均收益与上涨率", _facQHist), _facGroups);
        _factorPages["distribution"] = SideBySide(SplitReport(UiFactory.BentoPane("因子分布", _facDistHist),
            UiFactory.BentoPane("自相关衰减", _facAcfChart), 1), UiFactory.BentoPane("分位数与分布漂移", _facStats), 1.6);
        _factorPages["risk"] = SideBySide(UiFactory.BentoPane("效力与衰减", _facLifecycle), UiFactory.BentoPane("换手与风险", _facRisk), 1);
        _factorPages["correlation"] = SideBySide(_facCorrMatrix, Rows("Auto,*", _factorComparison, UiFactory.BentoPane("同类因子", _facPeers)), 1.35);
        _factorTabs = new WorkspaceTabs([("rolling", "预测能力"), ("groups", "五分组"), ("distribution", "分布与漂移"),
            ("risk", "衰减与风险"), ("correlation", "相关性")], "rolling", SelectFactorPage);
        SelectFactorPage("rolling");

        _gridSavedFac.SetColumns(new("名称", 0, 1, GridColKind.Symbol), new("来源", 76));
        _gridSavedFac.SelectionChanged += row => _deleteFactor.IsEnabled = row is SavedFacRow { Stored: true } && !_writingFactor;
        _gridSavedFac.RowDoubleClicked += async item =>
        {
            if (item is not SavedFacRow row) return;
            _txtFacName.Text = row.Name;
            _txtFacFormula.Text = _txtSimFormula.Text = row.Formula;
            await EvaluateFactorAsync(true);
        };
        _deleteFactor.Click += async (_, _) => await DeleteSavedFactorAsync();
        var library = UiFactory.BentoPane("因子库 · 双击评测", _deleteFactor, _gridSavedFac);
        var score = Rows("*,Auto", _facRadar, _facDescription);
        var right = SplitReport(UiFactory.BentoPane("六维评分", score), library, 1.15);
        var status = new Border { Child = _txtFacDiag, CornerRadius = UiScale.Medium, Padding = UiScale.ButtonPadding,
            [!Border.BackgroundProperty] = UiFactory.DynRes("SurfaceGroupBrush") };
        ClearFactor();
        return Rows("Auto,Auto,Auto,*", new Border { Classes = { "toolbar" }, Child = fields }, metrics, status,
            SideBySide(Rows("Auto,*", _factorTabs, _factorReports), right, 2.25));
    }

    private void SelectFactorPage(string key)
    {
        _factorTabs.Select(key);
        _factorReports.Content = _factorPages[key];
        MotionEngine.PlayTabCrossFade(_factorPages[key]);
    }

    private void ClearFactor()
    {
        _factorVersion++;
        _correlationVersion++;
        _lastFacEval = null;
        _facCorrMatrix.SetMatrix([], [], new double[0, 0]);
        _facChart.SetData([]);
        _facQHist.SetBars([]);
        _facAcfChart.SetBars([]);
        _facDistHist.SetBars([]);
        foreach (var grid in new[] { _facRegimes, _facGroups, _facStats, _facLifecycle, _facRisk, _facPeers }) grid.Clear();
        foreach (var value in new[] { _facCompassScore, _facM_RankIc, _facM_Icir, _facM_LsBps }) value.Text = "--";
        _facM_Ic.Text = _facM_Neff.Text = _facVerdict.Text = _facM_HitSpread.Text = _facDescription.Text = "";
        ToolTip.SetTip(_facM_HitSpread, null);
        _facRadar.SetData([]);
        _txtFacDiag.Text = "选择因子或输入公式后评测";
        _factorComparison.Text = "点击相关性检验，与内置因子对比";
        ToolTip.SetTip(_facDescription, null);
        ToolTip.SetTip(_txtFacDiag, null);
    }

    private bool MatchesSample(JsonElement data) => SameSample(data, Market, Symbol, Interval);

    private static bool SameSample(JsonElement data, string market, string symbol, string interval)
    {
        var meta = data.GetObj("data_meta");
        bool Same(string key, string expected)
        {
            string a = data.GetStr(key), b = meta.GetStr(key);
            // 状态模型按市场大类拟合，样本元数据必须精确匹配所选股票池或币种池。
            if (key == "market" && b == expected && data.GetStr("current_regime").Length > 0 &&
                (expected, a) is ("tradfi_50", "tradfi") or ("crypto_broad", "crypto")) return true;
            return (a == expected || b == expected) && (a.Length == 0 || a == expected) && (b.Length == 0 || b == expected);
        }
        return MarketChannel.Confirmed(data, "ok") && Same("symbol", symbol) && Same("interval", interval) && Same("market", market);
    }

    private static bool Synthetic(JsonElement data)
    {
        var meta = data.GetObj("data_meta");
        return meta.GetBool("is_synthetic_fallback") || meta.GetStr("source").Contains("offline_deterministic_benchmark");
    }

    private bool MatchesFactor(JsonElement data) => MatchesSample(data) && data.GetStr("formula") == _txtFacFormula.Text?.Trim()
        && data.GetDouble("forward_horizon") == FactorHorizon && data.GetObj("metrics").GetDouble("rank_ic").HasValue;

    private async Task EvaluateFactorAsync(bool force)
    {
        string formula = _txtFacFormula.Text?.Trim() ?? "";
        ClearFactor();
        if (formula.Length == 0) return;
        int version = _factorVersion;
        long session = DesktopCacheService.SessionVersion;
        string market = Market, symbol = Symbol, interval = Interval;
        int limit = Limit;
        string key = BackgroundWarmupService.ResearchFacKey(market, symbol, interval, limit, formula, FactorHorizon);
        if (!force && DesktopCacheService.TryGet(key, out var cached, out var saved, TimeSpan.FromMinutes(15))
            && saved <= DateTime.UtcNow && MatchesFactor(cached) && !Synthetic(cached))
        {
            RenderFactorEval(cached, $"缓存 {saved.AtDisplayZone():HH:mm}  ·  ");
            return;
        }
        _txtFacDiag.Text = $"正在评测 {symbol}，前瞻 {FactorHorizon} 期…";
        await WithLoaderAsync("计算因子表现…", async () =>
        {
            var result = await _host.Api.PostAsync("/api/research/factor/evaluate",
                new { market, symbol, interval, formula, limit, forward_horizon = FactorHorizon }, timeoutSec: 120);
            if (version != _factorVersion || session != DesktopCacheService.SessionVersion) return;
            if (!result.Ok || !MatchesFactor(result.Data))
            {
                _txtFacDiag.Text = result.Ok ? "样本、公式或前瞻期不匹配，请重新评测。" : "评测失败，请检查公式和可用样本。";
                return;
            }
            if (!Synthetic(result.Data)) DesktopCacheService.SetForSession(key, result.Data, session);
            RenderFactorEval(result.Data, "");
        }, _facChart);
    }

    private static string Metric(JsonElement item, string field, string format = "0.000", string unit = "") =>
        item.GetDouble(field) is double x ? x.ToString(format, System.Globalization.CultureInfo.InvariantCulture) + unit : "—";

    private void RenderFactorCurve()
    {
        var points = _lastFacEval?.GetArr("rolling_ic") ?? [];
        SetResearchChart(_facChart, points, _cumulativeFactor
            ? ("cum_rank_ic", "累计秩相关", "#418AFF") : ("rank_ic", "滚动秩相关", "#418AFF"));
    }

    private void RenderFactorEval(JsonElement data, string prefix)
    {
        _lastFacEval = data;
        var metrics = data.GetObj("metrics");
        var compass = data.GetObj("compass");
        var rec = data.GetObj("recommendation");
        var life = data.GetObj("lifecycle");
        var risk = data.GetObj("risk_layer");
        var peers = data.GetObj("correlation_profile");
        var meta = data.GetObj("data_meta");
        string source = Synthetic(data) ? "合成样本，仅供演示" : meta.GetStrOr("source", "来源未标明");
        _txtFacDiag.Text = $"{prefix}{Symbol}  ·  {Interval}  ·  前瞻 {FactorHorizon} 期  ·  有效样本 {Metric(data, "sample_count", "N0")}  ·  {source}";
        ToolTip.SetTip(_txtFacDiag, _txtFacDiag.Text);
        _facM_Ic.Text = $"线性相关  {Metric(metrics, "ic", "0.0000")}";
        _facM_RankIc.Text = Metric(metrics, "rank_ic", "0.0000");
        _facM_Icir.Text = Metric(metrics, "rank_icir");
        _facM_Neff.Text = $"有效样本 {Metric(metrics, "neff_samples", "0.0")}   t {Metric(metrics, "neff_t_stat", "0.00")}";
        string direction = data.GetStr("direction") switch { "negative" => "低减高", "positive" => "高减低", _ => "分组" };
        string reviewed = Metric(metrics, "top_bottom_spread_bps", "0.00");
        string hit = Metric(metrics, "q5_q1_hit_spread_pct", "0.0");
        _facM_LsBps.Text = Metric(metrics, "raw_top_bottom_spread_bps", "0.00");
        _facM_HitSpread.Text = $"回顾{direction} {reviewed}  ·  上涨率差 {hit} 点";
        ToolTip.SetTip(_facM_HitSpread, $"按全样本选取方向后，分组收益差 {reviewed} 基点，上涨率差 {hit} 个百分点。");
        _facCompassScore.Text = Metric(compass, "score", "0.0");
        _facVerdict.Text = compass.GetStrOr("verdict_cn", "暂无结论");
        _facDescription.Text = Synthetic(data) ? "合成样本仅用于验证计算流程。" : rec.GetStrOr("action_label_cn", "暂无研究建议");
        ToolTip.SetTip(_facDescription, Synthetic(data) ? null : rec.GetStr("summary_cn"));
        _facRadar.SetData(compass.GetArr("axes").Where(p => p.GetDouble("score").HasValue)
            .Select(p => new RadarAxisItem(p.GetStr("label_cn", "key"), p.GetNum("score"))), compass.GetNum("score"));
        RenderFactorCurve();
        _facRegimes.SetRows(data.GetArr("regime_ic"), p => [RegimeNameCn(p.GetStr("regime")), Metric(p, "count", "0"),
            Metric(p, "ic", "0.0000"), Metric(p, "rank_ic", "0.0000")]);
        var groups = data.GetArr("quantiles");
        _facGroups.SetRows(groups, p => [p.GetStr("bucket"), Metric(p, "count", "0"), Metric(p, "range_low"),
            Metric(p, "range_high"), Metric(p, "mean_ret_bps", "0.00"), Metric(p, "win_rate_pct", "0.0", "%")]);
        var complete = groups.Where(p => p.GetDouble("mean_ret_bps").HasValue && p.GetDouble("win_rate_pct").HasValue).ToList();
        _facQHist.SetBarsWithOverlay(complete.Select(p => new HistogramBar(p.GetStr("bucket"), p.GetNum("mean_ret_bps"))),
            complete.Select(p => p.GetNum("win_rate_pct")), Color.Parse("#F59E0B"), "上涨率", "bp", "%", true);
        _facPeers.SetRows(peers.GetArr("peers"), p => [p.GetStr("name_cn", "id"), Metric(p, "corr", "0.0000")]);

        static void RowsOf(SkiaMarketGrid grid, params (string Name, string Value)[] rows) =>
            grid.SetRows(rows, row => [row.Name, row.Value]);
        RowsOf(_facLifecycle, ("阶段", life.GetStrOr("stage_label_cn", "—")),
            ("早段参考方向", life.GetStr("reference_direction") switch { "positive" => "高减低", "negative" => "低减高", _ => "—" }),
            ("早期秩相关", Metric(life, "early_rank_ic")), ("近期秩相关", Metric(life, "recent_rank_ic")),
            ("尾段秩相关", Metric(life, "tail_recent_rank_ic")), ("衰减比", Metric(life, "decay_ratio")),
            ("半衰期", Metric(life, "half_life_bars", "0.0", " 期")), ("正向占比", Metric(life, "positive_rolling_pct", "0.0", "%")),
            ("方向一致率", Metric(metrics, "sign_agreement_pct", "0.0", "%")), ("分层单调性", Metric(metrics, "monotonicity")),
            ("上涨率单调性", Metric(metrics, "hit_rate_monotonicity")), ("自相关", Metric(metrics, "autocorr")));
        RowsOf(_facRisk, ("预计换手", Metric(risk, "estimated_turnover_pct", "0.0", "%")),
            ("盈亏平衡成本", Metric(risk, "break_even_cost_bps", "0.00", " bp")),
            ("信息系数最大回撤", Metric(risk, "max_ic_drawdown")), ("尾部峰度", Metric(risk, "tail_kurtosis")),
            ("最弱状态", RegimeNameCn(risk.GetStr("worst_regime"))), ("最弱状态相关性", Metric(risk, "worst_regime_ic")),
            ("库内最大绝对相关性", Metric(peers, "max_abs_corr")), ("正交度", Metric(peers, "orthogonality_score", "0.0")),
            ("样本外保留率", Metric(rec, "is_oos_retention_pct", "0.0", "%")), ("多重检验次数", Metric(rec, "multiple_testing_trials", "0")),
            ("修正置信度估计", Metric(rec, "dsr_proxy_pct", "0.0", "%")), ("综合推荐分", Metric(rec, "quality_score", "0.0")));
        RenderDistribution(data.GetObj("distribution_audit"));
    }

    private void RenderDistribution(JsonElement distribution)
    {
        var stats = distribution.GetObj("stats");
        var psi = distribution.GetObj("psi");
        var decay = distribution.GetObj("persistence");
        var pairs = new List<(string Label, string Value)>
        {
            ("中位数", Metric(stats, "p50")), ("均值", Metric(stats, "mean")), ("标准差", Metric(stats, "std")),
            ("偏度", Metric(stats, "skewness")), ("超额峰度", Metric(stats, "excess_kurtosis")),
            ("漂移中位数", Metric(psi, "psi_median")), ("漂移最大值", Metric(psi, "psi_max")),
            ("半衰期", Metric(decay, "half_life_bars", "0.0", " 期")),
        };
        foreach (var key in new[] { "p01", "p05", "p25", "p75", "p95", "p99" })
            pairs.Add((key.ToUpperInvariant(), Metric(stats, key)));
        foreach (var segment in psi.GetArr("series"))
            pairs.Add(($"分段漂移  {segment.GetStr("segment")}", Metric(segment, "psi")));
        _facStats.SetRows(pairs, p => [p.Label, p.Value]);

        static bool Numeric(JsonElement x) => x.ValueKind == JsonValueKind.Number && x.TryGetDouble(out double v) && double.IsFinite(v);
        var hist = distribution.GetObj("histogram");
        var counts = hist.GetArr("counts");
        var edges = hist.GetArr("edges");
        if (counts.Count > 0 && edges.Count == counts.Count + 1 && counts.All(Numeric) && edges.All(Numeric))
        {
            var bars = counts.Select((count, i) => new HistogramBar(edges[i].GetDouble().ToString("0.00"),
                count.GetDouble(), null, Color.Parse("#418AFF")));
            if (stats.GetDouble("p50") is double median)
            {
                int bin = Math.Clamp(edges.FindLastIndex(v => v.GetDouble() <= median), 0, counts.Count - 1);
                _facDistHist.SetDistribution(bars, bin, $"中位数 {median:0.00}");
            }
            else _facDistHist.SetBars(bars);
        }
        var acf = decay.GetArr("acf");
        var lags = decay.GetArr("lags");
        if (acf.Count > 0 && acf.Count == lags.Count && lags.All(Numeric) && acf.All(Numeric))
            _facAcfChart.SetDecayLine(lags.Select((lag, i) => new HistogramBar($"{lag.GetDouble():0}期", acf[i].GetDouble())),
                .5, "0.50");
    }

    private async Task LoadSavedFactorsAsync(bool force)
    {
        if (!force && _savedFacLoaded) return;
        int version = ++_libraryVersion;
        var response = await _host.Api.GetAsync("/api/research/saved-runs", suppressAuthEvent: true, timeoutSec: 15);
        if (version != _libraryVersion) return;
        _savedFacLoaded = response.Ok && response.Data.GetBool("ok", true);
        var rows = new List<SavedFacRow>();
        if (_savedFacLoaded)
        {
            foreach (var run in response.Data.GetArr("runs", "items"))
            {
                string id = run.GetStr("run_id", "id"), formula = run.GetStr("formula").Trim();
                if (id.Length > 0 && formula.Length > 0)
                    rows.Add(new SavedFacRow(id, run.GetStrOr("name", id), formula, true));
            }
        }
        foreach (var (name, formula) in FactorPresets)
            rows.Add(new SavedFacRow("", name, formula, false));
        _gridSavedFac.SetRows(rows, row => [row.Name, row.Stored ? "已保存" : "内置"]);
        _deleteFactor.IsEnabled = _gridSavedFac.SelectedItem is SavedFacRow { Stored: true } && !_writingFactor;
    }

    private async Task SaveFactorAsync()
    {
        if (_writingFactor) return;
        string formula = _txtFacFormula.Text?.Trim() ?? "";
        string name = string.IsNullOrWhiteSpace(_txtFacName.Text) ? $"因子_{DateTime.Now:HHmmss}" : _txtFacName.Text.Trim();
        if (formula.Length is 0 or > 2000 || name.Length > 80) { _host.Notify("请检查因子名称和公式长度", true); return; }
        string market = Market == "tradfi_50" ? "tradfi" : Market, symbol = Symbol, interval = Interval;
        var payload = new Dictionary<string, object>
        {
            ["name"] = name, ["formula"] = formula, ["market"] = market, ["symbol"] = symbol,
            ["interval"] = interval, ["forward_horizon"] = FactorHorizon,
        };
        if (_lastFacEval is JsonElement data && MatchesFactor(data) && !Synthetic(data))
        {
            payload["metrics"] = data.GetObj("metrics");
            var compass = data.GetObj("compass");
            if (compass.GetDouble("score") is double score) payload["compass_score"] = score;
            payload["verdict"] = compass.GetStr("verdict");
            payload["verdict_cn"] = compass.GetStr("verdict_cn");
        }
        _writingFactor = true;
        _deleteFactor.IsEnabled = false;
        try
        {
            var response = await _host.Api.PostAsync("/api/research/factor/save", payload);
            var entry = response.Data.GetObj("entry");
            bool saved = response.Ok && MarketChannel.Confirmed(response.Data, "ok") && entry.GetStr("run_id").Length > 0
                && entry.GetStr("name") == name && entry.GetStr("formula") == formula && entry.GetStr("symbol") == symbol
                && entry.GetStr("market") == market && entry.GetStr("interval") == interval && entry.GetDouble("forward_horizon") == FactorHorizon;
            _host.Notify(!saved ? "入库结果未核实，请查看因子库" :
                payload.ContainsKey("metrics") ? "已保存公式和本次研究记录" : "仅保存了公式，未附评测结果", !saved);
            await LoadSavedFactorsAsync(true);
        }
        finally
        {
            _writingFactor = false;
            _deleteFactor.IsEnabled = _gridSavedFac.SelectedItem is SavedFacRow { Stored: true };
        }
    }

    private async Task DeleteSavedFactorAsync()
    {
        if (_writingFactor || _gridSavedFac.SelectedItem is not SavedFacRow { Stored: true } run) return;
        _writingFactor = true;
        _deleteFactor.IsEnabled = false;
        int version = _libraryVersion;
        try
        {
            if (!await PrismDialog.ShowConfirmAsync("删除因子记录", $"删除「{run.Name}」的这条记录？\n{run.Formula}",
                    PrismDialogTone.Warning, "确认删除") || !ReferenceEquals(_gridSavedFac.SelectedItem, run) || version != _libraryVersion) return;
            var res = await _host.Api.PostAsync("/api/research/factor/delete", new { run_id = run.Id });
            bool removed = res.Ok && MarketChannel.Confirmed(res.Data, "ok") && MarketChannel.Confirmed(res.Data, "deleted");
            _host.Notify(removed ? "已删除因子记录" : "未确认删除，请核对因子库", !removed);
            await LoadSavedFactorsAsync(true);
        }
        finally
        {
            _writingFactor = false;
            _deleteFactor.IsEnabled = _gridSavedFac.SelectedItem is SavedFacRow { Stored: true };
        }
    }

    private async Task CheckFactorCorrAsync()
    {
        string formula = _txtFacFormula.Text?.Trim() ?? "";
        if (formula.Length == 0) return;
        int version = ++_correlationVersion;
        var formulas = FactorPresets.Select(item => item.Formula).Prepend(formula).Distinct().ToArray();
        _facCorrMatrix.SetMatrix([], [], new double[0, 0]);
        _factorComparison.Text = "正在比较因子相关性…";
        var result = await _host.Api.PostAsync("/api/research/factor/correlation",
            new { market = Market, symbol = Symbol, interval = Interval, formulas, limit = Limit }, timeoutSec: 90);
        if (version != _correlationVersion) return;
        var data = result.Data;
        var factors = data.GetArr("factors");
        var labels = factors.Select(p => p.GetStr("formula")).ToArray();
        if (!result.Ok || !MatchesSample(data) || labels.Length < 2 || labels[0] != formula ||
            labels.Any(label => !formulas.Contains(label)) || labels.Distinct().Count() != labels.Length ||
            !_facCorrMatrix.SetCorrelation(JsonSerializer.SerializeToElement(new
            {
                labels = labels.Select((label, i) => i == 0 ? "当前公式" : FactorPresets.First(p => p.Formula == label).Label),
                values = data.GetArr("matrix"),
            })))
        {
            _factorComparison.Text = "无法核实当前因子的相关性矩阵，请检查样本和公式。";
            return;
        }
        _factorComparison.Text = $"{Symbol}  ·  {Interval}  ·  已比较 {labels.Length} 个因子  ·  {(Synthetic(data) ? "合成样本" : data.GetObj("data_meta").GetStr("source"))}";
    }
}
