using System.Text.Json;
using Avalonia.Controls;
using PrismQuantDesktop.Dialogs;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Views;

public sealed partial class SettingsView
{
    private readonly long _session = DesktopCacheService.SessionVersion;
    private int _readRevision, _editRevision;
    private bool _disposed;
    private bool Current => !_disposed && _session == DesktopCacheService.SessionVersion;
    private JsonElement Config => _lastSettingsSnapshot.GetObj("config");
    private static bool Confirmed(JsonElement body) => body.TryProp("ok", out var ok) && ok.ValueKind == JsonValueKind.True;
    private static bool Paper(JsonElement cfg) => cfg.GetStr("execution_mode") == "paper" &&
        ExecutionAuthorization.Flag(cfg, "live_auto_trade_enabled") == false &&
        ExecutionAuthorization.Flag(cfg, "prediction_live_enabled") == false;

    public async Task RefreshAsync(bool silent = false)
    {
        if (!Current || _saving || silent && _loadedOnce) return;
        if (_loadedOnce && (RawDraft || _fields.Any(f => f.Dirty)))
        {
            if (!silent) _host.Notify("仍有未保存的更改，请先保存或撤销。", true);
            return;
        }
        int revision = ++_readRevision, edits = _editRevision;
        var res = await _host.Api.GetAsync("/api/settings");
        if (!Current || revision != _readRevision || _saving || edits != _editRevision) return;
        if (!res.Ok || res.FromCache || ExecutionAuthorization.Flag(res.Data, "ok") == false || res.Data.GetObj("config").ValueKind != JsonValueKind.Object)
        {
            SetFieldsEnabled(false);
            UpdateSaveBar();
            return;
        }
        ApplySettingsPayload(res.Data);
        if (_currentKey == "agent-hub") _ = LoadAgentHubAsync();
        _ = ProbeBackendAsync(quiet: true);
        if (_currentKey == "tradfi-broker") _ = LoadSchwabTokenHealthAsync();
        if (_currentKey == "about") _ = LoadUpdateStatusAsync();
        await LoadDispatcherAsync();
    }

    private int _dispatcherRead;
    private async Task LoadDispatcherAsync()
    {
        if (!Current || _saving) return;
        int read = ++_dispatcherRead;
        var disp = await _host.Api.GetAsync("/api/research/dispatcher/status", timeoutSec: 15);
        if (!Current || read != _dispatcherRead || _saving) return;
        var d = disp.Data.GetObj("config");
        if (d.ValueKind != JsonValueKind.Object) d = disp.Data;
        bool available = disp.Ok && !disp.FromCache && ExecutionAuthorization.Flag(disp.Data, "ok") != false;
        if (!available) d = default;
        _dispatcherSnapshot = d;
        _applying = true;
        try
        {
            _reviewHint.Text = ExecutionAuthorization.Flag(disp.Data, "config_valid") == false ? "调度配置校验失败，自动审批不可用。请先修复配置。" :
                ExecutionAuthorization.Flag(disp.Data, "config_valid") == true && !available ? "研究记录未通过核验，自动审批不可用。请先检查研究记录。" :
                !available ? "未能读取研究服务，请重新核对。" :
                ExecutionAuthorization.Flag(d, "auto_approve_research") == null ? "当前服务未提供自动审批。更新并重启看板后，点击重新核对。" :
                !Paper(Config) ? "请先切换到模拟模式并关闭实盘授权，再调整自动审批。" :
                ExecutionAuthorization.Flag(d, "auto_propose_if_pass") == false ? "自动生成提案已关闭，暂无新提案可审批。" :
                "新研究须通过盲测、科学检验和审稿。规则只记录审批，不下单。历史提案仍需人工复核。";
            var history = disp.Data.GetArr("history");
            if (_currentKey == "agent-hub" && available && d.GetBool("auto_approve_research") && d.GetBool("auto_propose_if_pass")
                && ExecutionAuthorization.Flag(disp.Data, "running") != true
                && history.Count > 0 && history.All(run => ExecutionAuthorization.Flag(run, "passed_oos_gate") == false))
                _reviewHint.Text = "近期研究均未通过样本外检验，没有生成可自动审批的新提案。历史提案仍需人工复核。";
            ToolTip.SetTip(_autoReview, _reviewHint.Text);
            foreach (var (key, toggle) in DispatcherFields())
            {
                bool supported = d.TryProp(key, out var value) && value.ValueKind is JsonValueKind.True or JsonValueKind.False;
                toggle.IsEnabled = supported || toggle == _autoReview;
                toggle.IsChecked = value.ValueKind == JsonValueKind.True;
            }
        }
        finally { _applying = false; }
    }

    private void SetFieldsEnabled(bool enabled)
    {
        _loadedOnce = enabled;
        foreach (var field in _fields) field.Input.IsEnabled = enabled;
        _rawJsonBox.IsEnabled = enabled;
    }

    private void ApplySettingsPayload(JsonElement snapshot, Field[]? written = null)
    {
        _applying = true;
        try
        {
            bool keepRaw = written != null && RawDraft && _currentKey != "developer";
            _lastSettingsSnapshot = snapshot;
            var cfg = Config;
            DisplayClock.Select(cfg.GetStr("display_timezone"));
            MarketChannel.SessionMode = cfg.GetStrOr("us_session_mode", "23h");
            SetFieldsEnabled(true);
            _unlockAllStratChk.IsChecked = ExecutionAuthorization.Flag(cfg, "live_unlock_all_strategies");
            DesktopCacheService.SetForSession("settings_v1", snapshot, _session);
            UiFactory.SelectComboTag(_closeActionCombo, TrayHostService.CloseAction);
            _miniTickerChk.IsChecked = _host.IsMiniTickerVisible || TrayHostService.AutoShowMiniTicker;
            string venue = MarketChannel.Normalize(cfg.GetStr("venue"));
            if (_usVenueCards.ContainsKey(venue)) _host.ActiveTradfiVenue = venue;
            if (_cryptoVenueCards.ContainsKey(venue)) _host.ActiveCryptoVenue = venue;
            SyncUsVenueBadges(venue);
            SyncCryptoVenueBadges(venue);
            SyncPredVenueBadges(cfg.GetStr("prediction_live_provider"));
            _syncingLangCombo = true;
            foreach (var field in _fields)
                if (written == null || written.Contains(field) || !field.Dirty)
                    field.Load(snapshot);
            ShowVenueAddress();
            ApplyLlmProviderDefaults(UiFactory.GetComboTag(_llmProvCombo, "ollama"), overwriteModel: false);
            var freeze = snapshot.GetObj("left_track_freeze");
            _freezeBanner.IsVisible = freeze.GetBool(false, "active", "frozen");
            _freezeBannerTxt.Text = $"策略冻结中  ·  {freeze.GetStr("tradfi_strategy_locked")}  ·  {freeze.GetStr("gate_90d_target_utc")}";
            if (_strategyCurrent.Text != cfg.GetStr("strategy_mode"))
            {
                _strategiesLoaded = false;
                if (StrategyCurrent && !_editingStrategy) _ = LoadStrategiesCatalogAsync();
            }
            _strategyCurrent.Text = cfg.GetStr("strategy_mode") is { Length: > 0 } strategy ? strategy : "未返回策略";
            if (!keepRaw) _rawJsonBox.Text = _rawInitial = FormatParameters(cfg);
            if (_currentKey == "developer") { RenderDevParamGroup(); RenderDevRuntimeEnv(); }
        }
        finally
        {
            _syncingLangCombo = false;
            _applying = false;
            UpdateSaveBar();
        }
    }

    private void SetPrimaryUsVenue(string id) => _ = SwitchVenueAsync(id, false);
    private void SetPrimaryCryptoVenue(string id) => _ = SwitchVenueAsync(id, true);
    private async Task SwitchVenueAsync(string id, bool crypto)
    {
        if (_saving || !_loadedOnce || !Current || !(crypto ? _cryptoVenueCards : _usVenueCards).ContainsKey(id)) return;
        string was = Config.GetStr("venue");
        if (was == id) { _host.Notify("已是当前交易渠道"); return; }
        if (was.Length == 0 || !Paper(Config) || _host.PrivacyMasked)
        {
            _host.Notify("仅在已核实的模拟模式且账户可见时允许切换。", true);
            return;
        }
        if (RawDraft || _fields.Any(f => f.Dirty)) { _host.Notify("请先保存或撤销修改，再切换交易渠道。", true); return; }
        int edits = _editRevision;
        string track = crypto ? "crypto_spot" : "us_equity";
        string part = crypto ? "crypto_omni" : "us_equity";
        SetSaving(true);
        try
        {
            if (!await PrismDialog.ShowConfirmAsync("切换模拟交易渠道",
                $"{VenueName(was)}  →  {VenueName(id)}\n将同步切换引擎的交易渠道及默认{(crypto ? "加密" : "美股")}分区，并重置旧渠道的自定义接口地址。\n查看该平台行情可直接使用终端的行情源菜单。",
                PrismDialogTone.Warning, "确认切换", "取消")) return;
            bool Unchanged() => Current && !_host.PrivacyMasked && edits == _editRevision &&
                (crypto ? _selectedCryptoCard : _selectedUsCard) == id;
            if (!Unchanged()) return;
            var check = await _host.Api.GetAsync("/api/settings");
            if (!Unchanged()) return;
            var previous = check.Data.GetObj("config");
            if (!check.Ok || check.FromCache || previous.GetStr("venue") != was || !Paper(previous))
            {
                _host.Notify("当前渠道或执行模式已变化，未切换。请刷新后确认。", true);
                return;
            }
            var res = await _host.Api.PostAsync("/api/settings", new
            {
                config = new { venue = id }, expected = new { venue = was, execution_mode = "paper" },
            });
            if (!Current) return;
            var snapshot = res.Data.GetObj("settings");
            var saved = snapshot.GetObj("config");
            if (!res.Ok || !Confirmed(res.Data) || saved.GetStr("venue") != id || !Paper(saved) ||
                saved.GetStr("market_track") != track || saved.GetStr("workspace_partition") != part)
            {
                _host.Notify(WriteFailure(res.Data), true);
                return;
            }
            ApplySettingsPayload(snapshot);
            _host.Notify($"当前模拟交易渠道为 {VenueName(id)}");
        }
        finally { SetSaving(false); }
    }

    private static string WriteFailure(JsonElement result) => result.GetStr("code") switch
    {
        "CSRF_INVALID" => "会话验证已过期，请重新核对。没有自动重试。",
        "SETTINGS_CONFLICT" => "设置已在其他窗口变化，请刷新后重新核对。",
        "KILL_SWITCH_ACTIVE" => "急停生效中，设置未更改。",
        "LEFT_TRACK_FROZEN" => "当前处于策略冻结期，修改未生效。",
        "VAULT_SEALED" => "凭据金库已封存，请先解封再核对设置。",
        "INVALID_SETTINGS" => "引擎拒绝了这些参数，请核对输入。",
        _ => "未能核实修改结果，请刷新核对。没有自动重试。",
    };

    private void SetSaving(bool saving)
    {
        _saving = saving;
        _rightScroll.IsEnabled = !saving;
        UpdateSaveBar();
    }

    private async Task SaveAllAsync()
    {
        if (_saving || _applying || !_loadedOnce || !Current) return;
        string section = _currentKey;
        if (section == "about" && UpdateInputError() is { } error) { _host.Notify(error, true); return; }
        if (section == "developer" && RawDraft)
        {
            await ApplyRawConfigJsonAsync();
            return;
        }
        var dirty = _fields.Where(f => f.Section == section && f.Dirty).ToArray();
        if (dirty.Length == 0) return;
        // 普通参数与每一渠道的凭据分开确认，其他草稿留在原处。
        string Batch(Field f) => f.Type == Kind.Secret ? f.Key.Split('_')[0] : "";
        string batch = dirty.Any(f => f.Type != Kind.Secret) ? "" : Batch(dirty[0]);
        var group = dirty.Where(f => Batch(f) == batch).ToArray();
        if (group.Any(f => !OnSelectedCard(f)))
        {
            _host.Notify("请返回正在编辑的渠道，核对后再保存。", true);
            return;
        }
        var config = new Dictionary<string, object?>();
        var secrets = new Dictionary<string, string>();
        foreach (var field in group)
        {
            var spec = _lastSettingsSnapshot.GetObj("param_specs").GetObj(field.Key);
            if (!field.TryValue(_lastSettingsSnapshot.GetObj("param_specs"), out var v) ||
                field.SpecGroup.Length != 0 && (!AllowedParameter(field.Key, field.SpecGroup, spec) ||
                !ValidParameter(spec, JsonSerializer.SerializeToElement(v))))
            {
                field.Input.Focus();
                _host.Notify("输入无效，请按字段标注的类型和范围填写。", true);
                return;
            }
            if (field.Type == Kind.Secret)
            {
                string name = field.Key == "llm_secret"
                    ? GetLlmSecretKeyForProvider(UiFactory.GetComboTag(_llmProvCombo)) : field.Key;
                if (name.Length == 0) { _host.Notify("该模型渠道不接受凭据。", true); return; }
                secrets[name] = field.Raw;
            }
            else if (field.Group.Length == 0) config[field.Key] = v;
            else
            {
                if (!config.ContainsKey(field.Group)) config[field.Group] = new Dictionary<string, object?>();
                ((Dictionary<string, object?>)config[field.Group]!)[field.Key] = v;
            }
        }
        if (config.ContainsKey("venue_base_url") && Config.GetStr("venue") != _selectedCryptoCard)
        {
            _host.Notify("自定义地址只适用于当前交易渠道。", true);
            return;
        }
        if (config.TryGetValue("futures_leverage", out var lev) && lev is int value && value > 20)
        {
            if (!Paper(Config)) { _host.Notify("高杠杆沙盒仅供模拟模式使用。", true); return; }
            config["futures_allow_high_leverage_sandbox"] = true;
        }
        string notice = secrets.Count == 0 ? $"修改 {group.Length} 项参数\n" + string.Join("、", group.Select(SettingName).Take(8)) :
            $"仅更新{CredentialName(group[0])}的 {secrets.Count} 项凭据。";
        if (group.Length != dirty.Length) notice += "\n其他更改将保留为草稿，需单独确认。";
        await SaveScopedPatchAsync(config, notice, group, secrets);
    }

    private static bool Matches(JsonElement current, JsonElement expected)
    {
        if (expected.ValueKind == JsonValueKind.Object)
            return current.ValueKind == JsonValueKind.Object && expected.EnumerateObject().All(p =>
                current.TryProp(p.Name, out var value) && Matches(value, p.Value));
        return current.ValueKind == expected.ValueKind && JsonElement.DeepEquals(current, expected);
    }

    private static bool? SecretRecorded(JsonElement snapshot, string key)
    {
        static bool? Set(JsonElement item) => ExecutionAuthorization.Flag(item, "configured");
        var status = key switch
        {
            "alert_webhook_url" => snapshot.GetObj("webhook_status"),
            "kline_tradfi_api_key" => snapshot.GetObj("kline_sources").GetObj("tradfi_api_key"),
            "kline_crypto_api_key" => snapshot.GetObj("kline_sources").GetObj("crypto_api_key"),
            "github_update_token" => snapshot.GetObj("github_update_credentials").GetObj("token"),
            "cloud_executor_secret" => snapshot.GetObj("cloud_executor").GetObj("secret_status"),
            _ => snapshot.GetObj("prediction_credentials").GetObj(key),
        };
        if (Set(status) is bool configured) return configured;
        var venues = snapshot.GetObj("venue_presets");
        if (venues.ValueKind == JsonValueKind.Object)
            foreach (var v in venues.EnumerateObject())
                foreach (var f in v.Value.GetArr("secret_fields"))
                    if (f.GetStr("key") == key) return Set(f.GetObj("status"));
        var models = snapshot.GetObj("llm_presets");
        if (models.ValueKind == JsonValueKind.Object)
            foreach (var p in models.EnumerateObject())
                if (p.Value.GetStr("secret_name") == key) return Set(p.Value.GetObj("key_status"));
        return null;
    }

    private async Task SaveScopedPatchAsync(Dictionary<string, object?> config, string description,
        Field[]? written = null, Dictionary<string, string>? secrets = null, string? clear = null, bool replace = false)
    {
        if (_saving || !_loadedOnce || !Current) return;
        string section = _currentKey;
        string venue = Config.GetStr("venue");
        if (venue.Length == 0 || !Paper(Config) || _host.PrivacyMasked ||
            !Config.TryProp("updated_at", out var version) || version.ValueKind != JsonValueKind.String)
        {
            _host.Notify("节点设置仅可在已核实的模拟模式下保存，请核对账户、版本与隐私状态。", true);
            return;
        }
        if (_fields.Any(f => f.Dirty && f.Section != section && config.ContainsKey(f.Group.Length == 0 ? f.Key : f.Group)))
        {
            _host.Notify("其他分区正在编辑相同参数，请先保存或撤销。", true);
            return;
        }
        int edits = _editRevision;
        SetSaving(true);
        try
        {
            string notice = $"模拟模式  ·  {VenueName(venue)}  ·  {_categories.First(c => c.Key == _currentKey).Title}\n{description}";
            if (config.TryGetValue("futures_leverage", out var lev)) notice += $"\n合约杠杆 {lev} 倍，杠杆增加会放大亏损和强平风险。";
            if (config.ContainsKey("prediction_live_provider")) notice += "\n将变更预测市场交易平台。";
            if (config.TryGetValue("dry_run_orders", out var dry) && dry is false) notice += "\n将关闭订单演练。";
            if (section != "general" && !await PrismDialog.ShowConfirmAsync(clear == null ? "核对设置更改" : "清除凭据",
                notice, PrismDialogTone.Warning, clear == null ? "确认保存" : "确认清除", "取消")) return;
            bool Unchanged() => Current && edits == _editRevision && section == _currentKey && !_host.PrivacyMasked;
            if (!Unchanged()) return;
            var fresh = await _host.Api.GetAsync("/api/settings");
            if (!Unchanged()) return;
            var cfg = fresh.Data.GetObj("config");
            if (!fresh.Ok || fresh.FromCache || !Paper(cfg) || cfg.GetStr("venue") != venue ||
                !SameProperty(cfg, Config, "updated_at") || !SameProperty(cfg, Config, "strategy_mode") ||
                config.Keys.Append("llm_provider").Any(k => !SameProperty(cfg, Config, k)) ||
                _fields.Any(f => f.Dirty && f.Section != section && !SameProperty(cfg, Config, f.Group.Length == 0 ? f.Key : f.Group)))
            {
                _host.Notify("配置已变化或无法验证，未提交。请撤销后刷新。", true);
                return;
            }
            var payload = new Dictionary<string, object>
            {
                ["expected_settings"] = new { venue, execution_mode = "paper", updated_at = version.GetString() },
            };
            if (clear != null) payload["clear_secrets"] = new[] { clear };
            else if (secrets is { Count: > 0 }) payload["secrets"] = secrets;
            else
            {
                payload["config"] = config;
                if (replace) payload["replace_overrides"] = true;
            }
            var patch = JsonSerializer.SerializeToElement(config);
            bool Verified(JsonElement data)
            {
                var saved = data.GetObj("config");
                return saved.GetStr("venue") == venue && Paper(saved) && Matches(saved, patch) &&
                    (!replace || patch.EnumerateObject().All(p => JsonElement.DeepEquals(saved.GetObj(p.Name), p.Value))) &&
                    (clear == null || SecretRecorded(data, clear) == false) &&
                    (secrets == null || secrets.Keys.All(k => SecretRecorded(data, k) == true));
            }
            var result = await _host.Api.PostAsync("/api/settings", payload);
            if (!Unchanged()) return;
            var read = await _host.Api.GetAsync("/api/settings");
            if (!Unchanged()) return;
            var receipt = result.Data.GetObj("settings");
            if (!result.Ok || !Confirmed(result.Data) || !Verified(receipt) || !read.Ok || read.FromCache ||
                !Verified(read.Data) || !SameProperty(receipt.GetObj("config"), read.Data.GetObj("config"), "updated_at"))
            {
                _host.Notify(WriteFailure(result.Data), true);
                return;
            }
            ApplySettingsPayload(read.Data, written ?? []);
            if (section == "about")
            {
                ++_updateRevision;
                _updateStatusTxt.Text = UpdateDraft ? "已保存部分设置，请核对剩余更改。" : "更新设置已保存，请重新检查。";
            }
            _host.Notify(_fields.Any(f => f.Section == section && f.Dirty) ? "本次更改已核实，剩余项目请分别保存。" :
                clear != null ? "已核实凭据清除结果" : "已核对并保存更改");
        }
        finally { SetSaving(false); }
    }

    private static bool SameProperty(JsonElement a, JsonElement b, string key)
    {
        bool found = a.TryProp(key, out var old);
        if (found != b.TryProp(key, out var next)) return false;
        return !found || JsonElement.DeepEquals(old, next);
    }
    private static string FormatParameters(JsonElement cfg)
    {
        var filtered = cfg.EnumerateObject().Where(p => p.Name is "risk_overrides" or "strategy_overrides" or "alpha_x_overrides" or "hardware_overrides" or "network_overrides")
            .ToDictionary(p => p.Name, p => p.Value);
        return JsonSerializer.Serialize(filtered, new JsonSerializerOptions { WriteIndented = true });
    }

    private JsonElement _dispatcherSnapshot;
    private (string Key, ToggleSwitch Toggle)[] DispatcherFields() =>
        [("auto_enabled", _autoEvoChk), ("allow_factor_incubation", _autoIncubChk), ("auto_shadow_sync", _autoShadowChk),
         ("auto_approve_research", _autoReview)];

    private async Task SaveDispatcherConfigAsync(ToggleSwitch toggle)
    {
        if (_applying || _saving || !Current) return;
        var key = DispatcherFields().Single(x => x.Toggle == toggle).Key;
        bool target = toggle.IsChecked == true;
        _applying = true;
        toggle.IsChecked = _dispatcherSnapshot.GetBool(key);
        _applying = false;
        if (toggle.IsChecked == target || !toggle.IsEnabled || _host.PrivacyMasked) return;
        if (toggle == _autoReview && ExecutionAuthorization.Flag(_dispatcherSnapshot, key) == null)
        {
            await LoadDispatcherAsync();
            if (Current) _host.Notify(_reviewHint.Text ?? "请核实研究服务", true);
            return;
        }
        if (!Paper(Config)) { _host.Notify("请在模拟模式下调整研究调度。", true); return; }
        ++_dispatcherRead;
        SetSaving(true);
        try
        {
            string title = key switch { "auto_approve_research" => "研究提案自动审批（只记录审批结果，不下单）", "auto_enabled" => "自动研究", "allow_factor_incubation" => "因子孵化", _ => "影子盘同步" };
            if (!await PrismDialog.ShowConfirmAsync("调整研究调度", $"确认{(target ? "启用" : "关闭")}{title}？",
                PrismDialogTone.Warning, "确认", "取消") || !Current || _host.PrivacyMasked) return;
            var state = await _host.Api.GetAsync("/api/research/dispatcher/status");
            if (!Current || _host.PrivacyMasked) return;
            var cfg = state.Data.GetObj("config");
            if (!state.Ok || !SameProperty(cfg, _dispatcherSnapshot, key))
            {
                _host.Notify("调度状态已变化，请刷新后核对。", true);
                return;
            }
            if (toggle == _autoReview && target && (ExecutionAuthorization.Flag(cfg, "auto_propose_if_pass") == false ||
                state.Data.GetStr("config_revision").Length == 0 || ExecutionAuthorization.Flag(state.Data, "ok") == false))
            {
                _host.Notify("请核实研究调度状态，确保已启用过审提案生成。", true);
                return;
            }
            var patch = new Dictionary<string, object> { [key] = target };
            if (state.Data.GetStr("config_revision") is { Length: > 0 } version) patch["expected_revision"] = version;
            var res = await _host.Api.PostAsync("/api/research/dispatcher/config", patch);
            if (!Current) return;
            if (!res.Ok || !Confirmed(res.Data) || !res.Data.GetObj("config").TryProp(key, out var saved) ||
                saved.ValueKind != (target ? JsonValueKind.True : JsonValueKind.False))
            {
                _host.Notify("调度结果尚未核实，请刷新。", true);
                return;
            }
            _dispatcherSnapshot = res.Data.GetObj("config");
            _applying = true;
            try { toggle.IsChecked = target; }
            finally { _applying = false; }
            if (toggle == _autoReview) _reviewHint.Text = target ? "新研究须通过盲测、科学检验和审稿。规则只记录审批，不下单。历史提案仍需人工复核。" : "自动审批已关闭。新研究提案由人工审批。";
        }
        finally { SetSaving(false); }
    }
}
