using System.Runtime.InteropServices;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Input;
using Avalonia.Media;
using Avalonia.Media.Imaging;
using Avalonia.Threading;
using Avalonia.VisualTree;
using PrismQuantDesktop;
using PrismQuantDesktop.Controls;
using PrismQuantDesktop.Dialogs;
using PrismQuantDesktop.Services;
using PrismQuantDesktop.Views;

internal static partial class TerminalCheck
{
    [System.Runtime.InteropServices.DllImport("user32.dll")]
    private static extern int GetWindowRgnBox(IntPtr hwnd, out System.Drawing.Rectangle bounds);

    private static bool IsRoundedMenu(TopLevel menu)
    {
        if (!OperatingSystem.IsWindows()) return true;
        var size = PixelSize.FromSize(menu.Bounds.Size, menu.RenderScaling);
        // 复杂区域表示四角已经裁切，边界应与当前显示器的物理像素尺寸一致。
        return GetWindowRgnBox(menu.TryGetPlatformHandle()!.Handle, out var bounds) == 3 &&
            Math.Abs(bounds.Width - size.Width) <= 1 && Math.Abs(bounds.Height - size.Height) <= 1;
    }

    private static void CheckLoginSetup(PrismApiClient api, Offline offline)
    {
        const string good = """{"ok":true,"enabled":true,"authenticated":true,"username":"sample"}""";
        static long Version() => (long)typeof(DesktopCacheService)
            .GetProperty("SessionVersion", System.Reflection.BindingFlags.Static | System.Reflection.BindingFlags.NonPublic)!.GetValue(null)!;
        offline.ChannelResponse = _ => Task.FromResult(good);
        foreach (var (response, expected) in new[] {
            (good.Replace("true", "\"true\""), false),
            (good.Replace("sample", "other"), false),
            (good.Replace("\"enabled\":true,", ""), false),
            (good.Replace("\"authenticated\":true", "\"authenticated\":false"), false),
            (good, true),
        })
        {
            long before = Version();
            int sent = 0;
            offline.ActionResponse = (path, _) =>
            {
                if (path == "/api/auth/setup") sent++;
                return new() { Content = new StringContent(response) };
            };
            var request = api.PostAsync("/api/auth/setup", new { enabled = true, username = "sample" });
            Finish(request);
            Check(request.Result.Ok == expected && sent == 1 &&
                Version() == before + (expected ? 1 : 0), "管理员设置回执与会话版本不一致");
        }
        var setup = typeof(FirstRunSetupWindow).GetMethod("EnableLoginAsync",
            System.Reflection.BindingFlags.Static | System.Reflection.BindingFlags.NonPublic)!;
        int posts = 0;
        offline.ActionResponse = (_, _) => { posts++; return new() { Content = new StringContent(good) }; };
        foreach (bool match in new[] { false, true })
        {
            int count = posts;
            long previous = Version();
            offline.ChannelResponse = _ => Task.FromResult(match ? good : good.Replace("sample", "other"));
            var setupTask = (Task<bool>)setup.Invoke(null, [api, "sample", "仅测试占位文本", (Func<bool>)(() => true)])!;
            Finish(setupTask);
            Check(setupTask.Result == match && posts == count + 1 && Version() == previous + 1,
                "向导未核实同一会话和回读身份，或重复请求");
        }
        long last = Version();
        offline.ActionResponse = (_, _) => { posts++; return new(System.Net.HttpStatusCode.Forbidden)
            { Content = new StringContent("""{"code":"CSRF_INVALID"}""") }; };
        var refused = api.PostAsync("/api/auth/setup", new { enabled = true, username = "sample" });
        Finish(refused);
        Check(!refused.Result.Ok && posts == 3 && Version() == last, "设置被拒后自动重发或错误换代");
    }

    // 使用测试进程的数据目录、真实控件和内存响应，绝不启动引擎、登录会话或发送订单。
    private static int CheckVisuals(PrismApiClient api, Offline offline, string folder)
    {
        Directory.CreateDirectory(folder);
        DesktopPaths.WriteJsonAtomic("desktop_prefs.json", new { remember_username = false });
        bool locked = false;
        offline.ChannelResponse = uri => Task.FromResult(uri.AbsolutePath != "/api/auth/status" ? "{}" :
            locked ? """{"ok":true,"enabled":false,"authenticated":true}""" : """{"ok":true,"enabled":true,"authenticated":false,"totp_enrolled":true}""");
        offline.ActionResponse = (_, _) => new(System.Net.HttpStatusCode.Forbidden) { Content = new StringContent("{}") };
        var shell = new MainWindow(sharedApi: api) { ShowActivated = false, ShowInTaskbar = false };
        var opened = typeof(MainWindow).GetMethod("MainWindow_Opened", Private)!;
        shell.Opened -= (EventHandler)opened.CreateDelegate(typeof(EventHandler), shell);
        Set(shell, "_forceExit", true);
        Get<DispatcherTimer>(shell, "_pollTimer").Stop();

        void ReviewThirdPaper(PredictionView view, WorkstationHost work, string prefix)
        {
            var panel = Get<Control>(view, "_third");
            var tabs = Get<Dictionary<string, Button>>(Get<object>(view, "_tabs"), "_buttons");
            var path = Path.Combine(DesktopPaths.DataRoot, prefix + "third.json");
            var now = DateTime.UtcNow;
            void Write(string state = "running", int seconds = 0, string mode = "paper") =>
                File.WriteAllText(path, System.Text.Json.JsonSerializer.Serialize(new
                {
                    version = 1, model = "third", mode, state, start_utc = now.AddDays(-1), end_utc = now.AddDays(89),
                    updated_utc = now.AddSeconds(-seconds), last_event_utc = now.AddMinutes(-5),
                    status_text = state == "degraded" ? "无法核对盘口深度，暂缓模拟成交。" : "等待下一场合约开放。",
                    source = "币安预测 · 隔离样例", last_action = "最近一场挂单量不足，放弃模拟成交",
                    fee_note = "按成交时的费率扣份，仅统计已结算合约的兑付损失。",
                    initial = 1000, cash = 982.25, locked = 4.5, net = -13.25, fees = 0.0831,
                    decisions = 26, fills = 17, settled = 16, skipped = 9, pending = 1, errors = 2,
                }));
            string? Value(string key) => Get<TextBlock>(panel, key).Text;
            Write();
            bool auto = Get<bool>(view, "_binancePaper");
            var count = offline.Orders.Count;
            Click(tabs["third"]);
            tabs["third"].Focus(NavigationMethod.Tab);
            Finish(view.RefreshAsync());
            Pump(150);
            Check(tabs["third"].IsFocused && panel.IsEffectivelyVisible && !Get<Control>(view, "_normal").IsVisible &&
                !Get<Control>(view, "_venueTools").IsVisible && Value("_cash") == "982.25" && Value("_net") == "-13.2500" &&
                Value("_fees") == "0.0831" && Value("_errors") == "2", prefix + "独立模拟盘读数、焦点或隔离失败");
            Save(shell, prefix + "third-paper");
            work.TogglePrivacyMask();
            Check(!Get<Control>(panel, "_readings").IsVisible && Value("_cash") == "" && Value("_reason") == "" &&
                !Get<DispatcherTimer>(panel, "_timer").IsEnabled, prefix + "隐匿没有立即清除独立模拟盘");
            work.TogglePrivacyMask();
            Write("running", 151);
            Finish(view.RefreshAsync());
            Check(Value("_status") == "状态已过期", prefix + "过期模拟状态仍在运行");
            Save(shell, prefix + "third-stale");
            Write("degraded");
            Finish(view.RefreshAsync());
            var texts = panel.GetVisualDescendants().OfType<TextBlock>().Where(x => x.IsEffectivelyVisible)
                .Select(x => (Label: x, Size: x.FontSize)).ToArray();
            foreach (var item in texts) item.Label.FontSize *= 1.25;
            Pump(120);
            Check(Value("_status") == "运行异常" && Value("_reason")!.Contains("盘口深度") &&
                !texts.Any(x => x.Label.TextLayout.TextLines.Any(line => line.HasCollapsed)), prefix + "独立模拟异常或放大后文字省略");
            Save(shell, prefix + "third-zoom");
            foreach (var item in texts) item.Label.FontSize = item.Size;
            Write(mode: "live");
            Finish(view.RefreshAsync());
            Check(Value("_status") == "暂无数据" && !Get<Control>(panel, "_readings").IsVisible, prefix + "独立模拟盘误读实盘状态");
            Write();
            Click(tabs["ledger"]);
            Click(tabs["third"]);
            Click(tabs["events"]);
            Pump(120);
            Check(!panel.IsVisible && !Get<DispatcherTimer>(panel, "_timer").IsEnabled && Value("_cash") == "" &&
                Get<Control>(view, "_normal").IsVisible && auto == Get<bool>(view, "_binancePaper") && count == offline.Orders.Count,
                prefix + "快速切页后有残留、模拟渠道改变或发出委托");
        }

        static bool HasBrandFrame(Control root)
        {
            var outline = UiFactory.ResGeom("SquircleOuter");
            return outline != null && root.GetVisualDescendants().OfType<Avalonia.Controls.Shapes.Path>()
                .Any(p => p.IsEffectivelyVisible && p.Data == outline && p.StrokeThickness > 0 &&
                    p.Stroke is ISolidColorBrush { Color: { R: 46, G: 134, B: 184 } } &&
                    p.Fill is ISolidColorBrush { Color: { R: 15, G: 22, B: 36 } });
        }

        void Save(Window window, string file)
        {
            window.UpdateLayout();
            var frame = (Control)window.Content!;
            RenderOptions.SetTextRenderingMode(frame, RenderOptions.GetTextRenderingMode(window));
            var size = PixelSize.FromSize(frame.Bounds.Size, 1);
            using var bitmap = new RenderTargetBitmap(size, new Vector(96, 96));
            bitmap.Render(frame);
            bitmap.Save(Path.Combine(folder, file + ".png"));
            foreach (var bar in frame.GetVisualDescendants().OfType<Avalonia.Controls.Primitives.ScrollBar>()
                .Where(b => b.IsEffectivelyVisible && b.Orientation == Avalonia.Layout.Orientation.Vertical && b.Bounds.Height > 0))
            {
                var view = bar.GetVisualAncestors().OfType<ScrollViewer>().FirstOrDefault();
                if (view == null || view.Extent.Height <= view.Viewport.Height) continue;
                var thumb = bar.GetVisualDescendants().OfType<Control>().FirstOrDefault(c => c.Name == "ThumbVisual" && c.IsEffectivelyVisible);
                if (thumb == null || thumb.Bounds.Width <= 0)
                {
                    Check(false, $"{file} 竖向滑块不可见 {bar.Bounds} {view.Viewport} {view.Extent}");
                    continue;
                }
                Check(!bar.GetVisualDescendants().Any(c => c.Name is "PART_LineUpButton" or "PART_LineDownButton" && c.IsEffectivelyVisible), file + " 滚动条仍显示箭头");
                var gap = view.Bounds.Width - thumb.TranslatePoint(new Point(thumb.Bounds.Width, 0), view)?.X;
                Check(Math.Abs(gap ?? double.PositiveInfinity) <= 1, $"{file} 滚动条未贴边 {gap}");
            }
            if (LocaleService.IsEnglish && window is LoginWindow or KillResumeDialog)
            {
                var visible = frame.GetVisualDescendants().OfType<Control>().Where(x => x.IsEffectivelyVisible);
                var texts = visible.OfType<TextBlock>().Select(x => x.Text)
                    .Concat(visible.OfType<TextBox>().Select(x => x.Watermark));
                Check(!texts.Any(s => s?.Any(c => c >= '一' && c <= '鿿') == true), file + " 英文窗口残留中文");
            }
            var clipped = frame.GetVisualDescendants().OfType<TextBlock>().Where(c => c.IsEffectivelyVisible &&
                c.Bounds.Width > 0 && c.TextLayout.TextLines.Any(line => line.HasCollapsed)).ToList();
            foreach (var label in clipped)
                Console.WriteLine($"{file} 省略文本位置 {label.TranslatePoint(default, frame)}");
            Check(!clipped.Any(c => c.GetVisualAncestors().Any(a => a is Button)), $"{file} 操作名称被截断");
            Check(!frame.GetVisualDescendants().OfType<ScrollViewer>().Any(s => s.IsEffectivelyVisible &&
                s.Viewport.Width > 0 && s.Extent.Width > s.Viewport.Width + 2 &&
                s.GetVisualAncestors().OfType<TextBox>().Any(box => string.IsNullOrEmpty(box.Text))), $"{file} 空输入提示需要横滚");
        }

        void Setup(string prefix, bool compact)
        {
            // 不注入本机引擎，使用隔离数据目录和内存响应走真实窗口。
            FirstRunSetupWindow Create() => new(api, null, new EmbeddedEngineInfo(false, "", "", "", "离线检查"))
                { ShowActivated = false, ShowInTaskbar = false };
            LocaleService.InstallRuntimeHooks();
            var wizard = Create();
            var frame = (Control)wizard.Content!;
            var initial = FirstRunDetector.LoadPreferences();
            var language = LocaleService.CurrentLanguage;
            var next = Get<Button>(wizard, "_btnNext");
            if (compact) { wizard.Width = wizard.MinWidth; wizard.Height = wizard.MinHeight; }
            void Choose(string id)
            {
                var button = frame.GetVisualDescendants().OfType<Button>().Single(b => b.Tag as string == id);
                Click(button);
                Pump(60);
            }
            try
            {
                wizard.Show();
                for (int index = 0; index < 8; index++)
                {
                    Call(wizard, "RenderStep", index);
                    Pump(85);
                    if (index == 0)
                    {
                        Check(!HasBrandFrame(wizard) && !frame.GetVisualDescendants().OfType<TextBlock>()
                            .Any(t => t.IsEffectivelyVisible && t.Text == UiFactory.ProductLine), prefix + "首次启动左上角应隐藏产品标志和版本");
                        Check(frame.GetVisualDescendants().OfType<Button>().Count(b =>
                            LocaleService.SupportedLanguages.Any(lang => lang.Code == b.Tag as string)) == 8, prefix + "首次启动未提供全部语言");
                    }
                    if (index == 1)
                    {
                        foreach (var (font, expected) in new[] { ("yahei_ui", "Microsoft YaHei UI © Microsoft"),
                            ("yahei", "Microsoft YaHei © Microsoft"), ("noto_sc", "Noto Sans SC © Adobe / Google (OFL 1.1)"),
                            ("win11_default", "Segoe UI © Microsoft"), ("misans", "MiSans © Xiaomi") })
                        {
                            Choose(font);
                            var notice = frame.GetVisualDescendants().OfType<TextBlock>().Single(t => t.Text?.Contains('©') == true);
                            Check(notice.Text == expected && notice.TextAlignment == TextAlignment.Center,
                                prefix + "字体版权未跟随选择 " + font);
                        }
                        Choose("liquid");
                        Check(Get<string>(wizard, "_backdrop") == "liquid", "未选中新材质");
                        Save(wizard, prefix + "setup-liquid");
                        Choose("acrylic");
                    }
                    if (index == 2) Choose("trader");
                    if (index == 3)
                    {
                        Choose("custom");
                        Check(frame.GetVisualDescendants().OfType<Button>().Any(b => b.Tag as string == "strategy-pick"), "自定义未提供文件检查入口");
                        Save(wizard, prefix + "setup-custom");
                        Choose("builtin");
                    }
                    if (index == 4)
                    {
                        var connect = frame.GetVisualDescendants().OfType<ToggleSwitch>().Single();
                        Check(connect.IsChecked != true, prefix + "默认选择连接券商");
                        Save(wizard, prefix + "setup-us");
                        Choose("crypto-exchange");
                        frame.GetVisualDescendants().OfType<ToggleSwitch>().Single().IsChecked = true;
                        Pump(220);
                    }
                    if (index == 5)
                    {
                        frame.GetVisualDescendants().OfType<CheckBox>().Single().IsChecked = true;
                        Pump(80);
                        var input = frame.GetVisualDescendants().OfType<TextBox>().Last();
                        var bottom = input.TranslatePoint(new Point(0, input.Bounds.Height), frame);
                        var action = next.TranslatePoint(default, frame);
                        Check(bottom?.Y < action?.Y, prefix + "管理员确认输入框被底栏遮挡");
                        Check(!Get<Button>(wizard, "_btnSkip").IsVisible, prefix + "勾选保护后仍能跳过");
                    }
                    if (index == 6)
                    {
                        var labels = frame.GetVisualDescendants().OfType<TextBlock>().Select(x => x.Text).ToList();
                        Check(labels.Contains("免责声明") && labels.Contains("项目声明"), prefix + "缺少声明");
                        Save(wizard, prefix + "setup-review");
                        Click(next);
                        var error = Get<TextBlock>(wizard, "_errBanner");
                        Check(wizard.Result == null && error.IsVisible && error.Text?.Contains("引擎") == true,
                            prefix + "引擎未连接却将密码保护标为完成");
                    }
                    if (index == 7)
                    {
                        var ink = Get<Border>(wizard, "_stepHost").Child!;
                        Check(Get<double>(ink, "_progress") == 1 && next.IsEnabled, prefix + "减少动效时未立即完成手写");
                    }
                    Save(wizard, prefix + "setup-" + (index + 1));
                }
                if (!compact)
                {
                    MotionEngine.ReduceMotion = false;
                    if (MotionEngine.Enabled)
                    {
                        Call(wizard, "RenderStep", 0);
                        Pump(300);
                        Call(wizard, "RenderStep", 7);
                        Pump(75);
                        Check(next.RenderTransform is TranslateTransform { Y: not 0 }, prefix + "欢迎页按钮未移位");
                        Pump(620);
                        var ink = Get<Border>(wizard, "_stepHost").Child!;
                        double first = Get<double>(ink, "_progress");
                        Save(wizard, prefix + "setup-ink1");
                        Pump(840);
                        double second = Get<double>(ink, "_progress");
                        Save(wizard, prefix + "setup-ink2");
                        Check(first > 0 && second > first && second < 1 && next.IsEnabled, prefix + "手写未逐笔推进或阻塞操作");
                        Pump(1200);
                        Check(Get<double>(ink, "_progress") == 1, prefix + "动态欢迎笔迹未完整收尾");
                        Save(wizard, prefix + "setup-ink3");
                        Call(wizard, "RenderStep", 7);
                        Pump(180);
                        Click(Get<Button>(wizard, "_btnPrev"));
                        Pump(300);
                        Check(Get<int>(wizard, "_step") == 6, prefix + "手写期间不能返回");
                    }
                    MotionEngine.ReduceMotion = true;
                }
                Call(wizard, "RenderStep", 0);
                Choose("en-US");
                Check(LocaleService.IsEnglish, prefix + "语言未立即预览");
                Save(wizard, prefix + "setup-en");
                Call(wizard, "RenderStep", 6);
                Pump(70);
                Save(wizard, prefix + "setup-en-review");
                Check(!frame.GetVisualDescendants().OfType<TextBlock>().Any(t => t.IsEffectivelyVisible &&
                    t.Text?.Any(c => c >= '一' && c <= '鿿') == true), prefix + "英文声明页残留中文");
                Call(wizard, "RenderStep", 0);
                Choose("de-DE");
                Call(wizard, "RenderStep", 6);
                Pump(60);
                Save(wizard, prefix + "setup-de-review");
                foreach (var item in frame.GetVisualDescendants().OfType<TextBlock>().Where(x => x.IsEffectivelyVisible))
                    item.FontSize *= 1.25;
                Check(next.Focus(NavigationMethod.Tab), prefix + "不能用键盘聚焦下一步");
                Pump(60);
                Save(wizard, prefix + "setup-zoom");
                var viewport = Get<Border>(wizard, "_stepHost").GetVisualAncestors().OfType<ScrollViewer>().First();
                Check(viewport.Extent.Height <= viewport.Viewport.Height + 1, prefix + "放大文字后声明需要滚动");
                var corner = next.TranslatePoint(new Point(next.Bounds.Width, next.Bounds.Height), frame);
                Check(corner?.X <= frame.Bounds.Width && corner?.Y <= frame.Bounds.Height,
                    prefix + "放大文字后主要操作越界");
            }
            finally { wizard.Close(); MotionEngine.ReduceMotion = true; }
            Check(wizard.Result == null && FirstRunDetector.LoadPreferences().CompletedAtUtc == initial.CompletedAtUtc &&
                LocaleService.CurrentLanguage == language, prefix + "关闭向导后偏好已提交或语言未恢复");
            if (!folder.EndsWith("-guide")) return;
            var commit = Create();
            commit.Show();
            Call(commit, "RenderStep", 3);
            Click(commit.GetVisualDescendants().OfType<Button>().Single(b => b.Tag as string == "builtin"));
            Call(commit, "RenderStep", 4);
            if (compact)
            {
                Click(commit.GetVisualDescendants().OfType<Button>().Single(b => b.Tag as string == "prediction"));
                commit.GetVisualDescendants().OfType<ToggleSwitch>().Single().IsChecked = true;
            }
            Call(commit, "RenderStep", 6);
            Click(Get<Button>(commit, "_btnNext"));
            Check(commit.Result == null && commit.IsVisible, prefix + "尚未确认保存已提前完成");
            Click(Get<Button>(commit, "_btnNext"));
            Pump(60);
            Check(commit.Result is { Completed: true } && commit.Result.ConnectionSection == (compact ? "prediction" : null)
                && FirstRunDetector.LoadPreferences().StrategyFilter == "builtin", prefix + "完成向导后未保留筛选或连接选择");
            Check(commit.Result?.DefaultWorkspace == (compact ? "prediction" : "market"), prefix + "启动页面未遵循市场选择");
            if (commit.IsVisible) commit.Close();

            var previous = FirstRunDetector.LoadPreferences().CompletedAtUtc;
            var theme = Application.Current!.ActualThemeVariant;
            var replay = (FirstRunSetupWindow)Call(shell, "ShowSetupPreview")!;
            Pump(100);
            Check(!shell.IsVisible && replay.IsVisible, prefix + "引导模式仍显示主窗口");
            Save(replay, prefix + "setup-preview");
            foreach (string lang in new[] { "ja-JP", "ko-KR", "de-DE", "fr-FR", "es-ES" })
            {
                Call(replay, "RenderStep", 0);
                Click(replay.GetVisualDescendants().OfType<Button>().Single(b => b.Tag as string == lang));
                Call(replay, "RenderStep", 7);
                Pump(70);
                var writing = Get<Border>(replay, "_stepHost").Child!;
                var words = Get<(string Welcome, string Hello)>(writing, "_words");
                var firstWidth = Get<double>(writing, "_width");
                Save(replay, prefix + "welcome-" + lang);
                Call(writing, "Trace", words.Hello);
                writing.InvalidateVisual();
                Pump(60);
                Check(firstWidth > 0 && firstWidth != Get<double>(writing, "_width"), lang + " 欢迎和问候重复");
                Save(replay, prefix + "hello-" + lang);
            }
            Call(replay, "RenderStep", 1);
            Click(replay.GetVisualDescendants().OfType<Button>().Single(b => b.Tag as string == (compact ? "light" : "dark")));
            Check(LocaleService.CurrentLanguage == language && Application.Current!.ActualThemeVariant == theme,
                prefix + "复看操作改变了主窗口设置");
            Call(replay, "RenderStep", 5);
            Pump(60);
            Check(!replay.GetVisualDescendants().OfType<TextBox>().Any() &&
                !replay.GetVisualDescendants().OfType<CheckBox>().Any(), prefix + "复看意外开放登录设置");
            Click(Get<Button>(replay, "_btnSkip"));
            Pump(60);
            Save(replay, prefix + "setup-preview-ink");
            Click(Get<Button>(replay, "_btnNext"));
            Pump(120);
            Check(shell.IsVisible, prefix + "关闭引导后未恢复主窗口");
            Check(replay.Result == null && FirstRunDetector.LoadPreferences().CompletedAtUtc == previous &&
                LocaleService.CurrentLanguage == language && Application.Current!.ActualThemeVariant == theme, prefix + "复看改变了正式设置");
        }

        void CheckNavigationEdges(Control region, string name)
        {
            if (!File.Exists(Path.Combine(AppContext.BaseDirectory, "SaltUI", "jre", "bin", "java.exe"))) return;
            for (int i = 0; i < 120 && Get<Bitmap?>(region, "_frame") == null; i++) Pump(50);
            var frame = Get<Bitmap?>(region, "_frame");
            Check(frame != null, name + " 未绘制导航");
            if (frame == null) return;
            var row = region.GetVisualDescendants().OfType<Button>().First(b => b.IsVisible);
            var top = row.TranslatePoint(new Point(row.Bounds.Width / 2, 0), region)!.Value;
            var scale = frame.PixelSize.Width / region.Bounds.Width;
            var pixels = Marshal.AllocHGlobal(12);
            try
            {
                // 对比顶边与向内两像素处，选中底色允许存在，但不能再叠加细线。
                foreach (int offset in new[] { 0, frame.PixelSize.Height / 2 })
                {
                    var area = new PixelRect((int)Math.Round(top.X * scale), (int)Math.Round(top.Y * scale) + offset, 1, 3);
                    frame.CopyPixels(area, pixels, 12, 4);
                    Check(Marshal.ReadInt32(pixels) == Marshal.ReadInt32(pixels, 8),
                        name + (offset == 0 ? " 普通项" : " 选中项") + " 仍有常驻描边");
                }
            }
            finally { Marshal.FreeHGlobal(pixels); }
        }

        void ReviewSaltControls(string prefix)
        {
            var toggle = UiFactory.MakeToggle();
            var check = new CheckBox { Content = "选择此项  MiSans 123" };
            var type = typeof(MainWindow).Assembly.GetType("PrismQuantDesktop.Controls.WorkspaceTabs")!;
            var hits = new List<string>();
            var tabs = (Control)Activator.CreateInstance(type, new[] { ("a", "行情"), ("b", "研究与分析") }, "a", (Action<string>)hits.Add)!;
            var sample = new StackPanel { Spacing = UiScale.Gap, Margin = UiScale.PanelPadding,
                Children = { UiFactory.SettingsCard("IconSettings", "界面动效", "跟随系统", toggle), check, tabs } };
            var window = new Window { Width = 390, Height = 200, ShowActivated = false, ShowInTaskbar = false,
                Content = new Border { Background = UiFactory.ResBrush("SurfaceDialogBrush"), Child = sample } };
            try
            {
                window.Show();
                Pump(90);
                var region = tabs.GetVisualDescendants().Single(v => v.GetType().Name == "SaltRegion");
                if (File.Exists(Path.Combine(AppContext.BaseDirectory, "SaltUI", "jre", "bin", "java.exe")))
                {
                    bool Ready() => (bool)region.GetType().GetProperty("Ready", System.Reflection.BindingFlags.Instance | System.Reflection.BindingFlags.NonPublic)!.GetValue(region)!;
                    for (int i = 0; i < 240 && !Ready(); i++) Pump(50);
                    Check(Ready(), prefix + "官方页签未完成首帧");
                    var buttons = Get<Dictionary<string, Button>>(tabs, "_buttons");
                    Click(buttons["b"]);
                    Click(buttons["a"]);
                    Check(hits.SequenceEqual(["b", "a"]), prefix + "连续切换未同步响应");
                    Pump(150);
                    Check(hits.Count == 2, prefix + "绘制回包触发了重复点击");
                }
                var mark = toggle.GetVisualDescendants().OfType<SaltSwitchMark>().Single();
                var choice = check.GetVisualDescendants().OfType<Avalonia.Controls.Shapes.Path>().Single(c => c.Name == "Choice");
                Check(RenderOptions.GetTextRenderingMode(window) == TextRenderingMode.Antialias, prefix + "窗口文字没有启用灰度抗锯齿");
                var original = choice.Data;
                var start = mark.TranslatePoint(default, toggle);
                Save(window, prefix + "salt-off");
                toggle.IsChecked = check.IsChecked = true;
                var firstFrame = Get<object?>(region, "_frame");
                type.GetMethod("Select")!.Invoke(tabs, ["b"]);
                Pump(320);
                Check(firstFrame == null || ReferenceEquals(firstFrame, Get<object?>(region, "_frame")),
                    prefix + "切换页签重新请求了整块绘制");
                var end = mark.TranslatePoint(default, toggle);
                Check(start != null && end != null && mark.Checked == true &&
                    Math.Abs(end.Value.X - start.Value.X - UiScale.SwitchTravel) < 1,
                    prefix + "开关滑块未移至开启位置");
                Check(choice.Data != original && choice.Bounds.Width == UiScale.ItemIcon, prefix + "勾选图标没有切换");
                var active = tabs.GetVisualDescendants().OfType<Button>().Single(b => b.Classes.Contains("current"));
                var indicator = Get<Border>(tabs, "_selection");
                Check(Math.Abs(indicator.Bounds.Width - active.Bounds.Width) < 1 &&
                    Math.Abs(indicator.Bounds.Height - active.Bounds.Height) < 1 &&
                    Math.Abs(indicator.TranslatePoint(default, active)?.X ?? 99) < 1, prefix + "选中底色未覆盖当前页签");
                Save(window, prefix + "salt-on");
                foreach (var scale in new[] { 1d, 1.25, 1.5, 2d })
                {
                    using var shot = new RenderTargetBitmap(PixelSize.FromSize(check.Bounds.Size, scale), new Vector(96 * scale, 96 * scale));
                    shot.Render(check);
                    var file = Path.Combine(folder, $"{prefix}check-{scale * 100}.png");
                    shot.Save(file);
                    using var pixels = SkiaSharp.SKBitmap.Decode(file);
                    var center = choice.TranslatePoint(new Point(choice.Bounds.Width / 2, choice.Bounds.Height / 2), check)!.Value;
                    int x = (int)(center.X * scale), y = (int)(center.Y * scale);
                    int radius = (int)(choice.Bounds.Width * scale / 4);
                    Check(Enumerable.Range(-radius, 2 * radius).All(dx =>
                        Enumerable.Range(-radius, 2 * radius).All(dy => pixels.GetPixel(x + dx, y + dy).Alpha == 255)),
                        $"{prefix}{scale} 倍勾线透底");
                    Check(pixels.Pixels.Where((_, i) => i % pixels.Width > x * 2 + 1)
                        .Any(p => p.Alpha is > 0 and < 255), $"{prefix}{scale} 倍文字缺少抗锯齿");
                }
                var tick = check.GetVisualDescendants().OfType<Avalonia.Controls.Shapes.Path>().SingleOrDefault(p => p.Name == "Tick");
                Check(tick is { IsEffectivelyVisible: true, Stroke: not null } && tick.Bounds.Width > 0, prefix + "勾线缺失");
                check.IsChecked = null;
                Check(tick?.IsEffectivelyVisible == false, prefix + "半选状态仍显示勾线");
                toggle.IsChecked = false;
                Pump(250);
                Check(mark.TranslatePoint(default, toggle) == start && mark.Checked == false, prefix + "开关未复位");
            }
            finally { window.Close(); }
        }

        void Portal(string prefix, int width, bool curtain)
        {
            locked = curtain;
            var login = new LoginWindow(api, true, manualLock: curtain)
                { Width = width, ShowActivated = false, ShowInTaskbar = false };
            try
            {
                login.Show();
                Pump(420);
                var submit = Get<Button>(login, "_submitBtn");
                var before = submit.TranslatePoint(default, login);
                Check(before is { X: >= 0, Y: >= 0 } pt && pt.X + submit.Bounds.Width <= login.ClientSize.Width + 1 &&
                    pt.Y + submit.Bounds.Height <= login.ClientSize.Height + 1, $"{prefix} 主按钮越界");
                Check(!login.Authenticated && (curtain == !Get<TextBox>(login, "_passBox").IsEffectivelyVisible), $"{prefix} 密码可见性不符");
                Check(HasBrandFrame(login), prefix + "登录标志缺少深底蓝边超椭圆");
                string version = System.Diagnostics.FileVersionInfo.GetVersionInfo(typeof(MainWindow).Assembly.Location)
                    .ProductVersion!.Split('+')[0];
                var labels = login.GetVisualDescendants().OfType<TextBlock>().Where(t => t.IsEffectivelyVisible);
                string displayVersion = version.Replace("-preview", " Preview", StringComparison.OrdinalIgnoreCase);
                Check(labels.Any(t => t.Text == $"Lumen OS 2.0 · v{displayVersion}"),
                    prefix + "系统名、版本号或预览标记的显示格式不符");
                if (LocaleService.IsEnglish)
                    Check(LocaleService.Tr("© 2031 PRISM Studio 版权所有") == "© 2031 PRISM Studio. All rights reserved.",
                        prefix + "英文版权说明没有保留动态年份");
                var copyright = labels.SingleOrDefault(t => t.Text == LocaleService.Tr($"© {DateTime.Now.Year} PRISM Studio 版权所有"));
                Check(copyright?.TranslatePoint(default, login) is { } credit && before is { } button &&
                    credit.Y >= button.Y + submit.Bounds.Height && credit.Y + copyright.Bounds.Height <= login.ClientSize.Height &&
                    Math.Abs(credit.X + copyright.Bounds.Width / 2 - button.X - submit.Bounds.Width / 2) <= 1,
                    prefix + "版权声明缺失、被裁切或没有居中对齐表单");
                var viewport = submit.GetVisualAncestors().OfType<ScrollViewer>().First();
                Check(viewport.Extent.Height <= viewport.Viewport.Height + 1,
                    prefix + "默认高度的登录表单不应因版权栏出现滚动条");
                bool Drag(Point p) => (bool)Call(login, "CanDrag", login.InputHitTest(p)!)!;
                bool CenterDrags(Control control) => Drag(control.TranslatePoint(new Point(control.Bounds.Width / 2, control.Bounds.Height / 2), login)!.Value);
                Check(Drag(new Point(width - 16, 80)) && CenterDrags(Get<TextBlock>(login, "_title")) &&
                    CenterDrags(copyright!) && (width < 768 || Drag(new Point(90, 90))), prefix + "背景或标题不能拖动");
                Check(!CenterDrags(submit) && !Drag(new Point(width - 22, 16)), prefix + "按钮会误拖窗口");
                if (!curtain)
                {
                    var password = Get<TextBox>(login, "_passBox");
                    Check(!CenterDrags(Get<TextBox>(login, "_userBox")) && !CenterDrags(password) &&
                        !CenterDrags(Get<CheckBox>(login, "_rememberChk")) &&
                        !Drag(password.TranslatePoint(new Point(password.Bounds.Width - 22, 22), login)!.Value),
                        prefix + "表单控件会误拖窗口");
                }
                Save(login, prefix);
                if (curtain) return;
                var field = Get<TextBox>(login, "_passBox");
                var eye = ((Grid)field.Parent!).Children.OfType<Button>().Single();
                field.Text = "Sample";
                for (int i = 0; i <= 4; i++)
                {
                    if (i != 0) Click(eye);
                    Pump(50);
                    bool masked = i % 2 == 0;
                    var icon = eye.GetVisualDescendants().OfType<Avalonia.Controls.Shapes.Path>().Single();
                    Check(field.PasswordChar == (masked ? '●' : '\0') &&
                        icon.Data != null && icon.Data == UiFactory.ResGeom(masked ? "IconEyeClosed" : "IconEye"),
                        $"{prefix} 第 {i} 次切换后密码遮罩与图标不一致");
                    if (i is 1 or 2) Save(login, prefix + (masked ? "-hidden" : "-shown"));
                }
                field.Text = "";
                Click(submit);
                Pump(120);
                if (before != submit.TranslatePoint(default, login))
                    Console.WriteLine($"{prefix} 提交前后位置 {before} / {submit.TranslatePoint(default, login)}");
                Check(before == submit.TranslatePoint(default, login) && Get<TextBlock>(login, "_errTxt").IsVisible,
                    $"{prefix} 空输入未提示或按钮跳动");
                Save(login, prefix + "-error");
                var forgot = Get<Button>(login, "_forgot");
                Click(forgot);
                Pump(150);
                Check(Get<TextBox>(login, "_code").IsEffectivelyVisible &&
                    submit.TranslatePoint(default, login) is { } pos && pos.Y + submit.Bounds.Height <= login.ClientSize.Height,
                    prefix + " 重置操作不可见");
                Save(login, prefix + "-reset");
                Click(forgot);
            }
            finally { login.Close(); locked = false; }
        }

        try
        {
            shell.Show();
            shell.ApplyBackdrop("solid", persist: false);
            var host = Get<ContentControl>(shell, "_viewHost");
            void CheckMeter(ProgressBar meter, double fraction)
            {
                var fill = meter.GetVisualDescendants().OfType<Border>().Single(c => c.Name == "PART_Indicator");
                Check(meter.IsEffectivelyVisible && meter.Bounds.Width > 0 &&
                    Math.Abs(fill.Bounds.Width - fraction * meter.Bounds.Width) <= 1 &&
                    Math.Abs(fill.Bounds.Height - meter.Bounds.Height) <= 1, "进度条填充比例或高度不一致");
            }

            void ReviewResearch(string prefix)
            {
                var previous = LocaleService.CurrentLanguage;
                LocaleService.SetLanguage("en-US", false);
                Call(shell, "RefreshStatusLanguage");
                var beforeSample = offline.ChannelResponse;
                try
                {
                    shell.NavigateTo("live");
                    Pump(300);
                    var positions = (LivePositionsView)host.Content!;
                    var sample = System.Text.Json.JsonSerializer.Serialize(new
                    {
                        ok = true, system = new { venue = "schwab" },
                        risk_radar = new { venue = "schwab", market_track = "us_equity", read_only = true,
                            account = new { liquidation_value_usd = 5000, cash_balance_usd = 1400,
                                total_market_value_usd = 3600, total_cost_basis_usd = 3580, total_open_pnl_usd = 20 },
                            positions = Enumerable.Range(1, 8).Select(i => new { symbol = $"TEST{i}", quantity = 10,
                                market_value_usd = i * 100, last_price = i * 10, avg_price = i * 10 - (i - 4) * .5,
                                open_pnl_usd = (i - 4) * 5 }) }
                    });
                    offline.ChannelResponse = uri => Task.FromResult(uri.AbsolutePath == "/api/status" ? sample : "{}");
                    Finish(positions.RefreshAsync());
                    LocaleService.ApplyToTree(shell);
                    Pump(300);
                    var pane = Get<Border>(positions, "_profitPane");
                    Check(!shell.GetVisualDescendants().OfType<TextBlock>().Any(x => x.IsEffectivelyVisible &&
                        x.Text?.Any(c => c >= '一' && c <= '鿿') == true), prefix + "持仓页英文模式残留中文");
                    var table = Get<PrismQuantDesktop.Controls.SkiaMarketGrid>(positions, "_posGrid");
                    Check(table.RowCount == 8 && table.Bounds.Height >= table.HeaderHeight + 8 * table.RowHeight - 1,
                        prefix + "八笔持仓未完整显示");
                    Check(shell.Height < UiScale.Expanded ? !pane.IsVisible : pane.IsEffectivelyVisible &&
                        pane.Bounds.Height >= UiScale.Toolbar, prefix + "盈亏排名未按剩余空间调整");
                    Save(shell, prefix + "holdings");
                    offline.ChannelResponse = uri => Task.FromResult(uri.AbsolutePath == "/api/status"
                        ? BrokerSample("schwab") : "{}");
                    Finish(positions.RefreshAsync());
                    Pump(150);
                    Check(pane.IsEffectivelyVisible, prefix + "单笔持仓缺少盈亏图");
                }
                finally { offline.ChannelResponse = beforeSample; }
                shell.NavigateTo("research");
                Pump(250);
                var desk = (ResearchView)host.Content!;
                foreach (var tab in "cross factors backtest status strategies rigor montecarlo timemachine institutional ai".Split(' '))
                {
                    Call(desk, "SwitchTab", tab);
                    Pump(220);
                    LocaleService.ApplyToTree(shell);
                    Pump(100);
                    if (tab == "rigor")
                    {
                        var rigor = Get<object>(desk, "_rigorPanel");
                        var single = System.Text.Json.JsonSerializer.SerializeToElement(new
                        {
                            ok = true, paper_only = true, live_unlock_allowed = false,
                            stage6_gates = new { cpcv_pbo_max = .25, dsr_min_prob = .95, arena_max_slots = 3, arena_min_lw_z = 1.65 },
                            evolution = new { effective_trials = 7344, total_cycles = 877 },
                            graveyard = new { count = 185, total_blocked_hits = 853, entries = new[] {
                                new { sample_formula = "ret_10", cause = "FRICTION_KILLED", hit_count = 3, canonical_hash = "example" } } },
                            arena = new { ok = true, global_step_id = 1, live_execution_enabled = false, thresholds = new { min_steps = 10 },
                                benchmark = new { slot_id = "benchmark", equity_usd = 9995.94, forward_return_pct = -.04, step_count = 1, realized_slippage_bps = .3 },
                                leaderboard = new[] { new { slot_id = "slot_1", fingerprint = "sample", formula = "cs_zscore(ret_5)", step_count = 1, aligned_steps = 1,
                                    equity_usd = 10000, forward_return_pct = 0, realized_slippage_bps = 0, live_execution_enabled = false } } }
                        });
                        Call(rigor, "RenderOverview", single);
                        Pump(120);

                        LocaleService.ApplyToTree(shell);
                        Pump(120);
                        CheckMeter(Get<ProgressBar>(rigor, "_progress"), .1);
                    }
                    Save(shell, prefix + "desk-" + tab);
                    if (tab == "backtest")
                    {
                        var picker = Get<Control>(desk, "_dpSimStart");
                        var button = Get<Button>(picker, "_triggerBtn");
                        button.Focus();
                        button.RaiseEvent(new Avalonia.Interactivity.RoutedEventArgs(Button.ClickEvent));
                        Pump(280);
                        var card = Get<Border>(picker, "_popupCard");
                        var popup = TopLevel.GetTopLevel(card);
                        Console.WriteLine(prefix + "日期材质 " + popup?.ActualTransparencyLevel);
                        Check(card.Background is ISolidColorBrush { Color.A: > 0 and < 255 }, "日期底色不透明");
                        Check(popup != null && popup != shell && popup.TransparencyLevelHint.Contains(WindowTransparencyLevel.AcrylicBlur),
                            prefix + "日期菜单未请求亚克力材质");
                        using var frame = new RenderTargetBitmap(PixelSize.FromSize(card.Bounds.Size, 1), new Vector(96, 96));
                        frame.Render(card);
                        frame.Save(Path.Combine(folder, prefix + "calendar.png"));
                        Get<Flyout>(picker, "_flyout").Hide();
                    }
                    var mixed = desk.GetVisualDescendants().OfType<TextBlock>()
                        .Where(x => x.IsEffectivelyVisible && x.Text?.Any(c => c >= '一' && c <= '鿿') == true)
                        .Select(x => x.Text).Distinct().ToArray();
                    Check(mixed.Length == 0, prefix + tab + " 英文研究子页残留中文 " + string.Join(" / ", mixed));
                }
                foreach (var text in new[] { "嘉信授权期限", "剩余 6 天 21.4 小时 · 到期 2027-01-03 18:04", "样本库  658,139 行", "动态调仓", "正在读取各平台报价", "每 6 根", "仅做多", "本次快照没有返回风险提醒", "有效试验 8,000.0 次", "布赖尔评分 0.4015", "还需 9 期达到最低样本要求。请在有新行情时推进一期。", "正在读取各交易所报价",
                    "涨 8    平 0    跌 4", "12 / 12  有报价  ·  美股按日，加密按 24 小时", "标的池  ·  13 只",
                    "样本内 1,990 根  ·  样本外 504 根", "定时周期  30 分钟     每次  4500 根     今日初筛  0 / 50     有效试验  8,000.0 次" })
                    Check(!LocaleService.Tr(text).Any(c => c >= '一' && c <= '鿿'), "动态文案未翻译 " + text);
                Call(desk, "SwitchTab", "cross");
                offline.ChannelResponse = uri => Task.FromResult(uri.AbsolutePath == "/api/status"
                    ? """{"system":{"schwab_token_health":{"configured":true,"hours_remaining":84,"ttl_days":7,"expires_utc":"2030-01-01T12:00:00Z"}}}""" : "{}");
                shell.NavigateTo("settings");
                Pump(200);
                var settings = (SettingsView)host.Content!;
                settings.SelectSection("tradfi-broker");
                Pump(250);
                Finish((Task)Call(settings, "LoadSchwabTokenHealthAsync")!);
                LocaleService.ApplyToTree(shell);
                Pump(180);
                Save(shell, prefix + "schwab-meter");
                CheckMeter(Get<ProgressBar>(settings, "_schwabTokenProg"), .5);
                offline.ChannelResponse = null;
                LocaleService.SetLanguage(previous, false);
                LocaleService.ApplyToTree(shell);
                var dialog = new KillResumeDialog(api, true) { ShowActivated = false, ShowInTaskbar = false };
                dialog.Show(shell);
                Pump(300);
                Console.WriteLine(prefix + "急停材质 " + dialog.ActualTransparencyLevel);
                Check(dialog.Content is Border { Background: ISolidColorBrush { Color.A: > 0 and < 255 } }, "急停底色不透明");
                Save(dialog, prefix + "kill");
                dialog.Close();
            }

            void ReviewEntry(string prefix)
            {
                var previous = LocaleService.CurrentLanguage;
                var response = offline.ChannelResponse;
                LocaleService.InstallRuntimeHooks();
                LocaleService.SetLanguage("en-US", false);
                try
                {
                    Portal(prefix + "login", 768, false);
                    Portal(prefix + "compact", 390, false);
                    Portal(prefix + "lock", 768, true);
                    foreach (var state in new[] { "stop", "resume", "unavailable" })
                    {
                        offline.ChannelResponse = _ => Task.FromResult(state == "unavailable" ? "{}" :
                            """{"ok":true,"vault":{"enrolled":true}}""");
                        var dialog = new KillResumeDialog(api, state == "stop") { ShowActivated = false, ShowInTaskbar = false };
                        dialog.Show(shell);
                        Pump(350);
                        Save(dialog, prefix + state);
                        dialog.Close();
                    }
                    foreach (var lang in LocaleService.SupportedLanguages.Where(x => x.Code != "en-US" && x.Code != "zh-CN"))
                    {
                        LocaleService.SetLanguage(lang.Code, false);
                        var stop = new KillResumeDialog(api, true) { ShowActivated = false, ShowInTaskbar = false };
                        stop.Show(shell);
                        Pump(310);
                        Check(!stop.GetVisualDescendants().OfType<TextBlock>().Any(t => t.Text?.Contains("This activates") == true)
                            && !LocaleService.Tr("按住一秒确认急停").Contains("Hold"), "急停未翻译 " + lang.Code);
                        Save(stop, prefix + lang.Code + "-stop");
                        stop.Close();
                    }
                    LocaleService.SetLanguage("en-US", false);
                    foreach (var mode in new[] { "已切回模拟", "降级未确认，请立即核对实盘权限" })
                    foreach (var seal in new[] { "金库已封存", "金库状态待核实" })
                        Check(!LocaleService.Tr($"急停已生效，{mode}。{seal}，请核对各渠道挂单。").Any(c => c >= '一' && c <= '鿿'), "英文急停结果不完整");
                    foreach (string label in new[] { "按住一秒确认急停", "保持按住", "正在请求急停…", "向右滑动解除急停", "正在核对…", "显示密码", "隐藏密码", "输入恢复密钥" })
                        Check(!LocaleService.Tr(label).Any(c => c >= '一' && c <= '鿿'), "英文操作未完整翻译 " + label);
                }
                finally
                {
                    offline.ChannelResponse = response;
                    LocaleService.SetLanguage(previous, false);
                }
            }

            if (folder.EndsWith("-checks"))
            {
                foreach (bool dark in new[] { true, false })
                {
                    shell.ApplyTheme(dark, persist: false);
                    ReviewSaltControls(dark ? "dark-" : "light-");
                }
                return Result();
            }
            if (folder.EndsWith("-receipt"))
            {
                offline.ChannelResponse = null;
                using var trade = new TradeView(Get<WorkstationHost>(shell, "_host"));
                var frame = new Border { Width = 1050, Height = 600, Child = trade };
                var sample = new Window { Content = frame, Width = 1050, Height = 600, ShowActivated = false, ShowInTaskbar = false };
                sample.Show();
                Pump(300);
                Click(Get<Button>(trade, "_limitOrder"));
                Call(trade, "ShowOrderMsg", new string('测', 90));
                var fields = Get<TextBox>(trade, "_txtUsd").GetVisualAncestors().OfType<ScrollViewer>().First();
                var quote = Get<ScrollViewer>(trade, "_panelUsL1");
                foreach (var dark in new[] { true, false })
                {
                    shell.ApplyTheme(dark, persist: false);
                    foreach (int height in new[] { 600, 592 })
                    {
                        frame.Height = height;
                        Pump(220);
                        var name = (dark ? "dark-" : "light-") + height;
                        Save(sample, name);
                        Console.WriteLine($"{name} 字段 {fields.Extent.Height}/{fields.Viewport.Height} 报价 {quote.Extent.Height}/{quote.Viewport.Height}");
                        Check(fields.Extent.Height <= fields.Viewport.Height + .5 && quote.Extent.Height <= quote.Viewport.Height + .5
                            && fields.Viewport.Height > 0 && quote.Viewport.Height > 0, name + " 长回执遮挡报价或限价字段");
                    }
                }
                sample.Close();
                return Result();
            }
            if (folder.EndsWith("-depth"))
            {
                MotionEngine.ReduceMotion = true;
                shell.NavigateTo("prediction");
                Pump(400);
                var view = (PredictionView)host.Content!;
                var work = Get<WorkstationHost>(view, "_host");
                typeof(WorkstationHost).GetProperty("PublicStreamsEnabled", Private)!.SetValue(work, true);
                var translate = typeof(PredictionView).GetMethod("LocalQuestion", System.Reflection.BindingFlags.Static | System.Reflection.BindingFlags.NonPublic)!;
                foreach (var lang in LocaleService.SupportedLanguages)
                    foreach (var question in new[] { "Will Ipswich Town FC win on 2026-12-30?", "Will Chelsea FC vs. Ipswich Town FC end in a draw?", "Will Satoshi move any Bitcoin in 2026?" })
                        Check(((string)translate.Invoke(null, [question, lang.Code])! == question) == (lang.Code == "en-US"), "预测问题语言错误 " + lang.Code);
                var logo = new Window { Width = 144, Height = 144, Content = VenueBrandLogos.CreateBadge(VenueBrandLogos.FindById("bitget"), 96) };
                logo.Show();
                Pump(150);
                Save(logo, "bitget");
                logo.Close();
                foreach (bool dark in new[] { true, false })
                {
                    shell.ApplyTheme(dark, persist: false);
                    shell.Width = dark ? 1600 : shell.MinWidth;
                    shell.Height = 900;
                    string color = dark ? "dark-" : "light-";
                    offline.MissingDepth = true;
                    Call(view, "SelectVenue", true);
                    Pump(320);
                    Save(shell, color + "missing");
                    Check(view.GetVisualDescendants().OfType<TextBlock>().Any(t => t.IsEffectivelyVisible &&
                        t.Text?.Contains("404") == true) && !Get<Button>(view, "_buy").IsEnabled, "缺失路由未指明原因");
                    offline.MissingDepth = false;
                    offline.ChannelResponse = _ => Task.FromResult("""{"ok":false,"code":"NO_CREDENTIALS"}""");
                    Call(view, "SelectVenue", true);
                    Pump(250);
                    Save(shell, color + "permission");
                    Check(!Get<Button>(view, "_sell").IsEnabled, "无权限可卖出");
                    offline.ChannelResponse = uri => Task.FromResult(uri.Query.Length == 0
                        ? """{"ok":true,"markets":[{"topic":"5","market":"12","title":"Bitcoin Up or Down - December 30","symbol":"BTCUSDT","directional":true,"start":1798648500000,"end":1798648800000,"chance":0.55}]}"""
                        : System.Text.Json.JsonSerializer.Serialize(new { ok = true, topic = "5", market = "12",
                            side = uri.Query.Contains("side=NO") ? "NO" : "YES", token = uri.Query.Contains("side=NO") ? "457" : "456",
                            bid = uri.Query.Contains("side=NO") ? .44 : .54, ask = uri.Query.Contains("side=NO") ? .46 : .56, bid_size = 10, ask_size = 12,
                            timestamp = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds() }));
                    Set(view, "_translateEvents", (Func<string[], string, Task<string[]>>)((titles, _) =>
                        Task.FromResult(titles)));
                    Call(view, "SelectVenue", true);
                    Pump(300);
                    Save(shell, color + "book");
                    var sourceButton = Get<Button>(view, "_venueButton");
                    if (sourceButton.GetType().Name == "MarketChannelPicker")
                    {
                        Click(sourceButton);
                        Pump(150);
                        var popup = Avalonia.Controls.Primitives.FlyoutBase.GetAttachedFlyout(sourceButton) as Flyout;
                        var panel = ((Control)popup!.Content!).GetVisualAncestors().OfType<FlyoutPresenter>().First();
                        var entries = ((Control)popup.Content!).GetVisualDescendants().OfType<Button>().ToList();
                        Check(entries.Count == 3 && entries.Count(b => b.Classes.Contains("seg-active")) == 1, "预测来源选中状态有误");
                        using var shot = new RenderTargetBitmap(PixelSize.FromSize(panel.Bounds.Size, 1), new Vector(96,96));
                        shot.Render(panel);
                        shot.Save(Path.Combine(folder, color + "source.png"));
                        popup.Hide();
                    }
                    else Check(false, "未复用行情来源菜单");
                    var assistant31 = new PrismQuantDesktop.Controls.LumenCopilotWindow(work, () => "prediction")
                        { ShowInTaskbar = false, ShowActivated = false, Width = dark ? 540 : 720 };
                    try
                    {
                        assistant31.Show();
                        Pump(180);
                        var research = assistant31.GetVisualDescendants().OfType<Button>().FirstOrDefault(b => b.Content?.ToString() == "事件复核");
                        Check(research != null, "助手缺少事件复核");
                        if (research != null) Click(research);
                        Pump(150);
                        Save(assistant31, color + "copilot");
                        var originalAction = offline.ActionResponse;
                        int calls = 0;
                        try
                        {
                            offline.ActionResponse = (path, payload) =>
                            {
                                calls++;
                                Check(path == "/api/copilot/chat" && payload.EnumerateObject().Count() == 1 &&
                                    payload.GetStr("prompt").Contains("价差 2.00") && !payload.GetStr("prompt").Contains("token"),
                                    "复核缺少盘口计算或发送了多余数据");
                                return new() { Content = new System.Net.Http.StringContent("""{"ok":true,"reply":"已复核模拟行情"}""") };
                            };
                            var send = assistant31.GetVisualDescendants().OfType<Button>().FirstOrDefault(b => b.Content as string == "发送本次摘要给模型复核");
                            if (send != null) Click(send);
                            Pump(350);
                            Check(calls == 1, "未发送本次事件复核");
                        }
                        finally { offline.ActionResponse = originalAction; }
                    }
                    finally { Call(assistant31, "EndSession"); }
                    Check(view.GetVisualDescendants().OfType<TextBlock>().Any(x => x.IsEffectivelyVisible && x.Text == "事件观察"), "缺少事件观察");
                    Check(Get<TextBlock>(view, "_depthState").Text?.Contains("买一") == true &&
                        view.GetVisualDescendants().OfType<TextBlock>().Any(t => t.IsEffectivelyVisible && t.Text?.StartsWith("盘口往返 ") == true && t.Text.EndsWith(" ms")),
                        "无盘口实测延迟");
                    Check(Get<TextBlock>(view, "_quoteSpread").Text?.StartsWith("2 ") == true, "价差未按实测盘口计算");
                    Click(Get<Button>(view, "_switchBinance"));
                    Pump(150);
                    Check(Get<Button>(view, "_buy").IsEnabled && Get<StackPanel>(view, "_ticket").IsEffectivelyVisible, "切换模拟来源后无法手动模拟");
                    Save(shell, color + "paper");
                    Call(view, "SelectVenue", false);
                    Click(Get<Button>(view, "_switchPoly"));
                    Call(view, "SelectVenue", true);
                    Pump(250);
                    Check(!Get<Button>(view, "_buy").IsEnabled, "切换回原模拟渠道后仍能买入");
                    var list = Get<SkiaMarketGrid>(view, "_contracts");
                    offline.ChannelResponse = uri => Task.FromResult(uri.Query.Length == 0
                        ? """{"ok":true,"markets":[{"topic":"6","market":"13","title":"Will Ipswich Town FC win on 2026-12-30?"},{"topic":"5","market":"12","title":"测试事件"}]}"""
                        : """{"ok":false,"code":"UNVERIFIED"}""");
                    Finish((Task)Call(view, "ReloadContracts")!);
                    Pump(180);
                    Check(list.SelectedItem is System.Text.Json.JsonElement selected32 && selected32.GetStr("market") == "12" && list.RowCount == 2 && !Get<Button>(view, "_buy").IsEnabled, "刷新事件改选了其他合约");
                    var findEvent = Get<TextBox>(view, "_contractSearch");
                    findEvent.Text = "伊普斯维奇";
                    Pump(180);
                    Check(list.RowCount == 1 && Get<TextBlock>(view, "_eventCount").Text == "1 / 2" &&
                        Get<TextBlock>(view, "_contractTitle").Text!.Contains("伊普斯维奇"), "翻译后筛选没有更新所选事件");
                    Save(shell, color + "filtered");
                    findEvent.Text = "测试事件";
                    Pump(100);
                    findEvent.Text = "";
                    Pump(100);
                    Check(list.SelectedItem is System.Text.Json.JsonElement restored && restored.GetStr("market") == "12", "未能选回原合约");
                    offline.ChannelResponse = _ => Task.FromResult("""{"ok":true,"markets":[{"topic":"6","market":"13","title":"Will Ipswich Town FC win on 2026-12-30?"}]}""");
                    Finish((Task)Call(view, "ReloadContracts")!);
                    Pump(180);
                    Check(list.SelectedItem == null && !Get<Button>(view, "_buy").IsEnabled, "原合约消失后自动换仓");
                    Save(shell, color + "expired");
                    Call(view, "SelectVenue", false);
                }
                foreach (bool dark in new[] { true, false })
                {
                    shell.ApplyTheme(dark, persist: false);
                    shell.Width = dark ? 1600 : shell.MinWidth;
                    string color = dark ? "dark-" : "light-";
                    offline.ChannelResponse = uri => Task.FromResult(uri.AbsolutePath == "/api/status" ?
                        System.Text.Json.JsonSerializer.Serialize(new { system = new { venue = work.ActiveTradfiVenue, active_domain = "tradfi", execution_mode = "paper" },
                          curves = new { paper_equity = new[] { new { date = "2026-12-28", equity = 100 }, new { date = "2026-12-29", equity = 103 }, new { date = "2026-12-30", equity = 101 } } } }) : "{}");
                    shell.NavigateTo("engine");
                    Pump(300);
                    var engine = (QuantEngineView)host.Content!;
                    Finish(engine.RefreshAsync());
                    Pump(150);
                    Save(shell, color + "equity");
                    Check(Get<List<ChartSeries>>(Get<LineChartControl>(engine,"_eqChart"),"_series").SingleOrDefault()?.Values.Count == 3,"看板模拟净值曲线未显示");
                    shell.NavigateTo("journal");
                    Pump(300);
                    Save(shell, color + "journal");
                    Check(Get<Button>(host.Content!, "_btnTabDetail").GetVisualAncestors().OfType<Border>().First().BorderThickness.Bottom == 0, "日志页签多余横线");
                    var search32 = Get<TextBox>(shell, "_topSearchBox");
                    search32.Focus();
                    Pump(120);
                    Check(search32.GetVisualDescendants().OfType<Border>().Single(b => b.Name == "SearchSurface").BorderThickness == default, "标题栏搜索仍有描边");
                    Save(shell, color + "focus");
                    shell.Focus();
                    shell.NavigateTo("settings");
                    Pump(250);
                    var settings32 = (SettingsView)host.Content!;
                    settings32.SelectSection("developer");
                    Pump(200);
                    var specs32 = Enumerable.Range(1, 8).ToDictionary(i => $"sample_{i}", i => new { label = $"测试参数 {i}", group = "strategy", type = "float", min = 0, max = 10 });
                    typeof(SettingsView).GetField("_lastSettingsSnapshot", Private)!.SetValue(settings32,
                        System.Text.Json.JsonSerializer.SerializeToElement(new { param_specs = specs32 }));
                    Call(settings32, "RenderDevParamGroup");
                    Pump(150);
                    var rows32 = Get<StackPanel>(settings32, "_devParamListSp");
                    rows32.BringIntoView();
                    Pump(160);
                    Save(shell, color + "developer");
                    Check(rows32.Children.Count == 8 && !rows32.Children.OfType<Border>().Any(x => x.BorderThickness.Bottom > 0), "开发者参数行多余横线");
                    settings32.SelectSection("crypto-ops");
                    Pump(200);
                    Save(shell, color + "crypto-ops");
                    shell.NavigateTo("trade");
                    Pump(250);
                    var desk32 = (TradeView)host.Content!;
                    Call(work, "SelectChannel", "crypto", "binance_spot");
                    offline.ChannelResponse = uri => Task.FromResult(uri.AbsolutePath.StartsWith("/api/terminal/") ? MarketResponse(uri) : "{}");
                    desk32.SelectMarketAndSymbol("crypto", "QQQUSDT");
                    Finish(desk32.RefreshAsync(false));
                    Pump(260);
                    Check(Get<List<CandleBar>>(Get<KlineChartControl>(desk32, "_klineChart"), "_bars").Count > 0, "永续主图没有行情");
                    Pump(180);
                    Save(shell, color + "qqq");
                    string Product32()
                    {
                        var feed = typeof(TradeView).GetProperty("Channel", Private)!.GetValue(desk32)!;
                        return feed.GetType().GetProperty("Product")!.GetValue(feed)!.ToString()!;
                    }
                    Check(Product32() == "perpetual", "传统资产永续仍使用现货");
                    Check(!(bool)typeof(TradeView).GetProperty("AccountRoute", Private)!.GetValue(desk32)!, "永续行情开放了现货下单");
                    Call(work, "SetAutoTradfiPerps", false);
                    Check(Product32() == "spot", "关闭自动行情无效");
                    Call(work, "SetAutoTradfiPerps", true);
                    desk32.SelectMarketAndSymbol("crypto", "NVDAUSDT");
                    Check(Product32() == "perpetual", "英伟达永续仍使用现货");
                    desk32.SelectMarketAndSymbol("crypto", "BTCUSDT");
                    Check(Product32() == "spot", "普通币种没有恢复现货");
                    Call(work, "SelectChannel", "crypto", "auto");
                    foreach (var (market, asset) in new[] { ("crypto", "BTCUSDT"), ("tradfi", "NVDA") })
                    {
                        desk32.SelectMarketAndSymbol(market, asset);
                        Pump(240);
                        Click(Get<Button>(desk32, "_limitOrder"));
                        Check(Get<Control>(desk32, "_limitRow").IsEffectivelyVisible, "限价输入未出现");
                        Click(Get<Button>(desk32, "_marketOrder"));
                        Finish(desk32.RefreshAsync(false));
                        Pump(180);
                        Check(!Get<bool>(desk32, "_limitSelected") && !Get<Control>(desk32, "_limitRow").IsVisible &&
                            Get<Button>(desk32, "_marketOrder").Classes.Contains("seg-active"), "市价单无法选中或刷新后回退");
                        if (market == "crypto")
                            Check(Get<Control>(desk32, "_visibleBalance").IsEffectivelyVisible, "盘口空余区没有显示买卖占比");
                        Save(shell, color + market);
                    }
                    desk32.SelectMarketAndSymbol("crypto", "CUSDT");
                    Check(Product32() == "spot", "同名股票误切换行情");
                }
                return Result();
            }
            if (folder.EndsWith("-notices"))
            {
                MotionEngine.ReduceMotion = true;
                shell.Width = 1600;
                shell.Height = 920;
                shell.ApplyTheme(true, persist: false);
                shell.NavigateTo("research");
                Pump(650);
                var researchTabs = Get<object>(host.Content!, "_tabs");
                var navigation = Get<Dictionary<string, Button>>(researchTabs, "_buttons");
                Check(navigation.Count == 11 && navigation.Values.All(b => b.GetVisualDescendants().OfType<Avalonia.Controls.Shapes.Path>()
                    .Any(icon => icon.IsEffectivelyVisible && icon.Data != null && icon.Bounds.Width > 0)), "研究台图标缺失");
                Save(shell, "research-icons");
                Click(navigation["factors"]);
                shell.ApplyTheme(false, persist: false);
                Pump(450);
                Save(shell, "research-selected");
                shell.Width = shell.MinWidth;
                Pump(300);
                Save(shell, "research-narrow");
                shell.ApplyTheme(true, persist: false);
                shell.NavigateTo("settings");
                bool changed = false;
                string mode = "paper";
                offline.ChannelResponse = uri => Task.FromResult(uri.AbsolutePath switch
                {
                    "/api/status" when uri.Query.Contains("binance") =>
                        """{"system":{"venue":"binance","execution_mode":"paper","active_domain":"crypto"}}""",
                    "/api/crypto/omni" => System.Text.Json.JsonSerializer.Serialize(new
                    {
                        venue = "binance", config = new { venue = "binance", execution_mode = "paper" },
                        alpha_x = new { venue = "binance", execution_mode = "paper", equity_usd = 100,
                            positions = changed ? new[] { new { symbol = "BTCUSDT", qty = 1, side = "SHORT" } } : [] }
                    }),
                    "/api/status" => System.Text.Json.JsonSerializer.Serialize(new
                    {
                        system = new { venue = "schwab", execution_mode = mode, active_domain = "tradfi" },
                        status = new { mode, equity = 100, positions = new Dictionary<string, int> { [changed ? "MSFT" : "NVDA"] = 2 } },
                        events = changed ? new[] { "order", "fill", "risk_reject" }.Select(kind => new
                            { time = "2026-12-30T12:01:00Z", @event = kind, data = new { symbol = "MSFT", mode, side = "BUY", quantity = 2 } }) : []
                    }),
                    _ => "{}"
                });
                void ReadNotices() { Finish((Task)Call(shell, "RefreshAccountTickerAsync")!); Pump(160); }
                NotificationCenterService.ClearAll();
                NotificationCenterService.DoNotDisturb = false;
                ReadNotices();
                Check(NotificationCenterService.UnreadCount == 0, "首次同步重复播放历史");
                changed = true;
                ReadNotices();
                var messages = NotificationCenterService.GetSnapshot();
                foreach (string key in new[] { "平仓", "开仓", "委托", "成交", "风控", "BTCUSDT", "MSFT", "NVDA" })
                    Check(messages.Any(i => (i.Title + i.Message).Contains(key)), "缺少提醒 " + key);
                var toast = Get<Border>(shell, "_toastBorder");
                Check(toast.IsVisible, "未弹出交易提醒");
                Save(shell, "paper-popup");
                ReadNotices();
                Check(messages.Count == NotificationCenterService.UnreadCount, "轮询重复播报");
                shell.ToggleNotificationCenter();
                Pump(240);
                Save(shell, "paper-list");
                shell.ToggleNotificationCenter();
                NotificationCenterService.DoNotDisturb = true;
                toast.IsVisible = false;
                mode = "live";
                ReadNotices();
                changed = false;
                ReadNotices();
                Check(!toast.IsVisible && NotificationCenterService.GetSnapshot().Any(i => i.Title.Contains("实盘") && i.Title.Contains("开仓")), "免打扰应静默收录实盘开仓");
                NotificationCenterService.DoNotDisturb = false;
                shell.ApplyTheme(false, persist: false);
                shell.Width = shell.MinWidth;
                changed = true;
                ReadNotices();
                Save(shell, "live-popup");
                Get<WorkstationHost>(shell, "_host").TogglePrivacyMask();
                Pump(100);
                Check(!toast.IsVisible, "隐匿未撤下提醒");
                var stream = Activator.CreateInstance(typeof(MainWindow).Assembly.GetType("PrismQuantDesktop.Services.AccountNotices")!)!;
                void Radar(int minute, int qty)
                {
                    var sample = System.Text.Json.JsonSerializer.SerializeToElement(new {
                        generated_utc = $"2026-12-30T12:{minute:00}:00Z",
                        positions = new[] { new { symbol = "TEST", quantity = 0, short_quantity = qty } }
                    });
                    Call(stream, "Read", "样例", "live", sample, sample, default(System.Text.Json.JsonElement), false);
                }
                int start = NotificationCenterService.UnreadCount;
                Radar(1, 0);
                Radar(2, 2);
                Radar(1, 0);
                Call(stream, "Read", "样例", "live", default(System.Text.Json.JsonElement), default(System.Text.Json.JsonElement), default(System.Text.Json.JsonElement), false);
                Check(NotificationCenterService.UnreadCount == start + 1 && NotificationCenterService.GetSnapshot().Any(i => i.Message.Contains("开空 2")), "空头或过期快照处理错误");
                Radar(3, 0);
                Check(NotificationCenterService.UnreadCount == start + 2 && NotificationCenterService.GetSnapshot().Any(i => i.Message.Contains("平空 2")), "空头平仓缺失");
                void Change(bool on)
                {
                    var sample = System.Text.Json.JsonSerializer.SerializeToElement(new {
                        positions = new Dictionary<string, int>(), events = Array.Empty<object>(),
                        safe_paused = on, dd_circuit_latched = on,
                        alerts = on ? new[] { new { level = "red", code = "TEST" } } : [],
                        open_orders = on ? new[] { new { order_id = "test", symbol = "TEST", status = "NEW" } } : [],
                        closed_trades = on ? new[] { new { symbol = "TEST", quantity = 1, exit_price = 150 } } : []
                    });
                    Call(stream, "Read", "样例", "live", sample, sample, sample, false);
                }
                Change(false);
                Change(true);
                Change(true);
                Check(NotificationCenterService.UnreadCount == start + 7, "活动委托、平仓成交、熔断、风险警报或安全暂停漏报或重报");
                return Result();
            }
            if (folder.EndsWith("-guide"))
            {
                MotionEngine.ReduceMotion = true;
                foreach (bool dark in new[] { true, false })
                {
                    shell.ApplyTheme(dark, persist: false);
                    Setup(dark ? "dark-" : "light-", dark);
                    shell.ApplyBackdrop("liquid", persist: false);
                    shell.NavigateToSettingsSection("general");
                    Pump(150);
                    Check(shell.GetVisualDescendants().Any(x => x.GetType().Name == "GuideSky"), "主窗缺少引导背景");
                    Save(shell, dark ? "dark-liquid" : "light-liquid");
                    shell.ApplyBackdrop("solid", persist: false);
                    Check(!shell.GetVisualDescendants().Any(x => x.GetType().Name == "GuideSky"), "切回纯色后仍有渐变");
                }
                return Result();
            }

            if (folder.EndsWith("-workshop")) return CheckWorkshopOnly(shell, host, Save);
            if (folder.EndsWith("-edges"))
            {
                shell.NavigateTo("home");
                var grid = Get<Grid>(shell, "_mainBlurGrid");
                void Inspect(string label, WindowState state)
                {
                    Pump(620);
                    var screen = shell.Screens.ScreenFromWindow(shell)!;
                    var area = state == WindowState.Maximized ? screen.WorkingArea : screen.Bounds;
                    var tl = grid.PointToScreen(default);
                    var br = grid.PointToScreen(new Point(grid.Bounds.Width, grid.Bounds.Height));
                    Console.WriteLine($"{label} {shell.WindowState} {shell.RenderScaling} {shell.OffScreenMargin} {area} {tl} {br}");
                    Check(shell.WindowState == state && Math.Abs(tl.X - area.X) <= 1 && Math.Abs(tl.Y - area.Y) <= 1 &&
                          Math.Abs(br.X - area.Right) <= 1 && Math.Abs(br.Y - area.Bottom) <= 1, label + "工作区与屏幕边界不符");
                    Save(shell, label);
                }
                shell.ApplyTheme(true, persist: false);
                shell.WindowState = WindowState.Maximized;
                Inspect("max", WindowState.Maximized);
                shell.ToggleWallboardMode();
                Inspect("wall", WindowState.FullScreen);
                shell.ApplyTheme(false, persist: false);
                shell.ToggleWallboardMode();
                Inspect("restored", WindowState.Maximized);
                shell.WindowState = WindowState.Normal;
                Pump(350);
                Check(grid.TranslatePoint(default, shell) == new Point(0, 0), "还原窗口后不应有额外边距");
                return Result();
            }

            if (folder.EndsWith("-entry"))
            {
                foreach (bool dark in new[] { true, false })
                {
                    shell.ApplyTheme(dark, persist: false);
                    ReviewEntry(dark ? "dark-en-" : "light-en-");
                    Portal(dark ? "dark-zh-login" : "light-zh-login", 768, false);
                    Portal(dark ? "dark-zh-compact" : "light-zh-compact", 390, false);
                }
                return Result();
            }

            if (folder.EndsWith("-lab"))
            {
                CheckResearchLab(shell, offline, Save);
                return Result();
            }

            if (folder.EndsWith("-dispatcher"))
            {
                shell.NavigateTo("research");
                Pump(550);
                var desk = (ResearchView)host.Content!;
                string sample = "{}";
                offline.ChannelResponse = uri => Task.FromResult(uri.AbsolutePath == "/api/research/dispatcher/status" ? sample : "{}");
                foreach (bool dark in new[] { true, false })
                {
                    shell.Width = dark ? 1160 : 1600;
                    shell.Height = dark ? 720 : 920;
                    shell.ApplyTheme(dark, persist: false);
                    MotionEngine.ReduceMotion = dark;
                    desk.OpenSubTab("backtest");
                    desk.OpenSubTab("ai");
                    var active = Get<Dictionary<string, Control>>(desk, "_tabPanes")["ai"];
                    Check(MotionEngine.Enabled ? active.Opacity < 1 : active.Opacity == 1, "调度台入场未遵循动效设置");
                    Pump(500);
                    var pane = Get<Dictionary<string, Control>>(desk, "_dispatchPages")["progress"];
                    Check(active.Opacity == 1 && pane.IsEffectivelyVisible && pane.Opacity == 1, "快速切换后调度进度未归位");
                    var prefix = dark ? "dark-" : "light-";
                    Console.WriteLine($"调度台 {shell.ClientSize}，缩放 {shell.RenderScaling}，动效启用 {MotionEngine.Enabled}");
                    void Show(string state, string data, bool zoom = false)
                    {
                        sample = data;
                        Finish(desk.RefreshAsync());
                        Pump(200);
                        var labels = pane.GetVisualDescendants().OfType<TextBlock>().Where(t => t.IsEffectivelyVisible).ToArray();
                        var sizes = labels.Select(t => t.FontSize).ToArray();
                        if (zoom) foreach (var text in labels) text.FontSize *= 1.25;
                        shell.UpdateLayout();
                        var key = prefix + state;
                        Save(shell, key);
                        Check(labels.Where(t => !string.IsNullOrEmpty(t.Text)).All(HasAllText), key + " 调度信息显示不全");
                        Check(labels.All(t => t.TextLayout.TextLines.Count < 2 || t.TextLayout.TextLines[^1].Width > t.FontSize + 1),
                            key + " 调度记录有单字折行");
                        string details = string.Join(" ", labels.Select(t => t.Text));
                        Check(details.Contains("最近检查") && details.Contains("最近完整报告") && details.Contains("事件调度") &&
                            (state == "missing" ? !details.Contains("2025-") : details.Contains("2025-") &&
                                details.Contains(state == "waiting" ? "等待触发条件" : "待复核")), key + " 缺少检查、报告或事件证据");
                        for (int i = 0; i < labels.Length; i++) labels[i].FontSize = sizes[i];
                    }
                    Show("waiting", DispatchSample());
                    var once = Get<Button>(desk, "_btnDispOnce");
                    Check(once.Focus(NavigationMethod.Tab), "手动调度无法键盘聚焦");
                    Show("review", DispatchSample("revalidation", pending: 3), true);
                    Show("missing", "{}");
                }
                return Result();
            }

            if(folder.EndsWith("-desk"))
            {
                MotionEngine.ReduceMotion = true;
                foreach(bool night in new[]{true,false})
                {
                    shell.Width = night ? 1160 : 1600;
                    shell.Height = night ? 720 : 920;
                    shell.ApplyTheme(night, persist:false);
                    ReviewResearch(night ? "dark-" : "light-");
                }
                return Result();
            }

            MotionEngine.ReduceMotion = true;
            foreach (bool dark in new[] { true, false })
            {
                string prefix = dark ? "dark-" : "light-";
                shell.Width = dark ? 1160 : 1600;
                shell.Height = dark ? 720 : 920;
                shell.ApplyTheme(dark, persist: false);
                ReviewSaltControls(prefix);
                ReviewEntry(prefix + "en-");
                Portal(prefix + "login", 768, false);
                Portal(prefix + "compact", 390, false);
                Portal(prefix + "lock", 768, true);
                Setup(prefix, dark);
                var guide = new OnboardingWindow(Get<WorkstationHost>(shell, "_host"))
                {
                    ShowActivated = false, ShowInTaskbar = false,
                };
                try
                {
                    guide.Show();
                    Pump(200);
                    for (int index = 0; index < 5; index++)
                    {
                        Call(guide, "MoveTo", index);
                        Pump(110);
                        Save(guide, prefix + "guide-" + (index + 1));
                    }
                    Check(!Get<CheckBox>(guide, "_apply").IsChecked.GetValueOrDefault(), prefix + "引导默认覆盖策略");
                    int writes = 0;
                    var deny = offline.ActionResponse;
                    offline.ActionResponse = (path, body) => { if (path == "/api/settings") writes++; return deny!(path, body); };
                    Finish((Task)Call(guide, "CompleteAsync", false, false)!);
                    Check(writes == 0 && !guide.Completed && guide.IsVisible, prefix + "引导误报保存成功或写入策略");
                    offline.ActionResponse = deny;
                }
                finally { guide.Close(); }
                var top = Get<Border>(shell, "_topBarBorder");
                var brand = top.GetVisualDescendants().OfType<StackPanel>().Single(c => c.Name == "WindowBrand");
                var center = brand.TranslatePoint(new Point(brand.Bounds.Width / 2, 0), top);
                Check(center is { } p && Math.Abs(p.X - top.Bounds.Width / 2) <= 1, prefix + "品牌未对齐整窗中心");
                Check(HasBrandFrame(brand), prefix + "主窗品牌外框缺失");
                var nav = Get<object>(shell, "_navigation");
                var items = Get<Dictionary<string, Button>>(nav, "_buttons").Values;
                Check(items.All(item => ((Grid)item.Content!).RowDefinitions.Count <= 1),
                    prefix + "仍在图标下方堆叠短名称");
                Check(items.All(item => item.GetVisualDescendants().OfType<TextBlock>()
                    .Any(t => t.Classes.Contains("rail-label") && t.IsEffectivelyVisible) == (shell.ClientSize.Width >= UiScale.Full)),
                    prefix + "宽窗需显示完整名称，紧凑栏只保留图标");
                shell.ApplyBackdrop("acrylic", persist: false);
                var previousRead = offline.ChannelResponse;
                var tradingHost = Get<WorkstationHost>(shell, "_host");
                offline.ChannelResponse = uri => Task.FromResult(uri.AbsolutePath switch
                {
                    "/api/settings" => System.Text.Json.JsonSerializer.Serialize(new
                    {
                        config = new { venue = "schwab", market_track = "us_equity", execution_mode = "paper",
                            live_auto_trade_enabled = false, strategy_mode = "core_index", crypto_strategy_mode = "pure_math_cta",
                            live_tradfi_capital_cap_usd = 100, futures_live_capital_cap_usd = 100,
                            live_unlock_all_strategies = false, prediction_live_enabled = false, updated_at = "2026-10-01T12:00:00+00:00",
                            dry_run_orders = false, crypto_exec_mode = "usdm_futures", crypto_trade_scope = "crypto_major", futures_leverage = 3 },
                        security_vault = new { enrolled = true, @sealed = false }
                    }),
                    "/api/status" => System.Text.Json.JsonSerializer.Serialize(new
                    {
                        kill_switch = false,
                        system = new { venue = "schwab", execution_mode = "paper", active_domain = "tradfi", live_auto_trade_enabled = false,
                            live_credentials_ready = true, config_updated_at = "2026-10-01T12:00:00+00:00", dry_run_orders = false,
                            crypto_exec_mode = "usdm_futures", crypto_trade_scope = "crypto_major", futures_leverage = 3 },
                        status = new { venue = "schwab", domain = "tradfi", mode = "paper", dry_run = false, heartbeat_utc = DateTimeOffset.UtcNow.ToString("o") }
                    }),
                    _ => "{}"
                });
                var execution = new ExecutionModeWindow(tradingHost) { ShowInTaskbar = false, ShowActivated = false };
                try
                {
                    execution.Show(shell);
                    Pump(280);
                    Save(execution, prefix + "authorization");
                    execution.Width = execution.MinWidth;
                    execution.Height = execution.MinHeight;
                    Pump(160);
                    Save(execution, prefix + "authorization-small");
                }
                finally { execution.Close(); offline.ChannelResponse = previousRead; }
                offline.ChannelResponse = uri => Task.FromResult(uri.AbsolutePath switch
                {
                    "/api/risk/portfolio-analytics" => System.Text.Json.JsonSerializer.Serialize(PredictionSample()),
                    "/api/reconcile/status" => """{"ok":true,"rows":[{"status":"UNVERIFIED"}]}""",
                    "/api/status" when uri.Query.Contains("venue=schwab") => BrokerSample("schwab"),
                    _ => "{}"
                });
                var assistant = new PrismQuantDesktop.Controls.LumenCopilotWindow(Get<WorkstationHost>(shell, "_host"), () => "risk")
                    { ShowInTaskbar = false, ShowActivated = false, Width = dark ? 540 : 720 };
                try
                {
                    assistant.Show();
                    Pump(160);
                    int writes = offline.OtherWrites;
                    Finish((Task)Call(assistant, "HandlePromptAsync", "__SOURCES__")!);
                    Finish((Task)Call(assistant, "HandlePromptAsync", "__RECONCILE__")!);
                    Finish((Task)Call(assistant, "HandlePromptAsync", "__WEIGHTS__")!);
                    Finish((Task)Call(assistant, "HandlePromptAsync", "我的实盘持仓")!);
                    Pump(80);
                    Check(assistant.GetVisualDescendants().OfType<TextBlock>().Any(x => x.Text?.Contains("SPY") == true && x.Text.Contains("600.00")),
                        prefix + "自然语言实盘查询没有显示已核实的持仓");
                    Check(offline.OtherWrites == writes && Get<List<Dictionary<string, string>>>(assistant, "_chatHistory").Count == 0,
                        prefix + "只读检查写入模型对话或发送操作请求");
                    Pump(160);
                    Check(assistant.GetVisualDescendants().OfType<TextBlock>().Any(x => x.Text == "AI Copilot"),
                        prefix + "助手名称被反向翻译");
                    Save(assistant, prefix + "assistant");
                }
                finally { Call(assistant, "EndSession"); offline.ChannelResponse = previousRead; }
                shell.ApplyBackdrop("solid", persist: false);
                var pages = folder.EndsWith("-quotes") ? "trade prediction" : folder.EndsWith("-orders") ? "crypto prediction" :
                    "home terminal market live trade crypto prediction research engine mission risk journal settings";
                foreach (var key in pages.Split(' '))
                {
                    shell.NavigateTo(key);
                    if (key == "settings")
                    {
                        shell.UpdateLayout();
                        var icons = Get<Dictionary<string, Control>>(host.Content!, "_catIcons");
                        var before = icons.Values.Select(i => (i, i.Bounds, i.Opacity, i.RenderTransform?.Value)).ToArray();
                        var stable = icons.Count > 0 && icons.Values.All(i => i.Opacity == 1 && i.Bounds.Width == UiScale.ItemIcon);
                        for (int sample = 0; sample < 25; sample++)
                        {
                            Pump(16);
                            stable &= before.SequenceEqual(icons.Values.Select(i => (i, i.Bounds, i.Opacity, i.RenderTransform?.Value)));
                        }
                        Check(stable, prefix + "设置图标在进入后发生缩放或替换");
                    }
                    else Pump(220);
                    Check(Get<string>(shell, "_activeKey") == key && host.Content is Control { Opacity: 1 },
                        prefix + key + " 减少动效时页面未就绪");
                    Save(shell, prefix + key);
                    if (key == "prediction")
                    {
                        var rail = Get<object>(shell, "_navigation");
                        var events = Get<object>(host.Content!, "_tabs");
                        var railButton = Get<Dictionary<string, Button>>(rail, "_buttons")[key];
                        var tabButton = Get<Dictionary<string, Button>>(events, "_buttons")["events"];
                        foreach (var (part, button, marker) in new[] {
                            ("rail", railButton, Get<Border>(rail, "_marker")),
                            ("tab", tabButton, Get<Border>(events, "_selection")) })
                        {
                            var bounds = button.Bounds;
                            button.Focus(Avalonia.Input.NavigationMethod.Pointer);
                            Pump(140);
                            Save(shell, prefix + part + "-click");
                            Check(button.IsFocused && marker.IsEffectivelyVisible && marker.Opacity == 1,
                                prefix + part + " 点击后选中动效层不可见");
                            shell.FocusManager!.ClearFocus();
                            button.Focus(Avalonia.Input.NavigationMethod.Tab);
                            Pump(100);
                            Save(shell, prefix + part + "-keyboard");
                            Check(button.IsFocused && button.Classes.Contains(":focus-visible"), prefix + part + " 键盘焦点不可见");
                            Check(button.Bounds == bounds && button.BorderThickness == default && button.FocusAdorner == null,
                                prefix + part + " 导航仍有焦点描边或位置变化");
                        }
                    }
                    if (key == "home" && LocaleService.IsDefaultChinese)
                    {
                        var labels = Get<Control>(shell, "_navigation").GetVisualDescendants().OfType<TextBlock>()
                            .Where(x => x.IsEffectivelyVisible && x.Classes.Contains("rail-label"));
                        Check(labels.All(x => x.Text?.Any(c => c >= '一' && c <= '鿿') == true),
                            prefix + " 返回中文时导航残留其他语言");
                    }
                    if (key == "research" && host.Content is Control desk)
                    {
                        var markets = Get<ComboBox>(desk, "_cmbMarket");
                        markets.IsDropDownOpen = true;
                        Pump(250);
                        var option = markets.ContainerFromIndex(0);
                        var popup = option == null ? null : TopLevel.GetTopLevel(option);
                        Check(popup != null && popup != shell && popup.TransparencyLevelHint.Contains(WindowTransparencyLevel.AcrylicBlur),
                            prefix + "下拉菜单未请求亚克力材质");
                        if (popup != null && popup != shell)
                        {
                            Check(IsRoundedMenu(popup), prefix + "下拉菜单的系统材质未按实际尺寸裁圆角");
                            Check(popup.GetVisualDescendants().OfType<Border>().Any(x => x.Name == "PopupBorder" &&
                                x.Background is ISolidColorBrush { Color.A: > 0 and < 255 }), prefix + "菜单底色挡住模糊层");
                            using var frame = new RenderTargetBitmap(PixelSize.FromSize(popup.Bounds.Size, 1), new Vector(96, 96));
                            frame.Render(popup);
                            frame.Save(Path.Combine(folder, prefix + "market-menu.png"));
                        }
                        markets.IsDropDownOpen = false;
                    }
                    if (key == "crypto" && host.Content is Control derivatives)
                    {
                        Call(derivatives, "SelectTab", "paper");
                        Pump(150);
                        var previous = Get<System.Text.Json.JsonElement>(derivatives, "_data");
                        using var example = System.Text.Json.JsonDocument.Parse("""{"config":{"crypto_trade_scope":"both","crypto_leverage_mode":"auto","futures_margin_mode":"ISOLATED","futures_max_risk_per_trade_pct":1.5,"crypto_breakeven_r":1.7}}""");
                        Set(derivatives, "_data", example.RootElement);
                        Call(derivatives, "RenderPaper");
                        Pump(80);
                        Save(shell, prefix + "execution");
                        foreach (var group in new[] { "_scope", "_leverage" })
                        {
                            var options = Get<Grid>(derivatives, group).Children.OfType<Button>().ToArray();
                            Check(options.Length == (group == "_scope" ? 3 : 8) &&
                                options.Single(x => x.Classes.Contains("seg-active")).Tag?.ToString() ==
                                (group == "_scope" ? "both" : "auto"), prefix + group + " 执行选项回显错误");
                        }
                        var optionsScroll = Get<Grid>(derivatives, "_leverage").GetVisualAncestors().OfType<ScrollViewer>().First();
                        Check(optionsScroll.Extent.Height <= optionsScroll.Viewport.Height + 1, prefix + "杠杆选项未完整显示");
                        var language = LocaleService.CurrentLanguage;
                        LocaleService.SetLanguage("en-US", false);
                        Call(shell, "RefreshStatusLanguage");
                        LocaleService.ApplyToTree(shell);
                        Pump(150);
                        Save(shell, prefix + "execution-en");
                        LocaleService.SetLanguage(language, false);
                        Call(shell, "RefreshStatusLanguage");
                        LocaleService.ApplyToTree(shell);
                        Set(derivatives, "_data", previous);
                        Call(derivatives, "RenderPaper");
                        Call(derivatives, "SelectTab", "compare");
                    }
                    if (key == "settings")
                    {
                        var drawer = Get<PrismQuantDesktop.Controls.EngineDockDrawer>(shell, "_engineDrawer");
                        drawer.SetExpanded(true);
                        Pump(250);
                        Save(shell, prefix + "monitor-open");
                        drawer.SetExpanded(false);
                        Pump(250);
                    }
                    if (key == "home")
                    {
                        var bottom = Get<PrismQuantDesktop.Controls.EngineDockDrawer>(shell, "_engineDrawer");
                        var entries = Get<Dictionary<string, Button>>(bottom, "_tabBtns");
                        Check(entries.Count == 6 && entries.Values.All(b => b.Bounds.Height == UiScale.BottomBar &&
                            b.Bounds.Y == entries.Values.First().Bounds.Y), prefix + "账户栏未保持单行");
                        Check(host.TranslatePoint(new Point(0, host.Bounds.Height), bottom) is { Y: <= 0.5 },
                            prefix + "收起的账户栏遮挡主工作区");
                        foreach (var (id, tab) in entries)
                        {
                            Click(tab);
                            Check(bottom.IsExpanded && Get<string>(bottom, "_activeTab") == id, prefix + "账户栏未切换 " + id);
                        }
                        Pump(100);
                        Click(entries["risk"]);
                        Pump(100);
                        Check(Get<Border>(bottom, "_bodyHost").Child is ScrollViewer { Content: TextBlock }, prefix + "重复打开风控对账失败");
                        bottom.SetExpanded(false);
                        Pump(300);
                    }
                    var initialLocale = LocaleService.CurrentLanguage;
                    if (key == "home")
                    {
                        foreach (string code in new[] { "de-DE", "ja-JP" })
                        {
                            LocaleService.SetLanguage(code, persist: false);
                            Call(shell, "RefreshStatusLanguage");
                            LocaleService.ApplyToTree(shell);
                            Pump(240);
                            Check(Get<TextBlock>(host.Content!, "_pulseTitle").Text!.StartsWith(LocaleService.Tr("指数基金与板块")),
                                prefix + code + " 板块仍沿用上一次语言");
                        }
                        Check(Get<TextBlock>(host.Content!, "_txtChartMeta").Text?.Contains("First value") != true, prefix + "图表时间仍包含英文");
                        Save(shell, prefix + "japanese-home");
                    }
                    LocaleService.SetLanguage("en-US", persist: false);
                    // 隔离窗口跳过启动事件，在此同步常驻行情栏和时钟。
                    Call(shell, "RefreshStatusLanguage");
                    if (host.Content is SettingsView englishSettings) englishSettings.OnLocaleChanged();
                    LocaleService.ApplyToTree(shell);
                    Pump(110);
                    Save(shell, prefix + "english-" + key);
                    if (key == "settings")
                    {
                        var shortcuts = Get<Dictionary<string, Button>>(host.Content!, "_catBtns")["keyboard"];
                        var label = shortcuts.GetVisualDescendants().OfType<TextBlock>().First(t => t.IsEffectivelyVisible);
                        Check(label.TextLayout.WidthIncludingTrailingWhitespace <= label.Bounds.Width + 1,
                            prefix + "快捷键分类名称超过可用宽度");
                    }
                    var untranslated = shell.GetVisualDescendants().OfType<TextBlock>()
                        .Where(x => x.IsEffectivelyVisible && x.Text?.Any(c => c >= '一' && c <= '鿿') == true)
                        .Select(x => x.Text).Distinct().ToArray();
                    Check(untranslated.Length == 0, prefix + key + " 英文页面残留中文 " + string.Join(" / ", untranslated));
                    Check(LocaleService.Tr("本页 3 项未保存") == "Unsaved changes · 3", "未翻译设置编辑状态");
                    LocaleService.SetLanguage(initialLocale, persist: false);
                    Call(shell, "RefreshStatusLanguage");
                    if (host.Content is SettingsView restoredSettings) restoredSettings.OnLocaleChanged();
                    LocaleService.ApplyToTree(shell);
                    Pump(110);

                    if (host.Content is Control pageRoot)
                    {
                        shell.ApplyBackdrop("acrylic", persist: false);
                        Pump(80);
                        var panes = pageRoot.GetVisualDescendants().OfType<Border>().Where(b => b.IsEffectivelyVisible &&
                            (b.Classes.Contains("bento-pane") || b.Classes.Contains("settings-group"))).ToList();
                        if (key is "home" or "terminal" or "trade" or "research" or "settings")
                            Check(panes.Count > 0, prefix + key + " 缺少可见材质分组");
                        Check(pageRoot is not UserControl { Background: ISolidColorBrush { Color.A: > 150 } }
                            && panes.All(b => b.Background is ISolidColorBrush { Color.A: > 0 and < 150 }
                                && b.CornerRadius == UiScale.Medium), prefix + key + " 工作区或面板盖住玻璃背景");
                        if (pageRoot is HomeView dashboard)
                        {
                            // 后台轮询也应读到本用例选择的时区，避免空设置将北京时间重置为本机。
                            offline.ChannelResponse = uri => Task.FromResult(uri.AbsolutePath == "/api/settings"
                                ? """{"display_timezone":"Asia/Shanghai"}"""
                                : uri.AbsolutePath == "/api/status" && uri.Query.Contains("venue=schwab")
                                    ? BrokerSample("schwab") : "{}");
                            try
                            {
                                Finish(dashboard.RefreshAsync());
                                shell.ApplyBackdrop("mica", persist: false);
                                Pump(160);
                                Save(shell, prefix + "home-mica");
                                double previousWidth = shell.Width;
                                shell.Width = 1600;
                                using var indicesSample = System.Text.Json.JsonDocument.Parse("""
                                    {"tradfi_realtime":{"mtm":{"indices":[
                                    {"id":"sp500","price":5400.25,"change_pct":0.5},
                                    {"id":"dow","price":415.00,"is_etf_fallback":true},
                                    {"id":"nasdaq","price":17250.5,"change_pct":-1.2}]}}}
                                    """);
                                Call(shell, "UpdateIndices", indicesSample.RootElement);
                                Pump(350);
                                string strip = Get<TextBlock>(shell, "_indices").Text!;
                                Check(strip.Contains("DJI —") && strip.Contains("SPX 5400.25") && strip.Contains("IXIC 17250.50")
                                    && strip.Contains("◷"), prefix + "指数误用基金价格或未标注过期");
                                var weights = Get<Border>(dashboard, "_weightsPanel");
                                var table = Get<Grid>(dashboard, "_detailsPane");
                                Check(weights.IsEffectivelyVisible && weights.Child != null &&
                                    table.TranslatePoint(new Point(table.Bounds.Width, 0), weights)?.X <= -UiScale.Gap,
                                    prefix + "持仓和集中度未分栏");
                                var quotes = Get<Dictionary<string, System.Text.Json.JsonElement>>(shell, "_publicIndices");
                                quotes["dow"] = System.Text.Json.JsonSerializer.SerializeToElement(new { price = 43321.5, source = "Yahoo Finance" });
                                Call(shell, "RenderIndices");
                                Pump(150);
                                var ticker = Get<TextBlock>(shell, "_indices");
                                Check(ticker.Text!.Contains("DJI 43321.50") && !ticker.Text.Contains("—") && ticker.Bounds.Width > 0,
                                    prefix + "底栏缺少公开指数补价");
                                Save(shell, prefix + "home-split");
                                quotes.Clear();
                                shell.Width = previousWidth;
                                Call(shell, "UpdateIndices", default(System.Text.Json.JsonElement));
                                Pump(180);
                                var source = Get<Button>(dashboard, "_sourceButton");
                                var latency = Get<Button>(dashboard, "_latBtn");
                                Check(source.IsEffectivelyVisible && source.Bounds.Right <= latency.Bounds.Left &&
                                    UiFactory.ResBrush("SurfacePanelBrush") is ISolidColorBrush { Color.A: >= 100 and < 150 },
                                    prefix + "盘别和延迟重叠或云母模块层次不足");
                                LocaleService.InstallRuntimeHooks();
                                var clock = typeof(HomeView).Assembly.GetType("PrismQuantDesktop.Services.DisplayClock")!.GetMethod("Select")!;
                                clock.Invoke(null, ["Asia/Shanghai"]);
                                var originalLanguage = LocaleService.CurrentLanguage;
                                Call(shell, "UpdateBackendBadge", true);
                                try
                                {
                                    foreach (var language in new[] { "en-US", "de-DE", "ja-JP", "zh-TW", "ko-KR", "es-ES", "fr-FR" })
                                    {
                                        LocaleService.SetLanguage(language, persist: false);
                                        Call(shell, "RefreshStatusLanguage");
                                        LocaleService.ApplyToTree(shell);
                                        Pump(150);
                                        Finish(dashboard.RefreshAsync());
                                        Finish((Task)Call(shell, "RefreshAccountTickerAsync")!);
                                        Pump(90);
                                        var liveTab = Get<Button>(dashboard, "_liveSource");
                                        var paperTab = Get<Button>(dashboard, "_paperSource");
                                        Check(liveTab.IsEffectivelyVisible && paperTab.IsEffectivelyVisible &&
                                            liveTab.Bounds.Right <= latency.Bounds.Left && liveTab.Content?.ToString() == LocaleService.Tr("实盘只读"),
                                            prefix + language + " 盘别与接口测速重叠或翻译错误");
                                        Check(!Get<TextBlock>(shell, "_tickerMarketTxt").Text!.Contains("美东") &&
                                            !Get<TextBlock>(shell, "_statusPingTxt").Text!.Contains(" ms"), prefix + language + " 时间或引擎状态混用");
                                        var left = Get<TextBlock>(shell, "_tickerEquityTxt");
                                        Check(left.Text?.StartsWith(LocaleService.Tr("嘉信理财")) == true, prefix + language + " 底栏残留上一语言");
                                        Save(shell, prefix + "source-" + language);
                                    }
                                }
                                finally
                                {
                                    LocaleService.SetLanguage(originalLanguage, persist: false);
                                    Call(shell, "RefreshStatusLanguage");
                                    LocaleService.ApplyToTree(shell);
                                    Pump(200);
                                    Finish(dashboard.RefreshAsync());
                                    Pump(140);
                                }
                                Check(Get<Button>(dashboard, "_paperSource").Content?.ToString() == "模拟盘", prefix + "切回简体中文残留上一语言");
                                Finish((Task)Call(shell, "RefreshAccountTickerAsync")!);
                                Pump(180);
                                Check(Get<TextBlock>(shell, "_tickerEquityTxt").Text!.Contains("嘉信理财") &&
                                    Get<TextBlock>(shell, "_statusClockTxt").Text!.StartsWith("北京"), prefix + "底栏没有恢复中文或北京时间");
                                Save(shell, prefix + "source-zh-CN");
                                var config = HomeLayoutService.Current;
                                var initialSource = config.StockSource;
                                try
                                {
                                    Click(Get<Button>(dashboard, "_paperSource"));
                                    Pump(220);
                                    Finish(dashboard.RefreshAsync());
                                    Finish((Task)Call(shell, "RefreshAccountTickerAsync")!);
                                    Pump(180);
                                    Check(config.StockSource == "paper" && Get<TextBlock>(dashboard, "_txtEquity").Text == "--" &&
                                          Get<TextBlock>(shell, "_tickerEquityTxt").Text!.Contains("模拟") &&
                                          !Get<TextBlock>(shell, "_tickerEquityTxt").Text!.Contains("3,201"), prefix + "模拟账本混入实盘金额");
                                    Save(shell, prefix + "paper-tab");
                                    Click(Get<Button>(dashboard, "_liveSource"));
                                    Pump(220);
                                    Finish(dashboard.RefreshAsync());
                                    Finish((Task)Call(shell, "RefreshAccountTickerAsync")!);
                                    Pump(180);
                                    Check(config.StockSource == "live" && Get<TextBlock>(dashboard, "_txtEquity").Text!.Contains("3,201") &&
                                          Get<TextBlock>(shell, "_tickerEquityTxt").Text!.Contains("实盘只读"), prefix + "点击实盘未切换至同渠道只读资产");
                                    Save(shell, prefix + "live-tab");
                                }
                                finally
                                {
                                    Call(dashboard, "SelectSource", initialSource);
                                    Call(shell, "UpdateBackendBadge", false);
                                    clock.Invoke(null, [""]);
                                    Pump(180);
                                }
                                shell.ApplyBackdrop("acrylic", persist: false);
                                Pump(100);
                            }
                            finally { offline.ChannelResponse = previousRead; }
                        }
                        if (key == "journal")
                        {
                            Call(pageRoot, "ApplyStatusEvents", System.Text.Json.JsonSerializer.SerializeToElement(new
                            {
                                events = new[] { new { time = "2026-04-20T19:14:00+00:00", @event = "venue_reload",
                                    data = new { from_venue = "binance", to_venue = "schwab", to_mode = "tradfi" } } }
                            }));
                            Pump(100);
                            Save(shell, prefix + "log-detail");
                        }
                        if (key == "risk")
                        {
                            var none = default(System.Text.Json.JsonElement);
                            var broker = System.Text.Json.JsonDocument.Parse(BrokerSample("schwab")).RootElement;
                            var crypto = System.Text.Json.JsonDocument.Parse("""{"venue":"binance","alpha_x":{"venue":"binance","execution_mode":"paper","equity_usd":9500}}""").RootElement;
                            Call(pageRoot, "ApplyRiskSnapshot", none, none, none, crypto, broker,
                                System.Text.Json.JsonSerializer.SerializeToElement(PredictionSample()), none);
                            Pump(100);
                        }
                        if (key == "research")
                        {
                            var chart = Get<PrismQuantDesktop.Controls.LineChartControl>(pageRoot, "_csChart");
                            chart.SetLoading(true, "对齐截面数据…");
                            Pump(200);
                            Save(shell, prefix + "loading");
                            chart.SetLoading(false);
                            foreach (string tab in new[] { "status", "rigor", "institutional", "cross" })
                            {
                                Call(pageRoot, "SwitchTab", tab);
                                Pump(350);
                                if (tab == "status")
                                {
                                    var points = Enumerable.Range(0, 96).ToArray();
                                    var phases = new[] { "trend_up", "range", "high_vol", "trend_down" };
                                    Call(pageRoot, "RenderRegime", System.Text.Json.JsonSerializer.SerializeToElement(new
                                    {
                                        current_regime = "trend_down", current_prob = .79, chart_stride = 1,
                                        candles = points.Select(i => new { t = 1700000000 + i * 86400, c = 100 + Math.Min(i, 24) - Math.Max(0, i - 72) + Math.Sin(i) * (i / 24 == 2 ? 6 : 1) }),
                                        regimes = points.Select(i => phases[i / 24]),
                                        regime_stats = phases.Select((regime, i) => new { regime, share_pct = 25, ann_vol_pct = 18 + i,
                                            avg_duration_bars = 24, ann_ret_pct = 30 - i * 14, bar_win_rate_pct = 64 - i * 10 }),
                                        transition_matrix = new { labels = phases, matrix = phases.Select(a => phases.Select(b => a == b ? .85 : .05)) }
                                    }));
                                    Pump(150);
                                }
                                if (tab == "rigor")
                                {
                                    var rigor = Get<object>(pageRoot, "_rigorPanel");
                                    var single = System.Text.Json.JsonSerializer.SerializeToElement(new
                                    {
                                        ok = true, paper_only = true, live_unlock_allowed = false,
                                        stage6_gates = new { cpcv_pbo_max = .25, dsr_min_prob = .95, arena_max_slots = 3, arena_min_lw_z = 1.65 },
                                        evolution = new { effective_trials = 7344, total_cycles = 877 },
                                        graveyard = new { count = 185, total_blocked_hits = 853, entries = new[] {
                                            new { sample_formula = "ret_10", cause = "FRICTION_KILLED", hit_count = 3, canonical_hash = "example" } } },
                                        arena = new { ok = true, global_step_id = 1, live_execution_enabled = false, thresholds = new { min_steps = 10 },
                                            benchmark = new { slot_id = "benchmark", equity_usd = 9995.94, forward_return_pct = -.04, step_count = 1, realized_slippage_bps = .3 },
                                            leaderboard = new[] { new { slot_id = "slot_1", fingerprint = "sample", formula = "cs_zscore(ret_5)", step_count = 1, aligned_steps = 1,
                                                equity_usd = 10000, forward_return_pct = 0, realized_slippage_bps = 0, live_execution_enabled = false } } }
                                    });
                                    Call(rigor, "RenderOverview", single);
                                    Pump(120);
                                    Save(shell, prefix + "rigor-one");
                                    var bars = Get<PrismQuantDesktop.Controls.SkiaMetricBars>(rigor, "_returns");
                                    Check(!bars.IsEffectivelyVisible, prefix + "单候选收益差仍使用满幅柱形");
                                    Check(Get<TextBlock>(rigor, "_spread").Text == "+0.04" &&
                                        Get<TextBlock>(rigor, "_sampleCount").Text == "1 / 10 期" &&
                                        Get<TextBlock>(rigor, "_comparison").Text!.Contains("9 期"), prefix + "单候选差额或对齐进度错误");
                                    var field = Get<TextBox>(rigor, "_formulaBox");
                                    Check(field.Bounds.Width > UiScale.BrandIcon * 3, prefix + "公式被挤回窄侧栏");
                                    var oldAction = offline.ActionResponse;
                                    offline.ActionResponse = (path, body) =>
                                    {
                                        var result = new
                                        {
                                            ok = true, formula = body.GetStr("formula"), market = body.GetStr("market"), interval = body.GetStr("interval"),
                                            verdict = "PASS", data_source = "warehouse_duckdb", bars_evaluated = 160, graveyard_hit = false,
                                            timing_verified = true, horizon = 1, diagnostic_only = true, live_unlock_allowed = false, periods_per_year = 1638,
                                            symbols = new[] { "AAA", "BBB", "CCC", "DDD" }, is_bars_slice = 112,
                                            prefix_invariance = new { passed = true, max_abs_diff = 0 }, anti_degeneracy = new { passed = true },
                                            orthogonality = new { gross_ic_mean = .0123, gross_hac_t = 2.08 },
                                            gp2013_tau = new { tau_gp = 3, half_life_bars = 1.5, fee_bps = 5 },
                                            report = new { formula = body.GetStr("formula"), cause = "FRICTION_KILLED", valid_ic_bars = 107,
                                                gross_ic_mean = .013, net_sharpe_is = -.32, sign_consistency = .51, cvar_5_std_ratio = 2.4 }
                                        };
                                        return new() { Content = new StringContent(System.Text.Json.JsonSerializer.Serialize(result)) };
                                    };
                                    try
                                    {
                                        Finish((Task)Call(rigor, "RunVerifyFormulaAsync")!);
                                        Finish((Task)Call(rigor, "RunAutopsyAsync")!);
                                        Pump(120);
                                        Save(shell, prefix + "rigor-report");
                                        Call(rigor, "SelectTab", "grave");
                                        Pump(240);
                                        Save(shell, prefix + "rigor-grave");
                                        Call(rigor, "SelectTab", "arena");
                                        var text = ((Control)rigor).GetVisualDescendants().OfType<TextBlock>()
                                            .Where(x => x.IsEffectivelyVisible).Select(x => (Label: x, Size: x.FontSize)).ToArray();
                                        foreach (var item in text) item.Label.FontSize *= 1.25;
                                        field.Focus();
                                        Pump(160);
                                        Save(shell, prefix + "rigor-zoom");
                                        var bottom = Get<TextBlock>(rigor, "_kPboGate").GetVisualAncestors().OfType<ScrollViewer>().First();
                                        bottom.ScrollToEnd();
                                        Pump(140);
                                        Save(shell, prefix + "rigor-footer");
                                        bottom.ScrollToHome();
                                        foreach (var item in text) item.Label.FontSize = item.Size;
                                        field.Text = "ret_10";
                                        field.Text = "ret_5";
                                    }
                                    finally { offline.ActionResponse = oldAction; }
                                    Call(Get<object>(pageRoot, "_rigorPanel"), "RenderOverview", System.Text.Json.JsonSerializer.SerializeToElement(new
                                    {
                                        stage6_gates = new { cpcv_pbo_max = .25, dsr_min_prob = .95, arena_max_slots = 3, arena_min_lw_z = 1.65 },
                                        evolution = new { effective_trials = 63, total_cycles = 12 }, graveyard = new { count = 2, total_blocked_hits = 8 },
                                        arena = new { ok = true, benchmark = new { slot_id = "benchmark", equity_usd = 10100, forward_return_pct = 1, step_count = 12 },
                                            leaderboard = new[] { 1, 2, 3 }.Select(i => new { slot_id = $"候选 {i}", formula = $"ret_{i*5}", step_count = 12,
                                                equity_usd = 10000 + 60 * i, forward_return_pct = .6 * i }) }
                                    }));
                                    Pump(120);
                                }
                                if (tab == "institutional")
                                {
                                    var panel = Get<object>(pageRoot, "_instPanel");
                                    Call(panel, "RenderMultiPod", System.Text.Json.JsonSerializer.SerializeToElement(new
                                    {
                                        ok = true, paper_only = true, live_unlock_allowed = false, n_trials_audit = 48, required_paper_days = 60,
                                        selected_pod_ids = new[] { "趋势", "轮动" }, max_corr_threshold = .75, diversification_ratio = 1.23,
                                        current_causal_pod_weights = new { 趋势 = .6, 轮动 = .4 },
                                        pod_correlation_matrix = new { 趋势 = new { 趋势 = 1, 轮动 = .18 }, 轮动 = new { 趋势 = .18, 轮动 = 1 } },
                                        pod_details = new[] { "趋势", "轮动" }.Select((hypothesis_id, i) => new { hypothesis_id,
                                            oos_sharpe = 1.1 + .2 * i, oos_max_dd_pct = 7 + i, dsr_pct = 98 - i, pbo_pct = 12 + i, stress_2x_passed = true }),
                                        skipped_pods = new[] { new { hypothesis_id = "反转", required_events = 90, collected_events = 54 } }
                                    }));
                                    Pump(120);
                                }
                                if (tab != "cross") Save(shell, prefix + tab);
                            }
                        }
                        if (pageRoot is MarketView marketStats)
                        {
                            var daily = Get<List<double>>(marketStats, "_daily");
                            daily.Clear();
                            daily.AddRange(Enumerable.Range(0, 100).Select(n => 500 + 0.2 * n + Math.Sin(n)));
                            Call(marketStats, "RenderRadarTable");
                            Pump(120);
                            Save(shell, prefix + "intervals");
                        }
                        if (pageRoot is TradeView tradeDesk)
                        {
                            ReplayOvernight(tradeDesk);
                            Save(shell, prefix + "trade-overnight");
                            var gapChart = Get<KlineChartControl>(tradeDesk, "_klineChart");
                            var bars = Get<List<CandleBar>>(gapChart, "_bars").ToList();
                            var originalInterval = Get<string>(tradeDesk, "_interval");
                            Set(tradeDesk, "_interval", "1s");
                            gapChart.IntervalLabel = "1s";
                            gapChart.SetCandles([]);
                            var seconds = Get<List<CandleBar>>(tradeDesk, "_samples");
                            var savedSeconds = seconds.ToArray();
                            seconds.Clear();
                            var minuteHistory = System.Text.Json.JsonSerializer.SerializeToElement(new { feed_source = "schwab_broker_live",
                                candles = Enumerable.Range(0, 40).Select(i => new { t = 1749997560L + i * 60, o = 100, h = 102, l = 98, c = 100 + Math.Sin(i / 5d) }) });
                            Call(tradeDesk, "ShowMinuteReference", minuteHistory);
                            for (int sec = 0; sec < 125; sec++)
                            {
                                if (sec % 7 == 0) continue;
                                double px = 100 + Math.Sin(sec / 12d);
                                Call(tradeDesk, "RememberTrade", 1750000000L + sec, px);
                                Call(tradeDesk, "RememberTrade", 1750000000L + sec, px + .05);
                                if (sec == 5)
                                {
                                    Pump(90);
                                    Save(shell, prefix + "seconds-start");
                                }
                            }
                            Pump(90);
                            Check(Get<List<CandleBar>>(gapChart, "_bars").Count == 107 && seconds.Count == 107 && seconds[^1].High > seconds[^1].Open,
                                prefix + "秒线应聚合同秒成交且保留真实空档");
                            Check(Get<double>(gapChart, "_visibleCount") == 96, prefix + "新增秒线未扩展可视范围");
                            Call(tradeDesk, "UpdateMinuteVisibility");
                            Pump(90);
                            Check(!Get<DockPanel>(tradeDesk, "_minutePane").IsVisible, "采样足够后分钟图未收起");
                            Call(tradeDesk, "ClearMinuteReference");
                            Save(shell, prefix + "trade-seconds");
                            for (int sec = 125; sec < 165; sec++)
                                Call(tradeDesk, "RememberTrade", 1750000000L + sec, 100 + Math.Sin(sec / 12d));
                            Pump(90);
                            Save(shell, prefix + "trade-single");
                            seconds.Clear();
                            seconds.AddRange(savedSeconds);
                            Set(tradeDesk, "_interval", originalInterval);
                            gapChart.IntervalLabel = originalInterval;
                            gapChart.SetCandles(bars);
                            var style = gapChart.GetType().GetProperty("PlotStyle", Private)!;
                            foreach (var item in Enum.GetValues(style.PropertyType))
                            {
                                style.SetValue(gapChart, item);
                                gapChart.InvalidateVisual();
                                Pump(30);
                                using var pic = new RenderTargetBitmap(PixelSize.FromSize(gapChart.Bounds.Size,1),new Vector(96,96));
                                pic.Render(gapChart);
                                pic.Save(Path.Combine(folder, prefix + "plot-" + item + ".png"));
                            }
                            style.SetValue(gapChart, Enum.ToObject(style.PropertyType,0));
                            var alerts = Call(tradeDesk, "ShowPriceAlertFlyout", Get<Button>(tradeDesk,"_btnAlertMgr"), "SPY") as Flyout;
                            Pump(150);
                            if (alerts?.Content is Border alert && alert.Bounds.Width > 0)
                            {
                                Check(IsRoundedMenu(TopLevel.GetTopLevel(alert)!), prefix + "警报窗口系统圆角未裁切");
                                using var pic = new RenderTargetBitmap(PixelSize.FromSize(alert.Bounds.Size,1),new Vector(96,96));
                                pic.Render(alert);
                                pic.Save(Path.Combine(folder, prefix + "alerts.png"));
                                var resident = typeof(WorkstationHost).GetProperty("Resident", Private)!;
                                var originalResident = resident.GetValue(tradingHost);
                                var previousAction = offline.ActionResponse;
                                try
                                {
                                    resident.SetValue(tradingHost, Activator.CreateInstance(resident.PropertyType, tradingHost));
                                    string reply = """{"symbol":"QQQ","condition":"rsi_up","value":30,"once":true,"days":30}""";
                                    offline.ActionResponse = (path, payload) =>
                                    {
                                        Check(path == "/api/copilot/chat" && payload.EnumerateObject().Count() == 1 && payload.GetStr("prompt").Length > 0,
                                            prefix + "警报或翻译请求携带了额外数据");
                                        return new() { Content = new System.Net.Http.StringContent(System.Text.Json.JsonSerializer.Serialize(new { ok = true, reply })) };
                                    };
                                    var controls = alert.GetVisualDescendants().OfType<Button>().ToList();
                                    var generate = controls.Single(b => b.Content as string == "生成警报条件");
                                    Click(controls.Single(b => b.Content as string == "RSI 上穿 30"));
                                    Click(generate);
                                    Pump(180);
                                    Check(generate.IsEffectivelyVisible && generate.IsEnabled, prefix + "错误标的进入创建页");
                                    reply = reply.Replace("QQQ", "SPY");
                                    Click(generate);
                                    Pump(180);
                                    Check(!generate.IsEffectivelyVisible && alert.GetVisualDescendants().OfType<TextBox>().Any(t => t.IsEffectivelyVisible && t.Text == "30"),
                                        prefix + "AI 未生成可复核的指标阈值");
                                    alerts.Hide();
                                    var feed = System.Text.Encoding.UTF8.GetBytes("""
                                        <rss><channel><item><title>META_TITLE_QUOTE</title><source>Source</source><pubDate>Mon, 01 Jan 2024 12:00:00 GMT</pubDate><link>https://news.google.com/rss/articles/placeholder</link></item>
                                        <item><title>Example headline</title><source>Source</source><pubDate>Mon, 01 Jan 2024 12:00:00 GMT</pubDate><link>https://news.google.com/rss/articles/example</link></item></channel></rss>
                                        """);
                                    string more = string.Concat(Enumerable.Range(1, 12).Select(i =>
                                        $"<item><title>Example headline {i}</title><source>Source</source><pubDate>Mon, 01 Jan 2024 12:00:00 GMT</pubDate><link>https://news.google.com/rss/articles/example{i}</link></item>"));
                                    feed = System.Text.Encoding.UTF8.GetBytes(System.Text.Encoding.UTF8.GetString(feed).Replace("</channel>", more + "</channel>"));
                                    var newsTask = (Task<Flyout>)Call(tradeDesk, "ShowNews", Get<Button>(tradeDesk, "_btnAlertMgr"), (Func<Task<byte[]>>)(() => Task.FromResult(feed)),
                                        (Func<string[], string, Task<string[]>>)((titles, lang) =>
                                        {
                                            Check(titles.Length <= 6 && titles.All(t => t.StartsWith("Example headline")) && lang == "zh-CN", "翻译应只传公开标题");
                                            return Task.FromResult(titles.Select(t => t.Replace("Example headline", "新闻标题示例")).ToArray());
                                        }))!;
                                    Finish(newsTask);
                                    var newsFlyout = newsTask.Result;
                                    Pump(220);
                                    var newsRoot = (Control)newsFlyout.Content!;
                                    var translate = newsRoot.GetVisualDescendants().OfType<Button>().Single(b => b.Content as string == "翻译标题");
                                    var scroller = newsRoot.GetVisualDescendants().OfType<ScrollViewer>().First(s => s.Extent.Height > s.Viewport.Height);
                                    var newsPresenter = TopLevel.GetTopLevel(newsRoot)!;
                                    Check(Math.Abs(newsPresenter.Bounds.Width - scroller.Bounds.Width) <= 4, "新闻滚动条未靠右侧边缘");
                                    Check(newsFlyout.VerticalOffset == UiScale.Unit, "新闻弹层与按钮之间未留空隙");
                                    Click(translate);
                                    Pump(220);
                                    bool Headline(string label) => newsRoot.GetVisualDescendants().OfType<TextBlock>().Any(t => t.Text == label);
                                    Check(newsRoot.GetVisualDescendants().OfType<Image>().Any(i => i.IsVisible && i.Source != null), "未显示翻译署名");
                                    Check(Headline("新闻标题示例") && !Headline("META_TITLE_QUOTE") && IsRoundedMenu(TopLevel.GetTopLevel(newsRoot)!), prefix + "新闻翻译或圆角异常");
                                    using var newsImage = new RenderTargetBitmap(PixelSize.FromSize(newsRoot.Bounds.Size, 1), new Vector(96, 96));
                                    newsImage.Render(newsRoot);
                                    newsImage.Save(Path.Combine(folder, prefix + "news.png"));
                                    Click(translate);
                                    Check(Headline("Example headline"), prefix + "新闻原文未还原");
                                    newsFlyout.Hide();
                                    var originalTranslator = Get<Func<string[], string, Task<string[]>>>(tradeDesk, "_microsoftTitles");
                                    try
                                    {
                                        Set(tradeDesk, "_microsoftTitles", (Func<string[], string, Task<string[]>>)((batch, _) =>
                                            Task.FromResult(batch.Select(t => "微软译文 " + t).ToArray())));
                                        var fallback = (Task<Flyout>)Call(tradeDesk, "ShowNews", Get<Button>(tradeDesk, "_btnAlertMgr"),
                                            (Func<Task<byte[]>>)(() => Task.FromResult(feed)),
                                            (Func<string[], string, Task<string[]>>)((_, _) => throw new System.Net.Http.HttpRequestException()))!;
                                        Finish(fallback);
                                        Pump(100);
                                        var content = (Control)fallback.Result.Content!;
                                        Click(content.GetVisualDescendants().OfType<Button>().Single(b => b.Content as string == "翻译标题"));
                                        Pump(120);
                                        Check(content.GetVisualDescendants().OfType<TextBlock>().Any(t => t.Text == "微软译文 Example headline") &&
                                            !content.GetVisualDescendants().OfType<Image>().Any(i => i.IsVisible), "谷歌失败后未切换微软翻译和署名");
                                        fallback.Result.Hide();
                                        Set(tradeDesk, "_microsoftTitles", (Func<string[], string, Task<string[]>>)((_, _) =>
                                            throw new InvalidOperationException()));
                                        var failed = (Task<Flyout>)Call(tradeDesk, "ShowNews", Get<Button>(tradeDesk, "_btnAlertMgr"),
                                            (Func<Task<byte[]>>)(() => Task.FromResult(feed)),
                                            (Func<string[], string, Task<string[]>>)((_, _) => Task.FromResult(Array.Empty<string>())))!;
                                        Finish(failed);
                                        Pump(110);
                                        var retained = (Control)failed.Result.Content!;
                                        Click(retained.GetVisualDescendants().OfType<Button>().Single(b => b.Content as string == "翻译标题"));
                                        Pump(90);
                                        Check(retained.GetVisualDescendants().OfType<TextBlock>().Any(t => t.Text == "Example headline") &&
                                            retained.GetVisualDescendants().OfType<TextBlock>().Any(t => t.IsVisible && t.Text?.Contains("已保留原文") == true),
                                            "双服务失败未保留原文");
                                        failed.Result.Hide();
                                    }
                                    finally { Set(tradeDesk, "_microsoftTitles", originalTranslator); }
                                    Set(tradeDesk, "_interval", "10s");
                                    seconds.Clear();
                                    for (int i = 0; i < 360; i++) Call(tradeDesk, "RememberTrade", 1750000000L + i, 100 + Math.Sin(i / 15d));
                                    var historyFly = (Flyout)Call(tradeDesk, "ShowHistory", Get<Button>(tradeDesk, "_btnAlertMgr"))!;
                                    Pump(180);
                                    var historyRoot = (ScrollViewer)historyFly.Content!;
                                    Check(historyRoot.GetVisualDescendants().OfType<KlineChartControl>().Single().IsVisible &&
                                        historyRoot.Extent.Width <= historyRoot.Viewport.Width + 1, "秒线历史未显示或横向溢出");
                                    using var historyImage = new RenderTargetBitmap(PixelSize.FromSize(historyRoot.Bounds.Size, 1), new Vector(96, 96));
                                    historyImage.Render(historyRoot);
                                    historyImage.Save(Path.Combine(folder, prefix + "history.png"));
                                    historyFly.Hide();
                                    seconds.Clear();
                                    seconds.AddRange(savedSeconds);
                                    Set(tradeDesk, "_interval", originalInterval);
                                }
                                finally
                                {
                                    offline.ActionResponse = previousAction;
                                    resident.SetValue(tradingHost, originalResident);
                                    alerts.Hide();
                                }
                            }
                            gapChart.SetCandles(bars.Select((b, i) => i < bars.Count - 12
                                ? b with { Ts = b.Ts - 4 * 86400 } : b).ToList());
                            Pump(140);
                            Save(shell, prefix + "trade-gap");
                            Get<DispatcherTimer>(tradeDesk, "_fastPollTimer").Stop();
                            Set(tradeDesk, "_mode", "live");
                            Set(tradeDesk, "_liveQuoteMs", DateTimeOffset.UtcNow.ToUnixTimeMilliseconds());
                            Set(tradeDesk, "_liveGate", System.Text.Json.JsonSerializer.SerializeToElement(new
                                { gate_code = "LIVE_CONFIG_INVALID", can_trade_live = false, max_order_usd = 80 }));
                            Call(tradeDesk, "SyncOrderPanelForMarket");
                            Call(tradeDesk, "ApplyModeVisuals");
                            var submitLive = Get<Button>(tradeDesk, "_btnSubmitOrder");
                            Check(!submitLive.IsEnabled && submitLive.Content?.ToString()?.Contains("渠道配置") == true &&
                                Equals(Get<List<Button>>(tradeDesk, "_quickAmtBtns")[3].Tag, 80d), "实盘拦截原因或限额不匹配");
                            Save(shell, prefix + "trade-gate");
                            tradeDesk.SelectMarketAndSymbol("crypto", "BTCUSDT");
                            Pump(250);
                            var topOnly = System.Text.Json.JsonSerializer.SerializeToElement(new { market = "crypto", symbol = "BTCUSDT", bid = 100, ask = 101, last_price = 100 });
                            Call(tradeDesk, "RenderBookAndTicks", topOnly, default(System.Text.Json.JsonElement), false);
                            Pump(90);
                            Save(shell, prefix + "trade-crypto");
                            Check(!Get<ScrollViewer>(tradeDesk, "_panelUsL1").IsVisible, "加密一档快照误入美股报价");
                            Check(Get<Button>(tradeDesk, "_liveInfo").IsEffectivelyVisible &&
                                Get<Button>(tradeDesk, "_latency").IsEffectivelyVisible && !Get<Button>(tradeDesk, "_btnLive").IsEnabled,
                                "加密交易应展示实盘条件与测速入口");
                            var stream = Get<CryptoLiveStreamService>(tradeDesk, "_cryptoWs");
                            Set(stream, "_connected", true);
                            Set(tradeDesk, "_pendingWsBook", new LiveBookSnapshot("BTCUSDT",
                                [new(103, 2), new(102, 1)], [new(100, 2), new(99, 3)], 100, 102, 101, 198, "binance_spot"));
                            Call(tradeDesk, "ScheduleWsFlush");
                            Pump(100);
                            Call(tradeDesk, "RenderBookAndTicks", topOnly, default(System.Text.Json.JsonElement), false);
                            Pump(90);
                            var bookGrid = Get<PrismQuantDesktop.Controls.SkiaMarketGrid>(tradeDesk, "_gridBook");
                            Check(stream.IsConnected && bookGrid.RowCount == 4 && !Get<ScrollViewer>(tradeDesk, "_panelUsL1").IsVisible,
                                "迟到的一档快照覆盖了推送深度");
                            Save(shell, prefix + "depth-stream");
                            stream.Stop();
                            tradeDesk.SelectMarketAndSymbol("tradfi", "NVDA");
                            Pump(160);
                            var sampleBars = System.Text.Json.JsonSerializer.SerializeToElement(new
                            {
                                market = "tradfi", symbol = "NVDA", bid = 101, ask = 102, last_price = 101,
                                tape_mode = "bar_tape_1m", recent_trades = Enumerable.Range(1, 10).Select(i =>
                                    new { side = i % 2 == 0 ? "buy" : "sell", price = 101.12, amount = 500, ts_ms = 1750000000000L + i * 60000 })
                            });
                            var oldLang = LocaleService.CurrentLanguage;
                            LocaleService.SetLanguage("en-US", false);
                            LocaleService.ApplyToTree(shell);
                            Call(shell, "RefreshStatusLanguage");
                            Call(tradeDesk, "RenderBookAndTicks", sampleBars, default(System.Text.Json.JsonElement), false);
                            Call(tradeDesk, "SetBookTabMode", "ticks");
                            Pump(240);
                            Save(shell, prefix + "minute-side");
                            Call(tradeDesk, "SetBookTabMode", "book");
                            LocaleService.SetLanguage(oldLang, false);
                            LocaleService.ApplyToTree(shell);
                            Call(shell, "RefreshStatusLanguage");
                        }
                        if (pageRoot is PredictionView prediction)
                        {
                            offline.ChannelResponse = uri => Task.FromResult(uri.AbsolutePath == "/api/prediction/overview" ? ManualMarket() : "{}");
                            Finish(prediction.RefreshAsync(false));
                            Pump(160);
                            Save(shell, prefix + "event-manual");
                            var detail = Get<ScrollViewer>(pageRoot, "_detail");
                            var choose = Get<Button>(pageRoot, dark ? "_chooseYes" : "_chooseNo");
                            double ts = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds() / 1000.0;
                            string side = dark ? "YES" : "NO";
                            double ask = dark ? .19 : .82;
                            var quote = System.Text.Json.JsonSerializer.Serialize(new
                            {
                                ok = true, market_id = "one", side, condition_id = "condition",
                                book = new { token_id = "event-" + side.ToLowerInvariant(), market = "condition",
                                    book_verified = true, book_ts = ts, book_received_ts = ts,
                                    best_ask = ask, best_bid = ask - .01, asks = new[] { new { price = ask, size = 100 } },
                                    bids = new[] { new { price = ask - .01, size = 50 } } }
                            });
                            offline.ChannelResponse = _ => Task.FromResult("""{"ok":false,"code":"BOOK_NETWORK"}""");
                            Click(choose);
                            Pump(120);
                            Check(Get<TextBlock>(pageRoot, "_orderNote").Text?.Contains("网络") == true, prefix + "取价失败没有标明网络原因");
                            Save(shell, prefix + "event-network");
                            offline.ChannelResponse = uri => Task.FromResult(uri.AbsolutePath == "/api/prediction/book" ? quote : "{}");
                            choose.Focus();
                            Click(choose);
                            Pump(160);
                            var submit = Get<Button>(pageRoot, dark ? "_yes" : "_no");
                            Check(submit.IsEffectivelyVisible && submit.IsEffectivelyEnabled &&
                                submit.TranslatePoint(default, detail) is Point start && start.Y + submit.Bounds.Height <= detail.Bounds.Height,
                                prefix + "模拟确认不在首屏");
                            Save(shell, prefix + "event-quote");
                            var streams = typeof(WorkstationHost).GetProperty("PublicStreamsEnabled", Private)!;
                            var work = Get<WorkstationHost>(prediction, "_host");
                            streams.SetValue(work, true);
                            try
                            {
                                Set(prediction, "_entryQuote", null!);
                                Call(prediction, "StartPair");
                                Pump(300);
                                Check(submit.IsEnabled && !Get<Button>(prediction, "_quoteOrder").IsVisible,
                                    prefix + "自动采集未生成同侧可确认报价");
                                Save(shell, prefix + "event-auto");
                                if (dark)
                                {
                                    var older = quote.Replace("\"book_ts\":" + ts.ToString(System.Globalization.CultureInfo.InvariantCulture),
                                        "\"book_ts\":" + (ts - 1).ToString(System.Globalization.CultureInfo.InvariantCulture));
                                    var latest = Get<object>(prediction, "_yesPreview");
                                    offline.ChannelResponse = _ => Task.FromResult(older);
                                    Pump(1900);
                                    Check(older != quote && ReferenceEquals(latest, Get<object>(prediction, "_yesPreview")),
                                        "迟到的预览使买价回退");
                                    prediction.IsVisible = false;
                                    Call(prediction, "StartPair");
                                    Pump(180);
                                    prediction.IsVisible = true;
                                }
                                offline.ChannelResponse = _ => Task.FromResult("""{"ok":false,"code":"BOOK_UNAVAILABLE"}""");
                                if (!dark) Call(prediction, "StartPair");
                                Pump(750);
                                Check(!submit.IsEnabled && Get<TextBlock>(prediction, "_orderNote").Text?.Contains("已无") == true,
                                    prefix + "已撤销盘口仍可提交或被误报网络故障");
                                Save(shell, prefix + "event-unavailable");
                                offline.ChannelResponse = uri => Task.FromResult(uri.Query.Length == 0
                                    ? """{"ok":true,"markets":[{"topic":"5","market":"12","title":"测试事件"}]}"""
                                    : System.Text.Json.JsonSerializer.Serialize(new { ok = true, topic = "5", market = "12",
                                        side = "YES", token = "456", bid = .54, ask = .56, bid_size = 10, ask_size = 12,
                                        timestamp = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds() }));
                                Set(prediction, "_translateEvents", (Func<string[], string, Task<string[]>>)((titles, _) => Task.FromResult(titles)));
                                Call(prediction, "SelectVenue", true);
                                Pump(250);
                                Check(Get<TextBlock>(prediction, "_depthState").Text?.Contains("买一") == true &&
                                    !Get<Button>(prediction, "_buy").IsEnabled, prefix + "币安盘口与模拟渠道混用");
                                Save(shell, prefix + "event-binance");
                                var third = Get<Control>(prediction, "_third");
                                Set(third, "_path", Path.Combine(DesktopPaths.DataRoot, prefix + "third.json"));
                                var venueTabs = Get<Dictionary<string, Button>>(Get<object>(prediction, "_contractTabs"), "_buttons");
                                Click(venueTabs["third"]);
                                Finish(prediction.RefreshAsync());
                                Check(third.IsEffectivelyVisible && !Get<Control>(prediction, "_binance").IsVisible &&
                                    Get<TextBlock>(third, "_status").Text == "暂无数据", prefix + "独立盘缺少状态时混入币安会话");
                                Click(venueTabs["ledger"]);
                                Check(!third.IsVisible && Get<Control>(prediction, "_binance").IsVisible &&
                                    Get<Control>(prediction, "_history").IsEffectivelyVisible, prefix + "未能返回币安模拟账本");
                                Click(venueTabs["events"]);
                                Call(prediction, "SelectVenue", false);
                            }
                            finally { streams.SetValue(work, false); }
                            offline.ChannelResponse = _ => Task.FromResult(quote);
                            Click(choose);
                            Pump(140);
                            var zoom = detail.GetVisualDescendants().OfType<TextBlock>().Where(x => x.IsEffectivelyVisible)
                                .Select(x => (Label: x, Size: x.FontSize)).ToArray();
                            foreach (var item in zoom) item.Label.FontSize *= 1.25;
                            Get<TextBox>(pageRoot, "_stake").Focus();
                            Pump(120);
                            Check(!zoom.Any(x => x.Label.TextLayout.TextLines.Any(line => line.HasCollapsed)),
                                prefix + "事件详情放大后文字被省略");
                            detail.ScrollToEnd();
                            Pump(150);
                            Save(shell, prefix + "event-zoom");
                            foreach (var item in zoom) item.Label.FontSize = item.Size;
                            detail.Offset = default;
                            offline.ChannelResponse = previousRead;
                            var stake = Get<TextBox>(pageRoot, "_stake");
                            Check(stake.Bounds.Width > UiScale.Rail && stake.Bounds.Width <= UiScale.BrandIcon + UiScale.Large,
                                prefix + "金额框宽度异常");
                            Click(Get<Button>(pageRoot, "_liveGate"));
                            Check(Get<string>(pageRoot, "_activeTab") == "gate", prefix + "实盘准入入口未打开授权页");
                            Pump(350);
                            Save(shell, prefix + "prediction-gate");
                            ReviewThirdPaper(prediction, work, prefix);
                            Call(pageRoot, "SwitchTab", "events");
                        }
                        if (pageRoot is MarketView market)
                        {
                            Call(market, "EditHeatmap");
                            Pump(120);
                            Save(shell, prefix + "edit-map");
                            var editor = Get<ScrollViewer>(market, "_editor");
                            T Field<T>() where T : Control => editor.GetVisualDescendants().OfType<T>().Single();
                            void Press(string label) => Click(editor.GetVisualDescendants().OfType<Button>().Single(b => b.Content?.ToString() == label));
                            var feeds = offline.ChannelResponse;
                            offline.ChannelResponse = uri => uri.AbsolutePath switch
                            {
                                "/api/realtime/mtm" => Task.FromResult("""{"ok":true,"quotes":{"SPY":{"price":600,"change_pct":0.5},"QQQ":{"price":500,"change_pct":-0.4},"AAPL":{"price":200,"change_pct":0}}}"""),
                                "/api/terminal/quotes" => Task.FromResult(MarketResponse(uri)),
                                _ => feeds!(uri)
                            };
                            var firstTag = editor.GetVisualDescendants().OfType<Button>().First(b => b.Content is Grid);
                            Click(firstTag);
                            Pump(80);
                            Check(!Field<TextBox>().Text!.Contains("XLK"), prefix + "热力图移除标的未生效");
                            Press("恢复默认");
                            Press("批量编辑");
                            Pump(120);
                            Save(shell, prefix + "batch");
                            var apply = editor.GetVisualDescendants().OfType<Button>().Single(b => b.Content as string == "应用");
                            var point = apply.TranslatePoint(default, editor);
                            Check(point.HasValue && point.Value.Y >= 0 && point.Value.Y + apply.Bounds.Height <= editor.Bounds.Height,
                                prefix + "批量编辑操作被挤出可见区域");
                            var frame = Field<TextBox>().GetVisualDescendants().OfType<Border>().First(b => b.Name == "PART_BorderElement");
                            Check(Field<TextBox>().IsFocused && frame.BorderThickness.Bottom == frame.BorderThickness.Top,
                                prefix + "批量编辑没有获得焦点或底边仍单独加粗");
                            Field<TextBox>().Text = "SPY，QQQ AAPL";
                            Field<ComboBox>().SelectedIndex = 0;
                            Press("应用");
                            Pump(120);
                            Save(shell, prefix + "custom-us");
                            Call(market, "SwitchMarketMode", true);
                            Call(market, "EditHeatmap");
                            Pump(140);
                            Press("批量编辑");
                            Field<TextBox>().Text = "btc eth sol bnb";
                            Field<ComboBox>().SelectedIndex = 1;
                            Press("应用");
                            Pump(120);
                            Save(shell, prefix + "custom-crypto");
                            offline.ChannelResponse = feeds;
                            foreach (var crypto in new[] { false, true })
                            {
                                Call(market, "SwitchMarketMode", crypto);
                                Call(market, "EditHeatmap");
                                Pump(140);
                                Check(Field<TextBox>().Text == (crypto ? "BTCUSDT  ETHUSDT  SOLUSDT  BNBUSDT" : "SPY  QQQ  AAPL") &&
                                    Field<ComboBox>().SelectedIndex == (crypto ? 1 : 0), prefix + "两个市场未独立保存自选和列数");
                                Press("恢复默认");
                                Press("应用");
                            }
                            Call(market, "SwitchMarketMode", false);
                            Pump(120);
                        }
                        if (key == "settings")
                        {
                            var originalWidth = shell.Width;
                            shell.Width = 1600;
                            Pump(180);
                            var navigation = Get<Control>(Get<object>(shell, "_navigation"), "_salt");
                            Check(navigation.Bounds.Width > UiScale.Rail, prefix + "主导航未展开");
                            var railFrame = Get<Border>(shell, "_navRailBorder");
                            Check(railFrame.Width == UiScale.Navigation && railFrame.Width < 220 &&
                                railFrame.Margin == default && railFrame.CornerRadius == default, prefix + "主导航未贯通");
                            CheckNavigationEdges(navigation, prefix + "主导航");
                            var side = Get<StackPanel>(host.Content!, "_catStack");
                            foreach (var active in new[] { true, false })
                            {
                                var row = side.Children.OfType<Button>().First(b => b.Classes.Contains("set-nav-active") == active);
                                using var bitmap = new RenderTargetBitmap(PixelSize.FromSize(row.Bounds.Size, 1), new Vector(96, 96));
                                bitmap.Render(row);
                                var data = Marshal.AllocHGlobal(12);
                                try
                                {
                                    bitmap.CopyPixels(new PixelRect(bitmap.PixelSize.Width / 2, 0, 1, 3), data, 12, 4);
                                    Check(Marshal.ReadInt32(data) == Marshal.ReadInt32(data, 8), prefix + "设置分类常驻描边");
                                }
                                finally { Marshal.FreeHGlobal(data); }
                            }
                            Save(shell, prefix + "navigation-expanded");
                            MotionEngine.ReduceMotion = false;
                            var globe = Get<Dictionary<string, Button>>(Get<object>(shell, "_navigation"), "_buttons")["mission"];
                            var globeTimer = System.Diagnostics.Stopwatch.StartNew();
                            Call(navigation, "Pulse", globe);
                            Pump(125);
                            if (MotionEngine.Enabled)
                            {
                                Check(Get<double>(navigation, "_phase") is > 0 and < 1, prefix + "地球动画未推进");
                                Save(shell, prefix + "globe-turn");
                                var icon = ((Grid)globe.Content!).Children[0];
                                Check(icon.GetType().Name == "NavigationGlobe" && icon.RenderTransform is not RotateTransform,
                                    prefix + "地球应投影经线，不能平面旋转");
                                while (Get<double>(navigation, "_phase") < 1 && globeTimer.ElapsedMilliseconds < 850) Pump(16);
                                Console.WriteLine($"{prefix}地球点击至结束 {globeTimer.ElapsedMilliseconds} 毫秒");
                                Check(Get<double>(navigation, "_phase") == 1 && globeTimer.ElapsedMilliseconds is >= 470 and < 850,
                                    prefix + "地球自转应在约半秒后停止");
                                var phase = icon.GetType().GetProperty("Phase", System.Reflection.BindingFlags.Instance | System.Reflection.BindingFlags.NonPublic)!;
                                for (int frame = 0; frame < 5; frame++)
                                {
                                    Set(navigation, "_phase", frame / 4d);
                                    phase.SetValue(icon, frame / 4d);
                                    icon.InvalidateVisual();
                                    navigation.InvalidateVisual();
                                    Save(shell, prefix + "globe-" + frame);
                                }
                                Set(navigation, "_phase", 1d);
                                navigation.InvalidateVisual();
                            }
                            MotionEngine.ReduceMotion = true;
                            Call(shell, "SetAccessibility", 125, true, false);
                            Pump(320);
                            Check(Get<Grid>(shell, "_topRoot").Bounds.Width < shell.ClientSize.Width,
                                prefix + "文字缩放未生效");
                            Save(shell, prefix + "reading");
                            Call(shell, "SetAccessibility", 100, false, false);
                            Pump(180);
                            shell.Width = originalWidth;
                            Pump(180);
                        }
                        if (key == "engine")
                        {
                            var catalog = Get<SkiaMarketGrid>(host.Content!, "_stratGrid");
                            string[][] samples = [
                                ["纯数学 CTA 动量风控引擎（截面选强 × 时序动量 × 风险预算）", "内置", "13", "32%", "7.5%", "仅模拟"],
                                ["全天候双动量避风港 HRP（多资产风险平价）", "内置", "54", "50%", "7.5%", "仅模拟"],
                                ["核心指数 SPY/QQQ 各50%", "内置", "2", "60%", "8%", "可研究"],
                            ];
                            catalog.SetRows(samples, row => row);
                            Call(catalog, "Highlight", (object)samples[0]);
                            Pump(120);
                            var nameColumn = Get<List<MarketGridColumn>>(catalog, "_columns")[0];
                            Check(nameColumn.Kind == GridColKind.Text && catalog.CellPadding > UiScale.PanelRadius,
                                prefix + "策略名称可被缩小或侵入选中条");
                            Save(shell, prefix + "strategy-names");
                        }
                        if (key == "trade") Save(shell, prefix + "trade-glass");
                        if (prefix == "light-" && key is "trade" or "home" or "settings")
                        {
                            var depth = typeof(UiScale).Assembly.GetType("PrismQuantDesktop.Services.WorkstationTheme")!
                                .GetProperty("AcrylicDepth", System.Reflection.BindingFlags.Static | System.Reflection.BindingFlags.NonPublic)!;
                            var previousDepth = depth.GetValue(null);
                            depth.SetValue(null, 0);
                            shell.ApplyBackdrop("acrylic", persist: false);
                            Pump(100);
                            Check(Get<Grid>(shell, "_topRoot").Background is ISolidColorBrush { Color.A: 176 },
                                prefix + key + " 浅色亚克力在最低深度下缺少衬底");
                            Save(shell, prefix + key + "-clear");
                            depth.SetValue(null, previousDepth);
                            shell.ApplyBackdrop("acrylic", persist: false);
                            Pump(80);
                        }
                        if (key is "market" or "prediction") Save(shell, prefix + key + "-glass");
                        if (key is "settings" or "risk" or "home" or "research" or "engine" or "crypto")
                            Save(shell, prefix + key + "-glass");
                        shell.ApplyBackdrop("solid", persist: false);
                        Pump(80);
                        Check(panes.All(b => b.Background is ISolidColorBrush { Color.A: 255 }), prefix + key + " 实色分组未恢复");
                    }
                    var chinese = shell.GetVisualDescendants().OfType<TextBlock>()
                        .Where(t => t.IsEffectivelyVisible && t.Bounds.Width > 0)
                        .SelectMany(t => t.TextLayout.TextLines.SelectMany(line => line.TextRuns))
                        .OfType<Avalonia.Media.TextFormatting.ShapedTextRun>()
                        .Where(r => r.GlyphRun.Characters.ToString().Any(c => c is >= '一' and <= '鿿'))
                        .Select(r => r.GlyphRun).ToList();
                    bool bundled = FontManagerService.HasBundledMiSans;
                    Check(chinese.Count > 0 && chinese.All(run =>
                            (bundled ? run.GlyphTypeface.FamilyName.StartsWith("MiSans", StringComparison.Ordinal)
                                     : run.GlyphTypeface.FamilyName is "Microsoft YaHei UI" or "Microsoft YaHei")
                            && run.GlyphInfos.All(info => info.GlyphIndex != 0)),
                        prefix + key + " 中文字体或字形异常 " + string.Join(",", chinese.Select(run => run.GlyphTypeface.FamilyName).Distinct()));
                    foreach (var box in shell.GetVisualDescendants().OfType<TextBox>()
                        .Where(b => b.IsEffectivelyVisible && b.Classes.Contains("terminal-search")))
                    {
                        var edges = box.GetVisualDescendants().OfType<Border>().ToList();
                        Check(edges.Any(b => b.Name == "SearchSurface" && b.BorderThickness == default)
                            && edges.All(b => b.Name != "PART_BorderElement"), prefix + key + " 搜索仍套用了系统底线模板");
                    }
                    if (key == "terminal")
                    {
                        var quick = Get<TextBox>(host.Content!, "_quickSymBox");
                        quick.Focus();
                        quick.Text = "NVDA";
                        Pump(100);
                        var surface = quick.GetVisualDescendants().OfType<Border>().SingleOrDefault(b => b.Name == "SearchSurface");
                        Check(surface != null && surface.BorderThickness == default && quick.IsFocused && surface.Background != null,
                            prefix + "联动搜索聚焦时出现描边或缺少底色");
                        Save(shell, prefix + "symbol-search");
                        quick.Text = "";
                    }
                    if (key == "settings")
                    {
                        var search = shell.GetVisualDescendants().OfType<TextBox>().Single(b => b.Watermark == "搜索设置");
                        var categories = Get<Dictionary<string, Button>>(host.Content!, "_catBtns");
                        Check(!categories.ContainsKey("overview") && categories.ContainsKey("general"), prefix + "旧渠道总览仍存在");
                        int total = categories.Count;
                        search.Focus();
                        search.Text = "外观";
                        Pump(120);
                        Save(shell, prefix + "search");
                        var clear = search.GetVisualDescendants().OfType<Button>().FirstOrDefault(b => b.Name == "ClearSearch");
                        Check(search.Classes.Contains("terminal-search") && search.InnerLeftContent is Viewbox &&
                            clear is { IsEffectivelyVisible: true } && categories.Count > 0 && categories.Count < total,
                            prefix + "搜索图标、清除操作或过滤结果有误");
                        clear?.RaiseEvent(new Avalonia.Interactivity.RoutedEventArgs(Button.ClickEvent));
                        Pump(100);
                        Check(clear is { IsVisible: false } && search.IsFocused && string.IsNullOrEmpty(search.Text) &&
                            categories.Count == total, prefix + "清空后未恢复全部设置与输入焦点");
                        ((SettingsView)host.Content!).SelectSection("general");
                        Pump(90);
                        Check(shell.GetVisualDescendants().OfType<TextBlock>().Any(t => t.IsEffectivelyVisible &&
                            t.Text?.Contains("©") == true &&
                            t.TextAlignment == TextAlignment.Left), "字体版权未左对齐");
                        var motion = shell.GetVisualDescendants().OfType<ToggleSwitch>()
                            .SingleOrDefault(b => b.IsEffectivelyVisible && Equals(b.OnContent, "跟随系统"));
                        Check(motion is { IsChecked: false } && MotionEngine.ReduceMotion,
                            prefix + "减少动效时界面动效开关应处于关闭位置");
                        var settings = (SettingsView)host.Content!;
                        shell.ApplyBackdrop("mica", persist: false);
                        Pump(90);
                        var localPanes = Get<Dictionary<string, Control>>(settings, "_panes");
                        foreach (var local in new[] { "keyboard", "energy", "accessibility", "labs", "security-vault", "apps", "news", "research-os" })
                        {
                            categories[local].BringIntoView();
                            settings.SelectSection(local);
                            Pump(120);
                            var page = localPanes[local];
                            Check(page.IsEffectivelyVisible, prefix + local + " 未显示");
                            if (local != "security-vault" && page is StackPanel localPage)
                                Check(!localPage.Children.OfType<TextBlock>().Any(t => t.FontSize == UiScale.Value), local + " 重复显示页标题");
                            if (local == "keyboard")
                            {
                                var boxes = page.GetVisualDescendants().OfType<ComboBox>().ToArray();
                                boxes[0].Focus(NavigationMethod.Tab);
                                boxes[0].SelectedIndex = 1;
                                boxes[1].SelectedIndex = 1;
                                Check(boxes[1].SelectedIndex == 0 && boxes[0].SelectedIndex == 1, "快捷键冲突未阻止");
                                Save(shell, prefix + "key-conflict");
                                boxes[0].SelectedIndex = 0;
                            }
                            if (local == "energy")
                            {
                                var switches = page.GetVisualDescendants().OfType<ToggleSwitch>().ToArray();
                                switches[0].IsChecked = true;
                                Check(switches[0].IsChecked == true && switches[1].IsEnabled &&
                                    Get<DispatcherTimer>(shell, "_clockTimer").Interval == TimeSpan.FromSeconds(shell.IsActive ? 1 : 15),
                                    "节能设置未生效");
                            }
                            if (local == "accessibility")
                            {
                                var readingToggles = page.GetVisualDescendants().OfType<ToggleSwitch>().ToArray();
                                Check(readingToggles.Length == 4, "无障碍设置不全");
                                readingToggles[2].IsChecked = readingToggles[3].IsChecked = true;
                                Check(shell.Classes.Contains("strong-focus") && shell.Classes.Contains("wide-thumb"), "辅助样式未应用");
                                readingToggles[2].IsChecked = readingToggles[3].IsChecked = false;
                                var readingScale = page.GetVisualDescendants().OfType<Slider>().Single();
                                readingScale.Value = 3;
                                Pump(240);
                                Check(readingScale.Value == 3 &&
                                    Get<LayoutTransformControl>(shell, "_scaleHost").LayoutTransform is ScaleTransform { ScaleX: 1.25, ScaleY: 1.25 },
                                    "无障碍缩放未应用");
                                Save(shell, prefix + "access-zoom");
                                readingScale.Value = 0;
                            }
                            if (local == "labs")
                            {
                                var toggles = page.GetVisualDescendants().OfType<ToggleSwitch>().ToArray();
                                Check(toggles.Length == 5, "缺少实验功能");
                                foreach (var toggle in toggles.Take(3)) toggle.IsChecked = true;
                                var options = typeof(MainWindow).GetProperty("Options", Private)!.GetValue(shell)!;
                                Check(new[] { "ShadowComparison", "AlertsFirst", "MinuteContext" }.All(name =>
                                    options.GetType().GetProperty(name)!.GetValue(options) is true), "实验偏好未生效");
                                foreach (var toggle in toggles.Take(3)) toggle.IsChecked = false;
                                var utc = toggles[3];
                                utc.IsChecked = true;
                                Check(Get<TextBlock>(shell, "_statusClockTxt").Text?.StartsWith("UTC ") == true, "世界时钟未应用");
                                utc.IsChecked = false;
                            }
                            if (local == "apps")
                            {
                                var launch = Get<Action<Uri>>(settings, "_launchUri");
                                var sent = new List<Uri>();
                                Set(settings, "_launchUri", (Action<Uri>)sent.Add);
                                var symbolBox = Get<TextBox>(settings, "_appSymbol");
                                try
                                {
                                    symbolBox.Text = "qqq";
                                    Call(settings, "RefreshAppSymbol");
                                    Check(symbolBox.Text == "qqq" && sent.Count == 0, "手填标的被覆盖或自动发送");
                                    Call(settings, "Share", "TradingView");
                                    Call(settings, "Share", "Yahoo Finance");
                                    symbolBox.Text = "QQQ";
                                    Pump(90);
                                    Save(shell, prefix + "connected-apps");
                                    symbolBox.Text = "QQQ&extra=1";
                                    Call(settings, "Share", "TradingView");
                                    Check(sent.Select(u => u.AbsoluteUri).SequenceEqual(new[] {
                                        "https://www.tradingview.com/chart/?symbol=QQQ", "https://finance.yahoo.com/quote/QQQ/" }),
                                        "第三方页面传参或非法输入拦截有误");
                                    var start = (System.Diagnostics.ProcessStartInfo)typeof(SettingsView)
                                        .GetMethod("ToolStart", System.Reflection.BindingFlags.Static | System.Reflection.BindingFlags.NonPublic)!
                                        .Invoke(null, new object[] { @"C:\Example\tool.exe", "QQQ" })!;
                                    Check(!start.UseShellExecute && start.ArgumentList.SequenceEqual(new[] { "QQQ" }) &&
                                        start.WorkingDirectory == @"C:\Example" && !start.Environment.ContainsKey("PATH"),
                                        "本机工具启动参数或环境隔离有误");
                                }
                                finally { Set(settings, "_launchUri", launch); }
                            }
                            if (local == "security-vault")
                            {
                                using var sampleVault = System.Text.Json.JsonDocument.Parse("""{"ok":true,"vault":{"enrolled":true,"sealed":false}}""");
                                Call(Get<object>(settings, "_vault"), "Apply", sampleVault.RootElement);
                            }
                            Pump(100);
                            Save(shell, prefix + "local-" + local);
                            if (local == "energy") page.GetVisualDescendants().OfType<ToggleSwitch>().First().IsChecked = false;
                        }
                        settings.SelectSection("general");
                        Pump(120);
                        var general = localPanes["general"];
                        var fonts = Get<ComboBox>(settings, "_fontFamilyCombo");
                        var prior = fonts.SelectedIndex;
                        var applying = Get<bool>(settings, "_applying");
                        Set(settings, "_applying", true);
                        try
                        {
                            foreach (var (id, expected) in new[] { ("yahei", "Microsoft YaHei © Microsoft"), ("misans", "MiSans © Xiaomi") })
                            {
                                UiFactory.SelectComboTag(fonts, id);
                                Pump(60);
                                Check(general.GetVisualDescendants().OfType<TextBlock>().Single(t => t.Text?.Contains('©') == true).Text == expected,
                                    prefix + "设置字体版权未更新 " + id);
                                Save(shell, prefix + "font-" + id);
                            }
                        }
                        finally
                        {
                            fonts.SelectedIndex = prior;
                            Set(settings, "_applying", applying);
                        }
                        var groups = ((StackPanel)general).Children.OfType<Border>().ToArray();
                        Check(groups.Length >= 3 && groups.All(g => g.Classes.Contains("settings-group")
                            && g.Background is ISolidColorBrush { Color.A: > 0 and < 150 }),
                            prefix + "外观与通用未按功能分组或云母被遮挡");
                        shell.ApplyBackdrop("solid", persist: false);
                        var original = offline.ChannelResponse;
                        offline.ChannelResponse = uri => Task.FromResult(uri.AbsolutePath switch
                        {
                            "/api/settings" => """{"config":{"strategy_mode":"core_index","venue":"binance","execution_mode":"paper","live_auto_trade_enabled":false,"prediction_live_enabled":false,"updated_at":"sample","github_update_channel":"releases","github_update_repo":"offline/sample","github_update_branch":"main","github_update_poll_minutes":30,"github_update_enabled":true,"github_update_notify":true,"workspace_partition":"crypto_omni","us_session_mode":"regular","prediction_live_provider":"binance_prediction"}}""",
                            "/api/system/update-status" => """{"ok":true,"last_check_status":"ok","update_available":false,"can_apply_update":false,"local":{"dirty":true}}""",
                            "/api/agent-hub/overview" => """{"ok":true,"proposals":[{"status":"APPROVED","reviewed_by":"system:research_gate","symbol":"TEST","proposal_id":"demo-approved","reviewed_utc":"2026-12-21T12:00:00Z"},{"status":"PENDING_HUMAN_APPROVAL","proposal_id":"demo-pending","created_utc":"2026-12-19T08:00:00Z","venue":"schwab","side":"BUY","symbol":"TEST","actor":"测试","notional_usd":200,"rationale":"外部提案需人工复核"}]}""",
                            "/api/research/dispatcher/status" => """{"ok":true,"config":{"auto_approve_research":true,"auto_propose_if_pass":true},"history":[{"passed_oos_gate":false}]}""",
                            "/api/strategies/custom" => """{"ok":true,"loaded":[],"strategies":[{"name":"core_index","label_cn":"核心指数"},{"name":"alpha_stock_swing","label_cn":"美股波段策略"}]}""",
                            "/api/docs/manuals" => """{"ok":true,"tutorial_md":"# 新手快速入门\n\n> 先确认当前渠道。\n\n- 打开 **模拟盘**\n\n| 类别 | 渠道 |\n| --- | --- |\n| 现货 | 币安 |"}""",
                            _ => "{}",
                        });
                        Finish(settings.RefreshAsync());
                        var materialBox = Get<ComboBox>(settings, "_backdropCombo");
                        UiFactory.SelectComboTag(materialBox, "acrylic");
                        Pump(160);
                        var chosenIndex = materialBox.SelectedIndex;
                        MotionEngine.ReduceMotion = false;
                        for (int pass = 0; pass < 2; pass++)
                        {
                            materialBox.IsDropDownOpen = true;
                            Pump(36);
                            var selected = (ComboBoxItem)materialBox.ContainerFromIndex(materialBox.SelectedIndex)!;
                            var menu = TopLevel.GetTopLevel(selected)!;
                            var panel = menu.GetVisualDescendants().OfType<Border>().Single(x => x.Name == "PopupBorder");
                            var content = panel.Child!;
                            Check(selected.GetVisualDescendants().OfType<Border>().Count(x => x.Name == "OptionRow") == 1 &&
                                selected.GetVisualDescendants().Any(x => x is Control { Name: "OptionCheck", IsEffectivelyVisible: true }),
                                prefix + "材质菜单选项缺少统一行或选中标记");
                            Check(panel.Opacity == 1 && (MotionEngine.Enabled ? content.Opacity is > 0 and < 1 : content.Opacity == 1),
                                prefix + "弹出内容未进入动画或底色闪动");
                            using var shot = new RenderTargetBitmap(PixelSize.FromSize(menu.Bounds.Size, 1), new Vector(96, 96));
                            shot.Render(menu);
                            if (pass == 0) shot.Save(Path.Combine(folder, prefix + "material-opening.png"));
                            Pump(260);
                            Check(content.Opacity == 1 && materialBox.SelectedIndex == chosenIndex && content.RenderTransform is ScaleTransform { ScaleX: 1, ScaleY: 1 },
                                prefix + "菜单未归位或选择改变");
                            shot.Render(menu);
                            shot.Save(Path.Combine(folder, prefix + "material-menu.png"));
                            materialBox.IsDropDownOpen = false;
                            Pump(60);
                            MotionEngine.ReduceMotion = true;
                        }
                        MotionEngine.ReduceMotion = false;
                        var actions = new ContextMenu { Items = { new MenuItem { Header = "样例" } } };
                        actions.Open(materialBox);
                        Pump(36);
                        Check(!MotionEngine.Enabled || actions.Opacity is > 0 and < 1, prefix + "上下文菜单没有弹出动效");
                        Pump(260);
                        Check(actions.Opacity == 1, prefix + "上下文菜单未归位");
                        actions.Close();
                        Pump(50);
                        actions.Open(materialBox);
                        Pump(36);
                        actions.Close();
                        MotionEngine.ReduceMotion = true;
                        Pump(36);
                        actions.Open(materialBox);
                        Pump(36);
                        Check(actions.Opacity == 1 && actions.RenderTransform is ScaleTransform { ScaleX: 1, ScaleY: 1 },
                            prefix + "快速重开菜单后仍残留过渡状态");
                        actions.Close();
                        MotionEngine.ReduceMotion = false;
                        var flyout = new Flyout { Content = new TextBlock { Text = "样例" } };
                        flyout.ShowAt(materialBox);
                        Pump(36);
                        var presenter = ((Control)flyout.Content!).GetVisualAncestors().OfType<FlyoutPresenter>().FirstOrDefault();
                        Check(presenter != null && (!MotionEngine.Enabled || presenter.Opacity is > 0 and < 1), prefix + "操作弹层没有弹出动效");
                        Pump(260);
                        Check(presenter?.Opacity == 1, prefix + "操作弹层未归位");
                        flyout.Hide();
                        MotionEngine.ReduceMotion = true;
                        var slider = general.GetVisualDescendants().OfType<Slider>().Single(c => c.IsEffectivelyVisible);
                        slider.Value = 75;
                        Pump(100);
                        using var appearance = System.Text.Json.JsonDocument.Parse(DesktopPaths.TryReadConfigText("desktop_appearance.json") ?? "{}");
                        Check(appearance.RootElement.GetDouble("acrylic_depth") == 75 && shell.BackdropMode == "acrylic"
                            && UiFactory.ResBrush("SurfaceBaseBrush") is ISolidColorBrush { Color.A: 113 or 177 }, "亚克力深度未生效或未保存");
                        Get<TextBox>(settings, "_pollSecBox").Text = "8";
                        Pump(120);
                        Save(shell, prefix + "pending-general");
                        slider.Value = 50;
                        UiFactory.SelectComboTag(materialBox, "solid");
                        Call(settings, "DiscardSection");
                        shell.ApplyBackdrop("solid", persist: false);
                        settings.SelectSection("engine");
                        var originalTiming = offline.ActionResponse;
                        offline.ActionResponse = (_, request) =>
                        {
                            string venue = request.GetArr("venues").Single().GetString()!;
                            var samples = new Dictionary<string, object>
                            {
                                [venue] = new { ok = venue != "okx", samples = venue == "bybit" ? 2 : 3,
                                    tcp_rtt_min_ms = 11.27, tcp_rtt_p50_ms = 12.4, tcp_rtt_max_ms = 30, tls_avg_ms = 167.5 }
                            };
                            return new() { Content = new StringContent(System.Text.Json.JsonSerializer.Serialize(new { ok = true, venues = samples })) };
                        };
                        var measure = settings.GetVisualDescendants().OfType<Button>().Single(b => Equals(b.Content, "实测 5 大市场延迟"));
                        measure.RaiseEvent(new Avalonia.Interactivity.RoutedEventArgs(Button.ClickEvent));
                        Pump(400);
                        var stats = Get<StackPanel>(settings, "_marketTiming");
                        Check(stats.IsEffectivelyVisible && stats.Children.OfType<Grid>().Count() == 6 &&
                            stats.GetVisualDescendants().OfType<TextBlock>().Count(x => x.Text == "3/3") == 3,
                            prefix + "五市场未区分完整、部分与失败样本");
                        Save(shell, prefix + "market-timing");
                        offline.ActionResponse = originalTiming;
                        foreach (var (section, field, count) in new[] { ("tradfi-broker", "_usVenueCards", 5),
                            ("crypto-exchange", "_cryptoVenueCards", 7), ("prediction", "_predVenueCards", 2) })
                        {
                            settings.SelectSection(section);
                            Pump(120);
                            var cards = Get<Dictionary<string, Border>>(settings, field);
                            Check(cards.Count == count && cards.Values.All(c => c.IsEffectivelyVisible &&
                                c.CornerRadius == UiScale.Medium && c.Bounds.Height >= UiScale.Rail && c.Child is Button),
                                prefix + section + " 渠道卡片缺失、不可聚焦或高度不足");
                            if (section == "tradfi-broker")
                            {
                                LocaleService.ApplyToTree(settings);
                                foreach (var (id, upper, lower) in new[] { ("schwab", "Charles Schwab", "嘉信理财"), ("ibkr", "Interactive Brokers", "盈透证券") })
                                {
                                    var lines = cards[id].GetVisualDescendants().OfType<TextBlock>().Select(t => t.Text).ToArray();
                                    Check(Array.IndexOf(lines, upper) >= 0 && Array.IndexOf(lines, lower) > Array.IndexOf(lines, upper),
                                        prefix + id + " 券商应为英文在上、中文在下");
                                }
                            }
                            Check(cards.Values.All(c => c.ClipToBounds && c.BorderThickness == default) &&
                                !Get<Button>(settings, "_save").IsEffectivelyVisible, prefix + section + " 设置仍有常驻标题栏或多层描边");
                            Save(shell, prefix + (section == "prediction" ? "prediction-settings" : section));
                            if (section == "prediction")
                            {
                                var card = cards["binance_prediction"];
                                var labels = card.GetVisualDescendants().OfType<StackPanel>().First(p =>
                                    p.Children.OfType<TextBlock>().Any(b => b.Text == "预测钱包与合约"));
                                foreach (var text in labels.Children.OfType<TextBlock>()) text.FontSize *= 1.25;
                                Pump(120);
                                var labelOrigin = labels.TranslatePoint(default, card);
                                Check(labelOrigin != null && Math.Abs(labelOrigin.Value.Y + labels.Bounds.Height / 2 - card.Bounds.Height / 2) <= 1,
                                    prefix + "放大字体后渠道文字未居中");
                                Save(shell, prefix + "prediction-scaled");
                                foreach (var text in labels.Children.OfType<TextBlock>()) text.FontSize /= 1.25;
                                Pump(100);
                            }
                            if (section == "tradfi-broker")
                            {
                                var oldAction = offline.ActionResponse;
                                Set(settings, "_launchUri", (Action<Uri>)(_ => throw new InvalidOperationException()));
                                offline.ActionResponse = (_, _) => new() { Content = new StringContent("""{"ok":true,"session_id":"sample","authorization_url":"https://api.schwabapi.com/v1/oauth/authorize?state=sample","callback_url":"https://127.0.0.1"}""") };
                                Click(Get<Button>(settings, "_openLogin"));
                                Pump(200);
                                var retry = Get<Button>(settings, "_reopenLogin");
                                Check(retry.IsEffectivelyVisible && Get<TextBlock>(settings, "_oauthHint").Text!.Contains("浏览器"),
                                    prefix + "浏览器启动失败后页面未显示重试入口");
                                Save(shell, prefix + "login-retry");
                                offline.ActionResponse = oldAction;
                            }
                        }
                        foreach (var section in new[] { "strategy", "agent-hub" })
                        {
                            settings.SelectSection(section);
                            Pump(220);
                            Save(shell, prefix + section);
                            if (section == "agent-hub")
                            {
                                var proposals = Get<StackPanel>(settings, "_ahProposalsSp");
                                var pending = proposals.Children.OfType<Button>().Single();
                                pending.RaiseEvent(new Avalonia.Interactivity.RoutedEventArgs(Button.ClickEvent));
                                Pump(110);
                                Get<ScrollViewer>(settings, "_rightScroll").ScrollToEnd();
                                Pump(140);
                                Save(shell, prefix + "pending-reviews");
                                Check(proposals.Children.OfType<Border>().Count() == 1 &&
                                    proposals.GetVisualDescendants().OfType<TextBlock>().Any(label => label.Text == "规则自动批准"),
                                    prefix + "待审队列未保留原提案或审批结果");
                                proposals.Children.OfType<Button>().Single().RaiseEvent(new Avalonia.Interactivity.RoutedEventArgs(Button.ClickEvent));
                                var reviewLanguage = LocaleService.CurrentLanguage;
                                try
                                {
                                    foreach (var lang in LocaleService.SupportedLanguages.Select(l => l.Code).Where(code => code != "zh-CN"))
                                    {
                                        LocaleService.SetLanguage(lang, persist: false);
                                        Call(shell, "RefreshStatusLanguage");
                                        settings.OnLocaleChanged();
                                        foreach (var area in new[] { "agent-hub", "general", "tradfi-broker", "crypto-ops", "prediction" })
                                        {
                                            settings.SelectSection(area);
                                            LocaleService.ApplyToTree(shell);
                                            Pump(100);
                                            var visible = settings.GetVisualDescendants().OfType<TextBlock>()
                                                .Where(c => c.IsEffectivelyVisible).Select(c => c.Text).ToList();
                                            Check(visible.Contains(LocaleService.Tr("智能体审批")) &&
                                                (area != "agent-hub" || (visible.Contains(LocaleService.Tr("待人工复核")) && visible.Contains(LocaleService.Tr("旧提案缺少本次核验，外部提案需人工复核。")))) &&
                                                (area != "tradfi-broker" || visible.Contains(LocaleService.Tr("嘉信理财"))) &&
                                                (area != "crypto-ops" || visible.Contains(LocaleService.Tr("R 倍数"))) &&
                                                (area != "prediction" || visible.Contains(LocaleService.Tr("% / 日"))) &&
                                                (area != "general" || visible.Contains(LocaleService.Tr("界面语言与时区"))),
                                                prefix + lang + area + " 设置文本未随语言切换");
                                            if (lang == "en-US")
                                                Check(!shell.GetVisualDescendants().OfType<TextBlock>().Any(x =>
                                                    x.IsEffectivelyVisible && x.Text?.Any(c => c >= '一' && c <= '鿿') == true),
                                                    prefix + area + " 英文设置或状态栏残留中文");
                                            if (area == "agent-hub" || lang == "en-US") Save(shell, prefix + lang + "-" + area);
                                        }
                                    }
                                }
                                finally
                                {
                                    LocaleService.SetLanguage(reviewLanguage, persist: false);
                                    Call(shell, "RefreshStatusLanguage");
                                    settings.OnLocaleChanged();
                                    settings.SelectSection("agent-hub");
                                    LocaleService.ApplyToTree(shell);
                                    Pump(150);
                                }
                                Check(proposals.Children.OfType<TextBlock>().Any(label => label.Text == "旧提案缺少本次核验，外部提案需人工复核。"),
                                    prefix + "切回简体中文后审批原因有误");
                                var saved = offline.ChannelResponse;
                                offline.ChannelResponse = _ => Task.FromResult("""{"ok":true,"config":{"auto_enabled":true}}""");
                                Finish((Task)Call(settings, "LoadDispatcherAsync")!);
                                Pump(100);
                                Check(Get<ToggleSwitch>(settings, "_autoReview").IsEffectivelyEnabled &&
                                    Get<TextBlock>(settings, "_reviewHint").Text?.Contains("重启") == true, prefix + "旧服务未解释审批不可用");
                                Save(shell, prefix + "review-legacy");
                                offline.ChannelResponse = saved;
                            }
                        }
                        CheckWorkshop(shell, settings, prefix, Save);
                        settings.SelectSection("manuals");
                        Pump(140);
                        LocaleService.ApplyToTree(settings);
                        var tools = Get<StackPanel>(settings, "_manualTools");
                        var tabs = Get<Dictionary<string, Button>>(settings, "_manualTabBtns");
                        Check(tools.IsEffectivelyVisible && tabs.Values.All(b => b.TranslatePoint(new Point(b.Bounds.Width, 0), tools)?.X <= 0) &&
                            tabs.Values.First().TranslatePoint(new Point(0, 0), tools)?.Y == 0,
                            prefix + "手册工具栏未在顶部或与章节重叠");
                        Save(shell, prefix + "manuals");
                        var reader = Get<MarkdownViewerControl>(settings, "_markdownViewer");
                        reader.RenderMarkdown("# 使用手册\n\n> 7×24 模拟行情 · 简中 / 繁中 / English\n\n" +
                            string.Join("\n\n", Enumerable.Range(1, 90).Select(i => $"第 {i} 节 · 模拟账户与行情")));
                        Pump(120);
                        var document = reader.GetVisualDescendants().OfType<ScrollViewer>().First();
                        Check(document.Extent.Height > document.Viewport.Height &&
                            Math.Abs((document.TranslatePoint(new Point(document.Bounds.Width, 0), settings)?.X ?? 0) - settings.Bounds.Width) <= 1,
                            prefix + "手册滚动区域未贴齐设置页右边缘");
                        Save(shell, prefix + "manual-scroll");
                        document.ScrollToEnd();
                        Pump(80);
                        Check(document.Offset.Y > 0, prefix + "手册无法滚到底部");
                        Save(shell, prefix + "manual-end");
                        settings.SelectSection("about");
                        Pump(120);
                        Check(!HasBrandFrame(settings), prefix + "关于页仍显示独立版本图标");
                        Check(settings.GetVisualDescendants().OfType<TextBlock>()
                            .Any(t => t.IsEffectivelyVisible && t.Text?.StartsWith("构建日期  UTC+8") == true), prefix + "缺少真实构建日期");
                        LocaleService.ApplyToTree(settings);
                        Check(settings.GetVisualDescendants().OfType<TextBlock>().Any(t => t.IsEffectivelyVisible && t.Text == "for Windows"),
                            prefix + "关于页平台名被本地化");
                        Save(shell, prefix + "about");
                        Button Row(string title) => settings.GetVisualDescendants().OfType<TextBlock>()
                            .First(t => t.IsEffectivelyVisible && t.Text == title).GetVisualAncestors().OfType<Button>().First();
                        var originalOpen = Get<Action<Uri>>(settings, "_launchUri");
                        Uri? saltTarget = null;
                        Set(settings, "_launchUri", (Action<Uri>)(uri => saltTarget = uri));
                        var saltLink = Row("Powered by SaltUI");
                        Click(saltLink);
                        Set(settings, "_launchUri", originalOpen);
                        Check(saltTarget?.AbsoluteUri == "https://github.com/Moriafly/SaltUI", prefix + "组件源码链接不正确");
                        var copyright = settings.GetVisualDescendants().OfType<TextBlock>()
                            .First(t => t.IsEffectivelyVisible && t.Text?.Contains("PRISM Studio 版权所有") == true);
                        Check(copyright.TranslatePoint(default, settings)!.Value.Y - saltLink.TranslatePoint(default, settings)!.Value.Y
                            <= UiScale.Value, prefix + "页脚行距过大");
                        Set(settings, "_deviceInfo", (Func<(string, string)>)(() => ("示例制造商", "示例型号")));
                        Click(Row("更多"));
                        Pump(200);
                        Check(!shell.OwnedWindows.Any() && settings.GetVisualDescendants().OfType<TextBlock>()
                            .Any(t => t.IsEffectivelyVisible && t.Text == "示例型号"), prefix + "更多未在设置内显示");
                        Save(shell, prefix + "more");
                        Click(settings.GetVisualDescendants().OfType<Button>().Single(b => b.IsEffectivelyVisible && b.Name == "BackToAbout"));
                        Pump(150);
                        Check(Row("更多").IsEffectivelyVisible, prefix + "未返回关于");
                        var aboutWidth = shell.Width;
                        shell.Width = UiScale.Full;
                        Pump(180);
                        Save(shell, prefix + "about-wide");
                        Click(Row("更多"));
                        Pump(180);
                        Save(shell, prefix + "more-wide");
                        tradingHost.TogglePrivacyMask();
                        Pump(100);
                        Check(Row("更多").IsEffectivelyVisible, prefix + "隐匿时仍显示设备信息");
                        Call(settings, "ShowMore");
                        Pump(100);
                        Check(Row("更多").IsEffectivelyVisible, prefix + "隐匿时能重新进入设备信息");
                        tradingHost.TogglePrivacyMask();
                        shell.Width = aboutWidth;
                        Pump(180);
                        foreach (var (title, file) in new[] { ("制作人员", "team"), ("使用开源项目", "projects"),
                            ("项目致谢", "thanks"), ("环境检测", "environment"), ("更新日志", "changelog") })
                        {
                            Click(Row(title));
                            for (int i = 0; i < 50 && !shell.OwnedWindows.Any(); i++) Pump(40);
                            Pump(120);
                            var sheet = shell.OwnedWindows.Single();
                            Check(sheet.ClientSize.Height < shell.ClientSize.Height && sheet.ClientSize.Width < shell.ClientSize.Width,
                                prefix + title + "超出主窗");
                            Save(sheet, prefix + file);
                            sheet.Close();
                            Pump(120);
                        }
                        foreach (var mode in new[] { "acrylic", "mica", "solid" })
                        {
                            shell.ApplyBackdrop(mode, persist: false);
                            Pump(100);
                            var root = (ISolidColorBrush)UiFactory.ResBrush("SurfaceBaseBrush");
                            var page = (ISolidColorBrush)UiFactory.ResBrush("SurfacePageBrush");
                            var link = Row("项目源码");
                            var states = (IPseudoClasses)link.Classes;
                            states.Add(":pointerover");
                            Pump(80);
                            Check(link.ContextMenu?.Items.Count == 1 &&
                                (mode == "solid" || link.Background is ISolidColorBrush { Color.A: > 0 and <= 24 }
                                    && root.Color.A <= 152 && UiFactory.ResBrush("BorderGroupBrush") is ISolidColorBrush { Color.A: 0 }),
                                prefix + mode + " 关于外链缺少复制入口、悬停遮住材质或仍有分组描边");
                            states.Remove(":pointerover");
                            Check(mode == "solid" ? root.Color.A == 255 && page.Color.A == 255 :
                                root.Color.A <= 184 && page.Color.A == 0 && shell.TransparencyBackgroundFallback is ISolidColorBrush { Color.A: 255 },
                                prefix + mode + "材质被遮挡或缺少不透明回退");
                        }
                        var openSource = Row("更新来源与通知");
                        Click(openSource);
                        Pump(250);
                        var poll = Get<TextBox>(settings, "_ghPollMinBox");
                        poll.Focus();
                        Pump(100);
                        Check(poll.IsFocused && poll.GetVisualDescendants().OfType<Border>()
                            .Any(b => b.Name == "PART_BorderElement" && b.BorderThickness == new Thickness(2)), prefix + "更新设置焦点框缺边");
                        Save(shell, prefix + "about-source");
                        Click(openSource);
                        offline.ChannelResponse = original;
                    }
                }
            }

            Call(shell, "OpenExperiment", "engine", "");
            Pump(180);
            Check(host.Content is QuantEngineView && Get<string>(host.Content!, "_filter") == "arena" &&
                !Get<Button>(host.Content!, "_btnActivate").IsEnabled, "实验室未进入只读影子策略页");
            Call(shell, "OpenExperiment", "journal", "");
            Pump(180);
            Check(host.Content is JournalView && Get<ScrollViewer>(host.Content!, "_panelRepro").IsVisible,
                "实验室未进入系统复现记录");
            foreach (var key in new[] { "montecarlo", "timemachine", "cross" })
            {
                Call(shell, "OpenExperiment", "research", key);
                Pump(180);
                Check(host.Content is ResearchView && Get<string>(host.Content!, "_activeTab") == key, "研究实验入口未切换 " + key);
            }
            shell.NavigateTo("home");
            Pump(320);
            var number = Get<TextBlock>(host.Content!, "_txtEquity");
            void Quote(int value) => MotionEngine.AnimateNumericValue(number, value, n => n.ToString("F2", System.Globalization.CultureInfo.InvariantCulture));
            Quote(1243);
            Check(number is { Text: "1243.00", Opacity: 1 }, "减少动效时数值未直接落定");
            MotionEngine.ReduceMotion = false;
            if (!MotionEngine.Enabled)
                Console.WriteLine("系统动画已关闭，跳过动态帧检查");
            else
            {
                Quote(1245);
                Check(number is { Text: "1245.00", Opacity: 0 } && Get<int>(number.Parent!, "_changed") == 8,
                    "读数没有立即更新，或移动了未变位");
                Pump(48);
                Save(shell, "number-moving");
                Pump(400);
                Check(number.Opacity == 1, "数值没有归位");
                Quote(1241);
                MotionEngine.CancelNumericValue(number);
                Check(number.Opacity == 1 && Get<int>(number.Parent!, "_changed") == 0, "遮罩后还在绘制旧数值");

                var waiting = Get<Control>(shell, "_busyPulse");
                shell.SetGlobalBusy(true, "加载研究数据");
                Pump(140);
                Check(waiting.IsEffectivelyVisible && waiting is not ProgressBar, "等待时未显示专用加载动效");
                Save(shell, "waiting");
                shell.SetGlobalBusy(false, null);
                Pump(80);
                Check(!waiting.IsVisible, "工作完成后等待动画仍在播放");
                var marker = Get<Border>(Get<object>(shell, "_navigation"), "_marker");
                var shift = (TranslateTransform)marker.RenderTransform!;
                shell.Width = 1173;
                Pump(220);
                double start = shift.Y;
                shell.NavigateTo("research");
                Check(host.Content is ResearchView { Opacity: < 1 }, "切页没有进入过渡");
                Check(((Control)host.Content!).Opacity >= .9, "页面切换首帧过暗");
                Check(((Control)host.Content!).RenderTransform is TranslateTransform { Y: > 0 }, "页面切换只有淡入，没有位移");
                Pump(36);
                var surfaces = ((Control)host.Content!).GetVisualDescendants().OfType<Border>()
                    .Where(b => b.IsEffectivelyVisible && b.Classes.Contains("bento-pane")).ToList();
                Check(surfaces.Count(b => b.Opacity < 1) >= 2, "研究台分组没有依次进入");
                Check(surfaces.All(b => b.Opacity >= .9), "分组切换首帧过暗");
                Pump(460);
                Check(surfaces.All(b => b.Opacity == 1 && b.RenderTransform is not TranslateTransform { Y: not 0 }),
                    "分组入场后有残留位移或透明度");
                Check(marker.Bounds.Width >= UiScale.Field && marker.IsEffectivelyVisible, "导航选中背景未覆盖当前项");
                Check(shift.Y != start && ((Control)host.Content!).Opacity == 1, "侧栏指示条或页面未归位");
                var tabs = Get<object>(host.Content!, "_tabs");
                var move = Get<TranslateTransform>(tabs, "_offset");
                var button = Get<Dictionary<string, Button>>(tabs, "_buttons")["factors"];
                double left = move.X;
                var pressed = typeof(Button).GetProperty(nameof(Button.IsPressed))!;
                pressed.SetValue(button, true);
                Pump(160);
                var face = button.GetVisualChildren().OfType<Border>().Single(b => b.Name == "PART_Bg");
                Check(face.RenderTransform is ScaleTransform { ScaleX: < 1 }, "按钮按压无反馈");
                var salt = Get<object>(tabs, "_salt");
                Check(Get<Bitmap?>(salt, "_frame") == null, "研究台窄窗异步替换了首帧字形");
                if (Get<Bitmap?>(salt, "_frame") != null)
                    Check(Get<Dictionary<Button, double>>(salt, "_motion").GetValueOrDefault(button) < 0, "页签可见层未响应按压");
                pressed.SetValue(button, false);
                Click(button);
                var pane = Get<Dictionary<string, Control>>(host.Content!, "_tabPanes")["factors"];
                Check(pane.RenderTransform is TranslateTransform { X: > 0 }, "功能切换没有响应滑动方向");
                Pump(80);
                Check(Get<Border>(tabs, "_selection").Opacity == 1 && move.X > left && move.X < button.Bounds.X &&
                    pane.Opacity >= .9, "页签滑动中途跳帧或内容过暗");
                Save(shell, "research-slide");
                Pump(440);
                Check(move.X != left && face.RenderTransform is ScaleTransform { ScaleX: 1 }, "页签指示线或按键回弹未完成");
                Check(pane.Opacity == 1 && pane.RenderTransform is TranslateTransform { X: 0, Y: 0 }, "功能切换后未归位");
                Save(shell, "research-factors");
                shell.Width = 1600;
                shell.Height = 920;
                Pump(350);
                double topY = move.Y;
                var cross = Get<Dictionary<string, Button>>(tabs, "_buttons")["cross"];
                Click(cross);
                Pump(440);
                Check(move.Y != topY && cross.Classes.Contains("current"), "宽屏研究侧栏指示条未随选择移动");
                Check(Get<Bitmap?>(salt, "_frame") == null && cross.Opacity == 1, "研究侧栏异步替换了首帧字形");
                Check(((Control)host.Content!).GetVisualDescendants().OfType<TextBlock>().Any(t =>
                    t.Text == "Lumen OS 2.0" && t.IsEffectivelyVisible) && ((Control)host.Content!).GetVisualDescendants().OfType<TextBlock>().Any(t => t.Text == "Designed by" && t.IsEffectivelyVisible), "宽屏研究台缺少底部署名");
                Save(shell, "research-wide");
                shell.NavigateToSettingsSection("research-os");
                Pump(180);
                var researchSettings = Get<Dictionary<string, Control>>(host.Content!, "_panes")["research-os"];
                var choices = researchSettings.GetVisualDescendants().OfType<ComboBox>().ToArray();
                Check(choices.Length == 8, "研究台设置缺少默认值");
                foreach (var choice in choices) choice.SelectedIndex = 1;
                shell.NavigateTo("research");
                Pump(350);
                Check(UiFactory.GetComboTag(Get<ComboBox>(host.Content!, "_cmbMarket")) == "tradfi" &&
                    UiFactory.GetComboTag(Get<ComboBox>(host.Content!, "_cmbInterval")) == "1h" &&
                    UiFactory.GetComboTag(Get<ComboBox>(host.Content!, "_cmbLimit")) == "1500" &&
                    UiFactory.GetComboTag(Get<ComboBox>(host.Content!, "_cmbCsFactor")) == "tsmom_multi" &&
                    UiFactory.GetComboTag(Get<ComboBox>(host.Content!, "_cmbCsHorizon")) == "4" &&
                    UiFactory.GetComboTag(Get<ComboBox>(host.Content!, "_cmbCtaTrend")) == "tanh" &&
                    UiFactory.GetComboTag(Get<ComboBox>(host.Content!, "_cmbCtaRebal")) == "qp_static" &&
                    UiFactory.GetComboTag(Get<ComboBox>(host.Content!, "_cmbCtaBars")) == "5", "返回研究台时没有应用新的默认值");
                Save(shell, "research-defaults");
                foreach (var choice in choices) choice.SelectedIndex = 0;
                shell.NavigateTo("home");
                shell.NavigateTo("trade");
                shell.NavigateTo("home");
                MotionEngine.ReduceMotion = true;
                Pump(100);
                Check(host.Content is HomeView { Opacity: 1 } home && home.GetVisualDescendants().OfType<Border>()
                    .Where(b => b.Classes.Contains("bento-pane") && b.IsEffectivelyVisible)
                    .All(b => b.Opacity == 1 && b.RenderTransform is not TranslateTransform { Y: not 0 }),
                    "快速切换后关闭动效未归位");
            }
            return Result();
        }
        finally { shell.Close(); }
    }
}
