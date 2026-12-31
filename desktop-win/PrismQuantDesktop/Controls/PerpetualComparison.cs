using Avalonia;
using Avalonia.Controls;
using Avalonia.Layout;
using Avalonia.Media;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Controls;

/// <summary>只比较同一永续合约的最新成交。不同平台的数量单位、标记价和账户不参与报价比较。</summary>
internal sealed class PerpetualComparison : Grid
{
    private static readonly string[] Venues = ["binance", "bybit", "okx", "bitget"];
    private readonly WorkstationHost _host;
    private readonly SkiaMarketGrid _table = new() { FitRowHeight = 30, CellPadding = 6, EmptyText = "正在读取各交易所报价" };
    private readonly LineChartControl _line = new();
    private readonly DepthProfile _profile = new();
    private readonly TextBlock _emptyDepth = Caption("暂无同源双边挂单");
    private readonly TextBlock _detail = Caption("");
    private readonly TextBlock _summary = Caption("");
    private readonly TextBlock _status = Caption("");
    private readonly Button _switch = new() { Classes = { "ghost" }, Padding = new Thickness(9, 3), FontSize = UiScale.Caption };
    private readonly Dictionary<string, (Button Card, TextBlock Price, TextBlock Change, TextBlock Time)> _cards = [];
    private readonly Dictionary<string, QuoteBatch> _batches = [];
    private int _batchVersion, _detailVersion;
    private bool _changes, _reading;
    private string _symbol = "BTCUSDT";
    internal string Venue { get; private set; }
    private MarketChannel Source => new("crypto", Venue, "perpetual", true);

    private static TextBlock Caption(string value) => new()
    {
        Text = value, Classes = { "caption" }, FontSize = UiScale.Caption, VerticalAlignment = VerticalAlignment.Center,
        TextTrimming = TextTrimming.CharacterEllipsis,
    };

    internal PerpetualComparison(WorkstationHost host)
    {
        _host = host;
        string preferred = host.Channel("crypto").Venue;
        Venue = Venues.Contains(preferred) ? preferred : Venues[0];
        RowDefinitions = new RowDefinitions("Auto,*,Auto");
        RowSpacing = UiScale.Gap;
        var header = new Grid { ColumnDefinitions = new ColumnDefinitions("*,*,*,*"), ColumnSpacing = UiScale.Gap };
        foreach (string venue in Venues)
        {
            var channel = new MarketChannel("crypto", venue, "perpetual", true);
            var price = new TextBlock { FontSize = UiScale.Value, FontWeight = FontWeight.SemiBold, Classes = { "mono" } };
            var change = new TextBlock { FontSize = UiScale.Caption, Classes = { "mono" }, HorizontalAlignment = HorizontalAlignment.Right };
            var time = Caption("");
            var holder = new Grid { RowDefinitions = new RowDefinitions("Auto,Auto,Auto"), RowSpacing = UiScale.Unit };
            holder.Children.Add(new TextBlock { Text = channel.Name, FontSize = UiScale.Caption, FontWeight = FontWeight.Medium });
            holder.Children.Add(change);
            SetRow(price, 1);
            SetRow(time, 2);
            holder.Children.Add(price);
            holder.Children.Add(time);
            var card = new Button { Content = holder, Classes = { "ghost" }, Padding = new Thickness(13, 9),
                HorizontalContentAlignment = HorizontalAlignment.Stretch, HorizontalAlignment = HorizontalAlignment.Stretch };
            ToolTip.SetTip(card, $"切换右侧走势与深度至{channel.Label}，不会更换交易账户");
            card.Click += (_, _) =>
            {
                if (Venue == venue) return;
                Venue = venue;
                RenderCards();
                _ = ReadDetailAsync(false);
            };
            _cards.Add(venue, (card, price, change, time));
            SetColumn(card, header.Children.Count);
            header.Children.Add(card);
        }
        Children.Add(header);

        _switch.Click += (_, _) => { _changes = !_changes; RenderTable(); };
        _table.SelectionChanged += row =>
        {
            if (row is not string symbol || _symbol == symbol) return;
            _symbol = symbol;
            RenderCards();
            _ = ReadDetailAsync(false);
        };
        _table.RowDoubleClicked += row => { if (row is string symbol) Open(symbol); };
        var open = new Button { Content = "打开图表", Classes = { "ghost" }, FontSize = UiScale.Caption, Padding = new Thickness(9, 3) };
        open.Click += (_, _) => Open(_symbol);
        var heading = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Inset, Children = { _detail, open } };
        var right = new Grid { RowDefinitions = new RowDefinitions("1.2*,*"), RowSpacing = UiScale.Gap };
        var history = UiFactory.BentoPane("15 分钟走势", heading, _line);
        _emptyDepth.HorizontalAlignment = HorizontalAlignment.Center;
        var book = new Border { Classes = { "bento-pane" }, Child = new Grid { Children = { _profile, _emptyDepth } } };
        SetRow(book, 1);
        right.Children.Add(history);
        right.Children.Add(book);

        var main = new Grid { ColumnDefinitions = { UiFactory.ColStar(1.34, 530), UiFactory.ColFixed(8), UiFactory.ColStar(1, 360) } };
        var split = UiFactory.BentoSplitCol(8);
        SetColumn(split, 1);
        SetColumn(right, 2);
        main.Children.Add(UiFactory.BentoPane("永续合约  ·  USDT", _switch, _table));
        main.Children.Add(split);
        main.Children.Add(right);
        SetRow(main, 1);
        Children.Add(main);
        var foot = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), ColumnSpacing = UiScale.Gap };
        SetColumn(_status, 1);
        _summary.Text = "选择合约和交易所查看走势。价差按各平台最新成交计算，时间可能不同，不代表可成交价差。";
        foot.Children.Add(_summary);
        foot.Children.Add(_status);
        SetRow(foot, 2);
        Children.Add(foot);
        RenderCards();
        RenderTable();
    }

    private void Open(string symbol)
    {
        _host.SelectChannel("crypto", Venue == "binance" ? "binance_perpetual" : Venue);
        _host.OpenSymbolInTrade("crypto", symbol);
    }

    public void ApplyTheme(bool light, bool glass)
    {
        _line.IsLightTheme = light;
        _line.IsGlassBackdrop = glass;
        _profile.InvalidateVisual();
        RenderCards();
    }

    public void Stop()
    {
        _batchVersion++;
        _detailVersion++;
        _reading = false;
    }

    public async Task RefreshAsync(bool silent)
    {
        if (silent && _reading) return;
        int version = ++_batchVersion;
        _reading = true;
        var chart = ReadDetailAsync(silent);
        try
        {
            var symbols = WatchlistService.GetOrdered("crypto").Select(x => x.Symbol)
                .Where(s => s.EndsWith("USDT", StringComparison.Ordinal)).Prepend("BTCUSDT")
                .Distinct(StringComparer.OrdinalIgnoreCase).Take(40).ToHashSet(StringComparer.OrdinalIgnoreCase);
            foreach (string s in new[] { "ETHUSDT", "SOLUSDT", "XRPUSDT", "BNBUSDT", "DOGEUSDT", "AVAXUSDT",
                "LINKUSDT", "ADAUSDT", "SUIUSDT", "ARBUSDT", "OPUSDT" })
                if (symbols.Count < 40) symbols.Add(s);
            var responses = await Task.WhenAll(Venues.Select(id => QuoteBatch.ReadSelectedAsync(_host,
                new MarketChannel("crypto", id, "perpetual", true), symbols, silent ? TimeSpan.FromSeconds(8) : TimeSpan.Zero, compare: true)));
            if (version != _batchVersion) return;
            for (int i = 0; i < Venues.Length; i++) _batches[Venues[i]] = responses[i];
            _symbols = symbols.ToList();
            if (!symbols.Contains(_symbol))
            {
                _symbol = "BTCUSDT";
                chart = ReadDetailAsync(false);
            }
            _status.Text = $"{responses.Count(r => r.Available)} / 4  来源有报价" + (responses.Any(r => r.FromCache) ? "  ·  含缓存" : "");
            RenderCards();
            RenderTable();
            await chart;
        }
        finally { if (version == _batchVersion) _reading = false; }
    }

    private List<string> _symbols = [];

    private void RenderCards()
    {
        foreach (var (id, (card, price, change, time)) in _cards)
        {
            var batch = _batches.GetValueOrDefault(id);
            var q = batch?.Quotes.GetValueOrDefault(_symbol) ?? default;
            price.Text = QuoteDisplay.Price(q.Px);
            change.Text = QuoteDisplay.Change(q.Pct);
            change.Foreground = UiFactory.ResBrush(q.Pct switch { > 0 => "GainBrush", < 0 => "LossBrush", _ => "TextSecondaryBrush" });
            string stamp = batch?.Times.GetValueOrDefault(_symbol) is > 0 and long ms
                ? DateTimeOffset.FromUnixTimeMilliseconds(ms).AtDisplayZone().ToString("MM-dd HH:mm:ss") : "时间未提供";
            time.Text = $"{_symbol}  ·  {(q.Px > 0 ? stamp : "无可用成交")}";
            card.BorderBrush = UiFactory.ResBrush(id == Venue ? "AccentBlueBrush" : "BorderSubtleBrush");
        }
        _detail.Text = $"{_symbol}  ·  {Source.Name}";
    }

    private void RenderTable()
    {
        _switch.Content = _changes ? "查看最新价" : "查看 24 小时涨跌";
        var kind = _changes ? GridColKind.Pnl : GridColKind.Numeric;
        _table.SetColumns(new("合约", 0, 1.1f, GridColKind.Symbol),
            new("币安", 0, 1, kind), new("Bybit", 0, 1, kind), new("OKX", 0, 1, kind),
            new("Bitget", 0, 1, kind), new("价差 bp", 0, .9f, GridColKind.Numeric));
        _table.SetRows(_symbols, symbol =>
        {
            var quotes = Venues.Select(v => _batches[v].Quotes.GetValueOrDefault(symbol)).ToArray();
            var valid = quotes.Where(q => q.Px > 0).Select(q => q.Px).ToArray();
            string range = valid.Length < 2 ? "—" : ((valid.Max() / valid.Min() - 1) * 10000).ToString("0.00");
            return [symbol[..^4], ..quotes.Select(q => _changes ? QuoteDisplay.Change(q.Pct) : QuoteDisplay.Price(q.Px)), range];
        });
        _table.Highlight(_symbol);
    }

    private async Task ReadDetailAsync(bool silent)
    {
        int version = ++_detailVersion;
        string symbol = _symbol;
        var channel = Source;
        if (!silent)
        {
            _line.SetData([]);
            _line.SetLoading(true, "读取同源走势");
            _profile.Update(null, "");
            _emptyDepth.IsVisible = true;
        }
        var candles = _host.Api.GetSwrAsync(channel.CandleUrl(symbol, "15m", 96), TimeSpan.FromMinutes(1),
            forceNetwork: !silent, suppressAuthEvent: true, timeoutSec: 10);
        var result = await _host.Api.GetSwrAsync(channel.BookUrl(symbol) + "&quotes_only=1", TimeSpan.FromSeconds(6),
            forceNetwork: !silent, suppressAuthEvent: true, timeoutSec: 9);
        if (version != _detailVersion) return;
        var levels = result.Ok && channel.TryBook(result.Data, symbol, out var book)
            ? QuoteDisplay.ReadDepth(book, 10) : null;
        _emptyDepth.IsVisible = levels is not { Bids.Count: > 0, Asks.Count: > 0 } || levels.Asks[^1].Price <= levels.Bids[^1].Price;
        _profile.Update(_emptyDepth.IsVisible ? null : levels,
            $"累计深度 · {levels?.Unit}  {QuoteDisplay.SpreadText(levels?.Spread)}" + (result.FromCache ? "  缓存" : ""));
        var chart = await candles;
        if (version != _detailVersion) return;
        _line.EmptyText = $"{channel.Name}暂无同源历史";
        var points = chart.Ok && channel.AcceptsCandles(chart.Data, symbol, "15m")
            ? chart.Data.GetObj("klines").GetArr("candles").TakeLast(96).ToList() : [];
        var values = points.Select(c => c.GetDouble("c", "close") is > 0 and double p ? p : double.NaN).ToArray();
        var labels = points.Select(c =>
        {
            long t = (long)c.GetNum("t", c.GetNum("time"));
            if (t > 100_000_000_000) t /= 1000;
            return t is > 0 and <= 253402300799 ? DateTimeOffset.FromUnixTimeSeconds(t).AtDisplayZone().ToString("HH:mm") : "";
        }).ToList();
        _line.SetData(values.Count(double.IsFinite) < 2 ? [] :
            [new ChartSeries(chart.FromCache ? "收盘 · 缓存" : "收盘", Color.Parse("#428AF2"), values, true)], labels);
    }
}
