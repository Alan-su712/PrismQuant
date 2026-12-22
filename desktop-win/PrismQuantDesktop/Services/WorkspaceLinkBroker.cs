using Avalonia.Media;

namespace PrismQuantDesktop.Services;

public enum LinkGroup
{
    None = 0,
    Blue = 1,
    Green = 2,
    Amber = 3,
    Purple = 4,
}

public sealed record LinkedChannelState(
    LinkGroup Group,
    string Market,
    string Symbol,
    string Interval,
    string SourcePaneId,
    DateTime UpdatedUtc);

public sealed record LinkedCrosshairEvent(
    LinkGroup Group,
    string Symbol,
    long? TimestampSec,
    string SourcePaneId);

/// <summary>
/// 借鉴 FlowSurface (src/screen/dashboard/links.rs) 与 TradingView Color-Tag Sync 的全局色标同步总线：
/// - 维护 4 个色标组 (Blue / Green / Amber / Purple) 的权威状态 (Market, Symbol, Interval)
/// - 广播时携带 SourcePaneId，源面板绝不回写自身，彻底杜绝跨面板/跨窗口递归死循环
/// - 支持独立窗口 TearOffWindow 与主窗 TilingWorkspaceHost 毫秒级实时同步
/// </summary>
public sealed class WorkspaceLinkBroker
{
    private readonly object _lock = new();
    private readonly Dictionary<LinkGroup, LinkedChannelState> _channels = new()
    {
        [LinkGroup.Blue] = new LinkedChannelState(LinkGroup.Blue, "tradfi", "NVDA", "1h", "init", DateTime.UtcNow),
        [LinkGroup.Green] = new LinkedChannelState(LinkGroup.Green, "crypto", "BTCUSDT", "15m", "init", DateTime.UtcNow),
        [LinkGroup.Amber] = new LinkedChannelState(LinkGroup.Amber, "tradfi", "SPY", "1d", "init", DateTime.UtcNow),
        [LinkGroup.Purple] = new LinkedChannelState(LinkGroup.Purple, "crypto", "ETHUSDT", "1h", "init", DateTime.UtcNow),
    };

    public event Action<LinkedChannelState>? ChannelUpdated;
    public event Action<LinkedCrosshairEvent>? CrosshairMoved;

    public static string GroupColorHex(LinkGroup g) => g switch
    {
        LinkGroup.Blue => "#3B82F6",
        LinkGroup.Green => "#10B981",
        LinkGroup.Amber => "#F59E0B",
        LinkGroup.Purple => "#A855F7",
        _ => "#64748B",
    };

    public static IBrush GroupBrush(LinkGroup g) => new SolidColorBrush(Color.Parse(GroupColorHex(g)));

    public static string GroupShortLabel(LinkGroup g) => g switch
    {
        LinkGroup.Blue => "A",
        LinkGroup.Green => "B",
        LinkGroup.Amber => "C",
        LinkGroup.Purple => "D",
        _ => "—",
    };

    public static LinkGroup NextGroup(LinkGroup current) => current switch
    {
        LinkGroup.None => LinkGroup.Blue,
        LinkGroup.Blue => LinkGroup.Green,
        LinkGroup.Green => LinkGroup.Amber,
        LinkGroup.Amber => LinkGroup.Purple,
        _ => LinkGroup.None,
    };

    public LinkedChannelState GetChannel(LinkGroup group)
    {
        lock (_lock)
        {
            if (_channels.TryGetValue(group, out var st)) return st;
            return new LinkedChannelState(group, "tradfi", "SPY", "1h", "init", DateTime.UtcNow);
        }
    }

    public void PublishSymbol(LinkGroup group, string market, string symbol, string sourcePaneId, string? interval = null)
    {
        if (group == LinkGroup.None) return;
        string cleanSym = (symbol ?? string.Empty).Trim().ToUpperInvariant();
        if (string.IsNullOrEmpty(cleanSym)) return;
        string cleanMkt = string.IsNullOrWhiteSpace(market)
            ? (cleanSym.EndsWith("USDT", StringComparison.OrdinalIgnoreCase) ? "crypto" : "tradfi")
            : market.Trim().ToLowerInvariant();

        LinkedChannelState next;
        lock (_lock)
        {
            var prev = _channels.TryGetValue(group, out var cur)
                ? cur
                : new LinkedChannelState(group, cleanMkt, cleanSym, "1h", sourcePaneId, DateTime.UtcNow);
            string nextItv = string.IsNullOrWhiteSpace(interval) ? prev.Interval : interval.Trim().ToLowerInvariant();
            if (string.Equals(prev.Market, cleanMkt, StringComparison.OrdinalIgnoreCase)
                && string.Equals(prev.Symbol, cleanSym, StringComparison.OrdinalIgnoreCase)
                && string.Equals(prev.Interval, nextItv, StringComparison.OrdinalIgnoreCase))
            {
                return;
            }
            next = new LinkedChannelState(group, cleanMkt, cleanSym, nextItv, sourcePaneId, DateTime.UtcNow);
            _channels[group] = next;
        }
        ChannelUpdated?.Invoke(next);
    }

    public void PublishInterval(LinkGroup group, string interval, string sourcePaneId)
    {
        if (group == LinkGroup.None || string.IsNullOrWhiteSpace(interval)) return;
        string cleanItv = interval.Trim().ToLowerInvariant();
        LinkedChannelState next;
        lock (_lock)
        {
            var prev = GetChannel(group);
            if (string.Equals(prev.Interval, cleanItv, StringComparison.OrdinalIgnoreCase)) return;
            next = prev with { Interval = cleanItv, SourcePaneId = sourcePaneId, UpdatedUtc = DateTime.UtcNow };
            _channels[group] = next;
        }
        ChannelUpdated?.Invoke(next);
    }

    public void PublishCrosshair(LinkGroup group, string symbol, long? timestampSec, string sourcePaneId)
    {
        if (group == LinkGroup.None) return;
        CrosshairMoved?.Invoke(new LinkedCrosshairEvent(group, symbol, timestampSec, sourcePaneId));
    }
}
