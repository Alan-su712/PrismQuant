using System.Text.Encodings.Web;
using System.Text.Json;
using System.Text.Unicode;

namespace PrismQuantDesktop.Services;

/// <summary>列表、详情、搜索、复制和文件导出只使用同一份脱敏副本。</summary>
internal static class JournalDisplay
{
    internal static readonly JsonSerializerOptions Formatted = new()
    {
        WriteIndented = true,
        Encoder = JavaScriptEncoder.Create(UnicodeRanges.All),
    };

    private static readonly string[] PrivateNames =
    [
        "password", "passwd", "masterpw", "passphrase", "secret", "apikey", "accesskey", "privatekey",
        "authorization", "bearer", "cookie", "token", "sessionid", "credential", "securityanswer",
        "recoverykey", "accountnumber", "accountid", "hashvalue", "totp", "mfa", "csrf", "pqkey",
        "密码", "密钥", "口令", "令牌", "验证码", "动态码",
    ];

    private static bool Sensitive(string value)
    {
        string key = value.ToLowerInvariant().Replace("_", "").Replace("-", "").Replace(" ", "");
        return PrivateNames.Any(key.Contains);
    }

    public static string SafeText(string text) => Sensitive(text) || text.Contains("://") && text.Contains('@')
        ? "[已脱敏]" : text;

    public static JsonElement Clean(JsonElement item) => JsonSerializer.SerializeToElement(Filter(item), Formatted);

    private static object? Filter(JsonElement item)
    {
        switch (item.ValueKind)
        {
            case JsonValueKind.Object:
                var fields = new Dictionary<string, object?>();
                foreach (var property in item.EnumerateObject())
                {
                    bool counter = property.Name.EndsWith("_tokens", StringComparison.OrdinalIgnoreCase) &&
                        property.Value.ValueKind == JsonValueKind.Number;
                    fields[property.Name] = !counter && Sensitive(property.Name) ? "[已脱敏]" : Filter(property.Value);
                }
                return fields;
            case JsonValueKind.Array: return item.EnumerateArray().Select(Filter).ToArray();
            case JsonValueKind.String: return SafeText(item.GetString() ?? "");
            default: return item;
        }
    }
}
