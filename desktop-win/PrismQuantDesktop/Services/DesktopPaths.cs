using System.IO;
using System.Text;
using System.Text.Json;

namespace PrismQuantDesktop.Services;

/// <summary>
/// 统一桌面端用户数据目录与原子落盘管理器：
/// - 默认落盘至 %LocalAppData%\PrismQuant\（彻底避免写入 Program Files 无权限报错与污染发布目录）
/// - 若程序同级目录存在 .portable 标记文件则自动切换便携模式
/// - 首次读取自动兼容迁移旧版 AppContext.BaseDirectory 同级 JSON 配置文件
/// - 提供 .tmp -> File.Move(overwrite: true) 原子写入与滚动日志截断保护
/// </summary>
public static class DesktopPaths
{
    private static readonly object LogLock = new();
    private const long MaxLogBytes = 5 * 1024 * 1024;
    private const int MaxLogBackups = 3;

    private static readonly object RootLock = new();
    private static string? _resolvedDataRoot;

    public static bool IsPortableMode =>
        File.Exists(Path.Combine(AppContext.BaseDirectory, ".portable"));

    public static string DataRoot
    {
        get
        {
            if (_resolvedDataRoot != null) return _resolvedDataRoot;
            lock (RootLock)
            {
                if (_resolvedDataRoot != null) return _resolvedDataRoot;
                string[] candidates = IsPortableMode
                    ? [
                        Path.Combine(AppContext.BaseDirectory, "user_data"),
                        Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "PrismQuant"),
                        Path.Combine(Path.GetTempPath(), "PrismQuant"),
                    ]
                    : [
                        Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "PrismQuant"),
                        Path.Combine(AppContext.BaseDirectory, "user_data"),
                        Path.Combine(Path.GetTempPath(), "PrismQuant"),
                    ];
                foreach (string dir in candidates)
                {
                    try
                    {
                        Directory.CreateDirectory(dir);
                        string probe = Path.Combine(dir, $".wprobe_{Environment.ProcessId}");
                        File.WriteAllText(probe, "ok");
                        File.Delete(probe);
                        _resolvedDataRoot = dir;
                        return dir;
                    }
                    catch { }
                }
                _resolvedDataRoot = candidates[0];
                return _resolvedDataRoot;
            }
        }
    }

    public static string ConfigDir => EnsureSubDir("config");
    public static string LogsDir => EnsureSubDir("logs");
    public static string CacheDir => EnsureSubDir("cache");
    public static string ExportsDir => EnsureSubDir("exports");

    private static string EnsureSubDir(string name)
    {
        string dir = Path.Combine(DataRoot, name);
        try { Directory.CreateDirectory(dir); } catch { }
        return dir;
    }

    public static string GetConfigPath(string fileName)
    {
        string target = Path.Combine(ConfigDir, fileName);
        if (!File.Exists(target))
        {
            string legacy = Path.Combine(AppContext.BaseDirectory, fileName);
            if (File.Exists(legacy))
            {
                try
                {
                    Directory.CreateDirectory(ConfigDir);
                    File.Copy(legacy, target, overwrite: false);
                }
                catch { }
            }
        }
        return target;
    }

    public static string? TryReadConfigText(string fileName)
    {
        string target = GetConfigPath(fileName);
        if (File.Exists(target))
        {
            try { return File.ReadAllText(target, Encoding.UTF8); } catch { }
        }
        string legacy = Path.Combine(AppContext.BaseDirectory, fileName);
        if (File.Exists(legacy))
        {
            try { return File.ReadAllText(legacy, Encoding.UTF8); } catch { }
        }
        return null;
    }

    public static T? ReadJson<T>(string fileName)
    {
        string? raw = TryReadConfigText(fileName);
        if (string.IsNullOrWhiteSpace(raw)) return default;
        try { return JsonSerializer.Deserialize<T>(raw); }
        catch { return default; }
    }

    public static void WriteJsonAtomic<T>(string fileName, T value, bool indented = true)
    {
        try
        {
            string target = Path.Combine(ConfigDir, fileName);
            Directory.CreateDirectory(ConfigDir);
            string json = JsonSerializer.Serialize(value, new JsonSerializerOptions { WriteIndented = indented });
            WriteTextAtomic(target, json);
        }
        catch { }
    }

    public static void WriteTextAtomic(string fullPath, string content)
    {
        string? dir = Path.GetDirectoryName(fullPath);
        if (!string.IsNullOrEmpty(dir)) Directory.CreateDirectory(dir);
        string tmp = $"{fullPath}.{Environment.ProcessId}.{Guid.NewGuid():N}.tmp";
        File.WriteAllText(tmp, content, Encoding.UTF8);
        File.Move(tmp, fullPath, overwrite: true);
    }

    public static void AppendRotatingLog(string fileName, string text)
    {
        lock (LogLock)
        {
            try
            {
                Directory.CreateDirectory(LogsDir);
                string path = Path.Combine(LogsDir, fileName);
                if (File.Exists(path))
                {
                    var fi = new FileInfo(path);
                    if (fi.Length >= MaxLogBytes)
                    {
                        for (int i = MaxLogBackups; i >= 1; i--)
                        {
                            string src = i == 1 ? path : $"{path}.{i - 1}";
                            string dst = $"{path}.{i}";
                            if (File.Exists(src))
                            {
                                try { File.Move(src, dst, overwrite: true); } catch { }
                            }
                        }
                    }
                }
                File.AppendAllText(path, text, Encoding.UTF8);
            }
            catch { }
        }
    }
}
