using Avalonia;
using Avalonia.Controls;
using Avalonia.Input;
using Avalonia.Layout;
using Avalonia.Media;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Dialogs;

/// <summary>
/// 紧急停止 (/api/kill) 与解除急停 (/api/resume) 原生模态弹窗。
/// </summary>
public sealed class KillResumeDialog : Window
{
    private readonly PrismApiClient _api;
    private readonly bool _isKill;
    private readonly TextBox _noteBox;
    private readonly Button _actionBtn;
    private readonly TextBlock _errTxt;
    public bool Succeeded { get; private set; }

    public KillResumeDialog(PrismApiClient api, bool isKill)
    {
        _api = api;
        _isKill = isKill;
        Title = isKill ? "确认立即紧急停止全部交易" : "确认解除紧急停止状态";
        Width = 440;
        SizeToContent = SizeToContent.Height;
        CanResize = false;
        WindowStartupLocation = WindowStartupLocation.CenterOwner;
        SystemDecorations = SystemDecorations.None;
        Background = Brushes.Transparent;

        string accentHex = isKill ? "#EF4444" : "#22C55E";
        var shell = new Border
        {
            CornerRadius = new CornerRadius(8),
            BorderThickness = new Thickness(0),
            Padding = new Thickness(22, 18),
        };
        shell.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfacePopupGlassBrush"));

        var stack = new StackPanel { Spacing = 14 };
        var hdr = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*,Auto") };
        var badge = new Border
        {
            Width = 32,
            Height = 32,
            CornerRadius = new CornerRadius(8),
            Background = new SolidColorBrush(Color.Parse(accentHex)) { Opacity = 0.16 },
            Child = UiFactory.MakeIcon(isKill ? "IconKill" : "IconShield", 17, new SolidColorBrush(Color.Parse(accentHex))),
            Margin = new Thickness(0, 0, 10, 0),
        };
        var titleTb = new TextBlock
        {
            Text = isKill ? "确认立即紧急停止全部交易？" : "确认解除紧急停止状态？",
            FontSize = 15,
            FontWeight = FontWeight.SemiBold,
            VerticalAlignment = VerticalAlignment.Center,
        };
        var closeBtn = new Button { Content = UiFactory.MakeIcon("IconClose", 12), Classes = { "icon-btn" }, Width = 28, Height = 28 };
        closeBtn.Click += (_, _) => Close(false);
        Grid.SetColumn(badge, 0);
        Grid.SetColumn(titleTb, 1);
        Grid.SetColumn(closeBtn, 2);
        hdr.Children.Add(badge);
        hdr.Children.Add(titleTb);
        hdr.Children.Add(closeBtn);
        hdr.PointerPressed += (_, e) => { if (e.GetCurrentPoint(this).Properties.IsLeftButtonPressed) BeginMoveDrag(e); };
        stack.Children.Add(hdr);

        var desc = new TextBlock
        {
            Text = isKill
                ? "触发后将立即撤消美股与加密全部未成交开仓挂单（保留保护性止损单），并冻结所有自动与手动新开仓。"
                : "解除紧急停止后，系统将恢复正常策略巡航与下单权限，请确认风险已排查完毕。",
            FontSize = 12.5,
            TextWrapping = TextWrapping.Wrap,
            LineHeight = 20,
        };
        desc.Bind(TextBlock.ForegroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("TextSecondaryBrush"));
        stack.Children.Add(desc);

        _noteBox = UiFactory.MakeInput(isKill ? "桌面端手动触发紧急停止" : "桌面端确认解除紧急停止");
        _noteBox.Text = isKill ? "桌面端手动触发紧急停止" : "桌面端确认解除紧急停止";
        stack.Children.Add(UiFactory.FieldGroup("操作备注（写入防篡改审计日志）", _noteBox, 0));

        _errTxt = new TextBlock { FontSize = 11.5, Foreground = new SolidColorBrush(Color.Parse("#EF4444")), IsVisible = false, TextWrapping = TextWrapping.Wrap };
        stack.Children.Add(_errTxt);

        var btns = new StackPanel { Orientation = Orientation.Horizontal, HorizontalAlignment = HorizontalAlignment.Right, Spacing = 8 };
        var cancelBtn = new Button { Content = "取消", Classes = { "ghost" }, MinWidth = 76 };
        cancelBtn.Click += (_, _) => Close(false);
        _actionBtn = new Button
        {
            Content = isKill ? "确认紧急停止" : "确认解除急停",
            Classes = { isKill ? "danger" : "success" },
            MinWidth = 108,
        };
        _actionBtn.Click += async (_, _) => await ExecuteAsync();
        btns.Children.Add(cancelBtn);
        btns.Children.Add(_actionBtn);
        stack.Children.Add(btns);

        shell.Child = stack;
        Content = shell;

        Title = LocaleService.Tr(Title);
        LocaleService.ApplyToTree(this);
        Opened += (_, _) =>
        {
            NativeWindowChrome.ApplyWin11Acrylic(this);
            LocaleService.ApplyToTree(this);
            MotionEngine.PlayDialogIn(shell);
        };
        KeyDown += (_, e) => { if (e.Key == Key.Escape) Close(false); };
    }

    private async Task ExecuteAsync()
    {
        _actionBtn.IsEnabled = false;
        _errTxt.IsVisible = false;
        try
        {
            string route = _isKill ? "/api/kill" : "/api/resume";
            string note = (_noteBox.Text ?? "").Trim();
            var res = await _api.PostAsync(route, new { reason = note, note });
            if (res.Ok)
            {
                Succeeded = true;
                Close(true);
            }
            else
            {
                _errTxt.Text = string.IsNullOrWhiteSpace(res.Error) ? "操作失败" : res.Error;
                _errTxt.IsVisible = true;
            }
        }
        catch (Exception ex)
        {
            _errTxt.Text = ex.Message;
            _errTxt.IsVisible = true;
        }
        finally
        {
            _actionBtn.IsEnabled = true;
        }
    }
}
