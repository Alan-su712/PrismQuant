using System.Collections.Concurrent;
using System.IO;
using System.Runtime.CompilerServices;
using System.Text.Json;
using System.Text.RegularExpressions;
using Avalonia;
using Avalonia.Controls;
using Avalonia.VisualTree;
using SkiaSharp;

namespace PrismQuantDesktop.Services;

public sealed record LanguageOption(string Code, string NativeLabel, string ShortTag);

/// <summary>
/// 全局无损 8 国语言引擎 v3（对齐 README 声明：zh-CN / zh-TW / en-US / ja-JP / ko-KR / de-DE / fr-FR / es-ES）：
/// - 外置按需懒加载 Assets\Locales\{lang}.json（zero-DLL 膨胀；zh-CN 零 IO 零额外内存）
/// - 支持 Avalonia 控件树 + 全量 Skia 自绘控件实时热切换（自动持久化至 desktop_locale.json）
/// - 通过 OriginalText + LastAppliedText 双表缓存彻底修复 CJK 互切（如 zh-CN ⇄ zh-TW ⇄ ja-JP）原值污染问题
/// - 日/韩/繁中 Skia 字体智能回退（Yu Gothic UI / Malgun Gothic / Microsoft JhengHei UI），零豆腐块方框
/// </summary>
public static class LocaleService
{
    private const string ConfigFileName = "desktop_locale.json";

    public static readonly LanguageOption[] SupportedLanguages =
    [
        new("zh-CN", "简体中文", "简"),
        new("zh-TW", "繁體中文", "繁"),
        new("en-US", "English", "EN"),
        new("ja-JP", "日本語", "JA"),
        new("ko-KR", "한국어", "KO"),
        new("de-DE", "Deutsch", "DE"),
        new("fr-FR", "Français", "FR"),
        new("es-ES", "Español", "ES"),
    ];

    private static readonly HashSet<string> NativeLangLabels = new(
        SupportedLanguages.Select(x => x.NativeLabel).Concat(SupportedLanguages.Select(x => x.Code)),
        StringComparer.OrdinalIgnoreCase);

    private static string _language = "zh-CN";
    [ThreadStatic] private static string? _previewLanguage;
    public static string CurrentLanguage { get => _previewLanguage ?? _language; private set => _language = value; }

    // 只在同步生成引导页时覆盖本线程的翻译，不触发主窗口语言事件。
    internal static void RenderPreview(string language, Action render)
    {
        var previous = _previewLanguage;
        try { _previewLanguage = language; render(); }
        finally { _previewLanguage = previous; }
    }
    public static bool IsDefaultChinese => string.Equals(CurrentLanguage, "zh-CN", StringComparison.OrdinalIgnoreCase);
    public static bool IsTraditionalChinese => string.Equals(CurrentLanguage, "zh-TW", StringComparison.OrdinalIgnoreCase);
    public static bool IsEnglish => CurrentLanguage.StartsWith("en", StringComparison.OrdinalIgnoreCase);
    public static bool IsJapanese => CurrentLanguage.StartsWith("ja", StringComparison.OrdinalIgnoreCase);
    public static bool IsKorean => CurrentLanguage.StartsWith("ko", StringComparison.OrdinalIgnoreCase);

    public static event Action<bool>? LocaleChanged;
    public static event Action<string>? LanguageChanged;

    private sealed class ExternalPack
    {
        public required Dictionary<string, string> Exact { get; init; }
        public required List<(string Src, string Dst)> Phrases { get; init; }
        public required List<(string Src, string Dst)> EnBridge { get; init; }
        public Dictionary<char, char>? CharMap { get; init; }
    }

    private static readonly ConcurrentDictionary<string, ExternalPack?> LoadedPacks = new(StringComparer.OrdinalIgnoreCase);
    private static readonly ConcurrentDictionary<string, SKTypeface?> FallbackFaces = new(StringComparer.OrdinalIgnoreCase);

    private static readonly ConditionalWeakTable<object, string> OriginalText = new();
    private static readonly ConditionalWeakTable<object, string> LastAppliedText = new();
    private static readonly ConditionalWeakTable<TextBox, string> OriginalWatermark = new();
    private static readonly ConditionalWeakTable<TextBox, string> LastAppliedWatermark = new();
    private static readonly ConditionalWeakTable<ToggleSwitch, string> OriginalToggleOn = new();
    private static readonly ConditionalWeakTable<ToggleSwitch, string> OriginalToggleOff = new();
    private static readonly ConditionalWeakTable<AvaloniaObject, string> OriginalToolTip = new();
    private static readonly ConditionalWeakTable<AvaloniaObject, string> LastAppliedToolTip = new();

    private static readonly Regex RxNumPts = new(@"(\d+)\s*点", RegexOptions.Compiled);
    private static readonly Regex RxNumBars = new(@"(\d+(?:\.\d+)?)\s*根", RegexOptions.Compiled);
    private static readonly Regex RxNumItems = new(@"(\d+)\s*项", RegexOptions.Compiled);
    private static readonly Regex RxNumPos = new(@"(\d+)\s*笔", RegexOptions.Compiled);
    private static readonly Regex RxNumStocks = new(@"(\d+)\s*股", RegexOptions.Compiled);
    private static readonly Regex RxNumEntries = new(@"(\d+)\s*条", RegexOptions.Compiled);
    private static readonly Regex RxNumCycles = new(@"(\d+)\s*周期", RegexOptions.Compiled);
    private static readonly Regex RxNumTasks = new(@"(\d+)\s*任务", RegexOptions.Compiled);
    private static readonly Regex RxNumHoldings = new(@"(\d+)\s*持仓", RegexOptions.Compiled);
    private static readonly Regex RxNumMarkets = new(@"(\d+)\s*场", RegexOptions.Compiled);
    private static readonly Regex RxNumSymbols = new(@"(\d+)\s*标的", RegexOptions.Compiled);
    private static readonly Regex RxNumDays = new(@"(\d+(?:\.\d+)?)\s*天", RegexOptions.Compiled);
    private static readonly Regex RxNumGen = new(@"第\s*(\d+)\s*代", RegexOptions.Compiled);
    private static readonly Regex RxWfFold = new(@"WF\s*第\s*(\d+)\s*折", RegexOptions.Compiled);
    private static readonly Regex RxFold = new(@"^折\s*(\d+)$", RegexOptions.Compiled);
    private static readonly Regex RxUpDown = new(@"涨\s*(\d+)\s*/\s*跌\s*(\d+)", RegexOptions.Compiled);
    private static readonly Regex RxFwdHorizon = new(@"前瞻\s*(\d+)\s*期", RegexOptions.Compiled);
    private static readonly Regex RxCryptoTradfiPos = new(@"\((\d+)加密/(\d+)传统\)", RegexOptions.Compiled);
    private static readonly Regex RxAnnualFund = new(@"%/年\)", RegexOptions.Compiled);
    private static readonly Regex RxPingMs = new(@"^心跳\s+(\d+(?:\.\d+)?)\s*ms$", RegexOptions.Compiled);
    private static readonly Regex RxGainLossCount = new(@"盈利\s*(\d+)\s*·\s*亏损\s*(\d+)", RegexOptions.Compiled);
    private static readonly Regex RxDisplayCount = new(@"当前显示\s*(\d+)\s*/\s*(\d+)\s*笔", RegexOptions.Compiled);

    private static Dictionary<string, string>? _mergedExactDict;
    private static Dictionary<string, string>? _reverseExactDict;
    private static readonly ConcurrentDictionary<string, string> SegmentCache = new(StringComparer.Ordinal);
    private static readonly ConcurrentDictionary<string, (HashSet<string> Values, Dictionary<string, string> Reverse)> LocaleIndex = new(StringComparer.OrdinalIgnoreCase);
    private static int _runtimeHooksInstalled;
    [ThreadStatic] private static bool _liveApplyGuard;
    [ThreadStatic] private static string? _lastTrSrc;
    [ThreadStatic] private static string? _lastTrDst;
    [ThreadStatic] private static string? _lastTrLang;

    public static string NormalizeLanguageCode(string? raw)
    {
        if (string.IsNullOrWhiteSpace(raw)) return "zh-CN";
        string s = raw.Trim().Replace('_', '-').ToLowerInvariant();
        if (s is "zh-tw" or "zh-hk" or "zh-mo" or "zh-hant" or "tw" or "hant") return "zh-TW";
        if (s.StartsWith("en")) return "en-US";
        if (s.StartsWith("ja")) return "ja-JP";
        if (s.StartsWith("ko")) return "ko-KR";
        if (s.StartsWith("de")) return "de-DE";
        if (s.StartsWith("fr")) return "fr-FR";
        if (s.StartsWith("es")) return "es-ES";
        return "zh-CN";
    }

    public static string GetLanguageNativeLabel(string? code)
    {
        string norm = NormalizeLanguageCode(code);
        return SupportedLanguages.FirstOrDefault(x => string.Equals(x.Code, norm, StringComparison.OrdinalIgnoreCase))?.NativeLabel ?? "简体中文";
    }

    public static SKTypeface ResolveSkiaTypeface(bool bold, SKTypeface fallback)
    {
        string[] candidates = CurrentLanguage switch
        {
            "ja-JP" => ["Yu Gothic UI", "Meiryo UI", "Meiryo"],
            "ko-KR" => ["Malgun Gothic", "NanumGothic"],
            "zh-TW" => ["Microsoft JhengHei UI", "Microsoft JhengHei"],
            _ => [],
        };
        if (candidates.Length == 0) return fallback;

        string key = $"{CurrentLanguage}|{(bold ? "B" : "R")}";
        var face = FallbackFaces.GetOrAdd(key, _ =>
        {
            var wt = bold ? SKFontStyleWeight.SemiBold : SKFontStyleWeight.Normal;
            foreach (var name in candidates)
            {
                try
                {
                    var tf = SKTypeface.FromFamilyName(name, wt, SKFontStyleWidth.Normal, SKFontStyleSlant.Upright);
                    if (tf != null && tf.FamilyName.Contains(name.Split(' ')[0], StringComparison.OrdinalIgnoreCase))
                        return tf;
                }
                catch { }
            }
            return null;
        });
        return face ?? fallback;
    }

    private static string ResolveLocalesDir()
    {
        string baseDir = Path.Combine(AppContext.BaseDirectory, "Assets", "Locales");
        if (Directory.Exists(baseDir)) return baseDir;
        string dev = Path.GetFullPath(Path.Combine(AppContext.BaseDirectory, "..", "..", "..", "Assets", "Locales"));
        return dev;
    }

    private static ExternalPack? GetPack(string lang)
    {
        if (string.Equals(lang, "zh-CN", StringComparison.OrdinalIgnoreCase)) return null;
        return LoadedPacks.GetOrAdd(lang, static code =>
        {
            try
            {
                string file = Path.Combine(ResolveLocalesDir(), $"{code}.json");
                if (!File.Exists(file)) return null;
                using var doc = JsonDocument.Parse(File.ReadAllText(file));
                var root = doc.RootElement;

                var exact = new Dictionary<string, string>(StringComparer.Ordinal);
                if (root.TryGetProperty("exact", out var exEl) && exEl.ValueKind == JsonValueKind.Object)
                {
                    foreach (var p in exEl.EnumerateObject())
                    {
                        string? v = p.Value.GetString();
                        if (!string.IsNullOrEmpty(v)) exact[p.Name] = v;
                    }
                }

                var phrases = new List<(string Src, string Dst)>();
                if (root.TryGetProperty("phrases", out var phEl) && phEl.ValueKind == JsonValueKind.Array)
                {
                    foreach (var item in phEl.EnumerateArray())
                    {
                        if (item.ValueKind == JsonValueKind.Array && item.GetArrayLength() >= 2)
                        {
                            string? a = item[0].GetString();
                            string? b = item[1].GetString();
                            if (!string.IsNullOrEmpty(a) && !string.IsNullOrEmpty(b))
                                phrases.Add((a, b));
                        }
                    }
                }

                var enBridge = new List<(string Src, string Dst)>();
                if (root.TryGetProperty("en_bridge", out var ebEl) && ebEl.ValueKind == JsonValueKind.Array)
                {
                    foreach (var item in ebEl.EnumerateArray())
                    {
                        if (item.ValueKind == JsonValueKind.Array && item.GetArrayLength() >= 2)
                        {
                            string? a = item[0].GetString();
                            string? b = item[1].GetString();
                            if (!string.IsNullOrEmpty(a) && !string.IsNullOrEmpty(b))
                                enBridge.Add((a, b));
                        }
                    }
                }

                Dictionary<char, char>? charMap = null;
                if (root.TryGetProperty("char_map", out var cmEl) && cmEl.ValueKind == JsonValueKind.Object)
                {
                    charMap = new Dictionary<char, char>();
                    foreach (var p in cmEl.EnumerateObject())
                    {
                        string? v = p.Value.GetString();
                        if (p.Name.Length == 1 && v is { Length: 1 })
                            charMap[p.Name[0]] = v[0];
                    }
                }

                return new ExternalPack { Exact = exact, Phrases = phrases, EnBridge = enBridge, CharMap = charMap };
            }
            catch
            {
                return null;
            }
        });
    }

    private static Dictionary<string, string> GetMergedExactDict()
    {
        if (_mergedExactDict == null)
        {
            var dict = new Dictionary<string, string>(ExactDict, StringComparer.Ordinal);
            foreach (var kv in LocaleDictionary.ExtraExact)
                dict[kv.Key] = kv.Value;
            var enPack = GetPack("en-US");
            if (enPack != null)
            {
                foreach (var kv in enPack.Exact)
                    dict[kv.Key] = kv.Value;
            }
            _mergedExactDict = dict;
        }
        return _mergedExactDict;
    }

    private static bool LooksLikeTickerSymbol(string s)
    {
        if (string.IsNullOrEmpty(s) || s.Length > 14) return false;
        bool hasLetter = false;
        foreach (char ch in s)
        {
            if (ch is >= 'A' and <= 'Z') { hasLetter = true; continue; }
            if (ch is >= '0' and <= '9' or '.' or '-' or '/') continue;
            return false;
        }
        return hasLetter;
    }

    private static string RestoreToChinese(string cur)
    {
        if (string.IsNullOrWhiteSpace(cur) || ContainsCjk(cur)) return cur;
        string trimmed = cur.Trim();
        if (LooksLikeTickerSymbol(trimmed)) return cur;
        if (trimmed is "1m" or "5m" or "15m" or "30m" or "1h" or "4h" or "1d" or "1w") return cur;
        if (_reverseExactDict == null)
        {
            var rev = new Dictionary<string, string>(StringComparer.Ordinal);
            foreach (var kv in GetMergedExactDict())
            {
                if (!string.IsNullOrWhiteSpace(kv.Value)
                    && !LooksLikeTickerSymbol(kv.Value.Trim())
                    && !rev.ContainsKey(kv.Value))
                    rev[kv.Value] = kv.Key;
            }
            _reverseExactDict = rev;
        }
        return _reverseExactDict.TryGetValue(trimmed, out var zh) ? zh : cur;
    }

    /// <summary>向后兼容二元文案 helper（非简体中文时返回 en，若 en 对应外语词典命中则进一步本地化）。</summary>
    public static string T(string zh, string en)
    {
        if (IsDefaultChinese) return zh;
        if (IsEnglish)
        {
            _lastTrSrc = zh; _lastTrDst = en; _lastTrLang = CurrentLanguage;
            return en;
        }
        string mapped = TranslateString(zh);
        string result = (!string.Equals(mapped, zh, StringComparison.Ordinal) || IsTraditionalChinese) ? mapped : en;
        _lastTrSrc = zh; _lastTrDst = result; _lastTrLang = CurrentLanguage;
        return result;
    }

    /// <summary>供所有 Skia 自绘控件与动态文本实时调用的高速翻译入口（简体中文模式零开销直返）。</summary>
    public static string Tr(string? text)
    {
        if (string.IsNullOrEmpty(text) || IsDefaultChinese) return text ?? "";
        string result = TranslateString(text);
        _lastTrSrc = text; _lastTrDst = result; _lastTrLang = CurrentLanguage;
        return result;
    }

    /// <summary>专门翻译接口返回与 .NET 本地化系统异常。</summary>
    public static string TranslateError(string? text)
    {
        if (string.IsNullOrWhiteSpace(text) || IsDefaultChinese) return text ?? "";
        return TranslateString(text);
    }

    public static void LoadPrefs()
    {
        InstallRuntimeHooks();
        try
        {
            string? raw = DesktopPaths.TryReadConfigText(ConfigFileName);
            if (!string.IsNullOrWhiteSpace(raw))
            {
                using var doc = JsonDocument.Parse(raw);
                if (doc.RootElement.TryGetProperty("language", out var lp))
                {
                    CurrentLanguage = NormalizeLanguageCode(lp.GetString());
                }
            }
        }
        catch { }
    }

    public static void SetLanguage(string? lang, bool persist = true)
    {
        string norm = NormalizeLanguageCode(lang);
        bool changed = !string.Equals(CurrentLanguage, norm, StringComparison.OrdinalIgnoreCase);
        CurrentLanguage = norm;
        if (persist)
            DesktopPaths.WriteJsonAtomic(ConfigFileName, new { language = CurrentLanguage }, indented: false);
        if (changed)
        {
            LanguageChanged?.Invoke(CurrentLanguage);
            LocaleChanged?.Invoke(!IsDefaultChinese);
        }
    }

    public static void ApplyToTree(Visual? root)
    {
        if (root == null) return;
        bool prev = _liveApplyGuard;
        _liveApplyGuard = true;
        try
        {
            Visit(root, new HashSet<Visual>(ReferenceEqualityComparer.Instance), 0);
        }
        finally
        {
            _liveApplyGuard = prev;
        }
    }

    /// <summary>注册动态文本实时翻译钩子：业务代码刷新数据后写入的新文案也会立即按当前语言翻译，而非等下一个小版本。</summary>
    public static void InstallRuntimeHooks()
    {
        if (Interlocked.Exchange(ref _runtimeHooksInstalled, 1) == 1) return;
        try
        {
            TextBlock.TextProperty.Changed.AddClassHandler<TextBlock>((tb, _) =>
            {
                if (string.Equals(tb.Tag?.ToString(), "keep_locale", StringComparison.Ordinal)) return;
                HandleLiveText(tb, tb.Text, OriginalText, LastAppliedText, v => tb.Text = v);
            });
            ContentControl.ContentProperty.Changed.AddClassHandler<ContentControl>((cc, _) =>
            {
                if (cc is Control c && string.Equals(c.Tag?.ToString(), "keep_locale", StringComparison.Ordinal)) return;
                if (cc.Content is string s)
                    HandleLiveText(cc, s, OriginalText, LastAppliedText, v => cc.Content = v);
            });
            TextBox.WatermarkProperty.Changed.AddClassHandler<TextBox>((box, _) =>
            {
                if (box.Watermark is string s)
                    HandleLiveText(box, s, OriginalWatermark, LastAppliedWatermark, v => box.Watermark = v);
            });
            Window.TitleProperty.Changed.AddClassHandler<Window>((win, _) =>
            {
                HandleLiveText(win, win.Title, OriginalText, LastAppliedText, v => win.Title = v);
            });
        }
        catch { }
    }

    private static void HandleLiveText<T>(T control, string? current, ConditionalWeakTable<T, string> origTable,
        ConditionalWeakTable<T, string> lastTable, Action<string> assign) where T : class
    {
        if (_liveApplyGuard || IsDefaultChinese || string.IsNullOrWhiteSpace(current)) return;
        string trimmed = current.Trim();
        if (NativeLangLabels.Contains(trimmed)) return;
        if (lastTable.TryGetValue(control, out var last) && string.Equals(last, current, StringComparison.Ordinal)) return;

        string next = current;
        string? source = null;
        if (_lastTrDst != null && string.Equals(_lastTrDst, current, StringComparison.Ordinal)
            && string.Equals(_lastTrLang, CurrentLanguage, StringComparison.Ordinal) && _lastTrSrc != null)
        {
            source = _lastTrSrc;
            _lastTrSrc = null; _lastTrDst = null; _lastTrLang = null;
        }
        else if (origTable.TryGetValue(control, out var previous) && TranslateString(previous) == current)
            source = previous;
        else if (TryRecoverSource(current, out var knownSource))
        {
            source = knownSource;
        }
        else if (ContainsCjk(current))
        {
            // 若控件已有源文案且本次写入正是它的目标语言译文（部分动态拼接场景），保留旧源避免语言互切污染。
            if (origTable.TryGetValue(control, out var oldOrig) && string.Equals(TranslateString(oldOrig), current, StringComparison.Ordinal))
            {
                source = oldOrig;
            }
            else if (IsLikelyLocalizedCjk(current))
            {
                if (origTable.TryGetValue(control, out var keep))
                    source = keep;
            }
            else
            {
                source = current;
                next = TranslateString(current);
            }
        }
        else
        {
            origTable.Remove(control);
        }

        if (source != null)
        {
            origTable.Remove(control);
            origTable.Add(control, source);
        }
        lastTable.Remove(control);
        lastTable.Add(control, next);
        if (!string.Equals(next, current, StringComparison.Ordinal))
        {
            _liveApplyGuard = true;
            try { assign(next); }
            catch { }
            finally { _liveApplyGuard = false; }
        }
    }

    private static bool IsLikelyLocalizedCjk(string text)
    {
        string lang = CurrentLanguage;
        if (lang == "ja-JP")
        {
            foreach (char ch in text)
                if (ch >= 0x3040 && ch <= 0x30FF) return true;
        }
        if (lang == "ko-KR")
        {
            foreach (char ch in text)
                if (ch >= 0xAC00 && ch <= 0xD7A3) return true;
        }
        var idx = GetLocaleIndex(lang);
        return idx.Values.Contains(text.Trim());
    }

    private static (HashSet<string> Values, Dictionary<string, string> Reverse) BuildLocaleIndex(string lang)
    {
        var values = new HashSet<string>(StringComparer.Ordinal);
        var reverse = new Dictionary<string, string>(StringComparer.Ordinal);
        void Add(string src, string dst)
        {
            if (string.IsNullOrWhiteSpace(dst)) return;
            values.Add(dst);
            string t = dst.Trim();
            if (t.Length > 0 && !reverse.ContainsKey(t)) reverse[t] = src;
        }
        if (lang == "en-US")
        {
            foreach (var kv in GetMergedExactDict()) Add(kv.Key, kv.Value);
            return (values, reverse);
        }
        var pack = GetPack(lang);
        if (pack != null)
        {
            foreach (var kv in pack.Exact) Add(kv.Key, kv.Value);
            foreach (var (s, d) in pack.EnBridge) Add(s, d);
            foreach (var (s, d) in pack.Phrases) Add(s, d);
        }
        return (values, reverse);
    }

    private static (HashSet<string> Values, Dictionary<string, string> Reverse) GetLocaleIndex(string lang) =>
        LocaleIndex.GetOrAdd(lang, BuildLocaleIndex);

    private static bool TryRecoverSource(string current, out string source)
    {
        source = current;
        string trimmed = current.Trim();
        if (NativeLangLabels.Contains(trimmed)) return false;
        var idx = GetLocaleIndex(CurrentLanguage);
        if (idx.Reverse.TryGetValue(trimmed, out var src))
        {
            source = src;
            return true;
        }
        return false;
    }

    private static string ResolveTargetText(object keyObj, string currentVal, ConditionalWeakTable<object, string> origTable, ConditionalWeakTable<object, string> lastTable)
    {
        bool hasOrig = origTable.TryGetValue(keyObj, out var orig);
        bool hasLast = lastTable.TryGetValue(keyObj, out var lastApplied);
        bool changedByApp = !hasLast || !string.Equals(currentVal, lastApplied, StringComparison.Ordinal);

        if (changedByApp && !string.IsNullOrWhiteSpace(currentVal))
        {
            string trimmed = currentVal.Trim();
            if (NativeLangLabels.Contains(trimmed))
            {
                // 语言自名条目永远不翻译
            }
            else if (IsDefaultChinese)
            {
                if (ContainsCjk(currentVal))
                {
                    orig = currentVal;
                    origTable.Remove(keyObj);
                    origTable.Add(keyObj, orig);
                    hasOrig = true;
                }
            }
            else if (TryRecoverSource(currentVal, out var knownSrc))
            {
                orig = knownSrc;
                origTable.Remove(keyObj);
                origTable.Add(keyObj, orig);
                hasOrig = true;
            }
            else if (ContainsCjk(currentVal))
            {
                if (hasOrig && orig != null && string.Equals(TranslateString(orig), currentVal, StringComparison.Ordinal))
                {
                    // 本次写入就是旧源的目标语言译文，保持旧源。
                }
                else if (IsLikelyLocalizedCjk(currentVal) && hasOrig)
                {
                    // 已是目标语言动态译文，保留旧源。
                }
                else
                {
                    orig = currentVal;
                    origTable.Remove(keyObj);
                    origTable.Add(keyObj, orig);
                    hasOrig = true;
                }
            }
            else
            {
                origTable.Remove(keyObj);
                hasOrig = false;
            }
        }

        string next = currentVal;
        if (hasOrig && orig != null)
        {
            next = IsDefaultChinese ? orig : TranslateString(orig);
        }
        else if (IsDefaultChinese && !string.IsNullOrWhiteSpace(currentVal))
        {
            string back = RestoreToChinese(currentVal);
            if (!string.Equals(currentVal, back, StringComparison.Ordinal))
            {
                origTable.Remove(keyObj);
                origTable.Add(keyObj, back);
                next = back;
            }
        }

        lastTable.Remove(keyObj);
        lastTable.Add(keyObj, next);
        return next;
    }

    private static string EnglishLanguageName(LanguageOption language) => language.Code switch
    {
        "zh-CN" => "Simplified Chinese",
        "zh-TW" => "Traditional Chinese",
        _ => System.Globalization.CultureInfo.GetCultureInfo(language.Code).Parent.EnglishName
    };

    private static void Visit(Visual node, HashSet<Visual> visited, int depth)
    {
        // 防循环引用与超深递归保护（杜绝 StackOverflowException）
        if (depth > 64 || !visited.Add(node)) return;
        // 语言菜单由设置页按界面语言重建，避免反向翻译。
        if (node is Control tagCtrl && string.Equals(tagCtrl.Tag?.ToString(), "keep_locale", StringComparison.Ordinal))
            return;

        // 富文本由行内元素承载。给空的 Text 赋值会清掉整段行内内容。
        if (node is TextBlock { Text: { } cur } tb && (tb.Inlines is not { Count: > 0 } || OriginalText.TryGetValue(tb, out _)))
        {
            if (!NativeLangLabels.Contains(cur.Trim()))
            {
                string next = ResolveTargetText(tb, cur, OriginalText, LastAppliedText);
                if (!string.Equals(tb.Text, next, StringComparison.Ordinal))
                    tb.Text = next;
            }
        }
        else if (node is Button btn && btn.Content is string s)
        {
            if (!NativeLangLabels.Contains(s.Trim()))
            {
                string next = ResolveTargetText(btn, s, OriginalText, LastAppliedText);
                if (!string.Equals(s, next, StringComparison.Ordinal))
                    btn.Content = next;
            }
        }
        else if (node is ComboBoxItem cbi && cbi.Content is string cs)
        {
            string? ctag = cbi.Tag?.ToString();
            if (ctag != null && SupportedLanguages.Any(l => string.Equals(l.Code, ctag, StringComparison.OrdinalIgnoreCase)))
                return;
            if (!NativeLangLabels.Contains(cs.Trim()))
            {
                string next = ResolveTargetText(cbi, cs, OriginalText, LastAppliedText);
                if (!string.Equals(cs, next, StringComparison.Ordinal))
                    cbi.Content = next;
            }
        }
        else if (node is ToggleSwitch ts)
        {
            if (ts.OnContent is string onS)
            {
                if (!OriginalToggleOn.TryGetValue(ts, out var origOn) && !string.IsNullOrWhiteSpace(onS) && ContainsCjk(onS))
                {
                    origOn = onS;
                    OriginalToggleOn.Add(ts, origOn);
                }
                if (origOn != null)
                {
                    string next = IsDefaultChinese ? origOn : TranslateString(origOn);
                    if (!string.Equals(onS, next, StringComparison.Ordinal)) ts.OnContent = next;
                }
            }
            if (ts.OffContent is string offS)
            {
                if (!OriginalToggleOff.TryGetValue(ts, out var origOff) && !string.IsNullOrWhiteSpace(offS) && ContainsCjk(offS))
                {
                    origOff = offS;
                    OriginalToggleOff.Add(ts, origOff);
                }
                if (origOff != null)
                {
                    string next = IsDefaultChinese ? origOff : TranslateString(origOff);
                    if (!string.Equals(offS, next, StringComparison.Ordinal)) ts.OffContent = next;
                }
            }
        }
        else if (node is CheckBox chk && chk.Content is string chks)
        {
            string next = ResolveTargetText(chk, chks, OriginalText, LastAppliedText);
            if (!string.Equals(chks, next, StringComparison.Ordinal))
                chk.Content = next;
        }
        else if (node is TextBox tbox)
        {
            string wm = tbox.Watermark ?? "";
            if (!string.IsNullOrWhiteSpace(wm))
            {
                bool hasOrig = OriginalWatermark.TryGetValue(tbox, out var origWm);
                bool hasLast = LastAppliedWatermark.TryGetValue(tbox, out var lastWm);
                if ((!hasLast || !string.Equals(wm, lastWm, StringComparison.Ordinal)) && ContainsCjk(wm) && (IsDefaultChinese || !hasOrig))
                {
                    origWm = wm;
                    OriginalWatermark.Remove(tbox);
                    OriginalWatermark.Add(tbox, origWm);
                    hasOrig = true;
                }
                if (hasOrig && origWm != null)
                {
                    string next = IsDefaultChinese ? origWm : TranslateString(origWm);
                    if (!string.Equals(tbox.Watermark, next, StringComparison.Ordinal))
                        tbox.Watermark = next;
                    LastAppliedWatermark.Remove(tbox);
                    LastAppliedWatermark.Add(tbox, next);
                }
            }
        }

        // 折叠或尚未套用模板时，按钮中的标题还没有进入可视树。
        if (node is Button { Content: Visual title }) Visit(title, visited, depth + 1);

        if (node is Expander exp)
        {
            if (exp.Header is Visual hv) Visit(hv, visited, depth + 1);
            else if (exp.Header is string hs && !string.IsNullOrWhiteSpace(hs))
            {
                string next = ResolveTargetText(exp, hs, OriginalText, LastAppliedText);
                if (!string.Equals(hs, next, StringComparison.Ordinal)) exp.Header = next;
            }
            if (exp.Content is Visual cv) Visit(cv, visited, depth + 1);
        }

        if (node is ComboBox cb)
        {
            foreach (var it in cb.Items)
            {
                if (it is Visual iv) Visit(iv, visited, depth + 1);
            }
        }
        if (node is ListBox lb)
        {
            foreach (var it in lb.Items)
            {
                if (it is Visual iv) Visit(iv, visited, depth + 1);
            }
        }

        if (node is Control tipCtrl && ToolTip.GetTip(tipCtrl) is string tipStr && !string.IsNullOrWhiteSpace(tipStr))
        {
            bool hasOrig = OriginalToolTip.TryGetValue(tipCtrl, out var origTip);
            bool hasLast = LastAppliedToolTip.TryGetValue(tipCtrl, out var lastTip);
            if ((!hasLast || !string.Equals(tipStr, lastTip, StringComparison.Ordinal)) && ContainsCjk(tipStr) && (IsDefaultChinese || !hasOrig))
            {
                origTip = tipStr;
                OriginalToolTip.Remove(tipCtrl);
                OriginalToolTip.Add(tipCtrl, origTip);
                hasOrig = true;
            }
            string nextTip = hasOrig && origTip != null
                ? (IsDefaultChinese ? origTip : TranslateString(origTip))
                : (IsDefaultChinese ? RestoreToChinese(tipStr) : tipStr);
            if (!string.Equals(tipStr, nextTip, StringComparison.Ordinal))
                ToolTip.SetTip(tipCtrl, nextTip);
            LastAppliedToolTip.Remove(tipCtrl);
            LastAppliedToolTip.Add(tipCtrl, nextTip);
        }

        if (node is Control ctrl && ctrl.GetType().Namespace == "PrismQuantDesktop.Controls")
            ctrl.InvalidateVisual();

        foreach (var child in node.GetVisualChildren())
            Visit(child, visited, depth + 1);
    }

    private static bool ContainsCjk(string s)
    {
        foreach (char ch in s)
        {
            if (ch >= 0x4E00 && ch <= 0x9FFF) return true;
        }
        return false;
    }

    private static readonly (string Template, Regex Pattern)[] CountLabels =
        new[] { "© {0} PRISM Studio 版权所有", "本页 {0} 项未保存", "不含心跳  ·  共 {0} 条", "假设通过数 / 总数  ·  共 {0} 次试验", "样本外 {0} 期", "样本库  {0} 行", "样本库  {0} 组", "每 {0} 根", "{0} 倍", "{0} 期", "{0} 基点", "第 {0} 轮", "{0} 个标的", "有效试验 {0} 次", "还需 {0} 期达到最低样本要求。请在有新行情时推进一期。" }
        .Select(label => (label, new Regex("^" + Regex.Escape(label).Replace(@"\{0}", @"([0-9,.-]+)") + "$"))).ToArray();

    public static string TranslateString(string zh)
    {
        if (string.IsNullOrEmpty(zh) || IsDefaultChinese) return zh;
        string trimmed = zh.Trim();
        if (NativeLangLabels.Contains(trimmed))
            return IsEnglish && SupportedLanguages.FirstOrDefault(l => l.NativeLabel == trimmed) is { } language
                ? EnglishLanguageName(language) : zh;

        string lang = CurrentLanguage;
        var pack = GetPack(lang);

        // 精确词条命中优先（zh-TW 直接返回繁体原词条）
        if (pack != null && pack.Exact.TryGetValue(trimmed, out var exactTarget)) return exactTarget;

        if (pack != null && trimmed.Any(char.IsDigit))
        {
            foreach (var (template, pattern) in CountLabels)
                if (pattern.Match(trimmed) is { Success: true } found && pack.Exact.TryGetValue(template, out var localized))
                    return localized.Replace("{0}", found.Groups[1].Value);
        }

        var mergedEn = GetMergedExactDict();
        if (lang != "zh-TW" && mergedEn.TryGetValue(trimmed, out var exactEn))
        {
            if (lang == "en-US") return exactEn;
            if (pack != null && pack.EnBridge.Count > 0)
            {
                foreach (var (srcEn, dstLoc) in pack.EnBridge)
                {
                    if (string.Equals(exactEn, srcEn, StringComparison.OrdinalIgnoreCase))
                        return dstLoc;
                }
            }
            return exactEn;
        }

        if (lang != "zh-TW" && RxPingMs.IsMatch(trimmed))
        {
            string tpl = lang switch
            {
                "ja-JP" => "応答 $1ms",
                "ko-KR" => "핑 $1ms",
                _ => "Ping $1ms",
            };
            return RxPingMs.Replace(trimmed, tpl);
        }

        // 动态数量/单位模板（英文/目标语言/繁体分别按本地语序输出）
        string s = zh;
        if (ContainsCjk(s))
        {
            s = RxDisplayCount.Replace(s, lang switch
            {
                "zh-TW" => "顯示 $1 / $2 筆",
                "ja-JP" => "表示 $1 / $2 件",
                "ko-KR" => "표시 $1 / $2건",
                "de-DE" => "$1 / $2 Pos.",
                "fr-FR" => "$1 / $2 pos.",
                "es-ES" => "$1 / $2 pos.",
                _ => "Showing $1 / $2",
            });
            s = RxGainLossCount.Replace(s, lang switch
            {
                "zh-TW" => "獲利 $1 · 虧損 $2",
                "ja-JP" => "益 $1 · 損 $2",
                "ko-KR" => "수익 $1 · 손실 $2",
                "de-DE" => "Gew. $1 · Verl. $2",
                "fr-FR" => "Gag. $1 · Per. $2",
                "es-ES" => "Gan. $1 · Pér. $2",
                _ => "Win $1 · Loss $2",
            });
            s = RxUpDown.Replace(s, lang switch
            {
                "zh-TW" => "漲 $1 / 跌 $2",
                "ja-JP" => "上 $1 / 下 $2",
                "ko-KR" => "상승 $1 / 하락 $2",
                _ => "Up $1 / Dn $2",
            });
            if (lang == "en-US")
            {
                s = Regex.Replace(s, @"^(\d+) / (\d+) 笔\s+·\s+盈 (\d+)\s+·\s+亏 (\d+)$", "$1 / $2 positions · $3 up · $4 down");
                s = Regex.Replace(s, @"^日内往返 (\d+) 次\s+·\s+未受限$", "Day trades $1 · Unrestricted");
                s = Regex.Replace(s, @"^日内往返 (\d+) 次\s+·\s+交易受限$", "Day trades $1 · Restricted");
                s = Regex.Replace(s, @"^快照提醒 (\d+) 条$", "Snapshot alerts $1");
                s = Regex.Replace(s, @"^已同步 (\d+) / (\d+) 个渠道\s+·\s+(\d+) 笔持仓$", "$1 / $2 venues synced · $3 positions");
                s = Regex.Replace(s, @"^已同步 (\d+) / (\d+) 个渠道\s+·\s+未合计$", "$1 / $2 venues synced · No total");
                s = Regex.Replace(s, @"^(\d+) 个账户$", "$1 accounts");
                s = Regex.Replace(s, @"^市值 (.+?)\s+·\s+浮盈亏 (.+)$", "Value $1 · Open P&L $2");
                s = Regex.Replace(s, @"^期权定价 (\d+) 项\s+正净优势 (\d+) 项$", "Options $1 · Positive edge $2");
                s = Regex.Replace(s, @"^剩余 ([\d.]+) 天 ([\d.]+) 小时", "$1d $2h left").Replace(" · 到期 ", " · Expires ");
                s = Regex.Replace(s, @"(\d+) 个标的", "$1 symbols");
                s = Regex.Replace(s, @"(\d+) 分钟", "$1 min");
                s = Regex.Replace(s, @"(\d+) 秒", "$1 s");
                s = Regex.Replace(s, @"前瞻 (\d+) 期", "Fwd $1");
                s = Regex.Replace(s, @"(\d+) 毫秒", "$1 ms");
                s = Regex.Replace(s, @"(\d+) 期", "$1 periods");
                s = Regex.Replace(s, @"(\d+) 只", "$1 symbols");
                s = Regex.Replace(s, @"涨 (\d+)\s+平 (\d+)\s+跌 (\d+)", "Up $1 · Flat $2 · Down $3");
            }
            s = RxNumGen.Replace(s, "Gen $1");
            s = RxWfFold.Replace(s, "WF Fold $1");
            s = RxFold.Replace(s, "Fold $1");
            s = RxFwdHorizon.Replace(s, "Fwd $1");
            s = RxCryptoTradfiPos.Replace(s, "($1 Crypto/$2 TradFi)");
            s = RxAnnualFund.Replace(s, "%/yr)");
            s = RxNumDays.Replace(s, lang == "zh-TW" ? "$1天" : "$1d");
            s = RxNumPts.Replace(s, lang == "zh-TW" ? "$1點" : "$1 pts");
            s = RxNumBars.Replace(s, lang == "ja-JP" ? "$1 本" : (lang == "zh-TW" ? "$1 根" : "$1 bars"));
            s = RxNumItems.Replace(s, lang == "ja-JP" ? "$1 件" : (lang == "ko-KR" ? "$1개" : (lang == "zh-TW" ? "$1 項" : "$1 items")));
            s = RxNumPos.Replace(s, lang == "ja-JP" ? "$1 件" : (lang == "ko-KR" ? "$1건" : (lang == "zh-TW" ? "$1 筆" : "$1 pos")));
            s = RxNumStocks.Replace(s, lang == "ja-JP" ? "$1 株" : (lang == "ko-KR" ? "$1주" : (lang == "zh-TW" ? "$1 股" : "$1 shs")));
            s = RxNumEntries.Replace(s, lang == "ja-JP" ? "$1 件" : (lang == "zh-TW" ? "$1 條" : "$1 entries"));
            s = RxNumCycles.Replace(s, "$1 cycles");
            s = RxNumTasks.Replace(s, "$1 tasks");
            s = RxNumHoldings.Replace(s, "$1 pos");
            s = RxNumMarkets.Replace(s, "$1 mkts");
            s = RxNumSymbols.Replace(s, "$1 syms");
        }

        if (ContainsCjk(s))
        {
            var translated = TranslateSegmentsCached(s, lang);
            if (lang == "en-US" && ContainsCjk(translated) && (trimmed.Contains("。") || trimmed.Contains("，") || trimmed.Contains(" · "))) return zh;
            s = translated;
        }

        if (lang == "zh-TW" && pack != null)
        {
            if (ContainsCjk(s) && pack.CharMap != null)
            {
                var chars = s.ToCharArray();
                for (int i = 0; i < chars.Length; i++)
                    if (pack.CharMap.TryGetValue(chars[i], out var rep)) chars[i] = rep;
                s = new string(chars);
            }
        }
        return s;
    }

    private static string TranslateSegmentsCached(string text, string lang)
    {
        string cacheKey = lang + "|" + text;
        if (SegmentCache.TryGetValue(cacheKey, out var cached)) return cached;
        string result = TranslateSegments(text, lang);
        if (SegmentCache.Count > 8192) SegmentCache.Clear();
        SegmentCache[cacheKey] = result;
        return result;
    }

    /// <summary>按完整词典做最长匹配分段翻译，兼容拼接数字/代码的动态中文串；目标语言缺失词条时回退英文，绝不回吐中文残片。</summary>
    private static string TranslateSegments(string text, string lang)
    {
        var (target, fallback, lengths) = GetSegmentDic(lang);
        if (target == null && fallback == null) return text;
        var sb = new System.Text.StringBuilder(text.Length + 16);
        int i = 0;
        while (i < text.Length)
        {
            string? targetVal = null;
            int targetLen = 0;
            string? fallbackVal = null;
            int fallbackLen = 0;
            foreach (int len in lengths)
            {
                if (len > text.Length - i) continue;
                string sub = text.Substring(i, len);
                if (targetLen == 0 && target != null && target.TryGetValue(sub, out var tv))
                {
                    targetVal = tv; targetLen = len;
                }
                if (fallbackLen == 0 && fallback != null && fallback.TryGetValue(sub, out var fv))
                {
                    fallbackVal = fv; fallbackLen = len;
                }
                if (targetLen > 0 && fallbackLen > 0) break;
                if (targetLen >= len && len == lengths[^1]) break;
            }
            string? bestVal;
            int bestLen;
            if (targetLen > 0 && (targetLen + 1 >= fallbackLen || fallbackLen == 0))
            {
                bestVal = targetVal; bestLen = targetLen;
            }
            else if (fallbackLen > 0)
            {
                bestVal = fallbackVal; bestLen = fallbackLen;
            }
            else
            {
                bestVal = null; bestLen = 0;
            }
            if (bestLen > 0 && bestVal != null)
            {
                if (lang == "en-US" && sb.Length > 0 && char.IsLetterOrDigit(sb[^1]) && !string.IsNullOrEmpty(bestVal) && char.IsLetterOrDigit(bestVal[0]))
                    sb.Append(' ');
                sb.Append(bestVal);
                i += bestLen;
            }
            else
            {
                sb.Append(text[i]);
                i++;
            }
        }
        return sb.ToString();
    }

    private static (Dictionary<string, string>? Target, Dictionary<string, string>? Fallback, int[] Lengths) GetSegmentDic(string lang)
    {
        if (SegmentRuleData.TryGetValue(lang, out var set)) return (set.Target, set.Fallback, set.Lengths);
        return BuildAndCacheSegmentDic(lang);
    }

    private sealed record SegmentRuleSet(Dictionary<string, string>? Target, Dictionary<string, string>? Fallback, int[] Lengths);
    private static readonly ConcurrentDictionary<string, SegmentRuleSet> SegmentRuleData = new(StringComparer.OrdinalIgnoreCase);

    private static (Dictionary<string, string>? Target, Dictionary<string, string>? Fallback, int[] Lengths) BuildAndCacheSegmentDic(string lang)
    {
        var target = new Dictionary<string, string>(StringComparer.Ordinal);
        var fallback = new Dictionary<string, string>(StringComparer.Ordinal);
        var en = GetMergedExactDict();
        if (lang == "en-US")
        {
            foreach (var kv in en)
                if (kv.Key.Length >= 2 && kv.Key.Length <= 80) target[kv.Key] = kv.Value;
            foreach (var (src, dst) in LocaleDictionary.ExtraPhrases)
                if (src.Length >= 2 && src.Length <= 80) target.TryAdd(src, dst);
            foreach (var (src, dst) in PhraseReplacements)
                if (src.Length >= 2 && src.Length <= 80) target.TryAdd(src, dst);
        }
        else
        {
            var pack = GetPack(lang);
            if (pack != null)
            {
                foreach (var kv in pack.Exact)
                    if (kv.Key.Length >= 2 && kv.Key.Length <= 80) target[kv.Key] = kv.Value;
                foreach (var (src, dst) in pack.Phrases)
                    if (src.Length >= 2 && src.Length <= 80) target[src] = dst;
            }
            if (lang != "zh-TW")
            {
                foreach (var kv in en)
                    if (kv.Key.Length >= 2 && kv.Key.Length <= 80 && !target.ContainsKey(kv.Key)) fallback[kv.Key] = kv.Value;
                foreach (var (src, dst) in LocaleDictionary.ExtraPhrases)
                    if (src.Length >= 2 && src.Length <= 80 && !target.ContainsKey(src) && !fallback.ContainsKey(src)) fallback[src] = dst;
                foreach (var (src, dst) in PhraseReplacements)
                    if (src.Length >= 2 && src.Length <= 80 && !target.ContainsKey(src) && !fallback.ContainsKey(src)) fallback[src] = dst;
            }
        }
        var lens = target.Keys.Concat(fallback.Keys).Select(k => k.Length).Distinct().OrderByDescending(x => x).ToArray();
        var set = new SegmentRuleSet(target, fallback, lens);
        SegmentRuleData[lang] = set;
        return (target, fallback, lens);
    }

    private static readonly Dictionary<string, string> ExactDict = new(StringComparer.Ordinal)
    {
        ["向右滑到底确认急停，途中松开取消。键盘按右方向键四次，再按回车。"] = "Slide to the end to stop. Release early to cancel. Keyboard: Right four times, then Enter.",
        ["向右滑动确认急停"] = "Slide to stop",
        ["切换到币安模拟"] = "Use Binance paper trading",
        ["切换到 Polymarket 模拟"] = "Use Polymarket paper trading",
        ["自动切换"] = "Auto switch",
        ["传统资产永续行情"] = "Traditional asset perpetuals",
        ["币安现货下查看传统资产永续时，自动读取币安永续行情。仅看盘，不切换交易账户。"] = "Use Binance perpetual quotes for traditional assets on Binance Spot. Your trading account stays unchanged.",
        ["仅限价单"] = "Limit only",
        ["币安永续 · 自动"] = "Binance Perps · Auto",
        // 主导航 & 顶栏 & 底栏
        ["总览"] = "Overview",
        ["市场"] = "Markets",
        ["图表"] = "Charts",
        ["合约"] = "Perps",
        ["研究"] = "Research",
        ["预测"] = "Predict",
        ["风控"] = "Risk",
        ["日志"] = "Logs",
        ["设置"] = "Settings",
        ["紧急停止"] = "E-Stop",
        ["锁屏"] = "Lock",
        ["盯盘条"] = "Ticker",
        ["搜索代码 / 页面 / 设置"] = "Search symbol / page / settings",
        ["工作台总览"] = "Workstation Overview",
        ["市场分析"] = "Market Analysis",
        ["图表与下单"] = "Chart & Trade",
        ["加密永续合约"] = "Crypto Perpetuals",
        ["量化研究台"] = "Quant Research OS",
        ["预测市场"] = "Prediction Markets",
        ["预测市场设置"] = "Prediction Venue Settings",
        ["风控与金库"] = "Risk & Vault",
        ["复盘与日志"] = "Journal & Logs",
        ["系统设置"] = "System Settings",

        // 市场切换与通用按钮
        ["美股"] = "US Equities",
        ["加密"] = "Crypto",
        ["加密货币"] = "Crypto",
        ["美股市场"] = "US Market",
        ["加密市场"] = "Crypto Market",
        ["启动"] = "Start",
        ["暂停"] = "Pause",
        ["运行一轮"] = "Run Once",
        ["市场分析 →"] = "Markets →",
        ["图表交易 →"] = "Trade →",
        ["完整市场分析 →"] = "Full Markets →",
        ["组合风险归因 →"] = "Risk Attribution →",
        ["刷新"] = "Refresh",
        ["重置"] = "Reset",
        ["刷新行情"] = "Refresh Quotes",
        ["按涨跌幅排序"] = "Sort by %Chg",
        ["同步数据仓库"] = "Sync Warehouse",
        ["重新计算"] = "Recompute",
        ["评估因子"] = "Evaluate",
        ["运行两阶段回测"] = "Run Backtest",
        ["AI 深度诊断"] = "AI Diagnosis",
        ["部署至影子盘"] = "Deploy Shadow",
        ["触发一轮 AI 调度"] = "Run AI Pipeline",
        ["模型诊断"] = "Diagnostics",
        ["推演一步"] = "Step Shadow",
        ["一致性审计"] = "Parity Audit",
        ["导出候选包"] = "Export Candidate",
        ["更新冠军"] = "Update Champ",
        ["7×24 自动巡航"] = "24/7 Cruise",
        ["巡航已开"] = "Cruise ON",
        ["刷新日志"] = "Refresh Logs",
        ["导出 JSON"] = "Export JSON",
        ["显示心跳"] = "Show Heartbeat",

        // 市场分析页与 12 美股 / 12 加密板块
        ["纳斯达克 100"] = "NASDAQ 100",
        ["标普 500"] = "S&P 500",
        ["道琼斯工业"] = "Dow Jones",
        ["黄金 ETF"] = "Gold ETF",
        ["20年+美债"] = "20Y+ Treasury",
        ["比特币 BTC"] = "Bitcoin BTC",
        ["纳指"] = "NDX",
        ["标普"] = "SPX",
        ["道指"] = "DJI",
        ["科技"] = "Tech",
        ["信息技术"] = "Information Tech",
        ["半导体"] = "Semiconductors",
        ["金融"] = "Financials",
        ["医疗"] = "Healthcare",
        ["医疗保健"] = "Healthcare",
        ["消费"] = "Consumer Disc.",
        ["可选消费"] = "Consumer Disc.",
        ["必选消费"] = "Consumer Staples",
        ["通信"] = "Comm. Services",
        ["通信服务"] = "Comm. Services",
        ["工业"] = "Industrials",
        ["能源"] = "Energy",
        ["公用"] = "Utilities",
        ["公用事业"] = "Utilities",
        ["材料"] = "Materials",
        ["原材料"] = "Materials",
        ["地产"] = "Real Estate",
        ["房地产"] = "Real Estate",
        ["比特币"] = "Bitcoin",
        ["以太坊"] = "Ethereum",
        ["主流公链"] = "Layer 1",
        ["二层网络"] = "Layer 2",
        ["去中心化金融"] = "DeFi",
        ["模因板块"] = "Meme Coins",
        ["AI 算力"] = "AI & Compute",
        ["平台币"] = "Exchange Tokens",
        ["预言机"] = "Oracles",
        ["美股 12 大行业板块热力图 · 点击板块直达 K 线"] = "US 12 Sector Heatmap · Click to open Chart",
        ["加密 12 大主流永续热力图 · 点击直达 K 线"] = "Crypto 12 Perps Heatmap · Click to open Chart",
        ["核心指数 / 龙头走势（日线）"] = "Core Indices / Leaders (Daily)",
        ["核心指数走势（日线）"] = "Core Index Trend (Daily)",
        ["核心加密走势（日线）"] = "Core Crypto Trend (Daily)",
        ["表现排行 · 双击看 K 线"] = "Performance Ranking · Dbl-Click Chart",
        ["行业表现排行"] = "Sector Performance",
        ["涨跌贡献瀑布"] = "Move Contribution Waterfall",
        ["板块涨跌贡献瀑布"] = "Sector Move Waterfall",
        ["涨跌幅 (%)"] = "Change (%)",
        ["质量 + 动量 20 强"] = "Quality + Mom Top 20",
        ["美股基本面 + 动量 20 强 (H19)"] = "US Fundamental + Momentum Top 20 (H19)",
        ["Alpha-X 加密永续多空信号榜"] = "Alpha-X Perps Signal Ranking",
        ["加密市场风向标"] = "Crypto Bellwether",
        ["利率风向"] = "Rates Proxy",
        ["避险资产"] = "Safe Haven",

        // 表格列头通用词典（SkiaMarketGrid）
        ["排名"] = "Rank",
        ["代码"] = "Symbol",
        ["标的"] = "Symbol",
        ["合约"] = "Contract",
        ["合约标的"] = "Contract",
        ["合约 / 体制"] = "Contract / Regime",
        ["资产类别"] = "Asset Class",
        ["板块 / 资产"] = "Sector / Asset",
        ["账户"] = "Account",
        ["数量"] = "Qty",
        ["成本"] = "Cost",
        ["现价"] = "Last",
        ["最新价"] = "Last",
        ["标记价"] = "Mark",
        ["标记价 / 基差"] = "Mark / Basis",
        ["入场 / 标记价"] = "Entry / Mark",
        ["开仓价"] = "Entry",
        ["强平价"] = "Liq. Price",
        ["止损 / 止盈"] = "SL / TP",
        ["盈亏 / 占比"] = "PnL / Wt",
        ["未实现盈亏"] = "Unrealized PnL",
        ["浮盈亏 (MFE/MAE)"] = "PnL (MFE/MAE)",
        ["名义 / 保证金"] = "Notional / Margin",
        ["涨跌幅"] = "Change %",
        ["质量"] = "Quality",
        ["动量"] = "Momentum",
        ["权重"] = "Weight",
        ["综合分"] = "Score",
        ["综合得分"] = "Score",
        ["评分"] = "Score",
        ["基本面 / 动量"] = "Fundamental / Mom",
        ["方向"] = "Side",
        ["方向与杠杆"] = "Side & Lev",
        ["杠杆"] = "Lev",
        ["信号"] = "Signal",
        ["信号 / 倍数"] = "Signal / Lev",
        ["资金费率"] = "Funding",
        ["8h / 年化费率"] = "8h / Ann. Fund",
        ["持仓量象限"] = "OI Quadrant",
        ["微观结构依据"] = "Microstructure Basis",
        ["方向评分"] = "Dir Score",
        ["价格"] = "Price",
        ["时间"] = "Time",
        ["类别"] = "Category",
        ["级别"] = "Level",
        ["事件类型"] = "Event",
        ["摘要"] = "Summary",
        ["范围"] = "Scope",
        ["离线复现"] = "Offline Repro",
        ["验证命令"] = "Verify Command",
        ["边界说明"] = "Boundary",

        // 总览卡片
        ["美股多因子精选 · H19"] = "US Multi-Factor · H19",
        ["Alpha-X 加密永续"] = "Alpha-X Crypto Perps",
        ["Polymarket Route A 预测"] = "Polymarket Route A",
        ["AI 进化与自动巡航"] = "AI Evolution & Autopilot",
        ["组合净值走势"] = "Portfolio Equity Curve",
        ["风险指标与红线"] = "Risk Metrics & Limits",
        ["风控红线余量"] = "Risk Limit Headroom",
        ["单仓集中度"] = "Max Position Weight",
        ["日亏损熔断"] = "Daily Drawdown Limit",
        ["预测实盘解锁"] = "Prediction Live Gate",
        ["最大回撤"] = "Max Drawdown",
        ["当前敞口"] = "Gross Exposure",
        ["活跃头寸"] = "Active Positions",
        ["市场体制"] = "Market Regime",
        ["生存纪律"] = "Survival Discipline",
        ["综合评分"] = "Health Score",
        ["美股三大指数 & 12 板块热力图"] = "US Indices & 12 Sector Heatmap",
        ["加密龙头 & 12 大主流永续热力图"] = "Crypto Leaders & 12 Perps Heatmap",
        ["美股组合持仓 · 双击看 K 线"] = "US Portfolio Holdings · Dbl-Click",
        ["加密组合持仓 · 双击看 K 线"] = "Crypto Holdings · Dbl-Click",
        ["组合持仓 · 双击看 K 线"] = "Portfolio Holdings · Dbl-Click",
        ["风险贡献分析"] = "Risk Contribution",
        ["美股风险贡献分析"] = "US Risk Contribution",
        ["加密风险贡献分析"] = "Crypto Risk Contribution",
        ["信号与执行"] = "Signals & Execution",
        ["H19 基本面优选"] = "H19 Fundamentals",
        ["Alpha-X 加密信号"] = "Alpha-X Signals",
        ["最近成交"] = "Recent Fills",

        // 交易终端
        ["搜索自选标的…"] = "Search or add symbol...",
        ["搜索或输入代码…"] = "Search or add symbol...",
        ["L1 报价"] = "L1 Quote",
        ["L2 盘口"] = "L2 Book",
        ["逐笔"] = "Trades",
        ["逐笔成交"] = "Trades",
        ["F10"] = "F10",
        ["F10 概况"] = "F10",
        ["模拟盘"] = "Paper",
        ["实盘"] = "Live",
        ["买入"] = "Buy",
        ["卖出"] = "Sell",
        ["限价"] = "Limit",
        ["市价"] = "Market",
        ["提交模拟盘订单"] = "Submit Paper Order",
        ["提交实盘订单"] = "Submit Live Order",
        ["持仓"] = "Positions",
        ["当前持仓"] = "Positions",
        ["活动挂单"] = "Open Orders",
        ["活跃挂单"] = "Open Orders",
        ["成交历史"] = "Fills",
        ["成交记录"] = "Fills",
        ["盘前扩展时段"] = "Pre-Market",
        ["盘后扩展时段"] = "After-Hours",
        ["盘中 L1 实时"] = "Regular L1",
        ["真实一档 · 零伪造深度"] = "Real NBBO · Zero Fake Depth",
        ["卖"] = "Ask",
        ["买"] = "Bid",

        // 合约 Alpha-X 页面
        ["仅加密主流"] = "Crypto Major",
        ["仅传统映射"] = "TradFi Perps",
        ["加密+传统联合"] = "Combined Pool",
        ["自适应"] = "Auto",
        ["刷新行情矩阵"] = "Refresh Matrix",
        ["LLM 催化复核"] = "LLM Catalyst",
        ["执行 Alpha-X 周期"] = "Run Alpha-X Cycle",
        ["杠杆审计"] = "Leverage Audit",
        ["永续主流合约"] = "Major Perps",
        ["传统资产映射永续"] = "TradFi Mapped",
        ["链上 Alpha 观察池"] = "On-Chain Alpha",
        ["Alpha-X 账户净值 (USDT)"] = "Alpha-X Equity (USDT)",
        ["未实现盈亏 / 累计收益率"] = "Unrealized PnL / Return",
        ["交易费率摩擦 / 胜率归因"] = "Fees Friction / Win Rate",
        ["在线合约覆盖"] = "Active Perps Coverage",
        ["衍生品微观结构与量化评分矩阵"] = "Derivatives Microstructure & Scoring Matrix",
        ["Alpha-X 双向持仓、保本止损与 MFE/MAE 归因"] = "Alpha-X Positions, Breakeven SL & MFE/MAE",
        ["Alpha-X 实时净值曲线"] = "Alpha-X Live Equity Curve",

        // 日志与审计页
        ["系统事件总数"] = "Total System Events",
        ["异常与风控告警"] = "Alerts & Risk Blocks",
        ["防篡改哈希链"] = "Tamper-Evident Chain",
        ["证伪账本进度"] = "Falsification Ledger",
        ["全部"] = "All",
        ["渠道与引擎"] = "Venue & Engine",
        ["交易与风控"] = "Trade & Risk",
        ["AI 调度"] = "AI Dispatch",
        ["告警错误"] = "Warnings / Errors",
        ["结构化系统事件时间流"] = "Structured Event Timeline",
        ["事件详情检视器"] = "Event Detail Inspector",
        ["防篡改证据与离线复现矩阵"] = "Tamper-Evident & Offline Repro Matrix",
        ["复制 JSON"] = "Copy JSON",
        ["复制命令"] = "Copy Cmd",

        // 研究台 6 模块
        ["截面研究"] = "Cross-Sectional",
        ["截面与轮动"] = "Cross-Section",
        ["因子实验室"] = "Factor Lab",
        ["高保真回测"] = "Hi-Fi Backtest",
        ["体制与筹码"] = "Regime & VP",
        ["策略与 CTA"] = "CTA Library",
        ["AI 调度影子盘"] = "AI Shadow",
        ["综合体检罗盘 (0-100)"] = "Result Compass (0-100)",
        ["核心体检成绩单 & 不同行情下的表现"] = "Core Scorecard & Regime Breakdown",
        ["推荐质量总评"] = "Recommendation Quality",
        ["因子生命周期追踪"] = "Factor Lifecycle",
        ["因子风控层审计"] = "Factor Risk Layer",
        ["库内相关性与正交度"] = "Library Orthogonality",
        ["24 柱数值分布直方图 (P01-P99 截尾)"] = "24-Bin Distribution Histogram (P01-P99)",
        ["跨期分布稳定性 (PSI 漂移审计)"] = "Distribution Stability (PSI Audit)",
        ["多滞后自相关与 0.5 半衰期衰减曲线"] = "Multi-Lag ACF & 0.5 Half-Life Decay",
        ["滚动预测力趋势 (Rolling RankIC)"] = "Rolling Predictability (RankIC)",
        ["5 档分组收益单调性 & 上涨概率递增检验 (Q1 → Q5)"] = "5-Quantile Return & Hit Rate (Q1 → Q5)",
        ["多因子相关性热力矩阵"] = "Factor Correlation Matrix",
        ["内置与历史因子库"] = "Preset & Saved Factors",
        ["7 阶段动态调度流水线"] = "7-Stage Autonomous Pipeline",
        ["不公平 4 梯队因子进化调度"] = "Asymmetric 4-Tier Factor Evolution",
        ["AI 托管结论 / 数学假设 / 红队审讯"] = "AI Custody Brief / Hypotheses / Red-Team",
        ["影子盘前向净值曲线"] = "Shadow Forward Equity Curve",
        ["4 梯队算力占比分配"] = "4-Tier Compute Allocation",
        ["影子盘晋级实盘候选队列"] = "Live Promotion Candidate Queue",

        // 预测市场
        ["事件盘口与定价"] = "Event Markets",
        ["账本与活跃持仓"] = "Ledger & Positions",
        ["多支柱与套利引擎"] = "Pillars & Arb",
        ["实盘门禁与风控"] = "Live Gate & Risk",

        // 设置 16 分区
        ["搜索设置分区 / 关键词…"] = "Search settings / keywords...",
        ["设置总览"] = "Settings Hub",
        ["通用"] = "General",
        ["美股券商设置"] = "US Brokers",
        ["加密市场交易平台设置"] = "Crypto Exchanges",
        ["模型网关"] = "LLM Gateway",
        ["策略与进化"] = "Strategy & Evolution",
        ["加密合约"] = "Crypto Perps",
        ["交易风控"] = "Trading Risk",
        ["通知推送"] = "Notifications",
        ["云端节点"] = "Cloud Node",
        ["金库与密码"] = "Vault & Passwords",
        ["Agent 审批"] = "Agent Hub",
        ["开发者"] = "Developer",
        ["使用手册"] = "Manuals",
        ["关于与更新"] = "About & Updates",
        ["用户使用手册"] = "User Manual",
        ["新手快速入门"] = "Quickstart",
        ["量化研究指南"] = "Quant Guide",
        ["实盘交易手册"] = "Live Manual",
        ["CLI 命令速查"] = "CLI Cheatsheet",
        ["关闭窗口后留存后台（系统托盘）"] = "Minimize to Tray on Close",
        ["迷你悬浮盯盘条（屏幕置顶）"] = "Always-on-Top Mini Ticker",
        ["界面语言与展示时区"] = "Language & Timezone",
        ["统一调整桌面端与后端日志的时间轴基准"] = "Adjust UI language and timestamp timezone",
        ["深色 / 浅色原生外观"] = "Dark / Light Appearance",
        ["窗口毛玻璃材质"] = "Window Backdrop Material",
        ["亚克力毛玻璃（推荐）"] = "Acrylic Blur (Recommended)",
        ["Mica 云母材质"] = "Mica Material",
        ["经典纯色背景"] = "Solid Background",
        ["深色模式"] = "Dark Mode",
        ["浅色模式"] = "Light Mode",
        ["保存配置"] = "Save",
        ["检查更新"] = "Check Updates",

        // ─── MarketView 完整 100% 补齐 ───────────────────────────────
        ["以太坊 ETH"] = "Ethereum ETH",
        ["公链龙头"] = "L1 Leader",
        ["智能合约"] = "Smart Contracts",
        ["高速公链"] = "High-Speed L1",
        ["平台生态"] = "Exchange Eco",
        ["跨境支付"] = "Cross-Border Pay",
        ["Meme 龙头"] = "Meme Leader",
        ["子网公链"] = "Subnet L1",
        ["PoS 公链"] = "PoS L1",
        ["Move 公链"] = "Move L1",
        ["同步中…"] = "Syncing...",
        ["传统映射"] = "TradFi Perp",
        ["永续合约"] = "Crypto Perp",
        ["永续"] = "Perp",
        ["美股 12 大行业板块热力图 · 点击直达 K 线"] = "US 12 Sector Heatmap · Click to Open Chart",
        ["加密 12 大主流永续赛道热力图 · 点击币种直达 K 线"] = "Crypto 12 Perps Heatmap · Click to Open Chart",
        ["Alpha-X 加密全市场多空雷达"] = "Alpha-X Crypto Long/Short Radar",
        ["Alpha-X 永续扫描 · 双击看 K 线"] = "Alpha-X Perps Scan · Dbl-Click Chart",
        ["正在同步实时行情…"] = "Syncing live quotes...",
        ["正在加载板块排行…"] = "Loading sector ranking...",
        ["等待涨跌幅数据…"] = "Waiting for change data...",
        ["正在加载指数走势…"] = "Loading index trend...",
        ["正在同步加密永续 12 赛道行情…"] = "Syncing Crypto 12 Perps...",
        ["正在同步美股 12 大板块行情…"] = "Syncing US 12 Sectors...",
        ["正在同步美股 12 大板块实时行情…"] = "Syncing US 12 Sector live quotes...",
        ["质量 + 动量"] = "Quality + Mom",
        ["暂无雷达数据"] = "No radar data",
        ["按默认板块"] = "Default Order",
        ["质量/24h"] = "Qual / 24h",
        ["动量/费率"] = "Mom / Fund",
        ["权重/方向"] = "Wt / Side",
        ["24h涨跌"] = "24h Chg",
        ["费率"] = "Funding",
        ["QQQ · 美股科技"] = "QQQ · US Tech",
        ["SPY · 美股大盘"] = "SPY · US Broad",
        ["DIA · 蓝筹基准"] = "DIA · Blue-Chip",
        ["GLD · 避险宏观"] = "GLD · Safe Haven",
        ["TLT · 利率风向"] = "TLT · Rates Proxy",

        // ─── SettingsView 16 分区 100% 完整补齐（含全部开关/副标题/字段）──
        ["16 分区 · 1:1 全量同步 Web 看板"] = "16 Sections · 1:1 Web Parity",
        ["PrismQuant 全功能设置总览（1:1 对齐 Web 看板 + 桌面端专属能力）"] = "PrismQuant Full Settings Hub (1:1 Web Parity + Desktop Exclusives)",
        ["开启后点右上角 × 最小化至任务栏右下角托盘继续运行引擎与实时监控；关闭则直接退出进程"] = "Minimize to Windows System Tray on close so engine keeps running; disable to exit completely",
        ["桌面端独占：独立亚克力毛玻璃置顶行情条，写代码/看网页时随时盯指数与净值"] = "Desktop exclusive: floating Acrylic Always-on-Top ticker bar for indices & equity",
        ["同步切换窗口玻璃色调、数据表格与实时图表配色"] = "Switch window acrylic tint, data grids and live chart palettes together",
        ["Windows 11 原生亚克力毛玻璃 / Mica 云母 / 经典纯色"] = "Windows 11 Native Acrylic Blur / Mica / Classic Solid",
        ["界面字体（Skia 4K 原生渲染）"] = "UI Typography (Skia 4K Native)",
        ["内置规范化 4 档正版小米 MiSans，支持与微软雅黑/思源黑体即时切换，同步应用至界面、表格与图表"] = "Bundled MiSans with instant switch to YaHei / Noto Sans across UI, grids and charts",
        ["用户工作模式"] = "User Workspace Mode",
        ["新手模式聚焦核心监控；专业模式开放全部科研与底层执行参数"] = "Beginner focuses on core monitoring; Pro unlocks full research and execution parameters",
        ["实时热切全站控件与 Skia 图表语言，同步统一日志时间轴基准"] = "Hot-switch UI & Skia chart language and unify log timestamp timezone",
        ["轮询间隔（秒）、紧凑表格与核心状态条"] = "Polling Interval (s), Compact Tables & Core Bars",
        ["同步 Web 看板刷新节律、表格密度与顶部状态条开关"] = "Sync dashboard polling cadence, table row density and top status bars",
        ["本机 PrismQuant 后台引擎托管"] = "Local PrismQuant Managed Engine",
        ["本地引擎在线 · 127.0.0.1:8770"] = "Local Engine Online · 127.0.0.1:8770",
        ["立即探活"] = "Probe Now",
        ["重启托管引擎"] = "Restart Engine",
        ["浏览器打开看板"] = "Open Web Dashboard",
        ["留存后台"] = "Keep in Tray",
        ["直接退出"] = "Exit App",
        ["开启浮窗"] = "Ticker ON",
        ["关闭"] = "Off",
        ["开启"] = "On",
        ["紧凑"] = "Compact",
        ["标准"] = "Standard",
        ["显示"] = "Show",
        ["隐藏"] = "Hide",
        ["专业量化模式"] = "Pro Quant Mode",
        ["新手引导模式"] = "Beginner Guided",
        ["MiSans（小米兰亭·推荐）"] = "MiSans (Recommended)",
        ["微软雅黑 UI"] = "Microsoft YaHei UI",
        ["微软雅黑标准"] = "Microsoft YaHei",
        ["思源黑体"] = "Noto Sans SC",
        ["Win11 默认"] = "Win11 Default",
        ["北京时间 (Shanghai)"] = "Beijing (Asia/Shanghai)",
        ["美东时间 (New_York)"] = "New York (America/New_York)",
        ["协调世界时 (UTC)"] = "UTC",
        ["已开启"] = "Enabled",
        ["已启用"] = "Enabled",
        ["已停用"] = "Disabled",
        ["已保护"] = "Protected",
        ["免登录"] = "No Auth",
        ["手动模式"] = "Manual",
        ["自动孵化"] = "Auto Incubate",
        ["自动影子盘"] = "Auto Shadow",
        ["全部解锁"] = "Unlock All",
        ["校验 SSL"] = "Verify SSL",
        ["跳过自签"] = "Skip Self-Signed",
        ["自动降级"] = "Auto Fallback",
        ["Maker 优先"] = "Maker Priority",
        ["混合"] = "Hybrid",
        ["WS 极速"] = "WS Fast",
        ["轮询"] = "Polling",
        ["强制校验"] = "Strict CLOB",
        ["允许"] = "Allowed",
        ["仅到期"] = "Expiry Only",
        ["开启缓冲"] = "Auction Buffer",
        ["仅本地"] = "Local Only",
        ["强制确认"] = "Require Confirm",
        ["自动"] = "Auto",
        ["允许模拟盘写"] = "Allow Paper Write",
        ["仅只读"] = "Read-Only",
        ["自动检查"] = "Auto Check",
        ["手动"] = "Manual",
        ["弹窗通知"] = "Notify",
        ["静默"] = "Silent",
        ["美股券商与机构行情通道"] = "US Brokers & Institutional Feeds",
        ["优先直连 Charles Schwab / IBKR / Alpaca 官方接口"] = "Direct connection to Charles Schwab / IBKR / Alpaca official APIs",
        ["美股主券商与默认启动市场"] = "Primary US Broker & Default Market",
        ["选择默认对接的美股券商与启动展示市场"] = "Select default US equity broker and startup market domain",
        ["美股交易时段策略"] = "US Trading Session Policy",
        ["选择全天候 23 小时交易或仅常规盘中执行"] = "Choose 23h extended/overnight session or regular market hours only",
        ["测试美股券商 ($0)"] = "Test US Broker ($0)",
        ["测美股 K 线源"] = "Test US K-Line",
        ["Charles Schwab 嘉信理财 OAuth2 两步授权与凭据"] = "Charles Schwab OAuth2 2-Step Auth & Credentials",
        ["Interactive Brokers (Gateway/TWS) / Alpaca 凭据"] = "Interactive Brokers (Gateway/TWS) / Alpaca Credentials",
        ["美股自定义 K 线数据源与回退链"] = "Custom US K-Line Data Source & Fallback",
        ["美股主 K 线源与自动降级兜底"] = "Primary US K-Line Source & Auto Fallback",
        ["主源受限或超频时自动无感切换至备用数据源"] = "Seamlessly fail over to backup source on rate limits",
        ["1. 生成并打开嘉信登录页"] = "1. Open Schwab Login",
        ["2. 完成授权并校验连通"] = "2. Complete & Verify OAuth",
        ["清除美股 K 线密钥"] = "Clear US K-Line Key",
        ["加密市场交易平台与永续行情源"] = "Crypto Exchanges & Perps Market Feeds",
        ["支持 Binance / Bybit / OKX / Bitget / Hyperliquid（地区受限时自动无感切换）"] = "Supports Binance / Bybit / OKX / Bitget / Hyperliquid with automatic regional failover",
        ["加密主交易平台"] = "Primary Crypto Exchange",
        ["决定加密永续与现货默认对接的官方交易所"] = "Default exchange for crypto perpetuals and spot execution",
        ["测试交易平台 ($0)"] = "Test Exchange ($0)",
        ["测加密 K 线源"] = "Test Crypto K-Line",
        ["自定义加密标的池与交易所 Base URL"] = "Custom Crypto Universe & Exchange Base URL",
        ["Binance 币安 API 凭据"] = "Binance API Credentials",
        ["Bybit API 凭据"] = "Bybit API Credentials",
        ["OKX API 凭据"] = "OKX API Credentials",
        ["加密自定义 K 线数据源"] = "Custom Crypto K-Line Source",
        ["加密主 K 线数据源"] = "Primary Crypto K-Line Source",
        ["清除加密 K 线密钥"] = "Clear Crypto K-Line Key",
        ["LLM 大模型推理网关总开关"] = "LLM Inference Gateway Switch",
        ["用于研究台因子挖掘、策略审稿官与新闻催化复核（严禁替代数学下单）"] = "For factor discovery, research review & news catalysts (never replaces math execution)",
        ["推理服务商与模型名称"] = "Inference Provider & Model",
        ["本地 Ollama 零成本无限推理，云端模型支持月度硬预算锁"] = "Local Ollama runs free unlimited; cloud providers enforce hard monthly budget cap",
        ["测试大模型连通"] = "Test LLM Connection",
        ["常用模型预设、端点密钥与全部推理超参"] = "Model Presets, Endpoints, Keys & Hyperparameters",
        ["美股与加密主策略模式"] = "Primary US & Crypto Strategy Modes",
        ["分别指定传统美股与加密合约的默认执行引擎"] = "Configure default strategy engines for US equities and crypto perps",
        ["允许研究台自动策略进化"] = "Enable Autonomous Research Evolution",
        ["按动态节律自主发现因子、生成候选策略并接受 DSR 与红队门禁检验"] = "Autonomously mine factors & candidates validated by DSR and Red-Team gates",
        ["自动策略孵化与影子盘跟踪"] = "Auto Incubation & Shadow Tracking",
        ["达标候选仅自动进入模拟影子盘验真，绝不未经审批接入实盘"] = "Qualified candidates enter paper shadow tracking only; never auto-promoted to live",
        ["纯数学 CTA 核心数学超参（1:1 对齐 Web 看板）"] = "Pure Math CTA Core Hyperparameters (1:1 Web Parity)",
        ["动态宽池、自定义美股标的池与策略权限"] = "Dynamic Universe, Custom US Pool & Strategy Access",
        ["保证金隔离模式"] = "Margin Isolation Mode",
        ["推荐逐仓隔离，防止单币种极端插针连环穿仓"] = "Isolated margin recommended to contain single-pair liquidation risk",
        ["资金上限、逐仓杠杆、保本止损与 ATR 追踪止盈"] = "Capital Caps, Leverage, Breakeven SL & ATR Trailing TP",
        ["Maker Post-Only 优先挂单"] = "Maker Post-Only Priority",
        ["启用 100ms WebSocket 极速盯市"] = "Enable 100ms WebSocket Live Feed",
        ["预测事件自动巡航"] = "Prediction Event Auto-Pilot",
        ["凯利仓位、止盈止损与盘口门禁全参数"] = "Kelly Sizing, SL/TP & Orderbook Gate Parameters",
        ["Polymarket CLOB 凭据与币安预测轨道探测"] = "Polymarket CLOB Credentials & Binance Probe",
        ["只读探测币安预测钱包与市场 ($0)"] = "Probe Binance Prediction Wallet ($0)",
        ["清除已存私钥"] = "Clear Stored Key",
        ["账户资金、持仓上限与熔断红线（8 项核心参数）"] = "Capital, Position Limits & Circuit Breakers (8 Core)",
        ["微观限价保护、行情鲜度校验与模拟损耗（6 项）"] = "Micro Limit Guard, Quote Freshness & Paper Costs (6)",
        ["美股盘前盘后 & 夜盘 23h 扩展时段专属风控（6 项）"] = "US Extended & 23h Overnight Session Risk Guards (6)",
        ["启用实时风控与成交推送"] = "Enable Real-Time Risk & Fill Webhooks",
        ["Webhook 连通性测试与清理"] = "Test & Manage Webhook",
        ["发送测试推送"] = "Send Test Alert",
        ["清除地址"] = "Clear URL",
        ["Webhook 回调地址配置"] = "Webhook Callback URL",
        ["云端执行节点中继开关"] = "Cloud Execution Relay Switch",
        ["5 大金融市场实测网络延迟"] = "5-Market Live Latency Benchmark",
        ["实测 5 大市场延迟"] = "Run 5-Market Latency Bench",
        ["远程云端执行节点地址与 HMAC-SHA256 密钥"] = "Remote Cloud Node URL & HMAC-SHA256 Secret",
        ["PrismVault 实盘密钥金库"] = "PrismVault Live Secret Vault",
        ["解封金库"] = "Unseal Vault",
        ["立即密封"] = "Seal Now",
        ["本地管理员登录账号与改密"] = "Local Admin Auth & Password",
        ["启用本地管理员密码登录保护"] = "Enable Local Admin Login Protection",
        ["保存管理员账号与密码"] = "Save Admin Credentials",
        ["防篡改审计链与系统安全体检"] = "Tamper-Evident Audit Chain & Security Check",
        ["执行一键安全审计"] = "Run Security Audit",
        ["写操作人工审批门禁"] = "Human Approval Gate for Writes",
        ["主流 AI IDE / Agent 客户端 MCP 一键接入配置"] = "One-Click MCP Client Config Export",
        ["复制 MCP 配置"] = "Copy MCP Config",
        ["插件脚手架生成与 MCP 工具在线试跑台"] = "Plugin Scaffolder & Live MCP Tool Runner",
        ["一键生成插件脚手架"] = "Scaffold Plugin",
        ["试跑 MCP 工具"] = "Run MCP Tool",
        ["热插拔插件"] = "Hot-Plug Plugins",
        ["硬件节流保护"] = "Hardware Guard",
        ["本地看板监听端口"] = "Local Dashboard Port",
        ["HTTP / SOCKS5 网络代理"] = "HTTP / SOCKS5 Proxy",
        ["API 请求超时与重试策略"] = "API Timeout & Retry Policy",
        ["Dry-Run 演练模式"] = "Dry-Run Simulation Mode",
        ["启用详细 Debug Trace 日志"] = "Enable Verbose Debug Trace",
        ["运行时配置原始 JSON（支持编辑并一键热应用）"] = "Raw Runtime Config JSON (Editable & Hot-Apply)",
        ["校验并热应用 JSON"] = "Validate & Hot-Apply JSON",
        ["重置用户覆写配置"] = "Reset User Overrides",
        ["关于 PrismQuant"] = "About PrismQuant",
        ["一键安全拉取"] = "Safe Pull Update",
        ["制作人员与核心架构"] = "Credits & Core Architecture",
        ["更新日志 (CHANGELOG)"] = "Changelog (CHANGELOG)",
        ["使用开源项目与致谢"] = "Open-Source Licenses",
        ["更新与发布通道校验"] = "Release Channel Check",
        ["本地工作站运行环境"] = "Local Workstation Runtime",
        ["GitHub 发布通道与自动更新策略"] = "GitHub Release Channel & Auto-Update",
        ["自动检查更新与推送通知"] = "Auto Update Check & Notifications",
        ["GitHub 仓库"] = "GitHub Repository",
        ["本地网页看板"] = "Local Web Dashboard",
        ["刷新文档"] = "Reload Docs",
        ["检索手册段落或 CLI 命令关键词…"] = "Search manuals or CLI commands...",

        // HomeView 全量补齐
        ["必选"] = "Staples",
        ["总净值"] = "Net Equity",
        ["现金"] = "Cash",
        ["累计收益"] = "Total Return",
        ["引擎"] = "Engine",
        ["运行中"] = "Running",
        ["持仓中"] = "In Position",
        ["巡航中"] = "Cruising",
        ["自动中"] = "Auto",
        ["待命"] = "Standby",
        ["在线"] = "Online",
        ["等待同步…"] = "Syncing...",
        ["等待策略状态同步…"] = "Syncing strategy status...",
        ["当前空仓（现金 100%）"] = "Flat (100% Cash)",
        ["仓位权重%"] = "Weight %",
        ["风险贡献%"] = "Risk Contrib %",
        ["当前空仓 · 零敞口风险"] = "Flat · Zero Exposure",
        ["暂无 H19 基本面优选信号"] = "No H19 fundamental signals",
        ["暂无最近成交记录"] = "No recent fills",
        ["日亏熔断线"] = "Daily Loss Halt",
        ["纳指 QQQ"] = "NDX QQQ",
        ["标普 SPY"] = "SPX SPY",
        ["道指 DIA"] = "DJI DIA",
        ["成交价"] = "Fill Px",
        ["成交额"] = "Notional",
        ["账户净值"] = "Account Equity",
        ["Alpha-X 净值"] = "Alpha-X Equity",
        ["加密模拟"] = "Crypto Paper",
        ["美股模拟"] = "US Paper",
        ["嘉信实盘"] = "Schwab Live",
        ["加密账户当前空仓 · 100% 现金待信号"] = "Crypto flat · 100% cash awaiting signal",
        ["美股账户当前空仓 · 100% 现金待信号"] = "US equities flat · 100% cash awaiting signal",
        ["加密当前无持仓敞口 (0% 风险)"] = "No crypto exposure (0% risk)",
        ["美股当前无持仓敞口 (0% 风险)"] = "No US equity exposure (0% risk)",

        // CryptoView 全量补齐
        ["Binance 币安"] = "Binance",
        ["衍生品与多空执行引擎"] = "Derivatives & Long/Short Execution Engine",
        ["执行池"] = "Pool",
        ["逐仓倍数"] = "Leverage",
        ["风控矩阵"] = "Risk Matrix",
        ["逐仓 ISOLATED"] = "ISOLATED",
        ["标记价硬止损"] = "Mark-Px Hard SL",
        ["智能混合"] = "Smart Hybrid",
        ["加密永续"] = "Crypto Perp",
        ["传统"] = "TradFi",
        ["衍生品微观结构与量化评分矩阵 · 双击看图 / 右键加自选"] = "Derivatives Microstructure & Alpha Matrix · Dbl-Click Chart / Right-Click Watchlist",
        ["暂无 Alpha-X 净值曲线"] = "No Alpha-X equity curve",
        ["当前无加密合约持仓（信号达标自动入场）"] = "No open crypto perp positions",
        ["点击「刷新行情矩阵」拉取实时永续微观结构"] = "Click Refresh Matrix to load live perp microstructure",
        ["在线永续合约覆盖 · USD-M Perpetual"] = "Live Perp Coverage · USD-M Perpetual",
        ["Maker Post-Only 优先挂单 · 标记价硬止损"] = "Maker Post-Only Priority · Mark-Price Hard SL",
        ["Alpha-X 归因：等待同步…"] = "Alpha-X Attribution: Syncing...",

        // TradeView & KlineChartControl 全量补齐
        ["加密 · 永续"] = "Crypto · Perp",
        ["美股 · USD"] = "US · USD",
        ["置顶"] = "Pin",
        ["开盘"] = "Open",
        ["最高"] = "High",
        ["最低"] = "Low",
        ["收盘"] = "Close",
        ["涨跌"] = "Chg",
        ["成交量"] = "Vol",
        ["今开"] = "Open",
        ["日量"] = "Day Vol",
        ["模拟撮合"] = "Paper Sim",
        ["实盘就绪"] = "Live Ready",
        ["需解封金库"] = "Vault Sealed",
        ["快速下单"] = "Quick Order",
        ["免二次确认"] = "No confirm",
        ["买入 / 做多"] = "Buy / Long",
        ["卖出 / 做空"] = "Sell / Short",
        ["订单类型"] = "Order Type",
        ["限价价格"] = "Limit Price",
        ["输入限价"] = "Enter limit price",
        ["金额 USD"] = "Amount USD",
        ["MARKET (市价极速)"] = "MARKET (Instant)",
        ["LIMIT (限价挂单)"] = "LIMIT (Resting)",
        ["撤销选中挂单"] = "Cancel Selected",
        ["平掉当前标的"] = "Flatten Symbol",
        ["重置模拟盘"] = "Reset Paper",
        ["持仓数量"] = "Qty",
        ["开仓均价"] = "Avg Entry",
        ["当前市值"] = "Mkt Value",
        ["暂无记录"] = "No records",
        ["嘉信 L1 最优盘口 (NBBO)"] = "Schwab L1 NBBO Quote",
        ["卖一 Ask"] = "Best Ask",
        ["买一 Bid"] = "Best Bid",
        ["L1 最新报价"] = "L1 Last Quote",
        ["休市 · 非交易时段"] = "Market Closed",
        ["清算维护"] = "Maintenance",
        ["23h 夜盘时段"] = "23h Overnight",
        ["正在连接实时盘口…"] = "Connecting live book...",
        ["暂无逐笔成交"] = "No recent trades",
        ["固定到自选顶部"] = "Pin to Watchlist Top",
        ["取消自选置顶"] = "Unpin from Top",
        ["研究台深度因子分析 →"] = "Open Factor Research →",
        ["正在加载 K 线…"] = "Loading K-Line...",
        ["暂无 K 线数据"] = "No K-Line data",
        ["正在加载…"] = "Loading...",
        ["正在加载数据…"] = "Loading data...",
        ["暂无净值曲线数据"] = "No equity curve data",
        ["OOS 样本外"] = "OOS Out-of-Sample",
        ["暂无柱图数据"] = "No histogram data",
        ["暂无矩阵数据"] = "No matrix data",
        ["暂无指标数据"] = "No metric data",
        ["等待罗盘评估数据…"] = "Waiting for compass data...",
        ["选择日期"] = "Pick Date",
        ["今天"] = "Today",
        ["不限日期"] = "Any Date",

        // ResearchView 全量补齐
        ["量化研究模块"] = "Quant Research",
        ["美股 50 宽池 (L3)"] = "US Broad 50 (L3)",
        ["美股 12 龙头池"] = "US Core 12",
        ["加密 12 币订单流"] = "Crypto 12 Orderflow",
        ["1d 日线"] = "1d Daily",
        ["1h 小时"] = "1h Hourly",
        ["15m 分钟"] = "15m Intraday",
        ["波动率调整动量 (CSMOM)"] = "Vol-Adj Momentum (CSMOM)",
        ["多期动量复合"] = "Multi-Horizon Momentum",
        ["质量 + 低波复合"] = "Quality + Low-Vol",
        ["订单流微观动量"] = "Orderflow Micro-Mom",
        ["运行截面分析"] = "Run Cross-Section",
        ["样本外 OOS IC"] = "OOS Mean IC",
        ["OOS 夏普比率"] = "OOS Sharpe",
        ["多空 / CTA Top"] = "L/S / CTA Top",
        ["截面覆盖与源"] = "Universe & Source",
        ["GP-2013 多空 / 标准多空 / CTA Top 样本外收益曲线"] = "GP-2013 L/S / Std L/S / CTA Top OOS Equity",
        ["GP-2013 多空"] = "GP-2013 L/S",
        ["标准多空"] = "Std L/S",
        ["滚动截面 IC 与累计 IC 轨迹"] = "Rolling Cross-Section IC & Cum IC",
        ["最新截面打分排行 (双击看图)"] = "Latest Cross-Section Ranking (Dbl-Click)",
        ["截面多空得分分布"] = "Cross-Section Score Distribution",
        ["截面因子多周期榜单"] = "Cross-Section Factor Leaderboard",
        ["截面分"] = "CS Score",
        ["订单流 OFI"] = "Orderflow OFI",
        ["内置截面因子"] = "Built-in CS Factor",
        ["OOS 胜率"] = "OOS Win %",
        ["计算截面因子与 20% OOS 收益曲线…"] = "Computing cross-section & 20% OOS equity...",
        ["等待滚动截面 IC 与累计 IC 曲线…"] = "Waiting for rolling & cumulative IC...",
        ["等待截面得分分布…"] = "Waiting for score distribution...",
        ["暂无截面因子排行"] = "No cross-section ranking",
        ["暂无截面因子榜单"] = "No cross-section leaderboard",
        ["点击「运行截面」计算 20% OOS 样本外收益曲线"] = "Click Run Cross-Section to compute 20% OOS equity",
        ["动量波动比"] = "Mom/Vol Ratio",
        ["订单流 EMA"] = "Orderflow EMA",
        ["VWAP 均值回归"] = "VWAP Mean-Rev",
        ["RSI × 买压"] = "RSI × Buy Press",
        ["因子名称（保存用）"] = "Factor name (to save)",
        ["待评测"] = "Pending",
        ["纳入观察"] = "Watchlist",
        ["孵化中"] = "Incubating",
        ["风险审计"] = "Risk Audit",
        ["正交度"] = "Orthogonality",
        ["因果 HMM 市场体制推断"] = "Causal HMM Market Regime",
        ["待识别"] = "Unclassified",
        ["暂无体制历史表现"] = "No regime history",
        ["暂无 HMM 4×4 转移矩阵"] = "No HMM 4x4 matrix",
        ["暂无 HMM 状态转移矩阵"] = "No HMM transition matrix",
        ["暂无已注册策略"] = "No registered strategies",
        ["暂无实盘候选包"] = "No live candidate bundles",
        ["暂停 / 恢复"] = "Pause / Resume",

        // PredictionView & RiskVaultView & JournalView 补齐
        ["开启自动交易"] = "Enable Auto-Trade",
        ["预测设置"] = "Pred Settings",
        ["模拟账户净值"] = "Paper Equity",
        ["预测精准度 (Brier)"] = "Calibration (Brier)",
        ["当前可出手信号"] = "Actionable Signals",
        ["实盘解锁进度"] = "Live Unlock Gate",
        ["刷新盘口"] = "Refresh Book",
        ["LLM 深度校准"] = "LLM Calibrate",
        ["一键最优下注"] = "Best Edge Bet",
        ["全部匹配事件"] = "All Events",
        ["仅看正 Edge"] = "Positive Edge",
        ["Deribit 期权曲面"] = "Deribit IV Surface",
        ["预测事件"] = "Prediction Event",
        ["本金"] = "Stake",
        ["建仓→现价"] = "Entry→Now",
        ["提前平仓选中项"] = "Close Selected",
        ["活跃预测持仓"] = "Active Prediction Positions",
        ["已结算校准记录"] = "Settled Calibration Log",
        ["暂无活跃预测持仓"] = "No active prediction positions",
        ["暂无已结算校准记录"] = "No settled records",
        ["扫描跨盘套利"] = "Scan Arbitrage",
        ["模拟执行套利"] = "Sim Execute Arb",
        ["套利雷达机会池"] = "Cross-Book Arbitrage Pool",
        ["审计校验"] = "Verify Chain",
        ["解除急停"] = "Resume Trading",
        ["风控安全分"] = "Risk Health",
        ["最大单仓占比"] = "Max Position",
        ["当日回撤"] = "Daily Drawdown",
        ["密钥金库"] = "Secret Vault",
        ["组合资产配置分布"] = "Portfolio Allocation",
        ["头寸权重 vs 风险贡献归因"] = "Weight vs Risk Contribution",
        ["风控与系统健康度"] = "Risk & System Health",
        ["实盘密钥金库 (PrismVault)"] = "Live Secret Vault (PrismVault)",
        ["14 天模拟盘观察期"] = "14-Day Paper Gate",
        ["解封"] = "Unseal",
        ["密封锁定"] = "Seal Vault",
        ["已锁定"] = "Sealed",
        ["已解封"] = "Unsealed",
        ["正常"] = "Normal",
        ["偏重"] = "Elevated",
        ["超限"] = "Breached",
        ["多"] = "Long",
        ["做多"] = "Long",
        ["空"] = "Short",
        ["做空"] = "Short",
        ["通过"] = "Pass",
        ["已成交"] = "Filled",
        ["安全"] = "Safe",
        ["熔断"] = "Halt",
        ["告警"] = "Alert",
        ["拒绝"] = "Reject",
        ["观察"] = "Watch",
        ["今日实时系统事件"] = "Today's System Events",
        ["异常 / 风控拦截计数"] = "Alerts / Risk Blocks",
        ["SHA-256 防篡改审计链"] = "SHA-256 Audit Chain",
        ["离线证伪账本试验记录"] = "Offline Falsification Ledger",
        ["暂无匹配的系统运行事件"] = "No matching system events",
        ["点击左侧任意事件查看结构化详情"] = "Select an event on the left to inspect",
        ["按关键词 / 代码 / 事件筛选…"] = "Filter by keyword / symbol / event...",
        ["原始结构化负载 (JSON)"] = "Raw Structured Payload (JSON)",
        ["返回 PrismQuant 主终端"] = "Restore PrismQuant",
        ["隐藏迷你悬浮盯盘条"] = "Hide Mini Ticker",
    };

    private static readonly (string Zh, string En)[] PhraseReplacements =
    [
        ("美股 12 大行业板块热力图 · 点击板块直达 K 线", "US 12 Sector Heatmap · Click to open Chart"),
        ("美股 12 大行业板块热力图 · 点击直达 K 线", "US 12 Sector Heatmap · Click to open Chart"),
        ("加密 12 大主流永续赛道热力图 · 点击币种直达 K 线", "Crypto 12 Perps Heatmap · Click to open Chart"),
        ("加密 12 大主流永续热力图 · 点击直达 K 线", "Crypto 12 Perps Heatmap · Click to open Chart"),
        ("同步全球指数、美股 12 板块与加密市场行情…", "Syncing global indices, 12 sectors & crypto..."),
        ("计算截面因子与 20% OOS 收益曲线…", "Computing cross-section & 20% OOS equity..."),
        ("评测因子 RankIC / 五分位与分域体检…", "Evaluating RankIC / quintiles & diagnostics..."),
        ("运行 CTA 多标的组合仿真与三维实证对照…", "Running CTA portfolio simulation..."),
        ("因果 HMM 识别市场体制…", "Inferring causal HMM market regimes..."),
        ("截面计算失败：", "Cross-section failed: "),
        ("因子评测失败：", "Factor eval failed: "),
        ("美股休市", "US Closed"),
        ("美股盘中", "US Open"),
        ("美股盘前", "US Pre-Mkt"),
        ("美股盘后", "US After-Hrs"),
        ("本地引擎在线", "Engine Online"),
        ("本地引擎离线", "Engine Offline"),
        ("连接本地量化引擎中…", "Connecting local engine..."),
        ("模拟 · 现金 ", "Paper · Cash "),
        ("实盘 · 现金 ", "Live · Cash "),
        (" · 净值 ", " · Eq "),
        ("初始本金 ", "Init "),
        (" · 可用 ", " · Avail "),
        ("已实现盈亏 ", "Realized "),
        (" · 闭环笔数 ", " · Closed "),
        ("盈亏比 ", "PF "),
        (" · 费率占比 ", " · Fee "),
        ("活跃扫描合约", "Active Perps"),
        ("实时永续微观结构", "Live Perp Microstructure"),
        ("加密+传统联合", "Crypto+TradFi"),
        ("仅加密主流", "Crypto Major"),
        ("仅传统映射", "TradFi Perps"),
        ("ISOLATED 自适应", "ISOLATED Auto"),
        ("CTA硬顶", "CTA Cap"),
        ("单笔风险", "Risk/Trade"),
        ("保本", "BE"),
        ("实盘上限", "Live Cap"),
        ("空头回补", "Short Cover"),
        ("多头增仓", "Long Build"),
        ("空头增仓", "Short Build"),
        ("多头平仓", "Long Unwind"),
        ("震荡换手", "Range Churn"),
        ("费率", "Fund"),
        ("CVD量比", "CVD Ratio"),
        ("收益 ", "Ret "),
        ("观察池 ", "Pool "),
        ("回撤 ", "DD "),
        ("永续持仓 ", "Perps "),
        ("校准 ", "Calib "),
        ("更新 ", "Upd "),
        ("权重 ", "Wt "),
        ("质量 ", "Qual "),
        ("动量 ", "Mom "),
        ("换手 ", "Turn "),
        ("买盘 ", "Bid "),
        ("卖盘 ", "Ask "),
        ("点差 ", "Spread "),
        ("价差 ", "Spread "),
        ("报价时间 ", "Quote "),
        ("正在切换 ", "Loading "),
        ("正在加载 ", "Loading "),
        ("模拟盘", "Paper"),
        ("嘉信", "Schwab"),
        ("领涨 ", "Top "),
        ("领跌 ", "Lag "),
        ("心跳 ", "Ping "),
        ("(回撤 ", "(DD "),
        ("纪律状态:", "Discipline:"),
        ("待命 · ", "Standby · "),
        ("运行中", "Running"),
        ("等待数据", "Waiting for data"),
        ("暂无数据", "No data"),
        ("已熔断", "HALTED"),
        ("已紧急停止", "STOPPED"),
        (" 行 ", " rows "),
        ("K 线…", "K-Line..."),
    ];
}
