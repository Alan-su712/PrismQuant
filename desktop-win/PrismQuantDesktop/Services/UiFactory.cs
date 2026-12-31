using System.Reflection;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Controls.Primitives;
using Avalonia.Controls.Shapes;
using Avalonia.Input;
using Avalonia.Layout;
using Avalonia.Media;
using Avalonia.Threading;
using Avalonia.VisualTree;
using Path = Avalonia.Controls.Shapes.Path;

namespace PrismQuantDesktop.Services;

public sealed record ActionMenuItem(string Label, Action? OnClick, bool IsSeparator = false, bool IsDanger = false);

/// <summary>
/// 统一椒盐音乐 × Win11 Fluent 2 控件构建工厂（100% Skia 原生渲染 + 120fps 折叠卡片 + 防空值下拉框）。
/// </summary>
public static class UiFactory
{
    private static readonly string Version = typeof(UiFactory).Assembly
        .GetCustomAttribute<AssemblyInformationalVersionAttribute>()?.InformationalVersion.Split('+')[0]
        ?? typeof(UiFactory).Assembly.GetName().Version?.ToString(3) ?? "—";
    public static string ProductLine { get; } = $"Lumen OS 2.0 · v{Version.Replace("-preview", " Preview", StringComparison.OrdinalIgnoreCase)}";

    public static Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension DynRes(string key)
        => new(key);

    public static IBrush ResBrush(string key, string fallbackHex = "#F3F3F5")
    {
        if (Application.Current?.TryFindResource(key, out var val) == true && val is IBrush b)
            return b;
        return new SolidColorBrush(Color.Parse(fallbackHex));
    }

    public static StreamGeometry? ResGeom(string key)
    {
        if (Application.Current?.TryFindResource(key, out var val) == true && val is StreamGeometry g)
            return g;
        return null;
    }

    /// <summary>创建 24x24 矢量图标（Skia 硬件抗锯齿）。</summary>
    public static Viewbox MakeIcon(string iconKey, double size = 16, IBrush? stroke = null, double thickness = 1.65)
    {
        var path = new Path
        {
            Data = ResGeom(iconKey),
            Width = 24,
            Height = UiScale.CompactControl,
        };
        if (stroke != null)
            path.Fill = stroke;
        else
            path.Bind(Shape.FillProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("TextSecondaryBrush"));

        return new Viewbox
        {
            Width = size,
            Height = size,
            Stretch = Stretch.Uniform,
            Child = path,
        };
    }

    // 保持应用图标的三面棱镜、深色底和蓝色连续曲率外框。
    public static Viewbox MakePrismLogo(double size = 24)
    {
        var canvas = new Canvas { Width = 32, Height = 32 };
        canvas.Children.Add(new Path
        {
            Data = ResGeom("SquircleOuter"),
            Fill = new SolidColorBrush(Color.FromRgb(0x0F, 0x16, 0x24)),
            Stroke = new SolidColorBrush(Color.FromArgb(0xD0, 0x2E, 0x86, 0xB8)),
            StrokeThickness = 1.0,
        });
        var inner = new Canvas { Width = 32, Height = 32 };
        Canvas.SetLeft(inner, 4.8);
        Canvas.SetTop(inner, 5.2);
        inner.RenderTransform = new ScaleTransform(0.70, 0.70);
        inner.RenderTransformOrigin = RelativePoint.TopLeft;
        inner.Children.Add(new Path { Data = ResGeom("IconPrismF1"), Fill = new SolidColorBrush(Color.FromRgb(0xF8, 0xFA, 0xFC)) });
        inner.Children.Add(new Path { Data = ResGeom("IconPrismF2"), Fill = new SolidColorBrush(Color.FromRgb(0x94, 0xA3, 0xB8)) });
        inner.Children.Add(new Path { Data = ResGeom("IconPrismF3"), Fill = new SolidColorBrush(Color.FromRgb(0x38, 0xBD, 0xF8)) });
        canvas.Children.Add(inner);

        return new Viewbox
        {
            Width = size,
            Height = size,
            Stretch = Stretch.Uniform,
            Child = canvas,
        };
    }

    /// <summary>椒盐音乐同款中性玻璃设置卡片行（Regular 13.5px 纤细标题 + 柔和副标题 + 右侧控件）。</summary>
    public static Border SettingsCard(string iconKey, string title, string subtitle, Control rightContent, out TextBlock subtitleRef)
    {
        var sub = new TextBlock
        {
            Text = subtitle,
            FontSize = UiScale.Caption,
            TextWrapping = TextWrapping.Wrap,
            Margin = new Thickness(0, 2, 0, 0),
        };
        sub.Bind(TextBlock.ForegroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("TextSecondaryBrush"));
        subtitleRef = sub;

        var titleTb = new TextBlock
        {
            Text = title,
            FontSize = UiScale.Label,
            FontWeight = FontWeight.Medium, TextWrapping = TextWrapping.Wrap,
        };

        var headerStack = new StackPanel { VerticalAlignment = VerticalAlignment.Center };
        headerStack.Children.Add(titleTb);
        if (!string.IsNullOrEmpty(subtitle)) headerStack.Children.Add(sub);

        var grid = new Grid
        {
            ColumnDefinitions = new ColumnDefinitions("Auto,*,Auto"),
        };
        var icon = MakeIcon(iconKey, UiScale.ItemIcon);
        icon.Margin = new Thickness(0, 0, UiScale.Inset, 0);
        icon.VerticalAlignment = VerticalAlignment.Center;
        Grid.SetColumn(icon, 0);

        headerStack.Margin = new Thickness(0, 0, UiScale.Inset, 0);
        Grid.SetColumn(headerStack, 1);

        rightContent.VerticalAlignment = VerticalAlignment.Center;
        rightContent.HorizontalAlignment = HorizontalAlignment.Right;
        Grid.SetColumn(rightContent, 2);

        grid.Children.Add(icon);
        grid.Children.Add(headerStack);
        grid.Children.Add(rightContent);

        return new Border { Classes = { "settings-group" }, MinHeight = UiScale.Control, Padding = UiScale.PanelPadding, Child = grid };
    }

    public static Border SettingsCard(string iconKey, string title, string subtitle, Control rightContent)
        => SettingsCard(iconKey, title, subtitle, rightContent, out _);

    /// <summary>折叠设置分组，切换方向时从当前角度继续。</summary>
    public static Border SettingsExpander(string iconKey, string title, Control bodyContent, bool isExpanded = false)
    {
        var chevron = MakeIcon("IconChevronDown", 14);
        chevron.RenderTransformOrigin = RelativePoint.Center;
        var chevronRot = new RotateTransform(isExpanded ? 180 : 0);
        chevron.RenderTransform = chevronRot;

        var hdrGrid = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*,Auto") };
        var ico = MakeIcon(iconKey, 18);
        ico.Margin = new Thickness(0, 0, 14, 0);
        ico.VerticalAlignment = VerticalAlignment.Center;
        var lbl = new TextBlock { Text = title, FontSize = UiScale.Label, FontWeight = FontWeight.SemiBold, TextWrapping = TextWrapping.Wrap, VerticalAlignment = VerticalAlignment.Center };
        Grid.SetColumn(ico, 0);
        Grid.SetColumn(lbl, 1);
        Grid.SetColumn(chevron, 2);
        hdrGrid.Children.Add(ico);
        hdrGrid.Children.Add(lbl);
        hdrGrid.Children.Add(chevron);

        var hdrBtn = new Button
        {
            Content = hdrGrid,
            Background = Brushes.Transparent,
            BorderThickness = new Thickness(0),
            CornerRadius = UiScale.Medium,
            Padding = UiScale.PanelPadding,
            HorizontalAlignment = HorizontalAlignment.Stretch,
            HorizontalContentAlignment = HorizontalAlignment.Stretch,
            Cursor = new Cursor(StandardCursorType.Hand),
        };

        var bodyWrap = new Border
        {
            Padding = new Thickness(UiScale.Section, UiScale.Unit, UiScale.Section, UiScale.Inset),
            Child = bodyContent,
            IsVisible = isExpanded,
        };

        bool expanded = isExpanded;
        hdrBtn.Click += (_, _) =>
        {
            expanded = !expanded;
            bodyWrap.IsVisible = expanded;
            double start = chevronRot.Angle, end = expanded ? 180 : 0;
            _ = MotionEngine.Transition(chevron, 210, p => chevronRot.Angle = start + (end - start) * p);
            if (expanded) MotionEngine.PlayFlyoutIn(bodyWrap, offsetY: -6);
        };

        var stack = new StackPanel();
        stack.Children.Add(hdrBtn);
        stack.Children.Add(bodyWrap);

        return new Border { Classes = { "settings-group" }, Child = stack };
    }

    /// <summary>无闪烁互斥样式切换：仅在目标状态真正变化时差量增删 class，杜绝 Classes.Clear() 引起的整排按钮闪烁。</summary>
    public static void SetExclusiveClass(Control ctrl, string activeCls, string inactiveCls, bool isActive)
    {
        string want = isActive ? activeCls : inactiveCls;
        string drop = isActive ? inactiveCls : activeCls;
        if (!ctrl.Classes.Contains(want)) ctrl.Classes.Add(want);
        if (ctrl.Classes.Contains(drop)) ctrl.Classes.Remove(drop);
    }

    /// <summary>带硬性最小高度的 Star 行定义（防 GridSplitter 拖拽把模块挤扁或拉没）。</summary>
    public static RowDefinition RowStar(double star, double minHeight)
        => new(star, GridUnitType.Star) { MinHeight = minHeight };

    /// <summary>带硬性最小宽度的 Star 列定义（防 GridSplitter 拖拽把模块挤扁或拉没）。</summary>
    public static ColumnDefinition ColStar(double star, double minWidth)
        => new(star, GridUnitType.Star) { MinWidth = minWidth };

    public static RowDefinition RowFixed(double px) => new(px, GridUnitType.Pixel);
    public static ColumnDefinition ColFixed(double px) => new(px, GridUnitType.Pixel);

    public static ComboBox MakeCombo(IEnumerable<(string Label, string Tag)> items, double width = 180, int defaultIndex = 0)
    {
        var cb = new ComboBox { Width = width };
        foreach (var (label, tag) in items)
            cb.Items.Add(new ComboBoxItem { Content = label, Tag = tag });
        if (cb.Items.Count > 0)
            cb.SelectedIndex = Math.Clamp(defaultIndex, 0, cb.Items.Count - 1);
        return cb;
    }

    public static string GetComboTag(ComboBox cb, string fallback = "")
    {
        if (cb.SelectedItem is ComboBoxItem ci && ci.Tag != null)
            return ci.Tag.ToString() ?? fallback;
        return fallback;
    }

    public static void SelectComboTag(ComboBox cb, string? tag)
    {
        if (string.IsNullOrWhiteSpace(tag))
        {
            if (cb.SelectedIndex < 0 && cb.Items.Count > 0) cb.SelectedIndex = 0;
            return;
        }
        for (int i = 0; i < cb.Items.Count; i++)
        {
            if (cb.Items[i] is ComboBoxItem ci && string.Equals(ci.Tag?.ToString(), tag.Trim(), StringComparison.OrdinalIgnoreCase))
            {
                cb.SelectedIndex = i;
                return;
            }
        }
        if (cb.SelectedIndex < 0 && cb.Items.Count > 0) cb.SelectedIndex = 0;
    }

    public static TextBox MakeSearch(string placeholder, double width = double.NaN,
        double height = UiScale.Control, string? shortcut = null, Button? action = null)
    {
        var box = MakeInput(placeholder, width);
        box.Classes.Add("terminal-search");
        box.Height = box.MinHeight = height;
        box.FontSize = height == UiScale.DenseRow ? UiScale.Caption : UiScale.Body;
        box.VerticalAlignment = VerticalAlignment.Center;
        Avalonia.Automation.AutomationProperties.SetName(box, placeholder);

        var lens = MakeIcon("IconSearch", UiScale.Heading, Brushes.Transparent, 1.9);
        if (lens.Child is Path glyph)
        {
            glyph.ClearValue(Shape.FillProperty);
            glyph.Classes.Add("search-lens");
        }
        lens.Margin = new Thickness(UiScale.Gap, 0, UiScale.Unit, 0);
        lens.VerticalAlignment = VerticalAlignment.Center;
        lens.IsHitTestVisible = false;
        box.InnerLeftContent = lens;
        box.GotFocus += (_, _) => MotionEngine.PlayIconMicroAnimation(lens, "search");

        var right = new StackPanel { Orientation = Orientation.Horizontal, VerticalAlignment = VerticalAlignment.Center,
            Margin = new Thickness(0, 0, UiScale.Fine, 0) };
        var clear = new Button
        {
            Name = "ClearSearch", Classes = { "icon-btn" }, Content = MakeIcon("IconClose", UiScale.Label, thickness: 2),
            Width = UiScale.CompactControl, Height = UiScale.CompactControl, MinHeight = 0,
            IsVisible = false, Focusable = false,
        };
        ToolTip.SetTip(clear, "清空搜索");
        Avalonia.Automation.AutomationProperties.SetName(clear, "清空搜索");
        clear.Click += (_, _) => { box.Text = ""; box.Focus(); };
        right.Children.Add(clear);
        TextBlock? hint = null;
        if (shortcut != null)
        {
            hint = new TextBlock { Text = shortcut, Classes = { "caption", "mono" }, FontSize = UiScale.Micro,
                VerticalAlignment = VerticalAlignment.Center, Margin = new Thickness(UiScale.Gap, 0), IsHitTestVisible = false };
            right.Children.Add(hint);
        }
        if (action != null) right.Children.Add(action);
        box.InnerRightContent = right;
        box.TextChanging += (_, _) =>
        {
            clear.IsVisible = !string.IsNullOrEmpty(box.Text);
            if (hint != null) hint.IsVisible = !clear.IsVisible;
        };
        return box;
    }

    public static TextBox MakeInput(string placeholder = "", double width = double.NaN, bool isPassword = false, bool mono = false)
    {
        var tb = new TextBox
        {
            Watermark = placeholder,
            PasswordChar = isPassword ? '●' : '\0',
        };
        if (!double.IsNaN(width) && width > 0)
        {
            tb.Width = width;
        }
        else
        {
            tb.HorizontalAlignment = HorizontalAlignment.Stretch;
            tb.MinWidth = 0;
        }
        if (mono) tb.Bind(TextBox.FontFamilyProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("FontMono"));
        return tb;
    }

    public static ToggleSwitch MakeToggle(string onText = "开启", string offText = "关闭", bool isChecked = false) =>
        new()
        {
            OnContent = onText,
            OffContent = offText,
            IsChecked = isChecked,
            VerticalAlignment = VerticalAlignment.Center,
        };

    public static StackPanel FieldGroup(string label, Control input, double bottomMargin = 8)
    {
        if (input is TextBox tb && double.IsNaN(tb.Width))
            tb.HorizontalAlignment = HorizontalAlignment.Stretch;
        var sp = new StackPanel { Margin = new Thickness(0, 0, 0, bottomMargin), HorizontalAlignment = HorizontalAlignment.Stretch };
        var lbl = new TextBlock { Text = label, FontSize = UiScale.Caption, Margin = new Thickness(0, 0, 0, 5), TextTrimming = TextTrimming.CharacterEllipsis };
        lbl.Bind(TextBlock.ForegroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("TextSecondaryBrush"));
        sp.Children.Add(lbl);
        sp.Children.Add(input);
        return sp;
    }

    /// <summary>现代机构设置参数瓷砖卡片：清晰中文标题 + 右上角单位/范围胶囊 + 白话一行说明 + 全宽拉齐输入框。</summary>
    public static Border ParamTile(string title, string unitHint, string description, Control input)
    {
        input.HorizontalAlignment = HorizontalAlignment.Stretch;
        if (input is TextBox tb)
        {
            tb.Width = double.NaN;
            tb.MinHeight = UiScale.Control;
            tb.Padding = new Thickness(10, 5);
        }

        var hdr = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), Margin = new Thickness(0, 0, 0, 3) };
        var titleTb = new TextBlock
        {
            Text = title,
            FontSize = UiScale.Body,
            FontWeight = FontWeight.SemiBold,
            VerticalAlignment = VerticalAlignment.Center,
            TextTrimming = TextTrimming.CharacterEllipsis,
        };
        Grid.SetColumn(titleTb, 0);
        hdr.Children.Add(titleTb);

        if (!string.IsNullOrWhiteSpace(unitHint))
        {
            var pill = new Border
            {
                CornerRadius = UiScale.Small,
                Padding = new Thickness(6, 1.5),
                VerticalAlignment = VerticalAlignment.Center,
                Margin = new Thickness(6, 0, 0, 0),
                Child = new TextBlock { Text = unitHint, FontSize = UiScale.Micro, Classes = { "caption", "mono" } },
            };
            pill.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceElevatedBrush"));
            Grid.SetColumn(pill, 1);
            hdr.Children.Add(pill);
        }

        var sp = new StackPanel { Spacing = UiScale.Unit };
        sp.Children.Add(hdr);
        if (!string.IsNullOrWhiteSpace(description))
        {
            sp.Children.Add(new TextBlock
            {
                Text = description,
                FontSize = UiScale.Micro,
                Classes = { "caption" },
                TextWrapping = TextWrapping.Wrap,
                Margin = new Thickness(0, 0, 0, 3),
            });
        }
        sp.Children.Add(input);

        var card = new Border
        {
            CornerRadius = UiScale.Medium,
            BorderThickness = new Thickness(1),
            Padding = new Thickness(11, 9),
            Child = sp,
        };
        card.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceBarBrush"));
        card.Bind(Border.BorderBrushProperty, DynRes("BorderGroupBrush"));
        return card;
    }

    public static Border Badge(string text, out TextBlock label, string fgHex = "#60A5FA", string bgHex = "#2260A5FA")
    {
        label = new TextBlock
        {
            Text = text,
            FontSize = UiScale.Micro,
            FontWeight = FontWeight.Medium,
            Foreground = new SolidColorBrush(Color.Parse(fgHex)),
        };
        return new Border
        {
            CornerRadius = UiScale.Small,
            Padding = new Thickness(7, 2),
            Background = new SolidColorBrush(Color.Parse(bgHex)),
            VerticalAlignment = VerticalAlignment.Center,
            Child = label,
        };
    }

    /// <summary>保留开关语义，用同一套按钮主题显示指标状态。</summary>
    public static ToggleButton IndicatorChip(string label, string dotHex, bool isChecked, Action<bool> onChanged)
    {
        var dot = new Border
        {
            Width = UiScale.Unit * 3,
            Height = UiScale.Fine,
            Background = new SolidColorBrush(Color.Parse(dotHex)),
            VerticalAlignment = VerticalAlignment.Center,
            Margin = new Thickness(0, 0, UiScale.Unit, 0),
        };
        var txt = new TextBlock { Text = label, FontSize = UiScale.Caption, VerticalAlignment = VerticalAlignment.Center };
        var row = new StackPanel { Orientation = Orientation.Horizontal, VerticalAlignment = VerticalAlignment.Center };
        row.Children.Add(dot);
        row.Children.Add(txt);

        var btn = new ToggleButton
        {
            Content = row,
            IsChecked = isChecked,
            Theme = Application.Current?.FindResource(typeof(Button)) as Avalonia.Styling.ControlTheme,
            CornerRadius = UiScale.Medium,
            Padding = UiScale.SegmentPadding,
            BorderThickness = default, Height = UiScale.DenseRow, MinHeight = 0,
            Cursor = new Cursor(StandardCursorType.Hand),
        };
        void SyncStyle()
        {
            bool on = btn.IsChecked == true;
            dot.Opacity = on ? 1 : .28;
            txt.Foreground = UiFactory.ResBrush(on ? "TextPrimaryBrush" : "TextMutedBrush");
            btn.Background = Brushes.Transparent;
        }
        SyncStyle();
        btn.IsCheckedChanged += (_, _) =>
        {
            SyncStyle();
            if (System.Windows.Forms.SystemInformation.IsMenuAnimationEnabled) MotionEngine.PlayTactileSpring(btn);
            onChanged(btn.IsChecked == true);
        };
        return btn;
    }

    /// <summary>Win11 Bento 悬浮圆角玻璃面板（无右侧头控件便捷重载）。</summary>
    public static Border BentoPane(string title, Control body) => BentoPane(title, null, body);

    /// <summary>标题和正文共用卡片底色。</summary>
    public static Border BentoPane(string title, Control? rightCtrl, Control body)
    {
        var g = new Grid { RowDefinitions = new RowDefinitions($"{UiScale.Tab},*") };
        var hg = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), VerticalAlignment = VerticalAlignment.Center };
        var t = new TextBlock { Text = title, FontSize = UiScale.Label, TextTrimming = TextTrimming.CharacterEllipsis, Margin = new Thickness(0, 0, UiScale.Gap, 0), FontWeight = FontWeight.SemiBold, VerticalAlignment = VerticalAlignment.Center };
        ToolTip.SetTip(t, title);
        Grid.SetColumn(t, 0);
        hg.Children.Add(t);
        if (rightCtrl != null)
        {
            rightCtrl.VerticalAlignment = VerticalAlignment.Center;
            Grid.SetColumn(rightCtrl, 1);
            hg.Children.Add(rightCtrl);
        }
        var hdr = new Border { Classes = { "pane-header" }, Child = hg };
        Grid.SetRow(hdr, 0);
        Grid.SetRow(body, 1);
        g.Children.Add(hdr);
        g.Children.Add(body);
        return new Border { Classes = { "bento-pane" }, Child = g };
    }

    /// <summary>隐形优雅水平拖拽缝（内置严格 [22%, 78%] 比例边界与最小宽度硬锁，防拉爆或挤没）。</summary>
    public static GridSplitter BentoSplitCol(double width = 8)
    {
        var sp = new GridSplitter { Width = width, ResizeDirection = GridResizeDirection.Columns, Classes = { "bento-split" } };
        AttachSplitterBounds(sp, isHorizontal: true);
        return sp;
    }

    /// <summary>隐形优雅垂直拖拽缝（内置严格 [22%, 78%] 比例边界与最小高度硬锁，防拉爆或挤没）。</summary>
    public static GridSplitter BentoSplitRow(double height = 8)
    {
        var sp = new GridSplitter { Height = height, ResizeDirection = GridResizeDirection.Rows, Classes = { "bento-split-h" } };
        AttachSplitterBounds(sp, isHorizontal: false);
        return sp;
    }

    private static readonly System.Runtime.CompilerServices.ConditionalWeakTable<object, double[]> SplitterOrigBounds = new();

    private static (double Min, double Max) GetOrigColBounds(ColumnDefinition col)
    {
        var arr = SplitterOrigBounds.GetValue(col, c =>
        {
            var cd = (ColumnDefinition)c;
            return [cd.MinWidth > 0 ? cd.MinWidth : 180, double.IsFinite(cd.MaxWidth) && cd.MaxWidth > 0 ? cd.MaxWidth : double.PositiveInfinity];
        });
        return (arr[0], arr[1]);
    }

    private static (double Min, double Max) GetOrigRowBounds(RowDefinition row)
    {
        var arr = SplitterOrigBounds.GetValue(row, r =>
        {
            var rd = (RowDefinition)r;
            return [rd.MinHeight > 0 ? rd.MinHeight : 140, double.IsFinite(rd.MaxHeight) && rd.MaxHeight > 0 ? rd.MaxHeight : double.PositiveInfinity];
        });
        return (arr[0], arr[1]);
    }

    private static void AttachSplitterBounds(GridSplitter sp, bool isHorizontal)
    {
        bool applying = false;
        void ApplyBounds()
        {
            if (applying || sp.Parent is not Grid g) return;
            applying = true;
            try
            {
                if (isHorizontal)
                {
                    int idx = Grid.GetColumn(sp);
                    if (idx <= 0 || idx >= g.ColumnDefinitions.Count - 1) return;
                    var a = g.ColumnDefinitions[idx - 1];
                    var b = g.ColumnDefinitions[idx + 1];
                    var (origMinA, origMaxA) = GetOrigColBounds(a);
                    var (origMinB, origMaxB) = GetOrigColBounds(b);
                    double avail = g.Bounds.Width;
                    if (avail <= 200) return;
                    double otherW = 0;
                    for (int i = 0; i < g.ColumnDefinitions.Count; i++)
                    {
                        if (i == idx - 1 || i == idx + 1) continue;
                        otherW += g.ColumnDefinitions[i].ActualWidth > 0
                            ? g.ColumnDefinitions[i].ActualWidth
                            : (g.ColumnDefinitions[i].Width.IsAbsolute ? g.ColumnDefinitions[i].Width.Value : 0);
                    }
                    double pairTotal = Math.Max(360, avail - otherW);
                    if (a.Width.IsStar && b.Width.IsStar)
                    {
                        double minA = Math.Min(pairTotal * 0.42, Math.Max(origMinA, pairTotal * 0.22));
                        double minB = Math.Min(pairTotal * 0.42, Math.Max(origMinB, pairTotal * 0.22));
                        if (Math.Abs(a.MinWidth - minA) > 0.5) a.MinWidth = minA;
                        if (Math.Abs(b.MinWidth - minB) > 0.5) b.MinWidth = minB;
                        // 三栏双 Splitter 共享列不写死窄 MaxWidth，依靠两侧硬性 MinWidth 自然封顶（永不互相锁死）
                        bool multiSplit = g.ColumnDefinitions.Count > 3;
                        if (!multiSplit)
                        {
                            double maxA = Math.Min(origMaxA, Math.Max(minA + 40, pairTotal - minB));
                            double maxB = Math.Min(origMaxB, Math.Max(minB + 40, pairTotal - minA));
                            if (Math.Abs(a.MaxWidth - maxA) > 0.5) a.MaxWidth = maxA;
                            if (Math.Abs(b.MaxWidth - maxB) > 0.5) b.MaxWidth = maxB;
                        }
                    }
                    else
                    {
                        double minA = Math.Max(140, origMinA);
                        double minB = Math.Max(140, origMinB);
                        if (Math.Abs(a.MinWidth - minA) > 0.5) a.MinWidth = minA;
                        if (Math.Abs(b.MinWidth - minB) > 0.5) b.MinWidth = minB;
                        if (a.Width.IsAbsolute)
                        {
                            double maxA = Math.Min(origMaxA, Math.Max(minA + 40, avail * 0.45));
                            if (Math.Abs(a.MaxWidth - maxA) > 0.5) a.MaxWidth = maxA;
                        }
                        if (b.Width.IsAbsolute)
                        {
                            double maxB = Math.Min(origMaxB, Math.Max(minB + 40, avail * 0.45));
                            if (Math.Abs(b.MaxWidth - maxB) > 0.5) b.MaxWidth = maxB;
                        }
                    }
                }
                else
                {
                    int idx = Grid.GetRow(sp);
                    if (idx <= 0 || idx >= g.RowDefinitions.Count - 1) return;
                    var a = g.RowDefinitions[idx - 1];
                    var b = g.RowDefinitions[idx + 1];
                    var (origMinA, origMaxA) = GetOrigRowBounds(a);
                    var (origMinB, origMaxB) = GetOrigRowBounds(b);
                    double avail = g.Bounds.Height;
                    if (avail <= 200) return;
                    double otherH = 0;
                    for (int i = 0; i < g.RowDefinitions.Count; i++)
                    {
                        if (i == idx - 1 || i == idx + 1) continue;
                        otherH += g.RowDefinitions[i].ActualHeight > 0
                            ? g.RowDefinitions[i].ActualHeight
                            : (g.RowDefinitions[i].Height.IsAbsolute ? g.RowDefinitions[i].Height.Value : 0);
                    }
                    double pairTotal = Math.Max(280, avail - otherH);
                    if (a.Height.IsStar && b.Height.IsStar)
                    {
                        double minA = Math.Min(pairTotal * 0.42, Math.Max(origMinA, pairTotal * 0.22));
                        double minB = Math.Min(pairTotal * 0.42, Math.Max(origMinB, pairTotal * 0.22));
                        if (Math.Abs(a.MinHeight - minA) > 0.5) a.MinHeight = minA;
                        if (Math.Abs(b.MinHeight - minB) > 0.5) b.MinHeight = minB;
                        bool multiSplit = g.RowDefinitions.Count > 3;
                        if (!multiSplit)
                        {
                            double maxA = Math.Min(origMaxA, Math.Max(minA + 40, pairTotal - minB));
                            double maxB = Math.Min(origMaxB, Math.Max(minB + 40, pairTotal - minA));
                            if (Math.Abs(a.MaxHeight - maxA) > 0.5) a.MaxHeight = maxA;
                            if (Math.Abs(b.MaxHeight - maxB) > 0.5) b.MaxHeight = maxB;
                        }
                    }
                    else
                    {
                        double minA = Math.Max(110, origMinA);
                        double minB = Math.Max(110, origMinB);
                        if (Math.Abs(a.MinHeight - minA) > 0.5) a.MinHeight = minA;
                        if (Math.Abs(b.MinHeight - minB) > 0.5) b.MinHeight = minB;
                        if (a.Height.IsAbsolute)
                        {
                            double maxA = Math.Min(origMaxA, Math.Max(minA + 40, avail * 0.50));
                            if (Math.Abs(a.MaxHeight - maxA) > 0.5) a.MaxHeight = maxA;
                        }
                        if (b.Height.IsAbsolute)
                        {
                            double maxB = Math.Min(origMaxB, Math.Max(minB + 40, avail * 0.50));
                            if (Math.Abs(b.MaxHeight - maxB) > 0.5) b.MaxHeight = maxB;
                        }
                    }
                }
            }
            finally
            {
                applying = false;
            }
        }

        Grid? boundGrid = null;
        void OnGridPropChanged(object? _, AvaloniaPropertyChangedEventArgs e)
        {
            if (e.Property == Visual.BoundsProperty) ApplyBounds();
        }

        sp.AttachedToVisualTree += (_, _) =>
        {
            if (boundGrid != null) boundGrid.PropertyChanged -= OnGridPropChanged;
            if (sp.Parent is Grid g)
            {
                boundGrid = g;
                g.PropertyChanged += OnGridPropChanged;
            }
            ApplyBounds();
        };
        sp.DetachedFromVisualTree += (_, _) =>
        {
            if (boundGrid != null)
            {
                boundGrid.PropertyChanged -= OnGridPropChanged;
                boundGrid = null;
            }
        };
        sp.DragDelta += (_, _) => ApplyBounds();
        sp.DragCompleted += (_, _) => ApplyBounds();
    }

    // 保留页签、筛选和风险操作自己的键盘顺序，外层统一处理工具区的材质和留白。
    public static Border CommandBar(Control content) => new()
    {
        Classes = { "toolbar" }, Padding = new Thickness(0, 0, UiScale.Inset, 0), Child = content,
    };

    // 宽屏把持续监看的指标放在侧边，为表格和图表腾出整行高度。
    public static Grid MonitorLayout(Control body, params Border[] metrics)
    {
        var summary = new Avalonia.Controls.Primitives.UniformGrid { Rows = 1, Columns = metrics.Length };
        var panel = new Border { Classes = { "bento-pane" }, Child = summary };
        var grid = new Grid
        {
            RowDefinitions = new RowDefinitions("Auto,*"), ColumnDefinitions = new ColumnDefinitions("*,Auto"),
            Children = { body, panel },
        };
        foreach (var metric in metrics)
        {
            metric.Bind(Border.BorderBrushProperty, DynRes("PaneOutlineBrush"));
            summary.Children.Add(metric);
        }
        void Arrange(bool side)
        {
            summary.Rows = side ? metrics.Length : 1;
            summary.VerticalAlignment = side ? VerticalAlignment.Top : VerticalAlignment.Stretch;
            summary.Columns = side ? 1 : metrics.Length;
            panel.Width = side ? UiScale.Navigation : double.NaN;
            panel.Margin = side ? new Thickness(UiScale.Gap, 0, 0, 0) : new Thickness(0, 0, 0, UiScale.Gap);
            Grid.SetColumn(panel, side ? 1 : 0);
            Grid.SetRowSpan(panel, side ? 2 : 1);
            Grid.SetRow(body, 1);
            for (int i = 0; i < metrics.Length; i++)
            {
                var cell = metrics[i];
                cell.VerticalAlignment = side ? VerticalAlignment.Stretch : VerticalAlignment.Center;
                if (cell.Child is StackPanel stack && stack.Children.LastOrDefault() is TextBlock note)
                {
                    cell.Padding = new Thickness(UiScale.Section, side ? UiScale.Inset : UiScale.Gap);
                    note.TextWrapping = side ? TextWrapping.Wrap : TextWrapping.NoWrap;
                }
                cell.BorderThickness = i == 0 ? default : side ? new Thickness(0, 1, 0, 0) : new Thickness(1, 0, 0, 0);
            }
        }
        Arrange(false);
        grid.SizeChanged += (_, e) =>
        {
            bool side = e.NewSize.Width >= UiScale.Wide && e.NewSize.Height >= UiScale.Compact;
            if (side != (summary.Columns == 1)) Arrange(side);
        };
        return grid;
    }

    public static Border KpiStrip(params Border[] cells)
    {
        var row = new Grid();
        foreach (var cell in cells)
        {
            int index = row.ColumnDefinitions.Count;
            Grid.SetColumn(cell, index);
            row.ColumnDefinitions.Add(ColStar(1, 0));
            row.Children.Add(cell);
            if (index == 0) continue;
            var divider = new Border
            {
                Width = 1, HorizontalAlignment = HorizontalAlignment.Left, Margin = new Thickness(0, UiScale.Inset),
                IsHitTestVisible = false, [!Border.BackgroundProperty] = DynRes("PaneOutlineBrush"),
            };
            Grid.SetColumn(divider, index);
            row.Children.Add(divider);
        }
        return new Border { Classes = { "bento-pane" }, Child = row };
    }

    public static Border KpiGlassCard(string label, TextBlock valueTxt, TextBlock? subTxt = null)
    {
        var sp = new StackPanel { Spacing = UiScale.Unit };
        sp.Children.Add(new TextBlock { Text = label, FontSize = UiScale.Caption, Classes = { "caption" } });
        sp.Children.Add(valueTxt);
        if (subTxt != null) sp.Children.Add(subTxt);
        return new Border { Padding = new Thickness(UiScale.Section, UiScale.Gap), Child = sp };
    }

    /// <summary>居中磨砂玻璃加载遮罩（纯净圆角卡片 + 点阵加载，无流光描边）。</summary>
    public static Border MakeLoaderOverlay(out TextBlock labelTxt)
    {
        labelTxt = new TextBlock { Text = "引擎计算中…", FontSize = UiScale.Body, FontWeight = FontWeight.Medium, HorizontalAlignment = HorizontalAlignment.Center };
        var progress = new StackPanel
        {
            Orientation = Orientation.Horizontal, Spacing = UiScale.Gap,
            Children = { new PrismQuantDesktop.Controls.ActivityIndicator(), labelTxt },
        };
        return new Border
        {
            IsVisible = false, IsHitTestVisible = false, ZIndex = 45, Child = progress,
            HorizontalAlignment = HorizontalAlignment.Center, VerticalAlignment = VerticalAlignment.Top,
            Margin = UiScale.PanelPadding, Padding = UiScale.FieldPadding, CornerRadius = UiScale.Medium,
            [!Border.BackgroundProperty] = DynRes("SurfacePanelBrush"),
        };
    }

    private static Flyout? _activeActionFlyout;
    internal static void HideActionFlyout()
    {
        var active = _activeActionFlyout;
        _activeActionFlyout = null;
        active?.Hide();
    }

    /// <summary>
    /// Win11 Fluent 毛玻璃操作弹出菜单（基于 Avalonia Flyout + 下一帧调度，
    /// 彻底规避 ContextMenu 跨控件异常与 Button.Click 同帧 LightDismiss 秒关，100% 必弹）。
    /// </summary>
    public static void ShowActionFlyout(
        Control anchor,
        IReadOnlyList<ActionMenuItem> items,
        PlacementMode placement = PlacementMode.BottomEdgeAlignedRight,
        bool showAtPointer = false)
    {
        if (items.Count == 0) return;

        HideActionFlyout();

        var stack = new StackPanel { Spacing = UiScale.Fine, MinWidth = 176 };
        Flyout? flyout = null;

        foreach (var item in items)
        {
            if (item.IsSeparator)
            {
                var sep = new Border { Height = 1, Margin = new Thickness(6, 3) };
                sep.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));
                stack.Children.Add(sep);
                continue;
            }

            var lbl = new TextBlock
            {
                Text = LocaleService.Tr(item.Label),
                FontSize = UiScale.Caption,
                VerticalAlignment = VerticalAlignment.Center,
            };
            if (item.IsDanger)
                lbl.Bind(TextBlock.ForegroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("LossBrush"));

            var btn = new Button
            {
                Content = lbl,
                Classes = { "ghost" },
                HorizontalAlignment = HorizontalAlignment.Stretch,
                HorizontalContentAlignment = HorizontalAlignment.Left,
                Padding = new Thickness(10, 6),
                CornerRadius = UiScale.Medium,
                BorderThickness = new Thickness(0),
                Cursor = new Cursor(StandardCursorType.Hand),
            };
            var act = item.OnClick;
            btn.Click += (_, e) =>
            {
                e.Handled = true;
                try { flyout?.Hide(); } catch { }
                if (act != null)
                    Dispatcher.UIThread.Post(act);
            };
            stack.Children.Add(btn);
        }

        var surface = new Border
        {
            CornerRadius = UiScale.Dialog,
            BorderThickness = new Thickness(0),
            Padding = UiScale.CompactPadding,
            Child = stack,
        };
        surface.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfacePopupGlassBrush"));

        var presenterTheme = new Avalonia.Styling.ControlTheme(typeof(FlyoutPresenter))
        {
            Setters =
            {
                new Avalonia.Styling.Setter(TemplatedControl.PaddingProperty, new Thickness(0)),
                new Avalonia.Styling.Setter(TemplatedControl.BackgroundProperty, Brushes.Transparent),
                new Avalonia.Styling.Setter(TemplatedControl.BorderThicknessProperty, new Thickness(0)),
                new Avalonia.Styling.Setter(TemplatedControl.CornerRadiusProperty, UiScale.Medium),
            }
        };

        flyout = new Flyout
        {
            Placement = placement,
            VerticalOffset = showAtPointer ? 0 : UiScale.Unit,
            ShowMode = FlyoutShowMode.Standard,
            FlyoutPresenterTheme = presenterTheme,
            Content = surface,
        };
        _activeActionFlyout = flyout;
        flyout.Opened += (_, _) =>
        {
            NativeWindowChrome.ApplyWin11PopupAcrylic(surface);
        };
        flyout.Closed += (_, _) =>
        {
            if (ReferenceEquals(_activeActionFlyout, flyout))
                _activeActionFlyout = null;
        };

        // 延迟到当前 PointerPressed/Released 冒泡链结束后立即弹出，彻底杜绝 LightDismiss 同帧秒关
        Dispatcher.UIThread.Post(() =>
        {
            try
            {
                if (anchor.IsEffectivelyVisible && ReferenceEquals(_activeActionFlyout, flyout))
                    flyout.ShowAt(anchor, showAtPointer);
            }
            catch { }
        }, DispatcherPriority.Input);
    }
}
