using System.Text.Json;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Layout;
using Avalonia.Media;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Views;

public sealed partial class SettingsView
{
    private string _rawInitial = "";
    private bool RawDraft => _loadedOnce && _rawInitial != (_rawJsonBox.Text ?? "");
    private static readonly string[] OverrideGroups = ["strategy", "risk", "alpha_x", "hardware", "network"];

    private string SettingName(Field field)
    {
        string label = _lastSettingsSnapshot.GetObj("param_specs").GetObj(field.Key).GetStr("label");
        return label.Length > 0 ? label : field.Key switch
        {
            "venue_base_url" => "交易所网关", "ibkr_gateway_url" => "盈透网关", "ibkr_verify_ssl" => "网关证书校验",
            "dry_run_orders" => "订单演练", "futures_leverage" => "合约杠杆", "crypto_universe" => "加密观察池",
            _ => field.Key,
        };
    }

    // 搜索与切换分组只改变可见行，不重建用户正在编辑的控件。
    private void RenderDevParamGroup()
    {
        foreach (var (key, b) in _devParamGrpBtns)
            UiFactory.SetExclusiveClass(b, "primary", "ghost", key == _activeDevParamGroup);
        _devParamListSp.Children.Clear();
        var specs = _lastSettingsSnapshot.GetObj("param_specs");
        string query = _devParamSearchBox.Text?.Trim() ?? "";
        var created = new List<Field>();
        if (specs.ValueKind == JsonValueKind.Object)
        foreach (var item in specs.EnumerateObject())
        {
            var spec = item.Value;
            string key = item.Name, group = spec.GetStr("group");
            if (group != _activeDevParamGroup || !AllowedParameter(key, group, spec)) continue;
            string label = spec.GetStr("label");
            if (label.Length == 0) label = key;
            string description = spec.GetStr("desc", "description");
            string displayLabel = LocaleService.Tr(label);
            string hint = LocaleService.Tr(description);
            if (!$"{key} {displayLabel} {hint} {label} {description}".Contains(query, StringComparison.OrdinalIgnoreCase)) continue;

            var field = _fields.FirstOrDefault(f => f.Key == key && f.SpecGroup == group);
            if (field == null)
            {
                string type = spec.GetStr("type");
                Control input = type switch
                {
                    "bool" => UiFactory.MakeToggle("开启", "关闭", false),
                    "choice" => UiFactory.MakeCombo(spec.GetArr("choices").Select(x => (x.ToString(), x.ToString())), 148),
                    _ => UiFactory.MakeInput("", 148, mono: true),
                };
                var kind = type switch { "int" => Kind.Int, "float" => Kind.Decimal, _ => Kind.Value };
                field = new Field("developer", key, input, kind, group == "llm" ? "" : group + "_overrides", group);
                field.Load(_lastSettingsSnapshot);
                input.PropertyChanged += OnSettingChanged;
                created.Add(field);
            }
            string range = spec.TryProp("min", out var lo) && spec.TryProp("max", out var hi) ? $"    {lo} – {hi}" : "";
            var left = new StackPanel { Spacing = UiScale.Unit, VerticalAlignment = VerticalAlignment.Center };
            left.Children.Add(new TextBlock { Tag = "keep_locale", Text = displayLabel, FontSize = UiScale.Body, FontWeight = FontWeight.SemiBold, TextWrapping = TextWrapping.Wrap });
            left.Children.Add(new TextBlock { Text = key + range, FontSize = UiScale.Caption, Classes = { "caption", "mono" }, Tag = "keep_locale" });
            var row = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), ColumnSpacing = UiScale.Inset, Margin = new Thickness(0, 7) };
            if (field.Input.Parent is Panel previous) previous.Children.Remove(field.Input);
            Grid.SetColumn(field.Input, 1);
            row.Children.Add(left);
            row.Children.Add(field.Input);
            if (description.Length != 0) ToolTip.SetTip(row, hint);
            _devParamListSp.Children.Add(row);
        }
        if (created.Count > 0) _fields = [.. _fields, .. created];
        if (_devParamListSp.Children.Count == 0)
            _devParamListSp.Children.Add(new TextBlock { Text = _loadedOnce ? "本组没有匹配的参数" : "正在读取参数…", Classes = { "muted" } });
    }

    private static bool AllowedParameter(string key, string group, JsonElement spec) =>
        spec.GetStr("group") == group && spec.GetStr("type") is "int" or "float" or "bool" or "choice" &&
        (OverrideGroups.Contains(group) || group == "llm" && key is "llm_temperature" or "llm_max_tokens" or
            "llm_refresh_minutes" or "llm_max_age_minutes" or "llm_timeout_seconds");

    private static bool ValidParameter(JsonElement spec, JsonElement value)
    {
        switch (spec.GetStr("type"))
        {
            case "choice": return value.ValueKind == JsonValueKind.String &&
                spec.GetArr("choices").Any(choice => JsonElement.DeepEquals(choice, value));
            case "bool": return value.ValueKind is JsonValueKind.True or JsonValueKind.False;
            case "int":
            case "float":
                return value.ValueKind == JsonValueKind.Number && value.TryGetDouble(out var n) && double.IsFinite(n)
                    && (spec.GetStr("type") != "int" || value.TryGetInt32(out _))
                    && !(n < spec.GetDouble("min") || n > spec.GetDouble("max"));
            default: return false;
        }
    }

    private bool ReadParameterPatch(out JsonElement document, out Dictionary<string, object?> patch)
    {
        patch = [];
        try { document = JsonSerializer.Deserialize<JsonElement>(_rawJsonBox.Text ?? ""); }
        catch (JsonException) { document = default; }
        if (document.ValueKind != JsonValueKind.Object) return false;
        var seen = new HashSet<string>();
        var specs = _lastSettingsSnapshot.GetObj("param_specs");
        foreach (var group in document.EnumerateObject())
        {
            string? name = OverrideGroups.FirstOrDefault(g => group.Name == g + "_overrides");
            if (name == null || group.Value.ValueKind != JsonValueKind.Object || !seen.Add(group.Name)) return false;
            var values = new Dictionary<string, object?>();
            foreach (var pair in group.Value.EnumerateObject())
            {
                var spec = specs.GetObj(pair.Name);
                if (!seen.Add(group.Name + "." + pair.Name) || !AllowedParameter(pair.Name, name, spec) ||
                    !ValidParameter(spec, pair.Value)) return false;
                if (!Config.GetObj(group.Name).TryProp(pair.Name, out var old) || !JsonElement.DeepEquals(old, pair.Value))
                    values[pair.Name] = pair.Value;
            }
            if (values.Count > 0) patch[group.Name] = values;
        }
        return true;
    }

    private bool ReadEditor(out JsonElement document, out Dictionary<string, object?> patch)
    {
        if (ReadParameterPatch(out document, out patch)) return true;
        _host.Notify("仅接受已定义的参数组，请核对字段、类型、范围及重复项。", true);
        return false;
    }

    private async Task ApplyRawConfigJsonAsync()
    {
        if (_currentKey != "developer" || !ReadEditor(out _, out var patch)) return;
        if (_fields.Any(f => f.Section == "developer" && f.Dirty))
        {
            _host.Notify("有未保存的表单更改，请单独保存表单或撤销后再提交参数文本。", true);
            return;
        }
        if (patch.Count == 0)
        {
            _host.Notify("没有参数变化。删除文本不会清除已保存的值。");
            return;
        }
        var names = patch.Values.Cast<Dictionary<string, object?>>().SelectMany(g => g.Keys).ToArray();
        await SaveScopedPatchAsync(patch, $"变更 {names.Length} 项参数，未列出的内容保持原值。\n" + string.Join("、", names.Take(8)));
    }

    private async Task ResetParametersAsync(bool all)
    {
        if (_currentKey != "developer" || RawDraft || _fields.Any(f => f.Section == "developer" && f.Dirty))
        {
            _host.Notify("请先保存或撤销本页修改。", true);
            return;
        }
        if (!all && _activeDevParamGroup == "llm")
        {
            var specs = _lastSettingsSnapshot.GetObj("param_specs");
            if (specs.ValueKind != JsonValueKind.Object) return;
            var defaults = specs.EnumerateObject().Where(p => AllowedParameter(p.Name, "llm", p.Value) &&
                p.Value.TryProp("default", out var n) && ValidParameter(p.Value, n))
                .ToDictionary(p => p.Name, p => (object?)p.Value.GetProperty("default"));
            if (defaults.Count > 0) await SaveScopedPatchAsync(defaults, "恢复模型采样、输出、刷新与超时参数的默认值。");
            return;
        }
        string[] groups = all ? OverrideGroups : [_activeDevParamGroup];
        var clear = groups.Where(g => Config.GetObj(g + "_overrides").ValueKind == JsonValueKind.Object &&
            Config.GetObj(g + "_overrides").EnumerateObject().Any()).ToDictionary(g => g + "_overrides", _ => (object?)new { });
        if (clear.Count == 0) { _host.Notify("没有已保存的自定义参数。"); return; }
        await SaveScopedPatchAsync(clear, all ? "清除策略、风控、组合、硬件和网络五组自定义参数。自选与模型设置保留。" :
            $"恢复“{_devParamGrpBtns[_activeDevParamGroup].Content}”本组默认值。", replace: true);
    }
}
