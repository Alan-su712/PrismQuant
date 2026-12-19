using System.IO;
using System.Net.Http;
using System.Text;
using System.Text.Json;

namespace PrismQuantDesktop.Services;

public sealed record BackendStreamEvent(string EventType, JsonElement Data, DateTime ReceivedUtc);

/// <summary>
/// 后端 SSE (/api/stream/events) 实时推送总线客户端：
/// 订阅引擎状态、成交回报、风控急停、持仓变动等增量事件，替代高频盲轮询；
/// 具备断线指数退避自动重连、序列统计与心跳延迟监测。
/// </summary>
public sealed class BackendEventStreamService : IDisposable
{
    private readonly PrismApiClient _api;
    private CancellationTokenSource? _cts;
    private Task? _task;

    public bool IsConnected { get; private set; }
    public long EventCount { get; private set; }
    public DateTime LastEventUtc { get; private set; }

    public event Action<bool>? ConnectionStateChanged;
    public event Action<BackendStreamEvent>? EventReceived;

    public BackendEventStreamService(PrismApiClient api)
    {
        _api = api;
    }

    public void Start()
    {
        if (_cts != null && !_cts.IsCancellationRequested) return;
        Stop();
        var cts = new CancellationTokenSource();
        _cts = cts;
        _task = Task.Run(() => RunLoopAsync(cts.Token), cts.Token);
    }

    public void Stop()
    {
        var prev = Interlocked.Exchange(ref _cts, null);
        if (prev != null)
        {
            try { prev.Cancel(); } catch { }
            prev.Dispose();
        }
        SetConnected(false);
    }

    public void Restart()
    {
        Stop();
        Start();
    }

    private void SetConnected(bool ok)
    {
        if (IsConnected == ok) return;
        IsConnected = ok;
        ConnectionStateChanged?.Invoke(ok);
    }

    private async Task RunLoopAsync(CancellationToken ct)
    {
        int backoffMs = 1000;
        while (!ct.IsCancellationRequested)
        {
            try
            {
                using var resp = await _api.OpenStreamAsync("/api/stream/events", ct).ConfigureAwait(false);
                if (resp == null || !resp.IsSuccessStatusCode)
                {
                    SetConnected(false);
                    await Task.Delay(backoffMs, ct).ConfigureAwait(false);
                    backoffMs = Math.Min(10000, backoffMs * 2);
                    continue;
                }

                SetConnected(true);
                backoffMs = 1000;

                await using var stream = await resp.Content.ReadAsStreamAsync(ct).ConfigureAwait(false);
                using var reader = new StreamReader(stream, Encoding.UTF8);

                string curEvent = "message";
                var dataBuf = new StringBuilder();

                while (!ct.IsCancellationRequested)
                {
                    string? line = await reader.ReadLineAsync(ct).ConfigureAwait(false);
                    if (line == null) break;

                    if (line.Length == 0)
                    {
                        if (dataBuf.Length > 0)
                        {
                            DispatchRaw(curEvent, dataBuf.ToString());
                            dataBuf.Clear();
                        }
                        curEvent = "message";
                        continue;
                    }

                    if (line.StartsWith(":")) continue; // SSE comment / keepalive

                    if (line.StartsWith("event:", StringComparison.OrdinalIgnoreCase))
                    {
                        curEvent = line[6..].Trim();
                    }
                    else if (line.StartsWith("data:", StringComparison.OrdinalIgnoreCase))
                    {
                        if (dataBuf.Length > 0) dataBuf.Append('\n');
                        dataBuf.Append(line[5..].TrimStart());
                    }
                }
            }
            catch (OperationCanceledException)
            {
                break;
            }
            catch
            {
                SetConnected(false);
            }

            if (ct.IsCancellationRequested) break;
            try { await Task.Delay(backoffMs, ct).ConfigureAwait(false); }
            catch (OperationCanceledException) { break; }
            backoffMs = Math.Min(10000, backoffMs * 2);
        }
        SetConnected(false);
    }

    private void DispatchRaw(string eventType, string payload)
    {
        try
        {
            using var doc = JsonDocument.Parse(payload);
            var cloned = doc.RootElement.Clone();
            EventCount++;
            LastEventUtc = DateTime.UtcNow;
            EventReceived?.Invoke(new BackendStreamEvent(eventType, cloned, LastEventUtc));
        }
        catch { }
    }

    public void Dispose() => Stop();
}
