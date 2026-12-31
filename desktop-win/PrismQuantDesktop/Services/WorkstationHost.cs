using System.Text.Json;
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
    public Action? OpenExecutionModeAction { get; init; }
    public required Action OpenKillDialogAction { get; init; }
    public required Action OpenResumeDialogAction { get; init; }
    public required Action<string, string> ShowCodeDialogAction { get; init; }
    public Action<bool?>? ToggleMiniTickerAction { get; init; }
    public Func<bool>? GetMiniTickerVisible { get; init; }
    public Action<int>? OpenOnboardingWizardAction { get; init; }
    public Action? ToggleNotificationCenterAction { get; init; }
    public WorkspaceLinkBroker LinkBroker { get; init; } = new();
    public Action? ToggleEngineDrawerAction { get; init; }

    private string _tradfi = "schwab", _crypto = "binance";
    private string _stockFeed = "auto", _cryptoFeed = "auto";

    public string ActiveTradfiVenue { get => _tradfi; set => UpdateVenue("tradfi", ref _tradfi, value); }
    public string ActiveCryptoVenue { get => _crypto; set => UpdateVenue("crypto", ref _crypto, value); }
    internal event Action<string>? ChannelChanged;
    internal event Action? AccountChanged;
    internal event Action? OverviewChanged;
    internal void RefreshOverview() => OverviewChanged?.Invoke();
    internal JsonElement SpotSnapshot { get; set; }
    internal bool StartWithCrypto { get; set; }
    internal AccountScope Accounts => new(_tradfi, _crypto);

    private void UpdateVenue(string market, ref string field, string value)
    {
        string venue = MarketChannel.Normalize(value);
        if (venue.Length == 0 || venue == field) return;
        field = venue;
        InvalidateAccounts();
        ChannelChanged?.Invoke(market);
    }

    private JsonElement _broker;
    private long _brokerSession, _brokerRevision;
    internal void InvalidateAccounts()
    {
        SpotSnapshot = default;
        ClearBroker();
        AccountChanged?.Invoke();
    }

    private void ClearBroker()
    {
        StockReadError = null;
        _readingStock = null;
        _brokerRevision++;
        _broker = default;
    }

    // 券商只读快照只在当前会话内共享，绝不参与授权或策略账本。
    internal JsonElement ReadStock(JsonElement status)
    {
        if (PrivacyMasked || MarketChannel.Normalize(status.GetObj("system").GetStr("venue")) != Accounts.Stock) return default;
        var health = status.GetObj("system").GetObj("schwab_token_health");
        if (Accounts.Stock == "schwab" && (ExecutionAuthorization.Flag(health, "configured") == false ||
            health.GetStr("status") == "expired" || health.GetDouble("hours_remaining") <= 0))
        {
            ClearBroker();
            return default;
        }
        var radar = Accounts.StockRadar(status);
        if (status.TryProp("risk_radar", out var raw) && raw.ValueKind != JsonValueKind.Null)
        {
            if (radar.ValueKind != JsonValueKind.Object) ClearBroker();
            if (radar.ValueKind == JsonValueKind.Object && _brokerSession == DesktopCacheService.SessionVersion &&
                _broker.GetStr("venue") == Accounts.Stock && DateTimeOffset.TryParse(_broker.GetStr("generated_utc"), out var local) &&
                DateTimeOffset.TryParse(radar.GetStr("generated_utc"), out var remote) && local > remote) return _broker;
            return radar;
        }
        return (status.GetStr("account_source") == "unavailable" || Accounts.MatchesStatus(status)) && _brokerSession == DesktopCacheService.SessionVersion &&
            _broker.GetStr("venue") == Accounts.Stock ? _broker : default;
    }

    internal string? StockReadError { get; private set; }
    private Task<JsonElement>? _readingStock;
    internal bool ReadingStock => _readingStock is { IsCompleted: false };
    internal Task<JsonElement> RefreshStockAsync()
    {
        if (PrivacyMasked) return Task.FromResult(default(JsonElement));
        return ReadingStock ? _readingStock! : _readingStock = RequestStockAsync();
    }

    private async Task<JsonElement> RequestStockAsync()
    {
        if (PrivacyMasked) return default;
        var scope = Accounts;
        long session = DesktopCacheService.SessionVersion, revision = ++_brokerRevision;
        StockReadError = null;
        var result = await Api.PostAsync("/api/refresh-radar", new { venue = scope.Stock, include_8k = false, account_only = scope.Stock == "schwab" }, timeoutSec: 45);
        if (session != DesktopCacheService.SessionVersion || revision != _brokerRevision || scope != Accounts || PrivacyMasked) return default;
        var snapshot = result.Ok && MarketChannel.Confirmed(result.Data, "ok") ? scope.StockRadar(result.Data) : default;
        if (snapshot.ValueKind != JsonValueKind.Object)
        {
            StockReadError = result.StatusCode switch
            {
                401 or 403 => "节点未登录",
                0 or 408 or 504 => "读取超时",
                _ => "快照不可用",
            };
            return default;
        }
        _brokerSession = session;
        return _broker = snapshot;
    }

    internal void ResetSources()
    {
        SpotSnapshot = default;
        ClearBroker();
        StartWithCrypto = false;
        _tradfi = "schwab";
        _crypto = "binance";
        _stockFeed = _cryptoFeed = "auto";
    }

    private const string PerpSetting = "tradfi_perp_quotes.json";
    internal bool AutoTradfiPerps { get; private set; } = DesktopPaths.ReadJson<bool?>(PerpSetting) ?? true;

    internal void SetAutoTradfiPerps(bool enabled)
    {
        if (enabled == AutoTradfiPerps) return;
        DesktopPaths.WriteJsonAtomic(PerpSetting, enabled);
        AutoTradfiPerps = enabled;
        ChannelChanged?.Invoke("crypto");
    }

    internal MarketChannel SymbolChannel(string market, string symbol)
    {
        var source = Channel(market);
        if (!AutoTradfiPerps || source is not { Market: "crypto", Venue: "binance", Product: "spot" } ||
            !symbol.EndsWith("USDT", StringComparison.OrdinalIgnoreCase)) return source;
        if (symbol.ToUpperInvariant() is "QQQUSDT" or "NVDAUSDT" or "TSLAUSDT" or "AAPLUSDT" or
            "SPYUSDT" or "MSTRUSDT" or "COINUSDT" or "XAUUSDT" or "XAGUSDT")
            return MarketChannel.Select("crypto", "binance", "binance_perpetual");
        return source;
    }

    internal string Selection(string market) => market == "crypto" ? _cryptoFeed : _stockFeed;
    internal MarketChannel Channel(string market) => MarketChannel.Select(market,
        market == "crypto" ? _crypto : _tradfi, Selection(market));

    internal void SelectChannel(string market, string selection)
    {
        if (Selection(market) == selection) return;
        if (market == "tradfi" && selection is "auto" or "schwab" or "ibkr" or "moomoo")
            _stockFeed = selection;
        else if (market == "crypto" && selection is "auto" or "binance_spot" or "binance_perpetual" or "bybit" or "okx" or "bitget")
            _cryptoFeed = selection;
        else return;
        ChannelChanged?.Invoke(market);
    }
    /// <summary>DawnUI `06/private-balance` 全局资产隐私掩码开关（一键遮蔽净值、现金与实盘余额）。</summary>
    internal ResidentMarket? Resident { get; private set; }
    internal bool PublicStreamsEnabled
    {
        get => Resident != null;
        set
        {
            if (!value) Resident = null;
            else if (Resident == null)
            {
                Resident = new ResidentMarket(this);
                _ = Resident.RunAsync();
            }
        }
    }
    public bool PrivacyMasked { get; private set; }
    public event Action<bool>? PrivacyMaskChanged;

    public void TogglePrivacyMask()
    {
        PrivacyMasked = !PrivacyMasked;
        if (PrivacyMasked) { SpotSnapshot = default; ClearBroker(); }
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
        if (!PrivacyMasked) NotificationCenterService.Push(title, message, category, level, dedupKey, dedupKey == null ? 0 : 20, sessionOnly: category == "trade");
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
