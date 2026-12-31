using System.Globalization;
using System.IO;
using System.Security.Cryptography;
using System.Text.Json;
using System.Text.Json.Serialization;

namespace PrismQuantDesktop.Services;

/// <summary>只读本机研究包。文件一致性和算术检查不代表策略通过。</summary>
internal sealed record ResearchLab(int Version, string Group, string AsOfUtc, ResearchLab.Study[] Studies)
{
    internal sealed record Study(string Name, string Status, string Finding, string Limit, string Source, Scenario[] Cases);
    internal sealed record Scenario(string Name, string Period, string Note, string[] Columns, Metric[] Rows);

    internal sealed record Metric(string Label, string Unit, int Digits, decimal?[] Values, int[]? Sum = null)
    {
        internal decimal? Difference(int left, int right) => Values[right] - Values[left];

        internal decimal? Recalculate(Metric[] rows, int column)
        {
            decimal? total = 0;
            foreach (int term in Sum!)
                total += Math.Sign(term) * rows[Math.Abs(term) - 1].Values[column];
            return total;
        }
    }

    private sealed record Manifest(int Version, string Us, string Crypto, string Prediction);

    // 先查原始小数位，避免转换时把极小的非零值读成零。
    private sealed class ExactDecimal : JsonConverter<decimal>
    {
        public override decimal Read(ref Utf8JsonReader reader, Type type, JsonSerializerOptions options)
        {
            if (reader.TokenType != JsonTokenType.Number || !reader.TryGetDecimal(out var value))
                throw new InvalidDataException();
            var token = reader.ValueSpan;
            int e = token.IndexOfAny((byte)'e', (byte)'E');
            int exponent = 0;
            if (e >= 0)
            {
                Require(int.TryParse(token[(e + 1)..], NumberStyles.AllowLeadingSign, CultureInfo.InvariantCulture, out exponent));
                token = token[..e];
            }
            int point = token.IndexOf((byte)'.');
            int places = point < 0 ? 0 : token.Length - point - 1;
            Require((long)places - exponent <= 12 && value is >= -1e12m and <= 1e12m);
            return value;
        }

        public override void Write(Utf8JsonWriter writer, decimal value, JsonSerializerOptions options) =>
            throw new NotSupportedException();
    }

    private static readonly JsonSerializerOptions Options = new()
    {
        PropertyNamingPolicy = JsonNamingPolicy.SnakeCaseLower,
        AllowDuplicateProperties = false,
        RespectRequiredConstructorParameters = true,
        RespectNullableAnnotations = true,
        UnmappedMemberHandling = JsonUnmappedMemberHandling.Disallow,
        MaxDepth = 12,
        Converters = { new ExactDecimal() },
    };

    internal static ResearchLab Load(string group)
    {
        string folder = Path.Combine(DesktopPaths.DataRoot, "research-lab");
        if (File.GetAttributes(folder).HasFlag(FileAttributes.ReparsePoint)) throw new InvalidDataException();
        var index = JsonSerializer.Deserialize<Manifest>(Read(Path.Combine(folder, "manifest.json"), 1024), Options);
        if (index is not { Version: 1 }) throw new InvalidDataException();
        string hash = group switch
        {
            "us" => index.Us,
            "crypto" => index.Crypto,
            "prediction" => index.Prediction,
            _ => throw new InvalidDataException(),
        };
        byte[] bytes = Read(Path.Combine(folder, group + ".json"), 256 * 1024);
        if (!Convert.ToHexString(SHA256.HashData(bytes)).Equals(hash, StringComparison.OrdinalIgnoreCase))
            throw new InvalidDataException();
        var data = JsonSerializer.Deserialize<ResearchLab>(bytes, Options);
        if (data is not { Version: 1 } || data.Group != group ||
            !DateTimeOffset.TryParseExact(data.AsOfUtc, "yyyy-MM-dd'T'HH:mm:ss'Z'", CultureInfo.InvariantCulture,
                DateTimeStyles.AssumeUniversal, out var time) || time > DateTimeOffset.UtcNow)
            throw new InvalidDataException();
        Validate(data);
        return data;
    }

    private static byte[] Read(string file, int limit)
    {
        if (File.GetAttributes(file).HasFlag(FileAttributes.ReparsePoint)) throw new InvalidDataException();
        using var stream = File.OpenRead(file);
        if (stream.Length < 1 || stream.Length > limit) throw new InvalidDataException();
        var bytes = new byte[checked((int)stream.Length)];
        stream.ReadExactly(bytes);
        return bytes;
    }

    private static void Require(bool valid)
    {
        if (!valid) throw new InvalidDataException();
    }

    private static bool Text(string? value, int max) => !string.IsNullOrWhiteSpace(value) &&
        value.Length <= max && value.Trim() == value && !value.Any(c => char.IsControl(c) ||
            char.GetUnicodeCategory(c) is UnicodeCategory.Format or UnicodeCategory.LineSeparator or UnicodeCategory.ParagraphSeparator);

    private static void Validate(ResearchLab data)
    {
        Require(data.Studies is { Length: >= 1 and <= 6 });
        var studies = new HashSet<string>();
        bool verified = false;
        foreach (var study in data.Studies)
        {
            if (study is null) throw new InvalidDataException();
            Require(studies.Add(study.Name) && Text(study.Name, 22) && Text(study.Finding, 90) &&
                Text(study.Limit, 125) && Text(study.Source, 110) &&
                study.Status is "observing" or "rejected" or "insufficient" or "isolated" or "reference");
            Require(study.Cases is { Length: >= 1 and <= 32 });
            var cases = new HashSet<string>();
            foreach (var scenario in study.Cases)
            {
                if (scenario is null) throw new InvalidDataException();
                Require(cases.Add(scenario.Name) && Text(scenario.Name, 32) &&
                    Text(scenario.Period, 58) && Text(scenario.Note, 148));
                var columns = scenario.Columns;
                Require(columns is { Length: >= 2 and <= 10 } && columns.All(x => Text(x, 18)) &&
                    columns.Distinct().Count() == columns.Length);
                Require(scenario.Rows is { Length: >= 1 and <= 24 });
                var labels = new HashSet<string>();
                foreach (var row in scenario.Rows)
                {
                    if (row is null) throw new InvalidDataException();
                    Require(labels.Add(row.Label) && Text(row.Label, 20) && Text(row.Unit, 8) &&
                        row.Digits is >= 0 and <= 8 && row.Values is not null && row.Values.Length == columns.Length);
                }
                foreach (var row in scenario.Rows)
                {
                    if (row.Sum is null) continue;
                    CheckSum(row, scenario.Rows);
                    verified = true;
                }
            }
        }
        Require(verified);
    }

    private static void CheckSum(Metric row, Metric[] rows)
    {
        var indices = new HashSet<int>();
        Require(row.Sum!.Length >= 2 && row.Values.Any(x => x.HasValue));
        foreach (int term in row.Sum)
        {
            Require(term != 0 && term >= -rows.Length && term <= rows.Length);
            var part = rows[Math.Abs(term) - 1];
            Require(indices.Add(Math.Abs(term)) && part.Sum is null && part.Unit == row.Unit);
        }
        decimal tolerance = 0.5m;
        for (int i = 0; i < row.Digits; ++i) tolerance /= 10;
        for (int i = 0; i < row.Values.Length; ++i)
        {
            var expected = row.Recalculate(rows, i);
            var actual = row.Values[i];
            Require(expected.HasValue && actual.HasValue
                ? Math.Abs(expected.Value - actual.Value) <= tolerance
                : expected == actual);
        }
    }
}
