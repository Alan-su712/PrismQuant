using System.Text.Json;

namespace PrismQuantDesktop.Services;

/// <summary>
/// 桌面端关闭行为、系统托盘留存与悬浮盯盘条偏好持久化服务：
/// - 支持三态关闭行为：ask（每次关闭弹窗询问，默认）/ tray（最小化到系统托盘留存后台）/ exit（直接彻底退出软件）
/// - 原子落盘至 DesktopPaths (desktop_tray_prefs.json)，设置页与关闭弹窗实时双向同步
/// </summary>
public static class TrayHostService
{
    private const string ConfigFileName = "desktop_tray_prefs.json";

    /// <summary>
    /// 关闭主窗口行为："ask"（每次询问，默认）| "tray"（最小化到托盘留存后台）| "exit"（直接彻底退出）。
    /// </summary>
    public static string CloseAction { get; private set; } = "ask";

    /// <summary>兼容旧属性：当前是否配置为默认直接最小化到系统托盘。</summary>
    public static bool MinimizeToTrayOnClose => string.Equals(CloseAction, "tray", StringComparison.OrdinalIgnoreCase);

    /// <summary>启动时是否自动展开亚克力迷你悬浮盯盘条。</summary>
    public static bool AutoShowMiniTicker { get; private set; } = false;

    public static event Action? PrefsChanged;

    public static void Load()
    {
        try
        {
            string? raw = DesktopPaths.TryReadConfigText(ConfigFileName);
            if (string.IsNullOrWhiteSpace(raw)) return;
            using var doc = JsonDocument.Parse(raw);
            var root = doc.RootElement;
            if (root.TryGetProperty("close_action", out var ca) && ca.ValueKind == JsonValueKind.String)
            {
                CloseAction = NormalizeCloseAction(ca.GetString());
            }
            else if (root.TryGetProperty("minimize_to_tray", out var m) && m.ValueKind is JsonValueKind.True or JsonValueKind.False)
            {
                // 兼容历史配置：若曾显式关闭留存后台则映射为 exit；否则使用更清晰可控的 ask
                CloseAction = m.GetBoolean() ? "ask" : "exit";
            }

            if (root.TryGetProperty("auto_mini_ticker", out var t) && t.ValueKind is JsonValueKind.True or JsonValueKind.False)
                AutoShowMiniTicker = t.GetBoolean();
        }
        catch { }
    }

    public static string NormalizeCloseAction(string? raw)
    {
        string s = (raw ?? "ask").Trim().ToLowerInvariant();
        return s is "ask" or "tray" or "exit" ? s : "ask";
    }

    public static void SetCloseAction(string action)
    {
        string norm = NormalizeCloseAction(action);
        if (string.Equals(CloseAction, norm, StringComparison.OrdinalIgnoreCase)) return;
        CloseAction = norm;
        Save();
        PrefsChanged?.Invoke();
    }

    public static void SetMinimizeToTray(bool enabled)
        => SetCloseAction(enabled ? "tray" : "exit");

    public static void SetAutoShowMiniTicker(bool enabled)
    {
        if (AutoShowMiniTicker == enabled) return;
        AutoShowMiniTicker = enabled;
        Save();
        PrefsChanged?.Invoke();
    }

    private static void Save()
    {
        var payload = new
        {
            close_action = CloseAction,
            minimize_to_tray = MinimizeToTrayOnClose,
            auto_mini_ticker = AutoShowMiniTicker,
        };
        DesktopPaths.WriteJsonAtomic(ConfigFileName, payload, indented: true);
    }
}
