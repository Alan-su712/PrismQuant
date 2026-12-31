using Avalonia;
using Avalonia.Controls;
using Avalonia.Input;
using Avalonia.Layout;
using Avalonia.Media;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Dialogs;

/// <summary>
/// 暗黑圆角代码 / 更新日志 / 证据阅读器弹窗。
/// </summary>
public sealed class CodeViewerDialog : Window
{
    public CodeViewerDialog(string title, string content)
    {
        Title = title;
        Width = 860;
        Height = 600;
        WindowStartupLocation = WindowStartupLocation.CenterOwner;
        SystemDecorations = SystemDecorations.None;
        Background = Brushes.Transparent;

        var shell = new Border
        {
            CornerRadius = UiScale.Dialog,
            BorderThickness = new Thickness(0),
            Padding = new Thickness(18, 14),
        };
        shell.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfacePopupGlassBrush"));

        var grid = new Grid { RowDefinitions = new RowDefinitions("Auto,*") };
        var hdr = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), Margin = new Thickness(0, 0, 0, 10) };
        var titleTb = new TextBlock { Text = title, FontSize = UiScale.Label, FontWeight = FontWeight.SemiBold, VerticalAlignment = VerticalAlignment.Center };
        var btnRow = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Gap };
        var copyBtn = new Button { Content = "复制全部", Classes = { "ghost" }, Padding = new Thickness(10, 4) };
        copyBtn.Click += async (_, _) =>
        {
            try
            {
                if (Clipboard != null) await Clipboard.SetTextAsync(content);
                copyBtn.Content = "已复制";
            }
            catch { }
        };
        var closeBtn = new Button { Content = UiFactory.MakeIcon("IconClose", 12), Classes = { "icon-btn" }, Width = 28, Height = UiScale.DenseRow };
        closeBtn.Click += (_, _) => Close();
        btnRow.Children.Add(copyBtn);
        btnRow.Children.Add(closeBtn);
        Grid.SetColumn(titleTb, 0);
        Grid.SetColumn(btnRow, 1);
        hdr.Children.Add(titleTb);
        hdr.Children.Add(btnRow);
        hdr.PointerPressed += (_, e) => { if (e.GetCurrentPoint(this).Properties.IsLeftButtonPressed) BeginMoveDrag(e); };

        var tb = new TextBox
        {
            Text = content,
            IsReadOnly = true,
            AcceptsReturn = true,
            TextWrapping = TextWrapping.NoWrap,
            FontSize = UiScale.Caption,
            CornerRadius = UiScale.Medium,
            VerticalContentAlignment = VerticalAlignment.Top,
        };
        tb.Bind(TextBox.FontFamilyProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("FontMono"));
        Grid.SetRow(hdr, 0);
        Grid.SetRow(tb, 1);
        grid.Children.Add(hdr);
        grid.Children.Add(tb);

        shell.Child = grid;
        Content = shell;

        Title = LocaleService.Tr(Title);
        LocaleService.ApplyToTree(this);
        NativeWindowChrome.ApplyWin11Acrylic(this);
        Opened += (_, _) =>
        {
            LocaleService.ApplyToTree(this);
            MotionEngine.PlayDialogIn(shell);
        };
        KeyDown += (_, e) => { if (e.Key == Key.Escape) Close(); };
    }
}
