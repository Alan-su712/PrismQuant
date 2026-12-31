using System.Security.Cryptography;
using System.Text.Json;
using Avalonia;
using Avalonia.Controls;
using Avalonia.VisualTree;
using PrismQuantDesktop;
using PrismQuantDesktop.Services;
using PrismQuantDesktop.Views;

internal static partial class TerminalCheck
{
    // 只写本次进程创建的独立测试目录，不读真实研究、账户或网络。
    private static void CheckResearchLab(MainWindow shell, Offline offline, Action<Window, string> save)
    {
        var root = new DirectoryInfo(DesktopPaths.DataRoot);
        var folder = Path.Combine(root.FullName, "research-lab");
        bool isolated = root.Parent?.FullName == Path.Combine(AppContext.BaseDirectory, "test-data") &&
            Guid.TryParseExact(root.Name, "N", out _) && root.LinkTarget == null && !Path.Exists(folder);
        Check(isolated, "本机实验室夹具不独立");
        if (!isolated) return;
        LocaleService.SetLanguage("zh-CN", false);
        Call(shell, "RefreshStatusLanguage");
        shell.NavigateTo("research");
        Pump(400);
        var host = Get<WorkstationHost>(shell, "_host");
        var desk = (ResearchView)Get<ContentControl>(shell, "_viewHost").Content!;
        var lab = Get<Control>(desk, "_lab");
        var study = Get<ComboBox>(lab, "_study");
        var scene = Get<ComboBox>(lab, "_case");
        var left = Get<ComboBox>(lab, "_left");
        var right = Get<ComboBox>(lab, "_right");
        var reload = Get<Button>(lab, "_reload");
        var view = Get<Button>(lab, "_view");
        var metric = Get<ComboBox>(lab, "_metric");
        var rows = Get<StackPanel>(lab, "_rows");
        var scroll = Get<ScrollViewer>(lab, "_values");
        bool Text(string value) => lab.GetVisualDescendants().OfType<TextBlock>()
            .Any(x => x.IsEffectivelyVisible && (x.Text?.Contains(value) ?? false));
        void Ready()
        {
            for (int i = 0; i < 120 && !reload.IsEnabled; i++) Pump(15);
            Pump(160);
            Check(reload.IsEnabled && lab.IsEffectivelyVisible, "实验室未就绪");
        }
        void Snap(string id, bool zoom = false)
        {
            shell.UpdateLayout();
            var labels = lab.GetVisualDescendants().OfType<TextBlock>()
                .Where(t => t.IsEffectivelyVisible && !string.IsNullOrEmpty(t.Text)).ToArray();
            var sizes = labels.Select(t => t.FontSize).ToArray();
            if (zoom) foreach (var text in labels) text.FontSize *= 1.25;
            shell.UpdateLayout();
            save(shell, id);
            Check(labels.All(HasAllText), id + " 文字截断");
            if (zoom) for (int i = 0; i < labels.Length; i++) labels[i].FontSize = sizes[i];
            shell.UpdateLayout();
        }
        MotionEngine.ReduceMotion = true;
        shell.Width = 1160;
        shell.Height = 720;
        desk.OpenSubTab("lab");
        Ready();
        Check(Text("还没有") && rows.Children.Count == 0, "缺资料显示为正常结果");
        Snap("lab-empty");
        Directory.CreateDirectory(folder);
        string[] groups = ["us", "crypto", "prediction"];
        string Write(string group)
        {
            object Sample(string title, string name)
            {
                var entries = new List<object>
                {
                    new { label = "扣费后净变化", unit = "美元", digits = 2, values = new decimal?[] { 380, -20, 0, null }, sum = new[] { 2, -3 } },
                    new { label = "扣费前变化", unit = "美元", digits = 2, values = new decimal?[] { 400, 0, 10, null } },
                    new { label = "累计费用", unit = "美元", digits = 2, values = new[] { 20, 20, 10, 0 } },
                    new { label = "最深跌幅", unit = "%", digits = 2, values = new decimal?[] { 14.1m, 8.5m, 0, null } }
                };
                for (int i = 0; i < 10; i++)
                    entries.Add(new { label = (2015 + i) + " 年净变化", unit = "美元", digits = 2, values = new decimal?[] { 38, -2, 0, null } });
                object[] Scenario(string caption, bool stress) => [new
                {
                    name = caption, period = "2015 年初至 2024 年底",
                    note = "每组从相同的本金开始。只改这一项条件，其他规则保持相同。未知的数字不参与比较。",
                    columns = new[] { "原月度计划", "盈利就卖", "净额为零", "证据不足" },
                    rows = stress ? entries.Select((row, i) => i switch
                    {
                        0 => (object)new { label = "扣费后净变化", unit = "美元", digits = 2, values = new decimal?[] { 360, -40, -10, null }, sum = new[] { 2, -3 } },
                        2 => new { label = "累计费用", unit = "美元", digits = 2, values = new[] { 40, 40, 20, 0 } },
                        >= 4 => new { label = (2011 + i) + " 年净变化", unit = "美元", digits = 2, values = new decimal?[] { 36, -4, -1, null } },
                        _ => row
                    }).ToList() : entries
                }];
                return new
                {
                    name = title, status = group == "prediction" ? "observing" : "rejected",
                    finding = name + "。在给定的费用下，第二种做法少留下四百美元，最深跌幅也较小。",
                    limit = "这些是界面检查用的人工数字。不能用来评估真实收益。", source = "两套独立样例。按明细重新计算净额。",
                    cases = Scenario("每万元收 5 美元", false).Concat(Scenario("每万元收 10 美元", true)).ToArray()
                };
            }
            var data = new
            {
                version = 1, group, as_of_utc = "2024-12-31T22:15:34Z",
                studies = new[] { Sample("买美债和盈利卖出", "历史对照"), Sample("长期持有的另一组比较", "持有样例") }
            };
            var raw = JsonSerializer.SerializeToUtf8Bytes(data);
            File.WriteAllBytes(Path.Combine(folder, group + ".json"), raw);
            return Convert.ToHexString(SHA256.HashData(raw));
        }
        string manifest = Path.Combine(folder, "manifest.json");
        File.WriteAllBytes(manifest, JsonSerializer.SerializeToUtf8Bytes(new
            { version = 1, us = Write(groups[0]), crypto = Write(groups[1]), prediction = Write(groups[2]) }));
        int sent = offline.Orders.Count, writes = offline.OtherWrites, before = offline.ResearchWrites.Count;
        foreach (bool dark in new[] { true, false })
        {
            shell.Width = dark ? 1160 : 1600;
            shell.Height = dark ? 720 : 920;
            shell.ApplyTheme(dark, persist: false);
            MotionEngine.ReduceMotion = dark;
            string prefix = dark ? "dark-" : "light-";
            Click(reload);
            Ready();
            study.SelectedIndex = 0;
            scene.SelectedIndex = 0;
            left.SelectedIndex = 0;
            right.SelectedIndex = 1;
            Pump(210);
            for (int i = 0; i < 80 && (shell.ClientSize.Width < UiScale.Wide) != dark; i++) Pump(25);
            Check((shell.ClientSize.Width < UiScale.Wide) == dark, "窗口未到达指定宽度");
            Console.WriteLine($"实验室 {shell.ClientSize}，缩放 {shell.RenderScaling}，减少动效 {dark}");
            Check(rows.Children.Count == 14 && Text("-400.00") && Text("-5.60"), "差额方向或金额错误");
            Check(Text("2025-01-01 06:15") && Text("-5.60 个百分点"), "北京时间或百分点未明确");
            Check(study.Focus() && study.IsKeyboardFocusWithin, "键盘无法选择研究");
            Snap(prefix + "lab");
            if (dark) Snap(prefix + "lab-large", true);
            Click(view);
            Pump();
            Check(metric.IsEffectivelyVisible && !left.IsEffectivelyVisible && rows.Children.Count == 4 &&
                Text("380.00") && Text("-20.00") && Text("0.00") && Text("—"), "图中金额或未知处理有误");
            var tracks = rows.Children.Cast<Grid>().Select(x => x.Children.OfType<Grid>().SingleOrDefault()).ToArray();
            var gain = tracks[0]!.Children[1];
            var loss = tracks[1]!.Children[1];
            Check(tracks[2]!.Children.Count == 1 && tracks[3] == null && gain.Bounds.Width > 0 && loss.Bounds.Width > 0 &&
                Math.Abs(gain.Bounds.Width - 19 * loss.Bounds.Width) <= 12 &&
                gain.Bounds.Left > loss.Bounds.Left, "对比图零轴、比例或方向有误");
            Snap(prefix + "lab-bars");
            Check(metric.Focus() && metric.IsKeyboardFocusWithin, "图表指标不能用键盘选择");
            metric.SelectedIndex = 3;
            Pump();
            Check(Text("14.10") && Text("8.50") && !Text("380.00"), "图表切换后旧数字仍在");
            Click(view);
            Pump();
            Check(left.IsEffectivelyVisible && rows.Children.Count == 14 && Text("-400.00"), "切回表格后错位");
            right.SelectedIndex = 0;
            Pump();
            Check(left.SelectedIndex == 1 && Text("+400.00"), "选同一列没有交换方向");
            right.SelectedIndex = 2;
            Pump();
            Check(Text("0.00") && Text("+20.00"), "有效的零丢失");
            right.SelectedIndex = 3;
            Pump();
            Check(Text("—") && !Text("+20.00"), "缺失值被当作零");
            Snap(prefix + "lab-unknown");
            study.SelectedIndex = 1;
            scene.SelectedIndex = 1;
            Pump();
            Check(Text("持有样例") && scene.SelectedIndex == 1 && Text("360.00") && Text("-40.00") && !Text("380.00"), "研究切换错位");
            scroll.ScrollToEnd();
            Pump();
            var last = rows.Children.Last();
            Check(last.TranslatePoint(new Point(0, last.Bounds.Height), scroll)?.Y <= scroll.Bounds.Height + 1, "末行不能滚到");
            if (dark) Snap(prefix + "lab-last");
            Click(view);
            Pump();
            host.TogglePrivacyMask();
            Pump();
            Check(metric.ItemCount == 0 && study.ItemCount == 0 && scene.ItemCount == 0 &&
                left.ItemCount == 0 && right.ItemCount == 0, "隐匿后选项未清空");
            Check(!view.IsEffectivelyVisible, "隐匿后图表按钮仍标可见");
            Check(!reload.IsEnabled, "隐匿时仍能核对");
            Check(!view.IsAttachedToVisualTree() && !rows.IsAttachedToVisualTree() && !metric.IsAttachedToVisualTree(),
                "隐匿后仍然挂载图表");
            Check(rows.Children.Count == 0 && Text("已隐藏") && !Text("持有样例") &&
                Get<StackPanel>(lab, "_detail").Children.Count == 0, "隐匿后报告仍可见");
            if (dark) Snap(prefix + "lab-hidden");
            host.TogglePrivacyMask();
            Ready();
        }
        Click(reload);
        host.TogglePrivacyMask();
        Pump(200);
        Check(Text("已隐藏") && !reload.IsEnabled && rows.Children.Count == 0, "迟到结果穿过隐匿");
        host.TogglePrivacyMask();
        Ready();
        desk.OpenSubTab("cross");
        desk.OpenSubTab("lab");
        Ready();
        Check(rows.Children.Count == 14 && left.IsEffectivelyVisible, "再次进入未恢复研究表");
        Call(lab, "SwitchMarket", "crypto");
        Call(lab, "SwitchMarket", "prediction");
        Ready();
        Check(Text("观察中"), "快速切换后显示旧市场");
        string report = Path.Combine(folder, "prediction.json");
        string good = File.ReadAllText(report);
        void Reject(string kind, string broken)
        {
            Check(broken != good, "没有构成反例 " + kind);
            File.WriteAllText(report, broken);
            string hash = Convert.ToHexString(SHA256.HashData(File.ReadAllBytes(report)));
            File.WriteAllBytes(manifest, JsonSerializer.SerializeToUtf8Bytes(new
                { version = 1, us = Write("us"), crypto = Write("crypto"), prediction = hash }));
            Click(reload);
            Ready();
            Check(Text("核对未通过") && rows.Children.Count == 0, kind + " 未拦截");
        }
        Reject("看错市场", good.Replace("\"prediction\"", "\"us\""));
        Reject("未来时间", good.Replace("2024-12-31T", "9999-12-31T"));
        Reject("多余字段", good.Insert(1, "\"extra\":0,"));
        Reject("重复字段", good.Insert(1, "\"version\":1,"));
        Reject("金额不平", good.Replace("[380,", "[381,"));
        Reject("删光算式", good.Replace(",\"sum\":[2,-3]", "").Replace("[380,", "[381,"));
        Reject("全部算式为空", good.Replace("\"sum\":[2,-3]", "\"sum\":null"));
        Reject("缺失补成零", good.Replace("[380,-20,0,null]", "[380,-20,0,0]"));
        Reject("公式混入别的单位", good.Replace("[2,-3]", "[2,-4]"));
        Reject("重复计算", good.Replace("[2,-3]", "[2,-3,3,-3]"));
        Reject("超过数值范围", good.Replace("14.1", "1000000000001"));
        Reject("超细数字变零", good.Replace("14.1", "1e-80"));
        Reject("被舍掉的小数", good.Replace("14.1", "14.1000000000000000000000000001"));
        File.WriteAllBytes(manifest, JsonSerializer.SerializeToUtf8Bytes(new
            { version = 1, us = Write("us"), crypto = Write("crypto"), prediction = Write("prediction") }));
        Click(reload);
        Ready();
        Check(Text("观察中") && rows.Children.Count == 14, "恢复完整文件后未重新读入");
        string boundary = good.Replace("[400,0,10,null]", "[400.005,0,10,null]");
        Check(boundary != good, "尾差样例未生成");
        File.WriteAllText(report, boundary);
        string boundaryHash = Convert.ToHexString(SHA256.HashData(File.ReadAllBytes(report)));
        File.WriteAllBytes(manifest, JsonSerializer.SerializeToUtf8Bytes(new
            { version = 1, us = Write("us"), crypto = Write("crypto"), prediction = boundaryHash }));
        Click(reload);
        Ready();
        Check(Text("380.00") && Text("380.01") && Text("尾差") && Text("0.005"), "未标明表格与明细的舍入差异");
        Snap("lab-rounding");
        File.AppendAllText(report, " ");
        Click(reload);
        Ready();
        Check(Text("核对未通过") && rows.Children.Count == 0, "损坏时沿用旧数据");
        Snap("lab-invalid");
        Call(lab, "SwitchMarket", "us");
        Ready();
        Check(Text("历史对照"), "错误市场影响了正常市场");
        Click(reload);
        typeof(DesktopCacheService).GetMethod("ClearSession", System.Reflection.BindingFlags.Static |
            System.Reflection.BindingFlags.NonPublic)!.Invoke(null, null);
        Finish(desk.RefreshAsync());
        Pump(200);
        Check(rows.Children.Count == 0 && study.ItemCount == 0 && !Text("历史对照") &&
            !view.IsAttachedToVisualTree(), "会话切换后迟到的结果可见");
        Check(offline.Orders.Count == sent && offline.OtherWrites == writes && offline.ResearchWrites.Count == before,
            "离线研究产生了写请求");
        desk.OpenSubTab("cross");
        Pump(300);
    }
}
