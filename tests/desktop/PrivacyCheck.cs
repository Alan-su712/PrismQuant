using System.Reflection;
using System.Text.Json;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Threading;
using PrismQuantDesktop.Services;
using PrismQuantDesktop.Views;

internal static class PrivacyCheck
{
    private sealed class Offline : HttpMessageHandler
    {
        protected override Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken token)
            => Task.FromResult(new HttpResponseMessage { Content = new StringContent("{}") });
    }

    private sealed class Orders : HttpMessageHandler
    {
        public readonly List<string> Ids = [];
        protected override async Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken token)
        {
            if (request.RequestUri?.AbsolutePath != "/api/terminal/order")
                return new HttpResponseMessage { Content = new StringContent("{}") };
            using var doc = JsonDocument.Parse(await request.Content!.ReadAsStringAsync(token));
            Ids.Add(doc.RootElement.GetStr("client_intent_id"));
            if (Ids.Count == 1) throw new HttpRequestException("模拟丢回执");
            if (Ids.Count == 2) return new HttpResponseMessage(System.Net.HttpStatusCode.Conflict);
            if (Ids.Count == 3) return new HttpResponseMessage(System.Net.HttpStatusCode.Conflict)
                { Content = new StringContent("""{"ok":false,"code":"ORDER_RECONCILED","order_id":"demo"}""") };
            return new HttpResponseMessage { Content = new StringContent("""{"ok":true,"result":{"order_id":"demo","status":"SUBMITTED"}}""") };
        }
    }

    private sealed class Pending : HttpMessageHandler
    {
        public readonly TaskCompletionSource<HttpResponseMessage> First = new(TaskCreationOptions.RunContinuationsAsynchronously);
        public int Calls;

        protected override Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken token)
        {
            if (Interlocked.Increment(ref Calls) == 1) return First.Task.WaitAsync(token);
            return Task.FromResult(new HttpResponseMessage { Content = new StringContent("""{"value":"new"}""") });
        }
    }

    private sealed class Replies(Func<HttpRequestMessage, Task<HttpResponseMessage>> reply) : HttpMessageHandler
    {
        protected override Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken token)
            => reply(request).WaitAsync(token);
    }

    private static PrismApiClient WithReplies(HttpClient http)
    {
        var api = new PrismApiClient();
        typeof(PrismApiClient).GetField("_http", BindingFlags.NonPublic | BindingFlags.Instance)!.SetValue(api, http);
        return api;
    }

    private static HttpResponseMessage Reply(string content = "{}", int status = 200, string? mark = null)
    {
        var reply = new HttpResponseMessage((System.Net.HttpStatusCode)status) { Content = new StringContent(content) };
        if (mark != null) reply.Headers.Add("Set-Cookie", $"sample={mark}; Path=/; HttpOnly");
        return reply;
    }

    private static async Task CheckAuthTransitions()
    {
        const string original = "http://127.0.0.1:18431", next = "http://127.0.0.1:18432";
        const string path = "/api/status";
        var errors = new List<string>();
        void Check(bool ok, string text) { if (!ok) errors.Add(text); }
        string start = BackendEndpointService.CurrentBaseUrl;
        BackendEndpointService.SetActiveEndpoint(original, isLocalManaged: false);
        foreach (string change in new[] { "退出", "退出失败", "拒绝", "切换", "重登", "登录时切换" })
        {
            var delayed = new TaskCompletionSource<HttpResponseMessage>(TaskCreationOptions.RunContinuationsAsynchronously);
            var logout = new TaskCompletionSource<HttpResponseMessage>(TaskCreationOptions.RunContinuationsAsynchronously);
            bool cookie = false, newCookie = false, rejected = false, waiting = false;
            int notices = 0;
            using var http = new HttpClient(new Replies(request =>
            {
                cookie = request.Headers.Contains("Cookie");
                newCookie = cookie && request.Headers.GetValues("Cookie").Single() == "sample=new";
                return request.RequestUri!.AbsolutePath switch
                {
                    "/api/auth/status" => Task.FromResult(Reply("""{"pre_auth_token":"sample"}""")),
                    "/api/auth/login" when waiting => delayed.Task,
                    "/api/auth/login" => Task.FromResult(Reply("""{"ok":true,"csrf_token":"sample"}""", mark: "new")),
                    "/api/auth/logout" => logout.Task,
                    "/api/pending" => delayed.Task,
                    _ => Task.FromResult(Reply(status: rejected ? 401 : 200))
                };
            }));
            var api = WithReplies(http);
            api.OnAuthRequired += () => notices++;
            await api.PostAsync("/api/auth/login");
            await api.GetAsync(path);
            Check(newCookie && api.TryGetCachedGet(path, out _, out _, memoryOnly: true), "本次登录");
            waiting = change == "登录时切换";
            var old = waiting ? api.PostAsync("/api/auth/login") : api.GetAsync("/api/pending");
            if (change.StartsWith("退出"))
            {
                var end = api.PostAsync(change == "退出" ? "/api/auth/logout" : "/api/auth/logout?origin=test");
                Check(newCookie && !api.TryGetCachedGet(path, out _, out _, memoryOnly: true), "退出立即清理");
                logout.SetResult(Reply(status: change == "退出" ? 200 : 503, mark: "expired"));
                await end;
            }
            if (change is "切换" or "登录时切换") BackendEndpointService.SetActiveEndpoint(next, isLocalManaged: false);
            if (change == "拒绝")
            {
                rejected = true;
                await api.GetAsync("/api/background", suppressAuthEvent: true);
                Check(api.AuthRequired && notices == 0, "后台拒绝未清理");
                var denial = await api.GetAsync("/api/private");
                await api.GetAsync("/api/ping");
                rejected = false;
                Check(denial.StatusCode == 401 && api.AuthRequired && notices == 1, "当前拒绝回调");
            }
            if (change == "重登") await api.PostAsync("/api/auth/login?origin=test");
            delayed.SetResult(Reply("""{"ok":true}""", mark: "old"));
            Check(!(await old).Ok && !api.TryGetCachedGet(path, out _, out _, memoryOnly: true), change + "迟到响应");
            await api.GetAsync("/api/ping");
            Check(change == "重登" ? newCookie : !cookie, change + "会话隔离");
            BackendEndpointService.SetActiveEndpoint(original, isLocalManaged: false);
            Check(!api.AuthRequired, "同主机换端不继承登录标志");
            await api.GetAsync("/api/ping");
            Check(!cookie, "返回原端口不复活旧会话");
        }
        foreach (string code in new[] { "", "USER_BLOCKED", "CSRF_INVALID" })
        {
            int posts = 0;
            using var http = new HttpClient(new Replies(req => Task.FromResult(req.Method == HttpMethod.Get
                ? Reply("""{"csrf_token":"sample"}""")
                : ++posts == 1 ? Reply(JsonSerializer.Serialize(new { code }), 403) : Reply())));
            var result = await WithReplies(http).PostAsync("/api/terminal/order-preview");
            Check(code == "CSRF_INVALID" ? posts == 2 && result.Ok : posts == 1 && !result.Ok, "拒绝原因与重试");
        }
        foreach (string route in new[] { "/api/execution-mode", "/api/settings?source=ui", "/api/autopilot/control",
                                         "/api/resume", "/api/terminal/order", "/api/prediction/paper-bet" })
        {
            int posts = 0;
            using var http = new HttpClient(new Replies(req => Task.FromResult(req.Method == HttpMethod.Get
                ? Reply("""{"csrf_token":"sample"}""")
                : ++posts == 1 ? Reply("""{"code":"CSRF_INVALID"}""", 403) : Reply())));
            var result = await WithReplies(http).PostAsync(route, new { expected = new { execution_mode = "paper" } });
            Check(posts == 1 && !result.Ok && result.StatusCode == 403, "变更被自动重发 " + route);
        }
        BackendEndpointService.SetActiveEndpoint(start);
        if (errors.Count > 0) throw new InvalidOperationException("登录边界 " + string.Join("、", errors.Distinct()));
    }

    private static async Task CheckOrderIdentity()
    {
        string start = BackendEndpointService.CurrentBaseUrl;
        const string path = "/api/terminal/order";
        var ids = new List<string>();
        int response = 200;
        string content = "{}";
        using var http = new HttpClient(new Replies(async req =>
        {
            if (req.Method == HttpMethod.Get) return Reply("""{"csrf_token":"sample"}""");
            using var doc = JsonDocument.Parse(await req.Content!.ReadAsStringAsync());
            ids.Add(doc.RootElement.GetStr("client_intent_id"));
            return Reply(content, response);
        }));
        var api = WithReplies(http);
        var order = new { mode = "live", market = "tradfi", symbol = "SPY", side = "BUY", order_type = "limit", amount = 1, limit_price = 5 };
        foreach (string field in new[] { "symbol", "side", "client_intent_id", "venue", "product_type", "mode", "limit_price" })
        {
            var result = new Dictionary<string, string> { ["status"] = "SUBMITTED", ["order_id"] = "demo", [field] = "other" };
            content = JsonSerializer.Serialize(new { ok = true, result });
            if ((await api.PostAsync(path, order)).Ok) throw new InvalidOperationException("冲突回执误认成功 " + field);
        }
        content = """{"ok":true,"status":"REJECTED","result":{"order_id":"demo","status":"SUBMITTED"}}""";
        if ((await api.PostAsync(path, order)).Ok) throw new InvalidOperationException("冲突状态误认成功");
        content = """{"code":"ORDER_RECONCILED","order_id":"demo","symbol":"QQQ"}""";
        response = 409;
        await api.PostAsync(path + "?origin=test", order);
        await api.PostAsync(path, order);
        if (ids.Distinct().Count() != 1) throw new InvalidOperationException("冲突回执释放编号");
        BackendEndpointService.SetActiveEndpoint("http://127.0.0.1:18434", isLocalManaged: false);
        await api.PostAsync(path, order);
        if (ids[^1] == ids[0]) throw new InvalidOperationException("跨端沿用编号");
        BackendEndpointService.SetActiveEndpoint(start);
        content = """{"ok":true,"result":{"order_id":"demo","status":"SUBMITTED","venue":"schwab"}}""";
        response = 200;
        if (!(await api.PostAsync(path, order)).Ok || ids[^1] != ids[0]) throw new InvalidOperationException("原端重试丢失编号");
        // 旧格式没有节点归属，必须原地保留，禁止作为新委托发出。
        var bytes = JsonSerializer.SerializeToUtf8Bytes(new object?[] { "tradfi", "SPY", "BUY", "limit", null, 1, 5 });
        string old = Path.Combine(DesktopPaths.DataRoot, "pending-orders", Convert.ToHexString(System.Security.Cryptography.SHA256.HashData(bytes)));
        var legacy = Guid.NewGuid().ToByteArray();
        File.WriteAllBytes(old, legacy);
        int count = ids.Count;
        try
        {
            var reply = await api.PostAsync(path, order);
            if (reply.Ok || ids.Count != count || !legacy.SequenceEqual(File.ReadAllBytes(old)))
                throw new InvalidOperationException("旧版未决编号被重发");
        }
        finally { File.Delete(old); }
    }

    private static async Task CheckSessionIsolation()
    {
        static void Clear() => typeof(DesktopCacheService)
            .GetMethod("ClearSession", BindingFlags.Static | BindingFlags.NonPublic)!.Invoke(null, null);

        var errors = new List<string>();
        foreach (string change in new[] { "锁屏", "切换节点", "会话更换", "迟到拒绝", "鉴权后换端", "同会话" })
        {
            Clear();
            var api = new PrismApiClient();
            var pending = new Pending();
            using var http = new HttpClient(pending);
            typeof(PrismApiClient).GetField("_http", BindingFlags.NonPublic | BindingFlags.Instance)!.SetValue(api, http);
            string original = api.BaseUrl;
            const string path = "/api/status?venue=tradfi";
            bool notified = false;
            api.OnAuthRequired += () => notified = true;
            var first = change == "鉴权后换端" ? api.PostAsync("/api/settings", new { }) : api.GetAsync(path);
            if (change is "切换节点" or "鉴权后换端")
                BackendEndpointService.SetActiveEndpoint("http://127.0.0.1:18420");
            if (change != "同会话") Clear();
            var second = change is "会话更换" or "同会话" ? api.GetAsync(path) : null;
            pending.First.SetResult(new HttpResponseMessage(change == "迟到拒绝"
                ? System.Net.HttpStatusCode.Unauthorized : System.Net.HttpStatusCode.OK)
                { Content = new StringContent("""{"value":"old"}""") });
            var old = await first;
            var next = second is null ? null : await second;
            bool cached = api.TryGetCachedGet(path, out var data, out _, memoryOnly: true);
            bool valid = change switch
            {
                "同会话" => old.Ok && next?.Ok == true && pending.Calls == 1 && cached && data.GetStr("value") == "old",
                "会话更换" => !old.Ok && next?.Ok == true && pending.Calls == 2 && cached && data.GetStr("value") == "new",
                "迟到拒绝" => !notified && !api.AuthRequired && !cached,
                _ => !old.Ok && pending.Calls == 1 && !cached && old.Data.ValueKind == JsonValueKind.Undefined,
            };
            if (!valid) errors.Add(change);
            if (api.BaseUrl != original) BackendEndpointService.SetActiveEndpoint(original);
        }
        Clear();
        if (errors.Count > 0) throw new InvalidOperationException("会话隔离未通过 " + string.Join("、", errors));
    }

    private static void CheckMarketRouting()
    {
        var method = typeof(PrismApiClient).GetMethod("TryMapRustRoute", BindingFlags.NonPublic | BindingFlags.Static)!;
        bool Mapped(string path) => (bool)method.Invoke(null, [path, null, null, null])!;
        foreach (string path in new[] { "/api/terminal/book-trades?market=crypto", "/api/terminal/klines?market=crypto",
            "/api/realtime/mtm?domain=crypto" })
        {
            if (!Mapped(path)) throw new InvalidOperationException("默认行情路径被意外移除");
            foreach (string field in new[] { "venue=okx", "broker=bybit", "product_type=perpetual", "%76enue=bitget" })
                if (Mapped(path + "&" + field))
                    throw new InvalidOperationException("指定渠道的请求被改送至固定行情源");
        }
    }

    private static void CheckOrderRetry()
    {
        var orders = new Orders();
        using var http = new HttpClient(orders);
        for (int i = 0; i < 4; i++)
        {
            var api = new PrismApiClient();
            typeof(PrismApiClient).GetField("_http", BindingFlags.NonPublic | BindingFlags.Instance)!.SetValue(api, http);
            api.PostAsync("/api/terminal/order", new { mode = "live", symbol = "SPY", side = "BUY", amount = 10 })
                .GetAwaiter().GetResult();
        }
        var ids = orders.Ids;
        if (ids.Count != 4 || ids.Any(string.IsNullOrEmpty) || ids[0] != ids[1] || ids[1] != ids[2] || ids[2] == ids[3])
            throw new InvalidOperationException("桌面实盘委托重试编号不稳定");
    }

    private static void CheckMarketIsolation(bool crypto)
    {
        // 只加载首页控件。心跳使用内存应答，禁用外部延迟探测和定时刷新。
        const BindingFlags flags = BindingFlags.NonPublic | BindingFlags.Instance;
        var host = Activator.CreateInstance<WorkstationHost>();
        var api = new PrismApiClient();
        using var http = new HttpClient(new Offline());
        typeof(PrismApiClient).GetField("_http", flags)!.SetValue(api, http);
        typeof(WorkstationHost).GetProperty(nameof(WorkstationHost.Api))!.SetValue(host, api);
        typeof(WorkstationHost).GetProperty(nameof(WorkstationHost.GetIsDark))!.SetValue(host, (Func<bool>)(() => false));
        var view = new HomeView(host);
        FieldInfo Field(string name) => typeof(HomeView).GetField(name, flags)!;
        void Switch(bool target) => typeof(HomeView).GetMethod("SwitchMarketInstant", flags)!.Invoke(view, [target]);
        string? Read(string name) => ((TextBlock)Field(name).GetValue(view)!).Text;
        if (typeof(WorkstationHost).GetProperty("PublicStreamsEnabled", flags)?.GetValue(host) is not false)
            throw new InvalidOperationException("隐私测试未确认外部行情探测关闭");
        Field("_lastNetRefreshUtc").SetValue(view, DateTime.MaxValue);
        Field("_homeHydratedOnce").SetValue(view, true);
        Field("_isCryptoMode").SetValue(view, !crypto);
        var source = JsonSerializer.SerializeToElement(new { status = new { equity = 123, cash = 45 } });
        Field(crypto ? "_lastCryptoStatus" : "_lastTradfiStatus").SetValue(view, source);
        Switch(crypto);
        if (Read("_txtEquity")?.Contains("123") != true || Read("_txtCash")?.Contains("45") != true)
            throw new InvalidOperationException("原市场缓存未显示");
        Switch(!crypto);
        if (Read("_txtEquity") != "--" || Read("_txtCash") != "--")
            throw new InvalidOperationException("无数据的市场仍显示上一市场的账户");
        host.TogglePrivacyMask();
        if (Read("_txtEquity") != "••••••") throw new InvalidOperationException("遮罩失效");
        host.TogglePrivacyMask();
        if (Read("_txtEquity") != "--") throw new InvalidOperationException("解除隐匿后跨市场串用余额");
        Switch(crypto);
        if (Read("_txtEquity")?.Contains("123") != true)
            throw new InvalidOperationException("切回原市场无法恢复其余额");
    }

    [STAThread]
    private static int Main()
    {
        // 只运行界面调度器，不启动交易工作站或连接后台。
        typeof(DesktopPaths).GetField("_resolvedDataRoot", BindingFlags.NonPublic | BindingFlags.Static)!
            .SetValue(null, Path.Combine(AppContext.BaseDirectory, "test-data"));
        CheckOrderRetry();
        try
        {
            CheckMarketRouting();
            CheckSessionIsolation().GetAwaiter().GetResult();
            CheckAuthTransitions().GetAwaiter().GetResult();
            CheckOrderIdentity().GetAwaiter().GetResult();
        }
        catch (InvalidOperationException ex)
        {
            Console.Error.WriteLine("失败 · " + ex.Message);
            return 1;
        }
        AppBuilder.Configure<Application>().UsePlatformDetect().SetupWithoutStarting();
        var balance = new TextBlock();
        var control = new TextBlock();
        foreach (var label in new[] { balance, control })
        {
            MotionEngine.AnimateNumericValue(label, 1, _ => "初始值");
            MotionEngine.AnimateNumericValue(label, 2, _ => "模拟余额");
        }
        MotionEngine.PlayPrivacyMaskMorph(balance);
        balance.Text = "••••••";
        bool exposed = false;
        balance.PropertyChanged += (_, e) =>
        {
            if (e.Property == TextBlock.TextProperty && balance.Text != "••••••") exposed = true;
        };
        using var timeout = new CancellationTokenSource(800);
        Dispatcher.UIThread.MainLoop(timeout.Token);
        if (control.Text != "模拟余额" || exposed || balance.Text != "••••••")
        {
            Console.Error.WriteLine(control.Text != "模拟余额" ? "对照组计时器未运行" : "旧动画覆盖隐私遮罩");
            return 1;
        }
        MotionEngine.AnimateNumericValue(balance, 3, _ => "解除隐匿");
        if (balance.Text != "解除隐匿") return 1;
        CheckMarketIsolation(true);
        CheckMarketIsolation(false);
        Console.WriteLine("隐私遮罩持续生效，对照组正常更新，双向切换账户隔离通过");
        return 0;
    }
}
