using System.Text.Json;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Layout;
using Avalonia.Media;
using PrismQuantDesktop.Controls;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Views;

/// <summary>
/// Lumen OS 专属旗舰页面：三市场共振作战墙（Mission Control · Lumen Pulse）：
/// - 中央 120fps 纯 Skia GPU 三市场跨资产共振星图（美股 TradFi × 加密 Crypto × 预测 Prediction）
/// - 顶部宏观共振评分、三市场总净值、组合 VaR 与 F11 副屏大屏墙模式一键切换
/// - 底部 Lumen Live Tape 全市场实时异动流水带（双击任意一条直达对应标的/预测/合约）
/// </summary>
public sealed class LumenMissionControlView : UserControl, IWorkstationView
{
    private readonly WorkstationHost _host;
    private readonly Action? _onToggleWallboard;

    private readonly SkiaResonanceCanvas _resonanceCanvas = new() { MinHeight = 295 };
    private readonly TextBlock _kTotalNav = MakeKpi();
    private readonly TextBlock _kResonance = MakeKpi();
    private readonly TextBlock _kMacroRegime = MakeKpi();
    private readonly TextBlock _kRiskGuard = MakeKpi();
    private readonly TextBlock _txtTapeMeta = new() { Text = "全市场实时异动流 · 0 条", FontSize = 11, Classes = { "caption", "mono" }, VerticalAlignment = VerticalAlignment.Center };
    private readonly SkiaMarketGrid _gridTape = new() { HeaderHeight = 26, RowHeight = 26, EmptyText = "正在聚合美股、加密永续与预测市场实时异动流…" };
    private readonly SkiaMetricBars _crossSignalBars = new() { Bidirectional = true, PrimaryLegend = "方向动能", EmptyText = "等待三市场方向信号…" };

    private sealed record TapeRow(string Time, string Domain, string Symbol, string Signal, string Metric, string Detail, string ActionMarket, string ActionTarget, int Dir);

    private static TextBlock MakeKpi() => new() { Text = "--", FontSize = 18.5, FontWeight = FontWeight.Bold, Classes = { "mono" } };

    public LumenMissionControlView(WorkstationHost host, Action? onToggleWallboard = null)
    {
        _host = host;
        _onToggleWallboard = onToggleWallboard;

        var titleSp = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8, VerticalAlignment = VerticalAlignment.Center };
        titleSp.Children.Add(UiFactory.MakePrismLogo(22));
        titleSp.Children.Add(new TextBlock { Text = "Lumen 作战墙 · 三市场共振指挥中心", FontSize = 14.5, FontWeight = FontWeight.SemiBold, VerticalAlignment = VerticalAlignment.Center });
        titleSp.Children.Add(UiFactory.Badge("LUMEN OS EXCLUSIVE", out _, "#38BDF8", "#2438BDF8"));

        var rightBtns = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 6, VerticalAlignment = VerticalAlignment.Center };
        var bWall = new Button { Content = "F11 大屏墙模式", Classes = { "ghost" }, Padding = new Thickness(10, 4), FontSize = 11.5 };
        bWall.Click += (_, _) => _onToggleWallboard?.Invoke();
        var bRef = new Button { Content = "立即同步全市场", Classes = { "primary" }, Padding = new Thickness(11, 4), FontSize = 11.5 };
        bRef.Click += async (_, _) => await RefreshAsync(false);
        rightBtns.Children.Add(bWall); rightBtns.Children.Add(bRef);

        var topGrid = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
        Grid.SetColumn(titleSp, 0); Grid.SetColumn(rightBtns, 1);
        topGrid.Children.Add(titleSp); topGrid.Children.Add(rightBtns);
        var topBar = new Border { Classes = { "toolbar" }, Child = topGrid };

        // 4 联战略 KPI 卡
        var kpis = new Grid { ColumnDefinitions = new ColumnDefinitions("*,8,*,8,*,8,*"), Margin = new Thickness(10, 8, 10, 8) };
        Border KpiCard(string title, TextBlock val, string accent)
        {
            var sp = new StackPanel { Spacing = 3 };
            sp.Children.Add(new TextBlock { Text = title, FontSize = 11, Classes = { "muted" } });
            val.Foreground = new SolidColorBrush(Color.Parse(accent));
            sp.Children.Add(val);
            return new Border { Classes = { "bento-pane" }, Padding = new Thickness(13, 9), Child = sp };
        }
        var c1 = KpiCard("三市场合计净资产 (USD)", _kTotalNav, "#60A5FA");
        var c2 = KpiCard("跨市场宏观共振指数", _kResonance, "#38BDF8");
        var c3 = KpiCard("当前宏观 / 信用体制", _kMacroRegime, "#F59E0B");
        var c4 = KpiCard("实时组合风控防线 (1D VaR)", _kRiskGuard, "#22C55E");
        Grid.SetColumn(c1, 0); Grid.SetColumn(c2, 2); Grid.SetColumn(c3, 4); Grid.SetColumn(c4, 6);
        kpis.Children.Add(c1); kpis.Children.Add(c2); kpis.Children.Add(c3); kpis.Children.Add(c4);

        // 中部：左 65% 三市场 120fps Skia 共振星图 | 右 35% 跨市场动能对比条
        var midGrid = new Grid
        {
            ColumnDefinitions = { UiFactory.ColStar(1.85, 480), UiFactory.ColFixed(8), UiFactory.ColStar(1.0, 260) },
            Margin = new Thickness(10, 0, 10, 8),
        };
        var pStar = UiFactory.BentoPane("美股 × 加密 × 预测 · 120fps 跨资产流动性共振星图", null, _resonanceCanvas);
        var pMom = UiFactory.BentoPane("三市场核心资产方向动能雷达", null, _crossSignalBars);
        var spMid = UiFactory.BentoSplitCol();
        Grid.SetColumn(pStar, 0); Grid.SetColumn(spMid, 1); Grid.SetColumn(pMom, 2);
        midGrid.Children.Add(pStar); midGrid.Children.Add(spMid); midGrid.Children.Add(pMom);

        // 底部：Lumen Live Tape 全市场异动流水带
        _gridTape.SetColumns(
            new("时间", 76, kind: GridColKind.Numeric),
            new("市场域", 86, kind: GridColKind.Badge, align: GridColAlign.Center),
            new("标的 / 事件", 118, kind: GridColKind.Symbol),
            new("信号类型", 104, kind: GridColKind.Badge, align: GridColAlign.Center),
            new("关键数值", 96, kind: GridColKind.Pnl),
            new("实时遥测摘要（双击直达）", 0, 1));
        _gridTape.RowDoubleClicked += obj =>
        {
            if (obj is TapeRow r)
            {
                if (r.ActionMarket is "tradfi" or "crypto") _host.OpenTrade(r.ActionMarket, r.ActionTarget);
                else _host.Navigate(r.ActionMarket);
            }
        };
        var pTape = UiFactory.BentoPane("Lumen Live Tape · 跨市场异动、资金费率、预测 Edge 与风控实时流水带", _txtTapeMeta, _gridTape);
        pTape.Margin = new Thickness(10, 0, 10, 10);

        var bodyGrid = new Grid
        {
            RowDefinitions = { UiFactory.RowStar(1.15, 290), UiFactory.RowFixed(8), UiFactory.RowStar(1.0, 210) },
        };
        var spRow = UiFactory.BentoSplitRow();
        Grid.SetRow(midGrid, 0); Grid.SetRow(spRow, 1); Grid.SetRow(pTape, 2);
        bodyGrid.Children.Add(midGrid); bodyGrid.Children.Add(spRow); bodyGrid.Children.Add(pTape);

        var root = new Grid { RowDefinitions = new RowDefinitions("Auto,Auto,*") };
        Grid.SetRow(topBar, 0); Grid.SetRow(kpis, 1); Grid.SetRow(bodyGrid, 2);
        root.Children.Add(topBar); root.Children.Add(kpis); root.Children.Add(bodyGrid);
        Content = root;
    }

    public void ApplyTheme(bool isLight)
    {
        _resonanceCanvas.IsLightTheme = isLight;
        _crossSignalBars.IsLightTheme = isLight;
    }

    public async Task RefreshAsync(bool silent = false)
    {
        var tMtm = _host.Api.GetAsync("/api/realtime/mtm?domain=tradfi", suppressAuthEvent: true, timeoutSec: 12);
        var tSt = _host.Api.GetAsync($"/api/status?venue={Uri.EscapeDataString(_host.ActiveTradfiVenue)}", suppressAuthEvent: true, timeoutSec: 12);
        var tCr = _host.Api.GetAsync("/api/crypto/omni", suppressAuthEvent: true, timeoutSec: 12);
        var tCarry = _host.Api.GetAsync("/api/crypto/carry-overview", suppressAuthEvent: true, timeoutSec: 12);
        var tPm = _host.Api.GetAsync("/api/prediction/overview", suppressAuthEvent: true, timeoutSec: 12);
        var tPa = _host.Api.GetAsync("/api/risk/portfolio-analytics", suppressAuthEvent: true, timeoutSec: 12);
        var tAlt = _host.Api.GetAsync("/api/research/altdata/status", suppressAuthEvent: true, timeoutSec: 12);
        await Task.WhenAll(tMtm, tSt, tCr, tCarry, tPm, tPa, tAlt);

        double usEq = tSt.Result.Ok ? tSt.Result.Data.GetObj("status").GetNum("equity", 0) : 0;
        double crEq = tCr.Result.Ok ? tCr.Result.Data.GetObj("alpha_x").GetNum("equity_usd", 0) : 0;
        double pmEq = tPm.Result.Ok ? tPm.Result.Data.GetObj("ledger").GetNum("equity_usd", 0) : 0;
        double totalNav = usEq + crEq + pmEq;
        _kTotalNav.Text = totalNav > 0 ? $"${totalNav:N2}" : "--";

        double spyChg = 0, qqqChg = 0, spyPx = 0, btcPx = 0, btcChg = 0, avgApr = 0;
        var bars = new List<MetricBarItem>();
        var tape = new List<TapeRow>();
        string nowStr = DateTime.Now.ToString("HH:mm:ss");

        if (tMtm.Result.Ok)
        {
            var mtm = tMtm.Result.Data.GetObj("mtm");
            var quotes = mtm.GetObj("quotes");
            if (quotes.ValueKind == JsonValueKind.Object)
            {
                foreach (var sym in new[] { "SPY", "QQQ", "NVDA", "TLT", "GLD" })
                {
                    if (!quotes.TryGetProperty(sym, out var q)) continue;
                    double px = q.GetDbl("price", q.GetDbl("last"));
                    double chg = q.GetDbl("change_pct", q.GetDbl("pct_change"));
                    if (sym == "SPY") { spyPx = px; spyChg = chg; }
                    if (sym == "QQQ") qqqChg = chg;
                    if (px > 0)
                    {
                        bars.Add(new MetricBarItem(sym, chg, $"{chg:+0.00;-0.00;0.00}%"));
                        if (Math.Abs(chg) >= 0.4)
                            tape.Add(new(nowStr, "美股", sym, chg >= 0 ? "多头动能" : "回撤走弱", $"{chg:+0.00;-0.00;0.00}%", $"最新价 ${px:N2} · 美股核心风向标实时脉冲", "tradfi", sym, chg >= 0 ? 1 : -1));
                    }
                }
            }
        }

        if (tCarry.Result.Ok)
        {
            var cd = tCarry.Result.Data;
            avgApr = cd.GetNum("avg_funding_apr_pct", 0);
            foreach (var r in cd.GetArr("rows").Take(4))
            {
                string sym = r.GetStr("symbol");
                double apr = r.GetNum("funding_apr_pct");
                double px = r.GetNum("mark_price");
                if (sym == "BTCUSDT") btcPx = px;
                if (Math.Abs(apr) >= 8.0)
                    tape.Add(new(nowStr, "加密Carry", sym, r.GetStrOr("carry_signal", "FUNDING"), $"{apr:+0.0;-0.0;0.0}%", $"年化费率 {apr:+0.0;-0.0;0.0}% · 基差 {r.GetNum("basis_bps"):+0.0;-0.0;0.0}bp · {r.GetStr("venue")}", "crypto", sym, apr >= 0 ? 1 : -1));
            }
        }

        if (tCr.Result.Ok)
        {
            var rows = tCr.Result.Data.GetObj("scan").GetArr("rows");
            foreach (var r in rows.Take(4))
            {
                string sym = r.GetStr("symbol");
                double chg = r.GetDbl("change_24h_pct", r.GetDbl("ret_24h_pct"));
                double px = r.GetDbl("mark_price", r.GetDbl("price"));
                if (sym == "BTCUSDT") { if (px > 0) btcPx = px; btcChg = chg; }
                if (sym is "BTCUSDT" or "ETHUSDT" or "SOLUSDT")
                    bars.Add(new MetricBarItem(sym.Replace("USDT", ""), chg, $"{chg:+0.00;-0.00;0.00}%"));
            }
        }

        int edgeCnt = 0;
        double topEdge = 0;
        string topPredTitle = "Polymarket 监控中";
        if (tPm.Result.Ok)
        {
            var rows = tPm.Result.Data.GetArr("rows");
            if (rows.Count == 0) rows = tPm.Result.Data.GetObj("scan").GetArr("rows");
            foreach (var r in rows.Take(10))
            {
                double edge = r.GetNum("net_edge_pct", r.GetNum("edge_pct", 0));
                if (Math.Abs(edge) >= 3.0)
                {
                    edgeCnt++;
                    if (Math.Abs(edge) > Math.Abs(topEdge))
                    {
                        topEdge = edge;
                        topPredTitle = r.GetStrOr("question_cn", r.GetStrOr("question", "宏观事件"));
                    }
                    tape.Add(new(nowStr, "预测市场", r.GetStrOr("underlying", "EVENT"), edge >= 0 ? "买YES优势" : "买NO优势", $"{edge:+0.0;-0.0;0.0}%", r.GetStrOr("question_cn", r.GetStr("question")), "prediction", "", edge >= 0 ? 1 : -1));
                }
            }
        }

        string riskStr = "健康守护";
        if (tPa.Result.Ok)
        {
            var rm = tPa.Result.Data.GetObj("risk_metrics");
            double? var95 = rm.GetDouble("var_95_1d_usd");
            double dr = tPa.Result.Data.GetObj("exposure").GetNum("diversification_ratio", 1.0);
            _kRiskGuard.Text = var95.HasValue && var95.Value > 0 ? $"VaR ${var95.Value:N0} · DR {dr:F2}×" : $"DR {dr:F2}× · 低敞口";
            riskStr = _kRiskGuard.Text;
        }
        else _kRiskGuard.Text = "风控在线";

        string macroLabel = "RISK-ON 均衡";
        if (tAlt.Result.Ok)
        {
            var a = tAlt.Result.Data;
            double? y2s10s = a.GetDouble("yield_curve_2s10s_bps");
            string ofiSent = a.GetStrOr("shadow_perp_overnight_sentiment", "NEUTRAL");
            macroLabel = y2s10s is < 0 ? $"曲线倒挂 · {ofiSent}" : $"正常曲线 · {ofiSent}";
        }
        _kMacroRegime.Text = macroLabel;

        // 计算三市场宏观共振分（美股 + 加密方向一致性 + 预测高 Edge 活跃度）
        bool sameDir = (spyChg >= 0 && btcChg >= 0) || (spyChg < 0 && btcChg < 0);
        double score = Math.Clamp(58 + (sameDir ? 18 : -10) + Math.Min(16, edgeCnt * 4) + Math.Min(8, Math.Abs(avgApr) * 0.4), 18, 98);
        _kResonance.Text = $"{score:0} / 100";
        string regimeTag = sameDir ? (spyChg >= 0 ? "RISK-ON RESONANCE" : "RISK-OFF SYNC") : "CROSS-MARKET DIVERGENCE";

        _resonanceCanvas.UpdateTelemetry(new ResonanceTelemetry(
            score,
            regimeTag,
            spyPx > 0 ? $"SPY ${spyPx:N2} ({spyChg:+0.00;-0.00;0.00}%)" : $"美股净值 ${usEq:N0}",
            $"QQQ {qqqChg:+0.00;-0.00;0.00}% · 净值 ${usEq:N0}",
            spyChg,
            btcPx > 0 ? $"BTC ${btcPx:N0} ({btcChg:+0.00;-0.00;0.00}%)" : $"Alpha-X ${crEq:N0}",
            $"均费率 {avgApr:+0.0;-0.0;0.0}% · 净值 ${crEq:N0}",
            btcChg,
            $"可出手 {edgeCnt} 场 · Edge {topEdge:+0.0;-0.0;0.0}%",
            topPredTitle.Length > 22 ? topPredTitle[..22] + "…" : topPredTitle,
            topEdge,
            riskStr));

        _crossSignalBars.SetItems(bars.Take(8));
        _txtTapeMeta.Text = $"全市场实时异动流 · {tape.Count} 条 · 更新 {nowStr}";
        _gridTape.SetRows(tape, r => [r.Time, r.Domain, r.Symbol, r.Signal, r.Metric, r.Detail], r => (0, r.Dir));
    }
}
