using Avalonia;
using Avalonia.Media;
using Avalonia.Styling;
using SkiaSharp;

namespace PrismQuantDesktop.Services;

// 标尺按逻辑像素计，主题样式和手工构建的控件共享同一组值。
public static class UiScale
{
    public const int Fine = 2, Unit = 4, Gap = 8, Inset = 12, Section = 16, Group = 24, Large = 32;
    public const double Micro = 11, Caption = 12, Body = 13, Label = 14, Heading = 16;
    public const double Value = 20, Title = 24, Brand = 28, Hero = 32;
    public const double CompactControl = 24, DenseRow = 28, Control = 32, Tab = 36, Field = 40, Toolbar = 44, TitleBar = 48;
    public const int SearchWidth = 248, WideSearchWidth = 320, SettingsRail = 196;
    public const int BottomBar = 32, BottomItem = 88;
    public const int BrandIcon = 96, Rail = 56, Navigation = 184;
    public const int Compact = 600, Expanded = 840, Wide = 1280, Full = 1600;
    public static readonly CornerRadius Small = new(Unit);
    public const int PanelRadius = 6, DialogRadius = 10;
    public const double ItemIcon = 20, StrokeHeight = Unit, ItemGap = Gap;
    public const double SwitchWidth = 46, SwitchHeight = 26, SwitchTravel = SwitchWidth - SwitchHeight;
    public static readonly CornerRadius Medium = new(PanelRadius);
    public static readonly CornerRadius Dialog = new(DialogRadius);
    public static readonly CornerRadius Pill = new(Field / 2);
    public static readonly Thickness Tight = new(Fine);
    public static readonly Thickness CompactPadding = new(Unit);
    public static readonly Thickness MenuInset = new(Unit, 0);
    public static readonly Thickness SearchPadding = new(Fine, 0);
    public static readonly Thickness PanelPadding = new(Section, Inset);
    public static readonly Thickness SegmentPadding = new(Gap, Unit);
    public static readonly Thickness TabPadding = new(Inset, Gap);
    public static readonly Thickness ButtonPadding = new(Inset, Unit);
    public static readonly Thickness FieldPadding = new(Inset, 0);
}

// 窗口共用同一调色板。切换外观只更改颜色，反复挂载控件无需重建资源订阅。
public static class ThemeInk
{
    public static readonly SolidColorBrush TextPrimaryBrush = new();
    public static readonly SolidColorBrush TextSecondaryBrush = new();
    public static readonly SolidColorBrush SurfaceHoverBrush = new();
    public static readonly SolidColorBrush AccentBlueTextBrush = new();
    public static readonly SolidColorBrush SurfaceSelectedBrush = new();
    public static readonly SolidColorBrush SurfacePanelBrush = new();
    public static readonly SolidColorBrush TextMutedBrush = new();
    public static readonly SolidColorBrush BorderHoverBrush = new();
    public static readonly SolidColorBrush SurfaceFieldBrush = new();
    public static readonly SolidColorBrush LossBrush = new();
}

internal static class WorkstationTheme
{
    // 图形线程和窗口共用标准色，绘制行情时无需查询界面资源。
    internal sealed class Tone(string night, string day)
    {
        private readonly SKColor _dark = SKColor.Parse(night);
        private readonly SKColor _light = SKColor.Parse(day);
        internal SKColor Ink(bool light) => light ? _light : _dark;
        internal string Night => night;
        internal string Day => day;
    }

    internal static readonly Tone Card = new("#272727", "#FFFFFF");
    internal static readonly Tone Primary = new("#0469DA", "#0469DA");
    internal static readonly Tone Highlight = new("#0088FF", "#0470E6");
    internal static readonly Tone Subtle = new("#2E2E2E", "#F1F1F1");
    internal static readonly Tone Text = new("#EBEEF1", "#1E1715");
    internal static readonly Tone Secondary = new("#CACDD1", "#484542");
    internal static readonly Tone Muted = new("#B2B6BA", "#616161");
    internal static readonly Tone Accent = new("#61B5FF", "#045FC5");
    internal static readonly Tone Gain = new("#2ECC9A", "#007558");
    internal static readonly Tone Loss = new("#FF6879", "#BF2442");
    internal static readonly Tone Warn = new("#F6BD65", "#905400");

    internal static int TextPercent { get; set; } = 100;
    internal static bool HighContrast { get; set; }
    internal static int AcrylicDepth { get; set; } = 50;
    internal static WindowBackdropKind Backdrop { get; private set; } = WindowBackdropKind.Solid;

    internal static void Apply(Application app, bool dark, WindowBackdropKind backdrop)
    {
        Backdrop = backdrop;
        app.RequestedThemeVariant = dark ? ThemeVariant.Dark : ThemeVariant.Light;
        Fill(app.Resources, dark, backdrop, true);
    }

    internal static void Fill(Avalonia.Controls.IResourceDictionary resources, bool dark, WindowBackdropKind backdrop, bool global = false)
    {
        bool glass = backdrop != WindowBackdropKind.Solid;
        void Palette(string key, string night, string day, byte alpha = 255, SolidColorBrush? shared = null)
        {
            if (HighContrast && key is "TextPrimaryBrush" or "TextSecondaryBrush" or "TextMutedBrush")
                (night, day) = ("#FFFFFF", "#000000");
            var color = Color.Parse(dark ? night : day);
            if (HighContrast && key is "WorkspaceTintBrush" or "SurfaceBaseBrush") alpha = 255;
            if (glass || key is "SurfacePopupGlassBrush" or "MeterTrackBrush") color = Color.FromArgb(alpha, color.R, color.G, color.B);
            if (global && shared != null)
            {
                shared.Color = color;
                if (!resources.ContainsKey(key)) resources[key] = shared;
            }
            else if (resources.ContainsKey(key) && resources[key] is SolidColorBrush brush) brush.Color = color;
            else resources[key] = new SolidColorBrush(color);
        }

        // 系统材质仅由根层着色。整页和导航不再各自叠一层近乎不透明的底。
        bool mica = backdrop == WindowBackdropKind.Mica;
        int tint = dark ? 88 : 152;
        if (backdrop == WindowBackdropKind.Acrylic) tint += AcrylicDepth - 50;
        Palette("SurfaceBaseBrush", "#202020", "#F3F3F3", (byte)tint);
        // 浅色亚克力在深色桌面上也要保证工作区的明度，深度滑杆仍控制底层透色。
        Palette("WorkspaceTintBrush", "#202020", "#F3F3F3", !dark && backdrop == WindowBackdropKind.Acrylic ? (byte)176 : (byte)0);
        Palette("SurfaceSidebarBrush", glass ? Card.Day : "#202020", "#F3F3F3", dark ? (byte)12 : (byte)48);
        Palette("SurfacePageBrush", "#202020", "#F3F3F3", 0);
        Palette("SurfacePanelBrush", glass ? mica ? "#303030" : Card.Day : Card.Night, glass ? Card.Day : "#FAFAFA", mica ? dark ? (byte)112 : (byte)144 : dark ? (byte)8 : (byte)144, shared: ThemeInk.SurfacePanelBrush);
        Palette("SurfaceBarBrush", glass ? Card.Day : Card.Night, glass ? Card.Day : "#FAFAFA", dark ? (byte)8 : (byte)108);
        Palette("SurfaceFieldBrush", Subtle.Night, glass ? Card.Day : Subtle.Day, dark ? (byte)66 : (byte)124, shared: ThemeInk.SurfaceFieldBrush);
        Palette("SurfaceHoverBrush", glass ? Card.Day : "#383838", glass ? Text.Day : "#E8E8E8", dark ? (byte)24 : (byte)14, shared: ThemeInk.SurfaceHoverBrush);
        Palette("SurfaceSelectedBrush", glass ? "#10548A" : "#173D60", glass ? "#94C9FF" : "#DFEDFC", dark ? (byte)96 : (byte)108, shared: ThemeInk.SurfaceSelectedBrush);
        Palette("SurfaceGroupBrush", glass ? Card.Day : Card.Night, glass ? Card.Day : "#FAFAFA", dark ? (byte)12 : (byte)144);
        Palette("BorderGroupBrush", "#00000000", "#00000000", 0);
        Palette("SurfaceCardBrush", Card.Night, Card.Day, 196);
        Palette("SurfaceElevatedBrush", "#383838", "#E8E8E8", 249);
        Palette("SurfaceSubtleBrush", Subtle.Night, Subtle.Day, 247);
        Palette("SurfaceDialogBrush", "#303030", "#FFFFFF");
        Palette("SurfacePopupGlassBrush", "#303030", "#FFFFFF", dark ? (byte)128 : (byte)158);
        Palette("MeterTrackBrush", Secondary.Night, Secondary.Day, 48);
        resources["ComboBoxDropDownBackground"] = resources["SurfacePopupGlassBrush"];
        Palette("PaneOutlineBrush", "#1AE1E6EB", "#268C8C8C", dark ? (byte)26 : (byte)38);
        Palette("HighlightBrush", Highlight.Night, Highlight.Day);
        Palette("SwitchActiveBrush", HighContrast ? Highlight.Night : "#BDCDDC", HighContrast ? Highlight.Day : "#486887");
        Palette("SwitchMarkBrush", "#FFFFFF", "#FFFFFF");
        Palette("SwitchOnMarkBrush", HighContrast ? "#FFFFFF" : "#354962", "#FFFFFF");
        Palette("SwitchTrackBrush", "#42E1E6EB", "#568C8C8C", dark ? (byte)66 : (byte)86);
        Palette("PrimaryHoverBrush", "#035FC5", "#035FC5");
        Palette("PrimaryDownBrush", "#034FAD", "#034FAD");
        Palette("BorderSubtleBrush", "#3A3A3A", "#DEDEDE");
        Palette("BorderHoverBrush", "#828282", "#808080", shared: ThemeInk.BorderHoverBrush);
        Palette("BorderStrongBrush", "#525252", "#CDCDCD");
        Palette("TextPrimaryBrush", Text.Night, Text.Day, shared: ThemeInk.TextPrimaryBrush);
        Palette("TextSecondaryBrush", glass ? "#E0E5ED" : Secondary.Night, glass ? "#263445" : Secondary.Day, shared: ThemeInk.TextSecondaryBrush);
        Palette("TextMutedBrush", glass ? "#D0D7E1" : Muted.Night, glass ? "#344155" : Muted.Day, shared: ThemeInk.TextMutedBrush);
        Palette("AccentBlueBrush", Primary.Night, Primary.Day);
        Palette("AccentBlueTextBrush", glass ? "#C2E4FF" : Accent.Night, glass ? "#004B94" : Accent.Day, shared: ThemeInk.AccentBlueTextBrush);
        Palette("AccentBlueBgBrush", "#173D60", "#DFEDFC");
        Palette("GainBrush", Gain.Night, Gain.Day);
        Palette("LossBrush", Loss.Night, Loss.Day, shared: ThemeInk.LossBrush);
        Palette("WarnBrush", Warn.Night, Warn.Day);
    }
}
