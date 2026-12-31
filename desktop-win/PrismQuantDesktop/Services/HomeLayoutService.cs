using System.IO;
using System.Text.Json;

namespace PrismQuantDesktop.Services;

public sealed class HomeLayoutConfig
{
    public string Preset { get; set; } = "all_in_one"; // all_in_one | intraday_radar | clean_equity
    public string StockSource { get; set; } = "auto";
    public string CryptoSource { get; set; } = "auto";
    public bool ShowStrategies { get; set; } = true;
    public bool ShowEquity { get; set; } = true;
    public bool ShowRiskCard { get; set; } = true;
    public bool ShowPositions { get; set; } = true;
    public bool ShowHeatmap { get; set; } = true;
    public bool ShowSignals { get; set; } = true;
    public bool SwapLeftRight { get; set; } = false;
    public bool SwapTopBottom { get; set; } = false;
}

/// <summary>
/// 桌面端专属：总览工作台「自由拼装布局引擎」持久化服务。
/// 支持一键切换 3 套专业工作区预设、自由开关/交换各信息模块，自动保存至程序同级 desktop_home_layout.json。
/// </summary>
public static class HomeLayoutService
{
    private const string ConfigFileName = "desktop_home_layout.json";
    private static HomeLayoutConfig? _current;

    public static event Action<HomeLayoutConfig>? LayoutChanged;

    public static HomeLayoutConfig Current
    {
        get
        {
            if (_current != null) return _current;
            _current = Load();
            return _current;
        }
    }

    private static HomeLayoutConfig Load()
    {
        return DesktopPaths.ReadJson<HomeLayoutConfig>(ConfigFileName) ?? new HomeLayoutConfig();
    }

    public static void ApplyPreset(string preset)
    {
        var c = Current;
        c.Preset = preset;
        switch (preset)
        {
            case "intraday_radar":
                c.ShowStrategies = false;
                c.ShowEquity = true;
                c.ShowRiskCard = false;
                c.ShowPositions = true;
                c.ShowHeatmap = true;
                c.ShowSignals = true;
                c.SwapLeftRight = true;
                c.SwapTopBottom = false;
                break;
            case "clean_equity":
                c.ShowStrategies = true;
                c.ShowEquity = true;
                c.ShowRiskCard = true;
                c.ShowPositions = true;
                c.ShowHeatmap = false;
                c.ShowSignals = false;
                c.SwapLeftRight = false;
                c.SwapTopBottom = false;
                break;
            default:
                c.Preset = "all_in_one";
                c.ShowStrategies = true;
                c.ShowEquity = true;
                c.ShowRiskCard = true;
                c.ShowPositions = true;
                c.ShowHeatmap = true;
                c.ShowSignals = true;
                c.SwapLeftRight = false;
                c.SwapTopBottom = false;
                break;
        }
        SaveAndNotify();
    }

    public static void SaveAndNotify()
    {
        DesktopPaths.WriteJsonAtomic(ConfigFileName, Current, indented: true);
        LayoutChanged?.Invoke(Current);
    }
}
