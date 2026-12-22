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

    /// <summary>创建 24x24 纯矢量线条图标（Skia 硬件抗锯齿）。</summary>
    public static Viewbox MakeIcon(string iconKey, double size = 16, IBrush? stroke = null, double thickness = 1.65)
    {
        var path = new Path
        {
            Data = ResGeom(iconKey),
            StrokeThickness = thickness,
            StrokeLineCap = PenLineCap.Round,
            StrokeJoin = PenLineJoin.Round,
            Width = 24,
            Height = 24,
        };
        if (stroke != null)
            path.Stroke = stroke;
        else
            path.Bind(Shape.StrokeProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("TextSecondaryBrush"));

        return new Viewbox
        {
            Width = size,
            Height = size,
            Stretch = Stretch.Uniform,
            Child = path,
        };
    }

    /// <summary>创建官方超椭圆三棱镜矢量 Logo（与 app.ico 100% 像素级统一）。</summary>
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
            FontSize = 11.5,
            TextWrapping = TextWrapping.Wrap,
            Margin = new Thickness(0, 2, 0, 0),
        };
        sub.Bind(TextBlock.ForegroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("TextSecondaryBrush"));
        subtitleRef = sub;

        var titleTb = new TextBlock
        {
            Text = title,
            FontSize = 13.5,
            FontWeight = FontWeight.Normal,
        };

        var headerStack = new StackPanel { VerticalAlignment = VerticalAlignment.Center };
        headerStack.Children.Add(titleTb);
        if (!string.IsNullOrEmpty(subtitle)) headerStack.Children.Add(sub);

        var grid = new Grid
        {
            ColumnDefinitions = new ColumnDefinitions("Auto,*,Auto"),
        };
        var icon = MakeIcon(iconKey, 18);
        icon.Margin = new Thickness(0, 0, 14, 0);
        icon.VerticalAlignment = VerticalAlignment.Center;
        Grid.SetColumn(icon, 0);

        headerStack.Margin = new Thickness(0, 0, 14, 0);
        Grid.SetColumn(headerStack, 1);

        rightContent.VerticalAlignment = VerticalAlignment.Center;
        rightContent.HorizontalAlignment = HorizontalAlignment.Right;
        Grid.SetColumn(rightContent, 2);

        grid.Children.Add(icon);
        grid.Children.Add(headerStack);
        grid.Children.Add(rightContent);

        var border = new Border
        {
            CornerRadius = new CornerRadius(8),
            BorderThickness = new Thickness(1),
            Padding = new Thickness(16, 13),
            Margin = new Thickness(0, 0, 0, 8),
            Child = grid,
        };
        border.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceCardBrush"));
        border.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));
        return border;
    }

    public static Border SettingsCard(string iconKey, string title, string subtitle, Control rightContent)
        => SettingsCard(iconKey, title, subtitle, rightContent, out _);

    /// <summary>真 120fps 纯 GPU 折叠设置卡片（彻底替代 WPF-UI 卡顿 CardExpander）。</summary>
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
        var lbl = new TextBlock { Text = title, FontSize = 13.5, FontWeight = FontWeight.Normal, VerticalAlignment = VerticalAlignment.Center };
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
            CornerRadius = new CornerRadius(8),
            Padding = new Thickness(16, 13),
            HorizontalAlignment = HorizontalAlignment.Stretch,
            HorizontalContentAlignment = HorizontalAlignment.Stretch,
            Cursor = new Cursor(StandardCursorType.Hand),
        };

        var bodyWrap = new Border
        {
            BorderThickness = new Thickness(0, 1, 0, 0),
            Padding = new Thickness(16, 14),
            Child = bodyContent,
            IsVisible = isExpanded,
        };
        bodyWrap.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));

        bool expanded = isExpanded;
        hdrBtn.Click += (_, _) =>
        {
            expanded = !expanded;
            bodyWrap.IsVisible = expanded;
            chevronRot.Angle = expanded ? 180 : 0;
            if (expanded) MotionEngine.PlayFlyoutIn(bodyWrap, offsetY: -6);
        };

        var stack = new StackPanel();
        stack.Children.Add(hdrBtn);
        stack.Children.Add(bodyWrap);

        var card = new Border
        {
            CornerRadius = new CornerRadius(8),
            BorderThickness = new Thickness(1),
            Margin = new Thickness(0, 0, 0, 8),
            Child = stack,
        };
        card.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceCardBrush"));
        card.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));
        return card;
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
        var lbl = new TextBlock { Text = label, FontSize = 11.5, Margin = new Thickness(0, 0, 0, 5), TextTrimming = TextTrimming.CharacterEllipsis };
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
            tb.MinHeight = 32;
            tb.Padding = new Thickness(10, 5);
        }

        var hdr = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), Margin = new Thickness(0, 0, 0, 3) };
        var titleTb = new TextBlock
        {
            Text = title,
            FontSize = 12.5,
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
                CornerRadius = new CornerRadius(4),
                Padding = new Thickness(6, 1.5),
                VerticalAlignment = VerticalAlignment.Center,
                Margin = new Thickness(6, 0, 0, 0),
                Child = new TextBlock { Text = unitHint, FontSize = 10, Classes = { "caption", "mono" }, Tag = "keep_locale" },
            };
            pill.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceElevatedBrush"));
            Grid.SetColumn(pill, 1);
            hdr.Children.Add(pill);
        }

        var sp = new StackPanel { Spacing = 4 };
        sp.Children.Add(hdr);
        if (!string.IsNullOrWhiteSpace(description))
        {
            sp.Children.Add(new TextBlock
            {
                Text = description,
                FontSize = 10.5,
                Classes = { "caption" },
                TextWrapping = TextWrapping.Wrap,
                Margin = new Thickness(0, 0, 0, 3),
            });
        }
        sp.Children.Add(input);

        var card = new Border
        {
            CornerRadius = new CornerRadius(8),
            BorderThickness = new Thickness(1),
            Padding = new Thickness(11, 9),
            Child = sp,
        };
        card.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceSubtleBrush"));
        card.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));
        return card;
    }

    public static Border Badge(string text, out TextBlock label, string fgHex = "#60A5FA", string bgHex = "#2260A5FA")
    {
        label = new TextBlock
        {
            Text = text,
            FontSize = 10.5,
            FontWeight = FontWeight.Medium,
            Foreground = new SolidColorBrush(Color.Parse(fgHex)),
        };
        return new Border
        {
            CornerRadius = new CornerRadius(5),
            Padding = new Thickness(7, 2),
            Background = new SolidColorBrush(Color.Parse(bgHex)),
            VerticalAlignment = VerticalAlignment.Center,
            Child = label,
        };
    }

    /// <summary>现代金融指标胶囊开关（色点 + 文字，零老旧勾框）。</summary>
    public static ToggleButton IndicatorChip(string label, string dotHex, bool isChecked, Action<bool> onChanged)
    {
        var dot = new Ellipse
        {
            Width = 6,
            Height = 6,
            Fill = new SolidColorBrush(Color.Parse(dotHex)),
            VerticalAlignment = VerticalAlignment.Center,
            Margin = new Thickness(0, 0, 5, 0),
        };
        var txt = new TextBlock { Text = label, FontSize = 11.5, VerticalAlignment = VerticalAlignment.Center };
        var row = new StackPanel { Orientation = Orientation.Horizontal, VerticalAlignment = VerticalAlignment.Center };
        row.Children.Add(dot);
        row.Children.Add(txt);

        var btn = new ToggleButton
        {
            Content = row,
            IsChecked = isChecked,
            CornerRadius = new CornerRadius(12),
            Padding = new Thickness(8, 3),
            BorderThickness = new Thickness(1),
            Cursor = new Cursor(StandardCursorType.Hand),
        };
        void SyncStyle()
        {
            bool on = btn.IsChecked == true;
            btn.Opacity = on ? 1.0 : 0.58;
            btn.Bind(ToggleButton.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension(on ? "SurfaceElevatedBrush" : "SurfaceSubtleBrush"));
            btn.Bind(ToggleButton.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension(on ? "BorderHoverBrush" : "BorderSubtleBrush"));
        }
        SyncStyle();
        btn.IsCheckedChanged += (_, _) =>
        {
            SyncStyle();
            onChanged(btn.IsChecked == true);
        };
        return btn;
    }

    /// <summary>Win11 Bento 悬浮圆角玻璃面板（无右侧头控件便捷重载）。</summary>
    public static Border BentoPane(string title, Control body) => BentoPane(title, null, body);

    /// <summary>Win11 Bento 悬浮圆角玻璃面板（CornerRadius=10 · 极简顶头 · 零丑陋双层硬割线）。</summary>
    public static Border BentoPane(string title, Control? rightCtrl, Control body)
    {
        var g = new Grid { RowDefinitions = new RowDefinitions("34,*") };
        var hg = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), VerticalAlignment = VerticalAlignment.Center };
        var t = new TextBlock { Text = title, FontSize = 12, FontWeight = FontWeight.Medium, VerticalAlignment = VerticalAlignment.Center };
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

    /// <summary>现代 KPI 悬浮玻璃指标卡（纯净静态边框，零闪烁高光）。</summary>
    public static Border KpiGlassCard(string label, TextBlock valueTxt, TextBlock? subTxt = null)
    {
        var sp = new StackPanel { Spacing = 3 };
        sp.Children.Add(new TextBlock { Text = label, FontSize = 11, Classes = { "caption" } });
        sp.Children.Add(valueTxt);
        if (subTxt != null) sp.Children.Add(subTxt);
        return new Border { Classes = { "bento-pane" }, Padding = new Thickness(12, 9), Child = sp };
    }

    /// <summary>居中磨砂玻璃加载遮罩（纯净圆角卡片 + 点阵加载，无流光描边）。</summary>
    public static Border MakeLoaderOverlay(out TextBlock labelTxt)
    {
        labelTxt = new TextBlock { Text = "引擎计算中…", FontSize = 12.5, FontWeight = FontWeight.Medium, HorizontalAlignment = HorizontalAlignment.Center };
        var dotLoader = new PrismQuantDesktop.Controls.SkiaDotMatrixLoader { Width = 172, Height = 46, Margin = new Thickness(0, 8, 0, 0) };
        var cardStack = new StackPanel { HorizontalAlignment = HorizontalAlignment.Center, VerticalAlignment = VerticalAlignment.Center };
        cardStack.Children.Add(labelTxt);
        cardStack.Children.Add(dotLoader);

        var pill = new Border
        {
            CornerRadius = new CornerRadius(12),
            BorderThickness = new Thickness(1),
            Padding = new Thickness(24, 16),
            HorizontalAlignment = HorizontalAlignment.Center,
            VerticalAlignment = VerticalAlignment.Center,
            Child = cardStack,
        };
        pill.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceDialogBrush"));
        pill.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderStrongBrush"));

        return new Border
        {
            Background = new SolidColorBrush(Color.FromArgb(0x66, 0x0A, 0x0C, 0x10)),
            IsVisible = false,
            ZIndex = 45,
            Child = pill,
        };
    }

    private static Flyout? _activeActionFlyout;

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

        try { _activeActionFlyout?.Hide(); } catch { }

        var stack = new StackPanel { Spacing = 2, MinWidth = 176 };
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
                FontSize = 12,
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
                CornerRadius = new CornerRadius(6),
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
            CornerRadius = new CornerRadius(8),
            BorderThickness = new Thickness(0),
            Padding = new Thickness(5),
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
                new Avalonia.Styling.Setter(TemplatedControl.CornerRadiusProperty, new CornerRadius(10)),
            }
        };

        flyout = new Flyout
        {
            Placement = placement,
            ShowMode = FlyoutShowMode.Standard,
            FlyoutPresenterTheme = presenterTheme,
            Content = surface,
        };
        _activeActionFlyout = flyout;
        flyout.Opened += (_, _) =>
        {
            NativeWindowChrome.ApplyWin11PopupAcrylic(surface);
            MotionEngine.PlayDropdownPopupIn(surface);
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
                if (anchor.IsEffectivelyVisible)
                    flyout.ShowAt(anchor, showAtPointer);
            }
            catch { }
        }, DispatcherPriority.Input);
    }
}
