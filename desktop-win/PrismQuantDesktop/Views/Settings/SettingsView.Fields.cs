using System.Globalization;
using System.Text.Json;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Controls.Primitives;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Views;

public sealed partial class SettingsView
{
    private enum Kind { Value, Int, Decimal, Secret, Symbols }

    // 回显、比较与提交使用同一份字段映射。凭据只用于本次提交，不保留副本。
    private sealed record Field(string Section, string Key, Control Input, Kind Type = Kind.Value, string Group = "", string SpecGroup = "")
    {
        private string _initial = "";
        public string Raw => Input switch
        {
            ComboBox cb => UiFactory.GetComboTag(cb),
            ToggleSwitch toggle => toggle.IsChecked == true ? "true" : "false",
            TextBox box => box.Text?.Trim() ?? "",
            _ => "",
        };
        public bool Dirty => Raw != _initial;
        public JsonElement Read(JsonElement snapshot)
        {
            if (Type == Kind.Secret) return default;
            var cfg = snapshot.GetObj("config");
            if (SpecGroup.Length != 0)
            {
                var source = Group.Length == 0 ? cfg : cfg.GetObj(Group);
                if (source.TryProp(Key, out var edited)) return edited;
                if (snapshot.GetObj("resolved_param_groups").GetObj(SpecGroup).TryProp(Key, out var resolved)) return resolved;
                return snapshot.GetObj("param_specs").GetObj(Key).TryProp("default", out var fallbackValue) ? fallbackValue : default;
            }
            if (Group.Length == 0) return cfg.TryProp(Key, out var root) ? root : default;
            if (cfg.GetObj(Group).TryProp(Key, out var custom)) return custom;
            var values = snapshot.GetObj("resolved_param_groups").GetObj(Group.Replace("_overrides", ""));
            return values.TryProp(Key, out var fallback) ? fallback : default;
        }

        public void Load(JsonElement snapshot)
        {
            var v = Read(snapshot);
            switch (Input)
            {
                case ComboBox cb:
                    cb.SelectedIndex = -1;
                    if (v.ValueKind == JsonValueKind.String)
                    {
                        var tag = Key is "language" or "cli_language" ? LocaleService.NormalizeLanguageCode(v.GetString()) : v.GetString();
                        UiFactory.SelectComboTag(cb, tag);
                        if (!UiFactory.GetComboTag(cb).Equals(tag, StringComparison.OrdinalIgnoreCase))
                            cb.SelectedIndex = -1;
                    }
                    break;
                case ToggleSwitch tg:
                    tg.IsChecked = v.ValueKind == JsonValueKind.True;
                    break;
                case TextBox tb:
                    tb.Text = v.ValueKind switch
                    {
                        JsonValueKind.Array when Type == Kind.Symbols => string.Join(", ", v.EnumerateArray()
                            .Where(e => e.ValueKind == JsonValueKind.String).Select(e => e.GetString())),
                        JsonValueKind.String => v.GetString(),
                        JsonValueKind.Number => v.GetRawText(),
                        _ => "",
                    };
                    break;
            }
            _initial = Raw;
        }

        public bool TryValue(JsonElement specs, out object? value)
        {
            string s = Raw;
            value = null;
            switch (Type)
            {
                case Kind.Decimal:
                case Kind.Int:
                    if (!double.TryParse(s, NumberStyles.Float, CultureInfo.InvariantCulture, out double number) ||
                        !double.IsFinite(number) || number < 0 && SpecGroup.Length == 0) return false;
                    if (Type == Kind.Int)
                    {
                        if (!int.TryParse(s, NumberStyles.Integer, CultureInfo.InvariantCulture, out int integer)) return false;
                        value = integer;
                    }
                    else value = number;
                    var spec = specs.GetObj(Key);
                    if (number < spec.GetDouble("min") || number > spec.GetDouble("max")) return false;
                    return Key switch
                    {
                        "futures_leverage" => number is >= 1 and <= 30,
                        "max_positions" => number is >= 1 and <= 200,
                        "max_position_pct" or "daily_loss_limit_pct" or "intraday_stop_loss_pct" => number is > 0 and <= 1,
                        "dashboard_port" => number is >= 1 and <= 65535,
                        "paper_capital_usd" or "prediction_paper_capital_usd" or "crypto_paper_capital_usd" => number > 0,
                        _ => true,
                    };
                case Kind.Symbols:
                    var symbols = s.ToUpperInvariant().Split([',', '，', ' ', '\t', '\n', '\r'], StringSplitOptions.RemoveEmptyEntries);
                    value = symbols.Distinct().ToArray();
                    return symbols.Length > 0 || Key == "us_custom_universe";
                default:
                    if (Input is ToggleSwitch) value = s == "true";
                    else if (Key is "language" or "cli_language") value = s.StartsWith("zh-") ? s : s.Split('-')[0];
                    else value = s;
                    return Input is not ComboBox || s.Length != 0;
            }
        }
    }

    private Field[] _fields = [];
    private void BindFields()
    {
        _fields =
        [
            new("general", "ui_mode", _uiModeCombo),
            new("general", "language", _langCombo),
            new("general", "display_timezone", _tzCombo),
            new("general", "dashboard_poll_seconds", _pollSecBox, Kind.Int),
            new("general", "compact_tables", _compactTablesChk),

            new("tradfi-broker", "workspace_partition", _partitionCombo),
            new("tradfi-broker", "us_session_mode", _usSessionCombo),
            new("tradfi-broker", "ibkr_gateway_url", _ibkrGwUrlBox),
            new("tradfi-broker", "ibkr_account_id", _ibkrAccountBox, Kind.Secret),
            new("tradfi-broker", "ibkr_verify_ssl", _ibkrVerifySslChk),
            new("tradfi-broker", "kline_fallback_enabled", _klineFallbackChk),
            new("tradfi-broker", "tradfi_kline_source", _tradfiKlineSrcCombo),
            new("tradfi-broker", "tradfi_kline_custom_url", _tradfiKlineUrlBox),
            new("tradfi-broker", "tradfi_kline_custom_auth_header", _tradfiKlineAuthBox),
            new("tradfi-broker", "schwab_client_id", _schwabKeyBox, Kind.Secret),
            new("tradfi-broker", "schwab_client_secret", _schwabSecBox, Kind.Secret),
            new("tradfi-broker", "alpaca_api_key", _alpacaKeyBox, Kind.Secret),
            new("tradfi-broker", "alpaca_api_secret", _alpacaSecBox, Kind.Secret),
            new("tradfi-broker", "tradier_access_token", _tradierTokenBox, Kind.Secret),
            new("tradfi-broker", "tradier_account_id", _tradierAcctBox, Kind.Secret),
            new("tradfi-broker", "moomoo_account_id", _moomooAcctBox, Kind.Secret),
            new("tradfi-broker", "moomoo_unlock_pwd", _moomooPwdBox, Kind.Secret),
            new("tradfi-broker", "kline_tradfi_api_key", _tradfiKlineKeyBox, Kind.Secret),

            new("crypto-exchange", "crypto_universe", _cryptoUniverseBox, Kind.Symbols),
            new("crypto-exchange", "venue_base_url", _cryptoBaseUrlBox),
            new("crypto-exchange", "crypto_kline_source", _cryptoKlineSrcCombo),
            new("crypto-exchange", "crypto_kline_custom_url", _cryptoKlineUrlBox),
            new("crypto-exchange", "crypto_kline_custom_auth_header", _cryptoKlineAuthBox),
            new("crypto-exchange", "binance_api_key", _binanceKeyBox, Kind.Secret),
            new("crypto-exchange", "binance_api_secret", _binanceSecBox, Kind.Secret),
            new("crypto-exchange", "bybit_api_key", _bybitKeyBox, Kind.Secret),
            new("crypto-exchange", "bybit_api_secret", _bybitSecBox, Kind.Secret),
            new("crypto-exchange", "okx_api_key", _okxKeyBox, Kind.Secret),
            new("crypto-exchange", "okx_api_secret", _okxSecBox, Kind.Secret),
            new("crypto-exchange", "okx_api_passphrase", _okxPassBox, Kind.Secret),
            new("crypto-exchange", "bitget_api_key", _bitgetKeyBox, Kind.Secret),
            new("crypto-exchange", "bitget_api_secret", _bitgetSecBox, Kind.Secret),
            new("crypto-exchange", "bitget_api_passphrase", _bitgetPassBox, Kind.Secret),
            new("crypto-exchange", "gateio_api_key", _gateKeyBox, Kind.Secret),
            new("crypto-exchange", "gateio_api_secret", _gateSecBox, Kind.Secret),
            new("crypto-exchange", "kucoin_api_key", _kucoinKeyBox, Kind.Secret),
            new("crypto-exchange", "kucoin_api_secret", _kucoinSecBox, Kind.Secret),
            new("crypto-exchange", "kucoin_api_passphrase", _kucoinPassBox, Kind.Secret),
            new("crypto-exchange", "hyperliquid_wallet_address", _hlWalletBox, Kind.Secret),
            new("crypto-exchange", "hyperliquid_private_key", _hlPrivKeyBox, Kind.Secret),
            new("crypto-exchange", "kline_crypto_api_key", _cryptoKlineKeyBox, Kind.Secret),

            new("prediction", "prediction_live_provider", _predProvCombo),
            new("prediction", "prediction_paper_capital_usd", _predCapBox, Kind.Decimal),
            new("prediction", "prediction_kelly_fraction", _predKellyBox, Kind.Decimal),
            new("prediction", "prediction_min_edge_pct", _predMinEdgeBox, Kind.Decimal),
            new("prediction", "prediction_daily_loss_cap_pct", _predDailyLossCapBox, Kind.Decimal),
            new("prediction", "prediction_early_tp_prob", _predEarlyTpBox, Kind.Decimal),
            new("prediction", "prediction_risk_free_rate_pct", _predRfRateBox, Kind.Decimal),
            new("prediction", "prediction_require_clob_l2", _predReqClobChk),
            new("prediction", "prediction_short_shadow_only", _predShortShadowChk),
            new("prediction", "polymarket_private_key", _polyKeyBox, Kind.Secret),
            new("prediction", "polymarket_funder_address", _polyFunderBox, Kind.Secret),
            new("prediction", "prediction_max_stake_usd", _predMaxStakeBox, Kind.Decimal),

            new("llm", "llm_enabled", _llmEnabledChk),
            new("llm", "llm_provider", _llmProvCombo),
            new("llm", "llm_model", _llmModelBox),
            new("llm", "llm_base_url", _llmUrlBox),
            new("llm", "llm_cost_cap_usd", _llmBudgetBox, Kind.Decimal),
            new("llm", "llm_temperature", _llmTempBox, Kind.Decimal),
            new("llm", "llm_max_tokens", _llmTokensBox, Kind.Int),
            new("llm", "llm_timeout_seconds", _llmTimeoutBox, Kind.Int),
            new("llm", "llm_refresh_minutes", _llmRefreshMinBox, Kind.Int),
            new("llm", "llm_max_age_minutes", _llmMaxAgeMinBox, Kind.Int),
            new("llm", "llm_news_lookback_hours", _llmLookbackBox, Kind.Int),
            new("llm", "llm_json_fallback", _llmJsonStrictChk),
            new("llm", "llm_secret", _llmKeyBox, Kind.Secret),

            new("strategy", "benchmark_symbol", _benchCombo),
            new("strategy", "dynamic_universe_enabled", _dynPoolChk),
            new("strategy", "us_custom_universe", _customPoolBox, Kind.Symbols),
            new("strategy", "cta_lookback_days", _ctaLookbackBox, Kind.Int, Group: "strategy_overrides"),
            new("strategy", "cta_target_vol_pct", _ctaTargetVolBox, Kind.Decimal, Group: "strategy_overrides"),
            new("strategy", "cta_rebalance_bars", _ctaRebalBarsBox, Kind.Int, Group: "strategy_overrides"),
            new("strategy", "cta_turnover_buffer", _ctaTurnBufBox, Kind.Decimal, Group: "strategy_overrides"),
            new("strategy", "cta_corr_cluster_damping", _ctaCorrDampBox, Kind.Decimal, Group: "strategy_overrides"),

            new("crypto-ops", "crypto_leverage_mode", _leverageModeCombo),
            new("crypto-ops", "crypto_paper_capital_usd", _cryptoPaperCapBox, Kind.Decimal),
            new("crypto-ops", "futures_live_capital_cap_usd", _futuresLiveCapBox, Kind.Decimal),
            new("crypto-ops", "futures_leverage", _cryptoLevBox, Kind.Int),
            new("crypto-ops", "futures_max_risk_per_trade_pct", _futuresRiskPctBox, Kind.Decimal),
            new("crypto-ops", "crypto_live_max_dd_stop_pct", _cryptoDailyDdBox, Kind.Decimal),
            new("crypto-ops", "crypto_breakeven_r", _cryptoBeRBox, Kind.Decimal),
            new("crypto-ops", "crypto_trailing_atr_mult", _cryptoTrailAtrBox, Kind.Decimal),
            new("crypto-ops", "crypto_maker_only_entry", _cryptoMakerOnlyChk),
            new("crypto-ops", "crypto_ws_fast_mode", _cryptoWsFastChk),

            new("risk", "paper_capital_usd", _riskCapitalBox, Kind.Decimal),
            new("risk", "max_positions", _riskMaxPosBox, Kind.Int, Group: "risk_overrides"),
            new("risk", "max_position_pct", _riskMaxPosPctBox, Kind.Decimal, Group: "risk_overrides"),
            new("risk", "intraday_stop_loss_pct", _riskStopLossBox, Kind.Decimal, Group: "risk_overrides"),
            new("risk", "daily_loss_limit_pct", _riskDailyLossBox, Kind.Decimal, Group: "risk_overrides"),
            new("risk", "max_orders_per_day", _riskMaxOrdersDayBox, Kind.Int, Group: "risk_overrides"),
            new("risk", "loop_seconds", _riskLoopSecBox, Kind.Int, Group: "risk_overrides"),
            new("risk", "max_spread_bps", _riskMaxSpreadBox, Kind.Decimal, Group: "risk_overrides"),
            new("risk", "limit_offset_bps", _riskLimitOffsetBox, Kind.Decimal, Group: "risk_overrides"),
            new("risk", "max_limit_deviation_pct", _riskMaxLimitDevBox, Kind.Decimal, Group: "risk_overrides"),
            new("risk", "max_quote_age_s", _riskMaxQuoteAgeBox, Kind.Int, Group: "risk_overrides"),
            new("risk", "order_tif", _riskTifCombo, Group: "risk_overrides"),
            new("risk", "stale_order_cancel_cycles", _riskCancelCyclesBox, Kind.Int, Group: "risk_overrides"),
            new("risk", "paper_fee_bps", _riskPaperFeeBox, Kind.Decimal, Group: "risk_overrides"),
            new("risk", "paper_slippage_bps", _riskPaperSlipBox, Kind.Decimal, Group: "risk_overrides"),
            new("risk", "extended_max_spread_bps", _riskExtSpreadBox, Kind.Decimal, Group: "risk_overrides"),
            new("risk", "overnight_max_spread_bps", _riskOvernightSpreadBox, Kind.Decimal, Group: "risk_overrides"),
            new("risk", "extended_position_scale", _riskExtPosScaleBox, Kind.Decimal, Group: "risk_overrides"),
            new("risk", "overnight_position_scale", _riskOvernightPosScaleBox, Kind.Decimal, Group: "risk_overrides"),
            new("risk", "extended_limit_offset_bps", _riskExtLimitOffBox, Kind.Decimal, Group: "risk_overrides"),
            new("risk", "extended_auction_buffer_enabled", _riskExtAuctionBufChk, Group: "risk_overrides"),
            new("risk", "extended_paper_extra_slip_bps", _riskExtSlipBox, Kind.Decimal, Group: "risk_overrides"),

            new("alerts", "webhook_enabled", _webhookEnabledChk),
            new("alerts", "alert_webhook_url", _webhookUrlBox, Kind.Secret),

            new("engine", "cloud_executor_enabled", _cloudEnabledChk),
            new("engine", "cloud_executor_url", _cloudUrlBox),
            new("engine", "cloud_executor_secret", _cloudTokenBox, Kind.Secret),

            new("developer", "dashboard_port", _dashPortBox, Kind.Int),
            new("developer", "http_proxy_url", _proxyBox),
            new("developer", "api_timeout_seconds", _apiTimeoutBox, Kind.Int),
            new("developer", "api_max_retries", _apiRetriesBox, Kind.Int),
            new("developer", "cli_language", _cliLangCombo),
            new("developer", "dry_run_orders", _dryRunChk),
            new("developer", "debug_trace_payloads", _debugTraceChk),

            new("about", "github_update_repo", _ghRepoBox),
            new("about", "github_update_branch", _ghBranchBox),
            new("about", "github_update_channel", _ghChannel),
            new("about", "github_update_poll_minutes", _ghPollMinBox, Kind.Int),
            new("about", "github_update_enabled", _ghUpdEnabledChk),
            new("about", "github_update_notify", _ghUpdNotifyChk),
            new("about", "github_update_token", _ghTokenBox, Kind.Secret),
        ];
        foreach (var field in _fields)
        {
            if (field.Input is TextBox && field.Section is "tradfi-broker" or "crypto-exchange" or "prediction" or "about")
                field.Input.Classes.Add("settings-field");
            if (field.Type == Kind.Secret && field.Input is TextBox secret)
                secret.PasswordChar = '●';
            field.Input.IsEnabled = false;
            field.Input.PropertyChanged += OnSettingChanged;
        }
        _rawJsonBox.IsEnabled = false;
        _rawJsonBox.PropertyChanged += OnSettingChanged;
    }

    private void OnSettingChanged(object? sender, AvaloniaPropertyChangedEventArgs args)
    {
        if (_applying || _disposed || (args.Property != TextBox.TextProperty &&
            args.Property != SelectingItemsControl.SelectedItemProperty && args.Property != ToggleButton.IsCheckedProperty)) return;
        _editRevision++;
        UpdateSaveBar();
    }
}
