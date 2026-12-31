using System.IO;
using System.Text.Json;
using Avalonia.Platform.Storage;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Layout;
using Avalonia.Media;
using PrismQuantDesktop.Controls;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Views;

public sealed partial class ResearchView
{
    private readonly ComboBox _cmbCtaRebal = UiFactory.MakeCombo(Rebalances, 126);
    private readonly ComboBox _cmbCtaTrend = UiFactory.MakeCombo(Trends, 126);
    private readonly ComboBox _cmbCtaBars = UiFactory.MakeCombo(BarSteps, 110, 2);
    private readonly TextBlock _ctaRet = KpiVal(), _ctaSh = KpiVal(), _ctaDd = KpiVal(), _ctaGate = KpiVal();
    private readonly TextBlock _ctaFull = KpiSub(), _ctaIn = KpiSub(), _ctaWin = KpiSub(), _ctaSample = KpiSub();
    private readonly TextBlock _ctaStatus = new() { Classes = { "muted" }, FontSize = UiScale.Caption, TextTrimming = TextTrimming.CharacterEllipsis };
    private readonly TextBlock _ctaNote = new() { TextWrapping = TextWrapping.Wrap, Margin = new Thickness(12, 8) };
    private readonly SkiaMarketGrid _ctaReport = Table();
    private readonly SkiaMarketGrid _gridStrats = new()
    {
        HeaderHeight = 26, FitRowHeight = 28, CellPadding = 8,
        CellTip = (item, _) => item is StrategyEntry row ? $"{row.Id}\n{row.Desc}" : null,
    };
    private readonly ContentControl _ctaDetail = new() { HorizontalContentAlignment = HorizontalAlignment.Stretch,
        VerticalContentAlignment = VerticalAlignment.Stretch };
    private int _ctaRevision, _ctaReportRevision;
    private string _ctaPage = "sample";
    private bool _ctaAutoRan;
    private readonly Button _reviewCta = new() { Content = "模型复核", Classes = { "ghost" } };
    private readonly Button _compareCta = new() { Content = "跨市场检验", Classes = { "ghost" } };
    private readonly Button _showStrategy = new() { Content = "源码", Classes = { "ghost" } };
    private readonly Button _removeStrategy = new() { Content = "删除", Classes = { "ghost" } };
    private readonly Button _importStrategy = new() { Content = "导入", Classes = { "ghost" } };

    private Control BuildStrategiesPane()
    {
        var run = new Button { Content = "运行组合回测", Classes = { "primary" } };
        run.Click += async (_, _) => await RunCtaAsync(true);
        var controls = new WrapPanel { Orientation = Orientation.Horizontal, VerticalAlignment = VerticalAlignment.Center };
        foreach (var (label, box) in new[] { ("调仓算法", _cmbCtaRebal), ("调仓间隔", _cmbCtaBars), ("趋势响应", _cmbCtaTrend) })
        {
            box.MinWidth = box.Width;
            box.Width = double.NaN;
            var pair = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Gap };
            pair.Children.Add(new TextBlock { Text = label, Classes = { "muted" }, VerticalAlignment = VerticalAlignment.Center });
            pair.Children.Add(box);
            controls.Children.Add(pair);
            box.SelectionChanged += (_, _) => ClearCta();
        }
        controls.Children.Add(run);
        _compareCta.Click += async (_, _) => await ReviewCtaAsync(true);
        _reviewCta.Click += async (_, _) => await ReviewCtaAsync(false);
        controls.Children.Add(_compareCta);
        controls.Children.Add(_reviewCta);
        foreach (var item in controls.Children)
        {
            item.Margin = new Thickness(0, UiScale.Fine, UiScale.Gap, UiScale.Fine);
            item.VerticalAlignment = VerticalAlignment.Center;
        }

        var metrics = UiFactory.KpiStrip(
            UiFactory.KpiGlassCard("样本外收益", _ctaRet, _ctaFull),
            UiFactory.KpiGlassCard("样本外夏普", _ctaSh, _ctaIn),
            UiFactory.KpiGlassCard("样本外最大回撤", _ctaDd, _ctaWin),
            UiFactory.KpiGlassCard("样本外检验", _ctaGate, _ctaSample));
        _ctaTabs = new WorkspaceTabs([("sample", "区间"), ("tiers", "分层"), ("pool", "基准"),
            ("regimes", "市场状态"), ("folds", "分段验证"), ("cost", "成本与风险"), ("review", "复核")], "sample", key =>
        {
            _ctaPage = key;
            _ctaTabs.Select(key);
            _ctaDetail.Content = key == "review" ? _ctaReviewScroll : _ctaReport;
            RenderCtaTable();
        });
        _ctaReviewScroll = new ScrollViewer { Content = _ctaNote };
        _ctaDetail.Content = _ctaReport;
        _ctaReport.EmptyText = "本次回测未提供这项明细";
        var curves = UiFactory.BentoPane("组合净值", _ctaStatus, _ctaChart);
        var analysis = SplitReport(curves, Rows("Auto,*", _ctaTabs, _ctaDetail), 1.45);
        var template = new Button { Content = "模板", Classes = { "ghost" } };
        template.Click += async (_, _) =>
        {
            var res = await _host.Api.GetAsync("/api/strategies/custom/template");
            if (!ResearchCurrent || _host.PrivacyMasked || _activeTab != "strategies") return;
            if (res.Ok && res.Data.GetStr("code").Length > 0) _host.ShowCode("策略模板", res.Data.GetStr("code"));
            else _host.Notify("模板暂时不可用。", true);
        };
        _gridStrats.EmptyText = "暂未读取到策略目录";
        _gridStrats.SetColumns(new("策略名称", 0, 1, GridColKind.Symbol), new("来源", 78));
        _gridStrats.SelectionChanged += _ => UpdateStrategyActions();
        _gridStrats.RowDoubleClicked += async row =>
        {
            if (_host.PrivacyMasked) return;
            if (row is StrategyEntry { IsCustom: true }) await ViewStrategySourceAsync();
            else if (row is StrategyEntry builtIn) _host.ShowCode(builtIn.Name, $"{builtIn.Id}\n\n{builtIn.Desc}");
        };
        _showStrategy.Click += async (_, _) => await ViewStrategySourceAsync();
        _importStrategy.Click += async (_, _) => await ChangeStrategyAsync(true);
        _removeStrategy.Click += async (_, _) => await ChangeStrategyAsync(false);
        UpdateStrategyActions();
        var actions = new WrapPanel { Orientation = Orientation.Horizontal, Margin = new Thickness(6),
            Children = { template, _importStrategy, _showStrategy, _removeStrategy } };
        var catalog = UiFactory.BentoPane("策略目录", Rows("*,Auto", _gridStrats, actions));
        ClearCta();
        return Rows("Auto,Auto,*", new Border { Classes = { "toolbar" }, Child = controls }, metrics, SideBySide(analysis, catalog, 2.5));
    }

    private WorkspaceTabs _ctaTabs = null!;
    private ScrollViewer _ctaReviewScroll = null!;

    private void ClearCta()
    {
        _ctaRevision++;
        _ctaReportRevision++;
        _ctaAutoRan = false;
        _lastCtaData = null;
        _ctaChart.SetData([]);
        _ctaReport.Clear();
        foreach (var text in new[] { _ctaRet, _ctaSh, _ctaDd, _ctaGate }) text.Text = "--";
        _ctaFull.Text = _ctaIn.Text = _ctaWin.Text = _ctaSample.Text = "";
        _ctaStatus.Text = "参数已就绪，点击运行组合回测";
        _ctaNote.Text = "回测完成后，可用相同参数在另一市场检验，或请求模型复核。";
        _reviewCta.IsEnabled = _compareCta.IsEnabled = false;
    }

    private int CtaBars => int.Parse(UiFactory.GetComboTag(_cmbCtaBars, "6"));

    private async Task RunCtaAsync(bool force = false)
    {
        ClearCta();
        if (!ResearchCurrent) return;
        _ctaAutoRan = true;
        int revision = _ctaRevision;
        string market = Market, interval = Interval;
        int limit = Limit, bars = CtaBars;
        string rebal = UiFactory.GetComboTag(_cmbCtaRebal), trend = UiFactory.GetComboTag(_cmbCtaTrend);
        string key = $"{BackgroundWarmupService.ResearchCtaKey(market, interval, limit)}|{rebal}|{trend}|{bars}";
        bool Matches(JsonElement data)
        {
            var kernels = data.GetObj("paper_kernels");
            return MarketChannel.Confirmed(data, "ok") && CtaMarket(data.GetStr("market")) == CtaMarket(market) && data.GetStr("interval") == interval &&
                kernels.GetStr("rebalance_mode") == rebal && kernels.GetStr("trend_response_mode") == trend &&
                kernels.GetDouble("rebalance_bars") == bars &&
                data.GetObj("stage_b_hifi_full").ValueKind == JsonValueKind.Object &&
                data.GetObj("stage_b_oos_20").ValueKind == JsonValueKind.Object;
        }
        if (!force && DesktopCacheService.TryGet(key, out var cached, out var saved, TimeSpan.FromMinutes(15)) && saved <= DateTime.UtcNow && !Synthetic(cached) && Matches(cached))
        {
            RenderCta(cached, $"缓存 {saved.AtDisplayZone():HH:mm}  ·  ");
            return;
        }
        _ctaStatus.Text = "正在计算组合表现…";
        await WithLoaderAsync("正在运行组合回测…", async () =>
        {
            var result = await _host.Api.PostAsync("/api/research/cta/run", new
            {
                market, interval, limit, rebalance_mode = rebal, trend_response_mode = trend, rebalance_bars = bars,
            }, timeoutSec: 120);
            if (!ResearchCurrent || revision != _ctaRevision) return;
            if (!result.Ok || !Matches(result.Data))
            {
                _ctaStatus.Text = "样本或算法未核实，请检查数据后重新运行。";
                return;
            }
            if (!Synthetic(result.Data)) DesktopCacheService.SetForSession(key, result.Data, _researchSession);
            RenderCta(result.Data, "");
        }, _ctaChart);
    }

    private void RenderCta(JsonElement data, string prefix)
    {
        _lastCtaData = data;
        var full = data.GetObj("stage_b_hifi_full");
        var oos = data.GetObj("stage_b_oos_20");
        var audit = data.GetObj("oos_audit");
        _ctaRet.Text = Metric(oos, "total_return_pct", "+0.00;-0.00;0.00", "%");
        _ctaFull.Text = "全区间  " + Metric(full, "total_return_pct", "+0.00;-0.00;0.00", "%");
        _ctaSh.Text = Metric(oos, "sharpe", "0.00");
        _ctaIn.Text = "样本内  " + Metric(data.GetObj("stage_b_in_sample_80"), "sharpe", "0.00");
        _ctaDd.Text = Metric(oos, "max_drawdown_pct", "0.00", "%");
        _ctaWin.Text = "胜率  " + Metric(oos, "win_rate_pct", "0.0", "%");
        _ctaGate.Text = audit.TryProp("passed_oos_gate", out var result) ? result.ValueKind switch
        {
            JsonValueKind.True => "通过", JsonValueKind.False => "未通过", _ => "未核实",
        } : "未核实";
        _ctaSample.Text = $"样本内 {Metric(data, "in_sample_bars", "N0")} 根  ·  样本外 {Metric(data, "oos_bars", "N0")} 根";
        string source = Synthetic(data) ? "合成样本" : data.GetObj("data_meta").GetStrOr("source", "来源未标明");
        _ctaStatus.Text = $"{prefix}{source}  ·  {Metric(data, "universe_size", "0")} 个标的  ·  {Interval}";
        ToolTip.SetTip(_ctaStatus, _ctaStatus.Text);
        SetResearchChart(_ctaChart, data.GetArr("curves"), ("hifi_eq", "含成本", "#418AFF"),
            ("bridge_eq", "风险调整", "#14B8A6"), ("fast_eq", "原始信号", "#DDA12F"));
        _reviewCta.IsEnabled = _compareCta.IsEnabled = !_host.PrivacyMasked && !Synthetic(data);
        if (Synthetic(data)) _ctaNote.Text = "合成样本仅用于验证回测流程，不发送至模型或其他市场检验。";
        RenderCtaTable();
    }

    private void RenderCtaTable()
    {
        _ctaReport.Clear();
        if (_lastCtaData is not JsonElement d || _ctaPage == "review") return;
        static string P(JsonElement row, string key) => Metric(row, key, "+0.00;-0.00;0.00", "%");
        static string D(JsonElement row, string key = "max_drawdown_pct") => Metric(row, key, "0.00", "%");
        static string N(JsonElement row, string key) => Metric(row, key, "0.00");
        void TableOf(string first, params string[] columns)
        {
            _ctaReport.SetColumns([new(first, 0, 1.5f, GridColKind.Symbol), .. columns.Select(c =>
                new MarketGridColumn(c, kind: c.Contains("收益") || c.Contains("夏普") ? GridColKind.Pnl : GridColKind.Numeric))]);
        }
        switch (_ctaPage)
        {
            case "sample":
                TableOf("区间", "收益", "夏普", "最大回撤", "胜率", "换手", "修正置信度");
                _ctaReport.SetRows(new[] { ("样本内", d.GetObj("stage_b_in_sample_80")), ("样本外", d.GetObj("stage_b_oos_20")),
                    ("全区间", d.GetObj("stage_b_hifi_full")) }, p =>
                {
                    var r = p.Item2;
                    return [p.Item1, P(r, "total_return_pct"), N(r, "sharpe"), D(r), D(r, "win_rate_pct"),
                        N(r, "turnover"), Metric(r, "dsr_prob", "0.0%")];
                });
                break;
            case "tiers":
                TableOf("模拟阶段", "全区间收益", "夏普", "回撤", "换手", "样本外收益", "样本外夏普");
                var bridge = d.GetObj("three_tier_bridge");
                _ctaReport.SetRows(new[] { ("原始信号", "tier1_raw_strategy"), ("风险调整", "tier2_math_risk_bridge"),
                    ("含交易成本", "tier3_hifi_simulation") }.Where(r => bridge.GetObj(r.Item2).ValueKind == JsonValueKind.Object), r =>
                {
                    var item = bridge.GetObj(r.Item2);
                    var full = item.GetObj("full");
                    var test = item.GetObj("oos_20");
                    return [r.Item1, P(full, "total_return_pct"), N(full, "sharpe"), D(full), N(full, "turnover"),
                        P(test, "total_return_pct"), N(test, "sharpe")];
                });
                break;
            case "pool":
                TableOf("组合范围", "标的数", "全区间收益", "样本外收益", "样本外夏普", "最大回撤");
                var pool = d.GetObj("btc_vs_universe_benchmark");
                string anchor = pool.GetStrOr("anchor_symbol", "基准");
                _ctaReport.SetRows(pool.GetArr("rows"), r => [r.GetStr("id") switch
                {
                    "anchor_solo" => anchor, "non_anchor_multi" => $"剔除 {anchor}", "joint_cs_cta" => "全部标的",
                    _ => r.GetStr("label_cn", "id"),
                }, Metric(r, "assets", "0"), P(r, "full_ret_pct"), P(r, "oos_ret_pct"), N(r, "oos_sharpe"), D(r, "max_dd_pct")]);
                break;
            case "regimes":
                TableOf("市场状态", "样本数", "累计收益", "夏普", "回撤", "胜率");
                _ctaReport.SetRows(d.GetArr("regime_breakdown"), r => [RegimeNameCn(r.GetStr("regime")),
                    Metric(r, "bars", "0"), P(r, "cum_return_pct"), N(r, "sharpe"), D(r), D(r, "win_rate_pct")]);
                break;
            case "folds":
                TableOf("验证区间", "样本数", "收益", "夏普", "最大回撤", "换手", "修正置信度");
                _ctaReport.SetRows(d.GetObj("walk_forward").GetArr("folds"), r => [$"第 {Metric(r, "fold", "0")} 段",
                    Metric(r, "bars", "0"), P(r, "return_pct"), N(r, "sharpe"), D(r), N(r, "turnover"), Metric(r, "dsr_prob", "0.0%")]);
                break;
            case "cost":
                TableOf("成本与风险", "结果");
                var risk = d.GetObj("portfolio_risk_layer");
                var costs = d.GetArr("cost_breakdown").Select(r => (r.GetStr("label_cn", "key"), P(r, "drag_pct"))).ToList();
                costs.Add(("平均有效标的数", N(risk, "avg_effective_n_bets")));
                costs.Add(("平均拥挤度折减", D(risk, "avg_crowding_haircut_pct")));
                costs.Add(("极端波动触发次数", Metric(risk, "extreme_vol_triggers", "0")));
                costs.Add(("高相关触发次数", Metric(risk, "corr_crisis_triggers", "0")));
                costs.Add(("平均单次换手节省", Metric(d.GetObj("execution_optimization"), "avg_saved_per_turn_bps", "0.00", " 基点")));
                costs.Add(("回撤暂停根数", Metric(d.GetObj("oos_audit"), "dd_halt_bars", "0")));
                costs.Add(("夏普保留率", D(d.GetObj("oos_audit"), "sharpe_retention_pct")));
                _ctaReport.SetRows(costs, row => [row.Item1, row.Item2]);
                break;
        }
    }

    private static string CtaMarket(string market) => market == "tradfi_50" ? "tradfi" : market;
    private static Dictionary<string, JsonElement> CtaSummary(JsonElement data)
    {
        string[] fields = ["total_bars", "n_trials_dsr", "stage_b_in_sample_80", "stage_b_oos_20", "stage_b_hifi_full",
            "oos_audit", "portfolio_risk_layer", "orthogonal_carry_attribution", "execution_optimization",
            "cost_breakdown", "regime_breakdown"];
        var summary = new Dictionary<string, JsonElement>();
        foreach (string key in fields)
            if (data.TryProp(key, out var value)) summary[key] = value;
        return summary;
    }


    private static string ReviewText(JsonElement data)
    {
        var report = data.GetObj("report");
        string source = data.GetStr("mode") switch { "llm" => "模型复核", "rule_fallback" => "规则复核", _ => "来源未标明" };
        var lines = new[] { "headline", "data_audit", "edge_diagnosis", "overfit_and_cost", "regime_advice" }
            .Select(key => report.GetStr(key)).Where(s => !string.IsNullOrWhiteSpace(s)).ToList();
        return lines.Count == 0 ? "" : source + "\n\n" + string.Join("\n\n", lines);
    }

    private async Task ReviewCtaAsync(bool cross)
    {
        if (!ResearchCurrent || _host.PrivacyMasked || _lastCtaData is not JsonElement data ||
            Synthetic(data) || !_compareCta.IsEnabled) return;
        int revision = ++_ctaReportRevision;
        _ctaPage = "review";
        _ctaTabs.Select(_ctaPage);
        _ctaDetail.Content = _ctaReviewScroll;
        _reviewCta.IsEnabled = _compareCta.IsEnabled = false;
        _ctaNote.Text = cross ? "正在对照两个市场的回测结果…" : "正在复核样本外统计…";
        string market = Market, target = market == "crypto" ? "tradfi" : "crypto", interval = Interval;
        var recipe = new
        {
            rebalance_mode = UiFactory.GetComboTag(_cmbCtaRebal), trend_response_mode = UiFactory.GetComboTag(_cmbCtaTrend),
            rebalance_bars = CtaBars, no_trade_band = 0.0, mtf_trend_filter = false, target_vol_ann = 0.22,
        };
        var result = cross
            ? await _host.Api.PostAsync("/api/research/cta/cross-market", new
            {
                source_market = market, target_market = target, interval, limit = Limit, recipe,
            }, timeoutSec: 120)
            : await _host.Api.PostAsync("/api/research/llm/diagnose", new
            {
                use_llm = true, market, interval, cta_summary = CtaSummary(data),
            }, timeoutSec: 120);
        if (!ResearchCurrent || revision != _ctaReportRevision) return;
        _reviewCta.IsEnabled = _compareCta.IsEnabled = !_host.PrivacyMasked;
        _ctaNote.Text = "未取得与本次回测相符的结果。";
        var d = result.Data;
        if (_host.PrivacyMasked || !result.Ok || !MarketChannel.Confirmed(d, "ok")) return;
        if (!cross)
        {
            string details = ReviewText(d);
            if (details.Length > 0) _ctaNote.Text = details;
            return;
        }

        var actual = d.GetObj("frozen_params");
        if (d.GetStr("source_market") != CtaMarket(market) || d.GetStr("target_market") != target || d.GetStr("interval") != interval ||
            actual.GetStr("rebalance_mode") != recipe.rebalance_mode || actual.GetStr("trend_response_mode") != recipe.trend_response_mode ||
            actual.GetDouble("rebalance_bars") != recipe.rebalance_bars || actual.GetDouble("no_trade_band") != recipe.no_trade_band ||
            actual.GetDouble("target_vol_ann") != recipe.target_vol_ann || !actual.TryProp("mtf_trend_filter", out var filter) ||
            filter.ValueKind != JsonValueKind.False) return;
        string? Report(string side, string domain)
        {
            var meta = d.GetObj(side + "_data_meta");
            var stats = d.GetObj(side + "_metrics");
            string source = meta.GetStr("source");
            if (meta.GetStr("market") != domain || meta.GetStr("interval") != interval || source is "" or "unavailable" ||
                source.Contains("offline_deterministic_benchmark") || !meta.TryProp("is_synthetic_fallback", out var flag) ||
                flag.ValueKind != JsonValueKind.False || stats.ValueKind != JsonValueKind.Object) return null;
            return $"{(domain == "crypto" ? "加密资产" : "美股")}  ·  {source}  ·  {Metric(stats, "bars", "N0")} 根\n" +
                $"全段收益 {Metric(stats, "full_return_pct", "0.00", "%")}    夏普 {Metric(stats, "full_sharpe", "0.00")}    " +
                $"样本外夏普 {Metric(stats, "oos_sharpe", "0.00")}    最大回撤 {Metric(stats, "max_drawdown_pct", "0.00", "%")}";
        }
        string? first = Report("source", CtaMarket(market)), second = Report("target", target);
        if (first == null || second == null)
        {
            _ctaNote.Text = "两侧市场均需有可核实的历史数据。合成样本不参与跨市场结论。";
            return;
        }
        string verdict = d.TryProp("cross_market_passed", out var passed) ? passed.ValueKind switch
        {
            JsonValueKind.True => "通过", JsonValueKind.False => "未通过", _ => "未判定",
        } : "未判定";
        _ctaNote.Text = $"{first}\n\n{second}\n\n跨市场对照{verdict}，仅供研究。";
    }

    private bool _editingStrategy;
    private int _catalogRevision;

    private void UpdateStrategyActions()
    {
        bool canEdit = ResearchCurrent && !_host.PrivacyMasked && !_editingStrategy;
        _importStrategy.IsEnabled = canEdit;
        _showStrategy.IsEnabled = canEdit && _gridStrats.SelectedItem is StrategyEntry { Readable: true };
        _removeStrategy.IsEnabled = canEdit && _gridStrats.SelectedItem is StrategyEntry { Editable: true };
    }

    private async Task LoadStrategiesAsync(bool force)
    {
        if (!ResearchCurrent || !force && _stratLoaded) return;
        int revision = ++_catalogRevision;
        var rows = await StrategyCatalog.LoadAsync(_host);
        if (!ResearchCurrent || revision != _catalogRevision) return;
        _stratLoaded = rows != null;
        _gridStrats.SetRows(rows ?? [], row => [row.Name, row.IsCustom ? "自定义" : "内置"]);
        UpdateStrategyActions();
    }

    private async Task ViewStrategySourceAsync()
    {
        if (_gridStrats.SelectedItem is not StrategyEntry { Readable: true } row || !_showStrategy.IsEnabled) return;
        string code = await StrategyCatalog.SourceAsync(_host, row.Id);
        if (!ResearchCurrent || _host.PrivacyMasked || !ReferenceEquals(_gridStrats.SelectedItem, row) || _activeTab != "strategies") return;
        if (code.Length > 0) _host.ShowCode(row.Name, code);
        else _host.Notify("无法核实策略源码。", true);
    }

    private async Task ChangeStrategyAsync(bool import)
    {
        if (_editingStrategy || _host.PrivacyMasked || !ResearchCurrent || _activeTab != "strategies") return;
        _editingStrategy = true;
        UpdateStrategyActions();
        bool Current() => ResearchCurrent && _activeTab == "strategies" && !_host.PrivacyMasked;
        try
        {
            if (!import)
            {
                if (_gridStrats.SelectedItem is StrategyEntry row &&
                    await StrategyCatalog.DeleteAsync(_host, row, () => Current() && ReferenceEquals(_gridStrats.SelectedItem, row)))
                    await LoadStrategiesAsync(true);
                return;
            }
            var top = TopLevel.GetTopLevel(this);
            if (top?.StorageProvider == null) return;
            var files = await top.StorageProvider.OpenFilePickerAsync(new FilePickerOpenOptions
            {
                Title = "选择策略文件", AllowMultiple = false,
                FileTypeFilter = [new FilePickerFileType("策略脚本") { Patterns = ["*.py"] }],
            });
            if (!Current() || files.Count != 1 || files[0].TryGetLocalPath() is not string path) return;
            if (new FileInfo(path).Length > StrategyCatalog.MaxBytes) { _host.Notify("文件不能超过 256 KB。", true); return; }
            string code = await File.ReadAllTextAsync(path);
            if (await StrategyCatalog.UploadAsync(_host, Path.GetFileName(path), code, Current) != null)
                await LoadStrategiesAsync(true);
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
        {
            if (Current()) _host.Notify("无法读取所选文件。", true);
        }
        finally { _editingStrategy = false; UpdateStrategyActions(); }
    }
}
