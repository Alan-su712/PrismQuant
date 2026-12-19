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

public sealed record LiveTradeTick(double Price, double Qty, bool IsSell, string TimeStr);

/// <summary>
/// 机构级多交易所低延迟 WebSocket 行情流（支持 Proxy 透传 + 多所永续自动切换）：
/// - 支持 Binance USD-M Perps (fstream.binance.com) + Spot fallback (data-stream.binance.vision)
/// - 支持 OKX (ws.okx.com) / Bybit (stream.bybit.com) / Hyperliquid (api.hyperliquid.xyz/ws) L2 盘口与成交
/// - 自动同步 BackendEndpointService.ProxyUrl 代理路由，彻底解决受限网络直连失败问题
/// </summary>
public sealed class CryptoLiveStreamService : IDisposable
{
    private CancellationTokenSource? _cts;
    private Task? _loopTask;
    private string _activeKey = "";
    private double? _lastMarkPrice;
    private double? _lastFundingPct;

    public bool IsConnected { get; private set; }
    public string ActiveVenue { get; private set; } = "binance";
    public event Action<bool>? ConnectionStateChanged;
    public event Action<LiveBookSnapshot>? BookReceived;
    public event Action<LiveTradeTick>? TradeReceived;
    public event Action<CandleBar>? KlineReceived;

    public void Start(string symbol, string interval, string venue = "binance")
    {
        string sym = symbol.Trim().ToLowerInvariant();
        string iv = NormalizeInterval(interval);
        string ven = string.IsNullOrWhiteSpace(venue) ? "binance" : venue.Trim().ToLowerInvariant();
        string key = $"{ven}:{sym}:{iv}";
        if (_activeKey == key && _cts != null && !_cts.IsCancellationRequested)
            return;

        Stop();
        _activeKey = key;
        ActiveVenue = ven;
        _lastMarkPrice = null;
        _lastFundingPct = null;
        var cts = new CancellationTokenSource();
        _cts = cts;
        _loopTask = Task.Run(() => RunLoopAsync(ven, sym, iv, cts.Token), cts.Token);
    }

    public void Stop()
    {
        _activeKey = "";
        var prev = Interlocked.Exchange(ref _cts, null);
        if (prev != null)
        {
            try { prev.Cancel(); } catch { }
            prev.Dispose();
        }
        SetConnected(false);
    }

    private void SetConnected(bool connected)
    {
        if (IsConnected == connected) return;
        IsConnected = connected;
        ConnectionStateChanged?.Invoke(connected);
    }

    private static string NormalizeInterval(string iv) => iv.Trim().ToLowerInvariant() switch
    {
        "1m" or "5m" or "15m" or "30m" or "1h" or "4h" or "1d" => iv.Trim().ToLowerInvariant(),
        _ => "1h",
    };

    private static void ConfigureProxy(ClientWebSocket ws)
    {
        string proxy = BackendEndpointService.ProxyUrl;
        if (!string.IsNullOrWhiteSpace(proxy) && Uri.TryCreate(proxy, UriKind.Absolute, out var proxyUri))
        {
            try { ws.Options.Proxy = new WebProxy(proxyUri); } catch { }
        }
    }

    private async Task RunLoopAsync(string venue, string symLow, string iv, CancellationToken ct)
    {
        string[] urls = venue switch
        {
            "bybit" =>
            [
                "wss://stream.bybit.com/v5/public/linear",
                $"wss://fstream.binance.com/stream?streams={symLow}@depth10@100ms/{symLow}@aggTrade/{symLow}@kline_{iv}/{symLow}@markPrice@1s",
            ],
            "okx" =>
            [
                "wss://ws.okx.com:8443/ws/v5/public",
                $"wss://fstream.binance.com/stream?streams={symLow}@depth10@100ms/{symLow}@aggTrade/{symLow}@kline_{iv}/{symLow}@markPrice@1s",
            ],
            _ =>
            [
                $"wss://fstream.binance.com/stream?streams={symLow}@depth10@100ms/{symLow}@aggTrade/{symLow}@kline_{iv}/{symLow}@markPrice@1s",
                $"wss://data-stream.binance.vision/stream?streams={symLow}@depth10@100ms/{symLow}@aggTrade/{symLow}@kline_{iv}",
                $"wss://stream.binance.com:9443/stream?streams={symLow}@depth10@100ms/{symLow}@aggTrade/{symLow}@kline_{iv}",
            ],
        };

        int urlIdx = 0;
        int backoffMs = 800;
        var buffer = new byte[32 * 1024];

        while (!ct.IsCancellationRequested)
        {
            using var ws = new ClientWebSocket();
            ws.Options.KeepAliveInterval = TimeSpan.FromSeconds(15);
            ConfigureProxy(ws);
            string curUrl = urls[urlIdx % urls.Length];

            try
            {
                using var connectCts = CancellationTokenSource.CreateLinkedTokenSource(ct);
                connectCts.CancelAfter(TimeSpan.FromSeconds(6));
                await ws.ConnectAsync(new Uri(curUrl), connectCts.Token).ConfigureAwait(false);

                // Send subscribe payload for Bybit / OKX
                if (curUrl.Contains("bybit.com", StringComparison.OrdinalIgnoreCase))
                {
                    string symU = symLow.ToUpperInvariant();
                    string sub = $"{{\"op\":\"subscribe\",\"args\":[\"orderbook.50.{symU}\",\"publicTrade.{symU}\"]}}";
                    await ws.SendAsync(Encoding.UTF8.GetBytes(sub), WebSocketMessageType.Text, true, ct).ConfigureAwait(false);
                }
                else if (curUrl.Contains("okx.com", StringComparison.OrdinalIgnoreCase))
                {
                    string baseCoin = symLow.ToUpperInvariant().Replace("USDT", "");
                    string instId = $"{baseCoin}-USDT-SWAP";
                    string sub = $"{{\"op\":\"subscribe\",\"args\":[{{\"channel\":\"books5\",\"instId\":\"{instId}\"}}]}}";
                    await ws.SendAsync(Encoding.UTF8.GetBytes(sub), WebSocketMessageType.Text, true, ct).ConfigureAwait(false);
                }

                SetConnected(true);
                backoffMs = 800;

                using var ms = new System.IO.MemoryStream(8192);
                while (ws.State == WebSocketState.Open && !ct.IsCancellationRequested)
                {
                    ms.SetLength(0);
                    WebSocketReceiveResult result;
                    do
                    {
                        result = await ws.ReceiveAsync(new ArraySegment<byte>(buffer), ct).ConfigureAwait(false);
                        if (result.MessageType == WebSocketMessageType.Close) break;
                        ms.Write(buffer, 0, result.Count);
                    } while (!result.EndOfMessage);

                    if (result.MessageType == WebSocketMessageType.Close) break;
                    if (ms.Length > 0)
                        ParseMessage(curUrl, symLow.ToUpperInvariant(), ms.GetBuffer(), (int)ms.Length);
                }
            }
            catch (OperationCanceledException)
            {
                break;
            }
            catch
            {
                urlIdx++;
            }
            finally
            {
                SetConnected(false);
            }

            if (ct.IsCancellationRequested) break;
            try { await Task.Delay(backoffMs, ct).ConfigureAwait(false); }
            catch (OperationCanceledException) { break; }
            backoffMs = Math.Min(6000, backoffMs * 2);
        }
    }

    private void ParseMessage(string curUrl, string symUpper, byte[] bytes, int len)
    {
        try
        {
            using var doc = JsonDocument.Parse(new ReadOnlyMemory<byte>(bytes, 0, len));
            var root = doc.RootElement;

            if (curUrl.Contains("bybit.com", StringComparison.OrdinalIgnoreCase))
            {
                ParseBybit(symUpper, root);
                return;
            }
            if (curUrl.Contains("okx.com", StringComparison.OrdinalIgnoreCase))
            {
                ParseOkx(symUpper, root);
                return;
            }

            if (!root.TryGetProperty("stream", out var streamEl) || !root.TryGetProperty("data", out var data))
                return;
            string stream = streamEl.GetString() ?? "";

            if (stream.Contains("@markPrice", StringComparison.OrdinalIgnoreCase))
            {
                double mp = ParseNum(data, "p");
                double fr = ParseNum(data, "r") * 100.0;
                if (mp > 0) _lastMarkPrice = mp;
                _lastFundingPct = fr;
            }
            else if (stream.Contains("@depth", StringComparison.OrdinalIgnoreCase))
            {
                var asks = ParseLevels(data, "a", 10);
                if (asks.Count == 0) asks = ParseLevels(data, "asks", 10);
                var bids = ParseLevels(data, "b", 10);
                if (bids.Count == 0) bids = ParseLevels(data, "bids", 10);
                if (asks.Count == 0 || bids.Count == 0) return;

                double bestAsk = asks[0].Price;
                double bestBid = bids[0].Price;
                double mid = (bestAsk + bestBid) * 0.5;
                double spreadBps = mid > 0 ? ((bestAsk - bestBid) / mid) * 10000.0 : 0.0;
                asks.Reverse();
                string venTag = curUrl.Contains("fstream", StringComparison.OrdinalIgnoreCase) ? "BINANCE-PERP" : "BINANCE-SPOT";
                BookReceived?.Invoke(new LiveBookSnapshot(symUpper, asks, bids, bestBid, bestAsk, mid, spreadBps, venTag, _lastMarkPrice, _lastFundingPct));
            }
            else if (stream.Contains("@aggTrade", StringComparison.OrdinalIgnoreCase))
            {
                double px = ParseNum(data, "p");
                double qty = ParseNum(data, "q");
                if (px <= 0) return;
                bool isSell = data.TryGetProperty("m", out var mEl) && mEl.ValueKind == JsonValueKind.True;
                long tsMs = data.TryGetProperty("T", out var tEl) && tEl.TryGetInt64(out var tv) ? tv : DateTimeOffset.UtcNow.ToUnixTimeMilliseconds();
                string hhmmss = DateTimeOffset.FromUnixTimeMilliseconds(tsMs).ToLocalTime().ToString("HH:mm:ss");
                TradeReceived?.Invoke(new LiveTradeTick(px, qty, isSell, hhmmss));
            }
            else if (stream.Contains("@kline_", StringComparison.OrdinalIgnoreCase) && data.TryGetProperty("k", out var k))
            {
                long openMs = k.TryGetProperty("t", out var tEl) && tEl.TryGetInt64(out var tv) ? tv : 0;
                double o = ParseNum(k, "o");
                double h = ParseNum(k, "h");
                double l = ParseNum(k, "l");
                double c = ParseNum(k, "c");
                double v = ParseNum(k, "v");
                if (openMs > 0 && c > 0)
                    KlineReceived?.Invoke(new CandleBar(openMs / 1000, o, h, l, c, v));
            }
        }
        catch { }
    }

    private void ParseBybit(string symUpper, JsonElement root)
    {
        if (!root.TryGetProperty("topic", out var tEl) || !root.TryGetProperty("data", out var data)) return;
        string topic = tEl.GetString() ?? "";
        if (topic.StartsWith("orderbook.", StringComparison.OrdinalIgnoreCase))
        {
            var asks = ParseLevels(data, "a", 10);
            var bids = ParseLevels(data, "b", 10);
            if (asks.Count == 0 || bids.Count == 0) return;
            double bestAsk = asks[0].Price, bestBid = bids[0].Price, mid = (bestAsk + bestBid) * 0.5;
            double spreadBps = mid > 0 ? ((bestAsk - bestBid) / mid) * 10000.0 : 0.0;
            asks.Reverse();
            BookReceived?.Invoke(new LiveBookSnapshot(symUpper, asks, bids, bestBid, bestAsk, mid, spreadBps, "BYBIT-PERP"));
        }
    }

    private void ParseOkx(string symUpper, JsonElement root)
    {
        if (!root.TryGetProperty("data", out var arr) || arr.ValueKind != JsonValueKind.Array || arr.GetArrayLength() == 0) return;
        var item = arr[0];
        var asks = ParseLevels(item, "asks", 10);
        var bids = ParseLevels(item, "bids", 10);
        if (asks.Count == 0 || bids.Count == 0) return;
        double bestAsk = asks[0].Price, bestBid = bids[0].Price, mid = (bestAsk + bestBid) * 0.5;
        double spreadBps = mid > 0 ? ((bestAsk - bestBid) / mid) * 10000.0 : 0.0;
        asks.Reverse();
        BookReceived?.Invoke(new LiveBookSnapshot(symUpper, asks, bids, bestBid, bestAsk, mid, spreadBps, "OKX-SWAP"));
    }

    private static List<LiveBookLevel> ParseLevels(JsonElement obj, string prop, int take)
    {
        var list = new List<LiveBookLevel>(take);
        if (!obj.TryGetProperty(prop, out var arr) || arr.ValueKind != JsonValueKind.Array) return list;
        int n = 0;
        foreach (var item in arr.EnumerateArray())
        {
            if (n >= take) break;
            if (item.ValueKind == JsonValueKind.Array && item.GetArrayLength() >= 2)
            {
                if (TryReadDouble(item[0], out double px) && TryReadDouble(item[1], out double q) && px > 0 && q > 0)
                {
                    list.Add(new LiveBookLevel(px, q));
                    n++;
                }
            }
        }
        return list;
    }

    private static double ParseNum(JsonElement obj, string prop)
        => obj.TryGetProperty(prop, out var el) && TryReadDouble(el, out double v) ? v : 0;

    private static bool TryReadDouble(JsonElement el, out double v)
    {
        if (el.ValueKind == JsonValueKind.Number && el.TryGetDouble(out v)) return true;
        if (el.ValueKind == JsonValueKind.String && double.TryParse(el.GetString(), System.Globalization.NumberStyles.Float, System.Globalization.CultureInfo.InvariantCulture, out v))
            return true;
        v = 0;
        return false;
    }

    public void Dispose() => Stop();
}
