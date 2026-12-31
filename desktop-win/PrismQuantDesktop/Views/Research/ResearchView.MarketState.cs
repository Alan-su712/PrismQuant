using System.Text.Json;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Layout;
using Avalonia.Media;
using PrismQuantDesktop.Controls;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Views;

public sealed partial class ResearchView
{
    private int _stateRevision, _flowRevision;
    private string _statePage = "profile";
    private WorkspaceTabs _stateTabs = null!;
    private MarketChannelPicker _flowPicker = null!;
    private readonly TextBlock _txtRegName = KpiVal(), _txtRegProb = KpiSub();
    private readonly TextBlock _kRegVol = KpiVal(), _kRegRv = KpiSub(), _kRegDur = KpiVal(), _kRegRet = KpiVal();
    private readonly TextBlock _stateShare = KpiSub(), _stateWin = KpiSub();
    private readonly TextBlock _txtRegNote = KpiSub(), _txtVpMeta = KpiSub(), _txtFpMeta = KpiSub();
    private readonly LineChartControl _stateChart = new() { EmptyText = "暂无该标的的历史价格" };
    private readonly LineChartControl _fpChart = new() { EmptyText = "暂无可核对来源的成交分布" };
    private readonly SkiaMarketGrid _gridRegStats = Table(), _gridFp = Table(), _stateSegments = Table(), _volumeLevels = Table();
    private readonly SkiaMatrixHeatmap _regMatrixHeatmap = new() { CorrelationMode = false, ShowPercent = true, EmptyText = "暂无完整的转移概率" };
    private readonly ContentControl _statePlot = new() { HorizontalContentAlignment = HorizontalAlignment.Stretch, VerticalContentAlignment = VerticalAlignment.Stretch };
    private readonly ContentControl _stateDetail = new() { HorizontalContentAlignment = HorizontalAlignment.Stretch, VerticalContentAlignment = VerticalAlignment.Stretch };
    private Control _statePrice = null!, _stateFlow = null!;

    private Control BuildRegimeAndFootprintPane()
    {
        var metrics = UiFactory.KpiStrip(
            UiFactory.KpiGlassCard("当前状态", _txtRegName, _txtRegProb),
            UiFactory.KpiGlassCard("状态年化波动", _kRegVol, _kRegRv),
            UiFactory.KpiGlassCard("平均持续时间", _kRegDur, _stateShare),
            UiFactory.KpiGlassCard("历史年化收益", _kRegRet, _stateWin));
        _gridRegStats.SetColumns(new("状态", 0, 1.35f, GridColKind.Symbol), new("占比", kind: GridColKind.Numeric),
            new("波动", kind: GridColKind.Numeric), new("年化收益", 0, 1.38f, GridColKind.Pnl), new("胜率", kind: GridColKind.Numeric));
        _stateSegments.SetColumns(new("状态", kind: GridColKind.Symbol), new("开始", 0, 1.42f), new("结束", 0, 1.42f),
            new("根数", kind: GridColKind.Numeric), new("平均概率", kind: GridColKind.Numeric), new("区间收益", kind: GridColKind.Pnl));
        _volumeLevels.SetColumns(new("价格", kind: GridColKind.Symbol), new("成交量", kind: GridColKind.Numeric),
            new("成交额", kind: GridColKind.Numeric), new("净流量估算", kind: GridColKind.Pnl),
            new("占比", kind: GridColKind.Numeric), new("区域", 76));
        _gridFp.SetColumns(new("结束时间", 0, 1.6f), new("末价", kind: GridColKind.Numeric), new("成交峰", kind: GridColKind.Numeric),
            new("净成交额", kind: GridColKind.Pnl));

        var states = SplitReport(UiFactory.BentoPane("状态统计", _gridRegStats),
            UiFactory.BentoPane("状态转移概率", new TextBlock { Text = "行代表当前，列代表下一期", Classes = { "muted" }, FontSize = UiScale.Caption },
                _regMatrixHeatmap), 0.85);
        _stateTabs = new WorkspaceTabs([("profile", "分价成交"), ("segments", "历史区间"), ("flow", "短时成交")],
            _statePage, SelectStatePage);
        _flowPicker = new MarketChannelPicker(_host, CtaMarket(Market));
        _host.ChannelChanged += OnFlowChannelChanged;
        var header = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*"), ColumnSpacing = UiScale.Gap };
        header.Children.Add(_stateTabs);
        foreach (var field in new Control[] { _txtVpMeta, _flowPicker })
        {
            field.HorizontalAlignment = HorizontalAlignment.Right;
            field.VerticalAlignment = VerticalAlignment.Center;
            field.Margin = new Thickness(0, 0, 10, 0);
            Grid.SetColumn(field, 1);
            header.Children.Add(field);
        }
        _statePrice = UiFactory.BentoPane("价格与市场状态", _txtRegNote, _stateChart);
        _stateFlow = UiFactory.BentoPane("短时成交分布", _txtFpMeta, _fpChart);
        SelectStatePage(_statePage);
        var study = SplitReport(_statePlot, Rows("Auto,*", header, _stateDetail), 1.35);
        var body = SideBySide(study, states, 1.63);
        body.ColumnDefinitions[2].MinWidth = 358;
        return Rows("Auto,*", metrics, body);
    }

    private void SelectStatePage(string page)
    {
        _statePage = page;
        _stateTabs.Select(page);
        _flowPicker.IsVisible = page == "flow";
        _txtVpMeta.IsVisible = page == "profile";
        _statePlot.Content = page == "flow" ? _stateFlow : _statePrice;
        _stateDetail.Content = page switch { "segments" => _stateSegments, "flow" => _gridFp, _ => _volumeLevels };
        _flowRevision++;
        if (page == "flow") _ = LoadFootprintAsync();
    }

    private void OnFlowChannelChanged(string market)
    {
        if (market != CtaMarket(Market)) return;
        _flowRevision++;
        _flowPicker.Sync(market);
        if (_statePage == "flow" && _activeTab == "status" && IsEffectivelyVisible) _ = LoadFootprintAsync();
    }

    private async Task LoadMarketStateAsync(bool force)
    {
        int revision = ++_stateRevision;
        string market = Market, symbol = Symbol, interval = Interval;
        int limit = Limit;
        _flowPicker.Sync(CtaMarket(market));
        RenderRegime(default);
        RenderVolumeProfile(default);
        _txtRegNote.Text = "正在读取样本…";
        var body = new { market, symbol, interval, limit };
        async Task ReadAsync(string key, string path, Action<JsonElement> render)
        {
            if (!force && DesktopCacheService.TryGet(key, out var cached, out var saved, TimeSpan.FromMinutes(15)) &&
                saved <= DateTime.UtcNow && MatchesSample(cached) && !Synthetic(cached))
            {
                render(cached);
                return;
            }
            var res = await _host.Api.PostAsync(path, body, timeoutSec: 90);
            if (!ResearchCurrent || revision != _stateRevision || symbol != Symbol || market != Market ||
                interval != Interval || limit != Limit) return;
            if (!res.Ok || !MatchesSample(res.Data))
            {
                render(default);
                if (path.EndsWith("/regime"))
                    _txtRegNote.Text = res.Ok ? "样本身份不符，请重新同步" : $"{symbol} · 状态计算失败，请同步样本后刷新";
                return;
            }
            if (!Synthetic(res.Data)) DesktopCacheService.SetForSession(key, res.Data, _researchSession);
            render(res.Data);
        }
        await Task.WhenAll(
            ReadAsync(BackgroundWarmupService.ResearchRegKey(market, symbol, interval, limit), "/api/research/regime", RenderRegime),
            ReadAsync(BackgroundWarmupService.ResearchFeatKey(market, symbol, interval, limit), "/api/research/features", RenderVolumeProfile),
            _statePage == "flow" ? LoadFootprintAsync() : Task.CompletedTask);
    }

    private static readonly string[] Regimes = ["trend_up", "trend_down", "range", "high_vol"];

    private static Color PhaseColor(string key, bool light) => key switch
    {
        "trend_up" => light ? Color.FromRgb(4, 119, 87) : Color.FromRgb(26, 205, 146),
        "trend_down" => light ? Color.FromRgb(194, 43, 63) : Color.FromRgb(255, 101, 108),
        "high_vol" => light ? Color.FromRgb(151, 95, 10) : Color.FromRgb(245, 176, 57),
        _ => light ? Color.FromRgb(75, 93, 123) : Color.FromRgb(154, 173, 204),
    };

    private static string ResearchSource(JsonElement d) => Synthetic(d) ? "合成样本" : d.GetObj("data_meta").GetStr("source") switch
    {
        "" => "来源未标明", "caller_supplied_candles" or "caller_supplied_panel" => "指定样本",
        string s when s.StartsWith("duckdb:") => $"本地 · {s[7..]}",
        string s => s,
    };

    private void RenderRegime(JsonElement d)
    {
        string code = d.GetStr("current_regime");
        bool known = Regimes.Contains(code);
        _txtRegName.Text = known ? RegimeNameCn(code) : "待识别";
        _txtRegName.Foreground = new SolidColorBrush(PhaseColor(code, _stateChart.IsLightTheme));
        _txtRegProb.Text = d.GetDouble("current_prob") is double p and >= 0 and <= 1 ? $"{p * 100:0.0}%" : "--";
        var stats = d.GetArr("regime_stats");
        var current = stats.FirstOrDefault(s => known && s.GetStr("regime") == code);
        _kRegVol.Text = Rate(current.GetDouble("ann_vol_pct"));
        _kRegRv.Text = "实现波动  " + Metric(current, "avg_rv_bps", "0.0", " 基点");
        _kRegDur.Text = Metric(current, "avg_duration_bars", "0.0", " 根");
        _stateShare.Text = "样本占比  " + Rate(current.GetDouble("share_pct"));
        _stateWin.Text = "单根胜率  " + Rate(current.GetDouble("bar_win_rate_pct"));
        double? ret = current.GetDouble("ann_ret_pct");
        _kRegRet.Text = JsonExt.FmtPct(ret);
        _kRegRet.Foreground = UiFactory.ResBrush(ret > 0 ? "GainBrush" : ret < 0 ? "LossBrush" : "TextPrimaryBrush", "#8798AC");
        _gridRegStats.SetRows(stats, row => [RegimeNameCn(row.GetStr("regime")), Rate(row.GetDouble("share_pct")),
            Rate(row.GetDouble("ann_vol_pct")), JsonExt.FmtPct(row.GetDouble("ann_ret_pct")), Rate(row.GetDouble("bar_win_rate_pct"))]);
        _stateSegments.SetRows(d.GetArr("segments").AsEnumerable().Reverse(), row =>
            [RegimeNameCn(row.GetStr("regime")), StudyDate(row.GetDouble("start_ts")), StudyDate(row.GetDouble("end_ts")),
             Metric(row, "bar_count", "0"), Rate(row.GetDouble("avg_prob") * 100), JsonExt.FmtPct(row.GetDouble("return_pct"))]);
        RenderTransition(d.GetObj("transition_matrix"));

        var bars = d.GetArr("candles");
        var regimes = d.GetArr("regimes");
        int stride = d.GetDouble("chart_stride") is double n and >= 1 and <= 20000 && n == Math.Truncate(n) ? (int)n : 0;
        var prices = bars.Select(b => b.GetDouble("c") is double v and > 0 ? v : double.NaN).ToList();
        var positions = new List<int>(bars.Count);
        if (d.TryProp("chart_indices", out var raw))
        {
            if (raw.ValueKind == JsonValueKind.Array && raw.GetArrayLength() == bars.Count)
            {
                foreach (var index in raw.EnumerateArray())
                {
                    if (index.ValueKind != JsonValueKind.Number || !index.TryGetInt32(out int k) || k < 0 ||
                        k >= regimes.Count || positions.Count > 0 && k <= positions[^1]) break;
                    positions.Add(k);
                }
            }
        }
        else if (stride > 0)
        {
            for (int k = 0; k < regimes.Count; k += stride) positions.Add(k);
            if (positions.Count > 0 && positions.Count + 1 == bars.Count && positions[^1] != regimes.Count - 1)
                positions.Add(regimes.Count - 1);
        }
        bool aligned = positions.Count > 0 && positions.Count == bars.Count;
        var phases = aligned ? positions.Select(k =>
        {
            string key = regimes[k].ToString();
            return Regimes.Contains(key) ? new ChartPhase(RegimeNameCn(key), PhaseColor(key, _stateChart.IsLightTheme)) : default;
        }).ToArray() : null;
        string sampling = !aligned && bars.Count > 0 ? "  ·  状态未对齐" : aligned && positions[^1] != regimes.Count - 1 ?
            "  ·  取样未含末柱" : stride > 1 ? $"  ·  每 {stride} 根取样" : "";
        _txtRegNote.Text = d.ValueKind == JsonValueKind.Object
            ? $"{Symbol}  ·  {Interval}  ·  {ResearchSource(d)}" + sampling
            : "没有匹配的状态样本";
        ToolTip.SetTip(_txtRegNote, _txtRegNote.Text);
        _stateChart.SetData(prices.Count(double.IsFinite) >= 2
            ? [new ChartSeries("收盘价", Color.Parse("#448DF4"), prices) { Phases = phases }] : [],
            bars.Select(row => FmtUnix(row.GetDouble("t"), Interval != "1d")).ToList());
    }

    private string StudyDate(double? stamp)
    {
        if (stamp is not double t || t is <= 0 or > 253402300799) return "--";
        return Interval == "1d" ? DateTimeOffset.FromUnixTimeSeconds((long)t).ToString("yyyy-MM-dd") : FmtUnix(t, true);
    }

    private void RenderTransition(JsonElement matrix)
    {
        _regMatrixHeatmap.SetMatrix([], [], new double[0, 0]);
        var keys = matrix.GetArr("labels").Select(e => e.ToString()).ToArray();
        var rows = matrix.GetArr("matrix");
        if (rows.Count != 4 || keys.Length != 4 || !Regimes.All(key => keys.Contains(key))) return;
        var values = new double[4, 4];
        for (int r = 0; r < 4; r++)
        {
            if (rows[r].ValueKind != JsonValueKind.Array || rows[r].GetArrayLength() != 4) return;
            double sum = 0;
            for (int c = 0; c < 4; c++)
            {
                var cell = rows[r][c];
                if (cell.ValueKind != JsonValueKind.Number || !cell.TryGetDouble(out double v) || v is < 0 or > 1) return;
                values[r, c] = v;
                sum += v;
            }
            if (Math.Abs(sum - 1) > .001) return;
        }
        var names = keys.Select(key => key switch { "range" => "震荡", "high_vol" => "高波", _ => RegimeNameCn(key)[..2] }).ToArray();
        _regMatrixHeatmap.SetMatrix(names, names, values);
    }

    private void RenderVolumeProfile(JsonElement data)
    {
        var vp = data.GetObj("volume_profile");
        var bins = vp.GetArr("bins").Where(row => row.GetDouble("price_mid") > 0).ToList();
        if (!MarketChannel.Confirmed(vp, "ok") || bins.Count == 0)
        {
            _volumeLevels.Clear();
            _txtVpMeta.Text = "等待匹配的价位数据";
            ToolTip.SetTip(_txtVpMeta, null);
            return;
        }
        string Px(string key) => vp.GetDouble(key) is double v and > 0 ? JsonExt.FmtPx(v) : "--";
        _txtVpMeta.Text = $"{(Synthetic(data) ? "合成样本  ·  " : "")}成交峰 {Px("poc_price")}  ·  价值区 {Px("val_price")} – {Px("vah_price")}";
        ToolTip.SetTip(_txtVpMeta, $"{_txtVpMeta.Text}\n{ResearchSource(data)}  ·  占比按成交额计算");
        double max = bins.Max(row => row.GetDouble("total_notional") ?? 0);
        _volumeLevels.SetRows(bins.OrderByDescending(row => row.GetDouble("price_mid")), row =>
            [JsonExt.FmtPx(row.GetDouble("price_mid")), ShortNumber(row.GetDouble("total_volume")),
                ShortNumber(row.GetDouble("total_notional")), ShortNumber(row.GetDouble("delta_notional")),
                Metric(row, "pct_of_total", "0.00", "%"), row.GetBool("is_poc") ? "成交峰" : row.GetBool("in_value_area") ? "价值区" : ""],
            row => (max > 0 ? 100 * (row.GetDouble("total_notional") ?? 0) / max : 0, Math.Sign(row.GetDouble("delta_notional") ?? 0)));
    }

    private static string ShortNumber(double? number) => number is not double n ? "--" : Math.Abs(n) switch
    {
        >= 1_000_000_000 => $"{n / 1_000_000_000:0.00}B", >= 1_000_000 => $"{n / 1_000_000:0.00}M",
        >= 10_000 => $"{n / 1000:0.00}K", _ => $"{n:0.##}",
    };

    private async Task LoadFootprintAsync()
    {
        int revision = ++_flowRevision;
        var feed = _host.Channel(CtaMarket(Market));
        string symbol = Symbol;
        int limit = Limit;
        _fpChart.SetData([]);
        _gridFp.Clear();
        _txtFpMeta.Text = $"正在读取{feed.Label}…";
        ToolTip.SetTip(_txtFpMeta, null);
        var response = await _host.Api.PostAsync("/api/research/footprint", new
        {
            market = feed.Market, symbol, limit, venue = feed.Venue, product_type = feed.Product, num_bars = 24,
        }, timeoutSec: 45);
        if (!ResearchCurrent || revision != _flowRevision || feed != _host.Channel(CtaMarket(Market)) ||
            _statePage != "flow" || Symbol != symbol || Limit != limit) return;
        var data = response.Data;
        string source = data.GetStr("source").Replace("duckdb:", "", StringComparison.OrdinalIgnoreCase).ToLowerInvariant();
        string kind = data.GetStr("data_kind");
        var label = (feed.Venue, feed.Product, source, kind) switch
        {
            (_, "equity", _, "minute_estimate") when source == $"{feed.Venue}_1m_bvc" => "分钟线估算",
            ("binance", "spot", "binance_vision_aggtrades", "aggregate_trade") => "聚合成交",
            ("binance", "perpetual", "binance_fapi_aggtrades", "aggregate_trade") => "聚合成交",
            ("bybit", "perpetual", "bybit_v5_trades", "trade") or ("okx", "perpetual", "okx_v5_trades", "trade")
                when MarketChannel.Confirmed(data, "is_real_ticks") => "逐笔成交",
            _ => "",
        };
        var bars = data.GetArr("footprint_bars");
        if (!response.Ok || !MarketChannel.Confirmed(data, "ok") || label.Length == 0 || bars.Count == 0 ||
            MarketChannel.Normalize(data.GetStr("venue")) != feed.Venue || data.GetStr("product_type") != feed.Product ||
            data.GetStr("symbol") != symbol)
        {
            _txtFpMeta.Text = $"{feed.Label} · 暂无可核实的成交分布";
            return;
        }
        _txtFpMeta.Text = $"{feed.Label}  ·  {label}  ·  {Metric(data, "span_minutes", "0.0", " 分钟")}";
        ToolTip.SetTip(_txtFpMeta, $"{symbol}  ·  {data.GetStr("source")}\n{_txtFpMeta.Text}，与主图周期独立");
        string Time(JsonElement row) => row.GetDouble("t_end") is double t and > 0 and < 253402300799
            ? DateTimeOffset.FromUnixTimeSeconds((long)t).AtDisplayZone().ToString("MM-dd HH:mm:ss") : "--";
        var lines = new List<ChartSeries>();
        foreach (var (key, name, color) in new[] { ("c", "末价", "#448DF4"), ("poc", "成交峰", "#DA9B2B") })
        {
            var values = bars.Select(b => b.GetDouble(key) is double v and > 0 ? v : double.NaN).ToList();
            if (values.Count(double.IsFinite) >= 2) lines.Add(new ChartSeries(name, Color.Parse(color), values));
        }
        _fpChart.SetData(lines, bars.Select(Time).ToList());
        _gridFp.SetRows(bars.AsEnumerable().Reverse(), row => [Time(row), JsonExt.FmtPx(row.GetDouble("c")),
            JsonExt.FmtPx(row.GetDouble("poc")), ShortNumber(row.GetDouble("delta"))]);
    }
}
