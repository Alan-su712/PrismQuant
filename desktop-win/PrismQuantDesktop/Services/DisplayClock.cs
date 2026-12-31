namespace PrismQuantDesktop.Services;

/// <summary>行情、持仓与事件只在显示时换算时区，日线交易日期和新鲜度判定沿用原时间。</summary>
internal static class DisplayClock
{
    private sealed record DisplayZone(TimeZoneInfo Value, string Name);

    private static readonly DisplayZone Local = new(TimeZoneInfo.Local, "本机");
    private static volatile DisplayZone _zone = Local;
    public static string Label => _zone.Name;
    public static DateTimeOffset Now => DateTimeOffset.UtcNow.AtDisplayZone();

    public static void Select(string id)
    {
        _zone = id switch
        {
            "Asia/Shanghai" => Resolve(id, "China Standard Time", "北京"),
            "America/New_York" => Resolve(id, "Eastern Standard Time", "美东"),
            "UTC" => new(TimeZoneInfo.Utc, "UTC"),
            _ => Local,
        };
    }

    private static DisplayZone Resolve(string id, string windows, string label) =>
        TimeZoneInfo.TryFindSystemTimeZoneById(id, out var zone) ||
        TimeZoneInfo.TryFindSystemTimeZoneById(windows, out zone) ? new(zone, label) : Local;

    internal static DateTimeOffset? FromDisplay(string? value)
    {
        var zone = _zone.Value;
        if (!DateTime.TryParseExact(value, ["yyyy-MM-dd HH:mm:ss", "yyyy-MM-dd HH:mm"],
                System.Globalization.CultureInfo.InvariantCulture, System.Globalization.DateTimeStyles.None, out var local)
            || zone.IsInvalidTime(local) || zone.IsAmbiguousTime(local) || local.Year < 2022 || local.Year > DateTime.UtcNow.Year + 1) return null;
        return new DateTimeOffset(local, zone.GetUtcOffset(local));
    }

    public static DateTimeOffset? Parse(string value)
    {
        if (long.TryParse(value, out long stamp))
            return stamp switch
            {
                >= 1_000_000_000_000 and <= 253402300799999 => DateTimeOffset.FromUnixTimeMilliseconds(stamp),
                >= 1_000_000_000 and < 10_000_000_000 => DateTimeOffset.FromUnixTimeSeconds(stamp),
                _ => null,
            };
        if (!value.EndsWith('Z') && value.LastIndexOfAny(['+', '-']) < 10) return null;
        return DateTimeOffset.TryParse(value, System.Globalization.CultureInfo.InvariantCulture,
            System.Globalization.DateTimeStyles.None, out var dt) ? dt : null;
    }

    public static DateTimeOffset AtDisplayZone(this DateTimeOffset instant) => TimeZoneInfo.ConvertTime(instant, _zone.Value);
    public static DateTimeOffset AtDisplayZone(this DateTime utc) => new DateTimeOffset(utc).AtDisplayZone();
}
