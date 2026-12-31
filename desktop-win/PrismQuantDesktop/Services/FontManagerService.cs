using System.IO;
using System.Text.Json;
using Avalonia;
using Avalonia.Controls.ApplicationLifetimes;
using Avalonia.Media;
using Avalonia.Media.Imaging;
using Microsoft.Win32;
using SkiaSharp;
using PrismQuantDesktop.Controls;

namespace PrismQuantDesktop.Services;

/// <summary>
/// 全局三引擎字体控制器（Avalonia Skia + HarfBuzz / SkiaMarketGrid / Skia 原生 K 线与折线图同步热切）。
/// 与椒盐音乐 Windows 版 100% 同源 Skia 矢量抗锯齿渲染管线。
/// </summary>
public static class FontManagerService
{
    private const string DesktopPrefRegPath = @"Software\PrismQuant\Desktop";
    private const string ConfigFileName = "desktop_font.json";

    internal static string Credits(string preset) => preset switch
    {
        "yahei_ui" => "Microsoft YaHei UI © Microsoft",
        "yahei" => "Microsoft YaHei © Microsoft",
        "win11_default" => "Segoe UI © Microsoft",
        "noto_sc" => "Noto Sans SC © Adobe / Google (OFL 1.1)",
        _ => "MiSans © Xiaomi",
    };

    internal static readonly (string Label, string Tag)[] Presets =
        [("MiSans", "misans"), ("微软雅黑 UI", "yahei_ui"), ("微软雅黑标准", "yahei"), ("思源黑体", "noto_sc"), ("Win11 默认", "win11_default")];

    public static string CurrentFontPreset { get; private set; } = "misans";
    public static string CurrentRenderMode { get; private set; } = "smooth";

    // 等宽数字缺少汉字时，先用当前界面字体，避免直接落到系统的中文字体。
    private static readonly FontFallback Chinese = new()
    {
        FontFamily = new FontFamily(ExternalFontCollection.FamilyUri),
        UnicodeRange = UnicodeRange.Parse("U+2E80-9FFF, U+F900-FAFF, U+FF00-FFEF"),
    };
    public static FontManagerOptions Options { get; } = new() { FontFallbacks = [Chinese] };

    public static string FontsDir => Path.Combine(AppContext.BaseDirectory, "Assets", "Fonts");

    public static bool HasBundledMiSans =>
        File.Exists(Path.Combine(FontsDir, "MiSans-Regular.ttf"));

    public static void LoadPrefs()
    {
        try
        {
            string? rawJson = DesktopPaths.TryReadConfigText(ConfigFileName);
            if (!string.IsNullOrWhiteSpace(rawJson))
            {
                using var doc = JsonDocument.Parse(rawJson);
                if (doc.RootElement.TryGetProperty("font_preset", out var fp))
                {
                    string raw = (fp.GetString() ?? "misans").Trim().ToLowerInvariant();
                    CurrentFontPreset = raw is "misans" or "yahei_ui" or "yahei" or "noto_sc" or "win11_default" ? raw : "misans";
                    CurrentRenderMode = "smooth";
                    return;
                }
            }
        }
        catch { }

        try
        {
            using var key = Registry.CurrentUser.OpenSubKey(DesktopPrefRegPath, writable: false);
            if (key == null)
            {
                CurrentFontPreset = "misans";
                CurrentRenderMode = "smooth";
                return;
            }
            string rawFont = key.GetValue("UiFontPreset")?.ToString()?.Trim().ToLowerInvariant() ?? "misans";
            CurrentFontPreset = rawFont is "misans" or "yahei_ui" or "yahei" or "noto_sc" or "win11_default"
                ? rawFont
                : "misans";
            CurrentRenderMode = "smooth";
        }
        catch
        {
            CurrentFontPreset = "misans";
            CurrentRenderMode = "smooth";
        }
    }

    private static void SavePrefs()
    {
        DesktopPaths.WriteJsonAtomic(ConfigFileName, new { font_preset = CurrentFontPreset, render_mode = CurrentRenderMode }, indented: false);

        try
        {
            using var key = Registry.CurrentUser.CreateSubKey(DesktopPrefRegPath, writable: true);
            key?.SetValue("UiFontPreset", CurrentFontPreset, RegistryValueKind.String);
            key?.SetValue("FontRenderMode", CurrentRenderMode, RegistryValueKind.String);
        }
        catch { }
    }

    public static string ResolveCssFontFamily(string preset) => preset switch
    {
        "misans" => "\"MiSans\", \"Microsoft YaHei UI\", \"Segoe UI\", sans-serif",
        "yahei_ui" => "\"Microsoft YaHei UI\", \"Segoe UI\", sans-serif",
        "yahei" => "\"Microsoft YaHei\", \"Segoe UI\", sans-serif",
        "noto_sc" => "\"Noto Sans SC\", \"Microsoft YaHei UI\", sans-serif",
        _ => "\"Segoe UI Variable Text\", \"Microsoft YaHei UI\", \"Segoe UI\", sans-serif",
    };

    public static FontFamily ResolveAvaloniaFontFamily(string preset) => preset switch
    {
        "misans" => new FontFamily($"{ExternalFontCollection.FamilyUri}, Microsoft YaHei UI, Microsoft JhengHei UI, Yu Gothic UI, Malgun Gothic, Segoe UI"),
        "yahei_ui" => new FontFamily("Microsoft YaHei UI, Microsoft JhengHei UI, Yu Gothic UI, Malgun Gothic, Segoe UI"),
        "yahei" => new FontFamily("Microsoft YaHei, Microsoft JhengHei UI, Yu Gothic UI, Malgun Gothic, Segoe UI"),
        "noto_sc" => new FontFamily("Noto Sans SC, Microsoft YaHei UI, Microsoft JhengHei UI, Yu Gothic UI, Malgun Gothic, Segoe UI"),
        _ => new FontFamily("Segoe UI Variable Text, Microsoft YaHei UI, Microsoft JhengHei UI, Yu Gothic UI, Malgun Gothic, Segoe UI"),
    };

    public static string Apply(string? fontPreset, string? renderMode = null, bool persist = true)
    {
        if (!string.IsNullOrWhiteSpace(fontPreset))
        {
            string norm = fontPreset.Trim().ToLowerInvariant();
            if (norm is "misans" or "yahei_ui" or "yahei" or "noto_sc" or "win11_default")
                CurrentFontPreset = norm;
        }
        if (!string.IsNullOrWhiteSpace(renderMode))
        {
            string norm = renderMode.Trim().ToLowerInvariant();
            if (norm is "smooth" or "subpixel") CurrentRenderMode = norm;
        }
        if (persist) SavePrefs();

        var avFont = ResolveAvaloniaFontFamily(CurrentFontPreset);
        string family = CurrentFontPreset == "misans" && HasBundledMiSans
            ? ExternalFontCollection.FamilyUri
            : CurrentFontPreset switch
            {
                "yahei" => "Microsoft YaHei",
                "noto_sc" => "Noto Sans SC",
                _ => "Microsoft YaHei UI",
            };
        Chinese.FontFamily = new FontFamily(family);
        if (Application.Current != null)
        {
            Application.Current.Resources["FontUi"] = avFont;
            Application.Current.Resources["FontMono"] = new FontFamily($"Cascadia Mono, Consolas, {family}, Microsoft YaHei UI, Microsoft JhengHei UI, Yu Gothic UI, Malgun Gothic");
            Application.Current.Resources["ContentControlThemeFontFamily"] = avFont;
            if (Application.Current.ApplicationLifetime is IClassicDesktopStyleApplicationLifetime desktop)
            {
                foreach (var w in desktop.Windows)
                {
                    w.FontFamily = avFont;
                    RenderOptions.SetTextRenderingMode(w, TextRenderingMode.Antialias);
                    RenderOptions.SetEdgeMode(w, EdgeMode.Antialias);
                    RenderOptions.SetBitmapInterpolationMode(w, BitmapInterpolationMode.HighQuality);
                    w.UseLayoutRounding = true;
                }
            }
        }

        string? regFile = null;
        string? boldFile = null;
        string familyName = family == ExternalFontCollection.FamilyUri ? "MiSans" : family;
        if (CurrentFontPreset == "misans" && HasBundledMiSans)
        {
            regFile = Path.Combine(FontsDir, "MiSans-Regular.ttf");
            string semi = Path.Combine(FontsDir, "MiSans-Semibold.ttf");
            boldFile = File.Exists(semi) ? semi : regFile;
        }
        // 每档字重只打开一次，图表与行情表共享同一原生字体，切换时让在途绘制自然结束。
        SKTypeface? Face(string? file, SKFontStyleWeight weight)
        {
            try
            {
                if (file != null && SKTypeface.FromFile(file) is { } face) return face;
            }
            catch (IOException) { }
            return SKTypeface.FromFamilyName(familyName, weight, SKFontStyleWidth.Normal, SKFontStyleSlant.Upright);
        }

        var regular = Face(regFile, SKFontStyleWeight.Normal);
        var bold = boldFile != null && boldFile == regFile ? regular : Face(boldFile, SKFontStyleWeight.SemiBold);
        SkiaMarketGrid.SetGlobalFont(regular, bold, CurrentRenderMode);
        KlineChartControl.SetGlobalFont(regular, bold);
        LineChartControl.SetGlobalFont(regular, bold);
        SkiaMarketHeatmap.SetGlobalFont(regular, bold);
        SkiaMetricBars.SetGlobalFont(regular, bold);
        SkiaDonutGauge.SetGlobalFont(regular, bold);
        SkiaMatrixHeatmap.SetGlobalFont(regular, bold);
        SkiaHistogramChart.SetGlobalFont(regular, bold);
        SkiaRadarChart.SetGlobalFont(regular, bold);
        return ResolveCssFontFamily(CurrentFontPreset);
    }
}
