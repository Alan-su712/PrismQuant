using System.IO;
using System.Text.Json;

namespace PrismQuantDesktop.Services;

public sealed class OobePreferences
{
    public bool Completed { get; set; }
    public int OobeVersion { get; set; } = 2;
    /// <summary>novice | trader | engineer</summary>
    public string Persona { get; set; } = "novice";
    /// <summary>home | market | engine | research</summary>
    public string DefaultWorkspace { get; set; } = "home";
    [System.Text.Json.Serialization.JsonIgnore]
    public string StartupMode => Completed && OobeVersion >= 3 && Persona == "novice" ? "novice" : "dev";
    public string StrategyFilter { get; set; } = "all";
    public string Market { get; set; } = "tradfi-broker";
    public bool ThemeDark { get; set; } = true;
    public string Language { get; set; } = "zh-CN";
    public string CompletedAtUtc { get; set; } = string.Empty;
}

public sealed record EmbeddedEngineInfo(
    bool IsBundled,
    string PythonVersion,
    string PackageVersion,
    string PythonExePath,
    string Summary);

public sealed record FirstRunEvaluation(
    bool ShouldShowOobe,
    bool HasAdminPasswordProtection,
    EmbeddedEngineInfo EngineInfo,
    OobePreferences SavedPrefs,
    string Reason);

/// <summary>
/// 纯新手出厂引导 (OOBE) 探测器：
/// - 持久化 %LocalAppData%\PrismQuant\config\desktop_oobe.json（便携模式自动落 user_data\config）
/// - 严格遵守安全底线：若本地 dashboard_auth.json 已开启密码保护或 .pq_admin_seal.json 存在，绝不绕过登录门禁
/// - 读取兄弟会话集成的 {BaseDir}\engine\PRISMQUANT_EMBEDDED.json 一体机元数据
/// </summary>
public static class FirstRunDetector
{
    public const string OobeFileName = "desktop_oobe.json";

    public static OobePreferences LoadPreferences()
    {
        return DesktopPaths.ReadJson<OobePreferences>(OobeFileName) ?? new OobePreferences();
    }

    public static void SaveCompleted(OobePreferences prefs)
    {
        prefs.Completed = true;
        prefs.OobeVersion = 3;
        if (string.IsNullOrWhiteSpace(prefs.CompletedAtUtc))
            prefs.CompletedAtUtc = DateTime.UtcNow.ToString("O");
        DesktopPaths.WriteJsonAtomic(OobeFileName, prefs, indented: true);
    }

    public static void ResetForReplay()
    {
        var cur = LoadPreferences();
        cur.Completed = false;
        DesktopPaths.WriteJsonAtomic(OobeFileName, cur, indented: true);
    }

    public static EmbeddedEngineInfo DetectEmbeddedEngine()
    {
        try
        {
            string engineDir = Path.Combine(AppContext.BaseDirectory, "engine");
            string pyExe = Path.Combine(engineDir, "python.exe");
            string manifestPath = Path.Combine(engineDir, "PRISMQUANT_EMBEDDED.json");

            if (File.Exists(pyExe))
            {
                string pyVer = "3.12";
                string pkgVer = "0.42.0";
                if (File.Exists(manifestPath))
                {
                    try
                    {
                        using var doc = JsonDocument.Parse(File.ReadAllText(manifestPath));
                        var root = doc.RootElement;
                        if (root.TryGetProperty("python_version", out var pv) && pv.ValueKind == JsonValueKind.String)
                            pyVer = pv.GetString() ?? pyVer;
                        if (root.TryGetProperty("package_version", out var kv) && kv.ValueKind == JsonValueKind.String)
                            pkgVer = kv.GetString() ?? pkgVer;
                        else if (root.TryGetProperty("version", out var v2) && v2.ValueKind == JsonValueKind.String)
                            pkgVer = v2.GetString() ?? pkgVer;
                    }
                    catch { }
                }
                return new EmbeddedEngineInfo(
                    true,
                    pyVer,
                    pkgVer,
                    pyExe,
                    $"内置一体机量化引擎已就绪 (Python {pyVer} · PrismQuant {pkgVer})");
            }
        }
        catch { }

        return new EmbeddedEngineInfo(
            false,
            "local-venv",
            "0.42.0",
            string.Empty,
            "检测到本地开发/独立 Python 引擎环境（自动守护拉起）");
    }

    /// <summary>
    /// 在不依赖后端 HTTP 在线的情况下，提前扫描本地磁盘判断是否已启用管理员密码保护。
    /// </summary>
    public static bool HasLocalAdminProtectionEnabled()
    {
        try
        {
            var dirs = new List<string>
            {
                Path.Combine(DesktopPaths.DataRoot, "runtime", "quant_system"),
                Path.Combine(DesktopPaths.DataRoot, "runtime"),
            };

            string? repo = TryLocateRepoRoot();
            if (!string.IsNullOrEmpty(repo))
            {
                dirs.Add(Path.Combine(repo, ".runtime", "quant_system"));
                dirs.Add(Path.Combine(repo, ".runtime"));
            }

            foreach (string dir in dirs.Distinct(StringComparer.OrdinalIgnoreCase))
            {
                if (!Directory.Exists(dir)) continue;

                // 防篡改封条存在即强制走安全登录校验
                string sealPath = Path.Combine(dir, ".pq_admin_seal.json");
                if (File.Exists(sealPath))
                {
                    try
                    {
                        using var doc = JsonDocument.Parse(File.ReadAllText(sealPath));
                        if (doc.RootElement.TryGetProperty("enrolled", out var en) && en.ValueKind == JsonValueKind.True)
                            return true;
                    }
                    catch
                    {
                        return true;
                    }
                }

                string authPath = Path.Combine(dir, "dashboard_auth.json");
                if (File.Exists(authPath))
                {
                    try
                    {
                        using var doc = JsonDocument.Parse(File.ReadAllText(authPath));
                        if (doc.RootElement.TryGetProperty("enabled", out var en) && en.ValueKind == JsonValueKind.True)
                            return true;
                    }
                    catch { }
                }
            }
        }
        catch { }
        return false;
    }

    public static FirstRunEvaluation Evaluate(bool? serverAuthEnabled = null, bool? serverOnboardingCompleted = null)
    {
        var prefs = LoadPreferences();
        var engine = DetectEmbeddedEngine();
        bool localAuthOn = HasLocalAdminProtectionEnabled();
        bool authProtected = serverAuthEnabled == true || localAuthOn;

        // 1. 已启用本地管理员保护的老用户或受保护工作区：绝不跳过登录门禁
        if (authProtected)
        {
            return new FirstRunEvaluation(false, true, engine, prefs, "admin_auth_protected");
        }

        // 2. 已明确完成新版 OOBE
        if (prefs.Completed)
        {
            return new FirstRunEvaluation(false, false, engine, prefs, "oobe_completed");
        }

        // 3. 若服务端已显式标记过旧版 onboarding_completed 且本地已有外观/布局配置文件（老用户升级），可平滑继承免打扰
        bool hasLegacyDesktopConfig =
            File.Exists(DesktopPaths.GetConfigPath("desktop_appearance.json"))
            && serverOnboardingCompleted == true;
        if (hasLegacyDesktopConfig)
        {
            return new FirstRunEvaluation(false, false, engine, prefs, "legacy_existing_user");
        }

        // 4. 全新首次使用：进入纯新手出厂引导 OOBE，而非登录弹窗
        return new FirstRunEvaluation(true, false, engine, prefs, "first_run_fresh_install");
    }

    private static string? TryLocateRepoRoot()
    {
        try
        {
            var cur = new DirectoryInfo(AppContext.BaseDirectory);
            for (int i = 0; i < 6 && cur != null; i++, cur = cur.Parent)
            {
                if (File.Exists(Path.Combine(cur.FullName, "pyproject.toml"))
                    && Directory.Exists(Path.Combine(cur.FullName, "quant_system")))
                    return cur.FullName;
            }
        }
        catch { }
        return null;
    }
}
