using System.IO;
using System.Text.Json;

namespace PrismQuantDesktop.Services;

/// <summary>
/// 桌面端通知中心持久化服务（支持 4 分类 all/trade/risk/system、时间窗指纹去重、未读角标统计、免打扰 DND 与本地 JSON 持久化）。
/// </summary>
public static class NotificationCenterService
{
    public sealed record NotifItem(
        string Id,
        string Category, // trade | risk | system
        string Level,    // info | ok | warn | error
        string Title,
        string Message,
        DateTime CreatedAt,
        bool Read)
    {
        [System.Text.Json.Serialization.JsonIgnore]
        internal long? Session { get; init; }
        internal bool Current => Session == null || Session == DesktopCacheService.SessionVersion;
    }

    private sealed class StoreDto
    {
        public bool Dnd { get; set; }
        public List<NotifItem> Items { get; set; } = [];
    }

    private const int MaxItems = 150;
    private static readonly object _sync = new();
    private static readonly List<NotifItem> _items = [];
    private static readonly Dictionary<string, DateTime> _dedup = new(StringComparer.Ordinal);
    private static bool _loaded;
    private static bool _dnd;

    public static event Action<NotifItem>? OnPushed;
    public static event Action? OnChanged;

    private const string ConfigFileName = "desktop_notifications.json";

    public static bool DoNotDisturb
    {
        get { EnsureLoaded(); lock (_sync) return _dnd; }
        set
        {
            EnsureLoaded();
            lock (_sync)
            {
                if (_dnd == value) return;
                _dnd = value;
                SaveLocked();
            }
            OnChanged?.Invoke();
        }
    }

    public static int UnreadCount
    {
        get { EnsureLoaded(); lock (_sync) return _items.Count(x => x.Current && !x.Read); }
    }

    public static List<NotifItem> GetSnapshot(string category = "all")
    {
        EnsureLoaded();
        lock (_sync)
        {
            if (string.IsNullOrWhiteSpace(category) || category == "all")
                return _items.Where(x => x.Current).ToList();
            return _items.Where(x => x.Current && string.Equals(x.Category, category, StringComparison.OrdinalIgnoreCase)).ToList();
        }
    }

    public static bool Push(
        string title,
        string message,
        string category = "system",
        string level = "info",
        string? dedupKey = null,
        int dedupSeconds = 20, bool sessionOnly = false)
    {
        EnsureLoaded();
        string normCat = category is "trade" or "risk" or "system" ? category : "system";
        string normLvl = level is "ok" or "warn" or "error" or "info" ? level : "info";
        string key = string.IsNullOrWhiteSpace(dedupKey)
            ? $"{normCat}|{normLvl}|{title}|{message}"
            : dedupKey;

        NotifItem created;
        lock (_sync)
        {
            var now = DateTime.Now;
            if (dedupSeconds > 0 && _dedup.TryGetValue(key, out var lastTs) && (now - lastTs).TotalSeconds < dedupSeconds)
                return false;
            if (dedupSeconds > 0) _dedup[key] = now;
            if (_dedup.Count > 400)
            {
                var cutoff = now.AddMinutes(-10);
                foreach (var oldK in _dedup.Where(kv => kv.Value < cutoff).Select(kv => kv.Key).ToList())
                    _dedup.Remove(oldK);
            }

            created = new NotifItem(
                Guid.NewGuid().ToString("N")[..10],
                normCat,
                normLvl,
                title.Trim(),
                message.Trim(),
                now,
                Read: false) { Session = sessionOnly ? DesktopCacheService.SessionVersion : null };

            _items.Insert(0, created);
            _items.RemoveAll(i => !i.Current);
            if (_items.Count(i => (i.Session != null) == sessionOnly) > MaxItems)
                _items.RemoveAt(_items.FindLastIndex(i => (i.Session != null) == sessionOnly));
            if (!sessionOnly) SaveLocked();
        }

        OnPushed?.Invoke(created);
        OnChanged?.Invoke();
        return true;
    }

    public static void MarkAllRead()
    {
        EnsureLoaded();
        bool changed = false;
        lock (_sync)
        {
            for (int i = 0; i < _items.Count; i++)
            {
                if (!_items[i].Read)
                {
                    _items[i] = _items[i] with { Read = true };
                    changed = true;
                }
            }
            if (changed) SaveLocked();
        }
        if (changed) OnChanged?.Invoke();
    }

    public static void ClearAll()
    {
        EnsureLoaded();
        lock (_sync)
        {
            if (_items.Count == 0) return;
            _items.Clear();
            SaveLocked();
        }
        OnChanged?.Invoke();
    }

    private static void EnsureLoaded()
    {
        lock (_sync)
        {
            if (_loaded) return;
            _loaded = true;
            var dto = DesktopPaths.ReadJson<StoreDto>(ConfigFileName);
            if (dto != null)
            {
                _dnd = dto.Dnd;
                if (dto.Items != null)
                    _items.AddRange(dto.Items.Take(MaxItems));
            }
        }
    }

    private static void SaveLocked()
    {
        var dto = new StoreDto { Dnd = _dnd, Items = _items.Where(i => i.Session == null).Take(MaxItems).ToList() };
        DesktopPaths.WriteJsonAtomic(ConfigFileName, dto, indented: false);
    }
}
