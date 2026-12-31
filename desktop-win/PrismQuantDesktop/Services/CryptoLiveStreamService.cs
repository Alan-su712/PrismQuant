using System.Net;
using System.Net.WebSockets;
using System.Text;
using System.Text.Json;
using PrismQuantDesktop.Controls;

namespace PrismQuantDesktop.Services;

public sealed record LiveBookLevel(double Price, double Qty);
public sealed record LiveBookSnapshot(
    string Symbol,
    List<LiveBookLevel> Asks,
    List<LiveBookLevel> Bids,
    double BestBid,
    double BestAsk,
    double MidPrice,
    double SpreadBps,
    string Venue = "BINANCE",
    double? MarkPrice = null,
    double? FundingRatePct = null);

public sealed record LiveTradeTick(double Price, double Qty, bool IsSell, string TimeStr)
{
    public string Symbol { get; init; } = "";
    public long TimeMs { get; init; }
}

// 只建立所选交易所与产品的公开行情连接。每个连接都要收到有效盘口后才算可用。
public sealed class CryptoLiveStreamService : IDisposable
{
    internal const string BinancePerpetualEndpoint = "wss://fstream.binance.com/public/stream";
    private readonly object _gate = new();
    private CancellationTokenSource? _cts;
    private string _activeKey = "";
    private string _activeInterval = "";
    private volatile bool _connected;

    public bool IsConnected => _connected;
    public string ActiveVenue { get; private set; } = "binance";
    public event Action<bool>? ConnectionStateChanged;
    public event Action<LiveBookSnapshot>? BookReceived;
    public event Action<LiveTradeTick>? TradeReceived;
    public event Action<string, string, CandleBar, long>? KlineReceived;

    public void Start(string symbol, string interval, string venue = "binance", string product = "spot")
    {
        string sym = symbol.Trim().ToUpperInvariant();
        if (!ChartFeed.SpotPair(sym) || product == "perpetual" && !sym.EndsWith("USDT", StringComparison.Ordinal)
            || interval is not ("1s" or "1m" or "5m" or "15m" or "30m" or "1h" or "4h" or "1d")
            || venue is not ("binance" or "bybit" or "okx" or "bitget")
            || product != "perpetual" && (product != "spot" || venue != "binance"))
        {
            Stop();
            return;
        }
        // 切换常驻周期只改过滤条件，保留同一产品的盘口连接。
        string group = product == "perpetual" || ResidentMarket.Periods.Contains(interval) ? "" : interval;
        string key = $"{venue}:{product}:{sym}:{group}";
        CancellationTokenSource cts;
        lock (_gate)
        {
            _activeInterval = interval;
            if (_activeKey == key && _cts != null) return;
            Stop();
            _activeKey = key;
            ActiveVenue = venue;
            cts = _cts = new CancellationTokenSource();
        }
        _ = Task.Run(async () =>
        {
            try { await RunLoopAsync(venue, product, sym, interval, cts.Token).ConfigureAwait(false); }
            finally { cts.Dispose(); }
        });
    }

    public void Stop()
    {
        lock (_gate)
        {
            _activeKey = "";
            _cts?.Cancel();
            _cts = null;
            SetConnected(false);
        }
    }

    private void SetConnected(bool connected)
    {
        if (_connected == connected) return;
        _connected = connected;
        ConnectionStateChanged?.Invoke(connected);
    }

    // 将代理文件检查移出逐帧路径，握手和静默期间同样监测，失效时取消本次连接。
    private static async Task WatchProxyAsync(string pin, CancellationTokenSource connection)
    {
        using var timer = new PeriodicTimer(TimeSpan.FromMilliseconds(500));
        try
        {
            while (await timer.WaitForNextTickAsync(connection.Token).ConfigureAwait(false))
                if (MarketProxy.Read() != pin) break;
        }
        catch (OperationCanceledException) { return; }
        catch (IOException) { }
        connection.Cancel();
    }

    private async Task RunLoopAsync(string venue, string product, string symbol, string interval, CancellationToken ct)
    {
        int delay = 800;
        bool alternateSpot = false;
        var buffer = new byte[64 * 1024];
        while (!ct.IsCancellationRequested)
        {
            var stream = new PublicDepthStream(venue, product, symbol, interval);
            using var socket = new ClientWebSocket();
            Task pinWatch = Task.CompletedTask;
            using var timeout = CancellationTokenSource.CreateLinkedTokenSource(ct);
            socket.Options.KeepAliveInterval = TimeSpan.FromSeconds(15);
            Task Send(string payload) => socket.SendAsync(new ArraySegment<byte>(Encoding.UTF8.GetBytes(payload)),
                WebSocketMessageType.Text, true, timeout.Token);
            try
            {
                string pin = MarketProxy.Read();
                socket.Options.Proxy = new WebProxy(pin, false);
                pinWatch = WatchProxyAsync(pin, timeout);
                timeout.CancelAfter(TimeSpan.FromSeconds(6));
                // 只切换同一交易所的现货入口。重连仍经过同一条指定隧道。
                var endpoint = new Uri(stream.Endpoint);
                if (venue == "binance" && product == "spot")
                {
                    if (alternateSpot) endpoint = new UriBuilder(endpoint) { Host = "data-stream.binance.vision" }.Uri;
                    alternateSpot = !alternateSpot;
                }
                await socket.ConnectAsync(endpoint, timeout.Token).ConfigureAwait(false);
                if (stream.Subscribe is { } sub) await Send(sub).ConfigureAwait(false);
                timeout.CancelAfter(TimeSpan.FromSeconds(12));
                long lastPing = Environment.TickCount64;
                while (socket.State == WebSocketState.Open && !timeout.IsCancellationRequested)
                {
                    int count = 0;
                    ValueWebSocketReceiveResult part;
                    do
                    {
                        if (count == buffer.Length) throw new InvalidDataException("行情帧过长");
                        part = await socket.ReceiveAsync(buffer.AsMemory(count), timeout.Token).ConfigureAwait(false);
                        count += part.Count;
                    } while (!part.EndOfMessage && part.MessageType != WebSocketMessageType.Close);
                    if (part.MessageType == WebSocketMessageType.Close) break;
                    if (timeout.IsCancellationRequested) break;
                    if (stream.Heartbeat is { } ping && Environment.TickCount64 - lastPing > 15000)
                    {
                        await Send(ping).ConfigureAwait(false);
                        lastPing = Environment.TickCount64;
                    }
                    if (count == 0 || part.MessageType != WebSocketMessageType.Text || buffer[0] != '{') continue;
                    using var doc = JsonDocument.Parse(new ReadOnlyMemory<byte>(buffer, 0, count));
                    var message = doc.RootElement;
                    var snapshot = stream.Read(message);
                    lock (_gate)
                    {
                        if (ct.IsCancellationRequested) return;
                        if (snapshot != null)
                        {
                            timeout.CancelAfter(TimeSpan.FromSeconds(4));
                            delay = 800;
                            SetConnected(true);
                            BookReceived?.Invoke(snapshot);
                        }
                        else if (product == "spot") ReadSpot(message, symbol, _activeInterval);
                    }
                }
            }
            catch (Exception ex) when (ex is WebSocketException or OperationCanceledException or JsonException
                or InvalidDataException or IOException or System.Net.Http.HttpRequestException) { }
            finally
            {
                timeout.Cancel();
                await pinWatch.ConfigureAwait(false);
                lock (_gate)
                    if (!ct.IsCancellationRequested) SetConnected(false);
            }
            try { await Task.Delay(delay, ct).ConfigureAwait(false); }
            catch (OperationCanceledException) { break; }
            delay = Math.Min(10000, delay * 2);
        }
    }

    private void ReadSpot(JsonElement root, string symbol, string interval)
    {
        string stream = root.GetStr("stream");
        var data = root.GetObj("data");
        if (data.GetStr("s") != symbol) return;
        if (TradeReceived == null && stream.EndsWith("@aggTrade", StringComparison.Ordinal)) return;
        string lower = symbol.ToLowerInvariant();
        if (stream == $"{lower}@aggTrade" && data.GetDouble("p") is > 0 and double price
            && data.GetDouble("q") is > 0 and double qty && data.GetDouble("T") is > 0 and < 253402300799999 and double ts)
        {
            string clock = DateTimeOffset.FromUnixTimeMilliseconds((long)ts).AtDisplayZone().DateTime.ToString("HH:mm:ss");
            TradeReceived?.Invoke(new LiveTradeTick(price, qty, data.GetBool("m"), clock) { Symbol = symbol, TimeMs = (long)ts });
            return;
        }
        var k = data.GetObj("k");
        if (stream != $"{lower}@kline_{interval}" || k.GetStr("s") != symbol || k.GetStr("i") != interval) return;
        var bar = new CandleBar((long)k.GetDbl("t") / 1000, k.GetDbl("o"), k.GetDbl("h"), k.GetDbl("l"), k.GetDbl("c"), k.GetDbl("v"));
        if (bar.Ts > 0 && bar.Low > 0 && bar.High >= Math.Max(bar.Open, bar.Close)
            && bar.Low <= Math.Min(bar.Open, bar.Close) && bar.Volume >= 0)
            KlineReceived?.Invoke(symbol, interval, bar, (long)Math.Min(data.GetNum("E"), k.GetDouble("T") ?? double.MaxValue));
    }

    public void Dispose() => Stop();
}
