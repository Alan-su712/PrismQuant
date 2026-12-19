using System.Text.Json;

namespace PrismQuantDesktop.Services;

public sealed record TearOffBounds(string ModuleKey, int X, int Y, int Width, int Height, string LinkGroup);

public sealed class WorkspaceStateDto
{
    public string ActivePreset { get; set; } = "us_intraday";
    public List<TearOffBounds> OpenWindows { get; set; } = [];
}

/// <summary>
/// 机构级多屏工作区管理器与颜色分组联动总线（Symbol Linking · 红/蓝/绿组）：
/// - 支持 4 套预设工作区模板（美股日内 / 加密高频 / 预测事件 / 量化科研）
/// - 持久化保存独立弹出副窗（TearOffWindow）的多屏坐标、尺寸与联动色组
/// </summary>
public static class WorkspaceManagerService
{
    private const string ConfigFileName = "desktop_workspaces.json";
    private static readonly object Gate = new();
    private static WorkspaceStateDto? _state;

    public static event Action<string, string, string>? LinkedSymbolChanged; // (group, market, symbol)
    public static event Action<string>? PresetApplied;

    public static readonly (string Key, string Label, string PrimaryView, string DefaultMarket, string DefaultSymbol)[] Presets =
    [
        ("us_intraday", "美股日内 & 期权 Desk", "trade", "tradfi", "NVDA"),
        ("crypto_hft", "加密高频 & Carry Desk", "crypto", "crypto", "BTCUSDT"),
        ("prediction_desk", "预测市场 CLOB Desk", "prediction", "tradfi", "SPY"),
        ("quant_research", "量化科研 & Multi-Pod Desk", "research", "tradfi", "QQQ"),
    ];

    public static string ActivePreset
    {
        get { lock (Gate) { EnsureLoadedLocked(); return _state!.ActivePreset; } }
    }

    public static void BroadcastSymbol(string linkGroup, string market, string symbol)
    {
        if (string.IsNullOrWhiteSpace(linkGroup) || linkGroup == "none") return;
        LinkedSymbolChanged?.Invoke(linkGroup, market, symbol.Trim().ToUpperInvariant());
    }

    public static void ApplyPreset(string presetKey)
    {
        lock (Gate)
        {
            EnsureLoadedLocked();
            _state!.ActivePreset = presetKey;
            SaveLocked();
        }
        PresetApplied?.Invoke(presetKey);
    }

    public static TearOffBounds? GetSavedBounds(string moduleKey)
    {
        lock (Gate)
        {
            EnsureLoadedLocked();
            return _state!.OpenWindows.FirstOrDefault(w => string.Equals(w.ModuleKey, moduleKey, StringComparison.OrdinalIgnoreCase));
        }
    }

    public static void SaveWindowBounds(TearOffBounds bounds)
    {
        lock (Gate)
        {
            EnsureLoadedLocked();
            _state!.OpenWindows.RemoveAll(w => string.Equals(w.ModuleKey, bounds.ModuleKey, StringComparison.OrdinalIgnoreCase));
            _state.OpenWindows.Add(bounds);
            SaveLocked();
        }
    }

    private static void EnsureLoadedLocked()
    {
        if (_state != null) return;
        _state = DesktopPaths.ReadJson<WorkspaceStateDto>(ConfigFileName) ?? new WorkspaceStateDto();
    }

    private static void SaveLocked()
    {
        if (_state != null)
            DesktopPaths.WriteJsonAtomic(ConfigFileName, _state, indented: true);
    }
}
