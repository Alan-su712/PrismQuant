using System.Collections.Concurrent;
using System.Diagnostics.CodeAnalysis;
using System.IO;
using System.Reflection;
using Avalonia.Media;
using Avalonia.Media.Fonts;
using Avalonia.Platform;
using Avalonia.Skia;
using SkiaSharp;

namespace PrismQuantDesktop.Services;

/// <summary>
/// 磁盘外置 MiSans 字体集合（瘦身计划 Phase 1）：
/// 字体不再作为 AvaloniaResource 嵌入 PrismQuant.dll（原先 4 档 TTF 共 30.8MB 同时被 DLL 与 Content 双存），
/// 而是仅保留输出目录 Assets\Fonts\*.ttf 单份，按需（首次请求某个字重时）懒加载为 GlyphTypeface。
/// 【关键稳定性】严禁把 FileStream 传给 IFontManagerImpl.TryCreateGlyphTypeface(Stream)（底层 SKTypeface.FromStream
/// 使用 SKManagedStream 回调托管流，GC/并发调用 GlyphTypefaceImpl.TryGetStream 时会在 sk_stream_read 触发 0xC0000005 硬崩溃）；
/// 必须改用原生 SKTypeface.FromFile / SKTypeface.FromData（零托管流回调、零 GC 悬空指针）。
/// </summary>
public sealed class ExternalFontCollection : FontCollectionBase
{
    public static readonly Uri CollectionKey = new("fonts:PrismQuant");
    public const string FamilyName = "MiSans";
    public const string FamilyUri = "fonts:PrismQuant#MiSans";

    private static readonly (int Weight, string File)[] WeightFiles =
    [
        (400, "MiSans-Regular.ttf"),
        (500, "MiSans-Medium.ttf"),
        (600, "MiSans-Semibold.ttf"),
        (700, "MiSans-Bold.ttf"),
    ];

    private readonly string _dir;
    private readonly ConcurrentDictionary<int, IGlyphTypeface?> _loaded = new();
    private readonly object _loadLock = new();
    private IFontManagerImpl? _impl;
    private readonly FontFamily[] _families;

    public ExternalFontCollection(string fontsDir)
    {
        _dir = fontsDir;
        _families = [new FontFamily(FamilyUri)];
    }

    public static bool IsAvailable(string fontsDir)
        => Directory.Exists(fontsDir) && File.Exists(Path.Combine(fontsDir, WeightFiles[0].File));

    public override Uri Key => CollectionKey;
    public override int Count => _families.Length;
    public override FontFamily this[int index] => _families[index];

    public override IEnumerator<FontFamily> GetEnumerator() => ((IEnumerable<FontFamily>)_families).GetEnumerator();

    public override void Initialize(IFontManagerImpl fontManager) => _impl = fontManager;

    public override bool TryGetGlyphTypeface(string familyName, FontStyle style, FontWeight weight, FontStretch stretch, [NotNullWhen(true)] out IGlyphTypeface? glyphTypeface)
    {
        glyphTypeface = null;
        if (_impl == null || !string.Equals(familyName, FamilyName, StringComparison.OrdinalIgnoreCase))
            return false;

        int w = (int)weight;
        int bucket = w switch
        {
            < 450 => 400,
            < 550 => 500,
            < 650 => 600,
            _ => 700,
        };

        glyphTypeface = LoadBucket(bucket);
        if (glyphTypeface != null) return true;

        // 目标字重文件缺失时依次向相邻字重回退，保证中文永不丢字
        foreach (var (fallbackW, _) in WeightFiles.OrderBy(f => Math.Abs(f.Weight - bucket)))
        {
            glyphTypeface = LoadBucket(fallbackW);
            if (glyphTypeface != null) return true;
        }
        return false;
    }

    private IGlyphTypeface? LoadBucket(int bucket)
    {
        if (_loaded.TryGetValue(bucket, out var hit)) return hit;
        lock (_loadLock)
        {
            if (_loaded.TryGetValue(bucket, out hit)) return hit;
            IGlyphTypeface? created = null;
            try
            {
                string file = WeightFiles.First(f => f.Weight == bucket).File;
                string path = Path.Combine(_dir, file);
                if (File.Exists(path))
                {
                    SKTypeface? skTf = LoadNativeTypeface(path);
                    if (skTf != null)
                    {
                        created = CreateGlyphTypefaceImpl(skTf, FontSimulations.None);
                        if (created == null) skTf.Dispose();
                    }
                }
            }
            catch { created = null; }
            _loaded[bucket] = created;
            return created;
        }
    }

    /// <summary>优先原生 mmap 文件加载（零托管流与堆副本），路径编码异常时回退到字节副本 → SKData（仍无 SKManagedStream）。</summary>
    private static SKTypeface? LoadNativeTypeface(string path)
    {
        try
        {
            var tf = SKTypeface.FromFile(path);
            if (tf != null) return tf;
        }
        catch { }

        try
        {
            byte[] bytes = File.ReadAllBytes(path);
            if (bytes.Length == 0) return null;
            using var data = SKData.CreateCopy(bytes);
            if (data == null) return null;
            return SKTypeface.FromData(data);
        }
        catch
        {
            return null;
        }
    }

    // 与 Avalonia.Skia.FontManagerImpl.TryCreateGlyphTypeface 构造一致，避免经过 SKManagedStream 回调
    private static readonly ConstructorInfo? GlyphTypefaceImplCtor = typeof(SkiaPlatform).Assembly
        .GetType("Avalonia.Skia.GlyphTypefaceImpl")
        ?.GetConstructor([typeof(SKTypeface), typeof(FontSimulations)]);

    private static IGlyphTypeface? CreateGlyphTypefaceImpl(SKTypeface typeface, FontSimulations simulations)
    {
        if (GlyphTypefaceImplCtor == null) return null;
        return GlyphTypefaceImplCtor.Invoke([typeface, simulations]) as IGlyphTypeface;
    }

    public void Dispose()
    {
        foreach (var g in _loaded.Values)
        {
            try { g?.Dispose(); } catch { }
        }
        _loaded.Clear();
    }
}

