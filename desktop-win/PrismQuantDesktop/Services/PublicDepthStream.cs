using System.Text.Json;

namespace PrismQuantDesktop.Services;

// 每次建立连接都创建新的盘口，避免把上个标的或上次断线前的档位带到新连接。
internal sealed class PublicDepthStream
{
    private readonly SortedList<double, double> _asks = new(10);
    private readonly SortedList<double, double> _bids = new(10, Comparer<double>.Create((a, b) => b.CompareTo(a)));
    private long _lastSequence;
    private readonly string _instrument;
    private readonly string _symbol;
    private readonly string _venue;
    private readonly string _product;
    private readonly string _topic;

    public string Endpoint { get; }
    public string? Subscribe { get; }
    public string? Heartbeat => _venue switch { "bybit" => "{\"op\":\"ping\"}", "bitget" or "okx" => "ping", _ => null };

    public PublicDepthStream(string venue, string product, string symbol, string interval)
    {
        _venue = venue;
        _product = product;
        _symbol = symbol;
        _instrument = venue == "okx" ? $"{symbol[..^4]}-USDT-SWAP" : symbol;
        string lower = symbol.ToLowerInvariant();
        _topic = venue == "bybit" ? $"orderbook.50.{symbol}" : $"{lower}@depth10@100ms";
        string Candles() => string.Join("/", ResidentMarket.Periods.Contains(interval)
            ? ResidentMarket.Periods.Select(iv => $"{lower}@kline_{iv}")
            : [$"{lower}@kline_{interval}"]);
        Endpoint = (venue, product) switch
        {
            ("binance", "spot") => $"wss://stream.binance.com/stream?streams={_topic}/{lower}@aggTrade/{Candles()}",
            ("binance", "perpetual") => $"{CryptoLiveStreamService.BinancePerpetualEndpoint}?streams={_topic}",
            ("bybit", "perpetual") => "wss://stream.bybit.com/v5/public/linear",
            ("okx", "perpetual") => "wss://ws.okx.com/ws/v5/public",
            ("bitget", "perpetual") => "wss://ws.bitget.com/v2/ws/public",
            _ => throw new ArgumentException("不支持的公开行情产品"),
        };
        Subscribe = venue switch
        {
            "bybit" => JsonSerializer.Serialize(new { op = "subscribe", args = new[] { _topic } }),
            "okx" => JsonSerializer.Serialize(new { op = "subscribe", args = new[] { new { channel = "books5", instId = _instrument } } }),
            "bitget" => JsonSerializer.Serialize(new { op = "subscribe", args = new[] { new { channel = "books5", instType = "USDT-FUTURES", instId = _instrument } } }),
            _ => null,
        };
    }

    public LiveBookSnapshot? Read(JsonElement message)
    {
        var data = message.GetObj("data");
        bool delta = false;
        string asks = "asks", bids = "bids";
        long sequence;
        switch (_venue)
        {
            case "bybit":
                if (message.GetStr("topic") != _topic || data.GetStr("s") != _symbol) return null;
                string type = message.GetStr("type");
                if (type is not ("snapshot" or "delta")) return null;
                delta = type == "delta";
                sequence = Sequence(data, "u");
                if (sequence <= 0 || delta && (_lastSequence == 0 || sequence <= _lastSequence)) return null;
                if (!delta && sequence != 1 && sequence < _lastSequence) return null;
                long previous = Sequence(data, "pu");
                if (delta && previous > 0 && previous != _lastSequence)
                    throw new System.IO.InvalidDataException("盘口增量缺序，重新订阅");
                asks = "a";
                bids = "b";
                break;
            case "okx":
            case "bitget":
                var arg = message.GetObj("arg");
                if (arg.GetStr("instId") != _instrument || arg.GetStr("channel") != "books5" ||
                    message.GetStr("action") is not ("" or "snapshot") ||
                    _venue == "bitget" && message.GetStr("action") != "snapshot" ||
                    _venue == "bitget" && arg.GetStr("instType") != "USDT-FUTURES") return null;
                data = message.GetArr("data").FirstOrDefault();
                sequence = Sequence(data, "ts");
                if (sequence <= 0 || sequence < _lastSequence) return null;
                break;
            default:
                if (message.GetStr("stream") != _topic) return null;
                if (_product == "perpetual")
                {
                    if (data.GetStr("s") != _symbol || data.GetStr("e") != "depthUpdate") return null;
                    asks = "a";
                    bids = "b";
                }
                sequence = Sequence(data, _product == "spot" ? "lastUpdateId" : "u");
                if (sequence <= 0 || sequence <= _lastSequence) return null;
                break;
        }

        if (!delta) { _asks.Clear(); _bids.Clear(); }
        if (!Apply(_asks, data, asks) || !Apply(_bids, data, bids) ||
            _asks.Count == 0 || _bids.Count == 0 || _bids.Count > 50 || _asks.Count > 50 ||
            _asks.Keys[0] < _bids.Keys[0])
        {
            _lastSequence = 0;
            _asks.Clear();
            _bids.Clear();
            return null;
        }
        _lastSequence = sequence;
        double ask = _asks.Keys[0], bid = _bids.Keys[0], mid = (ask + bid) / 2;
        // 只复制前十档，卖盘从远到近、买盘从近到远。快照与后续盘口增量相互独立。
        int askCount = Math.Min(_asks.Count, 10), bidCount = Math.Min(_bids.Count, 10);
        var sell = new List<LiveBookLevel>(askCount);
        var buy = new List<LiveBookLevel>(bidCount);
        for (int i = askCount - 1; i >= 0; i--) sell.Add(new(_asks.Keys[i], _asks.Values[i]));
        for (int i = 0; i < bidCount; i++) buy.Add(new(_bids.Keys[i], _bids.Values[i]));
        return new LiveBookSnapshot(_symbol, sell, buy, bid, ask, mid, (ask - bid) / mid * 10000, $"{_venue}_{_product}");
    }

    private static long Sequence(JsonElement source, string key) => long.TryParse(source.GetStr(key), out long id) ? id : 0;

    private static bool Apply(SortedList<double, double> side, JsonElement data, string key)
    {
        // 单侧增量可能没有另一侧字段。
        if (!data.TryProp(key, out var changes) || changes.ValueKind != JsonValueKind.Array) return true;
        foreach (var row in changes.EnumerateArray())
        {
            var (price, size) = QuoteDisplay.Level(row);
            if (price <= 0 || size == null || size < 0) return false;
            if (size == 0) side.Remove(price);
            else side[price] = size.Value;
        }
        return true;
    }
}
