using System.Text.Json;
using Avalonia;
using Avalonia.Animation;
using Avalonia.Controls;
using Avalonia.Controls.Primitives;
using Avalonia.Input;
using Avalonia.Interactivity;
using Avalonia.Layout;
using Avalonia.Media;
using Avalonia.Styling;
using Avalonia.VisualTree;
using Avalonia.Threading;
using PrismQuantDesktop.Controls;
using PrismQuantDesktop.Dialogs;
using PrismQuantDesktop.Services;
using PrismQuantDesktop.Views.Trade;

namespace PrismQuantDesktop.Views;

/// <summary>
/// 图表、盘口与委托共用当前标的，行情来源与账户权限分别核验。
/// </summary>
public sealed partial class TradeView : UserControl, IWorkstationView, IDisposable
{

    private static readonly string[] WatchTradfi = ["SPY", "QQQ", "NVDA", "AAPL", "MSFT", "TSLA", "AMZN", "META", "AVGO", "MU", "GOOGL", "AMD", "TLT", "GLD"];
    private static readonly string[] WatchCrypto = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "DOGEUSDT", "AVAXUSDT", "LINKUSDT"];
    private static readonly Dictionary<string, string> SymbolNames = new(StringComparer.OrdinalIgnoreCase)
    {
        // 大盘指数、美债与大宗商品 ETF
        ["SPY"] = "标普500 ETF", ["QQQ"] = "纳指100 ETF", ["DIA"] = "道琼斯 ETF", ["IWM"] = "罗素2000",
        ["SPLG"] = "标普500迷你", ["QQQM"] = "纳指100迷你", ["VOO"] = "先锋标普500", ["VTI"] = "先锋全美股",
        ["SHY"] = "1-3年美债", ["IEF"] = "7-10年美债", ["TLT"] = "20年+美债", ["TIP"] = "通胀保护债",
        ["LQD"] = "投资级企债", ["HYG"] = "高收益企债", ["AGG"] = "美国综合债", ["SGOV"] = "超短美债",
        ["GLD"] = "黄金 ETF", ["SLV"] = "白银 ETF", ["USO"] = "原油 ETF", ["DBC"] = "大宗商品", ["VNQ"] = "美国地产",
        ["EFA"] = "发达市场", ["EEM"] = "新兴市场", ["FXI"] = "中国大盘", ["KWEB"] = "中概互联",
        // 12 大行业板块与主题 ETF
        ["XLK"] = "科技板块", ["XLV"] = "医疗板块", ["XLF"] = "金融板块", ["XLE"] = "能源板块",
        ["XLI"] = "工业板块", ["XLP"] = "必选消费", ["XLY"] = "可选消费", ["XLU"] = "公用事业",
        ["XLB"] = "原材料", ["XLRE"] = "房地产", ["XLC"] = "通信服务", ["SMH"] = "半导体 ETF",
        ["SOXX"] = "费城半导体", ["IGV"] = "软件 ETF", ["IBB"] = "生物科技", ["XBI"] = "生科等权",
        ["KRE"] = "区域银行", ["XOP"] = "油气开采", ["GDX"] = "金矿 ETF", ["ARKK"] = "方舟创新", ["IBIT"] = "贝莱德比特币ETF",
        // 科技、半导体与 AI 龙头（含 SpaceX）
        ["NVDA"] = "英伟达", ["AAPL"] = "苹果", ["MSFT"] = "微软", ["AVGO"] = "博通", ["GOOGL"] = "谷歌", ["GOOG"] = "谷歌-C",
        ["AMZN"] = "亚马逊", ["META"] = "Meta", ["TSLA"] = "特斯拉", ["SPCX"] = "SpaceX",
        ["AMD"] = "超威半导体", ["MU"] = "美光科技", ["INTC"] = "英特尔", ["ORCL"] = "甲骨文", ["CRM"] = "赛富时",
        ["ADBE"] = "奥多比", ["CSCO"] = "思科", ["QCOM"] = "高通", ["TXN"] = "德州仪器", ["AMAT"] = "应用材料",
        ["KLAC"] = "科磊", ["LRCX"] = "泛林集团", ["NOW"] = "ServiceNow", ["IBM"] = "IBM", ["INTU"] = "财捷",
        ["PANW"] = "派拓网络", ["CRWD"] = "CrowdStrike", ["PLTR"] = "帕兰提尔", ["ANET"] = "Arista网络",
        ["SNPS"] = "新思科技", ["CDNS"] = "铿腾电子", ["MRVL"] = "迈威尔科技", ["TSM"] = "台积电", ["ASML"] = "阿斯麦",
        ["ARM"] = "Arm", ["APP"] = "AppLovin", ["DELL"] = "戴尔科技", ["SMCI"] = "超微电脑", ["ACN"] = "埃森哲",
        ["NFLX"] = "奈飞", ["TMUS"] = "T-Mobile", ["DIS"] = "迪士尼", ["UBER"] = "优步", ["ABNB"] = "爱彼迎",
        ["SHOP"] = "Shopify", ["SNOW"] = "Snowflake", ["NET"] = "Cloudflare", ["MSTR"] = "微策略", ["HOOD"] = "Robinhood",
        // 金融、医疗、消费、能源、工业核心蓝筹
        ["BRK-B"] = "伯克希尔", ["BRK.B"] = "伯克希尔", ["JPM"] = "摩根大通", ["V"] = "Visa", ["MA"] = "万事达",
        ["BAC"] = "美国银行", ["WFC"] = "富国银行", ["GS"] = "高盛", ["MS"] = "摩根士丹利", ["BLK"] = "贝莱德",
        ["SCHW"] = "嘉信理财", ["COIN"] = "Coinbase", ["PYPL"] = "PayPal", ["AXP"] = "美国运通", ["C"] = "花旗集团",
        ["LLY"] = "礼来", ["UNH"] = "联合健康", ["JNJ"] = "强生", ["ABBV"] = "艾伯维", ["MRK"] = "默沙东",
        ["NVO"] = "诺和诺德", ["PFE"] = "辉瑞", ["ISRG"] = "直觉外科", ["TMO"] = "赛默飞", ["ABT"] = "雅培",
        ["WMT"] = "沃尔玛", ["COST"] = "开市客", ["PG"] = "宝洁", ["KO"] = "可口可乐", ["PEP"] = "百事可乐",
        ["HD"] = "家得宝", ["MCD"] = "麦当劳", ["NKE"] = "耐克", ["SBUX"] = "星巴克", ["PM"] = "菲利普莫里斯",
        ["XOM"] = "埃克森美孚", ["CVX"] = "雪佛龙", ["GE"] = "通用电气航空", ["CAT"] = "卡特彼勒", ["BA"] = "波音",
        ["LMT"] = "洛克希德马丁", ["RTX"] = "雷神技术", ["DE"] = "迪尔股份", ["BABA"] = "阿里巴巴", ["PDD"] = "拼多多", ["JD"] = "京东",
        // 加密主流币种与永续合约
        ["BTCUSDT"] = "比特币", ["ETHUSDT"] = "以太坊", ["SOLUSDT"] = "Solana", ["BNBUSDT"] = "币安币",
        ["XRPUSDT"] = "瑞波币", ["DOGEUSDT"] = "狗狗币", ["AVAXUSDT"] = "雪崩", ["LINKUSDT"] = "Chainlink",
        ["ADAUSDT"] = "艾达币", ["SUIUSDT"] = "Sui", ["TONUSDT"] = "Toncoin", ["DOTUSDT"] = "波卡",
        ["UNIUSDT"] = "Uniswap", ["AAVEUSDT"] = "Aave", ["LTCUSDT"] = "莱特币", ["BCHUSDT"] = "比特现金",
        ["PEPEUSDT"] = "Pepe", ["SHIBUSDT"] = "柴犬币", ["WIFUSDT"] = "dogwifhat", ["OPUSDT"] = "Optimism",
        ["ARBUSDT"] = "Arbitrum", ["APTUSDT"] = "Aptos", ["NEARUSDT"] = "Near", ["HYPEUSDT"] = "Hyperliquid",
        ["TRXUSDT"] = "波场", ["XLMUSDT"] = "恒星币", ["ATOMUSDT"] = "Cosmos", ["INJUSDT"] = "Injective",
        ["PAXGUSDT"] = "黄金代币 PAXG", ["XAUTUSDT"] = "泰达黄金 XAUT",
    };

    /// <summary>供 OPRA 期权链等子模块复用的美股 / ETF 标的目录（自动剔除加密 USDT 交易对）。</summary>
    internal static IEnumerable<KeyValuePair<string, string>> GetTradfiSymbolCatalog()
        => SymbolNames.Where(kv => !kv.Key.EndsWith("USDT", StringComparison.OrdinalIgnoreCase));

    internal static string LookupTradfiName(string symbol)
        => (!string.IsNullOrWhiteSpace(symbol) && SymbolNames.TryGetValue(symbol.Trim().ToUpperInvariant(), out var n)) ? n : string.Empty;

    /// <summary>智能解析标的中文注释：支持全量美股/ETF/加密，且对加密美股衍生品（如 QQQUSDT / NVDAUSDT / SPCXUSDT）自动剥离后缀回查美股注释。</summary>
    private static string ResolveSymbolName(string symbol, bool isCrypto, string fallback = "")
    {
        if (string.IsNullOrWhiteSpace(symbol)) return fallback;
        string clean = symbol.Trim().ToUpperInvariant();
        if (SymbolNames.TryGetValue(clean, out var exact)) return exact;
        if (isCrypto)
        {
            foreach (var q in new[] { "USDT", "USDC", "FDUSD", "BUSD", "USD" })
            {
                if (clean.EndsWith(q, StringComparison.OrdinalIgnoreCase) && clean.Length > q.Length)
                {
                    string baseSym = clean[..^q.Length];
                    if (SymbolNames.TryGetValue(baseSym, out var usName))
                        return $"{usName} · 永续";
                    if (SymbolNames.TryGetValue(baseSym + "USDT", out var crName))
                        return crName;
                }
            }
            return string.IsNullOrEmpty(fallback) ? "永续" : fallback;
        }
        return fallback;
    }

    private readonly WorkstationHost _host;
    private MarketChannel Channel => _host.SymbolChannel(_market, _symbol);
    private readonly MarketChannelPicker _feedPicker;
    private bool _showL1 = true;
    private bool _depthAvailable;
    private bool _referenceOnly;
    private bool AccountRoute => Channel.AllowsOrders && (_market != "crypto" || _symbol.EndsWith("USDT", StringComparison.OrdinalIgnoreCase));
    private long _liveQuoteMs;
    private JsonElement _liveGate;
    private bool FreshLiveQuote => AccountRoute && MarketChannel.Fresh(_liveQuoteMs);
    private bool CanSubmit => AccountRoute && (_mode == "paper" || _mode == "live" && FreshLiveQuote
        && MarketChannel.Confirmed(_liveGate, "can_trade_live")
        && _liveGate.GetStr("market") == _market && MarketChannel.Confirmed(_liveGate, "manual_enabled"));
    private int _quoteEpoch;
    private readonly CryptoLiveStreamService _cryptoWs = new();
    private readonly DispatcherTimer _fastPollTimer = new() { Interval = TimeSpan.FromMilliseconds(1500) };

    private string _market = "tradfi";
    private string _symbol = "NVDA";
    internal string PublicSymbol => _symbol;
    private string _interval = "1h";
    private string _mode = "paper";
    private string _side = "BUY";
    private string _blotterTab = "pos";
    private bool _bookTabIsTicks;
    private int _previewVersion;
    private bool _submitting;
    private int _orderContextVersion;
    private int _pollVersion = -1;
    private bool _suppressWatchSelect;
    private string _watchPopulatedMarket = "";
    private int _snapSeq;
    private int _klineSeq;
    private JsonElement _lastSnapshot;
    private double _lastL1Ask, _lastL1Bid, _lastL1Mid;
    private LiveBookSnapshot? _pendingWsBook;
    private StreamBar? _pendingWsBar;
    private LiveTradeTick? _pendingTrade;
    private DateTime _lastKlineSyncUtc = DateTime.UtcNow;
    private sealed record StreamBar(string Symbol, string Interval, CandleBar Bar, long Ms);
    private bool _klineSyncInFlight;
    private int _wsUiFlushScheduled;
    private DateTime _lastTradePollUtc;
    private readonly List<Button> _quickAmtBtns = [];
    private double _lastAcctCash;
    private double _lastOrderRefPx;
    private string _lastSizingMode = "";
    private string _lastSizingBase = "";

    private readonly Button _btnTradfi;
    private readonly Button _btnCrypto;
    private readonly Border _mktBadge;
    private readonly TextBlock _mktBadgeTxt;
    private readonly TextBlock _txtSymTitle = new() { Text = "NVDA", FontSize = UiScale.Heading, FontWeight = FontWeight.Bold };
    private readonly TextBlock _txtSymName = new() { Text = "英伟达", FontSize = UiScale.Body, Classes = { "muted" }, Margin = new Thickness(UiScale.Gap, 0, 0, 0) };
    private readonly Button _btnStarWatch;
    private readonly TextBlock _txtLastPx = new() { Text = "--", FontSize = UiScale.Value, FontWeight = FontWeight.Bold, Classes = { "mono" }, Margin = new Thickness(UiScale.Section, 0, UiScale.Gap, 0) };
    private readonly TextBlock _txtChg = new() { Text = "--", FontSize = UiScale.Caption, FontWeight = FontWeight.Medium, Classes = { "mono" }, Margin = new Thickness(0, 0, 12, 0) };
    private readonly TextBlock _txtAcctSum = new() { Text = "模拟 · 现金 -- · 净值 --", FontSize = UiScale.Caption, Classes = { "muted" } };
    private readonly Dictionary<string, Button> _ivBtns = new(StringComparer.OrdinalIgnoreCase);

    private readonly TextBox _watchSearch;
    private readonly ListBox _lstWatch;
    private readonly TextBlock _txtOhlc = new() { FontSize = UiScale.Caption, Classes = { "muted", "mono" } };
    private readonly TextBlock _txtKlineSrc = new() { FontSize = UiScale.Micro, Classes = { "caption", "mono" } };
    private readonly KlineChartControl _klineChart = new();

    internal async Task<string?> MoveEvidenceAsync()
    {
        var bars = _klineChart.RecentBars;
        var key = (_symbol, _interval, _market);
        long period = KlineChartControl.IntervalToSeconds(_interval);
        if (bars.Length < 2 || period <= 0) return null;
        var moves = bars.Zip(bars.Skip(1)).Where(p => p.First.Close > 0 && p.Second.Close > 0 &&
            p.Second.Ts - p.First.Ts == period).ToArray();
        if (moves.Length == 0) return null;
        var (before, after) = moves.MaxBy(p => Math.Abs(p.Second.Close / p.First.Close - 1));
        var time = DateTimeOffset.FromUnixTimeSeconds(after.Ts);
        string result = $"{_symbol} · {_interval}  最近 {bars.Length} 根中连续收盘变动最大的一根，起始 {time:u}，" +
            $"{before.Close} → {after.Close}，{after.Close / before.Close - 1:P2}" +
            (before.Sampled || after.Sampled ? "（采样数据）" : $"，成交量 {after.Volume}");
        if (!_host.PublicStreamsEnabled) return result + "\n公开新闻未开启";
        try
        {
            var news = ChartFeed.ParseNews(await ChartFeed.NewsFrom(_symbol, !Channel.IsEquity, NewsOptions.NewsSource));
            var nearby = news.Where(n => Math.Abs((n.Published - time).TotalHours) <= 24)
                .OrderBy(n => Math.Abs((n.Published - time).TotalSeconds)).Take(4)
                .Select(n => $"{n.Published:u} · {n.Publisher} · {n.Title}");
            result += "\n" + string.Join("\n", nearby.DefaultIfEmpty("前后一天内未找到相关新闻"));
        }
        catch { result += "\n新闻暂不可用"; }
        return key == (_symbol, _interval, _market) ? result : null;
    }
    private readonly MultiChartMatrixControl _multiMatrix;
    private readonly OptionsChainPanel _optionsPanel;
    private readonly Button _btnSingleMode;
    private readonly Button _btnQuadMode;
    private readonly Button _btnOptMode;
    private readonly Button _btnAlertMgr;
    private readonly Border _centerSinglePane;
    private bool _quadMatrixMode;
    private bool _optionsMode;

    private readonly Button _btnTabBook;
    private readonly Button _btnTabTicks;
    private readonly Button _btnTabF10;
    private readonly Avalonia.Controls.Shapes.Ellipse _feedDot;
    private readonly TextBlock _txtSpread = new() { Text = "点差 —", FontSize = UiScale.Micro, Classes = { "muted" } };
    private readonly Grid _tapeArea = new() { RowDefinitions = new RowDefinitions("Auto,*") };
    private readonly SkiaMarketGrid _gridBook = new() { HeaderHeight = 22, FitRowHeight = 23, CellPadding = 6, AllowSort = false, EmptyText = "正在连接实时盘口…" };
    private readonly SkiaMarketGrid _gridTicks = new() { HeaderHeight = 24, FitRowHeight = 25, CellPadding = 7, AllowSort = false, IsVisible = false, EmptyText = "暂无成交记录" };
    private readonly ScrollViewer _panelUsL1;
    private readonly ScrollViewer _panelF10;
    private readonly TextBlock _f10Title = new() { Text = "NVDA · 英伟达", FontSize = UiScale.Label, FontWeight = FontWeight.SemiBold };
    private readonly TextBlock _f10Sector = new() { Text = "美股核心标的 · 纳斯达克 / 纽交所", FontSize = UiScale.Caption, Classes = { "muted" } };
    private readonly TextBlock _f10Range = new() { Text = "—", FontSize = UiScale.Caption, Classes = { "mono" }, TextWrapping = TextWrapping.Wrap };
    private readonly TextBlock _f10Summary = new() { Text = "支持右键自选置顶、自定义排序与一键直达研究台因子分析。", FontSize = UiScale.Caption, Classes = { "muted" }, TextWrapping = TextWrapping.Wrap };
    private readonly Button _f10PinBtn = new() { Content = "固定到自选顶部", Classes = { "primary" }, Padding = new Thickness(10, 4), FontSize = UiScale.Caption };
    private string _bookTabMode = "book"; // book | ticks | f10
    private readonly Dictionary<string, (double Px, double? ChgPct)> _watchQuotes = new(StringComparer.OrdinalIgnoreCase);
    private readonly Dictionary<string, StackPanel> _watchQuoteBoxes = new(StringComparer.OrdinalIgnoreCase);
    private DateTime _lastWatchQuotePollUtc = DateTime.MinValue;
    private bool _watchQuotePollInFlight;

    // US L1 NBBO fields
    private readonly TextBlock _l1Exch = new() { Text = "美股 · 最优报价", FontSize = UiScale.Caption, Classes = { "muted" }, VerticalAlignment = VerticalAlignment.Center, TextTrimming = TextTrimming.CharacterEllipsis };
    private readonly TextBlock _l1Sess = new() { Text = "待更新", FontSize = UiScale.Micro, FontWeight = FontWeight.Medium };
    private readonly Border _l1SessBadge;
    private readonly TextBlock _l1AskPx = new() { Text = "--", FontSize = UiScale.Label, FontWeight = FontWeight.Bold, Classes = { "mono" }, [!TextBlock.ForegroundProperty] = UiFactory.DynRes("LossBrush") };
    private readonly TextBlock _l1AskSz = new() { Text = "-- 股", FontSize = UiScale.Micro, Classes = { "muted", "mono" } };
    private readonly TextBlock _l1BidPx = new() { Text = "--", FontSize = UiScale.Label, FontWeight = FontWeight.Bold, Classes = { "mono" }, [!TextBlock.ForegroundProperty] = UiFactory.DynRes("GainBrush") };
    private readonly TextBlock _l1BidSz = new() { Text = "-- 股", FontSize = UiScale.Micro, Classes = { "muted", "mono" } };
    private readonly BookBalance _l1Balance = new();
    private readonly Border _pricePulse = new() { CornerRadius = UiScale.Small, Opacity = 0, IsHitTestVisible = false };
    private readonly TextBlock _l1LastPx = new() { Text = "—", FontSize = UiScale.Value, FontWeight = FontWeight.SemiBold, Classes = { "mono" } };
    private readonly TextBlock _l1Open = new() { Text = "--", FontSize = UiScale.Caption, Classes = { "mono" }, HorizontalAlignment = HorizontalAlignment.Right };
    private readonly TextBlock _l1High = new() { Text = "--", FontSize = UiScale.Caption, Classes = { "mono" }, HorizontalAlignment = HorizontalAlignment.Right };
    private readonly TextBlock _l1Low = new() { Text = "--", FontSize = UiScale.Caption, Classes = { "mono" }, HorizontalAlignment = HorizontalAlignment.Right };
    private readonly TextBlock _l1Vol = new() { Text = "--", FontSize = UiScale.Caption, Classes = { "mono" }, HorizontalAlignment = HorizontalAlignment.Right };
    private readonly TextBlock _l1Time = new() { Text = "报价时间 --", FontSize = UiScale.Micro, Classes = { "caption", "mono" } };

    // Order panel
    private readonly Border _orderPanel;
    private readonly Button _btnPaper;
    private readonly Button _latency = new() { Padding = UiScale.SegmentPadding };
    private readonly Avalonia.Controls.Shapes.Ellipse _latDot = new() { Width = 6, Height = 6, VerticalAlignment = VerticalAlignment.Center };
    private readonly TextBlock _latText = new() { FontSize = UiScale.Caption, FontWeight = FontWeight.SemiBold, Classes = { "mono" }, VerticalAlignment = VerticalAlignment.Center };
    private bool _latBusy;
    private DateTime _retryLatency;

    private async Task ReadLatency()
    {
        var channel = Channel;
        if (_latBusy || !_host.PublicStreamsEnabled || DateTime.UtcNow < _retryLatency ||
            channel.IsEquity && channel.Venue != "schwab") return;
        _latBusy = true;
        try
        {
            var ms = await HomeView.MeasureVenueAsync(channel.Venue == "binance" && channel.Product != "spot"
                ? "binance_futures" : channel.Venue);
            if (!_host.PublicStreamsEnabled || channel != Channel) return;
            if (ms <= 0) _retryLatency = DateTime.UtcNow.AddSeconds(5);
            HomeView.DisplayLatency(_latDot, _latText, ms, !channel.IsEquity);
        }
        finally { _latBusy = false; }
    }
    private readonly Button _liveInfo = new() { Content = "实盘条件", FontSize = UiScale.Caption };
    private readonly Button _btnLive;
    private readonly Button _manualAccess = new() { Classes = { "ghost" }, FontSize = UiScale.Caption, Padding = UiScale.CompactPadding };
    private readonly TextBlock _txtLiveGate = new() { Text = "模拟撮合", FontSize = UiScale.Micro, Classes = { "caption" }, VerticalAlignment = VerticalAlignment.Center };
    private readonly Button _btnBuy;
    private readonly Button _btnSell;
    private readonly Button _marketOrder = new() { Content = "市价单", Classes = { "seg-active" } };
    private readonly Button _limitOrder = new() { Content = "限价单", Classes = { "seg" } };
    private Control _limitRow = null!;
    private bool _limitSelected;
    private readonly ComboBox _cmbSizeMode;
    private readonly TextBox _txtLimitPx;
    private readonly TextBox _txtUsd;
    private readonly Button _btnSubmitOrder;
    private readonly TextBlock _txtOrderMsg = new() { FontSize = UiScale.Caption, LineHeight = 16, Classes = { "muted" }, TextWrapping = TextWrapping.Wrap, IsVisible = false };

    // Blotter
    private readonly Button _btnBPos;
    private readonly Button _btnBOrd;
    private readonly Button _btnBFill;
    private readonly StackPanel _paperActions = new() { Orientation = Orientation.Horizontal, Spacing = UiScale.Unit };
    private readonly SkiaMarketGrid _gridBlotter = new() { FitRowHeight = 26, EmptyText = "暂无记录" };

    private sealed record BookRow(string Side, string Price, string Size, double RawPx, double DepthPct, int Dir);
    private sealed record BlotterRow(string C1, string C2, string C3, string C4, string C5, string? OrderId = null);

    public TradeView(WorkstationHost host)
    {
        _host = host;
        _feedPicker = new MarketChannelPicker(host, _market) { Margin = new Thickness(0, 0, 8, 0) };
        _showL1 = Channel.IsEquity && !Channel.Explicit;

        // 标的、最新价和渠道同处报价行。周期、图表与指标使用单独的工具行。
        static Border Divider() => new()
        {
            Width = 1, Height = UiScale.Heading, Margin = new Thickness(UiScale.Gap, 0),
            VerticalAlignment = VerticalAlignment.Center, [!Border.BackgroundProperty] = UiFactory.DynRes("BorderStrongBrush"),
        };
        var mktSp = new StackPanel { Orientation = Orientation.Horizontal, VerticalAlignment = VerticalAlignment.Center };
        _btnTradfi = new Button { Content = "美股", Classes = { "seg-active" } };
        _btnCrypto = new Button { Content = "加密", Classes = { "seg" } };
        _btnTradfi.Click += (_, _) => SelectMarketAndSymbol("tradfi", "NVDA");
        _btnCrypto.Click += (_, _) => SelectMarketAndSymbol("crypto", "BTCUSDT");
        mktSp.Children.Add(_btnTradfi); mktSp.Children.Add(_btnCrypto);

        _mktBadge = UiFactory.Badge("美股 · USD", out _mktBadgeTxt);
        _mktBadge.Margin = new Thickness(0, 0, 8, 0);

        var leftTop = new WrapPanel { Orientation = Orientation.Horizontal, VerticalAlignment = VerticalAlignment.Center };
        _txtSymTitle.VerticalAlignment = VerticalAlignment.Center;
        _txtSymName.VerticalAlignment = VerticalAlignment.Center;
        _txtLastPx.VerticalAlignment = VerticalAlignment.Center;
        _txtChg.VerticalAlignment = VerticalAlignment.Center;
        _txtAcctSum.VerticalAlignment = VerticalAlignment.Center;
        _btnStarWatch = new Button
        {
            Content = "★ 已在自选",
            Classes = { "ghost" },
            Padding = UiScale.SegmentPadding,
            FontSize = UiScale.Caption,
            Margin = new Thickness(8, 0, 0, 0),
            VerticalAlignment = VerticalAlignment.Center,
        };
        _btnStarWatch.Click += (_, _) =>
        {
            if (WatchlistService.Contains(_market, _symbol))
            {
                if (WatchlistService.Remove(_market, _symbol))
                    _host.Toast($"已将 {_symbol} 移出自选栏", "info");
                else
                    _host.Toast("至少保留 1 个自选标的", "warn");
            }
            else
            {
                string added = WatchlistService.AddOrPin(_market, _symbol, pin: false);
                if (!string.IsNullOrEmpty(added))
                    _host.Toast($"已将 {added} 加入自选栏", "ok");
            }
            SyncStarWatchButton();
        };

        leftTop.Children.Add(_txtSymTitle);
        leftTop.Children.Add(_txtSymName);
        leftTop.Children.Add(_txtLastPx);
        leftTop.Children.Add(_txtChg);
        leftTop.Children.Add(_mktBadge);
        leftTop.Children.Add(_btnStarWatch);
        leftTop.Children.Add(Divider());
        leftTop.Children.Add(mktSp);
        leftTop.Children.Add(_feedPicker);
        _latency.Classes.Add("ghost");
        _latency.Content = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Gap, Children = { _latDot, _latText } };
        HomeView.WatchLatency(_latency, () => _host.PublicStreamsEnabled, ReadLatency);
        _latency.Click += async (_, _) => await ReadLatency();
        leftTop.Children.Add(_latency);

        var segSp = new StackPanel { Orientation = Orientation.Horizontal };
        foreach (var iv in new[] { "1m", "15m", "1h", "4h", "1d" })
        {
            var b = new Button { Content = iv, Classes = { iv == _interval ? "seg-active" : "seg" }, Tag = "keep_locale" };
            string capIv = iv;
            b.Click += (_, _) => SwitchInterval(capIv);
            _ivBtns[iv] = b;
            segSp.Children.Add(b);
        }

        var rightTop = new WrapPanel { ItemSpacing = UiScale.Unit, LineSpacing = UiScale.Unit, VerticalAlignment = VerticalAlignment.Center };

        _btnSingleMode = new Button { Content = "单图", Classes = { "flat-tab-active" }, Padding = UiScale.SegmentPadding, FontSize = UiScale.Caption };
        _btnQuadMode = new Button { Content = "四屏同列", Classes = { "flat-tab" }, Padding = UiScale.SegmentPadding, FontSize = UiScale.Caption };
        _btnOptMode = new Button { Content = "期权链", Classes = { "flat-tab" }, Padding = UiScale.SegmentPadding, FontSize = UiScale.Caption };
        _btnSingleMode.Click += (_, _) => SetCenterMode("single");
        _btnQuadMode.Click += (_, _) => SetCenterMode("quad");
        _btnOptMode.Click += (_, _) => SetCenterMode("options");
        var vSp = new StackPanel { Orientation = Orientation.Horizontal };
        vSp.Children.Add(_btnSingleMode); vSp.Children.Add(_btnQuadMode); vSp.Children.Add(_btnOptMode);

        _btnAlertMgr = new Button { Content = LocaleService.T("警报", "Alerts"), Classes = { "ghost" }, Padding = new Thickness(9, 4), FontSize = UiScale.Caption };
        _btnAlertMgr.Click += (_, _) => ShowPriceAlertFlyout(_btnAlertMgr, _symbol);

        rightTop.Children.Add(vSp);
        rightTop.Children.Add(Divider());
        rightTop.Children.Add(segSp);
        rightTop.Children.Add(Divider());
        BuildChartTools(rightTop);
        rightTop.Children.Add(Divider());
        rightTop.Children.Add(_btnAlertMgr);
        var btnReset = new Button { Content = "重置", Classes = { "ghost" }, Padding = new Thickness(10, 4), Margin = new Thickness(2, 0, 0, 0) };
        btnReset.Click += (_, _) => _klineChart.ResetViewport();
        rightTop.Children.Add(btnReset);

        var quoteRow = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), MinHeight = UiScale.Field,
            ColumnSpacing = UiScale.Inset, Margin = UiScale.SegmentPadding };
        Grid.SetColumn(_txtAcctSum, 1);
        quoteRow.Children.Add(leftTop);
        quoteRow.Children.Add(_txtAcctSum);
        var topGrid = new Grid { RowDefinitions = new RowDefinitions("Auto,Auto") };
        var tools = new Border { Child = rightTop, BorderThickness = new Thickness(0, 1, 0, 0),
            [!Border.BorderBrushProperty] = UiFactory.DynRes("BorderGroupBrush"),
            Padding = UiScale.SegmentPadding, MinHeight = UiScale.Tab };
        Grid.SetRow(tools, 1);
        topGrid.Children.Add(quoteRow);
        topGrid.Children.Add(tools);
        var topBar = UiFactory.CommandBar(topGrid);
        topBar.Padding = default;

        // ─── 2. 三列主体：左自选 + 中 K 线 + 右盘口下单 ─────────────
        // 左栏自定义自选（支持添加 / 右键置顶 / 自由排序 / 移出 / 持久化）
        _watchSearch = UiFactory.MakeSearch("代码或名称", height: UiScale.DenseRow);
        _watchSearch.TextChanged += (_, _) => FilterWatchList();
        void AddSearchSymbol(bool pin = false)
        {
            string rawInput = (_watchSearch.Text ?? "").Trim();
            if (string.IsNullOrWhiteSpace(rawInput))
            {
                _ = PromptAddWatchSymbolAsync();
                return;
            }
            AddSymbolToWatch(rawInput, pin);
        }
        _watchSearch.KeyDown += (_, e) => { if (e.Key == Key.Enter) AddSearchSymbol(false); };
        var btnAddWatch = new Button
        {
            Content = "+",
            Classes = { "ghost" },
            Width = UiScale.DenseRow,
            Height = UiScale.DenseRow,
            Padding = new Thickness(0),
            FontSize = UiScale.Heading,
            FontWeight = FontWeight.Bold,
        };
        ToolTip.SetTip(btnAddWatch, "添加标的到自选栏（输入代码后点 + 或直接点 + 弹窗添加）");
        btnAddWatch.Click += (_, _) => AddSearchSymbol(false);
        var watchSearchGrid = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*,Auto"), ColumnSpacing = UiScale.Unit };
        var watchTitle = new TextBlock { Text = "自选", FontWeight = FontWeight.SemiBold, VerticalAlignment = VerticalAlignment.Center,
            Margin = new Thickness(0, 0, UiScale.Unit, 0) };
        Grid.SetColumn(_watchSearch, 1);
        Grid.SetColumn(btnAddWatch, 2);
        watchSearchGrid.Children.Add(watchTitle);
        watchSearchGrid.Children.Add(_watchSearch);
        watchSearchGrid.Children.Add(btnAddWatch);
        watchSearchGrid.SizeChanged += (_, e) => watchTitle.IsVisible = e.NewSize.Width >= 204;

        _lstWatch = new ListBox { Background = Brushes.Transparent, BorderThickness = new Thickness(0) };
        _lstWatch.SizeChanged += (_, _) => FitWatchRows();
        _lstWatch.SelectionChanged += (_, _) =>
        {
            if (_suppressWatchSelect) return;
            if (_lstWatch.SelectedItem is ListBoxItem li && li.Tag is string sym && !string.Equals(sym, _symbol, StringComparison.OrdinalIgnoreCase))
            {
                string mkt = _market;
                Dispatcher.UIThread.Post(() => SelectMarketAndSymbol(mkt, sym));
            }
        };
        WatchlistService.WatchlistChanged += OnWatchlistChanged;
        _host.PrivacyMaskChanged += OnPrivacyMaskChanged;
        var watchDock = new DockPanel();
        var watchHdr = new Border { Padding = new Thickness(UiScale.Gap), BorderThickness = new Thickness(0, 0, 0, 1), Child = watchSearchGrid };
        watchHdr.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderGroupBrush"));
        DockPanel.SetDock(watchHdr, Dock.Top);
        watchDock.Children.Add(watchHdr);
        watchDock.Children.Add(_lstWatch);
        var leftPane = _watchPane = new Border { Classes = { "bento-pane" }, Child = watchDock };

        // 中栏 K 线（真亚克力毛玻璃透明画布 + 圆角玻璃卡片 · OHLC 行垂直居中防贴顶）
        _txtOhlc.VerticalAlignment = VerticalAlignment.Center;
        _txtKlineSrc.VerticalAlignment = VerticalAlignment.Center;
        _txtOhlc.TextWrapping = TextWrapping.Wrap;
        _txtKlineSrc.TextWrapping = TextWrapping.Wrap;
        _txtKlineSrc.MaxWidth = 170;
        _txtKlineSrc.TextAlignment = TextAlignment.Right;
        var ohlcGrid = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), ColumnSpacing = UiScale.Gap, VerticalAlignment = VerticalAlignment.Center };
        Grid.SetColumn(_txtOhlc, 0); Grid.SetColumn(_txtKlineSrc, 1);
        ohlcGrid.Children.Add(_txtOhlc); ohlcGrid.Children.Add(_txtKlineSrc);
        var ohlcBar = new Border { Classes = { "pane-header" }, Height = double.NaN, MinHeight = UiScale.Control, Padding = new Thickness(10, 4), Child = ohlcGrid };
        var centerDock = new DockPanel();
        DockPanel.SetDock(ohlcBar, Dock.Top);
        centerDock.Children.Add(ohlcBar);
        DockPanel.SetDock(_minuteLabel, Dock.Top);
        _minutePane.Children.Add(_minuteLabel);
        _minutePane.Children.Add(_minuteChart);
        DockPanel.SetDock(_minutePane, Dock.Left);
        centerDock.Children.Add(_minutePane);
        centerDock.SizeChanged += (_, e) =>
        {
            _minutePane.Width = e.NewSize.Width / 2;
            UpdateMinuteVisibility();
        };
        centerDock.Children.Add(_klineChart);
        _centerSinglePane = new Border { Classes = { "bento-pane" }, Child = centerDock };
        _multiMatrix = new MultiChartMatrixControl(_host, (mkt, sym) =>
        {
            SetCenterMode("single");
            SelectMarketAndSymbol(mkt, sym);
        }) { IsVisible = false };
        _optionsPanel = new OptionsChainPanel(_host) { IsVisible = false };
        _optionsPanel.SymbolChosen += symbol =>
        {
            if (_optionsMode && _market == "tradfi" && symbol != _symbol)
                SelectMarketAndSymbol("tradfi", symbol);
        };
        var centerPane = _chartPane = new Grid();
        centerPane.Children.Add(_centerSinglePane);
        ToolTip.SetTip(_txtOhlc, LocaleService.Tr("滚轮缩放 · 左键拖拽平移 · 十字光标实时查看 OHLCV"));
        _klineChart.HoverOhlcChanged += txt => _txtOhlc.Text = txt;

        // 右栏盘口 + 下单
        _gridBook.SetColumns(
            new("方向", 44, kind: GridColKind.Badge, align: GridColAlign.Center),
            new("价格", 0, 1, GridColKind.OrderPrice),
            new("数量", 86, kind: GridColKind.Numeric));
        _gridBook.RowDoubleClicked += obj =>
        {
            if (obj is BookRow r) FillLimitPrice(r.RawPx);
        };

        _gridTicks.SetColumns(
            new("时间", 68),
            new("方向", 64, kind: GridColKind.Badge, align: GridColAlign.Center),
            new("价格", 0, 1, GridColKind.OrderPrice),
            new("数量", 0, 1, GridColKind.Numeric));

        _btnTabBook = new Button { Content = "L1 报价", Classes = { "flat-tab-active" }, Padding = new Thickness(6, 6), FontSize = UiScale.Caption };
        _btnTabTicks = new Button { Content = "成交", Classes = { "flat-tab" }, Padding = new Thickness(6, 6), FontSize = UiScale.Caption };
        _btnTabF10 = new Button { Content = "F10", Classes = { "flat-tab" }, Padding = new Thickness(6, 6), FontSize = UiScale.Caption };
        _btnTabBook.Click += (_, _) => SetBookTabMode("book");
        _btnTabTicks.Click += (_, _) => SetBookTabMode("ticks");
        _btnTabF10.Click += (_, _) => SetBookTabMode("f10");
        _feedDot = new Avalonia.Controls.Shapes.Ellipse { Width = 6, Height = 6, Fill = UiFactory.ResBrush("WarnBrush"), VerticalAlignment = VerticalAlignment.Center };

        var bookHdr = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*,Auto"), Margin = UiScale.SegmentPadding };
        var bTabs = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Unit, VerticalAlignment = VerticalAlignment.Center };
        bTabs.Children.Add(_btnTabBook); bTabs.Children.Add(_btnTabTicks); bTabs.Children.Add(_btnTabF10);
        var bStatus = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Unit, VerticalAlignment = VerticalAlignment.Center, Margin = new Thickness(6, 0, 0, 0) };
        bStatus.Children.Add(_feedDot); bStatus.Children.Add(_txtSpread);
        Grid.SetColumn(bTabs, 0); Grid.SetColumn(bStatus, 2);
        bookHdr.Children.Add(bTabs); bookHdr.Children.Add(bStatus);

        _l1SessBadge = new Border { CornerRadius = UiScale.Small, Padding = new Thickness(7, 2), Child = _l1Sess };
        _panelUsL1 = BuildUsL1Card();
        _panelF10 = BuildF10Panel();

        // 报价优先占用自身所需高度，余量足够才展示成交列表。切到成交页时沿用同一张表。
        var bookBody = _bookBody = new Grid { RowDefinitions = new RowDefinitions("Auto,*,Auto") };
        Grid.SetRow(_visibleBalance, 2);
        bookBody.Children.Add(_visibleBalance);
        bookBody.SizeChanged += (_, e) => { _panelUsL1.MaxHeight = e.NewSize.Height; SyncVisibleBalance(); };
        Grid.SetRow(_gridBook, 1);
        Grid.SetRow(_panelF10, 1);
        Grid.SetRow(_tapeArea, 1);
        BuildSourceFacts();
        Grid.SetRow(_gridTicks, 1);
        _tapeArea.Children.Add(_gridTicks);
        _tapeArea.SizeChanged += (_, _) => SyncTapeVisibility();
        bookBody.Children.Add(_panelUsL1);
        bookBody.Children.Add(_gridBook);
        bookBody.Children.Add(_panelF10);
        bookBody.Children.Add(_tapeArea);
        var bookHost = new Grid { RowDefinitions = new RowDefinitions("Auto,*") };
        bookHost.Children.Add(bookHdr);
        Grid.SetRow(bookBody, 1);
        bookHost.Children.Add(bookBody);

        // 下单台（机构级 EMS 紧凑专业布局）
        (_orderPanel, _btnPaper, _btnLive, _btnBuy, _btnSell, _cmbSizeMode, _txtLimitPx, _txtUsd, _btnSubmitOrder) = BuildOrderPanel();

        // 右列贯穿全高。短窗优先保证报价区，订单的中间字段独立滚动。
        var rightGrid = new Grid { RowDefinitions = new RowDefinitions("*,Auto"), RowSpacing = UiScale.Gap };
        void ReserveQuoteSpace()
        {
            rightGrid.RowSpacing = rightGrid.Bounds.Height < UiScale.Compact ? UiScale.Unit : UiScale.Gap;
            double required = bookHdr.DesiredSize.Height + Math.Max(160, _panelUsL1.Extent.Height) + UiScale.Fine;
            _orderPanel.MaxHeight = Math.Max(164, rightGrid.Bounds.Height - required - rightGrid.RowSpacing);
        }
        rightGrid.SizeChanged += (_, _) => ReserveQuoteSpace();
        bookHdr.SizeChanged += (_, _) => ReserveQuoteSpace();
        _panelUsL1.ScrollChanged += (_, _) => ReserveQuoteSpace();
        Grid.SetRow(_orderPanel, 1);
        rightGrid.Children.Add(new Border { Classes = { "bento-pane" }, Child = bookHost });
        rightGrid.Children.Add(_orderPanel);

        var workspace = new Grid
        {
            Margin = new Thickness(0, UiScale.Unit, 0, 0),
            RowDefinitions = { UiFactory.RowStar(1, 180), UiFactory.RowFixed(8), new RowDefinition(155, GridUnitType.Pixel) { MinHeight = 98, MaxHeight = 360 } },
            ColumnDefinitions =
            {
                new ColumnDefinition(236, GridUnitType.Pixel) { MinWidth = 182, MaxWidth = 340 },
                UiFactory.ColFixed(8),
                UiFactory.ColStar(1, 250),
                UiFactory.ColFixed(8),
                new ColumnDefinition(324, GridUnitType.Pixel) { MinWidth = 300, MaxWidth = 440 },
            },
        };
        var spL = _watchSplit = UiFactory.BentoSplitCol(8);
        var spR = UiFactory.BentoSplitCol(8);
        Grid.SetColumn(spL, 1);
        Grid.SetColumn(centerPane, 2);
        Grid.SetColumn(spR, 3);
        Grid.SetColumn(rightGrid, 4);
        Grid.SetRowSpan(spR, 3);
        Grid.SetRowSpan(rightGrid, 3);
        workspace.Children.Add(leftPane);
        workspace.Children.Add(spL);
        workspace.Children.Add(centerPane);
        workspace.Children.Add(spR);
        workspace.Children.Add(rightGrid);

        // ─── 3. 底部 Blotter 持仓/挂单/成交 ──────────────────────────
        _gridBlotter.SetColumns(
            new("代码", 0, 1, GridColKind.Symbol),
            new("持仓数量", 0, 1, GridColKind.Numeric),
            new("开仓均价", 0, 1, GridColKind.Numeric),
            new("当前市值", 0, 1, GridColKind.Numeric),
            new("未实现盈亏", 0, 1, GridColKind.Pnl));

        _btnBPos = new Button { Content = "持仓", Classes = { "flat-tab-active" }, Padding = new Thickness(10, 3), FontSize = UiScale.Caption };
        _btnBOrd = new Button { Content = "活动挂单", Classes = { "flat-tab" }, Padding = new Thickness(10, 3), FontSize = UiScale.Caption };
        _btnBFill = new Button { Content = "成交历史", Classes = { "flat-tab" }, Padding = new Thickness(10, 3), FontSize = UiScale.Caption };
        _btnBPos.Click += (_, _) => SetBlotterTab("pos");
        _btnBOrd.Click += (_, _) => SetBlotterTab("ord");
        _btnBFill.Click += (_, _) => SetBlotterTab("fill");

        var btnCancel = new Button { Content = "撤销选中挂单", Classes = { "ghost" }, Padding = new Thickness(9, 3), FontSize = UiScale.Caption };
        btnCancel.Click += async (_, _) => await CancelSelectedOrderAsync();
        var btnFlatten = new Button { Content = "平掉当前标的", Classes = { "danger" }, Padding = new Thickness(9, 3), FontSize = UiScale.Caption };
        btnFlatten.Click += async (_, _) => await FlattenCurrentAsync();
        var resetPaper = new Button { Content = "重置模拟盘", Classes = { "ghost" }, Padding = new Thickness(9, 3), FontSize = UiScale.Caption };
        resetPaper.Click += async (_, _) => await ResetPaperAsync();

        var blHdr = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*,Auto"), RowDefinitions = new RowDefinitions("Auto,Auto"), RowSpacing = UiScale.Fine };
        var blL = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Unit };
        Avalonia.Automation.AutomationProperties.SetName(_positionSource, LocaleService.Tr("持仓来源"));
        _positionSource.SelectionChanged += (_, _) => PositionSourceChanged();
        blL.Children.Add(_positionSource);
        blL.Children.Add(_btnBPos); blL.Children.Add(_btnBOrd); blL.Children.Add(_btnBFill);
        _paperActions.Children.Add(btnCancel); _paperActions.Children.Add(btnFlatten); _paperActions.Children.Add(resetPaper);
        blHdr.Children.Add(blL); blHdr.Children.Add(_paperActions);
        _paperActions.HorizontalAlignment = HorizontalAlignment.Right;
        Grid.SetColumn(_paperActions, 2);
        void FitBlotterHeader(object? sender, SizeChangedEventArgs args)
        {
            bool narrow = blHdr.Bounds.Width < blL.DesiredSize.Width + _paperActions.DesiredSize.Width + UiScale.Gap;
            Grid.SetRow(_paperActions, narrow ? 1 : 0);
            Grid.SetColumn(_paperActions, narrow ? 0 : 2);
            Grid.SetColumnSpan(_paperActions, narrow ? 3 : 1);
        }
        blHdr.SizeChanged += FitBlotterHeader;
        blL.SizeChanged += FitBlotterHeader;
        _paperActions.SizeChanged += FitBlotterHeader;

        var blBar = new Border { BorderThickness = new Thickness(0, 0, 0, 1), Padding = new Thickness(10, 5), Child = blHdr };
        blBar.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderGroupBrush"));
        var blDock = new DockPanel();
        DockPanel.SetDock(blBar, Dock.Top);
        blDock.Children.Add(blBar);
        blDock.Children.Add(_gridBlotter);
        var blotterPane = _positionsPane = new Border { Classes = { "bento-pane" }, Child = blDock };

        var hSplit = _bottomSplit = UiFactory.BentoSplitRow(8);
        Grid.SetRow(hSplit, 1);
        Grid.SetRow(blotterPane, 2);
        Grid.SetColumnSpan(hSplit, 3);
        Grid.SetColumnSpan(blotterPane, 3);
        workspace.Children.Add(hSplit);
        workspace.Children.Add(blotterPane);
        _profilePane = new Border { Classes = { "bento-pane" }, Child = _profile, IsVisible = false };
        workspace.Children.Add(_profilePane);
        // 宽图把周期与指标贴在图表上方，窄图借用整窗宽度避免遮挡报价。
        void PlaceTools()
        {
            AlignWatchColumn();
            bool inline = _chartPane.Bounds.Width >= UiScale.Expanded && _centerSinglePane.IsVisible;
            if (inline == (tools.Parent == centerDock)) return;
            ((Panel)tools.Parent!).Children.Remove(tools);
            if (inline)
            {
                DockPanel.SetDock(tools, Dock.Top);
                centerDock.Children.Insert(0, tools);
            }
            else topGrid.Children.Add(tools);
        }
        _chartPane.SizeChanged += (_, _) => PlaceTools();
        _centerSinglePane.PropertyChanged += (_, e) => { if (e.Property == IsVisibleProperty) PlaceTools(); };

        this.Bind(BackgroundProperty, UiFactory.DynRes("SurfacePageBrush"));
        var root = new Grid { RowDefinitions = new RowDefinitions("Auto,*"), RowSpacing = UiScale.Unit };
        Grid.SetRow(topBar, 0); Grid.SetRow(workspace, 1);
        root.Children.Add(topBar); root.Children.Add(workspace);
        Content = root;

        // WS & Fast Poll wiring
        _cryptoWs.BookReceived += snap => { _pendingWsBook = snap; ScheduleWsFlush(); };
        _cryptoWs.TradeReceived += trade =>
        {
            if (trade.TimeMs > QuoteDisplay.LatestDisplayMs || _pendingTrade?.TimeMs > trade.TimeMs) return;
            _pendingTrade = trade;
            ScheduleWsFlush();
        };
        _cryptoWs.KlineReceived += (symbol, interval, bar, ms) => { _pendingWsBar = new(symbol, interval, bar, ms); ScheduleWsFlush(); };
        _cryptoWs.ConnectionStateChanged += connected => Dispatcher.UIThread.Post(() =>
        {
            if (_market != "crypto" || connected != _cryptoWs.IsConnected) return;
            _feedDot.Fill = UiFactory.ResBrush(connected ? "GainBrush" : "WarnBrush");
            if (!connected && _depthAvailable)
            {
                _txtSpread.Text = "推送中断，正在重连";
                _lastTradePollUtc = default;
                _ = FastPollBookAsync();
            }
        });

        _fastPollTimer.Tick += async (_, _) => await FastPollBookAsync();
        _host.ChannelChanged += OnChannelChanged;
        _host.AccountChanged += ResetOrderContext;
        AttachedToVisualTree += (_, _) =>
        {
            if (Seconds && Channel.IsEquity && _host.PublicStreamsEnabled && !_host.PrivacyMasked)
            {
                LoadMinuteReference();
                UpdateMinuteVisibility();
            }
            RestartLiveFeeds();
            _fastPollTimer.Start();
            if (_host.PublicStreamsEnabled) _ = FastPollBookAsync();
            if (_host.PublicStreamsEnabled && !_klineChart.HasCandles) _ = LoadKlinesOnlyAsync(_interval, 800);
            _ = RefreshAsync(true);
        };
        DetachedFromVisualTree += (_, _) =>
        {
            _orderContextVersion++;
            _snapSeq++;
            ClearPositionSource();
            _paperAccount = default;
            RenderBlotter();
            RenderAccount();
            _cryptoWs.Stop();
            _pendingWsBook = null;
            _pendingTrade = null;
            _pendingWsBar = null;
            _fastPollTimer.Stop();
            _klineSeq++;
        };

        KeyDown += async (_, e) =>
        {
            if (e.KeyModifiers.HasFlag(KeyModifiers.Control) && e.Key == Key.Enter)
            {
                e.Handled = true;
                await SubmitOrderAsync();
            }
            else if (e.KeyModifiers.HasFlag(KeyModifiers.Shift) && e.Key == Key.Escape)
            {
                e.Handled = true;
                await CancelSelectedOrderAsync();
            }
        };

        RefreshWatchItems();
        ApplyMarketVisuals();
        ApplyModeVisuals();
        SyncBookPaneVisibility();
    }

    private ScrollViewer BuildUsL1Card()
    {
        var content = new StackPanel { Spacing = UiScale.Gap, Margin = new Thickness(11, 3, 11, 10) };
        SizeChanged += (_, e) => content.Spacing = e.NewSize.Height <= UiScale.Compact ? UiScale.Fine : UiScale.Gap;
        var header = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), ColumnSpacing = UiScale.Unit };
        Grid.SetColumn(_l1SessBadge, 1);
        header.Children.Add(_l1Exch);
        header.Children.Add(_l1SessBadge);
        content.Children.Add(header);

        var latest = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), Cursor = new Cursor(StandardCursorType.Hand) };
        latest.Children.Add(_pricePulse);
        latest.Children.Add(_l1LastPx);
        _l1Time.VerticalAlignment = VerticalAlignment.Center;
        Grid.SetColumn(_l1Time, 1);
        latest.Children.Add(_l1Time);
        latest.PointerPressed += (_, _) => FillLimitPrice(_lastPrint.Px);
        ToolTip.SetTip(latest, "将最新价填入限价栏");
        content.Children.Add(latest);

        var quotes = new Grid { ColumnDefinitions = new ColumnDefinitions("*,*"), ColumnSpacing = UiScale.Gap };
        var bid = MakeMiniBox("买一", _l1BidPx, _l1BidSz, "GainBgBrush", () => FillLimitPrice(_lastL1Bid));
        var ask = MakeMiniBox("卖一", _l1AskPx, _l1AskSz, "LossBgBrush", () => FillLimitPrice(_lastL1Ask));
        Grid.SetColumn(ask, 1);
        quotes.Children.Add(bid);
        quotes.Children.Add(ask);
        content.Children.Add(quotes);
        content.Children.Add(_l1Balance);

        var stats = new Grid { ColumnDefinitions = new ColumnDefinitions("*,*"), ColumnSpacing = UiScale.Section, RowDefinitions = new RowDefinitions("Auto,Auto"), RowSpacing = UiScale.Unit };
        void AddStat(string label, TextBlock value, int row, int col)
        {
            var pair = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*") };
            pair.Children.Add(new TextBlock { Text = label, FontSize = UiScale.Caption, Classes = { "caption" }, VerticalAlignment = VerticalAlignment.Center });
            Grid.SetColumn(value, 1);
            pair.Children.Add(value);
            Grid.SetRow(pair, row);
            Grid.SetColumn(pair, col);
            stats.Children.Add(pair);
        }
        AddStat("今开", _l1Open, 0, 0);
        AddStat("最高", _l1High, 0, 1);
        AddStat("最低", _l1Low, 1, 0);
        AddStat("日量", _l1Vol, 1, 1);
        content.Children.Add(stats);
        var scroll = new ScrollViewer { Content = content, HorizontalScrollBarVisibility = ScrollBarVisibility.Disabled,
            VerticalScrollBarVisibility = ScrollBarVisibility.Auto, AllowAutoHide = false };
        scroll.ScrollChanged += (_, _) =>
        {
            double right = scroll.Extent.Height > scroll.Viewport.Height + 0.5 ? 22 : 11;
            if (content.Margin.Right != right) content.Margin = new Thickness(11, 3, right, 10);
        };
        return scroll;
    }

    private static Button MakeMiniBox(string label, TextBlock price, TextBlock size, string tint, Action fill)
    {
        var box = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*"), RowDefinitions = new RowDefinitions("Auto,Auto"), RowSpacing = UiScale.Unit };
        box.Children.Add(new TextBlock { Text = label, FontSize = UiScale.Caption, Classes = { "muted" } });
        size.HorizontalAlignment = HorizontalAlignment.Right;
        Grid.SetColumn(size, 1);
        box.Children.Add(size);
        Grid.SetRow(price, 1);
        Grid.SetColumnSpan(price, 2);
        box.Children.Add(price);
        var button = new Button
        {
            Content = box, CornerRadius = UiScale.Medium, Padding = new Thickness(9, 6), BorderThickness = new Thickness(0),
            HorizontalAlignment = HorizontalAlignment.Stretch, HorizontalContentAlignment = HorizontalAlignment.Stretch,
            Cursor = new Cursor(StandardCursorType.Hand), [!Button.BackgroundProperty] = UiFactory.DynRes(tint),
        };
        ToolTip.SetTip(button, $"将{label}价格填入限价栏");
        button.Click += (_, _) => fill();
        return button;
    }

    private (Border, Button, Button, Button, Button, ComboBox, TextBox, TextBox, Button) BuildOrderPanel()
    {
        var sp = new StackPanel { Spacing = UiScale.Gap };

        var modeRow = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*"), ColumnSpacing = UiScale.Unit };
        _txtLiveGate.HorizontalAlignment = HorizontalAlignment.Right;
        _txtLiveGate.TextTrimming = TextTrimming.CharacterEllipsis;
        var modeTrack = new Border { CornerRadius = UiScale.Medium, Padding = UiScale.Tight, HorizontalAlignment = HorizontalAlignment.Left };
        modeTrack.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceHoverBrush"));
        var mp = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Unit };
        var bPaper = new Button { Content = "模拟盘", CornerRadius = UiScale.Medium, Padding = UiScale.CompactPadding, FontSize = UiScale.Caption, BorderThickness = new Thickness(0), Cursor = new Cursor(StandardCursorType.Hand) };
        var bLive = new Button { Content = "实盘", CornerRadius = UiScale.Medium, Padding = UiScale.CompactPadding, FontSize = UiScale.Caption, BorderThickness = new Thickness(0), Cursor = new Cursor(StandardCursorType.Hand) };
        bPaper.Click += async (_, _) => await SwitchModeAsync("paper");
        bLive.Click += async (_, _) =>
        {
            if (!FreshLiveQuote || _mode == "live") return;
            int version = _orderContextVersion;
            bool ok = await PrismDialog.ShowConfirmAsync("切换到实盘交易", "每笔订单都需核对标的。实盘余额和撤单请在券商端核对。",
                PrismDialogTone.Warning, "切换到实盘", "保持模拟盘");
            if (ok && version == _orderContextVersion) await SwitchModeAsync("live");
        };
        mp.Children.Add(bPaper); mp.Children.Add(bLive);
        _liveInfo.Classes.Add("ghost");
        _liveInfo.Click += async (_, _) =>
        {
            if (!Channel.SupportsOptions || !AccountRoute || !_host.PublicStreamsEnabled)
            {
                _host.Notify(_market == "crypto" ? "币安现货需在 15 秒内收到同源双边报价。" : "请核对嘉信账户渠道与行情连接。");
                return;
            }
            int version = _orderContextVersion;
            string symbol = _symbol;
            var prior = _lastBook;
            _liveInfo.IsEnabled = false;
            try
            {
                var request = Channel with { Explicit = true };
                var response = await _host.Api.GetAsync(request.BookUrl(symbol) + "&quotes_only=1&force=1", suppressAuthEvent: true, timeoutSec: 6);
                if (version != _orderContextVersion || symbol != _symbol || !_host.PublicStreamsEnabled || !AccountRoute) return;
                if (!response.Ok || response.FromCache || !request.TryBook(response.Data, symbol, out var book))
                {
                    _host.Notify("嘉信未返回可核实的双边报价，请检查连接和行情订阅。");
                    return;
                }
                if (prior.Equals(_lastBook) || BookTime(book) > BookTime(_lastBook))
                    ApplyBookQuote(book, response.Data, false);
                _host.Notify(FreshLiveQuote ? "已收到实时双边报价，请手动选择实盘。" :
                    book.GetStr("market_session") is "closed" or "maintenance" ? "市场休市、维护或标的暂停交易。" :
                    !MarketChannel.Fresh(BookTime(book)) ? "嘉信报价已超过 15 秒或时间异常，请检查行情与系统时钟。" :
                    "嘉信仅返回参考行情，请检查实时行情权限。");
            }
            finally { _liveInfo.IsEnabled = true; }
        };
        mp.Children.Add(_liveInfo);
        modeTrack.Child = mp;
        Grid.SetColumn(modeTrack, 0); Grid.SetColumn(_txtLiveGate, 1);
        modeRow.Children.Add(modeTrack); modeRow.Children.Add(_txtLiveGate);
        Grid.SetColumn(_manualAccess, 1);
        _manualAccess.Click += async (_, _) => await ChangeManualAccessAsync();
        modeRow.Children.Add(_manualAccess);

        var sideGrid = new Grid { ColumnDefinitions = new ColumnDefinitions("*,*"), ColumnSpacing = UiScale.Unit };
        var bBuy = new Button { Content = "买入", Classes = { "success" }, HorizontalAlignment = HorizontalAlignment.Stretch, Padding = new Thickness(6, 4) };
        var bSell = new Button { Content = "卖出", Classes = { "ghost" }, HorizontalAlignment = HorizontalAlignment.Stretch, Padding = new Thickness(6, 4) };
        bBuy.Click += (_, _) => SelectSide("BUY");
        bSell.Click += (_, _) => SelectSide("SELL");
        void SelectSide(string side)
        {
            if (_side == side) return;
            _orderContextVersion++;
            _side = side;
            UpdateSubmitButton();
            UiFactory.SetExclusiveClass(bBuy, "success", "ghost", side == "BUY");
            UiFactory.SetExclusiveClass(bSell, "danger", "ghost", side == "SELL");
            MotionEngine.PlayTactileSpring(side == "BUY" ? bBuy : bSell);
        }
        Grid.SetColumn(bBuy, 0); Grid.SetColumn(bSell, 1);
        sideGrid.Children.Add(bBuy); sideGrid.Children.Add(bSell);
        sp.Children.Add(sideGrid);

        var cmbSizeMode = new ComboBox
        {
            HorizontalAlignment = HorizontalAlignment.Stretch, MinHeight = UiScale.DenseRow,
            Padding = new Thickness(8, 0, 3, 0)
        };
        var modes = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,Auto,*"), ColumnSpacing = UiScale.Unit };
        _marketOrder.Click += (_, _) => SelectOrderType(false);
        _limitOrder.Click += (_, _) => SelectOrderType(true);
        Grid.SetColumn(_limitOrder, 1);
        Grid.SetColumn(cmbSizeMode, 2);
        modes.Children.Add(_marketOrder);
        modes.Children.Add(_limitOrder);
        modes.Children.Add(cmbSizeMode);
        sp.Children.Add(modes);

        var txtLimit = UiFactory.MakeInput("输入限价", mono: true);
        txtLimit.MinHeight = UiScale.DenseRow;
        _limitRow = InlineField("限价", txtLimit);
        _limitRow.IsVisible = false;
        sp.Children.Add(_limitRow);

        var txtUsd = UiFactory.MakeInput("", mono: true);
        txtUsd.MinHeight = UiScale.DenseRow;
        cmbSizeMode.SelectionChanged += (_, _) => UpdateSizingShortcuts();
        var preview = new Button { Content = "预检", Classes = { "ghost" }, Padding = new Thickness(10, 4), FontSize = UiScale.Caption };
        ToolTip.SetTip(preview, "预估成交量、费用和价格冲击");
        preview.Click += async (_, _) => await PreviewOrderAsync();
        var amount = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), ColumnSpacing = UiScale.Unit };
        Grid.SetColumn(preview, 1);
        amount.Children.Add(InlineField("委托量", txtUsd));
        amount.Children.Add(preview);
        sp.Children.Add(amount);

        var amounts = new Grid { ColumnDefinitions = new ColumnDefinitions("*,*,*,*"), ColumnSpacing = UiScale.Unit };
        for (int i = 0; i < 4; i++)
        {
            var button = new Button { Classes = { "ghost" }, Padding = new Thickness(3, 3), FontSize = UiScale.Caption, HorizontalAlignment = HorizontalAlignment.Stretch };
            button.Click += (_, _) => FillShortcut((double)button.Tag!);
            _quickAmtBtns.Add(button);
            Grid.SetColumn(button, i);
            amounts.Children.Add(button);
        }
        sp.Children.Add(amounts);

        var bSub = new Button { Classes = { "primary" }, HorizontalAlignment = HorizontalAlignment.Stretch, Padding = new Thickness(10, 6) };
        ToolTip.SetTip(bSub, "Ctrl + Enter · 实盘须逐笔确认");
        bSub.Click += async (_, _) => await SubmitOrderAsync();
        var fields = new ScrollViewer
        {
            Content = sp, HorizontalScrollBarVisibility = ScrollBarVisibility.Disabled,
            VerticalScrollBarVisibility = ScrollBarVisibility.Auto, AllowAutoHide = false,
        };
        fields.ScrollChanged += (_, _) =>
        {
            double gutter = fields.Extent.Height > fields.Viewport.Height + 0.5 ? 16 : 0;
            if (sp.Margin.Right != gutter) sp.Margin = new Thickness(0, 0, gutter, 0);
        };
        var receipt = new ScrollViewer
        {
            Content = _txtOrderMsg, MaxHeight = 32, AllowAutoHide = false,
            HorizontalScrollBarVisibility = ScrollBarVisibility.Disabled,
        };
        receipt.ScrollChanged += (_, _) =>
        {
            double gutter = receipt.Extent.Height > receipt.Viewport.Height + .5 ? 16 : 0;
            if (_txtOrderMsg.Margin.Right != gutter) _txtOrderMsg.Margin = new Thickness(0, 0, gutter, 0);
        };
        var footer = new StackPanel { Children = { bSub, receipt } };
        var layout = new Grid { RowDefinitions = new RowDefinitions("Auto,*,Auto"), RowSpacing = UiScale.Unit };
        Grid.SetRow(fields, 1);
        Grid.SetRow(footer, 2);
        layout.Children.Add(modeRow);
        layout.Children.Add(fields);
        layout.Children.Add(footer);
        var border = new Border { Classes = { "bento-pane" }, Padding = new Thickness(UiScale.Inset, UiScale.Gap), Child = layout };
        SizeChanged += (_, _) =>
        {
            bool compact = Bounds.Height <= UiScale.Compact;
            sp.Spacing = compact ? UiScale.Fine : UiScale.Gap;
            layout.RowSpacing = compact ? UiScale.Fine : UiScale.Unit;
            border.Padding = compact ? new Thickness(UiScale.Gap, UiScale.Fine) : UiScale.TabPadding;
            bSub.Padding = compact ? UiScale.ButtonPadding : new Thickness(10, 6);
        };
        return (border, bPaper, bLive, bBuy, bSell, cmbSizeMode, txtLimit, txtUsd, bSub);
    }

    private static Grid InlineField(string label, Control ctrl)
    {
        var g = new Grid { ColumnDefinitions = new ColumnDefinitions("58,*") };
        var t = new TextBlock { Text = label, FontSize = UiScale.Caption, Classes = { "caption" }, VerticalAlignment = VerticalAlignment.Center };
        Grid.SetColumn(t, 0); Grid.SetColumn(ctrl, 1);
        g.Children.Add(t); g.Children.Add(ctrl);
        return g;
    }

    private void SelectOrderType(bool limit)
    {
        if (!limit && _mode == "live" && _market == "crypto") return;
        if (_limitSelected != limit) _orderContextVersion++;
        _limitSelected = _limitRow.IsVisible = limit;
        UiFactory.SetExclusiveClass(_marketOrder, "seg-active", "seg", !limit);
        UiFactory.SetExclusiveClass(_limitOrder, "seg-active", "seg", limit);
    }

    private void FillLimitPrice(double px)
    {
        if (!AccountRoute || px <= 0) return;
        SelectOrderType(true);
        _txtLimitPx.Text = px.ToString("0.########");
    }

    private void OnChannelChanged(string market)
    {
        if (_market != market) return;
        _mode = "paper";
        SelectContext(_market, _symbol, true);
    }

    public void SelectMarketAndSymbol(string market, string symbol) => SelectContext(market, symbol, false);

    private void SelectContext(string market, string symbol, bool sourceChanged)
    {
        string targetMarket = market == "tradfi" ? "tradfi" : "crypto";
        string targetSymbol = symbol.Trim().ToUpperInvariant();
        bool marketChanged = !string.Equals(_market, targetMarket, StringComparison.OrdinalIgnoreCase);

        sourceChanged |= Channel != _host.SymbolChannel(targetMarket, targetSymbol);
        bool changed = marketChanged || sourceChanged || _symbol != targetSymbol;
        _market = targetMarket;
        _symbol = targetSymbol;
        if (changed)
        {
            _previewVersion++;
            _snapSeq++;
            _cryptoWs.Stop();
            _referenceOnly = false;
            _depthAvailable = false;
            _canPlot = false;
            _depthUnit = "";
            _profile.Update(null, "");
            UpdateSourceFacts(default, false);
            _showL1 = _market == "tradfi" && !Channel.Explicit;
            _gridBook.EmptyText = "等待盘口";
            if (marketChanged || sourceChanged)
            {
                _mode = "paper";
                _quoteEpoch++;
                _watchQuotePollInFlight = false;
                _watchQuotes.Clear();
            }
            ResetOrderContext();
            if (_optionsMode && !Channel.SupportsOptions) SetCenterMode("single");
            if (_optionsMode && _optionsPanel.CurrentSymbol != _symbol) _ = _optionsPanel.LoadAsync(_symbol);
            _pendingWsBar = null;
            _pendingWsBook = null;
            _pendingTrade = null;
            _lastBook = default;
            _lastPrint = default;
            _secondBars.Clear();
            _samples.Clear();
            ClearMinuteReference();
            _lastTapeMs = 0;
            _nextFullBook = default;
            _canExtendEquity = false;
            _cryptoBasis = 0;
            _basisMs = 0;
            _lastTradePollUtc = DateTime.MinValue;
            _lastOrderRefPx = 0;
            _lastL1Ask = _lastL1Bid = _lastL1Mid = 0;
            _klineChart.SetCandles([]);
            _txtOhlc.Text = _txtKlineSrc.Text = "";
            _txtLastPx.Text = _txtChg.Text = "—";
            _txtSpread.Text = "点差 —";
            _feedDot.Fill = UiFactory.ResBrush("WarnBrush");
            _gridBook.Clear();
            _gridTicks.Clear();
            _btnTabTicks.Content = "成交";
            if (_showL1) RenderBookAndTicks(default, default);
        }
        _klineSeq++;

        if (marketChanged || sourceChanged || !string.Equals(_watchPopulatedMarket, _market, StringComparison.OrdinalIgnoreCase))
        {
            if (marketChanged && !string.IsNullOrEmpty(_watchSearch.Text))
                _watchSearch.Text = "";
            RefreshWatchItems();
            if ((marketChanged || sourceChanged) && _quadMatrixMode)
                _ = _multiMatrix.LoadMatrixAsync(_market, _interval, WatchlistService.GetOrdered(_market).Select(x => x.Symbol).ToList());
        }
        else
        {
            SyncWatchSelection(_symbol);
        }

        ApplyMarketVisuals();
        SyncBookPaneVisibility();
        if (sourceChanged && TopLevel.GetTopLevel(this) == null) return;
        RestartLiveFeeds();

        // 优先从整包快照缓存 0ms 秒开新标的 K 线 + 盘口 + 账户 + 委托，其次回退单 K 线缓存
        string snapKey = Channel.SnapshotKey(_symbol, _interval, _mode);
        string ck = Channel.CandleKey(_symbol, _interval);
        if (DesktopCacheService.TryGet(snapKey, out var cachedSnap, out var snapSavedUtc) && MatchesSnapshot(cachedSnap))
        {
            ApplyTerminalSnapshot(cachedSnap, resetViewport: true, ageBadge: DesktopCacheService.FormatAgeBadge(snapSavedUtc));
        }
        if (DesktopCacheService.TryGet(ck, out var cachedKo, out var savedUtc) &&
            (!_klineChart.HasCandles || savedUtc > snapSavedUtc) && Channel.AcceptsCandles(cachedKo, _symbol, _interval))
        {
            var ko = cachedKo.GetObj("klines");
            if (ko.ValueKind != JsonValueKind.Object) ko = cachedKo;
            var bars = DesktopCacheService.ChartBars(ck, cachedKo, ko);
            if (bars.Count > 0)
            {
                _klineChart.IntervalLabel = _interval;
                ApplyHistory(bars, ko, DesktopCacheService.FormatAgeBadge(savedUtc));
            }
            else if (!_klineChart.HasCandles)
            {
                _klineChart.SetLoading(true, LocaleService.T($"正在加载 {_symbol} · {_interval} K 线…", $"Loading {_symbol} · {_interval} K-Line..."));
            }
        }
        else if (!_klineChart.HasCandles)
        {
            _klineChart.SetLoading(true, LocaleService.T($"正在加载 {_symbol} · {_interval} K 线…", $"Loading {_symbol} · {_interval} K-Line..."));
        }
        if (Seconds) _ = LoadSecondsAsync();
        if (_host.Resident is { } resident)
        {
            var book = resident.CachedBook(Channel, _symbol);
            if (Channel.AcceptsBook(book, _symbol)) ApplyBookQuote(book, default, true);
            if (!_klineChart.HasCandles || _interval == "1d") _ = LoadKlinesOnlyAsync(_interval, 800);
        }
        if (_host.PublicStreamsEnabled) _ = FastPollBookAsync();
        _ = RefreshAsync(true);
    }

    public void OnLocaleChanged()
    {
        Avalonia.Automation.AutomationProperties.SetName(_positionSource, LocaleService.Tr("持仓来源"));
        ApplyMarketVisuals();
        ApplyModeVisuals();
        SyncBookPaneVisibility();
        RenderBlotter();
        LocaleService.ApplyToTree(this);
        _klineChart.InvalidateVisual();
    }

    public void ApplyTheme(bool isLight, bool isGlass = true)
    {
        _klineChart.IsGlassBackdrop = isGlass;
        _klineChart.IsLightTheme = isLight;
        _minuteChart.IsLightTheme = isLight;
        _minuteChart.IsGlassBackdrop = isGlass;
        _multiMatrix.ApplyTheme(isLight, isGlass);
        _optionsPanel.ApplyTheme(isLight);
        ApplyMarketVisuals();
        ApplyModeVisuals();
        _profile.InvalidateVisual();
    }

    public void ApplyFont(string cssFont)
    {
        _klineChart.ApplyFont(cssFont);
        _multiMatrix.ApplyFont(cssFont);
    }

    private void SetCenterMode(string mode)
    {
        if (mode == "options" && !Channel.SupportsOptions) return;
        if (mode == "quad" && Seconds) SwitchInterval("1m");
        _quadMatrixMode = mode == "quad";
        _optionsMode = mode == "options";
        UiFactory.SetExclusiveClass(_btnSingleMode, "flat-tab-active", "flat-tab", mode == "single");
        UiFactory.SetExclusiveClass(_btnQuadMode, "flat-tab-active", "flat-tab", _quadMatrixMode);
        UiFactory.SetExclusiveClass(_btnOptMode, "flat-tab-active", "flat-tab", _optionsMode);
        if (!_optionsMode) _optionsPanel.DismissTransientOverlays();
        SyncAnalysisLayout();
        if (_quadMatrixMode && _multiMatrix.Parent == null) _chartPane.Children.Add(_multiMatrix);
        if (_optionsMode && _optionsPanel.Parent == null) _chartPane.Children.Add(_optionsPanel);
        _multiMatrix.IsVisible = _quadMatrixMode;
        _optionsPanel.IsVisible = _optionsMode;
        if (mode == "single") MotionEngine.PlayTabCrossFade(_centerSinglePane, -10);
        else if (_quadMatrixMode)
        {
            MotionEngine.PlayTabCrossFade(_multiMatrix, 10);
            var syms = WatchlistService.GetOrdered(_market).Select(x => x.Symbol).ToList();
            _ = _multiMatrix.LoadMatrixAsync(_market, _interval, syms);
        }
        else if (_optionsMode)
        {
            MotionEngine.PlayTabCrossFade(_optionsPanel, 12);
            _ = _optionsPanel.LoadAsync(_symbol);
        }
    }

    private Flyout? ShowPriceAlertFlyout(Control anchor, string sym)
    {
        var channel = Channel;
        if (!channel.SupportsAlerts) { _host.Toast("该渠道暂不支持预警", "warn"); return null; }
        var sp = new StackPanel { Spacing = UiScale.Gap, Width = UiScale.Navigation * 2 };
        sp.Children.Add(new TextBlock { Text = $"{sym}   ·   {channel.Label}", FontSize = UiScale.Label, FontWeight = FontWeight.SemiBold });
        sp.Children.Add(new TextBlock { Text = "按所选渠道轮询最新成交。锁屏、离线或行情不可用时暂停。",
            FontSize = UiScale.Caption, Classes = { "muted" }, TextWrapping = TextWrapping.Wrap });
        double curPx = _watchQuotes.TryGetValue(sym, out var q) ? q.Px : 0;
        List<(string, string)> conditions = [
            ("价格穿过", "cross"), ("价格上穿", "up"), ("价格下穿", "down"), ("成交价 ≥", "above"), ("成交价 ≤", "below"),
            ("涨跌幅绝对值 ≥ (%)", "pct_move"), ("1m RSI(14) ↑", "rsi_up"), ("1m RSI(14) ↓", "rsi_down")
        ];
        if (channel.Venue == "moomoo") conditions.RemoveAll(p => p.Item2.StartsWith("rsi_"));
        var cmbCond = UiFactory.MakeCombo(conditions, UiScale.Navigation, 0);
        var txtVal = UiFactory.MakeInput(curPx > 0 ? QuoteDisplay.Price(curPx) : "输入阈值", UiScale.Navigation - UiScale.Gap, mono: true);
        var preset = new WrapPanel { ItemSpacing = UiScale.Unit, IsVisible = curPx > 0 };
        foreach (int offset in new[] { -5, -3, -1, 0, 1, 3, 5 })
        {
            var pick = new Button { Classes = { "ghost" }, Content = $"{offset:+#;-#;0}%", Padding = UiScale.SegmentPadding };
            pick.Click += (_, _) => txtVal.Text = (curPx * (1 + offset / 100d)).ToString("0.########", System.Globalization.CultureInfo.InvariantCulture);
            preset.Children.Add(pick);
        }
        if (curPx > 0) txtVal.Text = curPx.ToString("0.########", System.Globalization.CultureInfo.InvariantCulture);
        cmbCond.SelectionChanged += (_, _) =>
        {
            string kind = UiFactory.GetComboTag(cmbCond);
            preset.IsVisible = curPx > 0 && kind is not ("pct_move" or "rsi_up" or "rsi_down");
            txtVal.Text = kind switch { "rsi_up" => "30", "rsi_down" => "70", "pct_move" => "2",
                _ => curPx > 0 ? curPx.ToString("0.########", System.Globalization.CultureInfo.InvariantCulture) : "" };
        };
        var addRow = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Unit, VerticalAlignment = VerticalAlignment.Center };
        addRow.Children.Add(cmbCond); addRow.Children.Add(txtVal);
        var manual = new StackPanel { Spacing = UiScale.Gap, IsVisible = false, Children = { addRow, preset } };
        var repeat = UiFactory.MakeCombo([("仅一次","once"),("重复 · 间隔 3 分钟","repeat")],UiScale.Navigation,0);
        var expiry = UiFactory.MakeCombo([("1 天后到期","1"),("7 天后到期","7"),("30 天后到期","30"),("长期有效","0")],UiScale.Navigation-UiScale.Gap,2);
        manual.Children.Add(new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Unit, Children = { repeat, expiry } });
        var message = UiFactory.MakeInput("提醒消息（选填）", UiScale.Navigation * 2);
        message.MaxLength = 100;
        manual.Children.Add(message);
        var assistant = new StackPanel { Spacing = UiScale.Gap };
        var switchMode = Tool("手动创建", "Manual");
        var heading = new TextBlock { Text = LocaleService.T("AI 警报 · Beta（实验性功能）", "AI alerts · Beta (experimental)"), FontWeight = FontWeight.SemiBold, VerticalAlignment = VerticalAlignment.Center };
        var modeBar = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), Children = { heading, switchMode } };
        Grid.SetColumn(switchMode, 1);
        sp.Children.Add(modeBar);
        sp.Children.Add(assistant);
        sp.Children.Add(manual);
        var request = UiFactory.MakeInput(LocaleService.T("例如：价格上穿 150 时提醒我", "Alert me when price crosses above 150"));
        request.MaxLength = 300;
        var feedback = new TextBlock { TextWrapping = TextWrapping.Wrap, Classes = { "muted" }, IsVisible = false };
        int generation = 0;
        void SetManual(bool editing)
        {
            generation++;
            manual.IsVisible = editing;
            assistant.IsVisible = !editing;
            switchMode.Content = editing ? LocaleService.T("AI 警报 · Beta（实验性功能）", "AI alerts · Beta (experimental)") : LocaleService.T("手动创建", "Manual");
            heading.Text = editing ? LocaleService.T("确认条件", "Review conditions") : LocaleService.T("AI 警报 · Beta（实验性功能）", "AI alerts · Beta (experimental)");
        }
        switchMode.Click += (_, _) => SetManual(!manual.IsVisible);
        var suggest = new WrapPanel { ItemSpacing = UiScale.Unit };
        foreach (var example in new[] { "价格上涨或下跌 2%", "RSI 上穿 30", "RSI 下穿 70" })
        {
            if (channel.Venue == "moomoo" && example.StartsWith("RSI")) continue;
            var sample = Tool(example, example.StartsWith("RSI") ? example.Replace("上穿", "crosses above").Replace("下穿", "crosses below") : "Move ±2%");
            sample.Click += (_, _) => request.Text = example;
            suggest.Children.Add(sample);
        }
        var generate = new Button { Content = LocaleService.T("生成警报条件", "Generate conditions"), Classes = { "primary" }, HorizontalAlignment = HorizontalAlignment.Stretch };
        assistant.Children.Add(suggest);
        assistant.Children.Add(request);
        assistant.Children.Add(generate);
        assistant.Children.Add(new TextBlock { Text = LocaleService.T("仅将标的和描述发送至模型网关，确认后才创建。", "Only symbol and description go to the model. Review before saving."), TextWrapping = TextWrapping.Wrap, Classes = { "muted" }, FontSize = UiScale.Caption });
        assistant.Children.Add(feedback);
        generate.Click += async (_, _) =>
        {
            string input = request.Text?.Trim() ?? "";
            if (input.Length == 0 || !generate.IsEnabled) { request.Focus(); return; }
            int current = ++generation;
            feedback.IsVisible = true;
            feedback.Text = LocaleService.T("正在解析…", "Parsing…");
            request.IsEnabled = suggest.IsEnabled = generate.IsEnabled = false;
            var result = await AskForJson(
                $"仅提取当前标的 {sym} 的单个预警条件。条件限定为：{string.Join("，", conditions.Select(c => c.Item2 + "=" + c.Item1))}。" +
                "只返回 JSON 对象，字段 symbol 为当前标的，condition 为条件代码，value 为数字阈值（百分数用百分数值），days 为 0/1/7/30（默认30，0永久），once 为布尔值（默认true，重复间隔固定3分钟）。" +
                "其他标的、含糊、多个条件、不支持的周期或条件、单向百分比、交易请求一律返回空对象。不得猜测。描述：" + input, JsonValueKind.Object);
            request.IsEnabled = suggest.IsEnabled = generate.IsEnabled = true;
            if (current != generation || !assistant.IsAttachedToVisualTree() || channel != Channel ||
                _host.PrivacyMasked || !_host.PublicStreamsEnabled) return;
            string cond = result.GetStr("condition");
            if (result.GetStr("symbol") != sym || !conditions.Any(c => c.Item2 == cond) ||
                result.GetDouble("value") is not double value || !double.IsFinite(value) || value <= 0 ||
                cond.StartsWith("rsi_") && value >= 100 || result.GetDouble("days") is not (0 or 1 or 7 or 30) ||
                !result.TryGetProperty("once", out var once) || once.ValueKind is not (JsonValueKind.True or JsonValueKind.False))
            {
                feedback.Text = result.ValueKind == JsonValueKind.Undefined
                    ? LocaleService.T("请检查模型网关，或改用手动创建。", "Check the model gateway or use manual entry.")
                    : LocaleService.T("请描述一个明确的价格、双向涨跌幅或一分钟 RSI 条件。", "Specify one price, absolute move or 1-minute RSI condition.");
                return;
            }
            UiFactory.SelectComboTag(cmbCond, cond);
            txtVal.Text = value.ToString("G", System.Globalization.CultureInfo.InvariantCulture);
            UiFactory.SelectComboTag(repeat, once.GetBoolean() ? "once" : "repeat");
            UiFactory.SelectComboTag(expiry, result.GetDouble("days")!.Value.ToString("0"));
            feedback.IsVisible = false;
            SetManual(true);
        };

        var listSp = new StackPanel { Spacing = UiScale.Unit };
        void RebuildList()
        {
            listSp.Children.Clear();
            var rules = PriceAlertService.GetAll();
            if (rules.Count == 0)
            {
                listSp.Children.Add(new TextBlock { Text = "暂无本地预警规则", FontSize = UiScale.Caption, Classes = { "muted" }, TextWrapping = TextWrapping.Wrap });
                return;
            }
            foreach (var r in rules.OrderByDescending(r => r.Symbol == sym && r.Channel == (channel with { Explicit = true })))
            {
                var row = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto,Auto") };
                var lbl = new TextBlock { Text = PriceAlertService.DescribeRule(r), FontSize = UiScale.Caption, TextWrapping = TextWrapping.Wrap, VerticalAlignment = VerticalAlignment.Center };
                var bRm = new Button { Content = "×", Classes = { "icon-btn" }, Width = 22, Height = 22, Padding = new Thickness(0) };
                string rid = r.Id;
                bRm.Click += async (_, _) =>
                {
                    if (!await PrismDialog.ShowConfirmAsync("删除警报", PriceAlertService.DescribeRule(r) + " 将停止提醒且无法恢复。",
                        PrismDialogTone.Warning, "删除", "取消")) return;
                    PriceAlertService.RemoveRule(rid);
                    RebuildList();
                };
                lbl.Text += (r.Once ? " · 仅一次" : "") + (r.ExpiresUtc is DateTime expiryTime ? $" · {expiryTime.ToLocalTime():MM-dd HH:mm} 到期" : "");
                if (!r.Channel.SupportsAlerts && r.Market == channel.Market)
                {
                    var bind = new Button { Content = $"绑定{channel.Label}", FontSize = UiScale.Caption, Classes = { "ghost" }, Padding = new Thickness(5, 3) };
                    bind.Click += (_, _) =>
                    {
                        if (channel != Channel) { _host.Toast("行情源已变更，请重新打开预警", "warn"); return; }
                        PriceAlertService.BindRule(rid, channel);
                        RebuildList();
                    };
                    Grid.SetColumn(bind, 1);
                    row.Children.Add(bind);
                }
                else if (r.Channel.SupportsAlerts)
                {
                    var toggle = Tool(r.Active ? "暂停" : "启用", r.Active ? "Pause" : "Enable");
                    if (r.ExpiresUtc <= DateTime.UtcNow) { toggle.IsEnabled = false; toggle.Content = "已到期"; }
                    toggle.Click += (_, _) => { PriceAlertService.Toggle(rid); RebuildList(); };
                    Grid.SetColumn(toggle, 1);
                    row.Children.Add(toggle);
                }
                ToolTip.SetTip(bRm, "删除这条预警");
                Grid.SetColumn(lbl, 0); Grid.SetColumn(bRm, 2);
                row.Children.Add(lbl); row.Children.Add(bRm);
                listSp.Children.Add(row);
            }
        }
        RebuildList();

        var bAdd = new Button { Content = "添加预警规则", Classes = { "primary" }, HorizontalAlignment = HorizontalAlignment.Stretch };
        bAdd.Click += (_, _) =>
        {
            if (channel != Channel) { _host.Toast("行情源已变更，请重新打开预警", "warn"); return; }
            if (double.TryParse(txtVal.Text, System.Globalization.NumberStyles.Float, System.Globalization.CultureInfo.InvariantCulture,
                out double v) && double.IsFinite(v) && v > 0)
            {
                string cond = UiFactory.GetComboTag(cmbCond, "above");
                if (cond is "rsi_up" or "rsi_down" && v >= 100) { _host.Toast("指标阈值应在 0 与 100 之间", "warn"); return; }
                var created = PriceAlertService.AddRule(channel, sym, cond, v, UiFactory.GetComboTag(repeat) == "once",
                    int.Parse(UiFactory.GetComboTag(expiry)), message.Text ?? "");
                _host.Toast($"已添加预警：{PriceAlertService.DescribeRule(created)}", "ok");
                RebuildList();
            }
            else _host.Toast("请输入有效数字阈值", "warn");
        };
        manual.Children.Add(bAdd);
        listSp.Margin = new Thickness(UiScale.Section, 0);
        sp.Children.Add(new ScrollViewer { Margin = new Thickness(-UiScale.Section, 0), Content = listSp, MaxHeight = 210 });

        sp.Margin = new Thickness(UiScale.Section, 0);
        var card = new Border
        {
            CornerRadius = UiScale.Medium,
            BorderThickness = new Thickness(0),
            Padding = new Thickness(0, UiScale.Inset),
            Child = new ScrollViewer { Content = sp, MaxHeight = UiScale.Compact },
        };
        card.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfacePopupGlassBrush"));

        var theme = new Avalonia.Styling.ControlTheme(typeof(FlyoutPresenter));
        theme.Setters.Add(new Avalonia.Styling.Setter(FlyoutPresenter.BackgroundProperty, Brushes.Transparent));
        theme.Setters.Add(new Avalonia.Styling.Setter(FlyoutPresenter.BorderThicknessProperty, new Thickness(0)));
        theme.Setters.Add(new Avalonia.Styling.Setter(FlyoutPresenter.PaddingProperty, new Thickness(0)));
        var fl = new Flyout { VerticalOffset = UiScale.Unit, Placement = PlacementMode.BottomEdgeAlignedRight, FlyoutPresenterTheme = theme, Content = card };
        fl.Opened += (_, _) => NativeWindowChrome.ApplyWin11PopupAcrylic(card);
        fl.ShowAt(anchor);
        LocaleService.ApplyToTree(card);
        return fl;
    }

    private void ApplyMarketVisuals()
    {
        bool cr = _market == "crypto";
        if (_positionSource.Items[1] is ComboBoxItem quant) quant.Content = LocaleService.Tr(cr ? "永续模拟" : "量化模拟");
        if (_positionSource.Items[2] is ComboBoxItem live) live.Content = LocaleService.Tr(cr ? "现货实盘只读" : "实盘只读");
        _feedPicker.Sync(_market, _symbol);
        _btnOptMode.IsEnabled = Channel.SupportsOptions;
        ToolTip.SetTip(_btnOptMode, Channel.SupportsOptions ? "查看当前标的的嘉信期权链" : "此来源暂无期权链");
        _btnAlertMgr.IsEnabled = Channel.SupportsAlerts;
        ToolTip.SetTip(_btnAlertMgr, Channel.SupportsAlerts ? $"管理 {Channel.Label} 成交价预警" : "此来源暂无预警");
        UiFactory.SetExclusiveClass(_btnTradfi, "seg-active", "seg", !cr);
        UiFactory.SetExclusiveClass(_btnCrypto, "seg-active", "seg", cr);
        _mktBadge.Background = Brushes.Transparent;
        _mktBadgeTxt.Foreground = UiFactory.ResBrush(AccountRoute ? "TextMutedBrush" : "WarnBrush");
        _mktBadgeTxt.Text = !AccountRoute ? "只读" : cr ? "USDT" : "USD";
        ToolTip.SetTip(_txtChg, cr ? "24 小时涨跌幅" : "当日涨跌幅");
        _retryLatency = default;
        HomeView.DisplayLatency(_latDot, _latText, -1, cr, !cr && Channel.Venue != "schwab");
        _latency.IsEnabled = cr || Channel.Venue == "schwab";
        ToolTip.SetTip(_latency, cr ? "交易所公开接口" : Channel.Venue == "schwab" ? "嘉信匿名接口 · 可能返回 401" : "终端到行情服务的盘口请求耗时，含服务端处理时间");
        _txtSymTitle.Text = cr && _symbol.EndsWith("USDT") && _symbol.Length > 4 ? $"{_symbol[..^4]}/USDT" : _symbol;
        _txtSymName.Text = ResolveSymbolName(_symbol, cr, cr ? Channel.Label : "");
        SyncOrderPanelForMarket();
        UpdateSubmitButton();
        SyncStarWatchButton();
    }

    private string ExtractCryptoBaseAsset()
    {
        string s = (_symbol ?? "BTCUSDT").Trim().ToUpperInvariant();
        foreach (string q in new[] { "USDT", "USDC", "FDUSD", "BUSD", "USD" })
        {
            if (s.EndsWith(q, StringComparison.Ordinal) && s.Length > q.Length)
                return s[..^q.Length];
        }
        return s;
    }

    private async Task ChangeManualAccessAsync()
    {
        if (!AccountRoute || _submitting || !_manualAccess.IsEnabled) return;
        var channel = Channel;
        bool enable = !MarketChannel.Confirmed(_liveGate, "manual_enabled");
        int version = _orderContextVersion;
        _manualAccess.IsEnabled = false;
        try
        {
            if (enable && !await PrismDialog.ShowConfirmAsync(LocaleService.Tr(channel.Label),
                LocaleService.Tr("仅授权本渠道的手工实盘。确认委托会动用真实资金。"),
                PrismDialogTone.Danger, LocaleService.T("授权实盘", "Authorize"), LocaleService.Tr("取消"))) return;
            if (channel != Channel || version != _orderContextVersion || _submitting || enable && !FreshLiveQuote) return;
            _orderContextVersion++;
            _liveGate = default;
            ApplyModeVisuals();
            var result = await _host.Api.PostAsync("/api/terminal/manual-live", new {
                market = channel.Market, venue = channel.Venue, product_type = channel.Product,
                enabled = enable, live_confirmed = enable, confirm_venue = enable ? channel.Venue : ""
            });
            if (channel != Channel) return;
            if (!result.Ok || !result.Data.GetBool("ok"))
            {
                string code = result.Data.GetObj("live_safety").GetStr("gate_code");
                _host.Notify(code.Length > 0 ? GateReason(code) : result.Error);
            }
            await RefreshAsync(false);
        }
        finally { _manualAccess.IsEnabled = true; }
    }

    private async Task SwitchModeAsync(string mode)
    {
        if (_mode == mode || !AccountRoute || mode == "live" && !FreshLiveQuote) return;
        _mode = mode;
        ResetOrderContext();
        if (mode == "live" && PositionSource == "manual") UiFactory.SelectComboTag(_positionSource, "live");
        SyncOrderPanelForMarket();
        await RefreshAsync(false);
    }

    private void ResetOrderContext()
    {
        _orderContextVersion++;
        _snapSeq++;
        ClearPositionSource();
        _paperAccount = default;
        _lastSnapshot = default;
        _liveGate = default;
        _liveQuoteMs = 0;
        _txtUsd.Text = _txtLimitPx.Text = "";
        ShowOrderMsg("");
        ApplyModeVisuals();
        RenderAccount();
        RenderBlotter();
    }

    private void SyncOrderPanelForMarket()
    {
        bool crypto = _market == "crypto";
        string baseAsset = crypto ? ExtractCryptoBaseAsset() : "";
        string key = _mode + _market;
        if (_lastSizingMode == key && _lastSizingBase == baseAsset) return;
        bool initial = _lastSizingMode.Length == 0;
        _lastSizingMode = key;
        _lastSizingBase = baseAsset;
        _cmbSizeMode.Items.Clear();
        _cmbSizeMode.Items.Add(new ComboBoxItem { Content = crypto ? "金额 USDT" : "金额 USD", Tag = crypto ? "usdt" : "usd" });
        _cmbSizeMode.Items.Add(new ComboBoxItem { Content = crypto ? $"数量 {baseAsset}" : "数量（股）", Tag = "asset" });
        if (_mode == "paper")
        {
            _cmbSizeMode.Items.Add(new ComboBoxItem { Content = "净值占比 %", Tag = "nav_pct" });
            _cmbSizeMode.Items.Add(new ComboBoxItem { Content = "风险估算 %", Tag = "risk_r" });
        }
        _cmbSizeMode.SelectedIndex = 0;
        if (initial) _txtUsd.Text = "500";
    }

    private void UpdateSizingShortcuts()
    {
        string unit = UiFactory.GetComboTag(_cmbSizeMode);
        if (unit.Length == 0) return;
        bool crypto = _market == "crypto";
        _txtUsd.Text = "";
        _txtUsd.Watermark = unit switch
        {
            "asset" => crypto ? ExtractCryptoBaseAsset() : "股数",
            "nav_pct" => "净值占比 %",
            "risk_r" => "风险比例 %",
            _ => crypto ? "USDT" : "USD",
        };
        ToolTip.SetTip(_cmbSizeMode, unit == "risk_r" ? "按模拟净值与 2% 价格距离估算仓位，不会生成止损单" : null);
        if (_mode == "live" && unit is "usd" or "usdt")
        {
            UpdateLiveAmounts();
            return;
        }
        (double[] Values, string Format) shortcuts = unit switch
        {
            "risk_r" => ([0.5, 1, 1.5, 2], "0.#'%'"),
            "nav_pct" => ([25, 50, 75, 100], "0'%'"),
            _ when crypto && _mode == "paper" => ([25, 50, 75, 100], "0'%'"),
            "asset" when crypto => ([0.001, 0.01, 0.1, 1], "0.###"),
            "asset" => ([1, 5, 10, 50], "0 股"),
            _ => ([200, 500, 1000, 2500], "$0"),
        };
        for (int i = 0; i < _quickAmtBtns.Count; i++)
        {
            _quickAmtBtns[i].IsEnabled = true;
            _quickAmtBtns[i].Tag = shortcuts.Values[i];
            _quickAmtBtns[i].Content = shortcuts.Values[i].ToString(shortcuts.Format);
        }
    }

    private void UpdateLiveAmounts()
    {
        double cap = Math.Clamp(_liveGate.GetNum("max_order_usd"), 0, 100);
        for (int i = 0; i < _quickAmtBtns.Count; i++)
        {
            double value = Math.Floor(cap * 25 * (i + 1)) / 100;
            var button = _quickAmtBtns[i];
            button.IsEnabled = value > 0;
            button.Tag = value;
            button.Content = value > 0 ? value.ToString("$0.##") : "—";
        }
    }

    private void FillShortcut(double value)
    {
        string unit = UiFactory.GetComboTag(_cmbSizeMode);
        if (_mode == "paper" && _market == "crypto" && unit is "asset" or "usdt")
        {
            if (_host.PrivacyMasked || _lastAcctCash <= 0 || (unit == "asset" && _lastOrderRefPx <= 0))
            {
                _txtUsd.Text = "";
                ShowOrderMsg("无法按可用金额换算，请手动输入委托量。");
                return;
            }
            value = _lastAcctCash * value / 100;
            value = unit == "asset" ? value / _lastOrderRefPx : Math.Floor(value);
        }
        _txtUsd.Text = value.ToString("0.######");
    }

    private void SyncStarWatchButton()
    {
        bool inWatch = WatchlistService.Contains(_market, _symbol);
        _btnStarWatch.Content = inWatch
            ? LocaleService.T("★ 已在自选", "★ Watchlisted")
            : LocaleService.T("☆ 加入自选", "☆ Add Watchlist");
        UiFactory.SetExclusiveClass(_btnStarWatch, "ghost", "primary", inWatch);
    }

    private void AddSymbolToWatch(string rawInput, bool pin)
    {
        string clean = (rawInput ?? "").Trim();
        if (string.IsNullOrWhiteSpace(clean)) return;
        string resolved = clean;
        foreach (var kv in SymbolNames)
        {
            if (string.Equals(kv.Value, clean, StringComparison.OrdinalIgnoreCase)
                || kv.Value.Contains(clean, StringComparison.OrdinalIgnoreCase))
            {
                resolved = kv.Key;
                break;
            }
        }
        string added = WatchlistService.AddOrPin(_market, resolved.ToUpperInvariant(), pin);
        if (!string.IsNullOrEmpty(added))
        {
            _watchSearch.Text = "";
            RefreshWatchItems();
            SelectMarketAndSymbol(_market, added);
            SyncStarWatchButton();
            _host.Toast(pin ? $"已将 {added} 加入并置顶自选栏" : $"已将 {added} 加入自选栏", "ok");
        }
    }

    private async Task PromptAddWatchSymbolAsync()
    {
        bool cr = _market == "crypto";
        string? typed = await PrismDialog.ShowPromptAsync(
            cr ? "添加加密合约到自选栏" : "添加美股标的到自选栏",
            cr ? "输入币种代码（如 BTC / SUI / HYPEUSDT）或中文名，自动补全 USDT 后缀。" : "输入美股/ETF 代码（如 PLTR / COIN / SMH）或中文名（如 英伟达 / 博通）。",
            cr ? "输入币种代码，如 SUIUSDT：" : "输入股票代码，如 PLTR：",
            PrismDialogTone.Info,
            "加入自选栏",
            "取消");
        if (!string.IsNullOrWhiteSpace(typed))
            AddSymbolToWatch(typed, pin: false);
    }

    private string LiveBlockReason() => !FreshLiveQuote ? LocaleService.T("等待双边报价", "Waiting for quotes")
        : GateReason(_liveGate.GetStr("gate_code"));

    private static string GateReason(string code) => code switch
        {
            "MANUAL_LIVE_DISABLED" => LocaleService.T("授权后可下单", "Authorization required"),
            "KILL_SWITCH_ACTIVE" => LocaleService.T("全局急停已开启", "Emergency stop active"),
            "PAPER_FREEZE_ACTIVE" => LocaleService.T("模拟盘冻结中", "Paper trading frozen"),
            "LIVE_CONFIG_INVALID" => LocaleService.T("请核对实盘渠道配置", "Check live settings"),
            "VAULT_SEALED" => LocaleService.T("安全金库已锁定", "Vault locked"),
            "PAPER_VALIDATION_REQUIRED" => LocaleService.T("手工模拟盘尚未通过验收", "Paper validation required"),
            "LIVE_REQUEST_EXPIRED" => LocaleService.T("交易会话已过期", "Trading session expired"),
            "LIVE_CHANNEL_UNAVAILABLE" => LocaleService.T("账户与行情渠道不匹配", "Account and feed do not match"),
            "MAX_ORDER_CAP_EXCEEDED" => LocaleService.T("超过单笔限额", "Order limit exceeded"),
            _ => LocaleService.T("尚未确认实盘权限", "Live access unconfirmed"),
        };

    private void ApplyModeVisuals()
    {
        bool live = _mode == "live";
        _btnPaper.Classes.Set("primary", !live);
        _btnLive.Classes.Set("primary", live);
        _btnPaper.Background = !live ? UiFactory.ResBrush("AccentBlueBrush", "#3B82F6") : Brushes.Transparent;
        _btnPaper.Foreground = !live ? Brushes.White : UiFactory.ResBrush("TextSecondaryBrush", "#A1A1AA");
        _btnLive.Background = live ? UiFactory.ResBrush("LossBrush", "#EF4444") : Brushes.Transparent;
        _btnLive.Foreground = live ? Brushes.White : UiFactory.ResBrush("TextSecondaryBrush", "#A1A1AA");
        bool allowed = AccountRoute;
        _orderPanel.IsVisible = allowed;
        _btnPaper.IsEnabled = allowed;
        _paperActions.IsVisible = CanManagePaper;
        if (_positionSource.Items[0] is ComboBoxItem manual) manual.IsEnabled = !live;
        _btnLive.IsEnabled = FreshLiveQuote;
        _btnLive.IsVisible = FreshLiveQuote || live;
        _liveInfo.IsVisible = !_btnLive.IsVisible;
        _liveInfo.Content = LocaleService.Tr(Channel.SupportsOptions && AccountRoute ? "重取实盘报价" : "实盘条件");
        ToolTip.SetTip(_btnLive, _btnLive.IsEnabled ? "逐笔核对实盘订单" : allowed
            ? "需有 15 秒内的实时双边报价" : "当前行情源不支持实盘");
        var gate = _liveGate;
        _txtLiveGate.Text = !live ? "模拟撮合 · GTC" : !FreshLiveQuote ? "等待实时报价"
            : CanSubmit ? "实盘 · 逐笔确认" : "实盘 · 未授权";
        ToolTip.SetTip(_txtLiveGate, live ? string.Join("、", gate.GetArr("reasons").Where(r => r.ValueKind == JsonValueKind.String).Select(r => r.GetString())) : "委托有效期为撤销前有效");
        bool granted = MarketChannel.Confirmed(gate, "manual_enabled");
        _manualAccess.IsVisible = allowed && gate.GetStr("market") == _market &&
            gate.TryProp("manual_enabled", out var flag) && flag.ValueKind is JsonValueKind.True or JsonValueKind.False &&
            (granted || live && FreshLiveQuote);
        _manualAccess.Content = granted ? LocaleService.T("撤销授权", "Revoke") : LocaleService.T("授权实盘", "Authorize");
        _txtLiveGate.IsVisible = !_manualAccess.IsVisible;
        bool limitOnly = live && _market == "crypto";
        _marketOrder.IsVisible = !limitOnly;
        _marketOrder.Content = live && !limitOnly ? LocaleService.T("对手价限价", "Cross limit") : LocaleService.T("市价单", "Market");
        _limitOrder.Content = limitOnly ? LocaleService.T("仅限价单", "Limit only") : LocaleService.T("限价单", "Limit");
        ToolTip.SetTip(_limitOrder, limitOnly ? LocaleService.Tr("币安现货实盘仅支持限价单") : null);
        if (limitOnly && !_limitSelected) SelectOrderType(true);
        if (live && UiFactory.GetComboTag(_cmbSizeMode) is "usd" or "usdt") UpdateLiveAmounts();
        UpdateSubmitButton();
    }

    private void UpdateSubmitButton()
    {
        bool live = _mode == "live";
        string side = _side == "BUY" ? "买入" : "卖出";
        bool available = CanSubmit;
        _btnSubmitOrder.Content = available ? $"{(live ? "核对实盘" : "模拟")}{side} · {_symbol}" : live && AccountRoute ? LiveBlockReason() : "仅供查看";
        UiFactory.SetExclusiveClass(_btnSubmitOrder, "danger", "primary", live);
        _btnSubmitOrder.IsEnabled = !_submitting && available;
    }

    private void RefreshWatchItems() => FilterWatchList();

    private ScrollViewer BuildF10Panel()
    {
        _txtLastPx.PropertyChanged += (_, e) =>
        {
            if (e.Property == TextBlock.TextProperty && _bookTabMode == "f10" && _market == "crypto")
                SyncF10Prices();
        };
        _f10PinBtn.Click += (_, _) =>
        {
            bool nowPin = WatchlistService.TogglePin(_market, _symbol);
            _host.Toast(nowPin ? $"已固定 {_symbol} 到自选顶部" : $"已取消 {_symbol} 置顶", "ok");
            SyncF10Panel();
        };
        var btnToRes = new Button { Content = "研究台深度因子分析 →", Classes = { "ghost" }, Padding = new Thickness(10, 4), FontSize = UiScale.Caption };
        btnToRes.Click += (_, _) => _host.Navigate("research");
        var actRow = new WrapPanel { Orientation = Orientation.Horizontal };
        _f10PinBtn.Margin = new Thickness(0, 0, 6, 4);
        btnToRes.Margin = new Thickness(0, 0, 0, 4);
        actRow.Children.Add(_f10PinBtn);
        actRow.Children.Add(btnToRes);

        var sp = new StackPanel { Spacing = UiScale.Gap, Margin = new Thickness(10, 8) };
        sp.Children.Add(_f10Title);
        sp.Children.Add(_f10Sector);
        sp.Children.Add(new Border { CornerRadius = UiScale.Small, Padding = new Thickness(10, 7), Background = UiFactory.ResBrush("SurfaceBarBrush", "#18FFFFFF"), Child = _f10Range });
        sp.Children.Add(_f10Summary);
        sp.Children.Add(actRow);
        return new ScrollViewer { IsVisible = false, Content = sp, HorizontalScrollBarVisibility = ScrollBarVisibility.Disabled };
    }

    private void SyncF10Panel()
    {
        bool cr = _market == "crypto";
        string cn = ResolveSymbolName(_symbol, cr, cr ? Channel.Label : "美股标的");
        _f10Title.Text = $"{_symbol} · {cn}";
        _f10Sector.Text = $"{Channel.Label} · {(cr ? "加密市场" : "美股市场")}";
        bool pinned = WatchlistService.IsPinned(_market, _symbol);
        _f10PinBtn.Content = pinned ? "取消自选置顶" : "固定到自选顶部";
        SyncF10Prices();
    }

    private void SyncF10Prices()
    {
        _f10Range.Text = _market == "crypto"
            ? $"当前报价\u00a0{_txtLastPx.Text}"
            : $"最新\u00a0{_l1LastPx.Text}    今开\u00a0{_l1Open.Text}\n最高\u00a0{_l1High.Text}    最低\u00a0{_l1Low.Text}";
    }

    private void FillWatchQuoteBox(StackPanel qStack, string sym, double prevPx = 0)
    {
        if (_watchQuotes.TryGetValue(sym, out var q) && q.Px > 0)
        {
            string pxText = QuoteDisplay.Price(q.Px);
            string chgText = QuoteDisplay.Change(q.ChgPct);
            var chgBrush = UiFactory.ResBrush(q.ChgPct switch { > 0 => "GainBrush", < 0 => "LossBrush", _ => "TextSecondaryBrush" });

            if (qStack.Children.Count == 2 && qStack.Children[0] is TextBlock tbPx && qStack.Children[1] is TextBlock tbChg)
            {
                if (!string.Equals(tbPx.Text, pxText, StringComparison.Ordinal))
                {
                    tbPx.Text = pxText;
                    if (MotionEngine.Enabled && prevPx > 0 && Math.Abs(q.Px - prevPx) > 1e-8)
                    {
                        var flashBrush = new SolidColorBrush(Color.Parse(q.Px > prevPx ? "#22C55E" : "#EF4444"));
                        tbPx.Foreground = flashBrush;
                        _ = Task.Delay(420).ContinueWith(_ => Dispatcher.UIThread.Post(() =>
                        {
                            if (ReferenceEquals(tbPx.Foreground, flashBrush)) tbPx.ClearValue(TextBlock.ForegroundProperty);
                        }));
                    }
                }
                tbChg.Text = chgText;
                tbChg.Foreground = chgBrush;
                return;
            }

            qStack.Children.Clear();
            qStack.Children.Add(new TextBlock
            {
                Text = pxText,
                FontSize = UiScale.Caption,
                FontWeight = FontWeight.SemiBold,
                Classes = { "mono" },
                HorizontalAlignment = HorizontalAlignment.Right,
                Tag = "keep_locale",
            });
            qStack.Children.Add(new TextBlock
            {
                Text = chgText,
                FontSize = UiScale.Micro,
                Classes = { "mono" },
                HorizontalAlignment = HorizontalAlignment.Right,
                Foreground = chgBrush,
                Tag = "keep_locale",
            });
        }
        else
        {
            qStack.Children.Clear();
            qStack.Children.Add(new TextBlock { Text = "—", Classes = { "muted" }, HorizontalAlignment = HorizontalAlignment.Right });
        }
    }

    private void FitWatchRows()
    {
        double height = _lstWatch.Bounds.Height;
        if (height < 42) return;
        double scale = TopLevel.GetTopLevel(_lstWatch)?.RenderScaling ?? 1;
        int count = Math.Clamp((int)Math.Round(height / 47), 1, (int)(height / 40));
        // 累计边界对齐到物理像素，避免每行取整后露出下一行。
        double Edge(int i) => Math.Round(i * height * scale / count) / scale;
        for (int i = 0; i < _lstWatch.Items.Count; i++)
            if (_lstWatch.Items[i] is ListBoxItem item) item.Height = Edge(i + 1) - Edge(i);
    }

    private void PopulateWatch(IEnumerable<WatchEntry> entries)
    {
        _suppressWatchSelect = true;
        try
        {
            _lstWatch.SelectedIndex = -1;
            _lstWatch.Items.Clear();
            _watchQuoteBoxes.Clear();
            bool cr = _market == "crypto";
            _watchPopulatedMarket = _market;
            int activeIdx = -1;
            int idx = 0;
            foreach (var entry in entries)
            {
                string s = entry.Symbol;
                bool pinned = entry.Pinned;
                var g = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto,Auto"), Background = Brushes.Transparent, VerticalAlignment = VerticalAlignment.Center };
                var l = new StackPanel { VerticalAlignment = VerticalAlignment.Center, Spacing = UiScale.Fine, ClipToBounds = true };
                var symTxt = new TextBlock
                {
                    Text = s,
                    FontSize = UiScale.Body,
                    FontWeight = FontWeight.SemiBold,
                    VerticalAlignment = VerticalAlignment.Center,
                    TextTrimming = TextTrimming.CharacterEllipsis,
                    Tag = "keep_locale",
                };
                l.Children.Add(symTxt);

                var subRow = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Unit, VerticalAlignment = VerticalAlignment.Center };
                if (pinned)
                {
                    var pin = UiFactory.MakeIcon("IconPin", UiScale.Caption, UiFactory.ResBrush("AccentBlueTextBrush"));
                    ToolTip.SetTip(pin, "已置顶");
                    subRow.Children.Add(pin);
                }
                subRow.Children.Add(new TextBlock
                {
                    Text = ResolveSymbolName(s, cr, cr ? Channel.Label : ""),
                    FontSize = UiScale.Micro,
                    Classes = { "muted" },
                    VerticalAlignment = VerticalAlignment.Center,
                    TextTrimming = TextTrimming.CharacterEllipsis,
                });
                l.Children.Add(subRow);

                var qStack = new StackPanel { HorizontalAlignment = HorizontalAlignment.Right, VerticalAlignment = VerticalAlignment.Center, Spacing = UiScale.Fine, Margin = new Thickness(6, 0, 4, 0) };
                FillWatchQuoteBox(qStack, s);
                _watchQuoteBoxes[s] = qStack;

                var btnMore = new Button
                {
                    Content = "⋯",
                    Classes = { "icon-btn" },
                    Width = 22,
                    Height = UiScale.CompactControl,
                    Padding = new Thickness(0),
                    Margin = new Thickness(0, 0, 2, 0),
                    FontSize = UiScale.Body,
                    VerticalAlignment = VerticalAlignment.Center,
                    Cursor = new Cursor(StandardCursorType.Hand),
                };
                ToolTip.SetTip(btnMore, "自选管理（置顶 / 上下排序 / 移除，也可直接右键）");
                btnMore.Click += (_, e) =>
                {
                    e.Handled = true;
                    ShowWatchActionMenu(btnMore, s, pinned, atPointer: false);
                };

                Grid.SetColumn(l, 0); Grid.SetColumn(qStack, 1); Grid.SetColumn(btnMore, 2);
                g.Children.Add(l); g.Children.Add(qStack); g.Children.Add(btnMore);

                var li = new ListBoxItem { Content = g, Tag = s, Padding = new Thickness(9, 0, 10, 0), Margin = default, VerticalContentAlignment = VerticalAlignment.Center };
                // 隧道拦截右键按下（阻止 ListBoxItem 吞掉事件或误切标的），右键释放时在光标处必弹 Flyout 菜单
                li.AddHandler(InputElement.PointerPressedEvent, (_, e) =>
                {
                    if (e.GetCurrentPoint(li).Properties.IsRightButtonPressed)
                        e.Handled = true;
                }, RoutingStrategies.Tunnel);
                li.AddHandler(InputElement.PointerReleasedEvent, (_, e) =>
                {
                    if (e.InitialPressMouseButton == MouseButton.Right)
                    {
                        e.Handled = true;
                        ShowWatchActionMenu(li, s, pinned, atPointer: true);
                    }
                }, RoutingStrategies.Tunnel);

                _lstWatch.Items.Add(li);
                if (string.Equals(s, _symbol, StringComparison.OrdinalIgnoreCase)) activeIdx = idx;
                idx++;
            }
            FitWatchRows();
            if (activeIdx >= 0) _lstWatch.SelectedIndex = activeIdx;
        }
        finally
        {
            _suppressWatchSelect = false;
        }
    }

    private void ShowWatchActionMenu(Control anchor, string sym, bool pinned, bool atPointer)
    {
        bool inWatch = WatchlistService.Contains(_market, sym);
        var items = new List<ActionMenuItem>();

        if (!inWatch)
        {
            items.Add(new($"★ 加入自选栏 ({sym})", () =>
            {
                string added = WatchlistService.AddOrPin(_market, sym, pin: false);
                SyncStarWatchButton();
                _host.Toast($"已将 {added} 加入自选栏", "ok");
            }));
            items.Add(new($"📌 加入并固定置顶 ({sym})", () =>
            {
                string added = WatchlistService.AddOrPin(_market, sym, pin: true);
                SyncStarWatchButton();
                _host.Toast($"已将 {added} 加入并置顶自选栏", "ok");
            }));
        }
        else
        {
            items.Add(new(pinned ? $"取消固定置顶 ({sym})" : $"固定到自选顶部 ({sym})", () =>
            {
                bool nowPin = WatchlistService.TogglePin(_market, sym);
                _host.Toast(nowPin ? $"已固定 {sym} 到自选栏顶部" : $"已取消 {sym} 置顶", "ok");
            }));
            items.Add(new("↑ 上移一位", () => WatchlistService.Move(_market, sym, -1)));
            items.Add(new("↓ 下移一位", () => WatchlistService.Move(_market, sym, +1)));
        }

        items.Add(new("", null, IsSeparator: true));
        items.Add(new("+ 添加新标的到自选栏…", () => _ = PromptAddWatchSymbolAsync()));
        items.Add(new($"查看 {sym} F10 诊股概况", () => { SelectMarketAndSymbol(_market, sym); SetBookTabMode("f10"); }));
        items.Add(new($"打开 {sym} K 线图表", () => SelectMarketAndSymbol(_market, sym)));
        items.Add(new($"设置 {sym} 桌面价格预警…", () => ShowPriceAlertFlyout(_btnAlertMgr, sym)));
        items.Add(new("", null, IsSeparator: true));

        if (inWatch)
        {
            items.Add(new($"移出自选栏 ({sym})", () =>
            {
                if (WatchlistService.Remove(_market, sym))
                {
                    SyncStarWatchButton();
                    _host.Toast($"已从自选栏移除 {sym}", "info");
                }
                else
                    _host.Toast("至少保留 1 个自选标的", "warn");
            }, IsDanger: true));
        }

        items.Add(new("恢复默认自选列表", () =>
        {
            WatchlistService.ResetDefault(_market);
            SyncStarWatchButton();
            _host.Toast("已恢复默认自选列表", "ok");
        }));

        UiFactory.ShowActionFlyout(anchor, items, PlacementMode.BottomEdgeAlignedRight, showAtPointer: atPointer);
    }

    private void SyncWatchSelection(string sym)
    {
        _suppressWatchSelect = true;
        try
        {
            int idx = -1;
            for (int i = 0; i < _lstWatch.Items.Count; i++)
            {
                if (_lstWatch.Items[i] is ListBoxItem li && li.Tag is string tag && string.Equals(tag, sym, StringComparison.OrdinalIgnoreCase))
                {
                    idx = i;
                    break;
                }
            }
            _lstWatch.SelectedIndex = idx;
        }
        finally
        {
            _suppressWatchSelect = false;
        }
    }

    private void FilterWatchList()
    {
        string q = (_watchSearch.Text ?? "").Trim();
        var src = WatchlistService.GetOrdered(_market);
        if (string.IsNullOrEmpty(q)) { PopulateWatch(src); return; }
        bool isCrypto = _market == "crypto";
        var hits = src.Where(x => x.Symbol.Contains(q, StringComparison.OrdinalIgnoreCase)
            || ResolveSymbolName(x.Symbol, isCrypto).Contains(q, StringComparison.OrdinalIgnoreCase)).ToList();
        PopulateWatch(hits.Count > 0 ? hits : [new WatchEntry(q.ToUpperInvariant(), false)]);
    }

    private void SwitchInterval(string iv)
    {
        if (_interval == iv) return;
        if (iv.EndsWith('s') && _quadMatrixMode) SetCenterMode("single");
        _interval = iv;
        ClearMinuteReference();
        _canExtendEquity = false;
        _secondBars.Clear();
        _nextPageAt = 0;
        _secondPicker.Content = Seconds ? iv + " ⌄" : LocaleService.T("秒线", "Seconds") + " ⌄";
        UiFactory.SetExclusiveClass(_secondPicker, "seg-active", "seg", Seconds);
        _klineSeq++;
        _klineChart.IntervalLabel = iv;
        _klineChart.SetCandles([]);
        _txtKlineSrc.Text = _txtOhlc.Text = "";
        foreach (var (k, b) in _ivBtns)
            UiFactory.SetExclusiveClass(b, "seg-active", "seg", k == iv);
        RestartLiveFeeds();
        _pendingWsBar = null;
        if (_quadMatrixMode)
            _ = _multiMatrix.LoadMatrixAsync(_market, iv, WatchlistService.GetOrdered(_market).Select(x => x.Symbol).ToList());
        if (_lastSnapshot.ValueKind == JsonValueKind.Object) _ = LoadKlinesOnlyAsync(iv);
        else
        {
            _ = LoadKlinesOnlyAsync(iv, 800);
            _ = RefreshAsync(true);
        }
    }

    private void SetBookTabMode(string mode)
    {
        if (_bookTabMode == mode) return;
        _bookTabMode = mode;
        _bookTabIsTicks = mode == "ticks";
        UiFactory.SetExclusiveClass(_btnTabBook, "flat-tab-active", "flat-tab", mode == "book");
        UiFactory.SetExclusiveClass(_btnTabTicks, "flat-tab-active", "flat-tab", mode == "ticks");
        UiFactory.SetExclusiveClass(_btnTabF10, "flat-tab-active", "flat-tab", mode == "f10");
        SyncBookPaneVisibility();
        if (MotionEngine.Enabled)
            MotionEngine.PlayTabCrossFade(mode switch
            {
                "ticks" => _gridTicks,
                "f10" => _panelF10,
                _ => _showL1 ? _panelUsL1 : _gridBook,
            }, 0);
    }

    private void SyncBookPaneVisibility()
    {
        _btnTabBook.Content = _showL1 ? "L1 报价" : _depthAvailable ? "L2 盘口" : "盘口";
        _gridBook.IsVisible = _bookTabMode == "book" && !_showL1;
        _panelUsL1.IsVisible = _bookTabMode == "book" && _showL1;
        _panelF10.IsVisible = _bookTabMode == "f10";
        if (_panelF10.IsVisible) SyncF10Panel();
        SyncAnalysisLayout();
        SizeDepthRows();
        SyncVisibleBalance();
        SyncTapeVisibility();
    }

    private void SyncTapeVisibility()
    {
        bool alongside = _bookTabMode == "book" && (_panelUsL1.IsVisible || !AccountRoute);
        _tapeArea.IsVisible = _bookTabMode == "ticks" || alongside;
        _depthBalance.IsVisible = alongside && _canPlot;
        _gridTicks.IsVisible = _bookTabMode == "ticks" || (alongside && _gridTicks.RowCount > 0
            && _tapeArea.Bounds.Height >= _gridTicks.HeaderHeight + 20 + (_depthBalance.IsVisible ? 40 : 0));
        if (_sourceFacts.Parent is ScrollViewer details)
            details.IsVisible = alongside && !AccountRoute && !_gridTicks.IsVisible;
    }

    private void RestartLiveFeeds()
    {
        if (!IsVisible || TopLevel.GetTopLevel(this) == null) return;
        _host.Resident?.Focus(Channel, _symbol, SnapshotPeriod);
        if (_market == "crypto" && _host.PublicStreamsEnabled)
        {
            _cryptoWs.Start(_symbol, Seconds && SpotSeconds ? "1s" : SnapshotPeriod, Channel.Venue, Channel.Product);
            _fastPollTimer.Interval = TimeSpan.FromMilliseconds(Seconds && !SpotSeconds ? 500 : 1500);
        }
        else
        {
            _cryptoWs.Stop();
            _fastPollTimer.Interval = TimeSpan.FromMilliseconds(Seconds ? 500 : 1400);
        }
    }

    private int ComputeOptimalBookSideLevels()
    {
        double space = _bookBody.Bounds.Height - (AccountRoute ? 0 : 160);
        return Math.Clamp((int)Math.Floor((space - _gridBook.HeaderHeight) /
            (2 * (_gridBook.FitRowHeight ?? 23))), AccountRoute ? 3 : 5, 10);
    }

    /// <summary>
    /// 用实时价推进 K 线（节流 250ms）。加密 7×24 可自动开新柱；
    /// 美股有效实时盘口（含 23H 夜盘 / 盘前盘后）在分钟/小时周期按 quote_time_ms 独立开柱，杜绝篡改已收盘历史柱或与定时同步来回跳变。
    /// </summary>
    private void ApplyLivePriceToChart(double px, long quoteTsSec = 0, string feedSource = "", string marketSession = "")
    {
        if (px <= 0 || quoteTsSec <= 0 || quoteTsSec > DateTimeOffset.UtcNow.ToUnixTimeSeconds() + 60) return;
        string feed = feedSource.Trim().ToLowerInvariant();
        if (feed.Contains("offline") || feed.Contains("fallback")) return;

        if (!SpotSeconds && !Channel.IsEquity
            && MarketChannel.Fresh(quoteTsSec * 1000) && double.IsFinite(px))
            RememberTrade(quoteTsSec, px);
        if (Seconds) return;
        bool crypto = _market == "crypto";
        long sec = KlineChartControl.IntervalToSeconds(_interval);
        bool allowNewBar = sec > 0 && sec <= 86400;
        if (!crypto)
        {
            string sess = marketSession.Trim().ToLowerInvariant();
            if (!MarketChannel.IncludesSession(sess)) return;
            // 扩展时段跨周期按实际成交价开柱。
            bool isExtended = sess is "pre_market" or "after_hours" or "overnight";
            _klineChart.ApplyLivePrice(px, sec, allowNewBar: allowNewBar && (isExtended || sess is "open" or "regular"), quoteTsSec: quoteTsSec, gapOpen: isExtended);
            return;
        }
        _klineChart.ApplyLivePrice(px, sec, allowNewBar: allowNewBar, quoteTsSec: quoteTsSec, gapOpen: false);
    }

    /// <summary>定时静默校准 K 线（保留本地实时柱、保持当前缩放视口，绝不把实时价打回历史旧柱）。</summary>
    private async Task SyncKlinesSilentAsync()
    {
        if (Seconds) { await LoadSecondsAsync(); return; }
        if (_klineSyncInFlight) return;
        _klineSyncInFlight = true;
        _lastKlineSyncUtc = DateTime.UtcNow;
        try
        {
            int seq = _klineSeq;
            string m = _market, s = _symbol, iv = _interval;
            var res = await _host.Api.GetAsync(Channel.CandleUrl(s, iv), suppressAuthEvent: true, timeoutSec: iv == "1d" ? 45 : 20);
            if (!res.Ok || seq != _klineSeq || m != _market || s != _symbol || iv != _interval) return;
            var ko = res.Data.GetObj("klines");
            if (ko.ValueKind != JsonValueKind.Object) ko = res.Data;
            if (!Channel.AcceptsCandles(res.Data, s, iv)) return;
            var bars = DesktopCacheService.ParseChart(ko);
            if (bars.Count == 0) return;
            DesktopCacheService.Set(Channel.CandleKey(s, iv), res.Data);
            ApplyHistory(bars, ko);
            SyncAnalysisLayout();
        }
        catch { }
        finally { _klineSyncInFlight = false; }
    }

    private void ScheduleWsFlush()
    {
        if (Interlocked.Exchange(ref _wsUiFlushScheduled, 1) != 0) return;
        Dispatcher.UIThread.Post(() =>
        {
            Interlocked.Exchange(ref _wsUiFlushScheduled, 0);
            if (!IsVisible || _market != "crypto" || !_cryptoWs.IsConnected) return;
            // 盘口中间价不是成交价，不能用它更新最新成交或 K 线。
            var tick = Interlocked.Exchange(ref _pendingWsBar, null);
            if (Seconds && SpotSeconds && tick != null && tick.Symbol == _symbol && tick.Interval == "1s"
                && tick.Ms >= tick.Bar.Ts * 1000 && tick.Ms <= QuoteDisplay.LatestDisplayMs)
                PushSecond(tick.Bar);
            if (tick != null && tick.Symbol == _symbol && tick.Interval == _interval && Channel.Product == "spot"
                && tick.Ms >= tick.Bar.Ts * 1000 && tick.Ms >= _lastPrint.Ms && tick.Ms <= QuoteDisplay.LatestDisplayMs)
            {
                if (_klineChart.HasCandles) _klineChart.UpdateLastBar(tick.Bar);
                ShowMarketPrice(tick.Bar.Close, tick.Ms, null, "binance_spot", "open");
            }
            var trade = Interlocked.Exchange(ref _pendingTrade, null);
            if (trade != null && trade.Symbol == _symbol && Channel.Product == "spot" && trade.TimeMs >= _lastPrint.Ms)
            {
                ShowMarketPrice(trade.Price, trade.TimeMs, null, "binance_spot", "open");
            }
            var snap = Interlocked.Exchange(ref _pendingWsBook, null);
            if (snap != null && snap.Symbol == _symbol && snap.Venue == $"{Channel.Venue}_{Channel.Product}")
            {
                int perSide = ComputeOptimalBookSideLevels();
                bool first = !_depthAvailable;
                _showL1 = false;
                _depthAvailable = true;
                if (Channel.Product == "spot") _depthUnit = _symbol[..^4];
                else if (_depthUnit.Length == 0) _depthUnit = "单位未知";
                // 推送的卖盘从远到近，买盘从近到远。只复制可见档位。
                var asks = new List<(double, double?)>(Math.Min(perSide, snap.Asks.Count));
                var bids = new List<(double, double?)>(Math.Min(perSide, snap.Bids.Count));
                for (int i = 0; i < perSide && i < snap.Asks.Count; i++)
                {
                    var level = snap.Asks[^(i + 1)];
                    asks.Add((level.Price, level.Qty));
                }
                for (int i = 0; i < perSide && i < snap.Bids.Count; i++)
                {
                    var level = snap.Bids[i];
                    bids.Add((level.Price, level.Qty));
                }
                var depth = new QuoteDisplay.Depth(asks, bids, true, _depthUnit);
                if (first)
                {
                    _gridBook.SetColumnHeaders("档位", "价格", depth.QuantityTitle);
                    SyncBookPaneVisibility();
                }
                RenderDepth(depth);
                if (!AccountRoute) _sourceName.Text = Channel.Label + " · 二级深度";
                _txtSpread.Text = $"推送 · {QuoteDisplay.SpreadText(snap.SpreadBps)}";
            }
        }, DispatcherPriority.Render);
    }

    private void ShowChange(double? change)
    {
        _txtChg.Text = QuoteDisplay.Change(change);
        _txtLastPx.Foreground = _txtChg.Foreground = UiFactory.ResBrush(change switch
        {
            > 0 => "GainBrush", < 0 => "LossBrush", _ => "TextPrimaryBrush",
        });
    }

    private DateTime _nextFullBook, _nextPositions;
    private async Task FastPollBookAsync()
    {
        if (!UiActivityGate.IsHostShown(this)) return;
        // 秒线加速仅拉取公开行情，维持账户和持仓原有刷新节奏。
        bool sampleOnly = Seconds && !SpotSeconds && DateTime.UtcNow < _nextFullBook;
        if (sampleOnly && !_host.PublicStreamsEnabled) return;
        if (!Seconds || DateTime.UtcNow >= _nextPositions)
        {
            _nextPositions = DateTime.UtcNow.AddMilliseconds(1400);
            _ = RefreshPositionsAsync();
        }
        if (_liveQuoteMs > 0 && !FreshLiveQuote)
        {
            _liveQuoteMs = 0;
            if (_mode == "live") _orderContextVersion++;
            ApplyModeVisuals();
        }
        // 左侧自选列表每 2.5s 自动实时刷新全部标的报价与涨跌幅
        if ((DateTime.UtcNow - _lastWatchQuotePollUtc).TotalSeconds >= 2.5 && !_watchQuotePollInFlight)
        {
            _lastWatchQuotePollUtc = DateTime.UtcNow;
            _ = RefreshWatchQuotesAsync(_market);
        }
        // K 线定时校准：WS 在线 60s 一次，轮询模式 15s 一次
        double syncEvery = Seconds ? 12 : _market == "crypto" && Channel.Product == "spot" && _cryptoWs.IsConnected ? 60 : 15;
        if ((DateTime.UtcNow - _lastKlineSyncUtc).TotalSeconds >= syncEvery)
            _ = SyncKlinesSilentAsync();
        int version = _orderContextVersion;
        if (_pollVersion == version) return;
        if ((!Seconds || SpotSeconds) && _cryptoWs.IsConnected && DateTime.UtcNow - _lastTradePollUtc < TimeSpan.FromSeconds(5)) return;
        if (!sampleOnly)
        {
            _lastTradePollUtc = DateTime.UtcNow;
            _nextFullBook = _lastTradePollUtc.AddMilliseconds(1400);
        }
        _pollVersion = version;
        var initialBook = _lastBook;
        try
        {
            string m = _market, s = _symbol;
            // 首次只取嘉信双边报价，不等待分钟历史，也不触发模拟撮合。
            bool initial = Channel.SupportsOptions && initialBook.ValueKind != JsonValueKind.Object && _mode == "paper";
            string path = sampleOnly && Channel.SupportsOptions ? (Channel with { Explicit = true }).BookUrl(s) + "&quotes_only=1&force=1"
                : sampleOnly ? Channel.BookUrl(s) + "&quotes_only=1" : initial ? (Channel with { Explicit = true }).BookUrl(s) + "&quotes_only=1"
                                  : Channel.BookUrl(s) + (AccountRoute ? $"&mode={_mode}" : "&quotes_only=1");
            var res = await _host.Api.GetAsync(path, suppressAuthEvent: true, timeoutSec: initial ? 5 : 12);
            if (version != _orderContextVersion || m != _market || s != _symbol) return;
            if (sampleOnly)
            {
                if (Seconds && _host.PublicStreamsEnabled && res.Ok && !res.FromCache && Channel.TryBook(res.Data, s, out var sample))
                    CollectSeconds(sample);
                return;
            }
            if (m == "tradfi" && Channel.Venue != "schwab") HomeView.DisplayLatency(_latDot, _latText, res.Ok ? res.LatencyMs : -1, false, true);
            if (!res.Ok || !Channel.TryBook(res.Data, s, out var book))
            {
                if (_lastBook.Equals(initialBook)) ClearSourceQuote();
                return;
            }
            if (res.Data.TryProp("account", out _) || res.Data.TryProp("account_source", out _))
            {
                UpdatePaperAccount(res.Data);
                RenderAccount();
                if (PositionSource == "manual") RenderBlotter();
            }
            ApplyBookQuote(book, res.Data, res.FromCache);
        }
        catch { if (!sampleOnly && version == _orderContextVersion && _lastBook.Equals(initialBook)) ClearSourceQuote(); }
        finally { if (_pollVersion == version) _pollVersion = -1; }
    }

    private void ClearSourceQuote()
    {
        _referenceOnly = true;
        RenderBookAndTicks(_lastBook, default, true);
        if (_showL1) _l1LastPx.Text = QuoteDisplay.Price(_lastPrint.Px);
    }

    private async Task LoadKlinesOnlyAsync(string iv, int limit = 1000)
    {
        int seq = _klineSeq;
        string m = _market, s = _symbol;
        if (iv.EndsWith('s')) { await LoadSecondsAsync(); return; }
        string ck = Channel.CandleKey(s, iv);
        bool showedCache = false;
        if (DesktopCacheService.TryGet(ck, out var cachedKo, out var savedUtc) && Channel.AcceptsCandles(cachedKo, s, iv))
        {
            var cko = cachedKo.GetObj("klines");
            if (cko.ValueKind != JsonValueKind.Object) cko = cachedKo;
            var cbars = DesktopCacheService.ChartBars(ck, cachedKo, cko);
            if (cbars.Count > 0)
            {
                _klineChart.IntervalLabel = iv;
                ApplyHistory(cbars, cko, DesktopCacheService.FormatAgeBadge(savedUtc));
                SyncAnalysisLayout();
                showedCache = true;
            }
        }
        if (!showedCache && !_klineChart.HasCandles)
            _klineChart.SetLoading(true, LocaleService.T($"正在切换 {s} · {iv} K 线…", $"Loading {s} · {iv} K-Line..."));

        if (iv != "1d" && _host.PublicStreamsEnabled && showedCache && DesktopCacheService.IsFresh(ck, TimeSpan.FromSeconds(4))) return;
        var res = await _host.Api.GetAsync(Channel.CandleUrl(s, iv, limit), timeoutSec: iv == "1d" ? 45 : 20);
        if (seq != _klineSeq || ck != Channel.CandleKey(s, iv)) return;
        var ko = res.Data.GetObj("klines");
        var bars = res.Ok && Channel.AcceptsCandles(res.Data, s, iv) ? DesktopCacheService.ParseChart(ko) : [];
        if (bars.Count == 0)
        {
            _klineChart.SetLoading(false);
            if (!showedCache && !_klineChart.HasCandles) _txtKlineSrc.Text = $"{iv} · 暂无行情";
            return;
        }
        DesktopCacheService.Set(ck, res.Data);
        _klineChart.IntervalLabel = iv;
        ApplyHistory(bars, ko);
        SyncAnalysisLayout();
        if (!LocaleService.IsDefaultChinese) LocaleService.ApplyToTree(this);
    }

    public async Task RefreshAsync(bool silent = false)
    {
        _ = RefreshPositionsAsync();
        int seq = ++_snapSeq;
        _paperLoading = AccountRoute && _mode == "paper" && PaperAccount.ValueKind != JsonValueKind.Object;
        if (_paperLoading && PositionSource == "manual") RenderBlotter();
        string m = _market, s = _symbol, iv = _interval, md = _mode;
        string snapKey = Channel.SnapshotKey(s, iv, md);
        bool showedCache = false;
        if (_lastSnapshot.ValueKind != JsonValueKind.Object && DesktopCacheService.TryGet(snapKey, out var cSnap, out var cUtc) && MatchesSnapshot(cSnap))
        {
            ApplyTerminalSnapshot(cSnap, resetViewport: true, ageBadge: DesktopCacheService.FormatAgeBadge(cUtc));
            showedCache = true;
        }

        var initialBook = _lastBook;
        var res = await _host.Api.GetSwrAsync(
            Channel.SnapshotUrl(s, SnapshotPeriod, AccountRoute ? md : null),
            TimeSpan.FromSeconds(8),
            forceNetwork: !silent,
            suppressAuthEvent: silent);
        if (seq != _snapSeq || m != _market || s != _symbol || md != _mode || iv != _interval || snapKey != Channel.SnapshotKey(s, iv, md)) return;
        _paperLoading = false;
        if (!res.Ok || !MatchesSnapshot(res.Data))
        {
            if (PositionSource == "manual") RenderBlotter();
            _klineChart.SetLoading(false);
            if (_lastBook.Equals(initialBook)) ClearSourceQuote();
            if (!showedCache && !_klineChart.HasCandles) _txtKlineSrc.Text = $"{Channel.Label} · 未获取快照";
            return;
        }

        if (!res.FromCache) DesktopCacheService.Set(snapKey, res.Data);
        _ = RefreshWatchQuotesAsync(m);
        ApplyTerminalSnapshot(res.Data, resetViewport: !silent && !showedCache, ageBadge: res.FromCache ? "缓存" : null);
        if (!LocaleService.IsDefaultChinese) LocaleService.ApplyToTree(this);
    }

    private bool MatchesSnapshot(JsonElement data) => Channel.MatchesSnapshot(data, _symbol, SnapshotPeriod, _mode);

    private void ApplyTerminalSnapshot(JsonElement snapData, bool resetViewport, string? ageBadge = null)
    {
        if (!MatchesSnapshot(snapData)) return;
        _lastSnapshot = snapData;
        if (ageBadge is null) UpdatePaperAccount(snapData);

        var ko = snapData.GetObj("klines");
        if (ko.ValueKind != JsonValueKind.Object && !Channel.Explicit) ko = snapData;
        if (Seconds && Channel.IsEquity && Channel.AcceptsCandles(snapData, _symbol, "1m"))
            ShowMinuteReference(snapData);
        bool historyMatches = !Seconds && Channel.AcceptsCandles(snapData, _symbol, _interval);
        var bars = historyMatches ? DesktopCacheService.ParseChart(ko) : [];
        if (bars.Count > 0)
        {
            if (string.IsNullOrEmpty(ageBadge) && ko.ValueKind == JsonValueKind.Object)
                DesktopCacheService.Set(Channel.CandleKey(_symbol, _interval), ko);
            _klineChart.IntervalLabel = _interval;
            ApplyHistory(bars, ko, ageBadge);
        }
        else if (!Seconds && !_klineChart.HasCandles)
        {
            _klineChart.SetLoading(false);
            _txtKlineSrc.Text = $"{Channel.Label} · 历史行情不可用";
            if (Channel.Explicit) _klineChart.SetCandles([]);
        }

        if (Channel.TryBook(snapData, _symbol, out var book))
            ApplyBookQuote(book, snapData, !string.IsNullOrEmpty(ageBadge));
        else if (string.IsNullOrEmpty(ageBadge)) ClearSourceQuote();
        RenderAccount();
        RenderBlotter();
    }

    // 顶部资金跟随下单模式。只读持仓不提供下单可用额。
    private void RenderAccount()
    {
        var account = PaperAccount;
        double? cash = account.GetDouble("cash_available", "cash_total", "cash");
        double? equity = account.GetDouble("equity");
        _lastAcctCash = cash ?? 0;
        string Value(double? amount) => _market == "crypto" ? amount.HasValue ? $"{amount:N2} USDT" : "—" : JsonExt.FmtUsd(amount);
        _txtAcctSum.Text = !AccountRoute ? $"只读行情 · {Channel.Label} · 无关联交易账户"
            : _mode == "live" ? "实盘 · 请在券商端核对余额"
            : _host.PrivacyMasked ? "模拟 · 已隐匿" : $"模拟 · 可用 {Value(cash)} · 净值 {Value(equity)}";
    }



    private void RenderBookAndTicks(JsonElement book, JsonElement root, bool cached = false)
    {
        bool accepted = Channel.AcceptsBook(book, _symbol);
        bool hadLive = _mode == "live" && CanSubmit;
        _liveQuoteMs = accepted && !cached && !QuoteDisplay.IsOffline(book) ? Channel.LiveQuoteTime(book, _symbol) : 0;
        if (!cached && root.GetObj("live_safety") is { ValueKind: JsonValueKind.Object } safety)
            _liveGate = safety;
        else if (_liveQuoteMs > 0) _liveGate = default;
        if (hadLive && !CanSubmit) _orderContextVersion++;
        if (!accepted)
        {
            if (_market == "crypto" && _cryptoWs.IsConnected && _depthAvailable)
            {
                _gridTicks.Clear();
                ApplyModeVisuals();
                return;
            }
            _gridBook.Clear();
            _gridBook.EmptyText = "当前来源暂无有效报价";
            _gridTicks.Clear();
            _gridTicks.EmptyText = "暂无成交数据";
            _depthAvailable = _showL1 = false;
            _canPlot = false;
            _depthUnit = "";
            _profile.Update(null, "");
            UpdateSourceFacts(default, false);
            _lastL1Ask = _lastL1Bid = _lastL1Mid = _lastOrderRefPx = 0;
            _btnTabTicks.Content = "成交";
            _txtSpread.Text = "无报价";
            _feedDot.Fill = UiFactory.ResBrush("WarnBrush");
            if (book.ValueKind == JsonValueKind.Object) _referenceOnly = true;
            ApplyModeVisuals();
            SyncBookPaneVisibility();
            return;
        }
        var levels = QuoteDisplay.ReadDepth(book, ComputeOptimalBookSideLevels());
        _showL1 = Channel.IsEquity && !levels.IsL2;
        bool streaming = !Channel.IsEquity && _cryptoWs.IsConnected && _depthAvailable;
        if (!streaming)
        {
            _depthAvailable = levels.IsL2;
            _canPlot = false;
        }
        if (streaming && levels.Unit.Length > 0 && levels.Unit != _depthUnit)
            _gridBook.SetColumnHeaders("档位", "价格", levels.QuantityTitle);
        if (!streaming || levels.Unit.Length > 0) _depthUnit = levels.Unit;
        UpdateSourceFacts(book, cached);
        string source = book.GetStr("feed_source");
        bool offline = QuoteDisplay.IsOffline(book);
        _referenceOnly = cached || offline || source is "yahoo_l1_proxy" or "schwab_l1_reference";
        _feedDot.Fill = UiFactory.ResBrush(!streaming && _referenceOnly ? "WarnBrush" : "GainBrush");
        ApplyModeVisuals();
        double? spread = levels.Spread ?? book.GetDouble("spread_bps");
        if (!streaming) _txtSpread.Text = cached ? "缓存快照" : $"点差 {QuoteDisplay.SpreadText(spread)}";
        ToolTip.SetTip(_txtSpread, QuoteDisplay.ContractNote(book) ?? $"{Channel.Label} · {QuoteDisplay.QuoteTime(book)}");
        if (_showL1)
        {
            _gridBook.Clear();
            double ask = levels.Ask, bid = levels.Bid;
            double? askSz = levels.Asks.FirstOrDefault().Size, bidSz = levels.Bids.FirstOrDefault().Size;
            double last = QuoteDisplay.LastTrade(book) ?? 0;
            string exchange = book.GetStrOr("exchange", "美股");
            _l1Exch.Text = source switch
            {
                "schwab_l1_live" => $"嘉信 · {exchange} · NBBO",
                "ibkr_l1" => "盈透证券 · 一级报价",
                "moomoo_opend" => "富途 · 最优一档",
                "schwab_l1_reference" => "嘉信 · 参考报价",
                "yahoo_l1_proxy" => $"{exchange} · 参考报价",
                _ => $"{exchange} · L1",
            };
            _l1Sess.Text = cached ? "缓存快照" : offline ? "离线参考" : book.GetStr("market_session") switch
            {
                "closed" => "休市",
                "maintenance" => "清算维护",
                "overnight" => "夜盘",
                "after_hours" => "盘后",
                "pre_market" => "盘前",
                "open" or "regular" => "盘中",
                "offline" => "离线参考",
                _ => "待更新",
            };
            bool current = !cached && !offline && source == "schwab_l1_live"
                && book.GetStr("market_session") is "open" or "regular" or "overnight" or "pre_market" or "after_hours";
            _l1Sess.Foreground = _feedDot.Fill = UiFactory.ResBrush(current ? "GainBrush" : "WarnBrush");
            _l1SessBadge.Background = UiFactory.ResBrush(current ? "GainBgBrush" : "WarnBgBrush");
            if (!cached && !offline && _lastL1Mid > 0 && last > 0 && last != _lastL1Mid && _panelUsL1.IsEffectivelyVisible
                && MotionEngine.Enabled)
            {
                _pricePulse.Background = UiFactory.ResBrush(last > _lastL1Mid ? "GainBrush" : "LossBrush");
                _ = new Animation
                {
                    Duration = TimeSpan.FromMilliseconds(320),
                    Children =
                    {
                        new KeyFrame { Cue = new Cue(0), Setters = { new Setter(OpacityProperty, 0.24) } },
                        new KeyFrame { Cue = new Cue(1), Setters = { new Setter(OpacityProperty, 0.0) } },
                    },
                }.RunAsync(_pricePulse);
            }
            _lastL1Ask = ask; _lastL1Bid = bid; _lastL1Mid = last;
            _l1AskPx.Text = QuoteDisplay.Price(ask);
            _l1BidPx.Text = QuoteDisplay.Price(bid);
            _l1AskSz.Text = $"{QuoteDisplay.Quantity(askSz)} 股";
            _l1BidSz.Text = $"{QuoteDisplay.Quantity(bidSz)} 股";
            _l1Balance.Update(bidSz, askSz);
            _l1LastPx.Text = QuoteDisplay.Price(last);
            var ds = book.GetObj("day_stats");
            _l1Open.Text = QuoteDisplay.Price(ds.GetDouble("open"));
            _l1High.Text = QuoteDisplay.Price(ds.GetDouble("high"));
            _l1Low.Text = QuoteDisplay.Price(ds.GetDouble("low"));
            double? vol = ds.GetDouble("volume");
            _l1Vol.Text = vol switch { null => "—", >= 1e6 => $"{vol / 1e6:F2}M", >= 1e3 => $"{vol / 1e3:F1}K", _ => $"{vol:N0}" };
            _l1Time.Text = $"报价 · {QuoteDisplay.QuoteTime(book)}";
        }
        else if (!streaming && levels.IsL2)
        {
            _lastL1Ask = _lastL1Bid = _lastL1Mid = 0;
            _gridBook.SetColumnHeaders("档位", "价格", levels.QuantityTitle);
            _gridBook.EmptyText = "当前来源暂无有效档位";
            RenderDepth(levels);
        }
        else if (!streaming)
        {
            _gridBook.Clear();
            _gridBook.EmptyText = "等待交易所推送深度";
        }
        bool bars = book.GetStr("tape_mode") == "bar_tape_1m";
        _btnTabTicks.Content = bars ? "分钟" : book.GetStr("tape_mode") == "tick_live" ? "逐笔" : "成交";
        _gridTicks.EmptyText = book.GetStr("tape_mode") == "unavailable" ? "此来源未提供成交明细" : "暂无成交记录";
        _gridTicks.SetColumnHeaders("时间", bars ? "分钟" : "方向", "价格", levels.QuantityTitle);
        _gridTicks.SetRows(QuoteDisplay.ReadTrades(book, root, 30),
            r => [r.Time, r.Side, r.Price, r.Qty], r => (0, r.Direction));
        SyncBookPaneVisibility();
    }

    private void SetBlotterTab(string tab)
    {
        if (_blotterTab == tab) return;
        _blotterTab = tab;
        UiFactory.SetExclusiveClass(_btnBPos, "flat-tab-active", "flat-tab", tab == "pos");
        UiFactory.SetExclusiveClass(_btnBOrd, "flat-tab-active", "flat-tab", tab == "ord");
        UiFactory.SetExclusiveClass(_btnBFill, "flat-tab-active", "flat-tab", tab == "fill");
        RenderBlotter();
        if (MotionEngine.Enabled) MotionEngine.PlayTabCrossFade(_gridBlotter, 0);
    }

    private void RenderBlotter()
    {
        bool manual = PositionSource == "manual";
        _btnBOrd.IsVisible = _btnBFill.IsVisible = _paperActions.IsVisible = CanManagePaper;
        _paperActions.Children[0].IsVisible = _blotterTab == "ord";
        _paperActions.Children[1].IsVisible = _blotterTab == "pos";
        if (_blotterTab == "pos") _gridBlotter.SetColumnHeaders("代码", "持仓数量", "开仓均价",
            PositionSource == "quant" && _market == "crypto" ? "名义价值" : "当前市值", "未实现盈亏");
        var acct = manual ? PaperAccount : _remotePositions;
        _gridBlotter.EmptyText = !AccountRoute ? "行情只读，不显示其他账户的持仓与委托"
            : _host.PrivacyMasked ? "账户信息已隐匿"
            : _positionsLoading || manual && _paperLoading && acct.ValueKind != JsonValueKind.Object ? "读取中"
            : acct.ValueKind != JsonValueKind.Object ? "快照不可用"
            : _blotterTab == "pos" ? "当前无持仓" : "暂无记录";
        if (!AccountRoute || _host.PrivacyMasked || acct.ValueKind != JsonValueKind.Object)
        {
            Avalonia.Automation.AutomationProperties.SetName(_gridBlotter, LocaleService.Tr(_gridBlotter.EmptyText));
            _gridBlotter.Clear();
            return;
        }
        var rows = new List<BlotterRow>();
        if (_blotterTab == "pos") ReadPositionRows(acct, rows);
        else if (_blotterTab == "ord")
        {
            _gridBlotter.SetColumnHeaders("代码", "方向", "类型", "委托价 / 金额", "状态");
            foreach (var o in acct.GetArr("open_orders"))
                rows.Add(new(o.GetStr("symbol"), o.GetStr("side"), o.GetStr("order_type"), $"{JsonExt.FmtPx(o.GetDouble("limit_price"))} / {JsonExt.FmtUsd(o.GetDouble("amount_usd"))}", o.GetStr("status"), o.GetStr("id", "order_id")));
        }
        else
        {
            _gridBlotter.SetColumnHeaders("代码", "方向", "成交数量", "成交均价", "时间");
            foreach (var f in acct.GetArr("fills").Take(30))
                rows.Add(new(f.GetStr("symbol"), f.GetStr("side"), JsonExt.FmtNum(f.GetDouble("qty", "quantity"), 5), JsonExt.FmtPx(f.GetDouble("price")), f.GetStr("time", "timestamp")));
        }
        _gridBlotter.SetRows(rows, r => [r.C1, r.C2, r.C3, r.C4, r.C5]);
        string label = _blotterTab switch { "ord" => "活动挂单", "fill" => "成交历史", _ => "持仓" };
        Avalonia.Automation.AutomationProperties.SetName(_gridBlotter, rows.Count == 0
            ? LocaleService.Tr(_gridBlotter.EmptyText) : $"{LocaleService.Tr(label)} · {rows.Count}");
    }

    private sealed record OrderDraft(int Version, string Market, string Symbol, string Side, string Mode,
        string Type, string Unit, double Amount, double? Limit)
    {
        public object Request(bool submit) => new
        {
            market = Market, symbol = Symbol, side = Side, mode = Mode,
            venue = Market == "crypto" ? "binance" : "schwab", product_type = Market == "crypto" ? "spot" : "equity",
            order_type = Type, size_mode = Unit,
            amount = Amount, limit_price = Limit, tif = "GTC", post_only = false, reduce_only = false,
            stop_loss_price = (double?)null, take_profit_price = (double?)null,
            fast_order = submit && Mode == "paper", live_confirmed = submit && Mode == "live",
            confirm_symbol = submit && Mode == "live" ? Symbol : "",
        };
    }

    private OrderDraft? ReadOrder(bool warn = true)
    {
        OrderDraft? Reject(string reason)
        {
            if (warn) ShowOrderMsg(reason);
            return null;
        }
        static bool Positive(string? raw, out double value) =>
            double.TryParse(raw?.Trim(), System.Globalization.NumberStyles.AllowDecimalPoint, null, out value)
            && double.IsFinite(value) && value > 0;

        string type = _limitSelected ? "LIMIT" : "MARKET";
        string unit = UiFactory.GetComboTag(_cmbSizeMode);
        if (_market == "crypto" && _mode == "live" && type != "LIMIT") return Reject("币安现货实盘仅支持限价单");
        if (!CanSubmit) return Reject(_mode == "live" ? "请核实实盘授权和实时双边报价" : "请切换至已连接的账户渠道");
        if (type is not ("MARKET" or "LIMIT") || unit.Length == 0) return Reject("请选择单型和定仓单位");
        if (_mode == "live" && unit != "asset" && unit != (_market == "crypto" ? "usdt" : "usd")) return Reject("实盘仅支持按金额或数量下单");
        if (!Positive(_txtUsd.Text, out double amount)) return Reject("请输入有效委托量");
        if (unit == "nav_pct" && amount > 100) return Reject("净值占比不能超过 100%");
        if (unit == "risk_r" && amount > 10) return Reject("风险比例不能超过 10%");
        double? limit = null;
        if (type == "LIMIT")
        {
            if (!Positive(_txtLimitPx.Text, out double price)) return Reject("请输入有效限价");
            if (_mode == "live" && _market == "tradfi" && price != Math.Round(price, price < 1 ? 4 : 2))
                return Reject("实盘限价小于 1 美元最多 4 位小数，其他价格最多 2 位。");
            limit = price;
        }
        return new(_orderContextVersion, _market, _symbol, _side, _mode, type, unit, amount, limit);
    }

    private async Task PreviewOrderAsync()
    {
        if (_submitting || ReadOrder() is not { } draft) return;
        int version = ++_previewVersion;
        var res = await _host.Api.PostAsync("/api/terminal/order-preview", draft.Request(false));
        if (version != _previewVersion || draft != ReadOrder(false)) return;
        var data = res.Data;
        if (!res.Ok || !data.GetBool("ok")) { ShowOrderMsg($"预检失败，{res.Error}"); return; }
        var warnings = data.GetArr("warnings").Where(w => w.ValueKind == JsonValueKind.String).Select(w => w.GetString());
        string unit = draft.Market == "crypto" ? "USDT" : "USD";
        string preview = $"预估数量 {data.GetNum("qty"):0.######} · 冲击 {data.GetNum("est_impact_bps"):F2} bp · 费用 {data.GetNum("est_fee_usd"):F3} {unit}";
        if (draft.Mode == "paper") preview += $" · 集中度 {data.GetNum("post_trade_concentration_pct"):F1}%";
        ShowOrderMsg(_host.PrivacyMasked ? "预检结果已隐匿" : string.Join("\n", warnings.Prepend(preview)));
    }

    private async Task SubmitOrderAsync()
    {
        if (_submitting || ReadOrder() is not { } draft) return;
        _submitting = true;
        _previewVersion++;
        UpdateSubmitButton();
        try
        {
            await ConfirmAndSubmitAsync(draft);
        }
        finally
        {
            _submitting = false;
            UpdateSubmitButton();
        }
    }

    private async Task ConfirmAndSubmitAsync(OrderDraft draft)
    {
        var (_, market, symbol, side, mode, type, unit, amount, limit) = draft;
        string action = side == "BUY" ? "买入" : "卖出";
        if (mode == "live")
        {
            string size = unit == "asset" ? $"{amount} 股" : $"{amount} 美元";
            string price = limit.HasValue ? $"限价 {limit} 美元" : "按提交时对手价发限价单";
            string summary = $"美股 · {action} {symbol} · {size}\n{price} · GTC";
            if (market == "crypto")
            {
                string asset = unit == "asset" ? ExtractCryptoBaseAsset() : "USDT";
                summary = $"{LocaleService.Tr(Channel.Label)} · {LocaleService.Tr(action)} {symbol} · {amount} {asset}\n{LocaleService.Tr("限价")} {limit} USDT · GTC";
            }
            string? typed = await PrismDialog.ShowPromptAsync("实盘下单二次确认", summary, $"请输入 {symbol} 确认",
                PrismDialogTone.Danger, "确认实盘下单", "取消",
                s => string.Equals(s, symbol, StringComparison.OrdinalIgnoreCase) ? null : $"请输入准确的 {symbol}");
            if (!string.Equals(typed, symbol, StringComparison.OrdinalIgnoreCase)) { ShowOrderMsg("已取消"); return; }
            if (draft != ReadOrder(false))
            {
                ShowOrderMsg("委托、报价或授权已变更，原确认已取消，请重新核对。");
                return;
            }
        }

        ShowOrderMsg("提交中…");
        long noticeSession = DesktopCacheService.SessionVersion;
        var res = await _host.Api.PostAsync("/api/terminal/order", draft.Request(true));
        if (noticeSession != DesktopCacheService.SessionVersion || _host.PrivacyMasked) return;
        bool reconciled = mode == "live" && res.StatusCode == 409 && res.Data.GetStr("code") == "ORDER_RECONCILED"
            && !string.IsNullOrWhiteSpace(res.Data.GetStr("order_id"));
        if (reconciled || (res.Ok && res.Data.GetBool("ok")))
        {
            string message = reconciled ? $"{symbol} 原订单已对账，未重复提交。"
                : $"{(mode == "live" ? "实盘" : "模拟")}已提交 {action} {symbol}";
            ShowOrderMsg(message);
            _host.PushAlert(mode == "live" ? "实盘委托" : "模拟盘委托", message, "trade", "ok");
            if (market == _market && symbol == _symbol && mode == _mode) await RefreshAsync(false);
            return;
        }

        string error = string.IsNullOrWhiteSpace(res.Error) ? res.Data.GetStr("error", "message") : res.Error;
        string result = res.StatusCode == 0 || res.StatusCode >= 500 || res.Ok
            ? $"{symbol} 未收到有效回执，请先核对订单。"
            : $"{symbol} 委托未受理，{error}";
        ShowOrderMsg(result);
        _host.PushAlert(mode == "live" ? "实盘委托" : "模拟盘委托",
            $"{symbol} {action} · " + (res.StatusCode == 0 || res.StatusCode >= 500 || res.Ok ? "回执待核实" : "委托未受理"), "trade", "error");
    }

    private async Task CancelSelectedOrderAsync()
    {
        if (!CanManagePaper || _blotterTab != "ord" || _gridBlotter.SelectedItem is not BlotterRow r || string.IsNullOrEmpty(r.OrderId))
        {
            _host.Notify("请在模拟盘的活动挂单中选中一条记录", true);
            return;
        }
        long noticeSession = DesktopCacheService.SessionVersion;
        var res = await _host.Api.PostAsync("/api/terminal/cancel", new { market = _market, symbol = r.C1, mode = _mode, order_id = r.OrderId });
        if (noticeSession != DesktopCacheService.SessionVersion || _host.PrivacyMasked) return;
        _host.PushAlert("模拟盘撤单", $"{r.C1} · " + (res.Ok ? "已撤单" : "请核对撤单结果"), "trade", res.Ok ? "ok" : "error");
        await RefreshAsync(false);
    }

    private async Task FlattenCurrentAsync()
    {
        if (!CanManagePaper) return;
        var context = (_orderContextVersion, _market, _symbol, _mode);
        bool ok = await PrismDialog.ShowConfirmAsync("模拟盘平仓", $"确认平掉 {_symbol} 全部模拟持仓？", PrismDialogTone.Danger, "确认平仓");
        if (!ok || context != (_orderContextVersion, _market, _symbol, _mode)) return;
        long noticeSession = DesktopCacheService.SessionVersion;
        var res = await _host.Api.PostAsync("/api/terminal/flatten", new { market = context._market, symbol = context._symbol, mode = context._mode });
        if (noticeSession != DesktopCacheService.SessionVersion || _host.PrivacyMasked) return;
        _host.PushAlert("模拟盘平仓", $"{context._symbol} · " + (res.Ok ? "已平仓" : "请核对平仓结果"), "trade", res.Ok ? "ok" : "error");
        await RefreshAsync(false);
    }

    private async Task ResetPaperAsync()
    {
        if (!CanManagePaper) return;
        var context = (_orderContextVersion, _market, _symbol, _mode);
        bool ok = await PrismDialog.ShowConfirmAsync("重置模拟盘", $"确认重置{(_market == "crypto" ? "加密" : "美股")}模拟盘至初始资金？", PrismDialogTone.Warning, "确认重置");
        if (!ok || context != (_orderContextVersion, _market, _symbol, _mode)) return;
        var res = await _host.Api.PostAsync("/api/terminal/reset-paper", new { market = context._market, symbol = context._symbol });
        _host.Notify(res.Ok ? "模拟盘已重置" : res.Error, !res.Ok);
        await RefreshAsync(false);
    }

    private async Task RefreshWatchQuotesAsync(string market)
    {
        if (_watchQuotePollInFlight) return;
        int epoch = _quoteEpoch;
        _watchQuotePollInFlight = true;
        try
        {
            var batch = await QuoteBatch.WatchlistAsync(_host, market, TimeSpan.Zero, _watchQuotes.Keys, _symbol);
            if (epoch != _quoteEpoch || market != _market) return;
            foreach (var (symbol, q) in batch.Quotes)
            {
                if (q.Px <= 0) continue;
                if (symbol == _symbol)
                {
                    ApplyWatchQuote(q.Px, q.Pct, batch.Times.GetValueOrDefault(symbol));
                    continue;
                }
                SetWatchPrice(symbol, q.Px, q.Pct);
            }
        }
        finally { if (epoch == _quoteEpoch) _watchQuotePollInFlight = false; }
    }

    private void ShowOrderMsg(string msg)
    {
        _txtOrderMsg.Text = msg;
        _txtOrderMsg.IsVisible = !string.IsNullOrWhiteSpace(msg);
        if (_txtOrderMsg.Parent is ScrollViewer receipt) receipt.Offset = default;
    }

    private void OnWatchlistChanged(string market)
    {
        if (market == _market) Dispatcher.UIThread.Post(RefreshWatchItems);
    }

    private void OnPrivacyMaskChanged(bool masked)
    {
        ClearPositionSource();
        RenderAccount();
        RenderBlotter();
        if (masked) ShowOrderMsg("");
        else _ = RefreshPositionsAsync();
    }

    public void Dispose()
    {
        _orderContextVersion++;
        ClearPositionSource();
        _host.AccountChanged -= ResetOrderContext;
        _host.ChannelChanged -= OnChannelChanged;
        WatchlistService.WatchlistChanged -= OnWatchlistChanged;
        _host.PrivacyMaskChanged -= OnPrivacyMaskChanged;
        _fastPollTimer.Stop();
        try { _cryptoWs.Dispose(); } catch { }
    }
}

