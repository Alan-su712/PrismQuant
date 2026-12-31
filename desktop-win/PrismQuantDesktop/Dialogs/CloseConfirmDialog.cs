using Avalonia;
using Avalonia.Controls;
using Avalonia.Input;
using Avalonia.Layout;
using Avalonia.Media;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Dialogs;

public enum CloseChoiceResult
{
    Cancel,
    MinimizeToTray,
    ExitCompletely,
}

/// <summary>
/// 原生 Win11 亚克力关闭行为确认弹窗：
/// 明确告知用户「最小化到系统托盘留存后台」与「直接彻底退出软件」的区别，并支持勾选「记住我的选择」。
/// </summary>
public sealed class CloseConfirmDialog : Window
{
    private readonly RadioButton _rbTray;
    private readonly RadioButton _rbExit;
    private readonly CheckBox _chkRemember;

    public CloseChoiceResult Choice { get; private set; } = CloseChoiceResult.Cancel;
    public bool RememberChoice => _chkRemember.IsChecked == true;

    public CloseConfirmDialog(bool keepEngineAliveOnExit)
    {
        Title = LocaleService.T("关闭 PrismQuant 工作站", "Close PrismQuant Workstation");
        Width = 460;
        SizeToContent = SizeToContent.Height;
        CanResize = false;
        WindowStartupLocation = WindowStartupLocation.CenterOwner;
        SystemDecorations = SystemDecorations.None;
        Background = Brushes.Transparent;

        var shell = new Border
        {
            CornerRadius = UiScale.Dialog,
            BorderThickness = new Thickness(0),
            Padding = new Thickness(UiScale.Group, UiScale.Section),
        };
        shell.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfacePopupGlassBrush"));

        var stack = new StackPanel { Spacing = UiScale.Inset };

        var hdr = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*,Auto") };
        var icoBox = new Border
        {
            Width = 32,
            Height = UiScale.Control,
            CornerRadius = UiScale.Medium,
            [!Border.BackgroundProperty] = UiFactory.DynRes("SurfaceSelectedBrush"),
            Child = UiFactory.MakeIcon("IconServer", UiScale.ItemIcon, UiFactory.ResBrush("AccentBlueTextBrush")),
            Margin = new Thickness(0, 0, 10, 0),
        };
        var titleTb = new TextBlock
        {
            Text = LocaleService.T("关闭窗口时要如何处理？", "How would you like to close PrismQuant?"),
            FontSize = UiScale.Heading,
            FontWeight = FontWeight.SemiBold,
            VerticalAlignment = VerticalAlignment.Center,
        };
        var btnX = new Button { Content = UiFactory.MakeIcon("IconClose", 12), Classes = { "icon-btn" }, Width = 28, Height = UiScale.DenseRow };
        btnX.Click += (_, _) => CloseWith(CloseChoiceResult.Cancel);
        Grid.SetColumn(icoBox, 0); Grid.SetColumn(titleTb, 1); Grid.SetColumn(btnX, 2);
        hdr.Children.Add(icoBox); hdr.Children.Add(titleTb); hdr.Children.Add(btnX);
        hdr.PointerPressed += (_, e) => { if (e.GetCurrentPoint(this).Properties.IsLeftButtonPressed) BeginMoveDrag(e); };
        stack.Children.Add(hdr);

        _rbTray = new RadioButton
        {
            GroupName = "CloseChoice",
            IsChecked = true,
            Content = MakeOptionContent(
                LocaleService.T("最小化到系统托盘留存后台（推荐）", "Minimize to system tray (Recommended)"),
                LocaleService.T("主窗口隐藏至任务栏右下角托盘，7×24 继续守护量化引擎与价格预警；双击托盘图标可随时恢复。", "Keeps running in the system tray for 24/7 engine guardian & alerts. Click tray icon to restore.")),
        };
        var cardTray = WrapOptionCard(_rbTray);

        string exitDesc = keepEngineAliveOnExit
            ? LocaleService.T("彻底结束 PrismQuant.exe 桌面端与托盘进程（已启动的后台量化引擎将按守护策略继续运行）。", "Completely exits PrismQuant.exe desktop & tray (background quant engine stays alive per guardian policy).")
            : LocaleService.T("彻底结束 PrismQuant.exe 桌面端、系统托盘及桌面托管的本地后台进程。", "Completely exits PrismQuant.exe desktop, tray icon, and desktop-managed backend process.");

        _rbExit = new RadioButton
        {
            GroupName = "CloseChoice",
            IsChecked = false,
            Content = MakeOptionContent(
                LocaleService.T("直接彻底退出软件", "Exit PrismQuant completely"),
                exitDesc),
        };
        var cardExit = WrapOptionCard(_rbExit);

        stack.Children.Add(cardTray);
        stack.Children.Add(cardExit);

        _chkRemember = new CheckBox
        {
            Content = LocaleService.T("记住我的选择，以后点击 × 不再询问（可随时在「设置 → 常规」修改）", "Remember my choice (can be changed anytime in Settings → General)"),
            FontSize = UiScale.Caption,
            IsChecked = false,
        };
        stack.Children.Add(_chkRemember);

        var btns = new StackPanel { Orientation = Orientation.Horizontal, HorizontalAlignment = HorizontalAlignment.Right, Spacing = UiScale.Gap, Margin = new Thickness(0, 2, 0, 0) };
        var bCancel = new Button { Content = LocaleService.T("取消", "Cancel"), Classes = { "ghost" }, MinWidth = 76 };
        bCancel.Click += (_, _) => CloseWith(CloseChoiceResult.Cancel);
        var bConfirm = new Button { Content = LocaleService.T("确定", "Confirm"), Classes = { "primary" }, MinWidth = 96 };
        bConfirm.Click += (_, _) => ConfirmSelection();
        btns.Children.Add(bCancel); btns.Children.Add(bConfirm);
        stack.Children.Add(btns);

        shell.Child = stack;
        Content = shell;

        NativeWindowChrome.ApplyWin11Acrylic(this);
        Opened += (_, _) =>
        {
            MotionEngine.PlayDialogIn(shell);
        };
        KeyDown += (_, e) =>
        {
            if (e.Key == Key.Escape) { e.Handled = true; CloseWith(CloseChoiceResult.Cancel); }
            else if (e.Key == Key.Enter) { e.Handled = true; ConfirmSelection(); }
        };
    }

    private static StackPanel MakeOptionContent(string title, string desc)
    {
        var sp = new StackPanel { Spacing = UiScale.Unit, Margin = new Thickness(4, 0, 0, 0) };
        sp.Children.Add(new TextBlock { Text = title, FontSize = UiScale.Body, FontWeight = FontWeight.SemiBold, TextWrapping = TextWrapping.Wrap });
        sp.Children.Add(new TextBlock { Text = desc, FontSize = UiScale.Caption, Classes = { "muted" }, TextWrapping = TextWrapping.Wrap, LineHeight = 17 });
        return sp;
    }

    private static Border WrapOptionCard(RadioButton rb)
    {
        var card = new Border
        {
            CornerRadius = UiScale.Medium,
            BorderThickness = new Thickness(1),
            Padding = new Thickness(12, 10),
            Cursor = new Cursor(StandardCursorType.Hand),
            Child = rb,
        };
        card.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceSubtleBrush"));
        card.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));
        card.PointerPressed += (_, _) => rb.IsChecked = true;
        return card;
    }

    private void ConfirmSelection()
    {
        CloseWith(_rbExit.IsChecked == true ? CloseChoiceResult.ExitCompletely : CloseChoiceResult.MinimizeToTray);
    }

    private void CloseWith(CloseChoiceResult choice)
    {
        Choice = choice;
        Close(choice);
    }
}
