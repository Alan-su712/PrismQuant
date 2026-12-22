using Avalonia.Controls;

namespace PrismQuantDesktop.Services;

public interface IWorkstationView
{
    Task RefreshAsync(bool silent = false);
}

public sealed class WorkstationHost
{
    public required PrismApiClient Api { get; init; }
    public required BackendHostService Backend { get; init; }
    public EngineGuardianService? Guardian { get; init; }
    public required Window OwnerWindow { get; init; }
    public required Action<string, string> ShowToastAction { get; init; }
    public required Action<string> NavigateToAction { get; init; }
    public required Action<string, string> OpenSymbolInTerminalAction { get; init; }
    public required Action<string> ApplyUiModeAction { get; init; }
    public required Action<bool> ApplyThemeAction { get; init; }
    public required Action<string> ApplyBackdropAction { get; init; }
    public required Action<string, string> ApplyFontAction { get; init; }
    public required Func<string> GetUiMode { get; init; }
    public required Func<bool> GetIsDark { get; init; }
    public required Func<string> GetBackdropMode { get; init; }
    public required Func<string> GetFontPreset { get; init; }
    public required Func<string> GetFontRenderMode { get; init; }
    public required Action<bool, string?> SetBusyAction { get; init; }
    public required Action<string> NavigateToSettingsSectionAction { get; init; }
    public required Action ShowCommandPaletteAction { get; init; }
    public required Action LockToLoginPortalAction { get; init; }
    public required Action OpenKillDialogAction { get; init; }
    public required Action OpenResumeDialogAction { get; init; }
    public required Action<string, string> ShowCodeDialogAction { get; init; }
    public Action<bool?>? ToggleMiniTickerAction { get; init; }
    public Func<bool>? GetMiniTickerVisible { get; init; }
    public Action<int>? OpenOnboardingWizardAction { get; init; }
    public Action? ToggleNotificationCenterAction { get; init; }
    public WorkspaceLinkBroker LinkBroker { get; init; } = new();
    public Action? ToggleEngineDrawerAction { get; init; }

    /// <summary>当前用户配置的美股主券商（如 schwab / ibkr / alpaca / tradier / moomoo），供分域拉取 /api/status?venue= 使用。</summary>
    public string ActiveTradfiVenue { get; set; } = "schwab";
    /// <summary>当前用户配置的加密主交易所（如 binance / bybit / okx），供分域拉取 /api/status?venue= 使用。</summary>
    public string ActiveCryptoVenue { get; set; } = "binance";
    /// <summary>DawnUI `06/private-balance` 全局资产隐私掩码开关（一键遮蔽净值、现金与实盘余额）。</summary>
    public bool PrivacyMasked { get; private set; }
    public event Action<bool>? PrivacyMaskChanged;

    public void TogglePrivacyMask()
    {
        PrivacyMasked = !PrivacyMasked;
        PrivacyMaskChanged?.Invoke(PrivacyMasked);
    }

    public string MaskAmount(string visibleText) => PrivacyMasked ? "••••••" : visibleText;

    public string UiMode => GetUiMode();
    public bool IsDarkTheme => GetIsDark();
    public string BackdropMode => GetBackdropMode();
    public string FontPreset => GetFontPreset();
    public string FontRenderMode => GetFontRenderMode();
    public bool IsMiniTickerVisible => GetMiniTickerVisible?.Invoke() == true;

    public void ToggleMiniTicker(bool? show = null) => ToggleMiniTickerAction?.Invoke(show);
    public void OpenOnboardingWizard(int startStep = 0) => OpenOnboardingWizardAction?.Invoke(startStep);
    public void ToggleNotificationCenter() => ToggleNotificationCenterAction?.Invoke();
    public void ToggleEngineDrawer() => ToggleEngineDrawerAction?.Invoke();

    public void Notify(string message, bool isError = false)
        => ShowToastAction(message, isError ? "error" : "ok");

    public void PushAlert(string title, string message, string category = "system", string level = "info", string? dedupKey = null)
    {
        if (NotificationCenterService.Push(title, message, category, level, dedupKey) && !NotificationCenterService.DoNotDisturb)
            ShowToastAction($"{title}：{message}", level);
    }

    public void Toast(string message, string kind = "ok") => ShowToastAction(message, kind);
    public void SetBusy(bool busy, string? text = null) => SetBusyAction(busy, text);
    public void Navigate(string key) => NavigateToAction(key);
    public void OpenSymbolInTrade(string market, string symbol) => OpenSymbolInTerminalAction(market, symbol);
    public void NavigateToSettingsSection(string section) => NavigateToSettingsSectionAction(section);

    public void SwitchView(string key) => NavigateToAction(key);
    public void OpenTrade(string market, string symbol) => OpenSymbolInTerminalAction(market, symbol);
    public void OpenSettingsSection(string section) => NavigateToSettingsSectionAction(section);
    public void OpenKillDialog() => OpenKillDialogAction();
    public void OpenResumeDialog() => OpenResumeDialogAction();
    public void ShowCode(string title, string code) => ShowCodeDialogAction(title, code);
    public void ApplyTheme(bool dark) => ApplyThemeAction(dark);
    public void ApplyBackdrop(string mode) => ApplyBackdropAction(mode);
    public void ApplyFont(string fontPreset, string renderMode) => ApplyFontAction(fontPreset, renderMode);

    public async Task RunBusyAsync(string statusText, Func<Task> action)
    {
        SetBusyAction(true, statusText);
        try { await action(); }
        finally { SetBusyAction(false, null); }
    }
}
