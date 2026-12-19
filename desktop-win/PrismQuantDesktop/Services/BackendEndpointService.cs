using System.Text.Json;

namespace PrismQuantDesktop.Services;

public sealed record BackendProfile(
    string Id,
    string Name,
    string BaseUrl,
    bool IsLocalManaged,
    string ProxyUrl = "");

/// <summary>
/// 机构级后端连接档案与代理路由器：
/// 支持本机托管 (127.0.0.1:8770)、自定义本机端口、以及远程云端执行节点 (deploy/cloud-executor) 一键切换；
/// 同时维护桌面端直连 WebSocket 行情流所用的代理 URL。
/// </summary>
public static class BackendEndpointService
{
    private const string ConfigFileName = "desktop_endpoints.json";
    private const string DefaultLocalUrl = "http://127.0.0.1:8770";

    private sealed class EndpointStoreDto
    {
        public string ActiveId { get; set; } = "local-default";
        public string ProxyUrl { get; set; } = "";
        public List<BackendProfile> Profiles { get; set; } = [];
    }

    private static readonly object Gate = new();
    private static EndpointStoreDto? _store;

    public static event Action<BackendProfile>? EndpointChanged;

    public static BackendProfile ActiveProfile
    {
        get
        {
            lock (Gate)
            {
                EnsureLoadedLocked();
                var hit = _store!.Profiles.FirstOrDefault(p => string.Equals(p.Id, _store.ActiveId, StringComparison.OrdinalIgnoreCase));
                return hit ?? _store.Profiles[0];
            }
        }
    }

    public static string CurrentBaseUrl => NormalizeUrl(ActiveProfile.BaseUrl);
    public static Uri CurrentUri => new(CurrentBaseUrl);
    public static bool IsLocalManaged => ActiveProfile.IsLocalManaged && IsLoopbackHost(CurrentUri.Host);
    public static string Host => CurrentUri.Host;
    public static int Port => CurrentUri.Port;

    public static string ProxyUrl
    {
        get
        {
            lock (Gate)
            {
                EnsureLoadedLocked();
                if (!string.IsNullOrWhiteSpace(ActiveProfile.ProxyUrl)) return ActiveProfile.ProxyUrl.Trim();
                if (!string.IsNullOrWhiteSpace(_store!.ProxyUrl)) return _store.ProxyUrl.Trim();
                string envProxy = Environment.GetEnvironmentVariable("HTTPS_PROXY")
                    ?? Environment.GetEnvironmentVariable("HTTP_PROXY")
                    ?? Environment.GetEnvironmentVariable("ALL_PROXY")
                    ?? "";
                return envProxy.Trim();
            }
        }
    }

    public static IReadOnlyList<BackendProfile> GetProfiles()
    {
        lock (Gate)
        {
            EnsureLoadedLocked();
            return _store!.Profiles.ToList();
        }
    }

    public static void SetActiveEndpoint(string baseUrl, string? name = null, bool? isLocalManaged = null, string? proxyUrl = null)
    {
        string norm = NormalizeUrl(baseUrl);
        var uri = new Uri(norm);
        bool local = isLocalManaged ?? IsLoopbackHost(uri.Host);
        BackendProfile chosen;
        lock (Gate)
        {
            EnsureLoadedLocked();
            var existing = _store!.Profiles.FirstOrDefault(p => string.Equals(NormalizeUrl(p.BaseUrl), norm, StringComparison.OrdinalIgnoreCase));
            if (existing != null)
            {
                int idx = _store.Profiles.IndexOf(existing);
                chosen = existing with
                {
                    Name = string.IsNullOrWhiteSpace(name) ? existing.Name : name.Trim(),
                    IsLocalManaged = local,
                    ProxyUrl = proxyUrl ?? existing.ProxyUrl,
                };
                _store.Profiles[idx] = chosen;
            }
            else
            {
                chosen = new BackendProfile(
                    Id: local ? $"local-{uri.Port}" : $"remote-{Guid.NewGuid():N}"[..14],
                    Name: string.IsNullOrWhiteSpace(name) ? (local ? $"本地引擎 ({uri.Host}:{uri.Port})" : $"远程节点 ({uri.Host}:{uri.Port})") : name.Trim(),
                    BaseUrl: norm,
                    IsLocalManaged: local,
                    ProxyUrl: proxyUrl ?? "");
                _store.Profiles.Add(chosen);
            }
            _store.ActiveId = chosen.Id;
            if (proxyUrl != null) _store.ProxyUrl = proxyUrl.Trim();
            SaveLocked();
        }
        EndpointChanged?.Invoke(chosen);
    }

    public static void SetProxyUrl(string? proxyUrl)
    {
        lock (Gate)
        {
            EnsureLoadedLocked();
            _store!.ProxyUrl = (proxyUrl ?? "").Trim();
            SaveLocked();
        }
    }

    public static void SelectProfile(string id)
    {
        BackendProfile? chosen;
        lock (Gate)
        {
            EnsureLoadedLocked();
            chosen = _store!.Profiles.FirstOrDefault(p => string.Equals(p.Id, id, StringComparison.OrdinalIgnoreCase));
            if (chosen == null) return;
            _store.ActiveId = chosen.Id;
            SaveLocked();
        }
        EndpointChanged?.Invoke(chosen);
    }

    public static string NormalizeUrl(string? raw)
    {
        string s = (raw ?? "").Trim().TrimEnd('/');
        if (string.IsNullOrEmpty(s)) return DefaultLocalUrl;
        if (!s.StartsWith("http://", StringComparison.OrdinalIgnoreCase) && !s.StartsWith("https://", StringComparison.OrdinalIgnoreCase))
            s = "http://" + s;
        return Uri.TryCreate(s, UriKind.Absolute, out var u) ? u.GetLeftPart(UriPartial.Authority) : DefaultLocalUrl;
    }

    public static bool IsLoopbackHost(string host)
    {
        string h = (host ?? "").Trim().ToLowerInvariant();
        return h is "127.0.0.1" or "localhost" or "::1";
    }

    private static void EnsureLoadedLocked()
    {
        if (_store != null) return;
        string? envUrl = Environment.GetEnvironmentVariable("PRISMQUANT_API_URL");
        var loaded = DesktopPaths.ReadJson<EndpointStoreDto>(ConfigFileName);
        if (loaded != null && loaded.Profiles is { Count: > 0 })
        {
            _store = loaded;
        }
        else
        {
            _store = new EndpointStoreDto
            {
                ActiveId = "local-default",
                Profiles =
                [
                    new BackendProfile("local-default", "本机量化引擎 (127.0.0.1:8770)", DefaultLocalUrl, IsLocalManaged: true),
                ],
            };
        }

        if (!string.IsNullOrWhiteSpace(envUrl))
        {
            string norm = NormalizeUrl(envUrl);
            var existing = _store.Profiles.FirstOrDefault(p => string.Equals(NormalizeUrl(p.BaseUrl), norm, StringComparison.OrdinalIgnoreCase));
            if (existing == null)
            {
                var u = new Uri(norm);
                existing = new BackendProfile("env-override", $"环境变量节点 ({u.Host}:{u.Port})", norm, IsLoopbackHost(u.Host));
                _store.Profiles.Add(existing);
            }
            _store.ActiveId = existing.Id;
        }
    }

    private static void SaveLocked()
    {
        if (_store != null)
            DesktopPaths.WriteJsonAtomic(ConfigFileName, _store, indented: true);
    }
}
