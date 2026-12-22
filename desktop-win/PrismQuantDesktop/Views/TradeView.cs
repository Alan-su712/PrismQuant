using System.Text.Json;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Controls.Primitives;
using Avalonia.Input;
using Avalonia.Interactivity;
using Avalonia.Layout;
using Avalonia.Media;
using Avalonia.Threading;
using Microsoft.Win32;
using PrismQuantDesktop.Controls;
using PrismQuantDesktop.Dialogs;
using PrismQuantDesktop.Services;
using PrismQuantDesktop.Views.Trade;

namespace PrismQuantDesktop.Views;

/// <summary>
/// 专业图表交易终端（Avalonia 11 + Skia 零拷贝盘口 + TradingView v5 K 线 + 分段周期槽 + 指标色点胶囊 + 嘉信 L1 / 加密 100ms WS L2 一屏全显）。
/// </summary>
public sealed class TradeView : UserControl, IWorkstationView, IDisposable
{
    private const string DesktopPrefRegPath = @"Software\PrismQuant\Desktop";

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
    private readonly CryptoLiveStreamService _cryptoWs = new();
    private readonly DispatcherTimer _fastPollTimer = new() { Interval = TimeSpan.FromMilliseconds(1500) };

    private string _market = "tradfi";
    private string _symbol = "NVDA";
    private string _interval = "1h";
    private string _mode = "paper";
    private string _side = "BUY";
    private string _blotterTab = "pos";
    private bool _bookTabIsTicks;
    private bool _fastOrderEnabled;
    private bool _pollInFlight;
    private bool _suppressWatchSelect;
    private string _watchPopulatedMarket = "";
    private int _snapSeq;
    private int _klineSeq;
    private JsonElement _lastSnapshot;
    private double _lastL1Ask, _lastL1Bid, _lastL1Mid;
    private LiveBookSnapshot? _pendingWsBook;
    private CandleBar? _pendingWsBar;
    private DateTime _lastKlineSyncUtc = DateTime.UtcNow;
    private DateTime _lastLivePriceApplyUtc = DateTime.MinValue;
    private bool _klineSyncInFlight;
    private bool _wsUiFlushScheduled;
    private readonly List<Button> _quickAmtBtns = [];
    private double _lastAcctCash;
    private double _lastAcctEquity;
    private double _lastOrderRefPx;
    private string _lastSizingMarket = "";
    private string _lastSizingBase = "";

    private readonly Button _btnTradfi;
    private readonly Button _btnCrypto;
    private readonly Border _mktBadge;
    private readonly TextBlock _mktBadgeTxt;
    private readonly TextBlock _txtSymTitle = new() { Text = "NVDA", FontSize = 14.5, FontWeight = FontWeight.Bold };
    private readonly TextBlock _txtSymName = new() { Text = "英伟达", FontSize = 12, Classes = { "muted" }, Margin = new Thickness(6, 0, 0, 0) };
    private readonly Button _btnStarWatch;
    private readonly TextBlock _txtLastPx = new() { Text = "--", FontSize = 15, FontWeight = FontWeight.Bold, Classes = { "mono" }, Margin = new Thickness(12, 0, 6, 0) };
    private readonly TextBlock _txtChg = new() { Text = "--", FontSize = 12, FontWeight = FontWeight.Medium, Classes = { "mono" }, Margin = new Thickness(0, 0, 12, 0) };
    private readonly TextBlock _txtAcctSum = new() { Text = "模拟 · 现金 -- · 净值 --", FontSize = 11.5, Classes = { "muted" } };
    private readonly Dictionary<string, Button> _ivBtns = new(StringComparer.OrdinalIgnoreCase);

    private readonly TextBox _watchSearch;
    private readonly ListBox _lstWatch;
    private readonly TextBlock _txtOhlc = new() { Text = "滚轮缩放 · 左键拖拽平移 · 十字光标实时查看 OHLCV", FontSize = 11, Classes = { "muted", "mono" } };
    private readonly TextBlock _txtKlineSrc = new() { FontSize = 10.5, Classes = { "caption", "mono" } };
    private readonly KlineChartControl _klineChart = new();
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
    private readonly TextBlock _txtSpread = new() { Text = "实时", FontSize = 11, Classes = { "muted", "mono" } };
    private readonly SkiaMarketGrid _gridBook = new() { HeaderHeight = 22, RowHeight = 21, AllowSort = false, EmptyText = "正在连接实时盘口…" };
    private readonly SkiaMarketGrid _gridTicks = new() { HeaderHeight = 22, RowHeight = 21, AllowSort = false, IsVisible = false, EmptyText = "暂无逐笔成交" };
    private readonly ScrollViewer _panelUsL1;
    private readonly ScrollViewer _panelF10;
    private readonly TextBlock _f10Title = new() { Text = "NVDA · 英伟达", FontSize = 13.5, FontWeight = FontWeight.SemiBold };
    private readonly TextBlock _f10Sector = new() { Text = "美股核心标的 · 纳斯达克 / 纽交所", FontSize = 11, Classes = { "muted" } };
    private readonly TextBlock _f10Range = new() { Text = "振幅 -- · 区间 --", FontSize = 11.5, Classes = { "mono" } };
    private readonly TextBlock _f10Summary = new() { Text = "支持右键自选置顶、自定义排序与一键直达研究台因子分析。", FontSize = 11.5, Classes = { "muted" }, TextWrapping = TextWrapping.Wrap };
    private readonly Button _f10PinBtn = new() { Content = "固定到自选顶部", Classes = { "primary" }, Padding = new Thickness(10, 4), FontSize = 11.5 };
    private string _bookTabMode = "book"; // book | ticks | f10
    private readonly Dictionary<string, (double Px, double ChgPct)> _watchQuotes = new(StringComparer.OrdinalIgnoreCase);
    private readonly Dictionary<string, StackPanel> _watchQuoteBoxes = new(StringComparer.OrdinalIgnoreCase);
    private DateTime _lastWatchQuotePollUtc = DateTime.MinValue;
    private bool _watchQuotePollInFlight;

    // US L1 NBBO fields
    private readonly TextBlock _l1Exch = new() { Text = "US · L1 NBBO", FontSize = 10.5, Classes = { "muted", "mono" } };
    private readonly TextBlock _l1Sess = new() { Text = "盘中 L1 实时", FontSize = 10, FontWeight = FontWeight.Medium };
    private readonly Border _l1SessBadge;
    private readonly TextBlock _l1AskPx = new() { Text = "--", FontSize = 14.5, FontWeight = FontWeight.Bold, Classes = { "mono" }, Foreground = new SolidColorBrush(Color.Parse("#EF4444")) };
    private readonly TextBlock _l1AskSz = new() { Text = "-- 股", FontSize = 10.5, Classes = { "muted", "mono" } };
    private readonly TextBlock _l1BidPx = new() { Text = "--", FontSize = 14.5, FontWeight = FontWeight.Bold, Classes = { "mono" }, Foreground = new SolidColorBrush(Color.Parse("#22C55E")) };
    private readonly TextBlock _l1BidSz = new() { Text = "-- 股", FontSize = 10.5, Classes = { "muted", "mono" } };
    private readonly TextBlock _l1BidPct = new() { Text = "买盘 50%", FontSize = 10, Foreground = new SolidColorBrush(Color.Parse("#22C55E")) };
    private readonly TextBlock _l1Spread = new() { Text = "点差 -- bps", FontSize = 10, Classes = { "muted", "mono" }, HorizontalAlignment = HorizontalAlignment.Center };
    private readonly TextBlock _l1AskPct = new() { Text = "卖盘 50%", FontSize = 10, Foreground = new SolidColorBrush(Color.Parse("#EF4444")) };
    private readonly TextBlock _l1LastPx = new() { Text = "--", FontSize = 15, FontWeight = FontWeight.Bold, Classes = { "mono" } };
    private readonly TextBlock _l1Open = new() { Text = "--", FontSize = 11, Classes = { "mono" }, HorizontalAlignment = HorizontalAlignment.Right };
    private readonly TextBlock _l1High = new() { Text = "--", FontSize = 11, Classes = { "mono" }, HorizontalAlignment = HorizontalAlignment.Right };
    private readonly TextBlock _l1Low = new() { Text = "--", FontSize = 11, Classes = { "mono" }, HorizontalAlignment = HorizontalAlignment.Right };
    private readonly TextBlock _l1Vol = new() { Text = "--", FontSize = 11, Classes = { "mono" }, HorizontalAlignment = HorizontalAlignment.Right };
    private readonly TextBlock _l1Time = new() { Text = "报价时间 --", FontSize = 10, Classes = { "caption", "mono" } };

    // Order panel
    private readonly Border _orderPanel;
    private readonly Button _btnPaper;
    private readonly Button _btnLive;
    private readonly TextBlock _txtLiveGate = new() { Text = "模拟撮合", FontSize = 10.5, Classes = { "caption" }, VerticalAlignment = VerticalAlignment.Center };
    private readonly ToggleSwitch _chkFastOrder;
    private readonly Button _btnBuy;
    private readonly Button _btnSell;
    private readonly ComboBox _cmbOrderType;
    private readonly ComboBox _cmbSizeMode;
    private readonly ComboBox _cmbTif;
    private readonly CheckBox _chkReduceOnly;
    private readonly Grid _rowLimitPx;
    private readonly TextBox _txtLimitPx;
    private readonly TextBox _txtSlPx;
    private readonly TextBox _txtTpPx;
    private readonly TextBox _txtUsd;
    private readonly Button _btnSubmitOrder;
    private readonly TextBlock _txtOrderMsg = new() { FontSize = 11, Classes = { "muted" }, TextWrapping = TextWrapping.Wrap, IsVisible = false };

    // Blotter
    private readonly Button _btnBPos;
    private readonly Button _btnBOrd;
    private readonly Button _btnBFill;
    private readonly Button _btnResetPaper;
    private readonly SkiaMarketGrid _gridBlotter = new() { RowHeight = 26, EmptyText = "暂无记录" };

    private sealed record BookRow(string Side, string Price, string Size, double RawPx, double DepthPct, int Dir);
    private sealed record TickRow(string Price, string Size, string Time, int Dir);
    private sealed record BlotterRow(string C1, string C2, string C3, string C4, string C5, string? OrderId = null);

    public TradeView(WorkstationHost host)
    {
        _host = host;
        LoadFastOrderPref();

        // ─── 1. 顶部极简行情与周期栏（无蓝/黄粗彩线 + 分段周期槽 + 色点指标胶囊） ───
        var mktPill = new Border { CornerRadius = new CornerRadius(14), BorderThickness = new Thickness(1), Padding = new Thickness(2), Margin = new Thickness(0, 0, 10, 0) };
        mktPill.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceSubtleBrush"));
        mktPill.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));
        var mktSp = new StackPanel { Orientation = Orientation.Horizontal };
        _btnTradfi = new Button { Content = "美股", CornerRadius = new CornerRadius(12), Padding = new Thickness(12, 3), FontSize = 12, BorderThickness = new Thickness(0), Cursor = new Cursor(StandardCursorType.Hand) };
        _btnCrypto = new Button { Content = "加密货币", CornerRadius = new CornerRadius(12), Padding = new Thickness(12, 3), FontSize = 12, BorderThickness = new Thickness(0), Cursor = new Cursor(StandardCursorType.Hand) };
        _btnTradfi.Click += (_, _) => SelectMarketAndSymbol("tradfi", "NVDA");
        _btnCrypto.Click += (_, _) => SelectMarketAndSymbol("crypto", "BTCUSDT");
        mktSp.Children.Add(_btnTradfi); mktSp.Children.Add(_btnCrypto);
        mktPill.Child = mktSp;

        _mktBadge = UiFactory.Badge("美股 · USD", out _mktBadgeTxt);
        _mktBadge.Margin = new Thickness(0, 0, 8, 0);

        var leftTop = new WrapPanel { Orientation = Orientation.Horizontal, VerticalAlignment = VerticalAlignment.Center };
        leftTop.Children.Add(mktPill);
        leftTop.Children.Add(_mktBadge);
        _txtSymTitle.VerticalAlignment = VerticalAlignment.Center;
        _txtSymName.VerticalAlignment = VerticalAlignment.Center;
        _txtLastPx.VerticalAlignment = VerticalAlignment.Center;
        _txtChg.VerticalAlignment = VerticalAlignment.Center;
        _txtAcctSum.VerticalAlignment = VerticalAlignment.Center;
        _btnStarWatch = new Button
        {
            Content = "★ 已在自选",
            Classes = { "ghost" },
            Padding = new Thickness(8, 2.5),
            FontSize = 11,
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

        leftTop.Children.Add(_txtSymTitle); leftTop.Children.Add(_txtSymName); leftTop.Children.Add(_btnStarWatch);
        leftTop.Children.Add(_txtLastPx); leftTop.Children.Add(_txtChg); leftTop.Children.Add(_txtAcctSum);

        // 右侧周期分段槽 + 现代色点指标胶囊
        var segTrack = new Border { CornerRadius = new CornerRadius(7), BorderThickness = new Thickness(1), Padding = new Thickness(2), Margin = new Thickness(0, 0, 8, 0) };
        segTrack.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceSubtleBrush"));
        segTrack.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));
        var segSp = new StackPanel { Orientation = Orientation.Horizontal };
        foreach (var iv in new[] { "1m", "15m", "1h", "4h", "1d" })
        {
            var b = new Button { Content = iv, Classes = { iv == _interval ? "seg-active" : "seg" }, Tag = "keep_locale" };
            string capIv = iv;
            b.Click += (_, _) => SwitchInterval(capIv);
            _ivBtns[iv] = b;
            segSp.Children.Add(b);
        }
        segTrack.Child = segSp;

        var rightTop = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 5, VerticalAlignment = VerticalAlignment.Center };

        // 桌面端专属：单图 | 四屏同列 | 美股期权链 切换胶囊
        var viewTrack = new Border { CornerRadius = new CornerRadius(7), BorderThickness = new Thickness(1), Padding = new Thickness(2), Margin = new Thickness(0, 0, 4, 0) };
        viewTrack.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceSubtleBrush"));
        viewTrack.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));
        _btnSingleMode = new Button { Content = "单图", Classes = { "seg-active" }, Padding = new Thickness(8, 2), FontSize = 11 };
        _btnQuadMode = new Button { Content = "四屏同列", Classes = { "seg" }, Padding = new Thickness(8, 2), FontSize = 11 };
        _btnOptMode = new Button { Content = "期权链", Classes = { "seg" }, Padding = new Thickness(8, 2), FontSize = 11 };
        _btnSingleMode.Click += (_, _) => SetCenterMode("single");
        _btnQuadMode.Click += (_, _) => SetCenterMode("quad");
        _btnOptMode.Click += (_, _) => SetCenterMode("options");
        var vSp = new StackPanel { Orientation = Orientation.Horizontal };
        vSp.Children.Add(_btnSingleMode); vSp.Children.Add(_btnQuadMode); vSp.Children.Add(_btnOptMode);
        viewTrack.Child = vSp;

        _btnAlertMgr = new Button { Content = "价格预警", Classes = { "ghost" }, Padding = new Thickness(9, 4), FontSize = 11 };
        _btnAlertMgr.Click += (_, _) => ShowPriceAlertFlyout(_btnAlertMgr, _symbol);

        rightTop.Children.Add(viewTrack);
        rightTop.Children.Add(segTrack);
        rightTop.Children.Add(UiFactory.IndicatorChip("MA20", "#60A5FA", true, on => _klineChart.ShowMa20 = on));
        rightTop.Children.Add(UiFactory.IndicatorChip("EMA50", "#EAB308", true, on => _klineChart.ShowEma50 = on));
        rightTop.Children.Add(UiFactory.IndicatorChip("BOLL", "#A78BFA", false, on => _klineChart.ShowBoll = on));
        rightTop.Children.Add(UiFactory.IndicatorChip("MACD", "#22C55E", true, on => _klineChart.ShowMacd = on));
        rightTop.Children.Add(UiFactory.IndicatorChip("RSI", "#C084FC", false, on => _klineChart.ShowRsi = on));
        rightTop.Children.Add(_btnAlertMgr);
        var btnReset = new Button { Content = "重置", Classes = { "ghost" }, Padding = new Thickness(10, 4), Margin = new Thickness(2, 0, 0, 0) };
        btnReset.Click += (_, _) => _klineChart.ResetViewport();
        rightTop.Children.Add(btnReset);

        var topGrid = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
        Grid.SetColumn(leftTop, 0); Grid.SetColumn(rightTop, 1);
        topGrid.Children.Add(leftTop); topGrid.Children.Add(rightTop);
        var topBar = new Border { Classes = { "toolbar" }, Child = topGrid };

        // ─── 2. 三列主体：左自选 + 中 K 线 + 右盘口下单 ─────────────
        // 左栏自定义自选（支持添加 / 右键置顶 / 自由排序 / 移出 / 持久化）
        _watchSearch = UiFactory.MakeInput("搜索或输入代码…");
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
            Classes = { "primary" },
            Width = 28,
            Height = 28,
            Padding = new Thickness(0),
            FontSize = 15,
            FontWeight = FontWeight.Bold,
        };
        ToolTip.SetTip(btnAddWatch, "添加标的到自选栏（输入代码后点 + 或直接点 + 弹窗添加）");
        btnAddWatch.Click += (_, _) => AddSearchSymbol(false);
        var watchSearchGrid = new Grid { ColumnDefinitions = new ColumnDefinitions("*,4,Auto") };
        Grid.SetColumn(_watchSearch, 0); Grid.SetColumn(btnAddWatch, 2);
        watchSearchGrid.Children.Add(_watchSearch); watchSearchGrid.Children.Add(btnAddWatch);

        _lstWatch = new ListBox { Background = Brushes.Transparent, BorderThickness = new Thickness(0) };
        _lstWatch.SelectionChanged += (_, _) =>
        {
            if (_suppressWatchSelect) return;
            if (_lstWatch.SelectedItem is ListBoxItem li && li.Tag is string sym && !string.Equals(sym, _symbol, StringComparison.OrdinalIgnoreCase))
            {
                string mkt = _market;
                Dispatcher.UIThread.Post(() => SelectMarketAndSymbol(mkt, sym));
            }
        };
        WatchlistService.WatchlistChanged += mkt =>
        {
            if (string.Equals(mkt, _market, StringComparison.OrdinalIgnoreCase))
                Dispatcher.UIThread.Post(RefreshWatchItems);
        };
        var watchDock = new DockPanel();
        var watchHdr = new Border { Padding = new Thickness(8, 7), BorderThickness = new Thickness(0, 0, 0, 1), Child = watchSearchGrid };
        watchHdr.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));
        DockPanel.SetDock(watchHdr, Dock.Top);
        watchDock.Children.Add(watchHdr);
        watchDock.Children.Add(_lstWatch);
        var leftPane = new Border { Classes = { "bento-pane" }, Child = watchDock };

        // 中栏 K 线（真亚克力毛玻璃透明画布 + 圆角玻璃卡片 · OHLC 行垂直居中防贴顶）
        _txtOhlc.VerticalAlignment = VerticalAlignment.Center;
        _txtKlineSrc.VerticalAlignment = VerticalAlignment.Center;
        var ohlcGrid = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), VerticalAlignment = VerticalAlignment.Center };
        Grid.SetColumn(_txtOhlc, 0); Grid.SetColumn(_txtKlineSrc, 1);
        ohlcGrid.Children.Add(_txtOhlc); ohlcGrid.Children.Add(_txtKlineSrc);
        var ohlcBar = new Border { Classes = { "pane-header" }, Height = 32, Padding = new Thickness(12, 2, 12, 0), Child = ohlcGrid };
        var centerDock = new DockPanel();
        DockPanel.SetDock(ohlcBar, Dock.Top);
        centerDock.Children.Add(ohlcBar);
        centerDock.Children.Add(_klineChart);
        _centerSinglePane = new Border { Classes = { "bento-pane" }, Child = centerDock };
        _multiMatrix = new MultiChartMatrixControl(_host.Api, (mkt, sym) =>
        {
            SetCenterMode("single");
            SelectMarketAndSymbol(mkt, sym);
        }) { IsVisible = false };
        _optionsPanel = new OptionsChainPanel(_host) { IsVisible = false };
        var centerPane = new Grid();
        centerPane.Children.Add(_centerSinglePane);
        centerPane.Children.Add(_multiMatrix);
        centerPane.Children.Add(_optionsPanel);
        _klineChart.HoverOhlcChanged += txt => _txtOhlc.Text = txt;

        // 右栏盘口 + 下单
        _gridBook.SetColumns(
            new("方向", 44, kind: GridColKind.Badge, align: GridColAlign.Center),
            new("价格", 0, 1, GridColKind.Numeric),
            new("数量", 86, kind: GridColKind.Numeric));
        _gridBook.RowDoubleClicked += obj =>
        {
            if (obj is BookRow r) FillLimitPrice(r.RawPx);
        };

        _gridTicks.SetColumns(
            new("价格", 0, 1, GridColKind.Numeric),
            new("数量", 74, kind: GridColKind.Numeric),
            new("时间", 64, kind: GridColKind.Text, align: GridColAlign.Right));

        _btnTabBook = new Button { Content = "L1 报价", Classes = { "primary" }, Padding = new Thickness(7, 3), FontSize = 11 };
        _btnTabTicks = new Button { Content = "逐笔", Classes = { "ghost" }, Padding = new Thickness(7, 3), FontSize = 11 };
        _btnTabF10 = new Button { Content = "F10", Classes = { "ghost" }, Padding = new Thickness(7, 3), FontSize = 11 };
        _btnTabBook.Click += (_, _) => SetBookTabMode("book");
        _btnTabTicks.Click += (_, _) => SetBookTabMode("ticks");
        _btnTabF10.Click += (_, _) => SetBookTabMode("f10");
        _feedDot = new Avalonia.Controls.Shapes.Ellipse { Width = 6, Height = 6, Fill = new SolidColorBrush(Color.Parse("#22C55E")), VerticalAlignment = VerticalAlignment.Center };

        var bookHdr = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*,Auto"), Margin = new Thickness(9, 5, 9, 4) };
        var bTabs = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 4, VerticalAlignment = VerticalAlignment.Center };
        bTabs.Children.Add(_btnTabBook); bTabs.Children.Add(_btnTabTicks); bTabs.Children.Add(_btnTabF10);
        var bStatus = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 4, VerticalAlignment = VerticalAlignment.Center, Margin = new Thickness(6, 0, 0, 0) };
        bStatus.Children.Add(_feedDot); bStatus.Children.Add(_txtSpread);
        Grid.SetColumn(bTabs, 0); Grid.SetColumn(bStatus, 2);
        bookHdr.Children.Add(bTabs); bookHdr.Children.Add(bStatus);

        // 美股嘉信 L1 NBBO 紧凑卡片（一屏全显零滚动，徽章严格垂直居中防字体偏上）
        _l1Sess.VerticalAlignment = VerticalAlignment.Center;
        _l1Sess.HorizontalAlignment = HorizontalAlignment.Center;
        _l1SessBadge = new Border
        {
            CornerRadius = new CornerRadius(10),
            Padding = new Thickness(8, 3),
            VerticalAlignment = VerticalAlignment.Center,
            HorizontalAlignment = HorizontalAlignment.Right,
            Background = new SolidColorBrush(Color.Parse("#1E22C55E")),
            BorderBrush = new SolidColorBrush(Color.Parse("#4422C55E")),
            BorderThickness = new Thickness(1),
            Child = _l1Sess,
        };
        _panelUsL1 = BuildUsL1Card();
        _panelF10 = BuildF10Panel();

        var bookHost = new Grid { RowDefinitions = new RowDefinitions("Auto,*") };
        Grid.SetRow(bookHdr, 0);
        Grid.SetRow(_gridBook, 1); Grid.SetRow(_panelUsL1, 1); Grid.SetRow(_gridTicks, 1); Grid.SetRow(_panelF10, 1);
        bookHost.Children.Add(bookHdr);
        bookHost.Children.Add(_gridBook);
        bookHost.Children.Add(_panelUsL1);
        bookHost.Children.Add(_gridTicks);
        bookHost.Children.Add(_panelF10);

        // 下单台（机构级 EMS 紧凑专业布局）
        (_orderPanel, _btnPaper, _btnLive, _chkFastOrder, _btnBuy, _btnSell, _cmbOrderType, _cmbSizeMode, _cmbTif, _chkReduceOnly, _rowLimitPx, _txtLimitPx, _txtSlPx, _txtTpPx, _txtUsd, _btnSubmitOrder) = BuildOrderPanel();

        var rightGrid = new Grid { RowDefinitions = new RowDefinitions("*,Auto") };
        Grid.SetRow(bookHost, 0); Grid.SetRow(_orderPanel, 1);
        rightGrid.Children.Add(bookHost); rightGrid.Children.Add(_orderPanel);
        var rightPane = new Border { Classes = { "bento-pane" }, Child = rightGrid };

        var upper = new Grid
        {
            ColumnDefinitions =
            {
                new ColumnDefinition(236, GridUnitType.Pixel) { MinWidth = 216, MaxWidth = 340 },
                UiFactory.ColFixed(8),
                UiFactory.ColStar(1, 400),
                UiFactory.ColFixed(8),
                new ColumnDefinition(314, GridUnitType.Pixel) { MinWidth = 290, MaxWidth = 440 },
            },
        };
        var spL = UiFactory.BentoSplitCol(8);
        var spR = UiFactory.BentoSplitCol(8);
        Grid.SetColumn(leftPane, 0); Grid.SetColumn(spL, 1); Grid.SetColumn(centerPane, 2); Grid.SetColumn(spR, 3); Grid.SetColumn(rightPane, 4);
        upper.Children.Add(leftPane); upper.Children.Add(spL); upper.Children.Add(centerPane); upper.Children.Add(spR); upper.Children.Add(rightPane);

        // ─── 3. 底部 Blotter 持仓/挂单/成交 ──────────────────────────
        _gridBlotter.SetColumns(
            new("代码", 90, kind: GridColKind.Symbol),
            new("持仓数量", 100, kind: GridColKind.Numeric),
            new("开仓均价", 100, kind: GridColKind.Numeric),
            new("当前市值", 110, kind: GridColKind.Numeric),
            new("未实现盈亏", 0, 1, GridColKind.Pnl));

        _btnBPos = new Button { Content = "持仓", Classes = { "primary" }, Padding = new Thickness(10, 3), FontSize = 11.5 };
        _btnBOrd = new Button { Content = "活动挂单", Classes = { "ghost" }, Padding = new Thickness(10, 3), FontSize = 11.5 };
        _btnBFill = new Button { Content = "成交历史", Classes = { "ghost" }, Padding = new Thickness(10, 3), FontSize = 11.5 };
        _btnBPos.Click += (_, _) => SetBlotterTab("pos");
        _btnBOrd.Click += (_, _) => SetBlotterTab("ord");
        _btnBFill.Click += (_, _) => SetBlotterTab("fill");

        var btnCancel = new Button { Content = "撤销选中挂单", Classes = { "ghost" }, Padding = new Thickness(9, 3), FontSize = 11.5 };
        btnCancel.Click += async (_, _) => await CancelSelectedOrderAsync();
        var btnFlatten = new Button { Content = "平掉当前标的", Classes = { "danger" }, Padding = new Thickness(9, 3), FontSize = 11.5 };
        btnFlatten.Click += async (_, _) => await FlattenCurrentAsync();
        _btnResetPaper = new Button { Content = "重置模拟盘", Classes = { "ghost" }, Padding = new Thickness(9, 3), FontSize = 11.5 };
        _btnResetPaper.Click += async (_, _) => await ResetPaperAsync();

        var blHdr = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
        var blL = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 4 };
        blL.Children.Add(_btnBPos); blL.Children.Add(_btnBOrd); blL.Children.Add(_btnBFill);
        var blR = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 5 };
        blR.Children.Add(btnCancel); blR.Children.Add(btnFlatten); blR.Children.Add(_btnResetPaper);
        Grid.SetColumn(blL, 0); Grid.SetColumn(blR, 1);
        blHdr.Children.Add(blL); blHdr.Children.Add(blR);

        var blBar = new Border { BorderThickness = new Thickness(0, 0, 0, 1), Padding = new Thickness(10, 5), Child = blHdr };
        blBar.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));
        var blDock = new DockPanel();
        DockPanel.SetDock(blBar, Dock.Top);
        blDock.Children.Add(blBar);
        blDock.Children.Add(_gridBlotter);
        var blotterPane = new Border { Classes = { "bento-pane" }, Child = blDock };

        var hSplit = UiFactory.BentoSplitRow(8);
        var workspace = new Grid
        {
            RowDefinitions = { UiFactory.RowStar(1, 340), UiFactory.RowFixed(8), new RowDefinition(155, GridUnitType.Pixel) { MinHeight = 120, MaxHeight = 360 } },
            Margin = new Thickness(8),
        };
        Grid.SetRow(upper, 0); Grid.SetRow(hSplit, 1); Grid.SetRow(blotterPane, 2);
        workspace.Children.Add(upper); workspace.Children.Add(hSplit); workspace.Children.Add(blotterPane);

        var root = new Grid { RowDefinitions = new RowDefinitions("Auto,*") };
        Grid.SetRow(topBar, 0); Grid.SetRow(workspace, 1);
        root.Children.Add(topBar); root.Children.Add(workspace);
        Content = root;

        // WS & Fast Poll wiring
        _cryptoWs.BookReceived += snap => { _pendingWsBook = snap; ScheduleWsFlush(); };
        _cryptoWs.KlineReceived += bar => { _pendingWsBar = bar; ScheduleWsFlush(); };
        _cryptoWs.ConnectionStateChanged += connected => Dispatcher.UIThread.Post(() =>
            _feedDot.Fill = new SolidColorBrush(Color.Parse(connected ? "#22C55E" : "#EAB308")));

        _fastPollTimer.Tick += async (_, _) => await FastPollBookAsync();
        AttachedToVisualTree += (_, _) => { RestartLiveFeeds(); _fastPollTimer.Start(); _ = RefreshAsync(true); };
        DetachedFromVisualTree += (_, _) => { _cryptoWs.Stop(); _fastPollTimer.Stop(); };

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
        SyncBookPaneVisibility();
    }

    private ScrollViewer BuildUsL1Card()
    {
        var sp = new StackPanel { Spacing = 4 };
        var hdr = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
        var hl = new StackPanel();
        hl.Children.Add(new TextBlock { Text = "嘉信 L1 最优盘口 (NBBO)", FontSize = 12.5, FontWeight = FontWeight.SemiBold });
        hl.Children.Add(_l1Exch);
        Grid.SetColumn(hl, 0); Grid.SetColumn(_l1SessBadge, 1);
        hdr.Children.Add(hl); hdr.Children.Add(_l1SessBadge);
        sp.Children.Add(hdr);

        var ab = new Grid { ColumnDefinitions = new ColumnDefinitions("*,6,*") };
        var askCard = MakeMiniBox("卖一 Ask", _l1AskPx, _l1AskSz, () => FillLimitPrice(_lastL1Ask));
        var bidCard = MakeMiniBox("买一 Bid", _l1BidPx, _l1BidSz, () => FillLimitPrice(_lastL1Bid));
        Grid.SetColumn(askCard, 0); Grid.SetColumn(bidCard, 2);
        ab.Children.Add(askCard); ab.Children.Add(bidCard);
        sp.Children.Add(ab);

        var pctRow = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*,Auto") };
        Grid.SetColumn(_l1BidPct, 0); Grid.SetColumn(_l1Spread, 1); Grid.SetColumn(_l1AskPct, 2);
        pctRow.Children.Add(_l1BidPct); pctRow.Children.Add(_l1Spread); pctRow.Children.Add(_l1AskPct);
        sp.Children.Add(pctRow);

        var midBox = new Border { CornerRadius = new CornerRadius(7), BorderThickness = new Thickness(1), Padding = new Thickness(9, 4.5), Cursor = new Cursor(StandardCursorType.Hand) };
        midBox.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceElevatedBrush"));
        midBox.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));
        var mg = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
        Grid.SetColumn(_l1LastPx, 0);
        _l1Time.FontSize = 10.5;
        _l1Time.VerticalAlignment = VerticalAlignment.Center;
        Grid.SetColumn(_l1Time, 1);
        mg.Children.Add(_l1LastPx); mg.Children.Add(_l1Time);
        midBox.Child = mg;
        midBox.PointerPressed += (_, _) => FillLimitPrice(_lastL1Mid);
        sp.Children.Add(midBox);

        var statsGrid = new Grid { ColumnDefinitions = new ColumnDefinitions("*,10,*"), RowDefinitions = new RowDefinitions("Auto,Auto") };
        void AddStat(string k, TextBlock v, int r, int c)
        {
            var g = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*") };
            g.Children.Add(new TextBlock { Text = k, FontSize = 10, Classes = { "caption" }, VerticalAlignment = VerticalAlignment.Center });
            Grid.SetColumn(v, 1);
            g.Children.Add(v);
            Grid.SetRow(g, r); Grid.SetColumn(g, c);
            statsGrid.Children.Add(g);
        }
        AddStat("今开", _l1Open, 0, 0); AddStat("最高", _l1High, 0, 2);
        AddStat("最低", _l1Low, 1, 0); AddStat("日量", _l1Vol, 1, 2);
        var statsCard = new Border { CornerRadius = new CornerRadius(7), BorderThickness = new Thickness(1), Padding = new Thickness(8, 4), Child = statsGrid };
        statsCard.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceSubtleBrush"));
        statsCard.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));
        sp.Children.Add(statsCard);

        // 去掉单独的页脚行（报价时间已并入最新价条），整卡高度收紧，常规高度下无需滚动即可完整显示
        var card = new Border { CornerRadius = new CornerRadius(9), BorderThickness = new Thickness(1), Padding = new Thickness(9, 6), Child = sp };
        card.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceSubtleBrush"));
        card.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));
        return new ScrollViewer { Padding = new Thickness(6, 2, 6, 4), Content = card, VerticalScrollBarVisibility = Avalonia.Controls.Primitives.ScrollBarVisibility.Hidden };
    }

    private static Border MakeMiniBox(string lbl, TextBlock px, TextBlock sz, Action onClick)
    {
        var sp = new StackPanel { Spacing = 1 };
        sp.Children.Add(new TextBlock { Text = lbl, FontSize = 10, Classes = { "muted" } });
        sp.Children.Add(px);
        sp.Children.Add(sz);
        var b = new Border { CornerRadius = new CornerRadius(7), BorderThickness = new Thickness(1), Padding = new Thickness(8, 3), Child = sp, Cursor = new Cursor(StandardCursorType.Hand) };
        b.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceSubtleBrush"));
        b.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));
        b.PointerPressed += (_, _) => onClick();
        return b;
    }

    private (Border, Button, Button, ToggleSwitch, Button, Button, ComboBox, ComboBox, ComboBox, CheckBox, Grid, TextBox, TextBox, TextBox, TextBox, Button) BuildOrderPanel()
    {
        var sp = new StackPanel { Spacing = 5 };

        var modeRow = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
        var modeTrack = new Border { CornerRadius = new CornerRadius(12), BorderThickness = new Thickness(1), Padding = new Thickness(2), HorizontalAlignment = HorizontalAlignment.Left };
        modeTrack.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceSubtleBrush"));
        modeTrack.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));
        var mp = new StackPanel { Orientation = Orientation.Horizontal };
        var bPaper = new Button { Content = "模拟盘", CornerRadius = new CornerRadius(10), Padding = new Thickness(11, 2), FontSize = 11, BorderThickness = new Thickness(0), Cursor = new Cursor(StandardCursorType.Hand) };
        var bLive = new Button { Content = "实盘", CornerRadius = new CornerRadius(10), Padding = new Thickness(11, 2), FontSize = 11, BorderThickness = new Thickness(0), Cursor = new Cursor(StandardCursorType.Hand) };
        bPaper.Click += (_, _) => { _mode = "paper"; ApplyModeVisuals(null); _ = RefreshAsync(true); };
        bLive.Click += async (_, _) =>
        {
            if (_mode == "live") return;
            bool ok = await PrismDialog.ShowConfirmAsync("切换到实盘交易", "切换后订单将直发真实券商/交易所账户，确定切换？", PrismDialogTone.Warning, "切换到实盘", "保持模拟盘");
            if (!ok) return;
            _mode = "live";
            ApplyModeVisuals(null);
            await RefreshAsync(true);
        };
        mp.Children.Add(bPaper); mp.Children.Add(bLive);
        modeTrack.Child = mp;
        Grid.SetColumn(modeTrack, 0); Grid.SetColumn(_txtLiveGate, 1);
        modeRow.Children.Add(modeTrack); modeRow.Children.Add(_txtLiveGate);
        sp.Children.Add(modeRow);

        var fastRow = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
        var fl = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 5, VerticalAlignment = VerticalAlignment.Center };
        fl.Children.Add(new TextBlock { Text = "快速下单", FontSize = 11, FontWeight = FontWeight.Medium, VerticalAlignment = VerticalAlignment.Center });
        fl.Children.Add(new TextBlock { Text = "免二次确认", FontSize = 10, Classes = { "caption" }, VerticalAlignment = VerticalAlignment.Center });
        var chkFast = new ToggleSwitch { OnContent = "", OffContent = "", IsChecked = _fastOrderEnabled, MinWidth = 40 };
        chkFast.IsCheckedChanged += (_, _) => { _fastOrderEnabled = chkFast.IsChecked == true; SaveFastOrderPref(_fastOrderEnabled); };
        Grid.SetColumn(fl, 0); Grid.SetColumn(chkFast, 1);
        fastRow.Children.Add(fl); fastRow.Children.Add(chkFast);
        var fastBox = new Border { CornerRadius = new CornerRadius(6), BorderThickness = new Thickness(1), Padding = new Thickness(8, 2), Child = fastRow };
        fastBox.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceSubtleBrush"));
        fastBox.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));
        sp.Children.Add(fastBox);

        var sideGrid = new Grid { ColumnDefinitions = new ColumnDefinitions("*,6,*") };
        var bBuy = new Button { Content = "买入 / 做多", Classes = { "success" }, HorizontalAlignment = HorizontalAlignment.Stretch, Padding = new Thickness(6, 4) };
        var bSell = new Button { Content = "卖出 / 做空", Classes = { "ghost" }, HorizontalAlignment = HorizontalAlignment.Stretch, Padding = new Thickness(6, 4) };
        bBuy.Click += (_, _) => { _side = "BUY"; UiFactory.SetExclusiveClass(bBuy, "success", "ghost", true); UiFactory.SetExclusiveClass(bSell, "danger", "ghost", false); };
        bSell.Click += (_, _) => { _side = "SELL"; UiFactory.SetExclusiveClass(bSell, "danger", "ghost", true); UiFactory.SetExclusiveClass(bBuy, "success", "ghost", false); };
        Grid.SetColumn(bBuy, 0); Grid.SetColumn(bSell, 2);
        sideGrid.Children.Add(bBuy); sideGrid.Children.Add(bSell);
        sp.Children.Add(sideGrid);

        var cmbType = UiFactory.MakeCombo([
            ("MARKET (市价极速)", "MARKET"),
            ("LIMIT (限价挂单)", "LIMIT"),
            ("POST_ONLY (Maker挂单)", "POST_ONLY"),
            ("STOP_LIMIT (止损限价)", "STOP_LIMIT"),
            ("TWAP (时间加权拆单)", "TWAP"),
            ("VWAP (量价加权拆单)", "VWAP"),
        ], double.NaN, 0);
        cmbType.HorizontalAlignment = HorizontalAlignment.Stretch;
        cmbType.MinHeight = 28;
        sp.Children.Add(InlineField("订单类型", cmbType));

        var cmbSizeMode = UiFactory.MakeCombo([
            ("金额 USD", "usd"),
            ("股 / 张数", "asset"),
            ("净值 %NAV", "nav_pct"),
            ("1R 风险%", "risk_r"),
        ], double.NaN, 0);
        var cmbTif = UiFactory.MakeCombo([("GTC", "GTC"), ("IOC", "IOC"), ("FOK", "FOK"), ("DAY", "DAY")], 74, 0);
        cmbSizeMode.MinHeight = 26;
        cmbTif.MinHeight = 26;
        var modeTifGrid = new Grid { ColumnDefinitions = new ColumnDefinitions("*,6,Auto") };
        Grid.SetColumn(cmbSizeMode, 0); Grid.SetColumn(cmbTif, 2);
        modeTifGrid.Children.Add(cmbSizeMode); modeTifGrid.Children.Add(cmbTif);
        sp.Children.Add(InlineField("定仓/TIF", modeTifGrid));

        var txtLimit = UiFactory.MakeInput("输入限价", mono: true);
        txtLimit.MinHeight = 28;
        var rowLimit = InlineField("限价价格", txtLimit);
        rowLimit.IsVisible = false;
        cmbType.SelectionChanged += (_, _) =>
        {
            string t = UiFactory.GetComboTag(cmbType, "MARKET");
            rowLimit.IsVisible = t is "LIMIT" or "POST_ONLY" or "STOP_LIMIT";
        };
        sp.Children.Add(rowLimit);

        var txtUsd = UiFactory.MakeInput("500", mono: true);
        txtUsd.Text = "500";
        txtUsd.MinHeight = 28;
        cmbSizeMode.SelectionChanged += (_, _) =>
        {
            string tag = UiFactory.GetComboTag(cmbSizeMode, _market == "crypto" ? "usdt" : "usd");
            if (_market == "crypto")
            {
                string b = ExtractCryptoBaseAsset();
                txtUsd.Watermark = tag switch { "asset" => $"输入 {b}", "nav_pct" => "输入 %NAV", "risk_r" => "输入 风险%", _ => "输入 USDT" };
            }
            else
            {
                txtUsd.Watermark = tag switch { "asset" => "输入 股/张数", "nav_pct" => "输入 %NAV", "risk_r" => "输入 风险%", _ => "输入 USD" };
            }
        };
        sp.Children.Add(InlineField("委托量", txtUsd));

        var txtSl = UiFactory.MakeInput("SL 止损(选)", mono: true);
        var txtTp = UiFactory.MakeInput("TP 止盈(选)", mono: true);
        txtSl.MinHeight = 26; txtTp.MinHeight = 26;
        var brGrid = new Grid { ColumnDefinitions = new ColumnDefinitions("*,5,*") };
        Grid.SetColumn(txtSl, 0); Grid.SetColumn(txtTp, 2);
        brGrid.Children.Add(txtSl); brGrid.Children.Add(txtTp);
        sp.Children.Add(InlineField("Bracket", brGrid));

        var chkReduce = new CheckBox
        {
            Content = new TextBlock { Text = "只减仓 Reduce-Only", FontSize = 10.5, VerticalAlignment = VerticalAlignment.Center, Margin = new Thickness(0, 1.5, 0, 0) },
            VerticalAlignment = VerticalAlignment.Center,
            VerticalContentAlignment = VerticalAlignment.Center,
            IsChecked = false,
        };
        var bPreview = new Button { Content = "滑点预检", Classes = { "ghost" }, Padding = new Thickness(8, 2), FontSize = 10.5 };
        bPreview.Click += async (_, _) => await PreviewOrderAsync();
        var auxRow = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
        Grid.SetColumn(chkReduce, 0); Grid.SetColumn(bPreview, 1);
        auxRow.Children.Add(chkReduce); auxRow.Children.Add(bPreview);
        sp.Children.Add(auxRow);

        var qGrid = new Grid { ColumnDefinitions = new ColumnDefinitions("*,4,*,4,*,4,*") };
        double[] pcts = [0.25, 0.50, 0.75, 1.00];
        var amts = new[] { ("$200", "200"), ("$500", "500"), ("$1k", "1000"), ("$2.5k", "2500") };
        for (int i = 0; i < amts.Length; i++)
        {
            int idx = i;
            var qb = new Button { Content = amts[i].Item1, Classes = { "ghost" }, Padding = new Thickness(3, 2.5), FontSize = 11, HorizontalAlignment = HorizontalAlignment.Stretch };
            string usdVal = amts[i].Item2;
            double pct = pcts[idx];
            qb.Click += (_, _) =>
            {
                if (_market == "crypto")
                {
                    string sm = UiFactory.GetComboTag(cmbSizeMode, "usdt");
                    double avail = _lastAcctCash > 0 ? _lastAcctCash : 0;
                    if (sm == "nav_pct") txtUsd.Text = $"{pct * 100:0}";
                    else if (sm == "risk_r") txtUsd.Text = $"{pct * 2.0:0.##}";
                    else if (sm == "asset" && avail > 0 && _lastOrderRefPx > 0)
                        txtUsd.Text = (avail * pct / _lastOrderRefPx).ToString("0.#####");
                    else if (avail > 0)
                        txtUsd.Text = Math.Floor(avail * pct).ToString("0");
                    else
                        txtUsd.Text = idx switch { 0 => "100", 1 => "250", 2 => "500", _ => "1000" };
                }
                else
                {
                    txtUsd.Text = usdVal;
                }
            };
            _quickAmtBtns.Add(qb);
            Grid.SetColumn(qb, i * 2);
            qGrid.Children.Add(qb);
        }
        sp.Children.Add(qGrid);

        var bSub = new Button { Content = "提交模拟盘订单 (Ctrl+Enter)", Classes = { "primary" }, HorizontalAlignment = HorizontalAlignment.Stretch, Padding = new Thickness(10, 6) };
        bSub.Click += async (_, _) => await SubmitOrderAsync();
        sp.Children.Add(bSub);
        sp.Children.Add(_txtOrderMsg);

        var border = new Border { BorderThickness = new Thickness(0, 1, 0, 0), Padding = new Thickness(9, 6), Child = sp };
        border.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));
        return (border, bPaper, bLive, chkFast, bBuy, bSell, cmbType, cmbSizeMode, cmbTif, chkReduce, rowLimit, txtLimit, txtSl, txtTp, txtUsd, bSub);
    }

    private static Grid InlineField(string label, Control ctrl)
    {
        var g = new Grid { ColumnDefinitions = new ColumnDefinitions("58,*") };
        var t = new TextBlock { Text = label, FontSize = 11, Classes = { "caption" }, VerticalAlignment = VerticalAlignment.Center };
        Grid.SetColumn(t, 0); Grid.SetColumn(ctrl, 1);
        g.Children.Add(t); g.Children.Add(ctrl);
        return g;
    }

    private void FillLimitPrice(double px)
    {
        if (px <= 0) return;
        UiFactory.SelectComboTag(_cmbOrderType, "LIMIT");
        _rowLimitPx.IsVisible = true;
        _txtLimitPx.Text = px.ToString("0.####");
    }

    public void SelectMarketAndSymbol(string market, string symbol)
    {
        string targetMarket = market == "tradfi" ? "tradfi" : "crypto";
        string targetSymbol = symbol.Trim().ToUpperInvariant();
        bool marketChanged = !string.Equals(_market, targetMarket, StringComparison.OrdinalIgnoreCase);

        _market = targetMarket;
        _symbol = targetSymbol;
        _klineSeq++;

        if (marketChanged || !string.Equals(_watchPopulatedMarket, _market, StringComparison.OrdinalIgnoreCase))
        {
            if (marketChanged && !string.IsNullOrEmpty(_watchSearch.Text))
                _watchSearch.Text = "";
            RefreshWatchItems();
            if (marketChanged && _quadMatrixMode)
                _ = _multiMatrix.LoadMatrixAsync(_market, _interval, WatchlistService.GetOrdered(_market).Select(x => x.Symbol).ToList());
        }
        else
        {
            SyncWatchSelection(_symbol);
        }

        ApplyMarketVisuals();
        SyncBookPaneVisibility();
        RestartLiveFeeds();

        // 优先从整包快照缓存 0ms 秒开新标的 K 线 + 盘口 + 账户 + 委托，其次回退单 K 线缓存
        string snapKey = $"term_snap_{_market}_{_symbol}_{_interval}_{_mode}";
        string ck = BackgroundWarmupService.KlineCacheKey(_market, _symbol, _interval);
        if (DesktopCacheService.TryGet(snapKey, out var cachedSnap, out var snapSavedUtc))
        {
            ApplyTerminalSnapshot(cachedSnap, resetViewport: true, ageBadge: DesktopCacheService.FormatAgeBadge(snapSavedUtc));
        }
        else if (DesktopCacheService.TryGet(ck, out var cachedKo, out var savedUtc))
        {
            var ko = cachedKo.GetObj("klines");
            if (ko.ValueKind != JsonValueKind.Object) ko = cachedKo;
            var bars = ParseCandles(ko.GetArr("candles"));
            if (bars.Count > 0)
            {
                _klineChart.IntervalLabel = _interval;
                _klineChart.SetCandles(bars, resetViewport: true);
                _txtKlineSrc.Text = $"{ko.GetStrOr("source", "cache")} · {bars.Count} 根 · {DesktopCacheService.FormatAgeBadge(savedUtc)}";
                _txtLastPx.Text = JsonExt.FmtPx(bars[^1].Close);
                _l1Time.Text = "--";
                double? chg = ko.GetDouble("change_pct") ?? (bars.Count >= 2 && bars[0].Open > 0 ? (bars[^1].Close - bars[0].Open) / bars[0].Open * 100 : null);
                if (chg.HasValue)
                {
                    _txtChg.Text = JsonExt.FmtPct(chg);
                    var cBrush = new SolidColorBrush(Color.Parse(chg.Value >= 0 ? "#22C55E" : "#EF4444"));
                    _txtChg.Foreground = cBrush;
                    _txtLastPx.Foreground = cBrush;
                }
            }
            else
            {
                _txtLastPx.Text = "--";
                _txtChg.Text = "--";
                _klineChart.SetLoading(true, LocaleService.T($"正在加载 {_symbol} · {_interval} K 线…", $"Loading {_symbol} · {_interval} K-Line..."));
            }
        }
        else
        {
            _txtLastPx.Text = "--";
            _txtChg.Text = "--";
            _klineChart.SetLoading(true, LocaleService.T($"正在加载 {_symbol} · {_interval} K 线…", $"Loading {_symbol} · {_interval} K-Line..."));
        }
        _ = RefreshAsync(true);
    }

    public void OnLocaleChanged()
    {
        ApplyMarketVisuals();
        ApplyModeVisuals(null);
        SyncBookPaneVisibility();
        RenderBlotter();
        LocaleService.ApplyToTree(this);
        _klineChart.InvalidateVisual();
    }

    public void ApplyTheme(bool isLight, bool isGlass = true)
    {
        _klineChart.IsGlassBackdrop = isGlass;
        _klineChart.IsLightTheme = isLight;
        _multiMatrix.ApplyTheme(isLight, isGlass);
        _optionsPanel.ApplyTheme(isLight);
        ApplyMarketVisuals();
        ApplyModeVisuals(null);
    }

    public void ApplyFont(string cssFont)
    {
        _klineChart.ApplyFont(cssFont);
        _multiMatrix.ApplyFont(cssFont);
    }

    private void SetCenterMode(string mode)
    {
        _quadMatrixMode = mode == "quad";
        _optionsMode = mode == "options";
        UiFactory.SetExclusiveClass(_btnSingleMode, "seg-active", "seg", mode == "single");
        UiFactory.SetExclusiveClass(_btnQuadMode, "seg-active", "seg", _quadMatrixMode);
        UiFactory.SetExclusiveClass(_btnOptMode, "seg-active", "seg", _optionsMode);
        if (!_optionsMode) _optionsPanel.DismissTransientOverlays();
        _centerSinglePane.IsVisible = mode == "single";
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
            string optSym = _market == "tradfi" ? _symbol : "SPY";
            _ = _optionsPanel.LoadAsync(optSym);
        }
    }

    private void ShowPriceAlertFlyout(Control anchor, string sym)
    {
        var sp = new StackPanel { Spacing = 8, Width = 290 };
        sp.Children.Add(new TextBlock { Text = $"桌面价格预警 · {sym}", FontSize = 13, FontWeight = FontWeight.SemiBold });

        double curPx = _watchQuotes.TryGetValue(sym, out var q) ? q.Px : 0;
        var cmbCond = UiFactory.MakeCombo([("价格上穿 ≥", "above"), ("价格下破 ≤", "below"), ("涨跌幅波动 ≥ (%)", "pct_move")], 130, 0);
        var txtVal = UiFactory.MakeInput(curPx > 0 ? $"{curPx:F2}" : "输入阈值", 110, mono: true);
        if (curPx > 0) txtVal.Text = $"{curPx * 1.02:F2}";
        var addRow = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 6, VerticalAlignment = VerticalAlignment.Center };
        addRow.Children.Add(cmbCond); addRow.Children.Add(txtVal);
        sp.Children.Add(addRow);

        var listSp = new StackPanel { Spacing = 5 };
        void RebuildList()
        {
            listSp.Children.Clear();
            var rules = PriceAlertService.GetAll();
            if (rules.Count == 0)
            {
                listSp.Children.Add(new TextBlock { Text = "暂无本地预警规则（最小化到托盘后依然持续盯盘）", FontSize = 11, Classes = { "muted" }, TextWrapping = TextWrapping.Wrap });
                return;
            }
            foreach (var r in rules.Take(8))
            {
                var row = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
                var lbl = new TextBlock { Text = PriceAlertService.DescribeRule(r), FontSize = 11.5, VerticalAlignment = VerticalAlignment.Center };
                var bRm = new Button { Content = "×", Classes = { "icon-btn" }, Width = 22, Height = 22, Padding = new Thickness(0) };
                string rid = r.Id;
                bRm.Click += (_, _) => { PriceAlertService.RemoveRule(rid); RebuildList(); };
                Grid.SetColumn(lbl, 0); Grid.SetColumn(bRm, 1);
                row.Children.Add(lbl); row.Children.Add(bRm);
                listSp.Children.Add(row);
            }
        }
        RebuildList();

        var bAdd = new Button { Content = "添加预警规则", Classes = { "primary" }, HorizontalAlignment = HorizontalAlignment.Stretch };
        bAdd.Click += (_, _) =>
        {
            if (double.TryParse((txtVal.Text ?? "").Trim(), out double v) && v > 0)
            {
                string cond = UiFactory.GetComboTag(cmbCond, "above");
                var created = PriceAlertService.AddRule(_market, sym, cond, v);
                _host.Toast($"已添加预警：{PriceAlertService.DescribeRule(created)}", "ok");
                RebuildList();
            }
            else _host.Toast("请输入有效数字阈值", "warn");
        };
        sp.Children.Add(bAdd);
        sp.Children.Add(listSp);

        var card = new Border
        {
            CornerRadius = new CornerRadius(8),
            BorderThickness = new Thickness(0),
            Padding = new Thickness(14, 12),
            Child = sp,
        };
        card.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfacePopupGlassBrush"));

        var theme = new Avalonia.Styling.ControlTheme(typeof(FlyoutPresenter));
        theme.Setters.Add(new Avalonia.Styling.Setter(FlyoutPresenter.BackgroundProperty, Brushes.Transparent));
        theme.Setters.Add(new Avalonia.Styling.Setter(FlyoutPresenter.BorderThicknessProperty, new Thickness(0)));
        theme.Setters.Add(new Avalonia.Styling.Setter(FlyoutPresenter.PaddingProperty, new Thickness(0)));
        var fl = new Flyout { Placement = PlacementMode.BottomEdgeAlignedRight, FlyoutPresenterTheme = theme, Content = card };
        fl.Opened += (_, _) => NativeWindowChrome.ApplyWin11PopupAcrylic(card);
        fl.ShowAt(anchor);
    }

    private void ApplyMarketVisuals()
    {
        bool cr = _market == "crypto";
        _btnTradfi.Background = !cr ? UiFactory.ResBrush("AccentBlueBrush", "#3B82F6") : Brushes.Transparent;
        _btnTradfi.Foreground = !cr ? Brushes.White : UiFactory.ResBrush("TextSecondaryBrush", "#A1A1AA");
        _btnCrypto.Background = cr ? new SolidColorBrush(Color.Parse("#D97706")) : Brushes.Transparent;
        _btnCrypto.Foreground = cr ? Brushes.White : UiFactory.ResBrush("TextSecondaryBrush", "#A1A1AA");

        _mktBadge.Background = new SolidColorBrush(Color.Parse(cr ? "#22EAB308" : "#2260A5FA"));
        _mktBadgeTxt.Foreground = new SolidColorBrush(Color.Parse(cr ? "#EAB308" : "#60A5FA"));
        _mktBadgeTxt.Text = cr ? "加密 · 永续" : "美股 · USD";
        _txtSymTitle.Text = cr && _symbol.EndsWith("USDT") && _symbol.Length > 4 ? $"{_symbol[..^4]}/USDT" : _symbol;
        _txtSymName.Text = ResolveSymbolName(_symbol, cr, cr ? "永续合约" : "");
        SyncOrderPanelForMarket();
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

    private void SyncOrderPanelForMarket()
    {
        if (_cmbSizeMode == null || _quickAmtBtns.Count < 4) return;
        bool cr = _market == "crypto";
        string baseAsset = cr ? ExtractCryptoBaseAsset() : "";
        if (_lastSizingMarket == _market && _lastSizingBase == baseAsset) return;
        _lastSizingMarket = _market;
        _lastSizingBase = baseAsset;

        string prevTag = UiFactory.GetComboTag(_cmbSizeMode, cr ? "usdt" : "usd");
        _cmbSizeMode.Items.Clear();
        if (cr)
        {
            // 加密市场原生计价方式：USDT 金额 / 币量(BTC/ETH/BNB...) / 净值 %NAV / 1R 风险%
            string[] labels = ["USDT 金额", $"数量 {baseAsset}", "净值 %NAV", "1R 风险%"];
            string[] tags = ["usdt", "asset", "nav_pct", "risk_r"];
            for (int i = 0; i < tags.Length; i++)
                _cmbSizeMode.Items.Add(new ComboBoxItem { Content = labels[i], Tag = tags[i] });
            string wantTag = prevTag is "asset" or "nav_pct" or "risk_r" ? prevTag : "usdt";
            UiFactory.SelectComboTag(_cmbSizeMode, wantTag);
            string[] qLabels = ["25%", "50%", "75%", "100%"];
            for (int i = 0; i < 4; i++) _quickAmtBtns[i].Content = qLabels[i];
            _txtUsd.Watermark = wantTag == "asset" ? $"输入 {baseAsset}" : "输入 USDT";
        }
        else
        {
            string[] labels = ["金额 USD", "股 / 张数", "净值 %NAV", "1R 风险%"];
            string[] tags = ["usd", "asset", "nav_pct", "risk_r"];
            for (int i = 0; i < tags.Length; i++)
                _cmbSizeMode.Items.Add(new ComboBoxItem { Content = labels[i], Tag = tags[i] });
            string wantTag = prevTag is "asset" or "nav_pct" or "risk_r" ? prevTag : "usd";
            UiFactory.SelectComboTag(_cmbSizeMode, wantTag);
            string[] qLabels = ["$200", "$500", "$1k", "$2.5k"];
            for (int i = 0; i < 4; i++) _quickAmtBtns[i].Content = qLabels[i];
            _txtUsd.Watermark = "500";
        }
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

    private void ApplyModeVisuals(JsonElement? safety)
    {
        bool live = _mode == "live";
        _btnPaper.Background = !live ? UiFactory.ResBrush("AccentBlueBrush", "#3B82F6") : Brushes.Transparent;
        _btnPaper.Foreground = !live ? Brushes.White : UiFactory.ResBrush("TextSecondaryBrush", "#A1A1AA");
        _btnLive.Background = live ? new SolidColorBrush(Color.Parse("#EF4444")) : Brushes.Transparent;
        _btnLive.Foreground = live ? Brushes.White : UiFactory.ResBrush("TextSecondaryBrush", "#A1A1AA");
        _btnSubmitOrder.Content = live ? "提交实盘订单" : "提交模拟盘订单";
        UiFactory.SetExclusiveClass(_btnSubmitOrder, "danger", "primary", live);
        _btnResetPaper.IsVisible = !live;
        _txtLiveGate.Text = !live ? "模拟撮合" : (safety?.GetBool(false, "vault_unsealed") == true ? "实盘就绪" : "需解封金库");
    }

    private void RefreshWatchItems() => FilterWatchList();

    private ScrollViewer BuildF10Panel()
    {
        _f10PinBtn.Click += (_, _) =>
        {
            bool nowPin = WatchlistService.TogglePin(_market, _symbol);
            _host.Toast(nowPin ? $"已固定 {_symbol} 到自选顶部" : $"已取消 {_symbol} 置顶", "ok");
            SyncF10Panel();
        };
        var btnToRes = new Button { Content = "研究台深度因子分析 →", Classes = { "ghost" }, Padding = new Thickness(10, 4), FontSize = 11.5 };
        btnToRes.Click += (_, _) => _host.Navigate("research");
        var actRow = new WrapPanel { Orientation = Orientation.Horizontal };
        _f10PinBtn.Margin = new Thickness(0, 0, 6, 4);
        btnToRes.Margin = new Thickness(0, 0, 0, 4);
        actRow.Children.Add(_f10PinBtn);
        actRow.Children.Add(btnToRes);

        var sp = new StackPanel { Spacing = 8, Margin = new Thickness(10, 8) };
        sp.Children.Add(_f10Title);
        sp.Children.Add(_f10Sector);
        sp.Children.Add(new Border { CornerRadius = new CornerRadius(6), Padding = new Thickness(10, 7), Background = UiFactory.ResBrush("SurfaceSubtleBrush", "#18FFFFFF"), Child = _f10Range });
        sp.Children.Add(_f10Summary);
        sp.Children.Add(actRow);
        return new ScrollViewer { IsVisible = false, Content = sp };
    }

    private void SyncF10Panel()
    {
        bool cr = _market == "crypto";
        string cn = ResolveSymbolName(_symbol, cr, cr ? "永续合约" : "美股标的");
        _f10Title.Text = $"{_symbol} · {cn}";
        _f10Sector.Text = cr ? "加密永续合约 · Binance / OKX 24×7 订单流" : "美股传统金融 · Schwab / US Equities";
        bool pinned = WatchlistService.IsPinned(_market, _symbol);
        _f10PinBtn.Content = pinned ? "取消自选置顶" : "固定到自选顶部";
        _f10Range.Text = $"最新 {_l1LastPx.Text} · 开 {_l1Open.Text} · 高 {_l1High.Text} · 低 {_l1Low.Text}";
    }

    private static string FormatWatchPrice(double px)
    {
        if (px >= 10000) return $"{px:N1}";
        if (px >= 1000) return $"{px:N2}";
        if (px >= 10) return $"{px:N2}";
        if (px >= 1) return $"{px:N3}";
        return $"{px:N4}";
    }

    private void FillWatchQuoteBox(StackPanel qStack, string sym, bool cr, double prevPx = 0)
    {
        if (_watchQuotes.TryGetValue(sym, out var q) && q.Px > 0)
        {
            string pxText = FormatWatchPrice(q.Px);
            string chgText = $"{(q.ChgPct >= 0 ? "+" : "")}{q.ChgPct:F2}%";
            var chgBrush = UiFactory.ResBrush(q.ChgPct >= 0 ? "GainBrush" : "LossBrush", q.ChgPct >= 0 ? "#22C55E" : "#EF4444");

            if (qStack.Children.Count == 2 && qStack.Children[0] is TextBlock tbPx && qStack.Children[1] is TextBlock tbChg)
            {
                if (!string.Equals(tbPx.Text, pxText, StringComparison.Ordinal))
                {
                    tbPx.Text = pxText;
                    if (prevPx > 0 && Math.Abs(q.Px - prevPx) > 1e-8)
                    {
                        var flashBrush = new SolidColorBrush(Color.Parse(q.Px > prevPx ? "#22C55E" : "#EF4444"));
                        tbPx.Foreground = flashBrush;
                        _ = Task.Delay(420).ContinueWith(_ => Dispatcher.UIThread.Post(() => tbPx.ClearValue(TextBlock.ForegroundProperty)));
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
                FontSize = 11.5,
                FontWeight = FontWeight.SemiBold,
                Classes = { "mono" },
                HorizontalAlignment = HorizontalAlignment.Right,
                Tag = "keep_locale",
            });
            qStack.Children.Add(new TextBlock
            {
                Text = chgText,
                FontSize = 10.5,
                Classes = { "mono" },
                HorizontalAlignment = HorizontalAlignment.Right,
                Foreground = chgBrush,
                Tag = "keep_locale",
            });
        }
        else
        {
            qStack.Children.Clear();
            var tag = UiFactory.Badge(cr ? "永续" : "美股", out _, cr ? "#EAB308" : "#60A5FA", cr ? "#20EAB308" : "#2060A5FA");
            tag.Padding = new Thickness(5, 1);
            tag.VerticalAlignment = VerticalAlignment.Center;
            qStack.Children.Add(tag);
        }
    }

    private void UpdateWatchQuotesInPlace(Dictionary<string, double>? prevPrices = null)
    {
        bool cr = _market == "crypto";
        foreach (var (sym, box) in _watchQuoteBoxes)
        {
            double prev = prevPrices != null && prevPrices.TryGetValue(sym, out var p) ? p : 0;
            FillWatchQuoteBox(box, sym, cr, prev);
        }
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
                // 同花顺/富途级两行零重叠排布：第一行左纯净代码（绝不被翻译/绝不和右价抢位），第二行左 [置顶] 紧凑徽标 + 中文名
                var l = new StackPanel { VerticalAlignment = VerticalAlignment.Center, Spacing = 2, ClipToBounds = true };
                var symTxt = new TextBlock
                {
                    Text = s,
                    FontSize = 12.5,
                    FontWeight = FontWeight.SemiBold,
                    VerticalAlignment = VerticalAlignment.Center,
                    TextTrimming = TextTrimming.CharacterEllipsis,
                    Tag = "keep_locale",
                };
                l.Children.Add(symTxt);

                var subRow = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 4, VerticalAlignment = VerticalAlignment.Center };
                if (pinned)
                {
                    var pinBadge = UiFactory.Badge("置顶", out var pinLbl, "#38BDF8", "#2438BDF8");
                    pinLbl.FontSize = 9.5;
                    pinBadge.Padding = new Thickness(4, 0.5);
                    pinBadge.CornerRadius = new CornerRadius(3);
                    pinBadge.VerticalAlignment = VerticalAlignment.Center;
                    subRow.Children.Add(pinBadge);
                }
                subRow.Children.Add(new TextBlock
                {
                    Text = ResolveSymbolName(s, cr, cr ? "永续" : ""),
                    FontSize = 10.5,
                    Classes = { "muted" },
                    VerticalAlignment = VerticalAlignment.Center,
                    TextTrimming = TextTrimming.CharacterEllipsis,
                });
                l.Children.Add(subRow);

                // 同花顺式实时价 + 涨跌幅列（与左侧双行严格基线对齐，支持原地无闪刷新与涨跌脉冲）
                var qStack = new StackPanel { HorizontalAlignment = HorizontalAlignment.Right, VerticalAlignment = VerticalAlignment.Center, Spacing = 2, Margin = new Thickness(6, 0, 4, 0) };
                FillWatchQuoteBox(qStack, s, cr);
                _watchQuoteBoxes[s] = qStack;

                var btnMore = new Button
                {
                    Content = "⋯",
                    Classes = { "icon-btn" },
                    Width = 22,
                    Height = 24,
                    Padding = new Thickness(0),
                    Margin = new Thickness(0, 0, 2, 0),
                    FontSize = 13,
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

                var li = new ListBoxItem { Content = g, Tag = s, Padding = new Thickness(9, 5, 10, 5) };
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
        _interval = iv;
        foreach (var (k, b) in _ivBtns)
            UiFactory.SetExclusiveClass(b, "seg-active", "seg", k == iv);
        RestartLiveFeeds();
        if (_quadMatrixMode)
            _ = _multiMatrix.LoadMatrixAsync(_market, iv, WatchlistService.GetOrdered(_market).Select(x => x.Symbol).ToList());
        else
            _ = LoadKlinesOnlyAsync(iv);
    }

    private void SetBookTabMode(string mode)
    {
        _bookTabMode = mode;
        _bookTabIsTicks = mode == "ticks";
        UiFactory.SetExclusiveClass(_btnTabBook, "primary", "ghost", mode == "book");
        UiFactory.SetExclusiveClass(_btnTabTicks, "primary", "ghost", mode == "ticks");
        UiFactory.SetExclusiveClass(_btnTabF10, "primary", "ghost", mode == "f10");
        SyncBookPaneVisibility();
        if (mode == "f10") SyncF10Panel();
    }

    private void SyncBookPaneVisibility()
    {
        if (_bookTabMode == "f10")
        {
            _gridBook.IsVisible = false;
            _panelUsL1.IsVisible = false;
            _gridTicks.IsVisible = false;
            _panelF10.IsVisible = true;
            SyncF10Panel();
            return;
        }
        _panelF10.IsVisible = false;
        if (_bookTabMode == "ticks")
        {
            _gridBook.IsVisible = false;
            _panelUsL1.IsVisible = false;
            _gridTicks.IsVisible = true;
            return;
        }
        _gridTicks.IsVisible = false;
        bool isUs = _market == "tradfi";
        _panelUsL1.IsVisible = isUs;
        _gridBook.IsVisible = !isUs;
        _btnTabBook.Content = isUs ? "L1 报价" : "L2 盘口";
    }

    private void RestartLiveFeeds()
    {
        if (!IsVisible) return;
        if (_market == "crypto")
        {
            _cryptoWs.Start(_symbol, _interval, _host.ActiveCryptoVenue);
            _fastPollTimer.Interval = TimeSpan.FromMilliseconds(1500);
        }
        else
        {
            _cryptoWs.Stop();
            _feedDot.Fill = new SolidColorBrush(Color.Parse("#22C55E"));
            _fastPollTimer.Interval = TimeSpan.FromMilliseconds(1400);
        }
    }

    private int ComputeOptimalBookSideLevels()
    {
        // 按盘口区实际高度计算每侧档数，并把行高拉伸到刚好填满，底部不再留白
        const double header = 22.0;
        const double minRow = 21.0;
        double h = _gridBook.Bounds.Height;
        if (h <= 60) return 5;
        double avail = h - header - 1.0;
        int perSide = Math.Clamp((int)Math.Floor(avail / minRow / 2.0), 3, 10);
        float fitRow = (float)Math.Clamp(Math.Floor(avail / (perSide * 2.0) * 10) / 10, minRow, 34.0);
        if (Math.Abs(_gridBook.RowHeight - fitRow) > 0.05f) _gridBook.RowHeight = fitRow;
        return perSide;
    }

    private static long IntervalToSeconds(string iv) => (iv ?? "").Trim().ToLowerInvariant() switch
    {
        "1m" => 60, "3m" => 180, "5m" => 300, "15m" => 900, "30m" => 1800,
        "1h" => 3600, "2h" => 7200, "4h" => 14400, "6h" => 21600, "12h" => 43200,
        "1d" => 86400, "1w" => 604800,
        _ => 0,
    };

    /// <summary>
    /// 用实时价推进 K 线（节流 250ms）。加密 7×24 可自动开新柱；
    /// 美股有效实时盘口（含 23H 夜盘 / 盘前盘后）在分钟/小时周期按 quote_time_ms 独立开柱，杜绝篡改已收盘历史柱或与定时同步来回跳变。
    /// </summary>
    private void ApplyLivePriceToChart(double px, long quoteTsSec = 0, string feedSource = "", string marketSession = "")
    {
        if (px <= 0) return;
        if ((DateTime.UtcNow - _lastLivePriceApplyUtc).TotalMilliseconds < 250) return;
        string feed = feedSource.Trim().ToLowerInvariant();
        if (feed.Contains("offline") || feed.Contains("fallback")) return;

        _lastLivePriceApplyUtc = DateTime.UtcNow;
        bool crypto = _market == "crypto";
        long sec = IntervalToSeconds(_interval);
        bool allowNewBar = sec > 0 && sec < (crypto ? 604800 : 86400);
        if (!crypto)
        {
            string sess = marketSession.Trim().ToLowerInvariant();
            if (sess == "offline") return;
            // 美股有效报价且非日线/周线：若跨越多根周期（如隔夜跳空），用真实最新价跳空开新柱
            bool isExtended = sess is "pre_market" or "after_hours" or "overnight" or "maintenance";
            _klineChart.ApplyLivePrice(px, sec, allowNewBar: allowNewBar && (quoteTsSec > 0 || isExtended || sess == "open"), quoteTsSec: quoteTsSec, gapOpen: isExtended);
            return;
        }
        _klineChart.ApplyLivePrice(px, sec, allowNewBar: allowNewBar, quoteTsSec: quoteTsSec, gapOpen: false);
    }

    /// <summary>定时静默校准 K 线（保留本地实时柱、保持当前缩放视口，绝不把实时价打回历史旧柱）。</summary>
    private async Task SyncKlinesSilentAsync()
    {
        if (_klineSyncInFlight) return;
        _klineSyncInFlight = true;
        _lastKlineSyncUtc = DateTime.UtcNow;
        try
        {
            int seq = _klineSeq;
            string m = _market, s = _symbol, iv = _interval;
            var res = await _host.Api.GetAsync($"/api/terminal/klines?market={Uri.EscapeDataString(m)}&symbol={Uri.EscapeDataString(s)}&interval={Uri.EscapeDataString(iv)}&limit=1000", suppressAuthEvent: true, timeoutSec: 20);
            if (!res.Ok || seq != _klineSeq || m != _market || s != _symbol || iv != _interval) return;
            var ko = res.Data.GetObj("klines");
            if (ko.ValueKind != JsonValueKind.Object) ko = res.Data;
            var bars = ParseCandles(ko.GetArr("candles"));
            if (bars.Count == 0) return;
            DesktopCacheService.Set(BackgroundWarmupService.KlineCacheKey(m, s, iv), res.Data);
            _klineChart.MergeSyncedCandles(bars);
        }
        catch { }
        finally { _klineSyncInFlight = false; }
    }

    private void ScheduleWsFlush()
    {
        if (_wsUiFlushScheduled) return;
        _wsUiFlushScheduled = true;
        Dispatcher.UIThread.Post(() =>
        {
            _wsUiFlushScheduled = false;
            if (!IsVisible || _market != "crypto") return;
            var snap = Interlocked.Exchange(ref _pendingWsBook, null);
            if (snap != null && string.Equals(snap.Symbol, _symbol, StringComparison.OrdinalIgnoreCase))
            {
                int perSide = ComputeOptimalBookSideLevels();
                var asks = snap.Asks.Count > perSide ? snap.Asks.Skip(snap.Asks.Count - perSide).ToList() : snap.Asks;
                var bids = snap.Bids.Count > perSide ? snap.Bids.Take(perSide).ToList() : snap.Bids;
                double maxSz = Math.Max(1e-9, asks.Concat(bids).Select(x => x.Qty).DefaultIfEmpty(1).Max());
                var rows = new List<BookRow>(asks.Count + bids.Count);
                foreach (var a in asks) rows.Add(new("卖", JsonExt.FmtPx(a.Price), JsonExt.FmtNum(a.Qty, 5), a.Price, Math.Clamp(a.Qty / maxSz * 100, 5, 100), -1));
                foreach (var b in bids) rows.Add(new("买", JsonExt.FmtPx(b.Price), JsonExt.FmtNum(b.Qty, 5), b.Price, Math.Clamp(b.Qty / maxSz * 100, 5, 100), 1));
                _gridBook.SetRows(rows, r => [r.Side, r.Price, r.Size], r => (r.DepthPct, r.Dir));
                _txtSpread.Text = $"WS · {snap.SpreadBps:F2} bps";
                if (snap.MidPrice > 0) _lastOrderRefPx = snap.MidPrice;
                _txtLastPx.Text = JsonExt.FmtPx(snap.MidPrice);
                ApplyLivePriceToChart(snap.MidPrice);
                if (snap.MidPrice > 0 && _watchQuoteBoxes.TryGetValue(_symbol, out var wsBox))
                {
                    double prevP = _watchQuotes.TryGetValue(_symbol, out var curQ) ? curQ.Px : 0;
                    double curPct = _watchQuotes.TryGetValue(_symbol, out var curQ2) ? curQ2.ChgPct : 0;
                    _watchQuotes[_symbol] = (snap.MidPrice, curPct);
                    FillWatchQuoteBox(wsBox, _symbol, cr: true, prevPx: prevP);
                }
            }
            var bar = Interlocked.Exchange(ref _pendingWsBar, null);
            if (bar != null) { _klineChart.UpdateLastBar(bar); _txtLastPx.Text = JsonExt.FmtPx(bar.Close); }
        }, DispatcherPriority.Render);
    }

    private async Task FastPollBookAsync()
    {
        if (!UiActivityGate.IsHostShown(this)) return;
        // 左侧自选列表每 2.5s 自动实时刷新全部标的报价与涨跌幅
        if ((DateTime.UtcNow - _lastWatchQuotePollUtc).TotalSeconds >= 2.5 && !_watchQuotePollInFlight)
        {
            _lastWatchQuotePollUtc = DateTime.UtcNow;
            _ = RefreshWatchQuotesAsync(_market);
        }
        // K 线定时校准：WS 在线 60s 一次，轮询模式 15s 一次
        double syncEvery = _market == "crypto" && _cryptoWs.IsConnected ? 60 : 15;
        if ((DateTime.UtcNow - _lastKlineSyncUtc).TotalSeconds >= syncEvery)
            _ = SyncKlinesSilentAsync();
        if (_pollInFlight) return;
        if (_market == "crypto" && _cryptoWs.IsConnected) return;
        _pollInFlight = true;
        try
        {
            string m = _market, s = _symbol;
            var res = await _host.Api.GetAsync($"/api/terminal/book-trades?market={Uri.EscapeDataString(m)}&symbol={Uri.EscapeDataString(s)}", suppressAuthEvent: true, timeoutSec: 12);
            if (!res.Ok || m != _market || s != _symbol) return;
            var book = res.Data.GetObj("book");
            if (book.ValueKind == JsonValueKind.Object)
            {
                RenderBookAndTicks(book, default);
                double livePx = book.GetDouble("last_price", "mid_price") ?? 0;
                if (livePx > 0)
                {
                    _lastOrderRefPx = livePx;
                    _txtLastPx.Text = JsonExt.FmtPx(livePx);
                    long qMs = (long)(book.GetNum("quote_time_ms", 0));
                    long qSec = qMs > 10_000_000_000L ? qMs / 1000L : (qMs > 0 ? qMs : 0);
                    string feedSrc = book.GetStr("feed_source");
                    string sess = book.GetStr("market_session");
                    ApplyLivePriceToChart(livePx, qSec, feedSrc, sess);
                    if (_watchQuoteBoxes.TryGetValue(s, out var wBox))
                    {
                        double prevP = _watchQuotes.TryGetValue(s, out var oldQ) ? oldQ.Px : 0;
                        double pct = book.GetObj("day_stats").GetDouble("net_pct") ?? (oldQ.Px > 0 ? oldQ.ChgPct : 0);
                        _watchQuotes[s] = (livePx, pct);
                        FillWatchQuoteBox(wBox, s, m == "crypto", prevP);
                    }
                }
            }
        }
        catch { }
        finally { _pollInFlight = false; }
    }

    private async Task LoadKlinesOnlyAsync(string iv)
    {
        int seq = ++_klineSeq;
        string m = _market, s = _symbol;
        string ck = BackgroundWarmupService.KlineCacheKey(m, s, iv);
        bool showedCache = false;
        if (DesktopCacheService.TryGet(ck, out var cachedKo, out var savedUtc))
        {
            var cko = cachedKo.GetObj("klines");
            if (cko.ValueKind != JsonValueKind.Object) cko = cachedKo;
            var cbars = ParseCandles(cko.GetArr("candles"));
            if (cbars.Count > 0)
            {
                _klineChart.IntervalLabel = iv;
                _klineChart.SetCandles(cbars, resetViewport: true);
                _txtKlineSrc.Text = $"{cko.GetStrOr("source", "cache")} · {cbars.Count} 根 · {DesktopCacheService.FormatAgeBadge(savedUtc)}";
                showedCache = true;
            }
        }
        if (!showedCache)
            _klineChart.SetLoading(true, LocaleService.T($"正在切换 {s} · {iv} K 线…", $"Loading {s} · {iv} K-Line..."));

        var res = await _host.Api.GetAsync($"/api/terminal/klines?market={Uri.EscapeDataString(m)}&symbol={Uri.EscapeDataString(s)}&interval={Uri.EscapeDataString(iv)}&limit=1000");
        if (seq != _klineSeq || !res.Ok) { _klineChart.SetLoading(false); return; }
        DesktopCacheService.Set(ck, res.Data);
        var ko = res.Data.GetObj("klines");
        var bars = ParseCandles(ko.GetArr("candles"));
        _klineChart.IntervalLabel = iv;
        _klineChart.SetCandles(bars, resetViewport: !showedCache);
        _txtKlineSrc.Text = $"{ko.GetStr("source")} · {bars.Count} 根";
        if (!LocaleService.IsDefaultChinese) LocaleService.ApplyToTree(this);
    }

    public async Task RefreshAsync(bool silent = false)
    {
        int seq = ++_snapSeq;
        string m = _market, s = _symbol, iv = _interval, md = _mode;
        string snapKey = $"term_snap_{m}_{s}_{iv}_{md}";
        bool showedCache = false;
        if (_lastSnapshot.ValueKind != JsonValueKind.Object && DesktopCacheService.TryGet(snapKey, out var cSnap, out var cUtc))
        {
            ApplyTerminalSnapshot(cSnap, resetViewport: true, ageBadge: DesktopCacheService.FormatAgeBadge(cUtc));
            showedCache = true;
        }

        var res = await _host.Api.GetSwrAsync(
            $"/api/terminal/snapshot?market={Uri.EscapeDataString(m)}&symbol={Uri.EscapeDataString(s)}&interval={Uri.EscapeDataString(iv)}&mode={md}&limit=800",
            TimeSpan.FromSeconds(8),
            forceNetwork: !silent,
            suppressAuthEvent: silent);
        if (seq != _snapSeq || m != _market || s != _symbol || !res.Ok) { _klineChart.SetLoading(false); return; }

        DesktopCacheService.Set(snapKey, res.Data);
        _ = RefreshWatchQuotesAsync(m);
        ApplyTerminalSnapshot(res.Data, resetViewport: !silent && !showedCache);
        if (!LocaleService.IsDefaultChinese) LocaleService.ApplyToTree(this);
    }

    private void ApplyTerminalSnapshot(JsonElement snapData, bool resetViewport, string? ageBadge = null)
    {
        _lastSnapshot = snapData;
        ApplyModeVisuals(snapData.GetObj("live_safety"));

        var ko = snapData.GetObj("klines");
        var rawC = ko.GetArr("candles");
        if (rawC.Count == 0) rawC = snapData.GetArr("candles");
        var bars = ParseCandles(rawC);
        if (bars.Count > 0)
        {
            if (string.IsNullOrEmpty(ageBadge) && ko.ValueKind == JsonValueKind.Object)
                DesktopCacheService.Set(BackgroundWarmupService.KlineCacheKey(_market, _symbol, _interval), snapData);
            _klineChart.IntervalLabel = _interval;
            if (resetViewport)
                _klineChart.SetCandles(bars, resetViewport: true);
            else
                _klineChart.MergeSyncedCandles(bars);
            string src = ko.GetStrOr("source", "cache");
            _txtKlineSrc.Text = string.IsNullOrEmpty(ageBadge)
                ? $"{src} · {bars.Count} 根"
                : $"{src} · {bars.Count} 根 · {ageBadge}";
            double? chg = ko.GetDouble("change_pct") ?? (bars.Count >= 2 && bars[0].Open > 0 ? (bars[^1].Close - bars[0].Open) / bars[0].Open * 100 : null);
            if (chg.HasValue)
            {
                _txtChg.Text = JsonExt.FmtPct(chg);
                var cBrush = new SolidColorBrush(Color.Parse(chg.Value >= 0 ? "#22C55E" : "#EF4444"));
                _txtChg.Foreground = cBrush;
                _txtLastPx.Foreground = cBrush;
            }
        }
        else _klineChart.SetLoading(false);

        var book = snapData.GetObj("book");
        double? lastPx = book.GetDouble("last_price", "mid_price", "mid") ?? (bars.Count > 0 ? bars[^1].Close : null);
        if (lastPx.HasValue && lastPx.Value > 0)
        {
            _lastOrderRefPx = lastPx.Value;
            if (string.IsNullOrEmpty(ageBadge) && book.ValueKind == JsonValueKind.Object)
            {
                long qMs = (long)(book.GetNum("quote_time_ms", 0));
                long qSec = qMs > 10_000_000_000L ? qMs / 1000L : (qMs > 0 ? qMs : 0);
                _lastLivePriceApplyUtc = DateTime.MinValue;
                ApplyLivePriceToChart(lastPx.Value, qSec, book.GetStr("feed_source"), book.GetStr("market_session"));
            }
        }
        _txtLastPx.Text = JsonExt.FmtPx(lastPx);

        var acct = snapData.GetObj("account");
        double cashVal = acct.GetDouble("cash_available", "cash_total", "cash") ?? 0;
        double eqVal = acct.GetDouble("equity") ?? 0;
        if (cashVal > 0) _lastAcctCash = cashVal;
        if (eqVal > 0) _lastAcctEquity = eqVal;
        if (_market == "crypto")
            _txtAcctSum.Text = $"{(_mode == "live" ? "实盘" : "模拟")} · 可用 {cashVal:N2} USDT · 净值 {eqVal:N2} USDT";
        else
            _txtAcctSum.Text = $"{(_mode == "live" ? "实盘" : "模拟")} · 现金 {JsonExt.FmtUsd(cashVal)} · 净值 {JsonExt.FmtUsd(eqVal)}";

        RenderBookAndTicks(book, snapData);
        RenderBlotter();
    }

    private static List<CandleBar> ParseCandles(List<JsonElement> raw) =>
        raw.Select(c => new CandleBar(
            (long)(c.GetDouble("t", "ts", "time") ?? 0),
            c.GetDouble("o", "open") ?? 0,
            c.GetDouble("h", "high") ?? 0,
            c.GetDouble("l", "low") ?? 0,
            c.GetDouble("c", "close") ?? 0,
            c.GetDouble("v", "volume") ?? 0)).ToList();

    private void RenderBookAndTicks(JsonElement book, JsonElement root)
    {
        SyncBookPaneVisibility();
        double? spread = book.GetDouble("spread_bps");
        if (_market == "tradfi")
        {
            _txtSpread.Text = spread.HasValue ? $"{spread.Value:F2} bps" : "L1 实时";
            double ask = book.GetDouble("ask") ?? 0, bid = book.GetDouble("bid") ?? 0;
            double askSz = book.GetDouble("ask_size") ?? 0, bidSz = book.GetDouble("bid_size") ?? 0;
            double last = book.GetDouble("last_price", "mid_price") ?? (ask > 0 ? ask : bid);
            _lastL1Ask = ask; _lastL1Bid = bid; _lastL1Mid = last;
            _l1Exch.Text = $"{book.GetStrOr("exchange", "US")} · L1 NBBO";
            string sess = book.GetStr("market_session");
            _l1Sess.Text = sess switch
            {
                "closed" => "休市 · 非交易时段",
                "maintenance" => "清算维护",
                "overnight" => "23h 夜盘时段",
                "after_hours" => "盘后扩展时段",
                "pre_market" => "盘前扩展时段",
                _ => "盘中 L1 实时",
            };
            _l1AskPx.Text = ask > 0 ? JsonExt.FmtPx(ask) : "--";
            _l1BidPx.Text = bid > 0 ? JsonExt.FmtPx(bid) : "--";
            _l1AskSz.Text = askSz > 0 ? $"{askSz:N0} 股" : "-- 股";
            _l1BidSz.Text = bidSz > 0 ? $"{bidSz:N0} 股" : "-- 股";
            int bp = (askSz + bidSz) > 0 ? Math.Clamp((int)Math.Round(bidSz / (askSz + bidSz) * 100), 5, 95) : 50;
            _l1BidPct.Text = $"买盘 {bp}%"; _l1AskPct.Text = $"卖盘 {100 - bp}%";
            _l1Spread.Text = $"点差 {(spread ?? 0):F2} bps";
            _l1LastPx.Text = last > 0 ? JsonExt.FmtPx(last) : "--";
            var ds = book.GetObj("day_stats");
            _l1Open.Text = JsonExt.FmtPx(ds.GetDouble("open"));
            _l1High.Text = JsonExt.FmtPx(ds.GetDouble("high"));
            _l1Low.Text = JsonExt.FmtPx(ds.GetDouble("low"));
            double vol = ds.GetNum("volume", 0);
            _l1Vol.Text = vol >= 1e6 ? $"{vol / 1e6:F2}M" : (vol >= 1e3 ? $"{vol / 1e3:F1}K" : $"{vol:N0}");
            _l1Time.Text = $"L1 最新 · {DateTime.Now:HH:mm:ss}";
        }
        else if (!_cryptoWs.IsConnected)
        {
            _txtSpread.Text = spread.HasValue ? $"价差 {spread.Value:F2} bps" : "实时盘口";
            int perSide = ComputeOptimalBookSideLevels();
            static (double px, double sz) PL(JsonElement e) => e.ValueKind == JsonValueKind.Array && e.GetArrayLength() >= 2
                ? (double.TryParse(e[0].ToString(), out var p) ? p : 0, double.TryParse(e[1].ToString(), out var q) ? q : 0)
                : (e.GetDouble("price", "px") ?? 0, e.GetDouble("size", "qty", "amount") ?? 0);
            var asks = book.GetArr("asks").Select(PL).Where(x => x.px > 0).OrderBy(x => x.px).Take(perSide).OrderByDescending(x => x.px).ToList();
            var bids = book.GetArr("bids").Select(PL).Where(x => x.px > 0).OrderByDescending(x => x.px).Take(perSide).ToList();
            double maxSz = Math.Max(1e-9, asks.Concat(bids).Select(x => x.sz).DefaultIfEmpty(1).Max());
            var rows = new List<BookRow>();
            foreach (var a in asks) rows.Add(new("卖", JsonExt.FmtPx(a.px), JsonExt.FmtNum(a.sz, 5), a.px, Math.Clamp(a.sz / maxSz * 100, 5, 100), -1));
            foreach (var b in bids) rows.Add(new("买", JsonExt.FmtPx(b.px), JsonExt.FmtNum(b.sz, 5), b.px, Math.Clamp(b.sz / maxSz * 100, 5, 100), 1));
            _gridBook.SetRows(rows, r => [r.Side, r.Price, r.Size], r => (r.DepthPct, r.Dir));
        }

        var ticks = book.GetArr("recent_trades");
        if (ticks.Count == 0 && root.ValueKind == JsonValueKind.Object) ticks = root.GetArr("trades");
        var tickRows = ticks.Take(30).Select(t =>
        {
            bool sell = t.GetStr("side").Equals("sell", StringComparison.OrdinalIgnoreCase);
            return new TickRow(JsonExt.FmtPx(t.GetDouble("price", "px")), JsonExt.FmtNum(t.GetDouble("amount", "qty", "size"), 5), t.GetStr("time", "ts"), sell ? -1 : 1);
        }).ToList();
        _gridTicks.SetRows(tickRows, r => [r.Price, r.Size, r.Time], r => (0, r.Dir));
    }

    private void SetBlotterTab(string tab)
    {
        _blotterTab = tab;
        UiFactory.SetExclusiveClass(_btnBPos, "primary", "ghost", tab == "pos");
        UiFactory.SetExclusiveClass(_btnBOrd, "primary", "ghost", tab == "ord");
        UiFactory.SetExclusiveClass(_btnBFill, "primary", "ghost", tab == "fill");
        RenderBlotter();
    }

    private void RenderBlotter()
    {
        if (_lastSnapshot.ValueKind != JsonValueKind.Object) return;
        var acct = _lastSnapshot.GetObj("account");
        var rows = new List<BlotterRow>();
        if (_blotterTab == "pos")
        {
            _gridBlotter.SetColumnHeaders("代码", "持仓数量", "开仓均价", "当前市值", "未实现盈亏");
            var posArr = acct.GetArr("positions");
            if (posArr.Count > 0)
            {
                foreach (var p in posArr)
                    rows.Add(new(p.GetStr("symbol"), JsonExt.FmtNum(p.GetDouble("qty", "quantity"), 5), JsonExt.FmtPx(p.GetDouble("avg_price")), JsonExt.FmtUsd(p.GetDouble("market_value")), JsonExt.FmtUsd(p.GetDouble("unrealized_pnl"))));
            }
            else if ((acct.GetDouble("position_qty") ?? 0) != 0)
            {
                if (_market == "crypto")
                {
                    double pVal = acct.GetDouble("position_value") ?? 0;
                    double pPnl = acct.GetDouble("total_pnl") ?? 0;
                    rows.Add(new(_symbol, JsonExt.FmtNum(acct.GetDouble("position_qty"), 5), JsonExt.FmtPx(acct.GetDouble("position_avg_price")), $"{pVal:N2} USDT", $"{(pPnl >= 0 ? "+" : "")}{pPnl:N2} USDT"));
                }
                else
                {
                    rows.Add(new(_symbol, JsonExt.FmtNum(acct.GetDouble("position_qty"), 5), JsonExt.FmtPx(acct.GetDouble("position_avg_price")), JsonExt.FmtUsd(acct.GetDouble("position_value")), JsonExt.FmtUsd(acct.GetDouble("total_pnl"))));
                }
            }
        }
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
    }

    private async Task PreviewOrderAsync()
    {
        if (!double.TryParse((_txtUsd.Text ?? "").Trim(), out double amt) || amt <= 0)
        {
            ShowOrderMsg("请输入有效委托数量/金额"); return;
        }
        string orderType = UiFactory.GetComboTag(_cmbOrderType, "MARKET");
        string sizeMode = UiFactory.GetComboTag(_cmbSizeMode, "usd");
        string tif = UiFactory.GetComboTag(_cmbTif, "GTC");
        double? limitPx = double.TryParse((_txtLimitPx.Text ?? "").Trim(), out double lp) && lp > 0 ? lp : null;
        double? slPx = double.TryParse((_txtSlPx.Text ?? "").Trim(), out double sl) && sl > 0 ? sl : null;
        double? tpPx = double.TryParse((_txtTpPx.Text ?? "").Trim(), out double tp) && tp > 0 ? tp : null;

        var res = await _host.Api.PostAsync("/api/terminal/order-preview", new
        {
            market = _market, symbol = _symbol, side = _side, order_type = orderType, size_mode = sizeMode,
            amount = amt, limit_price = limitPx, tif, post_only = orderType == "POST_ONLY",
            reduce_only = _chkReduceOnly.IsChecked == true, stop_loss_price = slPx, take_profit_price = tpPx, mode = _mode,
        });
        if (!res.Ok) { ShowOrderMsg($"预检失败：{res.Error}"); return; }
        var d = res.Data;
        var warns = d.GetArr("warnings").Select(x => x.GetStr()).Where(x => !string.IsNullOrWhiteSpace(x)).ToList();
        string warnLine = warns.Count > 0 ? $"\n风控提示：{string.Join("；", warns)}" : "";
        string feeUnit = _market == "crypto" ? $"{d.GetNum("est_fee_usd"):F3} USDT" : $"${d.GetNum("est_fee_usd"):F3}";
        ShowOrderMsg($"预估成交 {d.GetNum("qty"):0.####} · 冲击 {d.GetNum("est_impact_bps"):F2}bp · 费 {feeUnit} · 集中度 {d.GetNum("post_trade_concentration_pct"):F1}%{warnLine}");
    }

    private async Task SubmitOrderAsync()
    {
        if (!double.TryParse((_txtUsd.Text ?? "").Trim(), out double amt) || amt <= 0)
        {
            ShowOrderMsg("请输入有效委托量"); return;
        }
        string orderType = UiFactory.GetComboTag(_cmbOrderType, "MARKET");
        string sizeMode = UiFactory.GetComboTag(_cmbSizeMode, "usd");
        string tif = UiFactory.GetComboTag(_cmbTif, "GTC");
        double? limitPx = double.TryParse((_txtLimitPx.Text ?? "").Trim(), out double lp) && lp > 0 ? lp : null;
        double? slPx = double.TryParse((_txtSlPx.Text ?? "").Trim(), out double sl) && sl > 0 ? sl : null;
        double? tpPx = double.TryParse((_txtTpPx.Text ?? "").Trim(), out double tp) && tp > 0 ? tp : null;
        bool live = _mode == "live";
        if (live && !_fastOrderEnabled)
        {
            string? typed = await PrismDialog.ShowPromptAsync("实盘下单二次确认", $"{_side} {_symbol} · {amt:N2} ({sizeMode}) · {orderType} · {tif}", $"请输入 {_symbol} 确认：", PrismDialogTone.Danger, "确认实盘下单", "取消",
                s => string.Equals(s, _symbol, StringComparison.OrdinalIgnoreCase) ? null : $"请输入准确的 {_symbol}");
            if (string.IsNullOrEmpty(typed)) { ShowOrderMsg("已取消"); return; }
        }

        ShowOrderMsg("提交中…");
        var res = await _host.Api.PostAsync("/api/terminal/order", new
        {
            market = _market, symbol = _symbol, side = _side, order_type = orderType, size_mode = sizeMode,
            amount = amt, limit_price = orderType is "LIMIT" or "POST_ONLY" or "STOP_LIMIT" ? limitPx : null,
            tif, post_only = orderType == "POST_ONLY", reduce_only = _chkReduceOnly.IsChecked == true,
            stop_loss_price = slPx, take_profit_price = tpPx, mode = _mode,
            fast_order = _fastOrderEnabled || !live, live_confirmed = live, confirm_symbol = live ? _symbol : "",
        });
        if (res.Ok && res.Data.GetBool(true, "ok"))
        {
            ShowOrderMsg($"已提交 {_side} {_symbol} ({orderType}/{tif})");
            _host.Notify($"订单已提交：{_side} {_symbol} ({orderType})");
            await RefreshAsync(true);
        }
        else
        {
            ShowOrderMsg(res.Error);
            _host.Notify($"下单失败：{res.Error}", true);
        }
    }

    private async Task CancelSelectedOrderAsync()
    {
        if (_gridBlotter.SelectedItem is not BlotterRow r || string.IsNullOrEmpty(r.OrderId)) { _host.Notify("请先在「活动挂单」选中一条记录", true); return; }
        var res = await _host.Api.PostAsync("/api/terminal/cancel", new { market = _market, mode = _mode, order_id = r.OrderId });
        _host.Notify(res.Ok ? "已撤单" : res.Error, !res.Ok);
        await RefreshAsync(true);
    }

    private async Task FlattenCurrentAsync()
    {
        bool ok = await PrismDialog.ShowConfirmAsync("平掉当前标的", $"确认立即平掉 {_symbol} 全部持仓？", PrismDialogTone.Danger, "确认平仓");
        if (!ok) return;
        var res = await _host.Api.PostAsync("/api/terminal/flatten", new { market = _market, symbol = _symbol, mode = _mode });
        _host.Notify(res.Ok ? $"已平仓 {_symbol}" : res.Error, !res.Ok);
        await RefreshAsync(true);
    }

    private async Task ResetPaperAsync()
    {
        bool ok = await PrismDialog.ShowConfirmAsync("重置模拟盘", "将重置当前市场模拟盘余额至初始资金，确定？", PrismDialogTone.Warning, "确认重置");
        if (!ok) return;
        var res = await _host.Api.PostAsync("/api/terminal/reset-paper", new { market = _market });
        _host.Notify(res.Ok ? "模拟盘已重置" : res.Error, !res.Ok);
        await RefreshAsync(true);
    }

    private async Task RefreshWatchQuotesAsync(string market)
    {
        if (_watchQuotePollInFlight) return;
        _watchQuotePollInFlight = true;
        try
        {
            var prevPrices = new Dictionary<string, double>(StringComparer.OrdinalIgnoreCase);
            foreach (var kv in _watchQuotes) prevPrices[kv.Key] = kv.Value.Px;
            var watchSyms = WatchlistService.GetOrdered(market).Select(x => x.Symbol).ToList();
            string symsQuery = Uri.EscapeDataString(string.Join(",", watchSyms.Take(30)));

            if (market == "crypto")
            {
                var tOmni = _host.Api.GetAsync("/api/crypto/omni", suppressAuthEvent: true, timeoutSec: 12);
                var tMtmC = _host.Api.GetAsync($"/api/realtime/mtm?domain=crypto&symbols={symsQuery}", suppressAuthEvent: true, timeoutSec: 12);
                await Task.WhenAll(tOmni, tMtmC);
                if (_market != "crypto") return;
                bool updated = false;
                if (tOmni.Result.Ok)
                {
                    var rows = tOmni.Result.Data.GetObj("scan").GetArr("rows");
                    if (rows.Count == 0) rows = tOmni.Result.Data.GetArr("scan_rows");
                    if (rows.Count == 0) rows = tOmni.Result.Data.GetArr("opportunities");
                    foreach (var row in rows)
                    {
                        string sym = row.GetStr("symbol").ToUpperInvariant();
                        double px = row.GetDbl("mark_price", row.GetDbl("price", row.GetDbl("last_price")));
                        double pct = row.GetDbl("change_24h_pct", row.GetDbl("ret_24h_pct", row.GetDbl("change_pct")));
                        if (!string.IsNullOrEmpty(sym) && px > 0) { _watchQuotes[sym] = (px, pct); updated = true; }
                    }
                }
                if (tMtmC.Result.Ok)
                {
                    var mq = tMtmC.Result.Data.GetObj("quotes");
                    if (mq.ValueKind != JsonValueKind.Object) mq = tMtmC.Result.Data.GetObj("mtm").GetObj("quotes");
                    if (mq.ValueKind == JsonValueKind.Object)
                    {
                        foreach (var kv in mq.EnumerateObject())
                        {
                            string sym = kv.Name.ToUpperInvariant();
                            double px = kv.Value.GetDbl("price", kv.Value.GetDbl("last"));
                            double pct = kv.Value.GetDbl("change_pct", kv.Value.GetDbl("change_24h_pct"));
                            if (px > 0)
                            {
                                double keepPct = pct != 0 ? pct : (_watchQuotes.TryGetValue(sym, out var oldC) ? oldC.ChgPct : 0);
                                _watchQuotes[sym] = (px, keepPct);
                                updated = true;
                            }
                        }
                    }
                }
                // 对仍未拿到价格的自选永续标的（如 LTCUSDT / DOTUSDT）并发兜底拉取一次实时报价
                var missingCrypto = watchSyms.Where(s => !_watchQuotes.TryGetValue(s, out var q) || q.Px <= 0).Take(6).ToList();
                if (missingCrypto.Count > 0)
                {
                    var tasks = missingCrypto.Select(async s =>
                    {
                        var kr = await _host.Api.GetAsync($"/api/terminal/book-trades?market=crypto&symbol={Uri.EscapeDataString(s)}", suppressAuthEvent: true, timeoutSec: 8);
                        if (!kr.Ok) return;
                        var bk = kr.Data.GetObj("book");
                        double px = bk.GetDouble("last_price", "mid_price") ?? 0;
                        double pct = bk.GetObj("day_stats").GetDouble("net_pct") ?? 0;
                        if (px > 0) _watchQuotes[s] = (px, pct);
                    }).ToArray();
                    await Task.WhenAll(tasks);
                    updated = true;
                }
                if (updated && _market == "crypto") UpdateWatchQuotesInPlace(prevPrices);
            }
            else
            {
                var r = await _host.Api.GetAsync($"/api/realtime/mtm?domain=tradfi&symbols={symsQuery}", suppressAuthEvent: true, timeoutSec: 12);
                if (!r.Ok || _market != "tradfi") return;
                var mtm = r.Data.GetObj("mtm");
                var qs = mtm.GetObj("quotes");
                bool updated = false;
                if (qs.ValueKind == JsonValueKind.Object)
                {
                    foreach (var kv in qs.EnumerateObject())
                    {
                        double px = kv.Value.GetDbl("price", kv.Value.GetDbl("last"));
                        double pct = kv.Value.GetDbl("change_pct", kv.Value.GetDbl("pct_change"));
                        if (px > 0) { _watchQuotes[kv.Name] = (px, pct); updated = true; }
                    }
                }
                // 对仍未拿到价格的自选美股（如新加标的或首次同步中的 AVGO/MU）并发补齐实时报价
                var missingUs = watchSyms.Where(s => !_watchQuotes.TryGetValue(s, out var q) || q.Px <= 0).Take(6).ToList();
                if (missingUs.Count > 0)
                {
                    var tasks = missingUs.Select(async s =>
                    {
                        var kr = await _host.Api.GetAsync($"/api/terminal/book-trades?market=tradfi&symbol={Uri.EscapeDataString(s)}", suppressAuthEvent: true, timeoutSec: 8);
                        if (!kr.Ok) return;
                        var bk = kr.Data.GetObj("book");
                        double px = bk.GetDouble("last_price", "mid_price") ?? 0;
                        double pct = bk.GetObj("day_stats").GetDouble("net_pct") ?? 0;
                        if (px > 0) _watchQuotes[s] = (px, pct);
                    }).ToArray();
                    await Task.WhenAll(tasks);
                    updated = true;
                }
                if (updated && _market == "tradfi") UpdateWatchQuotesInPlace(prevPrices);
            }
        }
        catch { }
        finally { _watchQuotePollInFlight = false; }
    }

    private void ShowOrderMsg(string msg) { _txtOrderMsg.Text = msg; _txtOrderMsg.IsVisible = !string.IsNullOrWhiteSpace(msg); }

    private const string TradePrefsFile = "desktop_trade_prefs.json";

    private void LoadFastOrderPref()
    {
        try
        {
            string? raw = DesktopPaths.TryReadConfigText(TradePrefsFile);
            if (!string.IsNullOrWhiteSpace(raw))
            {
                using var doc = JsonDocument.Parse(raw);
                if (doc.RootElement.TryGetProperty("fast_order_enabled", out var v) && v.ValueKind is JsonValueKind.True or JsonValueKind.False)
                {
                    _fastOrderEnabled = v.GetBoolean();
                    return;
                }
            }
        }
        catch { }
        try { using var k = Registry.CurrentUser.OpenSubKey(DesktopPrefRegPath, false); _fastOrderEnabled = Convert.ToInt32(k?.GetValue("FastOrderEnabled") ?? 0) != 0; } catch { }
    }

    private static void SaveFastOrderPref(bool on)
    {
        DesktopPaths.WriteJsonAtomic(TradePrefsFile, new { fast_order_enabled = on }, indented: false);
    }

    public void Dispose()
    {
        _fastPollTimer.Stop();
        try { _cryptoWs.Dispose(); } catch { }
    }
}

