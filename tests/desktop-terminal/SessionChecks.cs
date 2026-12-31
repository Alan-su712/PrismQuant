using System.Reflection;
using System.Text.Json;
using Avalonia.Controls;
using Avalonia.VisualTree;
using PrismQuantDesktop.Dialogs;
using PrismQuantDesktop;
using PrismQuantDesktop.Controls;
using PrismQuantDesktop.Services;

internal static partial class TerminalCheck
{
    private static void CheckPortal(PrismApiClient api, Offline offline)
    {
        DesktopPaths.WriteJsonAtomic("desktop_prefs.json", new { remember_username = false });
        var payload = """{"ok":true,"enabled":true,"authenticated":false}""";
        offline.ChannelResponse = _ => Task.FromResult(payload);
        LoginWindow Open(bool locked)
        {
            var login = new LoginWindow(api, true, manualLock: locked)
            {
                ShowActivated = false, ShowInTaskbar = false,
            };
            login.Show();
            Pump(180);
            return login;
        }
        var savedAction = offline.ActionResponse;
        try
        {
            var portal = Open(false);
            Check(!portal.Authenticated && portal.GetVisualDescendants().OfType<TextBox>().Count() == 2,
                "普通登录提供了服务端不处理的验证方式");
            Check(!portal.GetVisualDescendants().OfType<TextBlock>().Any(txt => txt.Text?.Contains("MFA") == true),
                "登录界面宣称使用未验证的二次认证");
            Click(Get<Button>(portal, "_submitBtn"));
            Pump(80);
            Check(Get<TextBlock>(portal, "_errTxt").IsVisible && !portal.Authenticated, "空输入仍能通过登录");
            portal.Close();
            payload = """{"ok":true,"enabled":true,"authenticated":false,"totp_enrolled":true,"login_mfa_required":false}""";
            var enrolled = Open(false);
            var factor = Get<TextBox>(enrolled, "_code");
            var forgot = Get<Button>(enrolled, "_forgot");
            Check(forgot.IsEffectivelyVisible && !factor.IsEffectivelyVisible, "普通登录仍展示动态码");
            string route = "";
            bool valid = false;
            offline.ActionResponse = (path, data) =>
            {
                route = path;
                valid = data.TryGetProperty("username", out _) && (path == "/api/auth/login"
                    ? data.TryGetProperty("password", out _) && !data.TryGetProperty("totp_code", out _)
                    : data.TryGetProperty("new_password", out _) && data.TryGetProperty("totp_code", out var code)
                        && code.GetString()?.Length == 6 && !data.TryGetProperty("password", out _));
                return new(System.Net.HttpStatusCode.Forbidden) { Content = new StringContent("{}") };
            };
            var pass = Get<TextBox>(enrolled, "_passBox");
            var confirm = Get<TextBox>(enrolled, "_confirm");
            Get<TextBox>(enrolled, "_userBox").Text = "offline";
            pass.Text = Guid.NewGuid().ToString();
            payload = payload.Replace("\"login_mfa_required\":false", "\"login_mfa_required\":true");
            Click(Get<Button>(enrolled, "_submitBtn"));
            Pump(100);
            Check(route == "" && forgot.IsEffectivelyVisible, "旧引擎仍尝试提交并消耗登录次数");
            payload = payload.Replace("\"login_mfa_required\":true", "\"login_mfa_required\":false");
            Click(Get<Button>(enrolled, "_submitBtn"));
            Pump(100);
            Check(valid && route == "/api/auth/login", "普通登录未按账号密码提交");
            Click(forgot);
            Pump(100);
            Check(factor.IsEffectivelyVisible && factor.PasswordChar != '\0' && factor.MaxLength == 6, "找回密码未保护动态码");
            pass.Text = confirm.Text = Guid.NewGuid().ToString();
            factor.Text = new string('0', 5);
            Click(Get<Button>(enrolled, "_submitBtn"));
            Pump(100);
            Check(route == "/api/auth/login" && !enrolled.Authenticated, "不完整的动态码仍可重置");
            factor.Text = new string('0', 6);
            Click(Get<Button>(enrolled, "_submitBtn"));
            Pump(100);
            Check(valid && route == "/api/auth/reset-totp" && !enrolled.Authenticated && string.IsNullOrEmpty(factor.Text),
                "重置请求、拒绝或动态码清理异常");
            factor.Text = new string('0', 6);
            Click(forgot);
            Check(string.IsNullOrEmpty(factor.Text) && !factor.IsEffectivelyVisible, "返回登录仍保留动态码");
            enrolled.Close();
            payload = """{"ok":true,"enabled":false,"authenticated":true}""";
            var curtain = Open(true);
            var resume = Get<Button>(curtain, "_submitBtn");
            Check(!curtain.Authenticated && curtain.IsVisible && resume.Content as string == "继续进入" &&
                !Get<TextBox>(curtain, "_passBox").IsEffectivelyVisible, "手动锁屏时免密节点自动返回账户或仍要求输入密码");
            payload = """{"ok":true,"enabled":true,"authenticated":false}""";
            Click(resume);
            Pump(120);
            Check(!curtain.Authenticated, "节点改为需要密码后，仍按先前免密状态解锁");
            if (curtain.IsVisible) curtain.Close();
        }
        finally { offline.ChannelResponse = null; offline.ActionResponse = savedAction; }
    }

    private static void CheckWorkspaceLifetime(MainWindow shell, ContentControl view, Offline offline)
    {
        var host = Get<WorkstationHost>(shell, "_host");
        var views = Get<Dictionary<string, IWorkstationView>>(shell, "_views");
        int Subscribers(string name) =>
            (typeof(WorkstationHost).GetField(name, Private)!.GetValue(host) as Delegate)?.GetInvocationList().Length ?? 0;
        Check(Subscribers("PrivacyMaskChanged") <= views.Count + 2,
            "已经退出缓存的页面仍然订阅账户遮罩");
        Check(Subscribers("AccountChanged") <= views.Count + 2, "已经退出缓存的页面仍然订阅账户切换");
        var detached = new MiniTickerWindow(() => { }, (_, _) => { }) { Topmost = false, ShowActivated = false };
        Set(shell, "_miniTicker", detached);
        detached.Show();
        Get<TextBlock>(detached, "_eqTxt").Text = "50000";
        Get<TextBlock>(shell, "_tickerEquityTxt").Text = "50000";
        Call(shell, "SuspendWorkspace");
        Pump(60);
        Check(!detached.IsVisible && !Get<TextBlock>(shell, "_tickerEquityTxt").Text!.Contains("50000"),
            "锁屏后仍有可见的账户余额");
        Check(views.Count == 0 && view.Content is not IWorkstationView &&
            Subscribers("PrivacyMaskChanged") == 2 && Subscribers("AccountChanged") == 2,
            "锁屏后仍保留原会话的页面或事件");
        var login = typeof(MainWindow).GetMethod("SessionAllowed", BindingFlags.Static | BindingFlags.NonPublic)!;
        bool Allowed(string body)
        {
            using var doc = JsonDocument.Parse(body);
            return (bool)login.Invoke(null, [doc.RootElement])!;
        }
        Check(Allowed("""{"ok":true,"enabled":true,"authenticated":true}""") &&
            Allowed("""{"ok":true,"enabled":false,"authenticated":true}"""), "可信登录回执被拒绝");
        Check(!Allowed("{}") && !Allowed("""{"ok":false,"enabled":false}""") &&
            !Allowed("""{"ok":true,"enabled":true,"authenticated":"true"}""") &&
            !Allowed("""{"ok":true,"enabled":true,"authenticated":false}"""), "无效登录回执被允许访问工作区");
        offline.ChannelResponse = uri => Task.FromResult(uri.AbsolutePath == "/api/settings"
            ? """{"config":{"venue":"futu","crypto_venue":"Bybit"}}""" : "{}");
        try
        {
            Finish((Task)Call(shell, "SyncInitialVenueConfigAsync")!);
            Check(host.ActiveTradfiVenue == "moomoo" && host.ActiveCryptoVenue == "bybit", "首刷前未正确识别券商别名和交易所");
        }
        finally { offline.ChannelResponse = null; }
    }
}
