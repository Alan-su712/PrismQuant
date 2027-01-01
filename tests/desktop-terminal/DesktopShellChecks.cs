using System.Reflection;
using System.Text.Json;
using PrismQuantDesktop.Controls;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Input;
using Avalonia.Threading;
using Avalonia.VisualTree;
using PrismQuantDesktop;
using PrismQuantDesktop.Services;
using PrismQuantDesktop.Views;

internal static partial class TerminalCheck
{
    private static void CheckGridNavigation()
    {
        var table = new SkiaMarketGrid();
        table.SetColumns(new MarketGridColumn("标的"), new MarketGridColumn("涨幅", kind: GridColKind.Numeric));
        string Value(int x) => x == 1 ? "—" : $"{x}%";
        table.SetRows(Enumerable.Range(0, 25), x => [x.ToString(), Value(x)]);
        table.Measure(new Size(300, 192));
        table.Arrange(new Rect(0, 0, 300, 192));
        int activated = -1;
        table.RowDoubleClicked += item => activated = (int)item;
        void Press(Key key) => table.RaiseEvent(new KeyEventArgs { Key = key, RoutedEvent = InputElement.KeyDownEvent });
        Press(Key.Down);
        Press(Key.Down);
        Check(table.SelectedItem is 1, "表格不能用上下键逐行选择");
        Press(Key.End);
        Check(table.SelectedItem is 24 && Get<float>(table, "_targetScrollY") > 0, "末行没有跟随键盘滚入可视范围");
        Set(table, "_selectedIndex", 23);
        Set(table, "_sortCol", 1);
        Set(table, "_sortAsc", false);
        Call(table, "RebuildViewRows");
        Check(table.SelectedItem is 23 && Cells(table, 0)[0] == "24" && Cells(table, 24)[1] == "—",
            "表格降序后改变了所选标的或缺值排到了有效数值前面");
        Press(Key.Enter);
        Check(activated == 23, "回车没有打开当前选中行");
        Press(Key.Home);
        Check(table.SelectedItem is 24 && Get<float>(table, "_targetScrollY") == 0, "返回首行没有同步滚动位置");
        table.Clear();
        Press(Key.Enter);
        Check(activated == 23 && table.SelectedItem == null, "清空后仍然可以激活旧记录");
    }

    // 仅挂载真实外壳。禁用登录、热键注册、后台服务和真实请求的启动路径。
    private static void CheckShell(PrismApiClient api, Offline offline)
    {
        CheckAlertRouting();
        CheckPortal(api, offline);
        var shell = new MainWindow(sharedApi: api, initialThemeDark: false)
            { ShowActivated = false, ShowInTaskbar = false, Width = 1160, Height = 720 };
        shell.ApplyBackdrop("mica", persist: false);
        Check(!shell.IsDarkTheme && shell.BackdropMode == "mica" &&
            Application.Current!.ActualThemeVariant == Avalonia.Styling.ThemeVariant.Light, "首帧没有沿用向导主题和材质");
        var opened = typeof(MainWindow).GetMethod("MainWindow_Opened", Private)!;
        shell.Opened -= (EventHandler)opened.CreateDelegate(typeof(EventHandler), shell);
        Set(shell, "_forceExit", true);
        Get<DispatcherTimer>(shell, "_pollTimer").Stop();
        try
        {
            shell.Show();
            shell.ApplyBackdrop("solid", persist: false);
            shell.ApplyTheme(false, persist: false);
            Check(!shell.IsDarkTheme && Application.Current!.ActualThemeVariant == Avalonia.Styling.ThemeVariant.Light,
                "浅色外观被强制重置");
            shell.ApplyTheme(true, persist: false);
            var rail = Get<Border>(shell, "_navRailBorder");
            var content = Get<ContentControl>(shell, "_viewHost");
            var search = Get<TextBox>(shell, "_topSearchBox");
            var top = Get<Border>(shell, "_topBarBorder");
            double originalMinWidth = shell.MinWidth;
            foreach (int width in new[] { 1160, 1500 })
            {
                // 虚拟桌面的工作区可能小于测试窗口。先保证原生窗口容得下目标宽度，再等布局完成。
                shell.MinWidth = width;
                shell.Width = width;
                Pump(150);
                // 扩展标题栏会把部分非客户区计入可用宽度，按实际可用宽度检查内容区。
                bool Resized() => shell.ClientSize.Width >= width
                    && Math.Abs(top.Bounds.Width - shell.ClientSize.Width) <= 2;
                for (int attempt = 0; attempt < 100 && !Resized(); attempt++) Pump(20);
                Check(Resized(), $"目标宽度 {width}，客户区 {shell.ClientSize.Width}，顶栏 {top.Bounds.Width}，缩放 {shell.RenderScaling}");
                var list = rail.GetVisualDescendants().OfType<ScrollViewer>().First();
                Check(list.Viewport.Height > 0 && list.Extent.Height <= list.Viewport.Height + 1,
                    $"{width} 导航末尾的研究、风控或日志入口需要滚动");
                Check(rail.Bounds.Width is >= 56 and <= 72 && content.Bounds.Width >= Math.Max(width, shell.ClientSize.Width) - 94,
                    $"{width} 未按宽度调整侧栏与内容区，侧栏 {rail.Bounds.Width}，内容 {content.Bounds.Width}");
                var brand = top.GetVisualDescendants().OfType<StackPanel>().Single(p => p.Name == "WindowBrand");
                double brandX = brand.TranslatePoint(new Point(brand.Bounds.Width / 2, 0), top)!.Value.X;
                Check(Math.Abs(brandX - top.Bounds.Width / 2) <= 1, $"{width} 标题图标与名称未按整窗居中");
                var input = search.GetVisualDescendants().OfType<ScrollViewer>().First();
                Check(input.Viewport.Width >= 125 && input.Extent.Width <= input.Viewport.Width + 1, $"{width} 搜索提示被遮挡");
                Check(top.GetVisualDescendants().OfType<Button>().Where(b => b.IsEffectivelyVisible)
                    .All(b => b.TranslatePoint(new Point(b.Bounds.Width, 0), top)!.Value.X <= top.Bounds.Width + 1),
                    $"{width} 窗口标题栏操作越界");
            }
            Call(shell, "ToggleNavExpand");
            Pump(160);
            Check(rail.Bounds.Width >= 140 && content.Bounds.Width >= 1100, "大窗未能展开文字导航");
            Call(shell, "ToggleNavExpand");
            Pump(160);
            shell.NavigateTo("home");
            Pump(320);
            Check(content.Content is HomeView && Get<TextBlock>(content.Content!, "_txtEquity").FontSize >= 20, "首页未突出组合净值");
            var home = (HomeView)content.Content!;
            string? Read(string field) => Get<TextBlock>(home, field).Text;
            void Render(object data) => Call(home, "RenderStatus", JsonSerializer.SerializeToElement(data), default(JsonElement));
            Render(new { });
            Check(Read("_txtRisk") == "--" && Read("_txtRun") != "运行中" && Read("_txtRet") == "--",
                "空响应被渲染为满分、运行或零收益");
            var paper = new { equity = 9527, cash = 8001, positions = new { TEST = 1 }, fills = new[] { new { symbol = "TEST", price = 10 } } };
            var live = new { execution_mode = "live" };
            Render(new { system = live, paper_ledger = paper, status = paper });
            Check(Read("_txtEquity") == "--" && Read("_txtCash") == "--" && Read("_txtRet") == "--",
                "实盘无授权账本时显示了模拟资金或收益");
            Check(Get<SkiaMarketGrid>(home, "_gridPos").RowCount == 0 && Get<SkiaMarketGrid>(home, "_gridFills").RowCount == 0,
                "实盘账户混入模拟持仓或成交");
            Render(new { system = live, live_ledger = new { equity = 103, cash = 0 }, paper_ledger = paper });
            Check(Read("_txtEquity") == "$103.00" && Read("_txtCash") == "$0.00", "实盘现金为零时回退到了模拟账户");
            Render(new { system = new { execution_mode = "paper" }, status = new { cash = 0, equity = 200 }, paper_ledger = paper });
            Check(Read("_txtCash") == "$0.00" && Read("_txtEquity") == "$200.00" && Read("_txtRet") == "--",
                "缺少初始本金时虚构收益或把有效零值覆盖");
            CheckHome(shell, home, offline);
            CheckTicker(shell, offline);
            CheckAccountStates(Get<WorkstationHost>(shell, "_host"), offline);
            shell.MinWidth = originalMinWidth;
            shell.Width = 1160;
            CheckAnalysis(shell, content, offline);
            CheckDerivatives(shell, content, offline);
            CheckOverview(shell, content, offline);
            CheckEngine(shell, content, offline);
            CheckGridNavigation();
            CheckPrediction(shell, content, offline);
            shell.NavigateTo("risk");
            Pump(300);
            CheckWholeRows(Get<SkiaMarketGrid>(content.Content!, "_gridExp"), "风险敞口");
            shell.NavigateTo("journal");
            Pump(300);
            CheckWholeRows(Get<SkiaMarketGrid>(content.Content!, "_gridEvents"), "日志时间线");
            shell.NavigateTo("research");
            shell.NavigateTo("home");
            shell.NavigateTo("research");
            Pump(420);
            Check(content.Content is ResearchView && ((Control)content.Content).Opacity == 1, "快速切换后的研究台仍为隐藏态");
            var research = (ResearchView)content.Content!;
            var active = Get<string>(research, "_activeTab");
            Check(active == "cross" && Get<SkiaMarketGrid>(research, "_gridCsRanks").Bounds.Width >= 430,
                "研究默认没有为截面排序留出可用宽度");
            research.OpenSubTab("missing-page");
            Check(Get<string>(research, "_activeTab") == active, "无效研究页面切换清空了工作区");
            research.OpenSubTab(active);
            Call(research, "RenderCs", JsonSerializer.SerializeToElement(new { }));
            Check(Get<TextBlock>(research, "_csGrade").Text == "--" && !Get<TextBlock>(research, "_csSource").Text!.Contains("L3"),
                "研究空样本被补造数据来源或覆盖数");
            CheckFactorChoice(research, offline);
            CheckFactorReport(research, offline);
            CheckStrategyReport(research, offline);
            CheckResearchState(research, offline);
            CheckResearchHistory(research, offline);
        CheckRigor(shell, research, offline);
        CheckGovernance(shell, research, offline);
        CheckResearchScheduler(shell, research, offline);
            CheckResearchActions(shell, research, offline);
            Call(shell, "SetNavDrawerOpen", true);
            Call(shell, "SetNavDrawerOpen", false);
            Call(shell, "SetNavDrawerOpen", true);
            Pump(360);
            Check(Get<Border>(shell, "_navOverlayDrawer").IsVisible && Get<Border>(shell, "_navOverlayScrim").IsVisible,
                "快速开合被过期动画关闭");
            Call(shell, "SetNavDrawerOpen", false);
            Pump(260);
            Check(!Get<Border>(shell, "_navOverlayDrawer").IsVisible && !Get<Border>(shell, "_navOverlayScrim").IsVisible,
                "关闭抽屉后仍有遮挡输入的蒙层");
            CheckSettings(shell, content, offline);
            CheckExecutionMode(shell, offline);
            CheckEmergency(shell, api, offline);
            CheckWorkspaceLifetime(shell, content, offline);
        }
        finally
        {
            shell.Close();
        }
    }
}
