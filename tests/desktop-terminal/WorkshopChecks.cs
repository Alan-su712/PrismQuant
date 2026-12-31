using System.IO.Compression;
using System.Text;
using System.Text.Json;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Input;
using Avalonia.VisualTree;
using PrismQuantDesktop;
using PrismQuantDesktop.Dialogs;
using PrismQuantDesktop.Services;
using PrismQuantDesktop.Views;

internal static partial class TerminalCheck
{
    private static int CheckWorkshopOnly(MainWindow shell, ContentControl host, Action<Window, string> save)
    {
        shell.NavigateTo("settings");
        Pump(250);
        foreach (bool dark in new[] { true, false })
        {
            shell.Width = dark ? 1160 : 1600;
            shell.Height = dark ? 720 : 920;
            shell.ApplyTheme(dark, persist: false);
            shell.ApplyBackdrop("mica", persist: false);
            MotionEngine.ReduceMotion = dark;
            CheckWorkshop(shell, (SettingsView)host.Content!, dark ? "dark-" : "light-", save);
        }
        return Result();
    }

    private static void CheckWorkshop(MainWindow shell, SettingsView settings, string prefix, Action<Window, string> save)
    {
        var host = Get<WorkstationHost>(settings, "_host");
        var pane = Get<StackPanel>(settings, "_workshop");
        var notice = Get<TextBlock>(settings, "_modNotice");
        IEnumerable<TextBlock> Labels() => pane.GetVisualDescendants().OfType<TextBlock>().Where(t => t.IsEffectivelyVisible);
        bool Has(string text) => Labels().Any(t => t.Text?.Contains(text) == true);
        Button Find(string text) => pane.GetVisualDescendants().OfType<Button>().Single(b => b.IsEffectivelyVisible &&
            (Equals(b.Content, text) || b.GetVisualDescendants().OfType<TextBlock>().Any(t => t.Text == text)));
        void Press(string text) { Click(Find(text)); Pump(100); }
        void Snap(string name)
        {
            save(shell, prefix + "workshop-" + name);
            Check(Labels().Where(t => !string.IsNullOrWhiteSpace(t.Text)).All(HasAllText), name + " 工坊文本截断");
        }
        void Confirm(bool ok, string? screen = null)
        {
            var dialog = shell.OwnedWindows.OfType<PrismDialog>().Single();
            if (screen != null)
            {
                Pump(300);
                save(dialog, prefix + "workshop-" + screen);
            }
            if (ok) Call(dialog, "TryConfirm");
            else dialog.Close(false);
            Pump(160);
        }
        Task Install(string json) => (Task)Call(settings, "InstallModAsync", new MemoryStream(Encoding.UTF8.GetBytes(json)))!;
        settings.SelectSection("workshop");
        Pump(460);
        Check(Find("从本机安装").Focus(NavigationMethod.Tab), "工坊安装入口无法键盘聚焦");
        Snap("empty");
        var category = Get<Dictionary<string, Button>>(settings, "_catBtns")["workshop"];
        Check(category.GetVisualDescendants().OfType<TextBlock>().Any(t => t.Text == "创意工坊"),
            "中文导航未显示创意工坊");
        var install = Find("从本机安装");
        var group = install.GetVisualAncestors().OfType<Border>().First(b => b.Classes.Contains("settings-group"));
        Check(install.TranslatePoint(default, group) is { X: <= 1, Y: <= 1 } &&
            Math.Abs(install.Bounds.Width - group.Bounds.Width) <= 2 && Math.Abs(install.Bounds.Height - group.Bounds.Height) <= 2,
            "工坊安装行未铺满分组");
        var viewport = Get<ScrollViewer>(settings, "_rightScroll");
        Check(pane.Bounds.Height <= viewport.Viewport.Height && pane.Opacity == 1, "工坊空态超出首屏或动画未归位");
        Press("导出开发包");
        using var zip = ZipFile.OpenRead(Directory.GetFiles(DesktopPaths.ExportsDir, "*.zip").Order().Last());
        Check(zip.Entries.Count == 2 && zip.GetEntry("API.md")?.Length > 100, "开发包缺少规范");
        using var sample = new StreamReader(zip.GetEntry("trend.pqmod.json")!.Open());
        string json = sample.ReadToEnd();
        foreach (var invalid in new[] { json.Replace("market:read", "network"), json.Replace("market:read", "market:write"),
            json.Replace("market:read", "secrets:read"), json.Replace("example.trend", "../test"),
            json.Replace("\"api\": 1", "\"api\": 2"), json.Replace("\"api\": 1", "\"api\": 2, \"api\": 1"),
            json.Replace("\"api\": 1", "\"api\": 1, \"entry\":\"mod.py\""),
            json.Replace("\"window\": 3", "\"window\": 0"), json.Replace("\"mean\"", "\"exec\""),
            json.Replace("\"metrics\": [", "\"metrics\": [null,"), json + new string(' ', 16384) })
        {
            Finish(Install(invalid));
            Check(notice.IsVisible && notice.Text?.Contains("校验") == true && !Has("example.trend"), "越权或错误清单未被拒绝");
        }
        Snap("invalid");
        Press("安装示例模组");
        Confirm(false, "confirm");
        Check(!Has("example.trend"), "取消后仍安装模组");
        var task = Install(json);
        Pump(130);
        Confirm(true);
        Finish(task);
        Check(Has("已停用") && !Has("使用"), "新模组未默认停用");
        var duplicate = Install(json);
        Pump(100);
        Confirm(true);
        Finish(duplicate);
        Check(Has("同一标识") && Has("已停用"), "同名模组被静默覆盖");
        Press("启用");
        settings.SelectSection("general");
        settings.SelectSection("workshop");
        Pump(460);
        Check(Has("已启用"), "重开工坊未读回启用状态");
        Press("使用");
        Pump(250);
        var input = pane.GetVisualDescendants().OfType<TextBox>().Single();
        Check(input.IsFocused, "键盘未进入标的输入");
        Press("示例试算");
        Check(Has("105.66666667") && Has("+4.00%") && Has("-3.70%"), "示例计算不符合接口规范");
        Snap("sample");
        Check(input.TranslatePoint(default, viewport) is { Y: > 0 } point && point.Y + input.Bounds.Height <= viewport.Viewport.Height,
            "模组计算入口超出首屏");

        var channel = Call(host, "Channel", "tradfi")!;
        var key = (string)channel.GetType().GetMethod("CandleKey")!.Invoke(channel, ["TEST", "1d"])!;
        string venue = (string)channel.GetType().GetProperty("Venue")!.GetValue(channel)!;
        void Seed(string source) => DesktopCacheService.Set(key, JsonSerializer.SerializeToElement(new
        {
            market = "tradfi", symbol = "TEST", interval = "1d", venue, product_type = "equity", feed_source = source,
            candles = new[] { new { t = 1700000000L, c = 1 }, new { t = 1700086400L, c = 2 }, new { t = 1700172800L, c = 6 },
                new { t = DateTimeOffset.UtcNow.ToUnixTimeSeconds() - 100, c = 500 } }
        }));
        input.Text = "test";
        Pump(80);
        Seed("binance_spot_klines");
        Press("读取缓存");
        Check(Has("未找到匹配") && !Has("105.66666667"), "来源错配仍显示旧计算");
        Seed(venue + "_broker_live");
        Press("读取缓存");
        Check(Has("TEST") && Has("根均价   3") && Has("样本不足"), "缓存行情未正确排除未完成柱或缺样本");
        var visible = Labels().ToArray();
        var sizes = visible.Select(l => l.FontSize).ToArray();
        foreach (var label in visible) label.FontSize *= 1.25;
        Pump(90);
        viewport.ScrollToEnd();
        Pump(120);
        Snap("cache-zoom");
        var export = Find("导出开发包");
        Check(export.TranslatePoint(default, viewport) is { } pt && pt.Y + export.Bounds.Height <= viewport.Viewport.Height + 1,
            "放大后导出入口不可达");
        for (int i = 0; i < visible.Length; i++) visible[i].FontSize = sizes[i];

        host.TogglePrivacyMask();
        Pump(100);
        Check(!Has("TEST") && !Has("example.trend") && Has("隐匿"), "隐匿后未清除工坊数据");
        host.TogglePrivacyMask();
        Pump(120);
        Press("停用");
        Check(!Has("使用") && Has("已停用"), "停用后仍可使用模组");
        Press("卸载");
        Confirm(false, "remove");
        Check(Has("example.trend"), "卸载取消后模组丢失");
        Press("卸载");
        Confirm(true);
        Check(!Has("example.trend") && Has("安装示例模组"), "确认后未卸载模组");
        string path = Path.Combine(DesktopPaths.ExportsDir, "range.pqmod.json");
        File.WriteAllText(path, json.Replace("example.trend", "studio.range").Replace("趋势观察", "区间观察")
            .Replace("PrismQuant", "示例作者").Replace("比较短期均价、区间涨跌和距最高收盘价的幅度。", "观察近期最高和最低收盘价。")
            .Replace("\"mean\"", "\"high\"").Replace("\"change\"", "\"low\""), Encoding.UTF8);
        var local = (Task)Call(settings, "InstallFileAsync", path)!;
        Pump(200);
        Confirm(true);
        Finish(local);
        Check(Has("studio.range") && Has("已停用"), "从本地导入第三方清单失败");
        Press("启用");
        Press("使用");
        Pump(250);
        Press("示例试算");
        Check(Has("最高收盘   108") && Has("最低收盘   100"), "自定义指标组合未生效");
        Snap("custom");
        Press("卸载");
        Confirm(true);
        Check(File.Exists(path) && !Has("studio.range"), "卸载误删了原文件或残留已安装副本");
        Console.WriteLine($"工坊 {shell.ClientSize}，缩放 {shell.RenderScaling}，动效启用 {MotionEngine.Enabled}");
    }
}
