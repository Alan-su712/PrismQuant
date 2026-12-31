using Avalonia;
using Avalonia.Controls;
using Avalonia.Controls.Presenters;
using Avalonia.Media;
using Avalonia.Media.Imaging;
using Avalonia.VisualTree;
using PrismQuantDesktop.Dialogs;
using PrismQuantDesktop.Services;

internal static partial class TerminalCheck
{
    private static int CheckHover(string folder)
    {
        Directory.CreateDirectory(folder);
        foreach (bool dark in new[] { true, false })
        {
            typeof(MotionEngine).Assembly.GetType("PrismQuantDesktop.Services.WorkstationTheme")!
                .GetMethod("Apply", System.Reflection.BindingFlags.Static | System.Reflection.BindingFlags.NonPublic)!
                .Invoke(null, [Application.Current!, dark, WindowBackdropKind.Solid]);
            var w = new FirstRunSetupWindow(null, null, new EmbeddedEngineInfo(false, "", "", "", "只读预览"))
                { ShowActivated = false, ShowInTaskbar = false };
            w.Show();
            Pump(400);
            var guide = (Grid)w.Content!;
            Check(Get<string>(w, "_backdrop") == "acrylic" && w.TransparencyLevelHint[0] == WindowTransparencyLevel.AcrylicBlur,
                "首次引导没有默认使用亚克力");
            Check(!guide.GetVisualDescendants().OfType<TextBlock>().Any(t => t.IsEffectivelyVisible && t.Text == "PrismQuant"),
                "引导左上角仍显示品牌栏");
            var sky = guide.Children[0] as Grid;
            Check(sky is { IsHitTestVisible: false } && Grid.GetRowSpan(sky) == 4 &&
                sky.Children.OfType<Border>().Count(b => b.Background is RadialGradientBrush) >= 3,
                "语言页缺少全窗蓝绿渐变");
            var buttons = w.GetVisualDescendants().OfType<Button>().Where(x => x.Tag as string is "ja-JP" or "fr-FR").ToArray();
            Check(buttons.Length == 2, "语言按钮");
            var panel = (Control)buttons[0].Parent!;
            var size = PixelSize.FromSize(panel.Bounds.Size, 1);
            using var bitmap = new RenderTargetBitmap(size, new Vector(96, 96));
            var colors = new List<string>();
            for (int i = 0; i < 30; i++)
            {
                for (int k = 0; k < 2; k++)
                {
                    var ps = (IPseudoClasses)buttons[k].Classes;
                    if (i < 18 && i / 3 % 2 == k) ps.Add(":pointerover");
                    else ps.Remove(":pointerover");
                }
                Pump(14);
                bitmap.Render(panel);
                if (i is 4 or 10 or 19 or 29) bitmap.Save(Path.Combine(folder, $"{dark}-{i}.png"));
                foreach (var button in buttons)
                {
                    var bg = button.GetVisualDescendants().OfType<Border>().FirstOrDefault(x => x.Name == "PART_Bg")?.Background ??
                        button.GetVisualDescendants().OfType<ContentPresenter>().FirstOrDefault()?.Background;
                    colors.Add(bg?.ToString() ?? "-");
                }
            }
            Console.WriteLine($"深色={dark} 交替悬停背景 {string.Join(",", colors.Distinct())}");
            Check(colors.Distinct().Count() <= 2 && colors[^1] == colors[^2], "快速移入移出产生额外背景或残影");
            void Choose(string id) => Click(w.GetVisualDescendants().OfType<Button>().Single(b => b.Tag as string == id));
            void Next() { Click(Get<Button>(w, "_btnNext")); Pump(340); }
            void Capture(string name)
            {
                using var pic = new RenderTargetBitmap(PixelSize.FromSize(w.Bounds.Size, 1), new Vector(96,96));
                pic.Render(w);
                pic.Save(Path.Combine(folder, $"{dark}-{name}.png"));
            }
            var light = (RadialGradientBrush)((Border)sky!.Children[0]).Background!;
            var origin = light.Center;
            bool reduced = MotionEngine.ReduceMotion;
            try
            {
                MotionEngine.ReduceMotion = true;
                Call(sky, "Drift", 3d);
                Check(light.Center.Equals(origin), "减少动效时背景发生移动");
                MotionEngine.ReduceMotion = false;
                if (MotionEngine.Enabled)
                {
                    Call(sky, "Drift", 3d);
                    Check(!light.Center.Equals(origin) && light.Center.Equals(light.GradientOrigin), "色块未平滑移动");
                    Capture("drift");
                    Call(sky, "Drift", 0d);
                }
            }
            finally { MotionEngine.ReduceMotion = reduced; }
            Choose("zh-TW");
            Pump(120);
            Capture("selected");
            var choice = w.GetVisualDescendants().OfType<Button>().Single(b => b.Tag as string == "zh-TW");
            Check(choice.FocusAdorner == null && !choice.Classes.Contains(":focus-visible"), "点击选项不应产生系统焦点框");
            var keyboard = w.GetVisualDescendants().OfType<Button>().Single(b => b.Tag as string == "ja-JP");
            keyboard.Focus(Avalonia.Input.NavigationMethod.Tab);
            Pump(120);
            Capture("keyboard");
            Check(keyboard.Classes.Contains(":focus-visible"), "键盘焦点不可见");
            Choose("ja-JP");
            Next();
            w.Width = w.MinWidth;
            w.Height = w.MinHeight;
            Pump(150);
            Capture("ja");
            var viewport = Get<Border>(w, "_stepHost").GetVisualAncestors().OfType<ScrollViewer>().First();
            Check(viewport.Extent.Height <= viewport.Viewport.Height + 1, "最小窗口应完整显示字体和材质选项");
            w.Width = 960;
            w.Height = 600;
            Check(w.GetVisualDescendants().OfType<TextBlock>().Any(t => t.Text == "外観"), "预览日语下一页");
            Choose(dark ? "light" : "dark");
            string original = FontManagerService.CurrentFontPreset;
            Choose("mica");
            Choose("noto_sc");
            Pump(140);
            Capture("appearance");
            Check(w.TransparencyLevelHint[0] == WindowTransparencyLevel.Mica &&
                w.FontFamily.Name.Contains("Noto Sans SC") && FontManagerService.CurrentFontPreset == original,
                "预览应仅切换窗口自身的字体和材质");
            Choose("acrylic");
            Check(w.TransparencyLevelHint[0] == WindowTransparencyLevel.AcrylicBlur, "亚克力材质未切换");
            Choose("solid");
            Check(w.TransparencyLevelHint[0] == WindowTransparencyLevel.None, "纯色背景未恢复");
            Next();
            Capture("mode");
            Check(w.ActualThemeVariant != Application.Current!.ActualThemeVariant && LocaleService.IsDefaultChinese, "预览主题独立生效");
            Choose("engineer");
            Next();
            Choose("custom");
            Next();
            Choose("tradfi-broker");
            Pump(100);
            Capture("brokers-ja");
            Check(w.GetVisualDescendants().OfType<TextBlock>().Any(t => t.Text == "Charles Schwab") &&
                !w.GetVisualDescendants().OfType<TextBlock>().Any(t => t.Text == "嘉信理财"), "预览应按引导页所选语言显示券商品牌");
            Choose("crypto-exchange");
            w.GetVisualDescendants().OfType<ToggleSwitch>().Single().IsChecked = true;
            Next();
            Next();
            Capture("review");
            Check(Get<string>(w,"_strategy") == "custom" && Get<string>(w,"_market") == "crypto-exchange" &&
                Get<bool>(w,"_connect") && Get<string>(w,"_defaultWorkspace") == "engine", "选择未保留到确认页");
            Check(ReferenceEquals(guide.Children[0], sky), "切换主题后声明页丢失共用背景");
            int layers = guide.Children.Count;
            Next();
            Pump(2400);
            Capture("welcome");
            Pump(3650);
            Capture("hello");
            var ink = Get<Border>(w,"_stepHost").Child!;
            Check(Get<double>(ink,"_progress") == 1 && Get<double>(ink,"_width") == 500, "日语第二句未写完");
            if (dark)
            {
                foreach (var language in LocaleService.SupportedLanguages)
                {
                    Call(w,"RenderStep",0);
                    Choose(language.Code);
                    Click(Get<Button>(w,"_btnSkip"));
                    Pump(320);
                    ink = Get<Border>(w,"_stepHost").Child!;
                    var words = Get<(string,string)>(ink,"_words");
                    if (language.Code == "zh-CN") Check(Get<Button>(w,"_btnNext").Content?.ToString() == "开始使用", "预览末页应显示开始使用");
                    if (language.Code == "zh-TW") Check(words == ("歡迎使用", "哈囉"), "繁体问候不匹配参考图");
                    if (language.Code == "zh-CN") Check(words == ("欢迎使用", "你好"), "简体问候不匹配参考图");
                    foreach (var word in new[] {words.Item1,words.Item2})
                    {
                        Call(ink,"Trace",word);
                        Set(ink,"_progress",1d);
                        if (language.Code is "ja-JP" or "ko-KR")
                        {
                            double start = 0;
                            var points = Get<List<(Point P, double Length, bool Lift)>>(ink, "_points");
                            Check(points.Any(p =>
                            {
                                if (p.Lift) start = p.P.X;
                                return p.P.X - start > 110;
                            }), word + " 缺少跨字连笔");
                        }
                        Capture(language.Code + word);
                        using var sample = new RenderTargetBitmap(PixelSize.FromSize(ink.Bounds.Size,1),new Vector(96,96));
                        sample.Render(ink);
                        sample.Save(Path.Combine(folder, $"{language.Code}-{word}.png"));
                    }
                }
            }
            Check(guide.Children.Count == layers && ReferenceEquals(guide.Children[0], sky), "反复进入欢迎页不应累积背景");
            Click(Get<Button>(w, "_btnPrev"));
            Pump(300);
            Check(guide.Children.Count == layers && ReferenceEquals(guide.Children[0], sky) && Get<int>(w, "_step") == 6, "返回声明页应保留同一背景");
            var combo = new ComboBox { ItemsSource = new[] { "市场", "新闻" }, SelectedIndex = 0 };
            w.Content = combo;
            Pump();
            for (int repeat = 0; repeat < 3; repeat++)
            {
                combo.IsDropDownOpen = true;
                for (int i = 0; i < 12; i++)
                {
                    Pump(15);
                    var pop = combo.ContainerFromIndex(0) is Control item ? TopLevel.GetTopLevel(item) : null;
                    Check(pop != null && pop != w && pop.GetVisualDescendants().OfType<Border>()
                        .Any(x => x.Name == "PopupBorder" && x.Opacity == 1), "下拉菜单在打开时闪烁");
                }
                combo.IsDropDownOpen = false;
                Pump();
            }
            var dialog = new Border();
            w.Content = dialog;
            Pump();
            MotionEngine.PlayDialogIn(dialog);
            Check(dialog.Opacity == 1, "已显示的弹窗突然变透明");
            for (int i = 0; i < 12; i++) { Pump(15); Check(dialog.Opacity == 1, "弹窗底色闪烁"); }
            w.Close();
        }
        return Result();
    }
}
