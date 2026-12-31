using System.Globalization;
using System.Text.Json;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Layout;
using Avalonia.Media;
using PrismQuantDesktop.Controls;
using PrismQuantDesktop.Dialogs;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Views.Research;

public sealed class InstitutionalResearchPanel : UserControl, IDisposable
{
    private readonly WorkstationHost _host;
    private readonly long _session = DesktopCacheService.SessionVersion;
    private readonly WorkspaceTabs _tabs;
    private readonly Dictionary<string, Control> _panes;
    private string _subTab = "multipod";
    private int _revision;
    private bool _disposed, _busy;
    private bool Current => !_disposed && _session == DesktopCacheService.SessionVersion && !_host.PrivacyMasked;

    private readonly TextBlock _mpDrVal = Value(), _mpSharpeVal = Value(), _mpPodsVal = Value(), _mpLockVal = Value();
    private readonly TextBlock _mpSummaryTxt = Note();
    private readonly SkiaMarketGrid _pods = Table("没有入选的策略");
    private readonly SkiaMarketGrid _exclusions = Table("暂无排除或跳过记录");
    private readonly SkiaMatrixHeatmap _podCorrHeatmap = new() { CorrelationMode = true, NumberedAxes = true, EmptyText = "暂无可核对的策略相关矩阵" };

    private readonly TextBlock _hypTotalVal = Value(), _hypReadyVal = Value(), _hypOpraVal = Value(), _hypGuardVal = Value();
    private readonly TextBlock _hypDetail = Note();
    private readonly SkiaMarketGrid _gridHyps = Table("暂无假设登记记录");
    private readonly Button _evaluate = new() { Content = "检验所选假设", Classes = { "primary" } };
    private readonly Button _propose = new() { Content = "创建模拟提案", Classes = { "ghost" } };
    private string _passedId = "";
    private JsonElement Selected => _gridHyps.SelectedItem is JsonElement row ? row : default;

    private readonly TextBlock _tcaBestVal = Value(), _tcaIsVal = Value(), _tcaMakerVal = Value(), _tcaTwapSaveVal = Value();
    private readonly TextBlock _tcaSummaryTxt = Note();
    private readonly SkiaMarketGrid _gridTcaAlgos = Table("暂无可核实的执行算法");
    private readonly SkiaMarketGrid _gridTcaSyms = Table("暂无标的成本结果");
    private readonly TextBox _txtTcaNotional = UiFactory.MakeInput("美元", 104, mono: true);
    private readonly ComboBox _market = UiFactory.MakeCombo([("美股", "tradfi"), ("加密", "crypto")], 88, 0);
    private readonly TextBox _symbol = UiFactory.MakeSearch("标的代码", 136);
    private readonly ComboBox _interval = UiFactory.MakeCombo([("15 分钟", "15m"), ("1 小时", "1h"), ("4 小时", "4h"), ("日线", "1d")], 96, 0);
    private readonly Button _simulate = new() { Content = "模拟单一标的", Classes = { "primary" } };
    private readonly Button _rebuild = new() { Content = "重算全库", Classes = { "ghost" } };

    private readonly TextBlock _driftStatusVal = Value(), _altYieldVal = Value(), _altHyVal = Value(), _altSecVal = Value();
    private readonly SkiaMarketGrid _gridDrift = Table("暂无同一渠道的模拟记录");
    private readonly SkiaMarketGrid _gridAlt = Table("未收到数据覆盖记录");
    private readonly TextBlock _driftLabel = Note();

    private static TextBlock Value() => new() { Text = "--", FontSize = UiScale.Heading, FontWeight = FontWeight.SemiBold, Classes = { "mono" } };
    private static TextBlock Note() => new() { FontSize = UiScale.Caption, TextWrapping = TextWrapping.Wrap, Classes = { "muted" },
        VerticalAlignment = VerticalAlignment.Center, Margin = new Thickness(12, 6) };
    private static SkiaMarketGrid Table(string message) => new() { FitRowHeight = 28, HeaderHeight = 26, EmptyText = message };
    private static Border Kpi(string name, TextBlock text) => UiFactory.KpiGlassCard(name, text);
    private static Grid Rows(string sizes, params Control[] children)
    {
        var grid = new Grid { RowDefinitions = new RowDefinitions(sizes), RowSpacing = UiScale.Fine };
        foreach (var child in children) { Grid.SetRow(child, grid.Children.Count); grid.Children.Add(child); }
        return grid;
    }

    public InstitutionalResearchPanel(WorkstationHost host)
    {
        _host = host;
        _tabs = new WorkspaceTabs([("multipod", "组合筛选"), ("hypotheses", "研究假设"), ("tca", "执行成本"),
            ("drift_alt", "模拟偏差与数据覆盖")], _subTab, SwitchSubTab);
        var refresh = new Button { Content = "刷新", Classes = { "ghost" }, Margin = new Thickness(0, 0, 10, 0) };
        refresh.Click += async (_, _) => await RefreshAsync(true);
        var top = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
        Grid.SetColumn(refresh, 1);
        top.Children.Add(_tabs);
        top.Children.Add(refresh);
        _panes = new()
        {
            ["multipod"] = BuildMultiPodPane(), ["hypotheses"] = BuildHypothesesPane(),
            ["tca"] = BuildTcaPane(), ["drift_alt"] = BuildDriftPane(),
        };
        var body = new Grid();
        foreach (var (name, pane) in _panes)
        {
            pane.IsVisible = _subTab == name;
            body.Children.Add(pane);
        }
        Content = Rows("Auto,*", top, body);
        _host.AccountChanged += AccountChanged;
        MaskChanged(host.PrivacyMasked);
    }

    private Control BuildMultiPodPane()
    {
        var kpi = UiFactory.KpiStrip(Kpi("入选策略", _mpPodsVal), Kpi("审计试验数", _mpSharpeVal),
            Kpi("相关上限 / 分散比", _mpDrVal), Kpi("模拟观察要求", _mpLockVal));
        _pods.SetColumns(new("策略编号", 0, 1.5f), new("权重", 78, kind: GridColKind.Numeric),
            new("样本外夏普", 100, kind: GridColKind.Numeric), new("回撤", 78, kind: GridColKind.Numeric),
            new("DSR", 76, kind: GridColKind.Numeric), new("PBO", 76, kind: GridColKind.Numeric), new("双倍成本", 86));
        _exclusions.SetColumns(new("策略编号", 0, 1), new("状态", 95), new("原因", 0, 1.65f));
        var pair = new Grid { ColumnDefinitions = new ColumnDefinitions("65*,4,35*") };
        pair.Children.Add(Rows("*,*", UiFactory.BentoPane("入选策略与模拟权重", _pods), UiFactory.BentoPane("排除与跳过", _exclusions)));
        var heat = UiFactory.BentoPane("入选策略相关性", _podCorrHeatmap);
        Grid.SetColumn(heat, 2);
        pair.Children.Add(heat);
        return Rows("Auto,Auto,*", kpi, _mpSummaryTxt, pair);
    }

    private Control BuildHypothesesPane()
    {
        var kpi = UiFactory.KpiStrip(Kpi("登记假设", _hypTotalVal), Kpi("数据已就绪", _hypReadyVal),
            Kpi("期权样本天数 / 目标", _hypOpraVal), Kpi("所选检验结论", _hypGuardVal));
        _evaluate.Click += async (_, _) => await RunSelectedHypothesisAsync(false);
        _propose.Click += async (_, _) => await RunSelectedHypothesisAsync(true);
        var actions = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Unit, Children = { _evaluate, _propose } };
        _gridHyps.SetColumns(new("研究假设", 0, 2), new("编号", 0, 1.35f), new("市场", 82), new("周期", 72),
            new("方法", 122), new("数据进度", 112), new("合格标的", 88, kind: GridColKind.Numeric));
        _gridHyps.SelectionChanged += _ => SelectHypothesis();
        return Rows("Auto,*,Auto", kpi, UiFactory.BentoPane("假设登记表", actions, _gridHyps), _hypDetail);
    }

    private Control BuildTcaPane()
    {
        var kpi = UiFactory.KpiStrip(Kpi("样本内成本最低", _tcaBestVal), Kpi("最低成本 · 基点", _tcaIsVal),
            Kpi("自适应挂单成交占比", _tcaMakerVal), Kpi("相对等时拆单节省 · 基点", _tcaTwapSaveVal));
        _txtTcaNotional.Text = "10000";
        _symbol.Text = "SPY";
        _market.SelectionChanged += (_, _) => { _symbol.Text = _market.SelectedIndex == 0 ? "SPY" : "BTCUSDT"; InvalidateCost(); };
        _interval.SelectionChanged += (_, _) => InvalidateCost();
        _symbol.TextChanging += (_, _) => InvalidateCost();
        _txtTcaNotional.TextChanging += (_, _) => InvalidateCost();
        _simulate.Click += async (_, _) => await SimulateTcaAsync();
        _rebuild.Click += async (_, _) => await RefreshTcaBackendAsync();
        var tools = new StackPanel
        {
            Orientation = Orientation.Horizontal, Spacing = UiScale.Gap, Margin = new Thickness(10, 4),
            Children = { _market, _symbol, _interval, new TextBlock { Text = "名义金额 · 美元", FontSize = UiScale.Caption,
                VerticalAlignment = VerticalAlignment.Center }, _txtTcaNotional, _simulate, _rebuild },
        };
        _gridTcaAlgos.SetColumns(new("算法", 0, 1.4f), new("手续费", 82, kind: GridColKind.Numeric),
            new("价差与冲击", 105, kind: GridColKind.Numeric), new("逆向选择", 96, kind: GridColKind.Numeric),
            new("机会成本", 96, kind: GridColKind.Numeric), new("总成本", 86, kind: GridColKind.Numeric),
            new("成交率", 86, kind: GridColKind.Numeric), new("挂单占比", 95, kind: GridColKind.Numeric),
            new("相对吃单节省", 115, kind: GridColKind.Pnl));
        _gridTcaSyms.SetColumns(new("标的", 0, 1), new("市场", 72), new("周期", 70), new("成本最低", 140), new("相对吃单节省", 135, kind: GridColKind.Pnl),
            new("相对等时节省", 130, kind: GridColKind.Pnl), new("年化改善估算", 130, kind: GridColKind.Pnl), new("行情数 / 模拟次数", 155, kind: GridColKind.Numeric));
        return Rows("Auto,Auto,Auto,*,*", tools, kpi, _tcaSummaryTxt,
            UiFactory.BentoPane("执行成本分解 · 基点", _gridTcaAlgos), UiFactory.BentoPane("自适应执行比较 · 基点", _gridTcaSyms));
    }

    private Control BuildDriftPane()
    {
        var kpi = UiFactory.KpiStrip(Kpi("模拟偏差", _driftStatusVal), Kpi("美债期限利差 · 基点 / 波动率指数", _altYieldVal),
            Kpi("高收益债利差", _altHyVal), Kpi("监管公告 / 结构化事件", _altSecVal));
        _gridDrift.SetColumns(new("市场", 110), new("项目", 0, 1), new("数值", 0, 1, GridColKind.Numeric), new("状态", 128));
        _gridAlt.SetColumns(new("来源", 138), new("覆盖内容", 0, 1), new("样本", 0, 1, GridColKind.Numeric));
        return Rows("Auto,1.35*,*", kpi, UiFactory.BentoPane("近七天模拟偏差", _driftLabel, _gridDrift),
            UiFactory.BentoPane("数据覆盖", _gridAlt));
    }

    public void ApplyTheme(bool isLight) => _podCorrHeatmap.IsLightTheme = isLight;

    private void SwitchSubTab(string key)
    {
        if (key == _subTab || !_panes.ContainsKey(key)) return;
        ++_revision;
        _subTab = key;
        _tabs.Select(key);
        foreach (var (name, pane) in _panes) pane.IsVisible = key == name;
        MotionEngine.PlayTabCrossFade(_panes[key]);
        if (IsEffectivelyVisible) _ = RefreshAsync();
    }

    internal void Deactivate() => ++_revision;

    public void Dispose()
    {
        _disposed = true;
        _host.AccountChanged -= AccountChanged;
    }

    private void AccountChanged()
    {
        RenderDrift(default);
        if (_subTab != "drift_alt") return;
        ++_revision;
        if (IsEffectivelyVisible) _ = RefreshAsync(true);
    }

    internal void MaskChanged(bool masked)
    {
        ++_revision;
        _podsReadUtc = default;
        RenderMultiPod(default);
        RenderHypotheses(default);
        RenderTcaPayload(default);
        RenderDrift(default);
        RenderAlt(default);
        _txtTcaNotional.IsVisible = !masked;
        _symbol.IsVisible = !masked;
        UpdateTools();
        if (!masked && IsEffectivelyVisible && TopLevel.GetTopLevel(this) != null) _ = RefreshAsync(true);
    }

    private static bool On(JsonElement data, string field = "ok") => MarketChannel.Confirmed(data, field);
    private static bool Off(JsonElement data, string field) => data.TryProp(field, out var value) && value.ValueKind == JsonValueKind.False;
    private static bool Paper(JsonElement d) => On(d, "paper_only") && Off(d, "live_unlock_allowed");
    private static string N(JsonElement d, string field, string format = "0", string suffix = "") =>
        d.GetDouble(field) is double n ? n.ToString(format) + suffix : "—";
    private static string Domain(JsonElement d) => d.GetStr("market", "market_track") switch
    {
        "tradfi" or "tradfi_50" => "美股", "crypto" or "crypto_broad" => "加密",
        "dual" => "跨市场", _ => d.GetStrOr("market_track", "—"),
    };

    private DateTime _podsReadUtc;
    public async Task RefreshAsync(bool force = false)
    {
        if (!Current) return;
        int version = ++_revision;
        bool Valid() => Current && version == _revision;
        async Task<JsonElement> Get(string path)
        {
            var reply = await _host.Api.GetSwrAsync(path, TimeSpan.FromMinutes(2), forceNetwork: force, suppressAuthEvent: true, timeoutSec: 90);
            return reply.Ok ? reply.Data : default;
        }
        switch (_subTab)
        {
            case "multipod":
                if (!force && DateTime.UtcNow - _podsReadUtc < TimeSpan.FromMinutes(2)) return;
                _mpSummaryTxt.Text = "正在核对样本外表现、成本与策略相关性…";
                string key = BackgroundWarmupService.PodKey;
                if (!force && DesktopCacheService.TryGetMemoryOnly(key, out var recent, out var saved, TimeSpan.FromMinutes(2))
                    && saved <= DateTime.UtcNow && Paper(recent))
                {
                    _podsReadUtc = saved;
                    RenderMultiPod(recent);
                    return;
                }
                var pods = await Get(force ? "/api/research/multi-pod/blueprint" : "/api/research/multi-pod/blueprint?cached=1");
                if (Valid())
                {
                    _podsReadUtc = Paper(pods) ? DateTime.UtcNow : default;
                    if (Paper(pods)) DesktopCacheService.SetForSession(key, pods, _session);
                    RenderMultiPod(pods);
                }
                break;
            case "hypotheses":
                var hypotheses = await Get("/api/research/hypotheses");
                if (Valid()) RenderHypotheses(hypotheses);
                break;
            case "tca":
                await LoadCostsAsync("report", force);
                break;
            case "drift_alt":
                string venue = _host.ActiveCryptoVenue;
                var drift = venue is "binance" or "bybit" or "okx"
                    ? Get($"/api/research/paper-drift/dual?lookback_days=7&venue={venue}") : Task.FromResult(default(JsonElement));
                var coverage = Get("/api/research/altdata/status");
                await Task.WhenAll(drift, coverage);
                if (!Valid() || venue != _host.ActiveCryptoVenue) return;
                RenderDrift(drift.Result);
                RenderAlt(coverage.Result);
                break;
        }
    }

    private void RenderMultiPod(JsonElement d)
    {
        _mpPodsVal.Text = _mpSharpeVal.Text = _mpDrVal.Text = _mpLockVal.Text = "--";
        _mpSummaryTxt.Text = Current ? "暂无同一服务的组合筛选结果" : "已隐匿";
        _podCorrHeatmap.SetMatrix([], [], new double[0, 0]);
        _pods.Clear();
        _exclusions.Clear();
        if (!Current || !Paper(d)) return;
        var exclusions = new List<(string Id, string State, string Reason)>();
        foreach (var item in d.GetArr("excluded_pods"))
        {
            var failures = item.GetArr("failed_checks").Where(v => v.ValueKind == JsonValueKind.String).Select(v => v.GetString());
            string reason = On(item, "bankrupt") ? "模拟净值耗尽" : string.Join("、", failures);
            exclusions.Add((item.GetStr("hypothesis_id"), "未通过", reason.Length > 0 ? reason : "检验未通过"));
        }
        foreach (var item in d.GetArr("dropped_collinear_pods"))
            exclusions.Add((item.GetStr("pod_id"), "相关过高", $"与 {item.GetStr("conflicted_with")} 相关系数 {N(item, "corr", "F2")}"));
        foreach (var item in d.GetArr("skipped_pods"))
            exclusions.Add((item.GetStr("hypothesis_id"), "已跳过", item.GetDouble("required_events") is > 0
                ? $"事件 {N(item, "collected_events")} / {N(item, "required_events")}" : "缺少有效样本或结果"));
        _exclusions.SetRows(exclusions, item => [item.Id, item.State, item.Reason]);
        if (d.GetDouble("n_trials_audit") is double trials) _mpSharpeVal.Text = $"{trials:0} 次";
        if (d.GetDouble("required_paper_days") is double days) _mpLockVal.Text = $"{days:0} 天";
        if (!On(d) || !d.TryProp("selected_pod_ids", out var selected) || selected.ValueKind != JsonValueKind.Array)
        {
            _mpSummaryTxt.Text = "没有可用组合，请先在「研究假设」核对样本与检验结果，再刷新筛选";
            return;
        }
        var names = d.GetArr("selected_pod_ids").Select(x => x.ValueKind == JsonValueKind.String ? x.GetString() ?? "" : "").ToArray();
        if (names.Any(string.IsNullOrWhiteSpace) || names.Distinct().Count() != names.Length) return;
        var weights = d.GetObj("current_causal_pod_weights");
        var details = d.GetArr("pod_details");
        _mpPodsVal.Text = $"{names.Length} 项";
        _mpDrVal.Text = $"{N(d, "max_corr_threshold", "F2")} / {N(d, "diversification_ratio", "F2")}";
        var test = d.GetObj("overlap_only_audit");
        _mpSummaryTxt.Text = $"仅模拟    共同样本 {N(test, "overlap_days")} 天     样本外收益 {N(test, "oos_net_return_pct", "F2", "%")}     样本外夏普 {N(test, "oos_sharpe", "F2")}     排除或跳过 {exclusions.Count} 项";
        if (names.Length == 0)
            _mpSummaryTxt.Text = $"无入选策略  ·  排除或跳过 {exclusions.Count} 项  ·  请在「研究假设」检查样本量与样本外表现";
        _pods.SetRows(names.Select((id, i) => (id, i)), item =>
        {
            var (id, index) = item;
            var row = details.FirstOrDefault(p => p.GetStr("hypothesis_id") == id);
            return [$"{index + 1:00}   {id}", N(weights, id, "P1"), N(row, "oos_sharpe", "F2"), N(row, "oos_max_dd_pct", "F1", "%"),
                N(row, "dsr_pct", "F1", "%"), N(row, "pbo_pct", "F1", "%"),
                On(row, "stress_2x_passed") ? "通过" : Off(row, "stress_2x_passed") ? "未通过" : "—"];
        });
        if (names.Length < 2) return;
        var matrix = d.GetObj("pod_correlation_matrix");
        var values = new double[names.Length, names.Length];
        for (int i = 0; i < names.Length; i++)
        for (int j = 0; j < names.Length; j++)
        {
            if (matrix.GetObj(names[i]).GetDouble(names[j]) is not double v || v is < -1 or > 1
                || i > j && Math.Abs(v - values[j, i]) > .00001) return;
            values[i, j] = v;
        }
        _podCorrHeatmap.SetMatrix(names, names, values);
    }

    private void RenderHypotheses(JsonElement d)
    {
        _gridHyps.Clear();
        SelectHypothesis();
        _hypTotalVal.Text = _hypReadyVal.Text = _hypOpraVal.Text = "--";
        if (!Current || !On(d) || !d.TryProp("hypotheses", out var entries) || entries.ValueKind != JsonValueKind.Array) return;
        var items = d.GetArr("hypotheses");
        var opra = d.GetObj("opra_progress");
        var ids = items.Select(r => r.GetStr("hypothesis_id")).ToArray();
        if (ids.Any(string.IsNullOrWhiteSpace) || ids.Distinct().Count() != ids.Length)
        {
            _hypDetail.Text = "登记编号缺失或重复，请重新读取";
            return;
        }
        _hypTotalVal.Text = $"{items.Count} 项";
        _hypReadyVal.Text = $"{items.Count(h => On(h.GetObj("readiness"), "ready"))} / {items.Count}";
        if (opra.GetDouble("opra_days") is double days) _hypOpraVal.Text = $"{days:0} / {N(opra, "target_days")}";
        _gridHyps.SetRows(items, h =>
        {
            var data = h.GetObj("readiness");
            string state = On(data, "ready") ? "就绪" : Off(data, "ready") ? N(data, "readiness_pct", "0.#", "%") : "待核实";
            string method = h.GetStr("evaluation_mode") switch
            {
                "cross_sectional" => "截面", "backtest" => "回测", "institutional_portfolio" => "组合",
                _ => h.GetStrOr("evaluation_mode", "—"),
            };
            return [h.GetStr("title_cn", "hypothesis_id"), h.GetStr("hypothesis_id"), Domain(h), h.GetStr("interval"),
                method, state, N(data, "qualified_symbols")];
        });
    }

    private void SelectHypothesis()
    {
        ++_revision;
        _passedId = "";
        _hypGuardVal.Text = "--";
        _hypDetail.Text = Selected.ValueKind != JsonValueKind.Object ? "选择一条数据就绪的研究假设进行检验"
            : $"{Selected.GetStr("title_cn")}    {Selected.GetStr("institution_lineage")}    {Selected.GetStr("status")}";
        UpdateTools();
    }

    private void UpdateTools()
    {
        bool ready = Current && !_busy;
        _evaluate.IsEnabled = ready && On(Selected.GetObj("readiness"), "ready");
        _propose.IsEnabled = _evaluate.IsEnabled && _passedId.Length > 0 && _passedId == Selected.GetStr("hypothesis_id");
        _simulate.IsEnabled = _rebuild.IsEnabled = ready;
    }

    private async Task RunSelectedHypothesisAsync(bool promote)
    {
        if (!Current || _busy || _subTab != "hypotheses" || !IsEffectivelyVisible || !(promote ? _propose : _evaluate).IsEnabled) return;
        int version = ++_revision;
        var selected = Selected;
        string id = selected.GetStr("hypothesis_id");
        bool Same() => Current && version == _revision && IsEffectivelyVisible && id == Selected.GetStr("hypothesis_id");
        _busy = true;
        UpdateTools();
        try
        {
            if (promote && (!await PrismDialog.ShowConfirmAsync("创建模拟提案",
                $"{selected.GetStr("title_cn")}   ·   {id}\n服务将重新检验，并写入或更新同编号的模拟提案。不会启动策略或开通实盘。",
                PrismDialogTone.Warning, "确认创建") || !Same())) return;
            _passedId = "";
            _hypGuardVal.Text = "--";
            _hypDetail.Text = "正在检验所选假设…";
            var reply = promote
                ? await _host.Api.PostAsync("/api/research/hypotheses/promote", new { hypothesis_id = id }, timeoutSec: 90)
                : await _host.Api.PostAsync("/api/research/hypotheses/run",
                    new { hypothesis_id = id, include_multi_pod = false, record_edfs_ledger = false }, timeoutSec: 90);
            if (!Same()) return;
            var d = reply.Data;
            if (promote)
            {
                var proposal = d.GetObj("proposal");
                bool accepted = reply.Ok && On(d) && Paper(d) && Paper(proposal) && d.GetStr("hypothesis_id") == id
                    && proposal.GetStr("hypothesis_id") == id && proposal.GetStr("status") == "PENDING_PAPER_SOAK"
                    && d.GetStr("verdict") == "SURVIVED";
                _hypGuardVal.Text = accepted ? "待模拟观察" : "待核实";
                _hypDetail.Text = accepted ? $"{id} 已创建模拟提案，尚未启动" : "没有收到匹配的模拟提案，请重新检验";
                return;
            }
            var results = d.GetArr("results");
            if (!reply.Ok || !On(d) || results.Count != 1 || results[0].GetStr("hypothesis_id") != id)
            {
                _hypDetail.Text = "未收到所选假设的检验结果";
                return;
            }
            var result = results[0];
            string verdict = result.GetStr("verdict");
            var metrics = result.GetObj("metrics");
            var checks = result.GetArr("kill_checks");
            var solvency = metrics.GetObj("solvency_audit");
            bool portfolio = selected.GetStr("evaluation_mode") == "institutional_portfolio";
            if (verdict == "SURVIVED" && metrics.ValueKind == JsonValueKind.Object && metrics.EnumerateObject().Any()
                && checks.Count > 0 && checks.All(c => On(c, "passed")) && result.TryProp("failed_checks", out var failed)
                && failed.ValueKind == JsonValueKind.Array && failed.GetArrayLength() == 0 && !On(metrics, "bankrupt")
                && !On(solvency, "gp_ls_bankrupt") && !On(solvency, "cta_bankrupt")
                && (!portfolio || On(metrics, "stress_2x_passed") && metrics.GetDouble("pbo") != null && metrics.GetDouble("dsr_prob") != null))
                _passedId = id;
            _hypGuardVal.Text = _passedId.Length > 0 ? "通过" : verdict switch
            {
                "FALSIFIED" => "未通过", "DATA_BUILDING" => "样本不足", _ => "待核实",
            };
            _hypDetail.Text = $"{selected.GetStr("title_cn")}    {_hypGuardVal.Text}    样本外夏普 {N(metrics, "oos_sharpe", "F2")}    已通过检查 {checks.Count(c => On(c, "passed"))} / {checks.Count}";
        }
        finally { _busy = false; UpdateTools(); }
    }

    private void InvalidateCost()
    {
        ++_revision;
        RenderTcaPayload(default);
        _tcaSummaryTxt.Text = "条件已变更，请模拟指定标的，或刷新以读取全库报告";
    }

    private Task SimulateTcaAsync() => LoadCostsAsync("single", true);
    private Task RefreshTcaBackendAsync() => LoadCostsAsync("refresh", true);

    private async Task LoadCostsAsync(string action, bool force)
    {
        if (!Current || _subTab != "tca" || action != "report" && (_busy || !IsEffectivelyVisible)) return;
        int revision = ++_revision;
        bool Same() => Current && revision == _revision && _subTab == "tca";
        RenderTcaPayload(default);
        if (!decimal.TryParse(_txtTcaNotional.Text?.Trim(), NumberStyles.AllowDecimalPoint, CultureInfo.InvariantCulture, out decimal amount)
            || amount is < 100 or > 1000000 || decimal.Round(amount, 2) != amount)
        {
            _tcaSummaryTxt.Text = "请输入 100 至 1,000,000 美元，最多两位小数";
            return;
        }
        string market = UiFactory.GetComboTag(_market, "tradfi");
        string symbol = _symbol.Text?.Trim().ToUpperInvariant() ?? "";
        string interval = UiFactory.GetComboTag(_interval, "15m");
        bool single = action == "single";
        if (single && (symbol.Length is 0 or > 28 || symbol.Any(c => !char.IsAsciiLetterOrDigit(c) && c is not ('.' or '-' or '_'))))
        {
            _tcaSummaryTxt.Text = "请输入有效的标的代码";
            return;
        }
        const string endpoint = "/api/research/route-b/execution-alpha";
        if (action != "report") { _busy = true; UpdateTools(); }
        try
        {
            _tcaSummaryTxt.Text = single ? $"模拟 {symbol}   {interval} 的执行成本…" : "读取全库执行成本…";
            var reply = action switch
            {
                "single" => await _host.Api.PostAsync(endpoint + "/simulate",
                    new { market, symbol, interval, order_notional_usd = amount }, timeoutSec: 45),
                "refresh" => await _host.Api.PostAsync(endpoint + "/refresh", new { order_notional_usd = amount }, timeoutSec: 90),
                _ => await _host.Api.GetSwrAsync(endpoint + "?notional=" + amount.ToString("0.00", CultureInfo.InvariantCulture),
                    TimeSpan.FromMinutes(2), forceNetwork: force, suppressAuthEvent: true, timeoutSec: 90),
            };
            if (!Same()) return;
            var d = reply.Data;
            if (!reply.Ok || !On(d) || !Paper(d) || !On(d, "shadow_only") || d.GetDouble("order_notional_usd") != (double)amount
                || single && (d.GetStr("market") != market || d.GetStr("symbol") != symbol || d.GetStr("interval") != interval)
                || !single && d.GetStr("symbol").Length > 0)
            {
                _tcaSummaryTxt.Text = d.GetStr("reason") == "insufficient_bars" && single
                    ? $"{symbol} 仅有 {N(d, "bars_count")} 根，至少需要 {N(d, "min_required_bars")} 根" : "未取得与当前条件一致的成本报告";
                return;
            }
            RenderTcaPayload(d);
        }
        finally
        {
            if (action != "report") { _busy = false; UpdateTools(); }
        }
    }

    private static string Algo(string name) => name switch
    {
        "NAIVE_TAKER" => "直接吃单", "STATIC_POST_ONLY" => "静态挂单", "UNIFORM_TWAP" => "等时拆单",
        "ADAPTIVE_AS_OFI_MAKER" => "自适应挂单", _ => "—",
    };

    private void RenderTcaPayload(JsonElement d)
    {
        _gridTcaAlgos.Clear();
        _gridTcaSyms.Clear();
        _tcaBestVal.Text = _tcaIsVal.Text = _tcaMakerVal.Text = _tcaTwapSaveVal.Text = "--";
        _tcaSummaryTxt.Text = Current ? "暂无可核对的成本报告" : "已隐匿";
        var algos = d.GetObj("algorithms");
        if (!Current || !On(d) || !Paper(d) || !On(d, "shadow_only") || algos.ValueKind != JsonValueKind.Object) return;
        var symbols = d.GetArr("per_symbol");
        if (d.GetStr("symbol") is { Length: > 0 } sym)
        {
            symbols = [d];
            _tcaSummaryTxt.Text = $"{Domain(d)}   {sym}   {d.GetStr("interval")}   {N(d, "order_notional_usd", "N2")} 美元   单标的模拟   "
                + (On(d, "l2_context_used") ? "使用深度快照" : "未核实深度快照");
        }
        else
        {
            string mode = On(d, "cached") ? "缓存报告" : "全库报告";
            _tcaSummaryTxt.Text = $"{mode}    {N(d, "order_notional_usd", "N2")} 美元    {symbols.Count} 个标的    仅模拟，不会下单";
        }
        string best = d.GetStr("best_algo");
        if (algos.GetObj(best).GetDouble("total_is_bps") is double cost)
        {
            _tcaBestVal.Text = Algo(best);
            _tcaIsVal.Text = cost.ToString("F2");
        }
        if (algos.GetObj("ADAPTIVE_AS_OFI_MAKER").GetDouble("maker_fill_ratio") is double maker) _tcaMakerVal.Text = maker.ToString("P1");
        if (d.GetDouble("adaptive_vs_twap_saved_bps") is double twap) _tcaTwapSaveVal.Text = twap.ToString("+0.00;-0.00;0.00");
        _gridTcaAlgos.SetRows(algos.EnumerateObject(), a => [
            Algo(a.Name), N(a.Value, "explicit_fee_bps", "F2"), N(a.Value, "spread_and_impact_bps", "F2"),
            N(a.Value, "adverse_selection_bps", "F2"), N(a.Value, "opportunity_cost_bps", "F2"),
            N(a.Value, "total_is_bps", "F2"), N(a.Value, "fill_rate", "P1"), N(a.Value, "maker_fill_ratio", "P1"),
            N(a.Value, "saved_vs_taker_bps", "+0.00;-0.00;0.00")]);
        _gridTcaSyms.SetRows(symbols, r => [r.GetStr("symbol"), Domain(r), r.GetStrOr("interval", "—"), Algo(r.GetStr("best_algo")),
            N(r, "adaptive_vs_taker_saved_bps", "+0.00;-0.00;0.00"), N(r, "adaptive_vs_twap_saved_bps", "+0.00;-0.00;0.00"),
            N(r, "estimated_annual_alpha_gain_pct", "+0.00;-0.00;0.00", "%"), $"{N(r, "n_bars")} / {N(r, "n_episodes")}"]);
    }

    private void RenderDrift(JsonElement d)
    {
        string venue = _host.ActiveCryptoVenue;
        string name = MarketChannel.VenueName(venue);
        _driftLabel.Text = $"{name}   模拟账本";
        _driftStatusVal.Text = "--";
        _gridDrift.Clear();
        if (venue is not ("binance" or "bybit" or "okx"))
        {
            _driftLabel.Text = $"{name} 暂无模拟偏差接口";
            return;
        }
        if (!Current || !On(d) || !Paper(d) || d.GetStr("venue") != venue) return;
        var tf = d.GetObj("tradfi");
        var crypto = d.GetObj("crypto");
        bool stocks = tf.GetStr("mode") == "paper" && tf.GetStr("ledger_source") is "tradfi_paper_ledger.json" or "paper/ledger.json";
        bool digital = crypto.GetStr("venue") == venue && On(crypto, "state_exists") && crypto.GetStr("execution_mode") == "paper";
        if (!stocks && !digital) return;
        static string Status(string status) => status switch
        {
            "ALIGNED" => "已对齐", "WATCH" => "需关注", "DRIFT_ALERT" => "偏差告警",
            "WARMING_UP" => "积累样本", _ => "待核实",
        };
        var rows = new List<(string Market, string Name, string Value, string Status)>();
        if (stocks)
        {
            string state = Status(tf.GetStr("status"));
            rows.Add(("美股", "模拟净值 · 美元", N(tf, "equity_usd", "N2"), state));
            rows.Add(("美股", "权重绝对偏差之和", N(tf, "weight_l1_drift", "F3"), state));
            rows.Add(("美股", "避险权重 · 实际 / 理论", $"{N(tf, "safe_haven_actual_weight", "P1")} / {N(tf, "theoretical_safe_haven_weight", "P1")}", state));
        }
        if (digital)
        {
            string state = Status(crypto.GetStr("status"));
            rows.Add((name, "当前 / 最大回撤", $"{N(crypto, "current_drawdown_pct", "F2", "%")} / {N(crypto, "max_drawdown_pct", "F2", "%")}", state));
            rows.Add((name, "已核验 / 未核验成交", $"{N(crypto, "verified_trades")} / {N(crypto, "unverified_trades")}", state));
            rows.Add((name, "费用偏差", On(crypto, "fee_verified") ? N(crypto, "fee_drift_pct", "F2", "%") : "—",
                On(crypto, "fee_verified") ? "已核实" : "待核实"));
        }
        _driftStatusVal.Text = stocks && digital ? Status(d.GetStr("overall_status")) : "仅单个市场";
        if (stocks && digital && d.GetObj("live_gate") is { ValueKind: JsonValueKind.Object } gate)
            rows.Add(("共同记录", "观察天数 / 目标", $"{N(gate, "min_paper_days")} / {N(gate, "target_days")}", "仅参考"));
        _gridDrift.SetRows(rows, r => [r.Market, r.Name, r.Value, r.Status]);
    }

    private void RenderAlt(JsonElement d)
    {
        _altYieldVal.Text = _altHyVal.Text = _altSecVal.Text = "--";
        _gridAlt.Clear();
        if (!Current || !On(d) || !On(d, "db_exists")) return;
        _altYieldVal.Text = $"{N(d, "yield_curve_2s10s_bps", "+0.0;-0.0;0.0")} / {N(d, "vix_close", "F1")}";
        _altHyVal.Text = N(d, "hy_oas_pct", "F2", "%");
        _altSecVal.Text = $"{N(d, "sec_filings_count")} / {N(d, "sec_structured_events_count")}";
        var rows = new (string Name, string Detail, string Value)[]
        {
            ("监管公告", "结构化事件最新日期", d.GetStrOr("sec_structured_latest_date", "—")),
            ("期权", $"快照覆盖    {d.GetStr("opra_latest_date")}", $"{N(d, "opra_days")} 天 / {N(d, "opra_rows")} 行"),
            ("永续深度", "非盘中 / 总快照", $"{N(d, "shadow_perp_non_rth_rows")} / {N(d, "shadow_perp_rows")}"),
            ("加密衍生品", "4 小时持仓量 / 费率覆盖", $"{N(d, "crypto_4h_oi_coverage_pct", "F1", "%")} / {N(d, "crypto_4h_fr_coverage_pct", "F1", "%")}"),
        };
        _gridAlt.SetRows(rows, r => [r.Name, r.Detail, r.Value]);
    }
}
