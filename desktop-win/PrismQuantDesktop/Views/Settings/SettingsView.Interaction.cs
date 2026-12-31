using Avalonia;
using Avalonia.Automation;
using Avalonia.Controls;
using Avalonia.Media;
using PrismQuantDesktop.Services;
using static PrismQuantDesktop.Services.LocaleService;

namespace PrismQuantDesktop.Views;

public sealed partial class SettingsView
{
    private void BuildLocalPages(ComboBox size, ToggleSwitch contrast, ToggleSwitch motion)
    {
        var window = _host.OwnerWindow as MainWindow;
        var options = window?.Options ?? new MainWindow.LocalOptions();
        options.Shortcuts ??= new();
        StackPanel Page(string key, string title)
        {
            var panel = new StackPanel { Spacing = UiScale.Inset, MaxWidth = UiScale.Wide };
            AutomationProperties.SetName(panel, title);
            _panes[key] = panel;
            return panel;
        }
        ToggleSwitch Switch(StackPanel page, string icon, string title, string detail, bool value, Action<bool> set)
        {
            var button = UiFactory.MakeToggle("", "", value);
            AutomationProperties.SetName(button, title);
            button.IsCheckedChanged += (_, _) => set(button.IsChecked == true);
            page.Children.Add(UiFactory.SettingsCard(icon, title, detail, button));
            return button;
        }

        void Choice(StackPanel page, string icon, string label, (string, string)[] choices, string current, Action<string> change)
        {
            var box = UiFactory.MakeCombo(choices, UiScale.SearchWidth);
            UiFactory.SelectComboTag(box, current);
            AutomationProperties.SetName(box, label);
            box.SelectionChanged += (_, _) =>
            {
                if (box.SelectedIndex < 0) return;
                change(UiFactory.GetComboTag(box));
                options.Save();
            };
            page.Children.Add(UiFactory.SettingsCard(icon, label, "", box));
        }

        var news = Page("news", T("新闻与翻译", "News & translation"));
        Choice(news, "IconJournal", T("新闻源", "News source"),
            [("Google News", "google"), ("Yahoo Finance", "yahoo")], options.NewsSource, x => options.NewsSource = x);
        Choice(news, "IconGlobe", T("标题翻译", "Headline translation"),
            [("Google → Microsoft", "auto"), ("Google", "google"), ("Microsoft", "microsoft"), (T("只看原文", "Original only"), "off")],
            options.Translation, x => options.Translation = x);
        Choice(news, "IconFont", T("译文语言", "Translate into"),
            [(T("跟随界面（英文界面译为简中）", "Interface (English → Chinese)"), "ui"),
                .. LocaleService.SupportedLanguages.Select(l => (l.NativeLabel, l.Code))],
            options.NewsLanguage, x => options.NewsLanguage = x);
        news.Children.Add(AboutGroup(AboutRow(T("微软翻译 · 获取免费额度", "Microsoft Translator · free tier"),
            () => OpenInBrowser(new Uri("https://azure.microsoft.com/products/ai-services/ai-translator/")), "IconExternal")));
        news.Children.Add(new TextBlock { Classes = { "muted" }, TextWrapping = TextWrapping.Wrap,
            Text = T("点击翻译时仅发送公开标题。微软翻译读取本机环境变量 AZURE_TRANSLATOR_KEY，区域资源另设 AZURE_TRANSLATOR_REGION。",
                     "Only public headlines are sent on request. Set AZURE_TRANSLATOR_KEY and, for regional resources, AZURE_TRANSLATOR_REGION.") });

        var research = Page("research-os", T("研究台", "Research desk") + " · Lumen OS 2.0");
        Choice(research, "IconMarket", T("默认资产池", "Default universe"),
            [(T("美股宽基池", "Broad US equities"), "tradfi_50"), (T("美股核心池", "Core US equities"), "tradfi"), (T("加密资产池", "Crypto"), "crypto")],
            options.ResearchMarket, x => options.ResearchMarket = x);
        Choice(research, "IconTimer", T("默认周期", "Default interval"),
            [("1d", "1d"), ("1h", "1h"), ("15m", "15m")], options.ResearchInterval, x => options.ResearchInterval = x);
        Choice(research, "IconCandles", T("默认样本根数", "Default bars"),
            [("3000", "3000"), ("1500", "1500"), ("5000", "5000"), ("500", "500")],
            options.ResearchLimit, x => options.ResearchLimit = x);
        Choice(research, "IconResearch", T("截面轮动因子", "Ranking factor"), ResearchView.CrossFactors,
            options.CrossFactor, x => options.CrossFactor = x);
        Choice(research, "IconTimer", T("因子前瞻期", "Forward horizon"), ResearchView.Horizons,
            options.Horizon, x => options.Horizon = x);
        Choice(research, "IconSector", T("组合调仓算法", "Rebalancing"), ResearchView.Rebalances,
            options.Rebalance, x => options.Rebalance = x);
        Choice(research, "IconCandles", T("趋势响应", "Trend response"), ResearchView.Trends,
            options.Trend, x => options.Trend = x);
        Choice(research, "IconTimer", T("调仓间隔", "Rebalance interval"), ResearchView.BarSteps,
            options.RebalanceBars, x => options.RebalanceBars = x);
        research.Children.Add(new TextBlock { Text = T("下次进入研究台时应用，仅影响研究和回测。", "Changes apply when you next enter the research desk."), Classes = { "muted" } });

        var keyboard = Page("keyboard", T("键盘快捷键", "Keyboard shortcuts"));
        var bindings = new List<ComboBox>();
        var conflict = new TextBlock { Classes = { "muted" }, TextWrapping = TextWrapping.Wrap };
        foreach (var (id, name, key, icon) in new[] {
            ("search", T("搜索代码与页面", "Search"), "Ctrl+K", "IconSearch"),
            ("refresh", T("刷新当前页", "Refresh"), "Ctrl+R", "IconRefresh"),
            ("settings", T("系统设置", "Settings"), "Ctrl+,", "IconSettings"),
            ("mission", T("跨市场看板", "Market dashboard"), "Ctrl+0", "IconGlobe"),
            ("assistant", "Copilot", "Ctrl+J", "IconAssistant") })
        {
            var box = UiFactory.MakeCombo(MainWindow.ExtraKeys.Select(k => (k == "" ? T("未设置", "None") : k, k)), UiScale.Navigation);
            bindings.Add(box);
            AutomationProperties.SetName(box, name);
            UiFactory.SelectComboTag(box, options.Shortcuts.GetValueOrDefault(id, ""));
            box.SelectionChanged += (_, _) =>
            {
                string next = UiFactory.GetComboTag(box, "");
                if (next == options.Shortcuts.GetValueOrDefault(id, "")) return;
                if (next != "" && options.Shortcuts.ContainsValue(next))
                {
                    box.SelectedIndex = Array.IndexOf(MainWindow.ExtraKeys, options.Shortcuts.GetValueOrDefault(id, ""));
                    conflict.Text = T("此按键已被占用，请换一个。", "This key is already assigned.");
                    return;
                }
                conflict.Text = "";
                if (next == "") options.Shortcuts.Remove(id);
                else options.Shortcuts[id] = next;
                options.Save();
            };
            keyboard.Children.Add(UiFactory.SettingsCard(icon, name, T("固定快捷键 ", "Built-in shortcut ") + key, box));
        }
        keyboard.Children.Add(conflict);
        keyboard.Children.Add(AboutGroup(AboutRow(T("清除附加快捷键", "Clear additional shortcuts"), () =>
        {
            foreach (var box in bindings) box.SelectedIndex = 0;
            conflict.Text = "";
        }, "IconRefresh")));

        var energy = Page("energy", T("节能", "Energy saver"));
        ToggleSwitch? battery = null;
        var saver = Switch(energy, "IconLeaf", T("后台节能", "Background energy saver"),
            T("切到后台或最小化时降低界面刷新频率。行情连接、风控与通知继续运行。",
              "Slow background display updates without interrupting feeds, risk checks or alerts."), options.SavePower,
            on => { options.SavePower = on; options.Save(); window?.ApplyPowerMode(); if (battery != null) battery.IsEnabled = on; });
        battery = Switch(energy, "IconTimer", T("电池供电时也启用", "Also use on battery"),
            T("使用电池时，前台概览也按 15 秒间隔刷新。", "Refresh the overview every 15 seconds on battery."),
            options.Battery, on => { options.Battery = on; options.Save(); window?.ApplyPowerMode(); });
        battery.IsEnabled = saver.IsChecked == true;

        static Border Note(string text) => new() { Classes = { "settings-group" }, Padding = UiScale.PanelPadding,
            Child = new TextBlock { Text = text, TextWrapping = TextWrapping.Wrap, Classes = { "muted" } } };

        var reading = Page("accessibility", T("无障碍", "Accessibility"));
        reading.Children.Add(Note(T("我们致力于让残障用户能够平等、独立地使用 PrismQuant。你可以按需调整显示大小、对比度和键盘焦点提示。",
            "We’re committed to making PrismQuant accessible so people with disabilities can use it independently. You can adjust display scale, contrast and keyboard focus indicators.")));
        var scale = new Slider { Minimum = 0, Maximum = 3, TickFrequency = 1, IsSnapToTickEnabled = true,
            SmallChange = 1, LargeChange = 1, Value = size.SelectedIndex };
        int[] levels = [100, 110, 120, 125];
        var caption = new TextBlock { FontSize = UiScale.Label };
        void ShowScale()
        {
            if (size.SelectedIndex < 0) return;
            scale.Value = size.SelectedIndex;
            caption.Text = T("显示缩放", "Display scale") + "   " + levels[size.SelectedIndex] + "%";
            AutomationProperties.SetName(scale, caption.Text);
        }
        ShowScale();
        size.SelectionChanged += (_, _) => ShowScale();
        scale.ValueChanged += (_, _) => size.SelectedIndex = (int)Math.Round(scale.Value);
        reading.Children.Add(new Border { Classes = { "settings-group" }, Padding = UiScale.PanelPadding,
            Child = new StackPanel { Spacing = UiScale.Gap, Children = { caption, scale } } });
        var high = Switch(reading, "IconTheme", T("高对比度", "High contrast"),
            T("加深背景，增强文字对比", "Increase contrast and use opaque backgrounds"),
            contrast.IsChecked == true, on => contrast.IsChecked = on);
        contrast.IsCheckedChanged += (_, _) => high.IsChecked = contrast.IsChecked;
        var reduced = Switch(reading, "IconAccess", T("减少动效", "Reduce motion"),
            T("跳过界面切换和图标动画", "Skip page transitions and icon animations"),
            motion.IsChecked != true, on => motion.IsChecked = !on);
        motion.IsCheckedChanged += (_, _) => reduced.IsChecked = motion.IsChecked != true;
        Switch(reading, "IconAccess", T("突出键盘焦点", "Highlight keyboard focus"),
            T("用强调色标出当前按钮和输入框。", "Emphasize focused buttons and fields."),
            options.StrongFocus, on => { options.StrongFocus = on; options.Save(); window?.ApplyReadingOptions(); });
        Switch(reading, "IconMarket", T("加宽滚动滑块", "Wider scroll thumbs"),
            T("竖向滑块保持展开宽度，便于定位和拖动。", "Keep vertical thumbs wide for easier dragging."),
            options.WideThumb, on => { options.WideThumb = on; options.Save(); window?.ApplyReadingOptions(); });
        reading.Children.Add(AboutGroup(
            AboutRow(T("Windows 辅助功能", "Windows accessibility"), () =>
            {
                try { System.Diagnostics.Process.Start(new System.Diagnostics.ProcessStartInfo("ms-settings:easeofaccess-display") { UseShellExecute = true }); }
                catch (System.ComponentModel.Win32Exception) { _host.Notify(T("无法打开系统设置", "Cannot open system settings"), true); }
            }, "IconSettings", external: true),
            AboutLink(T("NVDA 屏幕阅读器", "NVDA screen reader"), "https://www.nvaccess.org/download/", "IconAccess")));

        var labs = Page("labs", T("实验室", "Labs"));
        labs.Children.Add(Note(T("我们这里是正在测试的前沿性实验功能，请谨慎使用。",
            "These experimental features are still being tested. Please use them with caution.")));
        labs.Children.Add(AboutGroup(
            AboutRow(T("引擎 · 影子竞技场", "Engine · Shadow arena"), () => window?.OpenExperiment("engine"), "IconEngine",
                T("查看候选策略的影子测算，不切换执行策略。", "Inspect shadow candidates without changing execution.")),
            AboutRow(T("研究 · 压力模拟", "Research · Stress testing"), () => window?.OpenExperiment("research", "montecarlo"), "IconLeverage",
                T("用历史波动和极端冲击检验回撤。", "Explore drawdowns under historical and extreme shocks.")),
            AboutRow(T("系统 · 复现记录", "System · Reproducibility"), () => window?.OpenExperiment("journal"), "IconJournal"),
            AboutRow(T("桌面 · 历史回放", "Desktop · Market replay"), () => window?.OpenExperiment("research", "timemachine"), "IconTimer")));
        Switch(labs, "IconEngine", T("影子策略横向对比", "Compare shadow strategies"),
            T("在引擎影子页并排查看步数、前向收益和最大回撤。", "Compare sample counts, forward returns and drawdowns in the shadow arena."),
            options.ShadowComparison, on => { options.ShadowComparison = on; options.Save(); });
        Switch(labs, "IconJournal", T("系统日志优先显示告警", "Prioritize alerts in logs"),
            T("将错误与警告排在普通事件前，保留组内时间顺序。", "Show errors and warnings first in chronological groups."),
            options.AlertsFirst, on => { options.AlertsFirst = on; options.Save(); });
        Switch(labs, "IconCandles", T("美股秒线常驻分钟参考", "Keep minute context for US second charts"),
            T("有分钟数据时，满 12 根秒线后仍保留独立参考图。", "Keep the separate minute chart after 12 bars when available."),
            options.MinuteContext, on => { options.MinuteContext = on; options.Save(); });
        Switch(labs, "IconTimer", T("世界时钟", "UTC clock"),
            T("底栏显示 UTC 时间，图表时区保持不变。", "Show UTC in the status bar without changing chart times."),
            options.UtcClock, on => { options.UtcClock = on; options.Save(); window?.ApplyPowerMode(); });
        Switch(labs, "IconSpark", T("分类图标动效", "Category icon motion"),
            T("仅点击设置分类时播放，遵循减少动效设置。", "Animate category icons on click. Respects reduced motion."),
            options.CategoryMotion, on => { options.CategoryMotion = on; options.Save(); });
        BuildAppLinks(Page("apps", T("第三方 App", "Connected apps")));
    }
}
