using Avalonia.Controls;
using Avalonia.Input;
using PrismQuantDesktop.Services;
using PrismQuantDesktop.Views;

namespace PrismQuantDesktop;

public sealed partial class MainWindow
{
    internal sealed class LocalOptions
    {
        internal const string FileName = "desktop_interaction.json";
        public string NewsSource { get; set; } = "google";
        public string Translation { get; set; } = "auto";
        public string NewsLanguage { get; set; } = "ui";
        public string ResearchMarket { get; set; } = "tradfi_50";
        public string ResearchInterval { get; set; } = "1d";
        public string ResearchLimit { get; set; } = "3000";
        public string CrossFactor { get; set; } = "csmom_vol_adj";
        public string Horizon { get; set; } = "8";
        public string Rebalance { get; set; } = "gp_dynamic";
        public string Trend { get; set; } = "man_ahl_bell";
        public string RebalanceBars { get; set; } = "6";
        public bool StrongFocus { get; set; }
        public bool WideThumb { get; set; }
        public bool ShadowComparison { get; set; }
        public bool AlertsFirst { get; set; }
        public bool MinuteContext { get; set; }
        public bool SavePower { get; set; }
        public bool Battery { get; set; }
        public bool UtcClock { get; set; }
        public bool CategoryMotion { get; set; } = true;
        public Dictionary<string, string> Shortcuts { get; set; } = new();
        public void Save() => DesktopPaths.WriteJsonAtomic(FileName, this);
    }

    internal LocalOptions Options { get; } = DesktopPaths.ReadJson<LocalOptions>(LocalOptions.FileName) ?? new();
    internal static readonly string[] ExtraKeys = ["", "F2", "F4", "F6", "F7", "F8", "F9"];
    internal string LastTradeSymbol => _views.GetValueOrDefault("trade") is TradeView trade ? trade.PublicSymbol : "";

    internal void ApplyReadingOptions()
    {
        Classes.Set("strong-focus", Options.StrongFocus);
        Classes.Set("wide-thumb", Options.WideThumb);
    }

    internal void OpenExperiment(string page, string tab = "")
    {
        NavigateTo(page);
        switch (_viewHost.Content)
        {
            case ResearchView research: research.OpenSubTab(tab); break;
            case QuantEngineView engine: engine.OpenArena(); break;
            case JournalView journal: journal.OpenReproduction(); break;
        }
    }

    private bool RunShortcut(KeyEventArgs e)
    {
        if (_isLocked || e.Handled || e.KeyModifiers != KeyModifiers.None || e.Key < Key.F2 || e.Key > Key.F9
            || FocusManager?.GetFocusedElement() is TextBox or ComboBox) return false;
        var key = e.Key.ToString();
        if (Options.Shortcuts is null || !ExtraKeys.Contains(key)) return false;
        switch (Options.Shortcuts.FirstOrDefault(pair => pair.Value == key).Key)
        {
            case "search": FocusTopSearch(); break;
            case "settings": NavigateTo("settings"); break;
            case "refresh": _ = RefreshCurrentViewAsync(); break;
            case "mission": NavigateTo("mission"); break;
            case "assistant": ToggleCopilotDrawer(); break;
            default: return false;
        }
        return true;
    }

    internal bool SavingPower => Options.SavePower && (!IsActive || !IsVisible || WindowState == WindowState.Minimized
        || Options.Battery && System.Windows.Forms.SystemInformation.PowerStatus.PowerLineStatus == System.Windows.Forms.PowerLineStatus.Offline);

    internal void ApplyPowerMode()
    {
        bool saving = SavingPower;
        _clockTimer.Interval = TimeSpan.FromSeconds(saving ? 15 : 1);
        if (!saving && IsVisible) RefreshStatusClock();
    }
}
