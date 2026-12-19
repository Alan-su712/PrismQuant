using System.Text.Json;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Layout;
using Avalonia.Media;
using PrismQuantDesktop.Controls;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Views.Trade;

/// <summary>
/// 美股期权链与 Greeks / IV Skew / VRP 波动率曲面专业工作台：
/// - 消费后端 GET /api/options/chain（直连嘉信真实 OPRA 快照与实时链，严禁假数据）
/// - 内置 DesktopCacheService 两级 SWR 持久化缓存（0ms 秒开 + 后台静默更新）
/// - 顶部内置 9 大核心美股 OPRA 标的快切胶囊（SPY/QQQ/NVDA/AAPL/MSFT/GOOGL/AVGO/MU/IWM）
/// </summary>
public sealed class OptionsChainPanel : UserControl
{
    private readonly WorkstationHost _host;
    private string _symbol = "SPY";
    private int _dte = 30;
    private readonly Dictionary<int, Button> _dteBtns = new();
    private readonly Dictionary<string, Button> _symBtns = new(StringComparer.OrdinalIgnoreCase);

    private readonly TextBlock _txtHeader = new() { Text = "SPY 期权链 · OPRA 真实报价与 Greeks", FontSize = 13, FontWeight = FontWeight.SemiBold, VerticalAlignment = VerticalAlignment.Center };
    private readonly TextBlock _txtCacheAge = new() { Text = "", FontSize = 10.5, Classes = { "caption", "mono" }, VerticalAlignment = VerticalAlignment.Center };
    private readonly TextBlock _kSpot = MakeKpi();
    private readonly TextBlock _kAtmIv = MakeKpi();
    private readonly TextBlock _kVrp = MakeKpi();
    private readonly TextBlock _kSkew = MakeKpi();
    private readonly SkiaMarketGrid _gridChain = new() { HeaderHeight = 26, RowHeight = 25, EmptyText = "正在加载美股 OPRA 期权链与 Greeks…" };
    private readonly SkiaMetricBars _termBars = new() { PrimaryLegend = "期限结构 IV%", EmptyText = "等待期限结构…" };

    private sealed record OptRow(
        string CallBidAsk, string CallIv, string CallDelta, string Strike,
        string PutDelta, string PutIv, string PutBidAsk, string GammaVega, bool IsAtm);

    private static TextBlock MakeKpi() => new() { Text = "--", FontSize = 15.5, FontWeight = FontWeight.Bold, Classes = { "mono" } };

    public static string CacheKey(string symbol, int dte) => $"opt_chain_{symbol.Trim().ToUpperInvariant()}_{dte}";

    public OptionsChainPanel(WorkstationHost host)
    {
        _host = host;

        var symSp = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 4, VerticalAlignment = VerticalAlignment.Center };
        foreach (string s in new[] { "SPY", "QQQ", "NVDA", "AAPL", "MSFT", "GOOGL", "AVGO", "MU", "IWM" })
        {
            string cap = s;
            var sb = new Button { Content = s, Classes = { s == _symbol ? "seg-active" : "seg" }, Padding = new Thickness(8, 2.5), FontSize = 10.5 };
            sb.Click += async (_, _) => await LoadAsync(cap);
            _symBtns[s] = sb;
            symSp.Children.Add(sb);
        }

        var dteSp = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 4, VerticalAlignment = VerticalAlignment.Center };
        foreach (int d in new[] { 7, 30, 60, 90, 180 })
        {
            int cap = d;
            var b = new Button { Content = $"{d}D", Classes = { d == _dte ? "seg-active" : "seg" }, Padding = new Thickness(9, 3), FontSize = 11 };
            b.Click += async (_, _) =>
            {
                _dte = cap;
                foreach (var (k, btn) in _dteBtns) UiFactory.SetExclusiveClass(btn, "seg-active", "seg", k == _dte);
                await LoadAsync(_symbol);
            };
            _dteBtns[d] = b;
            dteSp.Children.Add(b);
        }
        var bRefresh = new Button { Content = "刷新", Classes = { "ghost" }, Padding = new Thickness(8, 3), FontSize = 11 };
        bRefresh.Click += async (_, _) => await LoadAsync(_symbol, forceNetwork: true);
        dteSp.Children.Add(bRefresh);

        var titleRow = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8, VerticalAlignment = VerticalAlignment.Center };
        titleRow.Children.Add(_txtHeader);
        titleRow.Children.Add(_txtCacheAge);

        var hdr = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), Margin = new Thickness(10, 6, 10, 4) };
        Grid.SetColumn(titleRow, 0); Grid.SetColumn(dteSp, 1);
        hdr.Children.Add(titleRow); hdr.Children.Add(dteSp);

        var symBar = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8, Margin = new Thickness(10, 0, 10, 6), VerticalAlignment = VerticalAlignment.Center };
        symBar.Children.Add(new TextBlock { Text = "OPRA 快照标的", FontSize = 11, Classes = { "muted" }, VerticalAlignment = VerticalAlignment.Center });
        symBar.Children.Add(symSp);

        var kpis = new Grid { ColumnDefinitions = new ColumnDefinitions("*,8,*,8,*,8,*"), Margin = new Thickness(10, 0, 10, 8) };
        Border Card(string t, TextBlock v)
        {
            var sp = new StackPanel { Spacing = 2 };
            sp.Children.Add(new TextBlock { Text = t, FontSize = 10.5, Classes = { "muted" } });
            sp.Children.Add(v);
            return new Border { Classes = { "bento-pane" }, Padding = new Thickness(10, 6), Child = sp };
        }
        var c1 = Card("标的现价 Spot", _kSpot);
        var c2 = Card("ATM 隐含波动率", _kAtmIv);
        var c3 = Card("VRP (IV - RV20)", _kVrp);
        var c4 = Card("25Δ Put-Call Skew", _kSkew);
        Grid.SetColumn(c1, 0); Grid.SetColumn(c2, 2); Grid.SetColumn(c3, 4); Grid.SetColumn(c4, 6);
        kpis.Children.Add(c1); kpis.Children.Add(c2); kpis.Children.Add(c3); kpis.Children.Add(c4);

        _gridChain.SetColumns(
            new("Call 买/卖", 98, kind: GridColKind.Numeric),
            new("Call IV", 64, kind: GridColKind.Numeric),
            new("Call Δ", 60, kind: GridColKind.Numeric),
            new("行权价 K", 80, kind: GridColKind.Badge, align: GridColAlign.Center),
            new("Put Δ", 60, kind: GridColKind.Numeric),
            new("Put IV", 64, kind: GridColKind.Numeric),
            new("Put 买/卖", 98, kind: GridColKind.Numeric),
            new("Gamma / Vega", 0, 1, kind: GridColKind.Numeric));

        var body = new Grid { ColumnDefinitions = { UiFactory.ColStar(2.4, 480), UiFactory.ColFixed(8), UiFactory.ColStar(1.0, 200) }, Margin = new Thickness(10, 0, 10, 8) };
        var pChain = UiFactory.BentoPane("T 型期权报价链 (Call | Strike | Put · OPRA 实盘 Greeks)", null, _gridChain);
        var pTerm = UiFactory.BentoPane("波动率期限结构 (Term Structure)", null, _termBars);
        var spCol = UiFactory.BentoSplitCol();
        Grid.SetColumn(pChain, 0); Grid.SetColumn(spCol, 1); Grid.SetColumn(pTerm, 2);
        body.Children.Add(pChain); body.Children.Add(spCol); body.Children.Add(pTerm);

        var root = new Grid { RowDefinitions = new RowDefinitions("Auto,Auto,Auto,*") };
        Grid.SetRow(hdr, 0); Grid.SetRow(symBar, 1); Grid.SetRow(kpis, 2); Grid.SetRow(body, 3);
        root.Children.Add(hdr); root.Children.Add(symBar); root.Children.Add(kpis); root.Children.Add(body);
        Content = root;
    }

    public void ApplyTheme(bool isLight) => _termBars.IsLightTheme = isLight;

    public async Task LoadAsync(string symbol, bool forceNetwork = false)
    {
        if (!string.IsNullOrWhiteSpace(symbol)) _symbol = symbol.Trim().ToUpperInvariant();
        foreach (var (k, btn) in _symBtns) UiFactory.SetExclusiveClass(btn, "seg-active", "seg", string.Equals(k, _symbol, StringComparison.OrdinalIgnoreCase));

        string ck = CacheKey(_symbol, _dte);
        bool hadCache = false;
        if (!forceNetwork && DesktopCacheService.TryGet(ck, out var cached, out var savedUtc))
        {
            hadCache = true;
            RenderPayload(cached, DesktopCacheService.FormatAgeBadge(savedUtc));
        }
        else
        {
            _gridChain.EmptyText = $"正在读取 {_symbol} ({_dte}D) OPRA 期权链…";
            _gridChain.InvalidateVisual();
        }

        var res = await _host.Api.GetAsync($"/api/options/chain?symbol={Uri.EscapeDataString(_symbol)}&dte={_dte}", suppressAuthEvent: true, timeoutSec: 20);
        if (!res.Ok)
        {
            if (!hadCache)
            {
                _gridChain.EmptyText = $"加载 {_symbol} 期权链失败：{res.Error}";
                _gridChain.SetRows(Array.Empty<OptRow>(), _ => []);
            }
            return;
        }
        if (res.Data.ValueKind == JsonValueKind.Object)
        {
            if (res.Data.GetBool("available"))
                DesktopCacheService.Set(ck, res.Data);
            RenderPayload(res.Data, "实时");
        }
    }

    private void RenderPayload(JsonElement d, string freshness)
    {
        bool avail = d.GetBool("available");
        string sym = d.GetStrOr("symbol", _symbol);
        _txtCacheAge.Text = $"· {freshness}";

        if (!avail)
        {
            string reason = d.GetStrOr("reason", $"暂未采集到 {sym} 的真实 OPRA 期权链快照，请点击上方 SPY / QQQ / NVDA 等已采集标的查看。");
            _txtHeader.Text = $"{sym} 期权链 · 等待 OPRA 快照";
            _kSpot.Text = d.GetDouble("spot") is double sp && sp > 0 ? $"${sp:N2}" : "--";
            _kAtmIv.Text = "--";
            _kVrp.Text = "--";
            _kSkew.Text = "--";
            _gridChain.EmptyText = reason;
            _gridChain.SetRows(Array.Empty<OptRow>(), _ => []);
            _termBars.SetItems([]);
            return;
        }

        int dteActual = (int)d.GetNum("dte", _dte);
        _txtHeader.Text = $"{sym} 期权链 · 到期 {d.GetStr("expiry")} ({dteActual}D) · {d.GetStrOr("pricing_model", "OPRA")}";
        _kSpot.Text = d.GetDouble("spot") is double spot && spot > 0 ? $"${spot:N2}" : "--";
        _kAtmIv.Text = d.GetDouble("atm_iv_pct") is double aiv ? $"{aiv:F2}%" : "--";

        if (d.GetDouble("vrp_pts") is double vrp)
        {
            _kVrp.Text = $"{(vrp >= 0 ? "+" : "")}{vrp:F2} pts";
            _kVrp.Foreground = new SolidColorBrush(Color.Parse(vrp >= 0 ? "#22C55E" : "#EF4444"));
        }
        else
        {
            _kVrp.Text = "--";
            _kVrp.ClearValue(TextBlock.ForegroundProperty);
        }

        _kSkew.Text = d.GetDouble("skew_25d_pts") is double sk ? $"{sk:+0.00;-0.00;0.00} pts" : "--";

        var rows = new List<OptRow>();
        foreach (var c in d.GetArr("chain"))
        {
            bool atm = c.GetBool("is_atm");
            rows.Add(new(
                $"{c.GetNum("call_bid"):F2}/{c.GetNum("call_ask"):F2}",
                $"{c.GetNum("call_iv_pct"):F1}%",
                $"{c.GetNum("call_delta"):F2}",
                atm ? $"★ {c.GetNum("strike"):0.##}" : $"{c.GetNum("strike"):0.##}",
                $"{c.GetNum("put_delta"):F2}",
                $"{c.GetNum("put_iv_pct"):F1}%",
                $"{c.GetNum("put_bid"):F2}/{c.GetNum("put_ask"):F2}",
                $"{c.GetNum("gamma"):F4} / {c.GetNum("vega"):F2}",
                atm));
        }
        _gridChain.EmptyText = "该到期日无期权合约";
        _gridChain.SetRows(rows, r => [r.CallBidAsk, r.CallIv, r.CallDelta, r.Strike, r.PutDelta, r.PutIv, r.PutBidAsk, r.GammaVega], r => (0, r.IsAtm ? 1 : 0));

        var termItems = d.GetArr("term_structure").Select(t =>
        {
            double iv = t.GetNum("iv_pct", 0);
            return new MetricBarItem($"{t.GetNum("dte"):0}D", iv, $"{iv:F1}%");
        }).ToList();
        _termBars.SetItems(termItems);
    }
}
