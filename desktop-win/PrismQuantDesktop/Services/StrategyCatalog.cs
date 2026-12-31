using System.IO;
using System.Text;
using System.Text.Json;
using System.Text.RegularExpressions;
using PrismQuantDesktop.Dialogs;

namespace PrismQuantDesktop.Services;

internal sealed record StrategyEntry(string Id, string Name, string Desc, bool IsCustom, string File, string Revision)
{
    internal bool Readable => IsCustom && File.Length > 0;
    internal bool Editable => Readable && !string.IsNullOrWhiteSpace(Revision);
}

internal static class StrategyCatalog
{
    internal const int MaxBytes = 256 * 1024;

    internal static async Task<List<StrategyEntry>?> LoadAsync(WorkstationHost host)
    {
        var response = await host.Api.GetAsync("/api/strategies/custom");
        var data = response.Data;
        if (!response.Ok || !MarketChannel.Confirmed(data, "ok") || !data.TryProp("loaded", out var loaded) || loaded.ValueKind != JsonValueKind.Array) return null;
        var files = loaded.EnumerateArray().ToLookup(row => row.GetStr("id"));
        var rows = new List<StrategyEntry>();
        foreach (var row in data.GetArr("strategies"))
        {
            string id = row.GetStr("name", "id");
            if (string.IsNullOrWhiteSpace(id)) continue;
            bool custom = MarketChannel.Confirmed(row, "is_custom");
            var entry = custom && files[id].Count() == 1 ? files[id].First() : default;
            rows.Add(new(id, row.GetStrOr("label_cn", id), row.GetStr("summary"), custom,
                Path.GetFileName(entry.GetStr("file")), entry.TryProp("revision", out var rev) && rev.ValueKind == JsonValueKind.String ? rev.GetString()! : ""));
        }
        return rows.Count == 0 ? null : rows;
    }

    internal static async Task<string> SourceAsync(WorkstationHost host, string id)
    {
        if (host.PrivacyMasked) return "";
        var r = await host.Api.GetAsync($"/api/strategies/custom/source?id={Uri.EscapeDataString(id)}");
        return !host.PrivacyMasked && r.Ok && MarketChannel.Confirmed(r.Data, "ok") &&
            r.Data.GetObj("strategy").GetStr("id") == id ? r.Data.GetStr("code") : "";
    }

    internal static async Task<bool> DeleteAsync(WorkstationHost host, StrategyEntry entry, Func<bool> current)
    {
        if (!entry.Editable || host.PrivacyMasked || !current()) return false;
        bool confirmed = await PrismDialog.ShowConfirmAsync("删除自定义策略",
            $"{entry.Name}  ·  {entry.Id}\n{entry.File}\n\n将从当前节点删除这个文件。请确认已保留所需版本。",
            PrismDialogTone.Warning, "删除文件");
        if (!confirmed || host.PrivacyMasked || !current()) return false;
        var catalog = await LoadAsync(host);
        if (!current() || host.PrivacyMasked) return false;
        if (catalog?.Contains(entry) != true)
        {
            host.Notify("目录已变化或无法核对，已取消删除。", true);
            return true;
        }
        var r = await host.Api.PostAsync("/api/strategies/custom/delete", new
        {
            strategy_id = entry.Id, expected = new { file = entry.File, revision = entry.Revision },
        });
        if (!current() || host.PrivacyMasked) return true;
        bool matched = r.Ok && MarketChannel.Confirmed(r.Data, "ok") && r.Data.GetStr("deleted") == entry.Id &&
            r.Data.GetStr("file") == entry.File && await LoadAsync(host) is { } after && after.All(row => row.Id != entry.Id);
        if (current() && !host.PrivacyMasked)
            host.Notify(matched ? $"已删除 {entry.Name}" : "未核实删除结果，请检查策略目录。", !matched);
        return true;
    }

    internal static async Task<JsonElement?> UploadAsync(WorkstationHost host, string filename, string code, Func<bool> current)
    {
        if (!current() || host.PrivacyMasked) return null;
        if (!filename.EndsWith(".py", StringComparison.OrdinalIgnoreCase) || Path.GetFileName(filename) != filename ||
            string.IsNullOrWhiteSpace(code) || Encoding.UTF8.GetByteCount(code) > MaxBytes)
        {
            host.Notify("请选择内容完整的 .py 文件，源码不超过 256 KB。", true);
            return null;
        }
        if (!Uri.TryCreate(host.Api.BaseUrl, UriKind.Absolute, out var url) || !url.IsLoopback && url.Scheme != Uri.UriSchemeHttps)
        {
            host.Notify("传送源码需要本机连接或加密连接。", true);
            return null;
        }
        string stem = Regex.Replace(filename[..^3], @"[^a-zA-Z0-9_\-]+", "_").Trim('_', '-').ToLowerInvariant();
        if (stem.Length == 0) stem = "custom_strategy";
        if (char.IsAsciiDigit(stem[0])) stem = "s_" + stem;
        string target = stem[..Math.Min(48, stem.Length)] + ".py";
        bool confirmed = await PrismDialog.ShowConfirmAsync("导入自定义策略",
            $"{filename}  →  {target}\n{url.Authority}\n\n将向当前节点传送并试加载源码，同名文件会被覆盖。请确认代码来源可信且不含凭据。",
            PrismDialogTone.Warning, "导入并检查");
        if (!confirmed || !current() || host.PrivacyMasked) return null;
        var r = await host.Api.PostAsync("/api/strategies/custom/upload", new { filename, code });
        if (!current() || host.PrivacyMasked) return null;
        string id = r.Data.GetObj("strategy").GetStr("id");
        bool matched = r.Ok && MarketChannel.Confirmed(r.Data, "ok") && id.Length > 0 && r.Data.GetStr("file") == target &&
            await LoadAsync(host) is { } after && after.Any(row => row.Readable && row.Id == id && row.File == target);
        if (!current() || host.PrivacyMasked) return null;
        host.Notify(matched ? $"已在模拟策略目录核实 {id}" : "未核实导入结果，请检查策略目录与校验报告。", !matched);
        return r.Data.GetObj("audit_report");
    }
}
