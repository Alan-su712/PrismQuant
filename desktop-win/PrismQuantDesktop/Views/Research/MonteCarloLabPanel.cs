using System.Globalization;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Layout;
using Avalonia.Media;
using Avalonia.Platform;
using Avalonia.Rendering.SceneGraph;
using Avalonia.Skia;
using PrismQuantDesktop.Controls;
using PrismQuantDesktop.Services;
using SkiaSharp;

namespace PrismQuantDesktop.Views.Research;

public sealed class MonteCarloLabPanel : UserControl, IDisposable
{
    private readonly WorkstationHost _host;
    private readonly ComboBox _cmbSym;
    private readonly ComboBox _cmbHorizon;
    private readonly ComboBox _cmbLev;
    private readonly ComboBox _cmbShock;
    private readonly Button _btnRun;

    private readonly TextBlock _kP50 = MakeVal();
    private readonly TextBlock _kP50Sub = MakeSub();
    private readonly TextBlock _kCvar = MakeVal();
    private readonly TextBlock _kCvarSub = MakeSub();
    private readonly TextBlock _kDdProb = MakeVal();
    private readonly TextBlock _kDdSub = MakeSub();
    private readonly TextBlock _kSharpe = MakeVal();
    private readonly TextBlock _kSharpeSub = MakeSub();
    private readonly TextBlock _txtSummary = new()
    {
        FontSize = UiScale.Caption, Classes = { "muted" }, TextWrapping = TextWrapping.Wrap,
        Margin = new Thickness(UiScale.Inset, 0, UiScale.Inset, UiScale.Unit),
    };
    private readonly TextBlock _readout = new() { FontSize = UiScale.Caption, Classes = { "mono" } };
    private readonly SkiaMonteCarloFanChart _fanChart = new();
    private readonly SkiaMetricBars _ddBars = new() { PrimaryLegend = "最大回撤 (%)", Bidirectional = false };
    private readonly SkiaMarketGrid _gridStats = new() { HeaderHeight = 25, FitRowHeight = 26, EmptyText = "暂无计算结果" };
    private readonly MarketChannelPicker _source;
    private readonly long _session = DesktopCacheService.SessionVersion;
    private int _revision, _seed = 2026;
    private bool _disposed, _loading;
    private double[] _lastEmpiricalReturns = [];
    private string _sample = "";
    private string[] Selection => UiFactory.GetComboTag(_cmbSym, "tradfi:SPY").Split(':');

    private static TextBlock MakeVal() => new() { Text = "--", FontSize = UiScale.Heading, FontWeight = FontWeight.Bold, Classes = { "mono" } };
    private static TextBlock MakeSub() => new() { Text = "--", FontSize = UiScale.Micro, Classes = { "caption", "mono" } };

    public MonteCarloLabPanel(WorkstationHost host)
    {
        _host = host;

        _cmbSym = UiFactory.MakeCombo([
            ("SPY · 标普500", "tradfi:SPY"),
            ("QQQ · 纳指100", "tradfi:QQQ"),
            ("NVDA · 英伟达", "tradfi:NVDA"),
            ("AAPL · 苹果", "tradfi:AAPL"),
            ("AVGO · 博通", "tradfi:AVGO"),
            ("MU · 美光", "tradfi:MU"),
            ("BTCUSDT · 比特币", "crypto:BTCUSDT"),
            ("ETHUSDT · 以太坊", "crypto:ETHUSDT"),
            ("SOLUSDT · Solana", "crypto:SOLUSDT"),
        ], 168, 0);
        _source = new MarketChannelPicker(host, Selection[0]);
        _cmbHorizon = UiFactory.MakeCombo([("30 日", "30"), ("90 日", "90"), ("180 日", "180"), ("252 日", "252")], 96, 1);
        _cmbLev = UiFactory.MakeCombo([("1 倍", "1.0"), ("1.5 倍", "1.5"), ("2 倍", "2.0"), ("3 倍", "3.0"), ("5 倍", "5.0")], 94, 0);
        _cmbShock = UiFactory.MakeCombo([("按历史波动", "none"), ("单日冲击 −20%", "crash20"), ("单日冲击 −35%", "liq35"), ("波动率翻倍", "vol2x")], 154, 0);
        _btnRun = new Button { Content = "运行模拟", Classes = { "primary" } };
        _btnRun.Click += async (_, _) => await RunSimulationAsync(false);
        var reseed = new Button { Content = "重新抽样", Classes = { "ghost" } };
        ToolTip.SetTip(reseed, "更换随机种子，沿用同一份日线样本");
        reseed.Click += async (_, _) => { _seed = Random.Shared.Next(); await RunSimulationAsync(false); };
        foreach (var input in new[] { _cmbHorizon, _cmbLev, _cmbShock })
            input.SelectionChanged += async (_, _) => await RunSimulationAsync(false);
        _cmbSym.SelectionChanged += (_, _) => ChangeSource(Selection[0]);
        _host.ChannelChanged += ChangeSource;

        var tools = new WrapPanel { Margin = new Thickness(0, UiScale.Unit, 0, 0) };
        foreach (Control c in new Control[] { _cmbSym, _source, _cmbHorizon, _cmbLev, _cmbShock, _btnRun, reseed })
        {
            c.Margin = new Thickness(0, 0, UiScale.Gap, UiScale.Unit);
            tools.Children.Add(c);
        }

        var kpiRow = UiFactory.KpiStrip(
            UiFactory.KpiGlassCard("期末净值中位数", _kP50, _kP50Sub),
            UiFactory.KpiGlassCard("最差 5% 平均收益", _kCvar, _kCvarSub),
            UiFactory.KpiGlassCard("最大回撤超 20% 的占比", _kDdProb, _kDdSub),
            UiFactory.KpiGlassCard("年化夏普中位数", _kSharpe, _kSharpeSub));

        _fanChart.DayChanged = ShowDay;
        var fan = UiFactory.BentoPane("净值分布   500 条路径", _readout, _fanChart);
        _gridStats.SetColumns(new("指标", 136), new("数值", 100, kind: GridColKind.Numeric), new("口径", 0, 1));
        var dd = UiFactory.BentoPane("最大回撤分位", _ddBars);
        var table = UiFactory.BentoPane("样本与结果", _gridStats);
        var bottom = new Grid { ColumnDefinitions = new ColumnDefinitions("39*,61*"), ColumnSpacing = UiScale.Gap };
        Grid.SetColumn(table, 1);
        bottom.Children.Add(dd);
        bottom.Children.Add(table);
        var root = new Grid { RowDefinitions = new RowDefinitions("Auto,Auto,1.45*,*,Auto"), RowSpacing = UiScale.Gap };
        Grid.SetRow(kpiRow, 1);
        Grid.SetRow(fan, 2);
        Grid.SetRow(bottom, 3);
        Grid.SetRow(_txtSummary, 4);
        root.Children.Add(tools);
        root.Children.Add(kpiRow);
        root.Children.Add(fan);
        root.Children.Add(bottom);
        root.Children.Add(_txtSummary);
        Content = root;
    }

    public void ApplyTheme(bool isLight)
    {
        _fanChart.IsLightTheme = isLight;
        _ddBars.IsLightTheme = isLight;
    }

    private void ChangeSource(string market)
    {
        if (market != Selection[0]) return;
        _source.Sync(market);
        Clear(true);
        if (IsEffectivelyVisible) _ = RunSimulationAsync(false);
    }

    public void Dispose()
    {
        _disposed = true;
        _revision++;
        _host.ChannelChanged -= ChangeSource;
    }

    private void Clear(bool samples)
    {
        ++_revision;
        _loading = false;
        _btnRun.IsEnabled = true;
        if (samples) _lastEmpiricalReturns = [];
        _kP50.Text = _kCvar.Text = _kDdProb.Text = _kSharpe.Text = "--";
        _kP50Sub.Text = _kCvarSub.Text = _kDdSub.Text = _kSharpeSub.Text = "";
        _txtSummary.Text = _readout.Text = "";
        _fanChart.SetResult(null);
        _ddBars.SetItems([]);
        _gridStats.SetRows([]);
    }

    public Task RefreshAsync(bool force = false) =>
        !force && (_loading || _lastEmpiricalReturns.Length > 0) ? Task.CompletedTask : RunSimulationAsync(force);

    private async Task RunSimulationAsync(bool forceFetch)
    {
        if (_disposed || _session != DesktopCacheService.SessionVersion) return;
        var parts = Selection;
        var feed = _host.Channel(parts[0]);
        string symbol = parts[1];
        Clear(forceFetch);
        int revision = _revision;
        bool Current() => !_disposed && _session == DesktopCacheService.SessionVersion && revision == _revision;
        int horizon = int.Parse(UiFactory.GetComboTag(_cmbHorizon, "90"), CultureInfo.InvariantCulture);
        double lev = double.Parse(UiFactory.GetComboTag(_cmbLev, "1.0"), CultureInfo.InvariantCulture);
        string shock = UiFactory.GetComboTag(_cmbShock, "none");
        int days = feed.IsEquity ? 252 : 365, seed = _seed;
        _loading = true;
        _btnRun.IsEnabled = false;
        _txtSummary.Text = $"{feed.Label}   {symbol}   正在读取日线样本…";
        try
        {
            if (_lastEmpiricalReturns.Length == 0)
            {
                var history = await ResearchHistory.LoadAsync(_host, feed, symbol, "1d", 500, forceFetch);
                if (!Current()) return;
                if (history == null || history.Bars.Count < 25)
                {
                    _txtSummary.Text = history == null ? $"{feed.Label}   {symbol} 暂无可核实的日线"
                        : $"{history.Source}   {symbol} 仅有 {history.Bars.Count} 根完整日线，至少需要 25 根";
                    return;
                }
                var bars = history.Bars;
                _lastEmpiricalReturns = bars.Skip(1).Select((b, i) => b.Close / bars[i].Close - 1).ToArray();
                _sample = $"{history.Source}   {symbol}   截至 {KlineChartControl.FmtTsFull(bars[^1].Ts, "1d")}";
            }

            var returns = _lastEmpiricalReturns;
            var sim = await Task.Run(() => ExecuteBlockBootstrap(returns, horizon, lev, shock, 500, 10000, seed, days));
            if (!Current()) return;
            if (sim == null)
            {
                _txtSummary.Text = "样本或杠杆导致数值溢出，未生成模拟结果";
                return;
            }
            _fanChart.SetResult(sim);
            _kP50.Text = Value(sim.P50[^1]);
            _kP50Sub.Text = $"收益 {sim.P50[^1] / 100 - 100:+0.00;-0.00;0.00}%";
            _kCvar.Text = $"{sim.TailReturnPct:+0.00;-0.00;0.00}%";
            _kCvarSub.Text = $"平均终值 {Value(sim.TailAverage)}";
            _kDdProb.Text = $"{sim.ProbDdGt20:F1}%";
            _kDdSub.Text = $"期末不足一半 {sim.ProbBelowHalf:F1}%";
            _kSharpe.Text = sim.SharpeP50?.ToString("F2") ?? "—";
            _kSharpeSub.Text = sim.SharpeP50.HasValue ? $"P10 {sim.SharpeP10:F2}    P90 {sim.SharpeP90:F2}" : "波动为零或路径归零";
            string eventDay = shock is "crash20" or "liq35" ? $"   冲击在第 {horizon / 4} 日" : "";
            _txtSummary.Text = $"{_sample}   {returns.Length} 个日收益   初始 10,000 {(feed.IsEquity ? "美元" : "USDT")}   每 5 日连续抽样   种子 {seed}{eventDay}   不含费用与强平规则";

            _ddBars.SetItems([
                new("P50", sim.DdP50, $"{sim.DdP50:F1}%"),
                new("P75", sim.DdP75, $"{sim.DdP75:F1}%"),
                new("P90", sim.DdP90, $"{sim.DdP90:F1}%"),
                new("P95", sim.DdP95, $"{sim.DdP95:F1}%"),
                new("P99", sim.DdP99, $"{sim.DdP99:F1}%"),
            ]);
            var rows = new (string K, string V, string Note)[]
            {
                ("期末盈利占比", $"{sim.ProbProfit:F1}%", "期末净值高于起点"),
                ("期末净值 P5", Value(sim.P5[^1]), "模拟终值的第 5 百分位"),
                ("期末净值 P95", Value(sim.P95[^1]), "模拟终值的第 95 百分位"),
                ("样本年化波动", $"{sim.EmpiricalAnnVolPct:F1}%", $"日收益样本标准差 × √{days}"),
                ("有效夏普样本", $"{sim.SharpeCount} / 500", $"无风险利率取零，按 {days} 日年化"),
            };
            _gridStats.SetRows(rows, r => [r.K, r.V, r.Note]);
        }
        finally
        {
            if (Current()) { _loading = false; _btnRun.IsEnabled = true; }
        }
    }

    private static string Value(double x) => x >= 1e7 ? x.ToString("0.00E+0") : x.ToString("N0");

    private void ShowDay(SimResult res, int day) =>
        _readout.Text = $"第 {day} 日     P5  {Value(res.P5[day])}     P50  {Value(res.P50[day])}     P95  {Value(res.P95[day])}";


    internal sealed record SimResult(
        double InitialEquity,
        int Horizon,
        double[] P5,
        double[] P25,
        double[] P50,
        double[] P75,
        double[] P95,
        double[][] SamplePaths,
        double TailReturnPct,
        double TailAverage,
        double ProbProfit,
        double ProbDdGt20,
        double ProbBelowHalf,
        double DdP50,
        double DdP75,
        double DdP90,
        double DdP95,
        double DdP99,
        double? SharpeP10,
        double? SharpeP50,
        double? SharpeP90,
        int SharpeCount,
        double EmpiricalAnnVolPct);

    private static SimResult? ExecuteBlockBootstrap(double[] rets, int horizon, double lev, string shock, int paths,
        double initialEquity, int seed, int yearDays)
    {
        int n = rets.Length;
        const int blockLen = 5; // 5 日块抽样，保留波动率聚集与自相关
        double mean = rets.Average();
        double var = rets.Sum(r => (r - mean) * (r - mean)) / Math.Max(1, n - 1);
        double annVolPct = Math.Sqrt(var * yearDays) * 100;
        if (!double.IsFinite(annVolPct)) return null;

        double volMult = shock == "vol2x" ? 2.0 : 1.0;
        double jumpDrop = shock == "crash20" ? -0.20 : (shock == "liq35" ? -0.35 : 0.0);
        int shockDay = Math.Max(3, horizon / 4);

        var allPaths = new double[paths][];
        var maxDds = new double[paths];
        var sharpes = new double[paths];

        Parallel.For(0, paths, p =>
        {
            var rng = new Random(unchecked(seed + p * 7919));
            var eq = new double[horizon + 1];
            eq[0] = initialEquity;
            double peak = initialEquity;
            double maxDd = 0.0;
            double average = 0, squares = 0;

            int t = 1;
            while (t <= horizon)
            {
                int start = rng.Next(n - blockLen + 1);
                for (int b = 0; b < blockLen && t <= horizon; b++, t++)
                {
                    if (eq[t - 1] == 0) continue;
                    double raw = rets[start + b];
                    double r = (mean + (raw - mean) * volMult + (t == shockDay ? jumpDrop : 0)) * lev;
                    double nextEq = eq[t] = eq[t - 1] * Math.Max(0, 1 + r);
                    if (nextEq > peak) peak = nextEq;
                    double dd = (peak - nextEq) / peak * 100.0;
                    if (dd > maxDd) maxDd = dd;
                    double delta = r - average;
                    average += delta / t;
                    squares += delta * (r - average);
                }
            }
            allPaths[p] = eq;
            maxDds[p] = maxDd;
            sharpes[p] = eq[^1] > 0 && squares > 0
                ? average / Math.Sqrt(squares / (horizon - 1)) * Math.Sqrt(yearDays) : double.NaN;
        });
        if (allPaths.Any(path => path.Any(v => !double.IsFinite(v)))) return null;

        var p5 = new double[horizon + 1];
        var p25 = new double[horizon + 1];
        var p50 = new double[horizon + 1];
        var p75 = new double[horizon + 1];
        var p95 = new double[horizon + 1];
        var colBuf = new double[paths];

        static double Pct(double[] sorted, double q)
        {
            int idx = Math.Clamp((int)Math.Round(q * (sorted.Length - 1)), 0, sorted.Length - 1);
            return sorted[idx];
        }

        for (int t = 0; t <= horizon; t++)
        {
            for (int p = 0; p < paths; p++) colBuf[p] = allPaths[p][t];
            Array.Sort(colBuf);
            p5[t] = Pct(colBuf, 0.05);
            p25[t] = Pct(colBuf, 0.25);
            p50[t] = Pct(colBuf, 0.50);
            p75[t] = Pct(colBuf, 0.75);
            p95[t] = Pct(colBuf, 0.95);
        }

        // 最后一列已按终值升序排列。
        var finals = colBuf;
        int tailCnt = Math.Max(1, (int)Math.Ceiling(paths * 0.05));
        double tailAvg = finals.Take(tailCnt).Average();
        if (!double.IsFinite(tailAvg)) return null;
        Array.Sort(maxDds);
        var usable = sharpes.Where(double.IsFinite).Order().ToArray();
        double? Sharpe(double q) => usable.Length == 0 ? null : Pct(usable, q);

        return new SimResult(
            initialEquity, horizon, p5, p25, p50, p75, p95,
            allPaths.Take(36).ToArray(),
            (tailAvg / initialEquity - 1) * 100, tailAvg,
            finals.Count(x => x > initialEquity) * 100.0 / paths,
            maxDds.Count(d => d > 20.0) * 100.0 / paths,
            finals.Count(x => x < initialEquity * 0.5) * 100.0 / paths,
            Pct(maxDds, 0.50), Pct(maxDds, 0.75), Pct(maxDds, 0.90), Pct(maxDds, 0.95), Pct(maxDds, 0.99),
            Sharpe(.10), Sharpe(.50), Sharpe(.90), usable.Length,
            annVolPct);
    }

    private sealed class SkiaMonteCarloFanChart : Control
    {
        private SimResult? _res;
        private bool _isLight;
        private static SKTypeface UiReg => SkiaMarketGrid.ResolveTextFace(false);
        private int _day = -1;
        private const float Left = 75, Right = 18;
        public Action<SimResult, int>? DayChanged { get; set; }

        public bool IsLightTheme { get => _isLight; set { _isLight = value; InvalidateVisual(); } }

        public SkiaMonteCarloFanChart()
        {
            PointerMoved += (_, e) =>
            {
                if (_res == null || Bounds.Width <= Left + Right) return;
                double x = e.GetPosition(this).X;
                int day = (int)Math.Round(Math.Clamp((x - Left) / (Bounds.Width - Left - Right), 0, 1) * _res.Horizon);
                if (day == _day) return;
                _day = day;
                DayChanged?.Invoke(_res, day);
                InvalidateVisual();
            };
            PointerExited += (_, _) =>
            {
                if (_res != null) SetResult(_res);
            };
        }

        public void SetResult(SimResult? res)
        {
            _res = res;
            _day = -1;
            if (res != null) DayChanged?.Invoke(res, res.Horizon);
            InvalidateVisual();
        }

        public override void Render(DrawingContext context)
        {
            base.Render(context);
            if (Bounds.Width < 164 || Bounds.Height < 72) return;
            context.Custom(new DrawOp(new Rect(0, 0, Bounds.Width, Bounds.Height), _res, _isLight, _day));
        }

        private sealed class DrawOp(Rect bounds, SimResult? res, bool isLight, int dayIndex) : ICustomDrawOperation
        {
            public Rect Bounds => bounds;
            public void Dispose() { }
            public bool Equals(ICustomDrawOperation? other) => false;
            public bool HitTest(Point p) => bounds.Contains(p);

            public void Render(ImmediateDrawingContext context)
            {
                var lease = context.TryGetFeature<ISkiaSharpApiLeaseFeature>()?.Lease();
                if (lease == null) return;
                using var _ = lease;
                var c = lease.SkCanvas;

                float w = (float)bounds.Width, h = (float)bounds.Height;
                if (res == null || res.Horizon < 2)
                {
                    using var tp = new SKPaint { IsAntialias = true, SubpixelText = true, LcdRenderText = false, Color = new SKColor(0x94, 0xA3, 0xB8), Typeface = UiReg, TextSize = 12, TextAlign = SKTextAlign.Center };
                    c.DrawText(LocaleService.Tr("选择标的与模拟条件后查看净值分布"), w * 0.5f, h * 0.5f, tp);
                    return;
                }

                float padL = Left, padR = Right, padT = 12, padB = 24;
                float plotW = Math.Max(40f, w - padL - padR);
                float plotH = Math.Max(40f, h - padT - padB);

                double minV = res.P5.Min() * 0.94;
                double maxV = res.P95.Max() * 1.05;
                if (maxV - minV < 100) { minV = Math.Max(0, minV - 500); maxV += 500; }

                float X(int t) => padL + (float)t / res.Horizon * plotW;
                float Y(double v) => padT + (float)Math.Clamp((maxV - v) / (maxV - minV), -1, 2) * plotH;
                var text = isLight ? new SKColor(0x55, 0x63, 0x75) : new SKColor(0xA6, 0xB2, 0xC2);
                using var gridP = new SKPaint { Color = isLight ? new SKColor(0x0F, 0x17, 0x2A, 0x18) : new SKColor(0xFF, 0xFF, 0xFF, 0x16), StrokeWidth = 1f };
                using var lblP = new SKPaint { IsAntialias = true, Color = text, Typeface = UiReg, TextSize = 11f, TextAlign = SKTextAlign.Right };
                int ticks = plotH < 100 ? 2 : 4;
                for (int i = 0; i <= ticks; i++)
                {
                    double val = minV + (maxV - minV) * i / ticks;
                    float py = Y(val);
                    c.DrawLine(padL, py, padL + plotW, py, gridP);
                    c.DrawText(Value(val), padL - 8, py + 4, lblP);
                }

                c.Save();
                c.ClipRect(new SKRect(padL, padT - 1, padL + plotW + 1, padT + plotH + 1));
                float y0 = Y(res.InitialEquity);
                using var baseP = new SKPaint { Color = new SKColor(0x94, 0xA3, 0xB8, 0x88), StrokeWidth = 1.1f, PathEffect = SKPathEffect.CreateDash([4f, 4f], 0) };
                c.DrawLine(padL, y0, padL + plotW, y0, baseP);

                void DrawCone(double[] lo, double[] hi, SKColor fillCol)
                {
                    using var path = new SKPath();
                    path.MoveTo(X(0), Y(hi[0]));
                    for (int t = 1; t <= res.Horizon; t++) path.LineTo(X(t), Y(hi[t]));
                    for (int t = res.Horizon; t >= 0; t--) path.LineTo(X(t), Y(lo[t]));
                    path.Close();
                    using var fp = new SKPaint { IsAntialias = true, Style = SKPaintStyle.Fill, Color = fillCol };
                    c.DrawPath(path, fp);
                }
                DrawCone(res.P5, res.P95, new SKColor(0x3B, 0x82, 0xF6, 0x24));
                DrawCone(res.P25, res.P75, new SKColor(0x38, 0xBD, 0xF8, 0x3A));

                using var spP = new SKPaint { IsAntialias = true, Style = SKPaintStyle.Stroke, StrokeWidth = 0.8f, Color = new SKColor(0x93, 0xC5, 0xFD, 0x22) };
                foreach (var arr in res.SamplePaths)
                {
                    using var p = new SKPath();
                    p.MoveTo(X(0), Y(arr[0]));
                    for (int t = 1; t <= res.Horizon; t++) p.LineTo(X(t), Y(arr[t]));
                    c.DrawPath(p, spP);
                }

                void DrawCurve(double[] arr, SKColor col, float sw)
                {
                    using var p = new SKPath();
                    p.MoveTo(X(0), Y(arr[0]));
                    for (int t = 1; t <= res.Horizon; t++) p.LineTo(X(t), Y(arr[t]));
                    using var pen = new SKPaint { IsAntialias = true, Style = SKPaintStyle.Stroke, StrokeWidth = sw, StrokeCap = SKStrokeCap.Round, Color = col };
                    c.DrawPath(p, pen);
                }
                var blue = isLight ? new SKColor(0x17, 0x5D, 0xC8) : new SKColor(0x74, 0xAE, 0xFF);
                DrawCurve(res.P95, blue.WithAlpha(170), 1.1f);
                DrawCurve(res.P5, blue.WithAlpha(170), 1.1f);
                DrawCurve(res.P50, blue, 2f);
                if (dayIndex >= 0)
                {
                    float px = X(dayIndex);
                    c.DrawLine(px, padT, px, padT + plotH, baseP);
                    using var dot = new SKPaint { Color = blue, IsAntialias = true };
                    foreach (var curve in new[] { res.P5, res.P50, res.P95 }) c.DrawCircle(px, Y(curve[dayIndex]), 3, dot);
                }
                c.Restore();
                using var xp = new SKPaint { IsAntialias = true, Color = text, Typeface = UiReg, TextSize = 10.5f, TextAlign = SKTextAlign.Center };
                for (int i = 0; i <= 4; i++)
                {
                    int day = res.Horizon * i / 4;
                    c.DrawText(day == 0 ? "起点" : $"+{day}日", X(day), padT + plotH + 16, xp);
                }
            }
        }
    }
}
