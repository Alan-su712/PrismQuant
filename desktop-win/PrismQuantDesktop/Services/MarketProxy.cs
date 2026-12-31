using System.IO;
using System.Net;

namespace PrismQuantDesktop.Services;

internal static class MarketProxy
{
    internal static string Read()
    {
        string path = Environment.GetEnvironmentVariable("PRISMQUANT_MARKET_PROXY_FILE")
            ?? Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "PrismQuant", "market-proxy.pin");
        string value;
        try { value = File.ReadAllText(path).Trim(); }
        catch (Exception e) when (e is IOException or UnauthorizedAccessException or ArgumentException)
        {
            throw new IOException("行情代理不可读");
        }
        if (Uri.TryCreate(value, UriKind.Absolute, out var tun) && tun.Port >= 1024 &&
            value == $"tun://Meta:{tun.Port}")
        {
            if (!EventWaitHandle.TryOpenExisting($@"Local\PrismQuant.Meta.{tun.Port}", out var ready))
                throw new IOException("虚拟网卡行情通道未就绪");
            ready.Dispose();
            return $"http://127.0.0.1:{tun.Port}";
        }
        if (!Uri.TryCreate(value, UriKind.Absolute, out var uri) || uri.Port <= 0 ||
            value != $"http://127.0.0.1:{uri.Port}") throw new IOException("行情代理入口无效");
        return value;
    }
}
