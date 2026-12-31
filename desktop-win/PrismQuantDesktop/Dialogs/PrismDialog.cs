using Avalonia;
using Avalonia.Controls;
using Avalonia.Input;
using Avalonia.Layout;
using Avalonia.Media;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Dialogs;

public enum PrismDialogTone { Info, Success, Warning, Danger }

/// <summary>
/// 全站统一 Win11 Fluent 2 模态弹窗（Skia 4K 原生渲染 + ModalBlurHost 虚化背景 + 零 Win32 MessageBox）。
/// </summary>
public sealed class PrismDialog : Window
{
    private readonly TextBox? _inputBox;
    private readonly TextBlock? _valErrTxt;
    private readonly Func<string, string?>? _validator;
    private bool _confirmed;

    private PrismDialog(
        string title,
        string message,
        PrismDialogTone tone,
        bool isConfirm,
        string? promptLabel,
        string confirmText,
        string cancelText,
        Func<string, string?>? validator)
    {
        _validator = validator;
        Title = title;
        Width = 440;
        SizeToContent = SizeToContent.Height;
        CanResize = false;
        WindowStartupLocation = WindowStartupLocation.CenterOwner;
        SystemDecorations = SystemDecorations.None;
        Background = Brushes.Transparent;

        var (accentHex, iconKey) = tone switch
        {
            PrismDialogTone.Danger => ("#EF4444", "IconKill"),
            PrismDialogTone.Warning => ("#EAB308", "IconShield"),
            PrismDialogTone.Success => ("#22C55E", "IconShield"),
            _ => ("#60A5FA", "IconInfo"),
        };

        var shell = new Border
        {
            CornerRadius = UiScale.Dialog,
            BorderThickness = new Thickness(0),
            Padding = new Thickness(UiScale.Group, UiScale.Section),
        };
        shell.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfacePopupGlassBrush"));

        var stack = new StackPanel { Spacing = UiScale.Inset };

        // Header
        var hdr = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*,Auto") };
        var icoBadge = new Border
        {
            Width = UiScale.Control,
            Height = UiScale.Control,
            CornerRadius = UiScale.Medium,
            Background = new SolidColorBrush(Color.Parse(accentHex)) { Opacity = 0.16 },
            Child = UiFactory.MakeIcon(iconKey, 16, new SolidColorBrush(Color.Parse(accentHex))),
            Margin = new Thickness(0, 0, UiScale.Inset, 0),
        };
        var titleTb = new TextBlock
        {
            Text = title,
            FontSize = UiScale.Heading,
            FontWeight = FontWeight.SemiBold,
            VerticalAlignment = VerticalAlignment.Center,
            TextWrapping = TextWrapping.Wrap,
        };
        var xBtn = new Button
        {
            Content = UiFactory.MakeIcon("IconClose", 12),
            Classes = { "icon-btn" },
            Width = 28,
            Height = UiScale.DenseRow,
        };
        xBtn.Click += (_, _) => Close(false);
        Grid.SetColumn(icoBadge, 0);
        Grid.SetColumn(titleTb, 1);
        Grid.SetColumn(xBtn, 2);
        hdr.Children.Add(icoBadge);
        hdr.Children.Add(titleTb);
        hdr.Children.Add(xBtn);
        hdr.PointerPressed += (_, e) => { if (e.GetCurrentPoint(this).Properties.IsLeftButtonPressed) BeginMoveDrag(e); };
        stack.Children.Add(hdr);

        // Message
        var msgTb = new TextBlock
        {
            Text = message,
            FontSize = UiScale.Body,
            TextWrapping = TextWrapping.Wrap,
            LineHeight = 20,
        };
        msgTb.Bind(TextBlock.ForegroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("TextSecondaryBrush"));
        msgTb.Margin = new Thickness(0, 0, UiScale.Group, 0);
        stack.Children.Add(new ScrollViewer { Content = msgTb, MaxHeight = UiScale.Compact / 2,
            Margin = new Thickness(0, 0, -UiScale.Group, 0) });

        // Optional Prompt
        if (!string.IsNullOrEmpty(promptLabel))
        {
            _inputBox = UiFactory.MakeInput(promptLabel);
            _valErrTxt = new TextBlock
            {
                FontSize = UiScale.Caption,
                Foreground = new SolidColorBrush(Color.Parse("#EF4444")),
                IsVisible = false,
            };
            stack.Children.Add(UiFactory.FieldGroup(promptLabel, _inputBox, 0));
            stack.Children.Add(_valErrTxt);
        }

        // Actions
        var btnRow = new StackPanel
        {
            Orientation = Orientation.Horizontal,
            HorizontalAlignment = HorizontalAlignment.Right,
            Spacing = UiScale.Gap,
            Margin = new Thickness(0, 4, 0, 0),
        };
        if (isConfirm || !string.IsNullOrEmpty(promptLabel))
        {
            var cancelBtn = new Button { Content = cancelText, Classes = { "ghost" }, MinWidth = 76 };
            cancelBtn.Click += (_, _) => Close(false);
            btnRow.Children.Add(cancelBtn);
        }
        var okBtn = new Button
        {
            Content = confirmText,
            Classes = { tone == PrismDialogTone.Danger ? "danger" : "primary" },
            MinWidth = 84,
        };
        okBtn.Click += (_, _) => TryConfirm();
        btnRow.Children.Add(okBtn);
        stack.Children.Add(btnRow);

        shell.Child = stack;
        Content = shell;

        Title = LocaleService.Tr(Title);
        LocaleService.ApplyToTree(this);
        NativeWindowChrome.ApplyWin11Acrylic(this);
        Opened += (_, _) =>
        {
            LocaleService.ApplyToTree(this);
            MotionEngine.PlayDialogIn(shell);
            _inputBox?.Focus();
        };
        KeyDown += (_, e) =>
        {
            if (e.Key == Key.Escape) Close(false);
            else if (e.Key == Key.Enter) TryConfirm();
        };
    }

    private void TryConfirm()
    {
        if (_inputBox != null && _validator != null)
        {
            string? err = _validator((_inputBox.Text ?? "").Trim());
            if (!string.IsNullOrEmpty(err))
            {
                if (_valErrTxt != null) { _valErrTxt.Text = err; _valErrTxt.IsVisible = true; }
                return;
            }
        }
        _confirmed = true;
        Close(true);
    }

    public static Task ShowInfoAsync(string title, string message, PrismDialogTone tone = PrismDialogTone.Info)
    {
        var dlg = new PrismDialog(title, message, tone, false, null, "知道了", "取消", null);
        return ModalBlurHost.ShowDialogWithBlurAsync(dlg);
    }

    public static async Task<bool> ShowConfirmAsync(
        string title,
        string message,
        PrismDialogTone tone = PrismDialogTone.Warning,
        string confirmText = "确认",
        string cancelText = "取消")
    {
        var dlg = new PrismDialog(title, message, tone, true, null, confirmText, cancelText, null);
        var res = await ModalBlurHost.ShowDialogWithBlurAsync<bool?>(dlg);
        return res == true || dlg._confirmed;
    }

    public static async Task<string?> ShowPromptAsync(
        string title,
        string message,
        string promptLabel,
        PrismDialogTone tone = PrismDialogTone.Info,
        string confirmText = "确认",
        string cancelText = "取消",
        Func<string, string?>? validator = null)
    {
        var dlg = new PrismDialog(title, message, tone, true, promptLabel, confirmText, cancelText, validator);
        var res = await ModalBlurHost.ShowDialogWithBlurAsync<bool?>(dlg);
        return (res == true || dlg._confirmed) ? (dlg._inputBox?.Text ?? "").Trim() : null;
    }
}
