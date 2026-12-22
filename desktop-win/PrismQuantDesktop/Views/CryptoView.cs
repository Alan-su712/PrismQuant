using System.Text.Json;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Input;
using Avalonia.Layout;
using Avalonia.Media;
using PrismQuantDesktop.Controls;
using PrismQuantDesktop.Dialogs;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Views;

/// <summary>
/// 加密合约 Alpha-X 专业终端 v9.0（1:1 追平并超越 Web 看板）：
/// - 执行池 3 档切换 + 逐仓倍数 8 档分段槽 + 4 大引擎操作
/// - 风控矩阵胶囊带 + 4 联主 KPI 玻璃卡片
/// - 3 池切换的 8 列衍生品微观结构与量化评分矩阵（双击 K 线 / 右键直加自选）
/// - 双向持仓 1.2R 保本止损与 MFE/MAE 归因表 + 实时净值曲线
/// </summary>
public sealed class CryptoView : UserControl, IWorkstationView
{
    private readonly WorkstationHost _host;
    private readonly ComboBox _cmbVenue;
    private readonly Dictionary<string, Button> _scopeBtns = new(StringComparer.OrdinalIgnoreCase);
    private readonly Dictionary<string, Button> _levBtns = new(StringComparer.OrdinalIgnoreCase);
    private readonly Dictionary<string, Button> _poolBtns = new(StringComparer.OrdinalIgnoreCase);
    private readonly WrapPanel _riskMatrixStrip = new() { Orientation = Orientation.Horizontal };

    private string _tradeScope = "both"; // crypto_major | tradfi_perps | both
    private string _levKey = "auto";         // auto | 2 | 3 | 5 | 10 | 15 | 20 | 30
    // 用户刚切换后的短暂保护窗：防止旧缓存/旧响应把按钮弹回原值
    private string? _pendingScope;
    private DateTime _pendingScopeUntilUtc;
    private string? _pendingLevKey;
    private DateTime _pendingLevUntilUtc;
    private string _scanPool = "crypto_major"; // crypto_major | tradfi_perps | binance_alpha

    // 4 联主 KPI 卡文本
    private readonly TextBlock _k1Val = new() { Text = "$--", FontSize = 20, FontWeight = FontWeight.Bold, Classes = { "mono" } };
    private readonly TextBlock _k1Sub = new() { Text = "初始本金 $10,000.00 · 可用 --", FontSize = 11, Classes = { "muted" } };
    private readonly TextBlock _k1BadgeTxt;
    private readonly TextBlock _k2Val = new() { Text = "--", FontSize = 20, FontWeight = FontWeight.Bold, Classes = { "mono" } };
    private readonly TextBlock _k2Sub = new() { Text = "已实现盈亏 -- · 闭环笔数 0", FontSize = 11, Classes = { "muted" } };
    private readonly TextBlock _k2BadgeTxt;
    private readonly TextBlock _k3Val = new() { Text = "--", FontSize = 20, FontWeight = FontWeight.Bold, Classes = { "mono" } };
    private readonly TextBlock _k3Sub = new() { Text = "盈亏比 -- · 费率占比 --", FontSize = 11, Classes = { "muted" } };
    private readonly TextBlock _k3BadgeTxt;
    private readonly TextBlock _k4Val = new() { Text = "--", FontSize = 17, FontWeight = FontWeight.Bold, Classes = { "mono" } };
    private readonly TextBlock _k4Sub = new() { Text = "在线永续合约覆盖 · USD-M Perpetual", FontSize = 11, Classes = { "muted" } };
    private readonly TextBlock _k4BadgeTxt;

    private readonly TextBlock _txtHeaderMeta = new() { Text = "USD-M Perpetual (fapi) · ISOLATED", FontSize = 11, Classes = { "muted", "mono" }, VerticalAlignment = VerticalAlignment.Center };
    private readonly TextBlock _txtScanCount = new() { Text = "0 项", FontSize = 11, Classes = { "caption", "mono" } };
    private readonly TextBlock _txtPosCycles = new() { Text = "0 周期", FontSize = 11, Classes = { "caption", "mono" } };
    private readonly TextBlock _txtAttrFootL = new() { Text = "Alpha-X 归因：等待同步…", FontSize = 11, Classes = { "muted" } };
    private readonly TextBlock _txtAttrFootR = new() { Text = "Maker Post-Only 优先挂单 · 标记价硬止损", FontSize = 11, Classes = { "caption" }, HorizontalAlignment = HorizontalAlignment.Right };

    private readonly LineChartControl _chart = new() { EmptyText = "暂无 Alpha-X 净值曲线", Margin = new Thickness(6), MinHeight = 200 };
    private readonly SkiaMarketGrid _gridPos = new() { EmptyText = "当前无加密合约持仓（信号达标自动入场）", MinHeight = 190 };
    private readonly SkiaMarketGrid _gridOpp = new() { EmptyText = "点击「刷新行情矩阵」拉取实时永续微观结构", MinHeight = 290 };
    private readonly SkiaMarketGrid _gridCarry = new() { HeaderHeight = 25, RowHeight = 25, EmptyText = "正在加载 Delta-Neutral Carry 与资金费率热图…", MinHeight = 185 };
    private readonly TextBlock _txtCarryMeta = new() { Text = "平均年化费率 -- · 可套利 0 项", FontSize = 11, Classes = { "caption", "mono" }, VerticalAlignment = VerticalAlignment.Center };

    private sealed record CarryRow(string Sym, string Venue, string MarkPx, string F8h, string FApr, string BasisBps, string OiM, string NetApr, string Signal, double RawNet);

    private static readonly Dictionary<string, string> CoinCn = new(StringComparer.OrdinalIgnoreCase)
    {
        ["BTCUSDT"] = "比特币", ["ETHUSDT"] = "以太坊", ["SOLUSDT"] = "Solana", ["BNBUSDT"] = "币安币",
        ["XRPUSDT"] = "瑞波币", ["DOGEUSDT"] = "狗狗币", ["SUIUSDT"] = "Sui", ["AVAXUSDT"] = "雪崩协议",
        ["LINKUSDT"] = "Chainlink", ["ADAUSDT"] = "艾达币", ["TONUSDT"] = "Toncoin", ["PEPEUSDT"] = "Pepe",
        ["WIFUSDT"] = "dogwifhat", ["NEARUSDT"] = "Near", ["APTUSDT"] = "Aptos", ["ARBUSDT"] = "Arbitrum",
        ["OPUSDT"] = "Optimism", ["INJUSDT"] = "Injective", ["TAOUSDT"] = "Bittensor",
    };

    private sealed record CryptoPos(
        string Sym, string SymSub, string SideLev, string NotionalMargin,
        string EntryMark, string LiqPx, string SlTp, string PnlMfe, double PnlVal);

    private sealed record CryptoOpp(
        string Sym, string SymDisp, string AssetCls, string MarkBasis, string Funding,
        string OiQuad, string Cvd15m, string ScoreStr, string SigLev, string BasisReason, int Dir);

    public CryptoView(WorkstationHost host)
    {
        _host = host;
        _cmbVenue = UiFactory.MakeCombo([
            ("Binance 币安", "binance"),
            ("Bybit", "bybit"),
            ("OKX", "okx"),
            ("Bitget", "bitget"),
            ("Hyperliquid", "hyperliquid"),
        ], 156, 0);
        _cmbVenue.SelectionChanged += (_, _) => _ = RefreshAsync(true);

        // ─── 1. 顶部引擎主控条（交易所 + 执行池 + 8 档逐仓杠杆 + 4 大动作）──
        var scopeTrack = MakeSegTrack();
        var scopeSp = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 2 };
        foreach (var (k, lbl) in new[] { ("crypto_major", "仅加密主流"), ("tradfi_perps", "仅传统映射"), ("both", "加密+传统联合") })
        {
            var b = new Button { Content = lbl, Classes = { k == _tradeScope ? "seg-active" : "seg" }, Padding = new Thickness(9, 3), FontSize = 11 };
            string cap = k;
            b.Click += async (_, _) => await SetTradeScopeAsync(cap);
            _scopeBtns[k] = b;
            scopeSp.Children.Add(b);
        }
        scopeTrack.Child = scopeSp;

        var levTrack = MakeSegTrack();
        var levSp = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 1 };
        foreach (var (k, lbl) in new[] { ("auto", "自适应"), ("2", "2x"), ("3", "3x"), ("5", "5x"), ("10", "10x"), ("15", "15x"), ("20", "20x"), ("30", "30x") })
        {
            var b = new Button { Content = lbl, Classes = { k == _levKey ? "seg-active" : "seg" }, Padding = new Thickness(7, 3), FontSize = 11 };
            string cap = k;
            b.Click += async (_, _) => await SetLeverageAsync(cap);
            _levBtns[k] = b;
            levSp.Children.Add(b);
        }
        levTrack.Child = levSp;

        var bScan = new Button { Content = "刷新行情矩阵", Classes = { "primary" }, Padding = new Thickness(11, 5), FontSize = 11.5 };
        bScan.Click += async (_, _) => await ScanMarketAsync(useLlm: false);
        var bLlm = new Button { Content = "LLM 催化复核", Classes = { "ghost" }, Padding = new Thickness(10, 5), FontSize = 11.5 };
        bLlm.Click += async (_, _) => await ScanMarketAsync(useLlm: true);
        var bStep = new Button { Content = "执行 Alpha-X 周期", Classes = { "ghost" }, Padding = new Thickness(10, 5), FontSize = 11.5 };
        bStep.Click += async (_, _) => await AlphaStepAsync();
        var bAudit = new Button { Content = "杠杆审计", Classes = { "ghost" }, Padding = new Thickness(9, 5), FontSize = 11.5 };
        bAudit.Click += async (_, _) => await RunLeverageAuditAsync();

        var ctrlRow1 = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), Margin = new Thickness(0, 0, 0, 6) };
        var titleLeft = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8, VerticalAlignment = VerticalAlignment.Center };
        titleLeft.Children.Add(_cmbVenue);
        titleLeft.Children.Add(new TextBlock { Text = "衍生品与多空执行引擎", FontSize = 14, FontWeight = FontWeight.SemiBold, VerticalAlignment = VerticalAlignment.Center });
        titleLeft.Children.Add(_txtHeaderMeta);
        var actRight = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 6, VerticalAlignment = VerticalAlignment.Center };
        actRight.Children.Add(bScan); actRight.Children.Add(bLlm); actRight.Children.Add(bStep); actRight.Children.Add(bAudit);
        Grid.SetColumn(titleLeft, 0); Grid.SetColumn(actRight, 1);
        ctrlRow1.Children.Add(titleLeft); ctrlRow1.Children.Add(actRight);

        var ctrlRow2 = new WrapPanel { Orientation = Orientation.Horizontal, VerticalAlignment = VerticalAlignment.Center };
        var lblPool = new TextBlock { Text = "执行池", FontSize = 11, Classes = { "caption" }, VerticalAlignment = VerticalAlignment.Center, Margin = new Thickness(0, 0, 6, 4) };
        scopeTrack.Margin = new Thickness(0, 0, 14, 4);
        var lblLev = new TextBlock { Text = "逐仓倍数", FontSize = 11, Classes = { "caption" }, VerticalAlignment = VerticalAlignment.Center, Margin = new Thickness(0, 0, 6, 4) };
        levTrack.Margin = new Thickness(0, 0, 0, 4);
        ctrlRow2.Children.Add(lblPool); ctrlRow2.Children.Add(scopeTrack);
        ctrlRow2.Children.Add(lblLev); ctrlRow2.Children.Add(levTrack);

        var ctrlStack = new StackPanel();
        ctrlStack.Children.Add(ctrlRow1);
        ctrlStack.Children.Add(ctrlRow2);
        var ctrlCard = new Border { Classes = { "bento-pane" }, Padding = new Thickness(12, 9), Child = ctrlStack };

        // ─── 2. 风控矩阵胶囊带 ─────────────────────────────────────────
        var riskRow = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*"), ColumnSpacing = 8 };
        var riskLbl = new TextBlock { Text = "风控矩阵", FontSize = 11.5, FontWeight = FontWeight.Medium, Classes = { "muted" }, VerticalAlignment = VerticalAlignment.Center };
        Grid.SetColumn(riskLbl, 0); Grid.SetColumn(_riskMatrixStrip, 1);
        riskRow.Children.Add(riskLbl); riskRow.Children.Add(_riskMatrixStrip);
        var riskCard = new Border { Classes = { "bento-pane" }, Padding = new Thickness(12, 7), Child = riskRow };
        RebuildRiskMatrixStrip("加密+传统联合", "Auto ≤3x · CTA硬顶 3x", "1.5%", "1.2R", "$100");

        // ─── 3. 4 联主 KPI 玻璃卡片 ────────────────────────────────────
        var kpiGrid = new Grid { ColumnDefinitions = new ColumnDefinitions("*,8,*,8,*,8,*") };
        var c1 = MakeHeroKpi("Alpha-X 账户净值 (USDT)", "ISOLATED 自适应", "#60A5FA", "#2260A5FA", _k1Val, _k1Sub, out _k1BadgeTxt);
        var c2 = MakeHeroKpi("未实现盈亏 / 累计收益率", "0 持仓", "#22C55E", "#2222C55E", _k2Val, _k2Sub, out _k2BadgeTxt);
        var c3 = MakeHeroKpi("交易费率摩擦 / 胜率归因", "Maker 优先", "#34D399", "#2234D399", _k3Val, _k3Sub, out _k3BadgeTxt);
        var c4 = MakeHeroKpi("在线合约覆盖", "BTC IV --", "#A78BFA", "#22A78BFA", _k4Val, _k4Sub, out _k4BadgeTxt);
        Grid.SetColumn(c1, 0); Grid.SetColumn(c2, 2); Grid.SetColumn(c3, 4); Grid.SetColumn(c4, 6);
        kpiGrid.Children.Add(c1); kpiGrid.Children.Add(c2); kpiGrid.Children.Add(c3); kpiGrid.Children.Add(c4);

        // ─── 4. 衍生品微观结构与量化评分矩阵（3 池切换 + 9 列）──────────
        var poolTrack = MakeSegTrack();
        var poolSp = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 2 };
        foreach (var (k, lbl) in new[] { ("crypto_major", "永续主流合约"), ("tradfi_perps", "传统资产映射永续"), ("binance_alpha", "链上 Alpha 观察池") })
        {
            var b = new Button { Content = lbl, Classes = { k == _scanPool ? "seg-active" : "seg" }, Padding = new Thickness(9, 2.5), FontSize = 11 };
            string cap = k;
            b.Click += async (_, _) =>
            {
                _scanPool = cap;
                SyncSegButtons(_poolBtns, cap);
                await RefreshAsync(false);
                if (_gridOpp.RowCount == 0)
                    await ScanMarketAsync(useLlm: false);
            };
            _poolBtns[k] = b;
            poolSp.Children.Add(b);
        }
        poolTrack.Child = poolSp;

        var scanHdrRight = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8, VerticalAlignment = VerticalAlignment.Center };
        scanHdrRight.Children.Add(_txtScanCount);
        scanHdrRight.Children.Add(poolTrack);

        _gridOpp.SetColumns(
            new("合约标的", 142, kind: GridColKind.Symbol),
            new("资产类别", 82, kind: GridColKind.Text),
            new("标记价 / 基差", 128, kind: GridColKind.Numeric),
            new("8h / 年化费率", 132, kind: GridColKind.Numeric),
            new("持仓量象限", 118, kind: GridColKind.Text),
            new("15m CVD", 74, kind: GridColKind.Numeric),
            new("综合得分", 74, kind: GridColKind.Pnl),
            new("信号 / 倍数", 96, kind: GridColKind.Badge, align: GridColAlign.Center),
            new("微观结构依据", 0, 1, GridColKind.Text));
        _gridOpp.RowDoubleClicked += obj => { if (obj is CryptoOpp o) _host.OpenTrade("crypto", o.Sym); };
        AttachCryptoWatchMenu(_gridOpp, () => _gridOpp.SelectedData is CryptoOpp o ? o.Sym : null);
        var pMatrix = UiFactory.BentoPane("衍生品微观结构与量化评分矩阵 · 双击看图 / 右键加自选", scanHdrRight, _gridOpp);

        // ─── 5. 双向持仓 MFE/MAE 归因表 + 实时净值曲线 ─────────────────
        _gridPos.SetColumns(
            new("合约 / 体制", 132, kind: GridColKind.Symbol),
            new("方向与杠杆", 98, kind: GridColKind.Badge, align: GridColAlign.Center),
            new("名义 / 保证金", 122, kind: GridColKind.Numeric),
            new("入场 / 标记价", 118, kind: GridColKind.Numeric),
            new("强平价", 74, kind: GridColKind.Numeric),
            new("止损 / 止盈", 116, kind: GridColKind.Numeric),
            new("浮盈亏 (MFE/MAE)", 0, 1, GridColKind.Pnl));
        _gridPos.RowDoubleClicked += obj => { if (obj is CryptoPos p) _host.OpenTrade("crypto", p.Sym); };
        AttachCryptoWatchMenu(_gridPos, () => _gridPos.SelectedData is CryptoPos p ? p.Sym : null);

        var posFoot = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), Margin = new Thickness(12, 6) };
        Grid.SetColumn(_txtAttrFootL, 0); Grid.SetColumn(_txtAttrFootR, 1);
        posFoot.Children.Add(_txtAttrFootL); posFoot.Children.Add(_txtAttrFootR);
        var posFootWrap = new Border { BorderThickness = new Thickness(0, 1, 0, 0), Child = posFoot };
        posFootWrap.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));

        var posBody = new Grid { RowDefinitions = new RowDefinitions("*,Auto") };
        Grid.SetRow(_gridPos, 0); Grid.SetRow(posFootWrap, 1);
        posBody.Children.Add(_gridPos); posBody.Children.Add(posFootWrap);

        var pPos = UiFactory.BentoPane("Alpha-X 双向持仓、保本止损与 MFE/MAE 归因", _txtPosCycles, posBody);
        var pChart = UiFactory.BentoPane("Alpha-X 实时净值曲线", null, _chart);

        _gridCarry.SetColumns(
            new("标的", 104, kind: GridColKind.Symbol),
            new("交易所", 86, kind: GridColKind.Badge, align: GridColAlign.Center),
            new("标记价", 92, kind: GridColKind.Numeric),
            new("8h 费率", 78, kind: GridColKind.Numeric),
            new("年化费率 APR", 96, kind: GridColKind.Pnl),
            new("基差 (bps)", 82, kind: GridColKind.Numeric),
            new("OI ($M)", 76, kind: GridColKind.Numeric),
            new("扣费净 Carry", 92, kind: GridColKind.Pnl),
            new("套利指令", 0, 1, kind: GridColKind.Badge, align: GridColAlign.Center));
        _gridCarry.RowDoubleClicked += obj => { if (obj is CarryRow cr) _host.OpenTrade("crypto", cr.Sym); };
        var pCarry = UiFactory.BentoPane("Delta-Neutral Carry · 跨交易所资金费率与现期基差雷达", _txtCarryMeta, _gridCarry);

        var bottomGrid = new Grid
        {
            ColumnDefinitions = { UiFactory.ColStar(60, 420), UiFactory.ColFixed(8), UiFactory.ColStar(40, 300) },
            MinHeight = 250,
        };
        var spBot = UiFactory.BentoSplitCol(8);
        Grid.SetColumn(pPos, 0); Grid.SetColumn(spBot, 1); Grid.SetColumn(pChart, 2);
        bottomGrid.Children.Add(pPos); bottomGrid.Children.Add(spBot); bottomGrid.Children.Add(pChart);

        var mainStack = new StackPanel { Spacing = 8, Margin = new Thickness(10, 8, 10, 12) };
        mainStack.Children.Add(ctrlCard);
        mainStack.Children.Add(riskCard);
        mainStack.Children.Add(kpiGrid);
        mainStack.Children.Add(pMatrix);
        mainStack.Children.Add(pCarry);
        mainStack.Children.Add(bottomGrid);

        Content = new ScrollViewer { Content = mainStack };
    }

    private static Border MakeSegTrack()
    {
        var b = new Border { CornerRadius = new CornerRadius(7), BorderThickness = new Thickness(1), Padding = new Thickness(2) };
        b.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceSubtleBrush"));
        b.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));
        return b;
    }

    private static void SyncSegButtons(Dictionary<string, Button> map, string activeKey)
    {
        foreach (var (k, b) in map)
            UiFactory.SetExclusiveClass(b, "seg-active", "seg", string.Equals(k, activeKey, StringComparison.OrdinalIgnoreCase));
    }

    private static Border MakeHeroKpi(string title, string badge, string fgHex, string bgHex, TextBlock valTxt, TextBlock subTxt, out TextBlock badgeTxt)
    {
        var hdr = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
        var t = new TextBlock { Text = title, FontSize = 11.5, Classes = { "muted" }, VerticalAlignment = VerticalAlignment.Center };
        var bd = UiFactory.Badge(badge, out badgeTxt, fgHex, bgHex);
        Grid.SetColumn(t, 0); Grid.SetColumn(bd, 1);
        hdr.Children.Add(t); hdr.Children.Add(bd);

        var sp = new StackPanel { Spacing = 4 };
        sp.Children.Add(hdr);
        sp.Children.Add(valTxt);
        sp.Children.Add(subTxt);
        return new Border { Classes = { "bento-pane" }, Padding = new Thickness(13, 10), Child = sp };
    }

    private void RebuildRiskMatrixStrip(string scopeCn, string levDesc, string riskPct, string beR, string liveCap)
    {
        _riskMatrixStrip.Children.Clear();
        void AddPill(string text, string fg, string bg)
        {
            var b = UiFactory.Badge(text, out _, fg, bg);
            b.Margin = new Thickness(0, 0, 6, 2);
            _riskMatrixStrip.Children.Add(b);
        }
        AddPill(scopeCn, "#C084FC", "#22C084FC");
        AddPill("逐仓 ISOLATED", "#38BDF8", "#2238BDF8");
        AddPill(levDesc, "#60A5FA", "#2260A5FA");
        AddPill("标记价硬止损", "#34D399", "#2234D399");
        AddPill($"单笔风险 ≤{riskPct}", "#94A3B8", "#2094A3B8");
        AddPill("Maker 0.02%", "#22C55E", "#2022C55E");
        AddPill($"{beR} 保本", "#FBBF24", "#22FBBF24");
        AddPill($"实盘上限 {liveCap}", "#F59E0B", "#22F59E0B");
    }

    private void AttachCryptoWatchMenu(Control target, Func<string?> pickSym)
    {
        target.PointerReleased += (_, e) =>
        {
            if (e.InitialPressMouseButton != MouseButton.Right) return;
            string? sym = pickSym();
            if (string.IsNullOrWhiteSpace(sym)) return;
            e.Handled = true;
            bool inWatch = WatchlistService.Contains("crypto", sym);
            bool pinned = WatchlistService.IsPinned("crypto", sym);
            UiFactory.ShowActionFlyout(target,
            [
                new(pinned ? $"取消置顶 ({sym})" : $"固定 {sym} 到自选顶部", () =>
                {
                    bool nowPin = WatchlistService.TogglePin("crypto", sym);
                    _host.Toast(nowPin ? $"已固定 {sym} 到加密自选顶部" : $"已取消 {sym} 置顶", "ok");
                }),
                new(inWatch ? $"移出自选栏 ({sym})" : $"加入自选栏 ({sym})", () =>
                {
                    if (inWatch) { WatchlistService.Remove("crypto", sym); _host.Toast($"已移出自选：{sym}", "info"); }
                    else { WatchlistService.AddOrPin("crypto", sym, pin: false); _host.Toast($"已加入加密自选：{sym}", "ok"); }
                }),
                new("", null, IsSeparator: true),
                new($"打开 {sym} 100ms 盘口与 K 线", () => _host.OpenTrade("crypto", sym)),
            ], PlacementMode.Pointer, showAtPointer: true);
        };
    }

    public void ApplyTheme(bool isLight, bool isGlass = true)
    {
        _chart.IsGlassBackdrop = isGlass;
        _chart.IsLightTheme = isLight;
    }

    public void ApplyFont(string cssFont) => _chart.ApplyFont(cssFont);

    private static string FormatCurveTime(JsonElement pt)
    {
        if (pt.GetDouble("t", "ts", "time") is double unix && unix > 1_000_000_000)
        {
            long sec = unix > 100_000_000_000 ? (long)(unix / 1000.0) : (long)unix;
            return DateTimeOffset.FromUnixTimeSeconds(sec).ToLocalTime().ToString("MM-dd HH:mm");
        }
        string raw = pt.GetStr("t", "ts", "time", "utc", "date");
        if (DateTimeOffset.TryParse(raw, out var dto)) return dto.ToLocalTime().ToString("MM-dd HH:mm");
        return raw.Length >= 16 ? raw[5..16].Replace('T', ' ') : raw;
    }

    private bool _cryptoHydratedOnce;

    public async Task RefreshAsync(bool silent = false)
    {
        string venue = UiFactory.GetComboTag(_cmbVenue, "binance");
        string ck = $"cr_omni_{venue}_{_scanPool}";
        if (!_cryptoHydratedOnce && DesktopCacheService.TryGet(ck, out var cOmni, out _))
        {
            DesktopCacheService.TryGet("cr_attr_v1", out var cAttr, out _);
            _cryptoHydratedOnce = true;
            RenderCryptoPayload(cOmni, cAttr, venue);
        }

        bool forceNet = !silent;
        var tOmni = _host.Api.GetSwrAsync($"/api/crypto/omni?venue={Uri.EscapeDataString(venue)}&pool={Uri.EscapeDataString(_scanPool)}", TimeSpan.FromSeconds(15), forceNet);
        var tAttr = _host.Api.GetSwrAsync("/api/crypto/attribution", TimeSpan.FromSeconds(30), forceNet);
        await Task.WhenAll(tOmni, tAttr);
        if (!tOmni.Result.Ok) return;

        DesktopCacheService.Set(ck, tOmni.Result.Data);
        if (tAttr.Result.Ok) DesktopCacheService.Set("cr_attr_v1", tAttr.Result.Data);
        _cryptoHydratedOnce = true;
        RenderCryptoPayload(tOmni.Result.Data, tAttr.Result.Ok ? tAttr.Result.Data : default, venue);
    }

    private void RenderCryptoPayload(JsonElement d, JsonElement attrRoot, string venue)
    {
        var ax = d.GetObj("alpha_x");
        if (ax.ValueKind != JsonValueKind.Object && attrRoot.ValueKind == JsonValueKind.Object) ax = attrRoot.GetObj("alpha_x");
        var att = d.GetObj("attribution");
        if (att.ValueKind != JsonValueKind.Object && attrRoot.ValueKind == JsonValueKind.Object) att = attrRoot.GetObj("attribution");
        var cfg = d.GetObj("config");
        var scanObj = d.GetObj("scan");

        // 同步配置态（执行池与杠杆档位）——用户刚切换的保护窗内以用户选择为准
        string scopeCfg = cfg.GetStrOr("crypto_trade_scope", _tradeScope);
        if (_pendingScope != null && DateTime.UtcNow < _pendingScopeUntilUtc)
        {
            if (string.Equals(scopeCfg, _pendingScope, StringComparison.OrdinalIgnoreCase)) _pendingScope = null;
            scopeCfg = _pendingScope ?? scopeCfg;
        }
        if (scopeCfg is "crypto_major" or "tradfi_perps" or "both")
        {
            _tradeScope = scopeCfg;
            SyncSegButtons(_scopeBtns, _tradeScope);
        }
        string levMode = cfg.GetStrOr("crypto_leverage_mode", ax.GetStrOr("leverage_mode", "auto")).ToLowerInvariant();
        int maxLev = (int)Math.Round(cfg.GetDouble("futures_leverage", "futures_max_leverage") ?? ax.GetDouble("leverage", "max_leverage") ?? 3);
        string serverLevKey = levMode == "fixed" ? maxLev.ToString() : "auto";
        if (_pendingLevKey != null && DateTime.UtcNow < _pendingLevUntilUtc)
        {
            if (string.Equals(serverLevKey, _pendingLevKey, StringComparison.OrdinalIgnoreCase)) _pendingLevKey = null;
            else
            {
                serverLevKey = _pendingLevKey;
                if (int.TryParse(_pendingLevKey, out int pl)) maxLev = pl;
            }
        }
        _levKey = serverLevKey;
        SyncSegButtons(_levBtns, _levKey);

        string scopeCn = _tradeScope switch
        {
            "crypto_major" => "仅加密主流",
            "tradfi_perps" => "仅传统映射",
            _ => "加密+传统联合",
        };
        double riskPctVal = cfg.GetNum("futures_risk_pct", 1.5);
        double beRVal = cfg.GetNum("crypto_breakeven_r", 1.2);
        double liveCapVal = cfg.GetNum("futures_live_cap_usd", 100);
        RebuildRiskMatrixStrip(scopeCn, _levKey == "auto" ? $"Auto ≤{maxLev}x · CTA硬顶" : $"固定 {maxLev}x 逐仓", $"{riskPctVal:0.#}%", $"{beRVal:0.#}R", $"${liveCapVal:0}");

        string updTime = scanObj.GetStrOr("updated_at", DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss"));
        _txtHeaderMeta.Text = $"USD-M Perpetual · ISOLATED · 更新 {updTime}";

        // 4 联主 KPI
        double eq = ax.GetDouble("equity_usd") ?? att.GetDouble("current_equity_usd") ?? 10000.0;
        double initCap = ax.GetDouble("initial_capital_usd") ?? 10000.0;
        double avail = ax.GetDouble("available_balance_usd", "cash_usd") ?? eq;
        double unreal = ax.GetDouble("unrealized_pnl_usd") ?? 0;
        double realPnl = ax.GetDouble("realized_pnl_usd") ?? att.GetDouble("realized_pnl_usd") ?? 0;
        double ret = att.GetDouble("total_return_pct") ?? (initCap > 0 ? (eq - initCap) / initCap * 100.0 : 0);
        double fees = ax.GetDouble("total_fees_usd") ?? att.GetDouble("total_fees_usd") ?? 0;
        double winRate = att.GetDouble("win_rate_pct") ?? (att.GetDouble("win_rate") is double wr ? (wr <= 1 ? wr * 100.0 : wr) : 0);
        double pf = att.GetDouble("profit_factor") ?? 0;
        int closedCnt = (int)Math.Round(att.GetNum("closed_trades", att.GetNum("total_trades", 0)));
        double feeRatio = initCap > 0 ? fees / initCap * 100.0 : 0;

        MotionEngine.AnimateNumericValue(_k1Val, eq, v => $"${v:N2}");
        _k1Sub.Text = $"初始本金 ${initCap:N2} · 可用 ${avail:N2} · {scopeCn}";
        _k1BadgeTxt.Text = $"ISOLATED {(_levKey == "auto" ? $"自适应≤{maxLev}x" : $"{maxLev}x")}";

        var pnlBrush = UiFactory.ResBrush(unreal >= 0 ? "GainBrush" : "LossBrush", unreal >= 0 ? "#22C55E" : "#EF4444");
        MotionEngine.AnimateNumericValue(_k2Val, unreal, v => $"{(v >= 0 ? "+" : "-")}${Math.Abs(v):N2} ({(ret >= 0 ? "+" : "")}{ret:F2}%)", pnlBrush);
        _k2Sub.Text = $"已实现盈亏 {(realPnl >= 0 ? "+" : "-")}${Math.Abs(realPnl):N2} · 闭环笔数 {closedCnt}";

        _k3Val.Text = $"${fees:N2} / {winRate:F1}%";
        _k3Sub.Text = $"盈亏比 {pf:F2} · 费率占比 {feeRatio:F2}%";
        _k3BadgeTxt.Text = cfg.GetBool(true, "crypto_maker_only") ? "Maker 优先" : "智能混合";

        var uni = d.GetObj("universe_summary");
        int crCnt = (int)Math.Round(uni.GetNum("crypto_perps", scanObj.GetNum("crypto_total", 0)));
        int trCnt = (int)Math.Round(uni.GetNum("tradfi_mapped", scanObj.GetNum("tradfi_total", 0)));
        int totCnt = (int)Math.Round(uni.GetNum("total_active", crCnt + trCnt));
        double btcIv = d.GetObj("options").GetNum("btc_iv_pct", scanObj.GetNum("btc_iv_pct", 0));
        _k4Val.Text = crCnt > 0 ? $"{crCnt} 加密永续 + {trCnt} 传统映射" : $"{scanObj.GetArr("rows").Count} 活跃扫描合约";
        _k4Sub.Text = totCnt > 0 ? $"总计 {totCnt} 个活跃合约 · {venue.ToUpperInvariant()} USD-M" : $"{venue.ToUpperInvariant()} 实时永续微观结构";
        _k4BadgeTxt.Text = btcIv > 0 ? $"BTC IV {btcIv:F0}%" : venue.ToUpperInvariant();

        // 净值曲线
        var vals = new List<double>();
        var labels = new List<string>();
        foreach (var pt in ax.GetArr("equity_curve").TakeLast(180))
        {
            double? v = pt.GetDouble("equity_usd", "equity", "value", "v");
            if (v.HasValue) { vals.Add(v.Value); labels.Add(FormatCurveTime(pt)); }
        }
        _chart.SetData(vals.Count >= 2 ? [new ChartSeries("Alpha-X 净值", Color.Parse("#EAB308"), vals, FillArea: true)] : [], labels, prefix: "$");

        // 双向持仓 MFE/MAE 归因表
        var posRows = new List<CryptoPos>();
        int crPosCnt = 0, trPosCnt = 0;
        if (ax.TryProp("positions", out var posEl))
        {
            IEnumerable<(string Key, JsonElement Val)> items = posEl.ValueKind == JsonValueKind.Object
                ? posEl.EnumerateObject().Select(kv => (kv.Name, kv.Value))
                : (posEl.ValueKind == JsonValueKind.Array ? posEl.EnumerateArray().Select(x => (x.GetStr("symbol"), x)) : []);

            foreach (var (k, p) in items)
            {
                string sym = p.GetStrOr("symbol", k).ToUpperInvariant();
                double qty = p.GetDouble("quantity", "qty", "size") ?? 0;
                if (string.IsNullOrEmpty(sym) || Math.Abs(qty) <= 1e-9) continue;
                string assetCls = p.GetStrOr("asset_class", sym.EndsWith("USDT") ? "加密永续" : "传统映射");
                if (assetCls.Contains("传统")) trPosCnt++; else crPosCnt++;
                string side = p.GetStrOr("side", p.GetStrOr("direction", qty < 0 ? "SHORT" : "LONG")).ToUpperInvariant();
                double lev = p.GetNum("leverage", 1);
                double entry = p.GetDouble("entry_price", "avg_price") ?? 0;
                double mark = p.GetDouble("mark_price", "last_price") ?? entry;
                double notional = p.GetDouble("notional_usd") ?? Math.Abs(qty) * mark;
                double margin = p.GetDouble("margin_usd") ?? (lev > 0 ? notional / lev : notional);
                double liq = p.GetDouble("liquidation_price", "liq_price") ?? 0;
                double sl = p.GetDouble("stop_loss_price", "sl_price") ?? 0;
                double tp = p.GetDouble("take_profit_price", "tp_price") ?? 0;
                double pnl = p.GetDouble("unrealized_pnl_usd", "unrealized_pnl", "pnl") ?? 0;
                double pnlPct = margin > 0 ? pnl / margin * 100.0 : 0;
                double mfeR = p.GetDouble("mfe_r") ?? 0;
                double maeR = p.GetDouble("mae_r") ?? 0;
                string regime = p.GetStrOr("regime", p.GetStrOr("strategy_tag", "CTA_AX"));

                posRows.Add(new(
                    sym,
                    $"{sym} · {regime}",
                    $"{side} {lev:0}x ISO",
                    $"${notional:N2} (${margin:N2})",
                    $"{JsonExt.FmtPx(entry)} / {JsonExt.FmtPx(mark)}",
                    liq > 0 ? JsonExt.FmtPx(liq) : "--",
                    sl > 0 || tp > 0 ? $"{JsonExt.FmtPx(sl)} / {JsonExt.FmtPx(tp)}" : "--",
                    $"{(pnl >= 0 ? "+" : "-")}${Math.Abs(pnl):N2} ({(pnlPct >= 0 ? "+" : "")}{pnlPct:F1}%) · MFE {mfeR:F2}R/MAE {maeR:F2}R",
                    pnl));
            }
        }
        _k2BadgeTxt.Text = $"{posRows.Count} 持仓 ({crPosCnt}加密/{trPosCnt}传统)";
        _txtPosCycles.Text = $"{ax.GetNum("cycles", ax.GetNum("step_count", 0)):0} 周期";
        double avgMfe = att.GetDouble("avg_mfe_r") ?? 0;
        double avgMae = att.GetDouble("avg_mae_r") ?? 0;
        _txtAttrFootL.Text = $"Alpha-X 归因：闭环 {closedCnt} 笔 · 胜率 {winRate:F1}% · 盈亏比 {pf:F2} · 均 MFE {avgMfe:F2}R / 均 MAE {avgMae:F2}R";
        _gridPos.SetRows(posRows, r => [r.SymSub, r.SideLev, r.NotionalMargin, r.EntryMark, r.LiqPx, r.SlTp, r.PnlMfe], r => (0, r.PnlVal >= 0 ? 1 : -1));

        // 微观结构评分矩阵
        var itemsScan = scanObj.GetArr("rows");
        if (itemsScan.Count == 0) itemsScan = d.GetArr("opportunities");
        RenderScanItems(itemsScan);
        _ = RefreshCarryOverviewAsync();
    }

    private async Task RefreshCarryOverviewAsync()
    {
        if (DesktopCacheService.TryGet("cr_carry_v1", out var cached, out _))
            RenderCarryOverview(cached);
        var res = await _host.Api.GetAsync("/api/crypto/carry-overview", suppressAuthEvent: true, timeoutSec: 15);
        if (!res.Ok) return;
        DesktopCacheService.Set("cr_carry_v1", res.Data);
        RenderCarryOverview(res.Data);
    }

    private void RenderCarryOverview(JsonElement d)
    {
        _txtCarryMeta.Text = $"平均年化 {d.GetNum("avg_funding_apr_pct"):+0.0;-0.0;0.0}% · 领跑 {d.GetStrOr("top_symbol", "--")} ({d.GetNum("top_apr_pct"):+0.0;-0.0;0.0}%) · 可执行 {d.GetNum("actionable_count"):0} 项";
        var rows = d.GetArr("rows").Select(r =>
        {
            double net = r.GetNum("net_carry_apr_pct");
            return new CarryRow(
                r.GetStr("symbol"),
                r.GetStrOr("venue", "BINANCE"),
                JsonExt.FmtPx(r.GetDouble("mark_price")),
                $"{r.GetNum("funding_8h_pct"):+0.0000;-0.0000;0.0000}%",
                $"{r.GetNum("funding_apr_pct"):+0.0;-0.0;0.0}%",
                $"{r.GetNum("basis_bps"):+0.0;-0.0;0.0}",
                $"${r.GetNum("open_interest_m"):N0}M",
                $"{net:+0.0;-0.0;0.0}%",
                r.GetStrOr("carry_signal", "NEUTRAL"),
                net);
        }).ToList();
        _gridCarry.SetRows(rows, r => [r.Sym, r.Venue, r.MarkPx, r.F8h, r.FApr, r.BasisBps, r.OiM, r.NetApr, r.Signal], r => (0, r.RawNet >= 8.0 ? 1 : (r.RawNet < 0 ? -1 : 0)));
    }

    private void RenderScanItems(List<JsonElement> items)
    {
        var rows = items.Select(r =>
        {
            string sym = r.GetStr("symbol").ToUpperInvariant();
            string cn = r.GetStr("cn_name");
            if (string.IsNullOrEmpty(cn)) cn = CoinCn.GetValueOrDefault(sym, "");
            string symDisp = string.IsNullOrEmpty(cn) ? sym : $"{sym} {cn}";
            string rawCls = r.GetStr("asset_class");
            string cls = rawCls == "TRADFI_PERP" ? "传统映射" : (string.IsNullOrEmpty(rawCls) || rawCls == "CRYPTO_PERP" ? "加密永续" : rawCls);
            double mark = r.GetDouble("mark_price", "price", "last_price") ?? 0;
            double basisBp = r.GetDouble("basis_bps", "premium_bps") ?? 0;
            string markBasis = $"{JsonExt.FmtPx(mark)} ({(basisBp >= 0 ? "+" : "")}{basisBp:F1}bp)";
            double fr8h = r.GetDouble("funding_rate_pct", "funding_8h_pct") ?? 0;
            double frAnn = r.GetDouble("annualized_funding_pct") ?? fr8h * 3 * 365;
            string funding = $"{fr8h:F4}% ({(frAnn >= 0 ? "+" : "")}{frAnn:F1}%)";
            string oiQuad = r.GetStrOr("oi_quadrant", r.GetStrOr("positioning_quadrant", "NEUTRAL_CHOP"));
            double cvd = r.GetDouble("taker_ratio", "cvd_15m", "cvd_ratio_15m") ?? 1.0;
            double score = r.GetDouble("direction_score", "score", "composite_score") ?? 0;
            string sig = r.GetStrOr("signal", r.GetStrOr("action", r.GetStrOr("direction", "HOLD"))).ToUpperInvariant();
            double sugLev = r.GetDouble("recommended_leverage", "suggested_leverage") ?? 3;
            string reason = r.GetStr("rationale", "microstructure_reason", "reason_cn");
            if (string.IsNullOrWhiteSpace(reason)) reason = r.GetStrOr("summary", "--");
            int dir = sig is "LONG" or "BUY" ? 1 : (sig is "SHORT" or "SELL" ? -1 : 0);

            return new CryptoOpp(
                sym, symDisp, cls, markBasis, funding, oiQuad,
                $"{cvd:F2}",
                $"{(score >= 0 ? "+" : "")}{score:F1}",
                $"{sig} {sugLev:0}x",
                reason,
                dir);
        }).ToList();

        _txtScanCount.Text = $"{rows.Count} 项";
        _gridOpp.SetRows(rows, r => [r.SymDisp, r.AssetCls, r.MarkBasis, r.Funding, r.OiQuad, r.Cvd15m, r.ScoreStr, r.SigLev, r.BasisReason], r => (0, r.Dir));
    }

    private async Task SetTradeScopeAsync(string scope)
    {
        string prev = _tradeScope;
        _tradeScope = scope;
        _pendingScope = scope;
        _pendingScopeUntilUtc = DateTime.UtcNow.AddSeconds(20);
        SyncSegButtons(_scopeBtns, scope);
        var res = await _host.Api.PostAsync("/api/settings", new { config = new { crypto_trade_scope = scope } });
        if (!res.Ok)
        {
            _pendingScope = null;
            _tradeScope = prev;
            SyncSegButtons(_scopeBtns, prev);
            _host.Notify($"切换执行池失败：{res.Error}", true);
            return;
        }
        _host.Toast($"已切换执行池：{scope}", "ok");
        // 必须强制走网络拉取最新配置，不能读 15s SWR 旧缓存（旧缓存正是按钮弹回的原因）
        await RefreshAsync(false);
    }

    private async Task SetLeverageAsync(string levKey)
    {
        if (int.TryParse(levKey, out int targetLev) && targetLev >= 5 && !string.Equals(_levKey, levKey, StringComparison.OrdinalIgnoreCase))
        {
            double liqMovePct = 100.0 / targetLev;
            string warnMsg =
                $"您即将把逐仓合约杠杆提升至 {targetLev}x（高风险区）：\n\n"
                + $"• 理论强平触发距离仅约 ±{liqMovePct:F1}%（极端插针行情下极易瞬间爆仓）\n"
                + $"• 双边手续费、滑点与资金费率磨损将同步放大 {targetLev} 倍\n"
                + $"• 机构风控建议：常态保持「自适应」或 ≤ 3x 逐仓杠杆\n\n"
                + $"确认知晓以上风险并切换至 {targetLev}x 吗？";
            bool confirmed = await PrismDialog.ShowConfirmAsync(
                $"高杠杆风险警告 ({targetLev}x 逐仓)",
                warnMsg,
                targetLev >= 10 ? PrismDialogTone.Danger : PrismDialogTone.Warning,
                $"知晓风险，切换至 {targetLev}x",
                "取消，保持安全杠杆");
            if (!confirmed)
            {
                SyncSegButtons(_levBtns, _levKey);
                return;
            }
        }

        string prevLev = _levKey;
        _levKey = levKey;
        _pendingLevKey = levKey;
        _pendingLevUntilUtc = DateTime.UtcNow.AddSeconds(20);
        SyncSegButtons(_levBtns, levKey);
        int parsedLev = int.TryParse(levKey, out int lv) ? lv : 3;
        object cfgObj = levKey == "auto"
            ? new { crypto_leverage_mode = "auto" }
            : new
            {
                crypto_leverage_mode = "fixed",
                futures_leverage = parsedLev,
                futures_allow_high_leverage_sandbox = parsedLev > 20,
            };
        var res = await _host.Api.PostAsync("/api/settings", new { config = cfgObj });
        if (res.Ok)
            _host.Toast(levKey == "auto" ? "已切换为波动率自适应杠杆" : $"已设定逐仓杠杆：{parsedLev}x", "ok");
        else
        {
            _pendingLevKey = null;
            _levKey = prevLev;
            SyncSegButtons(_levBtns, prevLev);
            _host.Notify($"切换杠杆失败：{res.Error}", true);
            return;
        }
        await RefreshAsync(false);
    }

    private async Task ScanMarketAsync(bool useLlm)
    {
        string venue = UiFactory.GetComboTag(_cmbVenue, "binance");
        await _host.RunBusyAsync(useLlm ? "LLM 大模型催化复核中…" : $"刷新 {venue.ToUpperInvariant()} 衍生品矩阵…", async () =>
        {
            var res = await _host.Api.PostAsync("/api/crypto/scan", new { venue, pool_mode = _scanPool, limit = 24, use_llm = useLlm });
            if (res.Ok && res.Data.GetBool(true, "ok"))
            {
                var scanObj = res.Data.GetObj("scan");
                var items = scanObj.GetArr("rows");
                if (items.Count == 0) items = res.Data.GetArr("rows");
                if (items.Count == 0) items = res.Data.GetArr("opportunities");
                RenderScanItems(items);
                _host.Notify(useLlm ? $"LLM 催化复核完成，共 {items.Count} 个合约" : $"行情矩阵已刷新（{items.Count} 项）");
            }
            else _host.Notify($"扫描失败：{res.Error}", true);
        });
    }

    private async Task AlphaStepAsync()
    {
        string venue = UiFactory.GetComboTag(_cmbVenue, "binance");
        await _host.RunBusyAsync("执行 Alpha-X 策略周期…", async () =>
        {
            var res = await _host.Api.PostAsync("/api/crypto/alpha-x/step", new { venue, action = "step", trade_scope = _tradeScope });
            _host.Notify(res.Ok ? "Alpha-X 周期执行完成" : res.Error, !res.Ok);
            await RefreshAsync(true);
        });
    }

    private async Task RunLeverageAuditAsync()
    {
        string venue = UiFactory.GetComboTag(_cmbVenue, "binance");
        await _host.RunBusyAsync("执行杠杆风控审计…", async () =>
        {
            var res = await _host.Api.PostAsync("/api/crypto/leverage-audit", new { venue, symbol = "BTCUSDT" });
            if (res.Ok)
            {
                string pretty = JsonSerializer.Serialize(res.Data, new JsonSerializerOptions { WriteIndented = true });
                _host.ShowCode($"杠杆风控审计 · {venue.ToUpperInvariant()}", pretty);
            }
            else _host.Notify(res.Error, true);
        });
    }
}
