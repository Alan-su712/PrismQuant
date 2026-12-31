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

/// <summary>公开永续成交与各交易所的策略快照、模拟账本分区显示。</summary>
public sealed class CryptoView : UserControl, IWorkstationView, IDisposable
{
    private const string CarryPath = "/api/crypto/carry-overview";
    private readonly WorkstationHost _host;
    private readonly PerpetualComparison _comparison;
    private readonly WorkspaceTabs _tabs;
    private readonly Grid _body = new();
    private readonly ComboBox _cmbVenue, _pool;
    private readonly Button _scan = ActionButton("生成扫描"), _review = ActionButton("模型复核");
    private readonly Button _step = ActionButton("运行模拟周期"), _audit = ActionButton("杠杆审计");
    private readonly Grid _scope = new(), _leverage = new();
    private readonly TextBlock _txtHeaderMeta = Caption(), _scanCount = Caption(), _carryMeta = Caption(), _posMeta = Caption();
    private readonly TextBlock _k1Val = Value(), _k2Val = Value(), _k3Val = Value(), _k4Val = Value();
    private readonly TextBlock _k1Sub = Caption(), _k2Sub = Caption(), _k3Sub = Caption(), _k4Sub = Caption();
    private readonly TextBlock _margin = Caption(), _risk = Value(), _breakEven = Value(), _scanDetail = Caption();
    private readonly LineChartControl _chart = new() { EmptyText = "暂无同源模拟净值" };
    private readonly SkiaMarketGrid _gridPos = Table(), _gridOpp = Table(), _gridCarry = Table();
    private readonly Grid _paper, _sourceBar;
    private readonly Border _carry, _matrix;
    private string _active = "compare";
    private int _version, _context;
    private JsonElement _data;
    private bool _writing, _changingPool;
    private string Venue => UiFactory.GetComboTag(_cmbVenue);
    private string Pool => UiFactory.GetComboTag(_pool);
    private JsonElement Config => _data.GetObj("config");
    private bool CanWrite => Venue is "binance" or "bybit" && Venue == _host.Accounts.Crypto
        && Config.GetStr("venue") == Venue && Config.GetStr("execution_mode") == "paper";
    private string TradeScope => Config.GetStr("crypto_trade_scope");

    private static TextBlock Caption() => new() { Classes = { "muted" }, FontSize = UiScale.Caption,
        TextTrimming = TextTrimming.CharacterEllipsis, VerticalAlignment = VerticalAlignment.Center };
    private static TextBlock Value() => new() { Classes = { "mono" }, FontSize = UiScale.Value, FontWeight = FontWeight.SemiBold,
        TextTrimming = TextTrimming.CharacterEllipsis };
    private static Button ActionButton(string text) => new() { Content = text, Classes = { "ghost" }, FontSize = UiScale.Caption, Padding = new Thickness(10, 5) };
    private static SkiaMarketGrid Table() => new() { FitRowHeight = 30, CellPadding = 7, EmptyText = "当前来源暂无可用记录" };

    public CryptoView(WorkstationHost host)
    {
        _host = host;
        _comparison = new PerpetualComparison(host);
        _tabs = new WorkspaceTabs([("compare", "永续对照"), ("scan", "策略扫描"), ("carry", "费率与基差"), ("paper", "模拟账户")], _active, SelectTab);
        _cmbVenue = UiFactory.MakeCombo([("币安", "binance"), ("Bybit", "bybit"), ("OKX", "okx"),
            ("Bitget", "bitget"), ("Hyperliquid", "hyperliquid")], 150, 0);
        UiFactory.SelectComboTag(_cmbVenue, _comparison.Venue);
        _pool = UiFactory.MakeCombo([("主流永续", "crypto_major"), ("传统资产永续", "tradfi_perps"), ("链上观察池", "binance_alpha")], 154, 0);
        _cmbVenue.SelectionChanged += (_, _) => ChangeSource();
        _pool.SelectionChanged += (_, _) => { if (!_changingPool) ChangeSource(); };
        _scan.Click += async (_, _) => await RunAsync("scan");
        _review.Click += async (_, _) => await RunAsync("review");
        _step.Click += async (_, _) => await RunAsync("step");
        _audit.Click += async (_, _) => await RunAsync("audit");
        var refresh = ActionButton("刷新");
        refresh.Click += async (_, _) => await RefreshAsync(false);
        var top = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
        Grid.SetColumn(refresh, 1);
        top.Children.Add(_tabs);
        top.Children.Add(refresh);
        _sourceBar = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,Auto,*,Auto"), ColumnSpacing = UiScale.Gap,
            Margin = new Thickness(0, UiScale.Gap, 0, 0), IsVisible = false };
        Grid.SetColumn(_pool, 1);
        Grid.SetColumn(_txtHeaderMeta, 2);
        var actions = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Unit, Children = { _scan, _review, _audit, _step } };
        Grid.SetColumn(actions, 3);
        _sourceBar.Children.Add(_cmbVenue);
        _sourceBar.Children.Add(_pool);
        _sourceBar.Children.Add(_txtHeaderMeta);
        _sourceBar.Children.Add(actions);

        _gridOpp.SetColumns(new("合约", 0, 1.23f, GridColKind.Symbol), new("标记价", 0, 1, GridColKind.Numeric),
            new("基差 bp", 0, .85f, GridColKind.Pnl), new("单期费率", 0, 1, GridColKind.Pnl),
            new("持仓量变化", 0, 1, GridColKind.Pnl), new("主动买卖比", 0, 1, GridColKind.Numeric),
            new("方向分", 0, .9f, GridColKind.Pnl), new("信号", 70, kind: GridColKind.Badge),
            new("依据", 0, 2.1f));
        _gridOpp.SelectionChanged += obj => ShowRationale(obj);
        _scanDetail.TextWrapping = TextWrapping.Wrap;
        _scanDetail.MaxLines = 3;
        _scanDetail.Margin = new Thickness(12, 9);
        var scanPanel = new Grid { RowDefinitions = new RowDefinitions("*,Auto") };
        Grid.SetRow(_scanDetail, 1);
        scanPanel.Children.Add(_gridOpp);
        scanPanel.Children.Add(_scanDetail);
        _matrix = UiFactory.BentoPane("永续策略快照", _scanCount, scanPanel);
        _gridCarry.SetColumns(new("合约", 0, 1.2f, GridColKind.Symbol), new("来源", 0, 1), new("标记价", 0, 1.1f, GridColKind.Numeric),
            new("结算间隔", 0, .9f, GridColKind.Numeric), new("单期费率", 0, 1, GridColKind.Pnl), new("年化费率", 0, 1, GridColKind.Pnl),
            new("基差 bp", 0, .88f, GridColKind.Pnl), new("持仓量 百万美元", 0, 1.27f, GridColKind.Numeric),
            new("估算净年化", 0, 1.1f, GridColKind.Pnl));
        _carry = UiFactory.BentoPane("永续资金费率与基差", _carryMeta, _gridCarry);
        _gridPos.SetColumns(new("合约", 0, 1.13f, GridColKind.Symbol), new("方向", 60, kind: GridColKind.Badge),
            new("杠杆", 0, .7f, GridColKind.Numeric), new("名义金额", 0, 1.08f, GridColKind.Numeric),
            new("保证金", 0, 1, GridColKind.Numeric), new("开仓均价", 0, 1, GridColKind.Numeric),
            new("标记价", 0, 1, GridColKind.Numeric), new("强平价", 0, 1, GridColKind.Numeric),
            new("止损 / 止盈", 0, 1.7f, GridColKind.Numeric), new("未实现盈亏", 0, 1.15f, GridColKind.Pnl));
        _paper = BuildPaper();
        foreach (var table in new[] { _gridPos, _gridOpp, _gridCarry })
        {
            table.RowDoubleClicked += obj => OpenChart(Symbol(obj));
            AttachCryptoWatchMenu(table, () => Symbol(table.SelectedData));
        }
        _body.Margin = new Thickness(0, UiScale.Gap, 0, 0);
        _body.Children.Add(_comparison);
        var root = new Grid { RowDefinitions = new RowDefinitions("Auto,Auto,*") };
        Grid.SetRow(_sourceBar, 1);
        Grid.SetRow(_body, 2);
        root.Children.Add(UiFactory.CommandBar(top));
        root.Children.Add(_sourceBar);
        root.Children.Add(_body);
        Content = root;
        _host.PrivacyMaskChanged += OnPrivacy;
        _host.AccountChanged += ChangeSource;
        DetachedFromVisualTree += (_, _) => Stop();
    }

    private Grid BuildPaper()
    {
        var metrics = UiFactory.KpiStrip(
            UiFactory.KpiGlassCard("模拟净值 · 美元", _k1Val, _k1Sub),
            UiFactory.KpiGlassCard("未实现盈亏", _k2Val, _k2Sub),
            UiFactory.KpiGlassCard("累计收益率", _k3Val, _k3Sub),
            UiFactory.KpiGlassCard("已支付费用", _k4Val, _k4Sub));
        ToolTip.SetTip(_k4Sub, "四小时模拟策略只用资金费记录完整的平仓计算胜率。历史费用缺失时，账面收益也可能不完整。");
        var settings = new StackPanel { Spacing = UiScale.Gap, Margin = UiScale.TabPadding };
        var limits = new Grid { ColumnDefinitions = new ColumnDefinitions("*,*"), ColumnSpacing = UiScale.Gap };
        void Limit(int column, string label, TextBlock value)
        {
            var title = Caption();
            title.Text = label;
            var panel = new StackPanel { Spacing = UiScale.Unit, Children = { title, value } };
            Grid.SetColumn(panel, column);
            limits.Children.Add(panel);
        }
        Limit(0, "单笔风险上限", _risk);
        Limit(1, "保本阈值", _breakEven);
        settings.Children.Add(new Border
        {
            CornerRadius = UiScale.Medium, Padding = UiScale.TabPadding,
            [!Border.BackgroundProperty] = UiFactory.DynRes("SurfaceGroupBrush"), Child = limits
        });
        void Options(Grid group, string label, string action, int columns, params (string Key, string Label)[] choices)
        {
            var caption = Caption();
            caption.Text = label;
            settings.Children.Add(caption);
            group.ColumnSpacing = group.RowSpacing = UiScale.Unit;
            for (int i = 0; i < columns; i++) group.ColumnDefinitions.Add(UiFactory.ColStar(action == "leverage" && i == 0 ? 2 : 1, 0));
            foreach (var (key, text) in choices)
            {
                int i = group.Children.Count;
                if (i % columns == 0) group.RowDefinitions.Add(new RowDefinition(GridLength.Auto));
                var option = new Button { Content = text, Tag = key, Classes = { "seg" },
                    CornerRadius = new CornerRadius(UiScale.Section), Padding = UiScale.CompactPadding,
                    MinHeight = UiScale.Control, HorizontalAlignment = HorizontalAlignment.Stretch };
                ToolTip.SetTip(option, OptionName(key));
                option.Click += async (_, _) => await RunAsync(action, key);
                Grid.SetColumn(option, i % columns);
                Grid.SetRow(option, i / columns);
                group.Children.Add(option);
            }
            settings.Children.Add(new Border { CornerRadius = new CornerRadius(UiScale.Section),
                Padding = UiScale.CompactPadding, Child = group,
                [!Border.BackgroundProperty] = UiFactory.DynRes("SurfaceFieldBrush") });
        }
        Options(_scope, "模拟/实盘执行池", "scope", 3, ("crypto_major", "仅加密主流"),
            ("tradfi_perps", "仅传统映射"), ("both", "加密+传统联合"));
        Options(_leverage, "杠杆倍数", "leverage", 8, ("auto", "自适应"), ("2", "2×"), ("3", "3×"),
            ("5", "5×"), ("10", "10×"), ("15", "15×"), ("20", "20×"), ("30", "30×"));
        var marginBadge = new Border { CornerRadius = new CornerRadius(UiScale.Section), Padding = UiScale.SegmentPadding,
            [!Border.BackgroundProperty] = UiFactory.DynRes("SurfaceGroupBrush"), Child = _margin };
        var controls = UiFactory.BentoPane("执行参数", marginBadge, new ScrollViewer { Content = settings });
        var chart = UiFactory.BentoPane("模拟净值曲线", _chart);
        ToolTip.SetTip(_posMeta, AccountScope.PaperHint);
        var pos = UiFactory.BentoPane("模拟持仓", _posMeta, _gridPos);
        var page = new Grid { ColumnDefinitions = new ColumnDefinitions("1.6*,*"), RowDefinitions = new RowDefinitions("Auto,*,*"),
            RowSpacing = UiScale.Gap, ColumnSpacing = UiScale.Gap };
        page.SizeChanged += (_, e) =>
        {
            bool compact = e.NewSize.Height < UiScale.Compact;
            page.RowDefinitions[1].Height = new GridLength(compact ? 1.45 : 1, GridUnitType.Star);
            settings.Spacing = compact ? UiScale.Gap : UiScale.Inset;
        };
        Grid.SetColumnSpan(metrics, 2);
        Grid.SetRow(chart, 1);
        Grid.SetRow(controls, 1);
        Grid.SetColumn(controls, 1);
        Grid.SetRow(pos, 2);
        Grid.SetColumnSpan(pos, 2);
        page.Children.Add(metrics);
        page.Children.Add(chart);
        page.Children.Add(controls);
        page.Children.Add(pos);
        return page;
    }

    private static string Symbol(object? item) => item is JsonElement row ? row.GetStr("symbol") : (item as Position)?.Symbol ?? "";

    private void OpenChart(string symbol)
    {
        if (symbol.Length == 0) return;
        if (Venue is not ("binance" or "bybit" or "okx" or "bitget") || !symbol.EndsWith("USDT", StringComparison.Ordinal))
        {
            _host.Toast("该合约暂无同源图表", "warn");
            return;
        }
        _host.SelectChannel("crypto", Venue == "binance" ? "binance_perpetual" : Venue);
        _host.OpenSymbolInTrade("crypto", symbol);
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
                new($"打开 {sym} 同源盘口与图表", () => OpenChart(sym)),
            ], PlacementMode.Pointer, showAtPointer: true);
        };
    }

    public void ApplyTheme(bool isLight, bool isGlass = true)
    {
        _chart.IsLightTheme = isLight;
        _chart.IsGlassBackdrop = isGlass;
        _comparison.ApplyTheme(isLight, isGlass);
        RenderPaper();
    }

    public void ApplyFont(string cssFont) => _chart.ApplyFont(cssFont);

    private void Stop()
    {
        _comparison.Stop();
        _version++;
        _context++;
    }

    public void Dispose()
    {
        Stop();
        _host.AccountChanged -= ChangeSource;
        _host.PrivacyMaskChanged -= OnPrivacy;
    }

    private void SelectTab(string key)
    {
        if (key == _active) return;
        Stop();
        _tabs.Select(key);
        if (_active == "compare") UiFactory.SelectComboTag(_cmbVenue, _comparison.Venue);
        _active = key;
        _sourceBar.IsVisible = key != "compare";
        _pool.IsVisible = key is "scan" or "carry";
        _scan.IsVisible = _review.IsVisible = key == "scan";
        _audit.IsVisible = _step.IsVisible = key == "paper";
        Control page = key switch { "paper" => _paper, "scan" => _matrix, "carry" => _carry, _ => _comparison };
        _body.Children.Clear();
        _body.Children.Add(page);
        MotionEngine.PlayTabCrossFade(page, 0);
        ChangeSource();
    }

    private void ChangeSource()
    {
        if (_changingPool) return;
        _context++;
        _version++;
        _data = default;
        _changingPool = true;
        foreach (var item in _pool.Items.OfType<ComboBoxItem>())
            item.IsEnabled = Venue == "binance" || item.Tag as string == "crypto_major";
        if (Venue != "binance") UiFactory.SelectComboTag(_pool, "crypto_major");
        _changingPool = false;
        _gridCarry.Clear();
        _carryMeta.Text = _scanCount.Text = "";
        RenderPaper();
        RenderScan(default);
        SyncActions();
        if (TopLevel.GetTopLevel(this) != null) _ = RefreshAsync(false);
    }

    private void SyncActions()
    {
        bool execute = CanWrite && !_writing;
        _scan.IsEnabled = _review.IsEnabled = _audit.IsEnabled = execute;
        _step.IsEnabled = execute && TradeScope is "crypto_major" or "tradfi_perps" or "both";
        _scope.IsEnabled = _leverage.IsEnabled = execute && Config.GetStr("active_domain") == "crypto";
        _txtHeaderMeta.Text = _writing ? "正在核验操作" : _active == "carry" ? "按源周期展示  ·  未提供时不推算年化"
            : CanWrite ? "模拟环境  ·  操作仅限当前渠道" : "只读  ·  尚未核验为当前模拟渠道";
    }

    public Task RefreshAsync(bool silent = false) =>
        _active == "compare" ? _comparison.RefreshAsync(silent) : RefreshStrategyAsync(silent);

    private async Task RefreshStrategyAsync(bool silent)
    {
        int version = ++_version;
        string path = _active == "carry" ? CarryPath : "/api/crypto/omni";
        var res = await _host.Api.GetSwrAsync($"{path}?venue={Uri.EscapeDataString(Venue)}&pool={Uri.EscapeDataString(Pool)}",
            TimeSpan.FromSeconds(15), forceNetwork: !silent, suppressAuthEvent: true);
        if (version != _version) return;
        var data = res.Data;
        bool valid = res.Ok && data.GetBool("ok") && data.GetStr("venue") == Venue;
        if (_active == "carry")
        {
            RenderCarry(valid && SameFeed(data) && data.GetBool("available") ? data : default, res.FromCache);
            return;
        }
        var config = data.GetObj("config");
        if (config.GetStr("venue") != Venue || config.GetStr("crypto_scan_pool") != Pool
            || !new AccountScope("", Venue).MatchesCrypto(data)) valid = false;
        _data = valid ? data : default;
        var scan = _data.GetObj("scan");
        RenderScan(SameFeed(scan) ? scan : default);
        RenderPaper();
        SyncActions();
        if (res.FromCache) _txtHeaderMeta.Text = "缓存 · " + _txtHeaderMeta.Text;
    }

    private bool SameFeed(JsonElement data) => data.GetStr("venue") == Venue && data.GetStr("pool_mode") == Pool
        && data.GetStrOr("effective_feed_venue", Venue) == Venue && data.GetBool("supported", true);

    private static string N(double? n, string format = "0.##", string suffix = "") => n.HasValue ? n.Value.ToString(format) + suffix : "—";
    private static string P(double? n) => n is > 0 ? QuoteDisplay.Price(n) : "—";
    private static string Pct(double? n) => N(n, "+0.####;-0.####;0", "%");
    private static string Clock(string s) => DateTimeOffset.TryParse(s, out var t) ? t.AtDisplayZone().ToString("MM-dd HH:mm") : "时间未知";

    private IEnumerable<JsonElement> Rows(JsonElement data) => data.GetArr("rows")
        .Where(row => Symbol(row).Length > 0 && row.GetStrOr("venue", Venue).Equals(Venue, StringComparison.OrdinalIgnoreCase)
            && row.GetStrOr("effective_feed_venue", Venue) == Venue);

    private void ShowRationale(object? selected)
    {
        string summary = selected is JsonElement row ? row.GetStr("rationale", "reason_cn", "summary") : "";
        _scanDetail.Text = summary.Length > 0 ? summary : "选中合约查看策略依据。标记价仅用于策略分析。";
    }

    private void RenderScan(JsonElement scan)
    {
        var rows = Rows(scan).ToList();
        _scanCount.Text = rows.Count > 0 ? $"{rows.Count} 项   ·   {Clock(scan.GetStr("generated_utc", "updated_at"))}" : "暂无同源扫描";
        _gridOpp.SetRows(rows, row =>
        {
            string side = row.GetStr("signal", "direction") switch { "LONG" => "多", "SHORT" => "空", "HOLD" => "观察", _ => "—" };
            return [Symbol(row), P(row.GetDouble("mark_price")), N(row.GetDouble("basis_bps")),
                Pct(row.GetDouble("funding_rate_pct")), Pct(row.GetDouble("oi_change_pct")), N(row.GetDouble("taker_ratio"), "0.###"),
                N(row.GetDouble("direction_score")), side, row.GetStrOr("rationale", "—")];
        });
        _gridOpp.EmptyText = "当前交易所与扫描池暂无同源策略数据";
        ShowRationale(null);
    }

    private void RenderCarry(JsonElement data, bool cached)
    {
        var rows = Rows(data).Where(r => r.GetDouble("funding_rate_pct") != null).ToArray();
        _gridCarry.EmptyText = "暂无可核对的同源费率";
        _carryMeta.Text = rows.Length == 0 ? "未取得数据" : $"{(cached ? "缓存 · " : "")}{rows.Length} 项   ·   {Clock(data.GetStr("updated_at"))}";
        _gridCarry.SetRows(rows, r =>
        {
            double? interval = r.GetDouble("funding_interval_sec") is > 0 and double sec ? sec / 3600 : null;
            return [Symbol(r), Venue.ToUpperInvariant(), P(r.GetDouble("mark_price")), N(interval, "0.##", " 小时"),
                Pct(r.GetDouble("funding_rate_pct")), Pct(interval.HasValue ? r.GetDouble("annualized_funding_pct", "funding_apr_pct") : null),
                N(r.GetDouble("basis_bps")), N(r.GetDouble("open_interest_m") ?? r.GetDouble("open_interest_usd") / 1e6),
                Pct(interval.HasValue ? r.GetDouble("net_carry_apr_pct") : null)];
        });
    }

    private void OnPrivacy(bool masked)
    {
        _context++;
        RenderPaper();
    }

    private void RenderPaper()
    {
        var state = _data.GetObj("alpha_x");
        // 缺少账本时服务会给出初始本金。旧版无模式记录仅保留已有持仓的模拟快照。
        var mode = state.GetStr("execution_mode");
        bool legacy = mode == "" && Config.GetStr("execution_mode") == "paper" && state.TryProp("positions", out var prior) &&
            (prior.ValueKind == JsonValueKind.Object && prior.EnumerateObject().Any() ||
             prior.ValueKind == JsonValueKind.Array && prior.GetArrayLength() > 0);
        if (state.GetStr("venue") != Venue || mode != "paper" && !legacy) state = default;
        var attr = _data.GetObj("attribution");
        if (attr.GetStr("venue") != Venue || state.ValueKind != JsonValueKind.Object ||
            attr.GetStr("updated_utc") != state.GetStr("updated_utc")) attr = default;
        var cfg = Config;
        var leverage = cfg.GetStr("crypto_leverage_mode") switch
        {
            "auto" => "auto", "fixed" => N(cfg.GetDouble("futures_leverage"), "0"), _ => ""
        };
        var margin = cfg.GetStr("futures_margin_mode").ToUpperInvariant() switch
        {
            "ISOLATED" => "逐仓", "CROSS" or "CROSSED" => "全仓", _ => "—"
        };
        _margin.Text = cfg.GetStr("crypto_leverage_mode") == "fixed" && leverage != "—"
            ? $"{leverage}× · {LocaleService.Tr(margin)}" : margin;
        foreach (var button in _scope.Children.OfType<Button>())
        {
            button.IsEnabled = Venue == "binance" || Equals(button.Tag, "crypto_major");
            UiFactory.SetExclusiveClass(button, "seg-active", "seg", Equals(button.Tag, TradeScope));
        }
        foreach (var button in _leverage.Children.OfType<Button>())
            UiFactory.SetExclusiveClass(button, "seg-active", "seg", Equals(button.Tag, leverage));
        _risk.Text = Pct(cfg.GetDouble("futures_max_risk_per_trade_pct")).TrimStart('+');
        _breakEven.Text = N(cfg.GetDouble("crypto_breakeven_r"), "0.##", " R");
        if (_host.PrivacyMasked)
        {
            _k1Val.Text = _k1Sub.Text = _k2Val.Text = _k2Sub.Text = _k3Val.Text = _k3Sub.Text = _k4Val.Text = _k4Sub.Text = "••••••";
            _chart.EmptyText = _gridPos.EmptyText = _posMeta.Text = "账户信息已隐匿";
            _gridPos.Clear();
            _chart.SetData([]);
            return;
        }
        double? net = state.GetDouble("equity_usd"), initial = state.GetDouble("initial_capital_usd");
        double? pnl = state.GetDouble("unrealized_pnl_usd");
        double? total = attr.GetDouble("total_return_pct") ?? (initial > 0 ? 100 * (net / initial - 1) : null);
        _k1Val.Text = JsonExt.FmtUsd(net);
        _k1Sub.Text = $"可用  {JsonExt.FmtUsd(state.GetDouble("available_balance_usd"))}";
        _k2Val.Text = JsonExt.FmtUsd(pnl);
        _k2Sub.Text = $"已实现  {JsonExt.FmtUsd(state.GetDouble("realized_pnl_usd"))}";
        _k3Val.Text = QuoteDisplay.Change(total);
        _k3Sub.Text = $"最大回撤  {N(state.GetDouble("max_drawdown_pct"), "F2", "%")}";
        _k4Val.Text = JsonExt.FmtUsd(state.GetDouble("fees_paid_usd", "total_fees_usd"));
        var closed = attr.GetDouble("closed_trades_count");
        var verified = state.GetStr("strategy_mode") == "meta_carry_4h" ? closed - attr.GetDouble("unverified_trades_count") : closed;
        var rate = verified > 0 && verified <= closed ? attr.GetDouble("win_rate_pct") : null;
        _k4Sub.Text = verified < closed ? $"已平 {N(closed)}  ·  已核 {N(verified)} 笔  ·  胜率 {N(rate, "F1", "%")}"
            : $"已平仓  {N(closed)} 笔   ·   胜率  {N(rate, "F1", "%")}";
        _k2Val.Foreground = UiFactory.ResBrush(pnl switch { > 0 => "GainBrush", < 0 => "LossBrush", _ => "TextPrimaryBrush" });
        _k3Val.Foreground = UiFactory.ResBrush(total switch { > 0 => "GainBrush", < 0 => "LossBrush", _ => "TextPrimaryBrush" });
        var check = AccountScope.PaperCheck(state);
        _posMeta.Text = state.ValueKind != JsonValueKind.Object ? "暂无模拟账本" :
            (check is { } status ? $"上次计算 {status.Label}   ·   " : "") +
            $"账本 {Clock(state.GetStr("updated_utc"))}   ·   {N(state.GetDouble("cycles_run"))} 轮";
        _chart.EmptyText = "暂无连续净值记录";
        var points = state.GetArr("equity_curve").TakeLast(180).ToList();
        var values = points.Select(c => c.GetDouble("equity_usd", "equity") ?? double.NaN).ToArray();
        _chart.SetData(values.Count(double.IsFinite) >= 2 ? [new ChartSeries("模拟净值", Color.Parse("#3D89EE"), values, true)] : [],
            points.Select(p => Clock(p.GetStr("t", "ts", "utc"))).ToList(), prefix: "$");

        state.TryProp("positions", out var holdings);
        IEnumerable<(string Key, JsonElement Row)> positions = holdings.ValueKind == JsonValueKind.Object
            ? holdings.EnumerateObject().Select(p => (p.Name, p.Value))
            : state.GetArr("positions").Select(p => (Symbol(p), p));
        _gridPos.EmptyText = holdings.ValueKind is JsonValueKind.Array or JsonValueKind.Object
            ? AccountScope.EmptyPaperPositions(state) : "暂无同源模拟持仓快照";
        _gridPos.SetRows(positions.Where(p => p.Row.GetStrOr("venue", Venue) == Venue && p.Row.GetDouble("qty", "quantity", "size") != 0)
            .Select(p => new Position(p.Row.GetStrOr("symbol", p.Key), p.Row)), pos =>
        {
            var p = pos.Data;
            string side = p.GetStr("side", "direction").ToUpperInvariant() switch { "LONG" or "BUY" => "多", "SHORT" or "SELL" => "空", _ => "—" };
            return [pos.Symbol, side, N(p.GetDouble("leverage"), "0.#", "×"), N(p.GetDouble("notional_usd"), "F2"),
                N(p.GetDouble("isolated_margin_usd", "margin_usd"), "F2"), P(p.GetDouble("entry_price", "avg_price")), P(p.GetDouble("mark_price")),
                P(p.GetDouble("liquidation_price", "liq_price")), $"{P(p.GetDouble("server_stop_price", "stop_loss_price", "sl_price"))} / {P(p.GetDouble("take_profit_price", "tp_price"))}",
                JsonExt.FmtUsd(p.GetDouble("unrealized_pnl_usd", "unrealized_pnl"))];
        });
    }

    private sealed record Position(string Symbol, JsonElement Data);

    private static string OptionName(string key) => key switch
    {
        "auto" => "自适应", "crypto_major" => "主流永续", "tradfi_perps" => "传统资产永续",
        "both" => "主流与传统资产", "30" => "30 倍（高杠杆沙盒）", _ => $"{key} 倍",
    };

    private async Task RunAsync(string action, string value = "")
    {
        bool settings = action is "leverage" or "scope";
        if (action == "scope" && Venue != "binance" && value != "crypto_major") return;
        if (_writing || !CanWrite || settings && !_scope.IsEnabled || action == "step" && !_step.IsEnabled) return;
        int context = _context;
        string venue = Venue, pool = Pool, scope = TradeScope;
        string name = venue == "binance" ? "币安" : "Bybit";
        string operation = action switch
        {
            "leverage" => $"将全局合约杠杆设置改为{OptionName(value)}",
            "scope" => $"将全局执行范围改为{OptionName(value)}",
            "step" => $"运行一次{OptionName(scope)}模拟周期",
            "audit" => "执行 BTCUSDT 杠杆审计",
            "review" => "调用已配置的模型复核并更新扫描",
            _ => "刷新策略扫描",
        };
        if (settings) operation = LocaleService.Tr(operation);
        _writing = true;
        SyncActions();
        try
        {
            if (settings || action is "step" or "review")
            {
                string note = settings ? "会保存到共享配置，并影响后续策略执行。"
                    : action == "step" ? "模拟仓位、资金和成交记录可能变动。"
                    : "会向配置的模型提供方发送合约行情，可能产生调用费用。";
                if (!await PrismDialog.ShowConfirmAsync(operation, $"{name} · {operation}\n{note}", PrismDialogTone.Warning, "确认执行")) return;
            }
            if (context != _context || !CanWrite || venue != Venue || pool != Pool || scope != TradeScope ||
                settings && Config.GetStr("active_domain") != "crypto")
            {
                _host.Toast("渠道或执行参数已变化，原操作已取消", "warn");
                return;
            }
            ApiResult result;
            if (settings)
            {
                object config = action == "scope" ? new { crypto_trade_scope = value }
                    : value == "auto" ? new { crypto_leverage_mode = "auto" }
                    : new { crypto_leverage_mode = "fixed", futures_leverage = int.Parse(value),
                        futures_allow_high_leverage_sandbox = value == "30" };
                result = await _host.Api.PostAsync("/api/settings", new { config });
            }
            else if (action == "step")
                result = await _host.Api.PostAsync("/api/crypto/alpha-x/step", new { venue, action = "step", trade_scope = scope });
            else if (action == "audit")
                result = await _host.Api.PostAsync("/api/crypto/leverage-audit", new { venue, symbol = "BTCUSDT" });
            else
                result = await _host.Api.PostAsync("/api/crypto/scan", new { venue, pool_mode = pool, limit = 24, use_llm = action == "review" });

            if (context != _context) return;
            var data = result.Data;
            var audit = data.GetObj("audit");
            bool ok = result.Ok && data.GetBool("ok") && (action switch
            {
                "step" => data.GetStr("venue") == venue,
                "audit" => audit.GetStr("venue") == venue && audit.GetStr("symbol") == "BTCUSDT",
                "review" or "scan" => SameFeed(data.GetObj("scan")),
                _ => data.GetObj("settings").ValueKind == JsonValueKind.Object,
            });
            if (ok && action == "audit")
                _host.ShowCode($"{name} · BTCUSDT 杠杆审计", JsonSerializer.Serialize(audit, new JsonSerializerOptions { WriteIndented = true }));
            else _host.Notify(ok ? $"{name} · {operation}已完成" : $"{name} · 未获同源成功回执，请先核对状态", !ok);
            await RefreshAsync(false);
        }
        finally
        {
            _writing = false;
            SyncActions();
        }
    }
}
