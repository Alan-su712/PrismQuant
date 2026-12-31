using System.Text;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Media;
using Avalonia.Media.Imaging;
using Avalonia.Styling;
using Avalonia.Threading;
using Avalonia.VisualTree;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Controls;

// 地轴竖直，正交投影只绘制朝向观察者的半球。经线越靠近轮廓，横向速度越慢。
internal sealed class NavigationGlobe : Control
{
    internal double Phase { get; set; } = 1;

    public override void Render(DrawingContext context)
    {
        var button = this.FindAncestorOfType<Button>();
        Draw(context, new Point(Bounds.Width / 2, Bounds.Height / 2), Phase, button?.Classes.Contains("current") == true);
    }

    internal static void Draw(DrawingContext context, Point center, double phase, bool selected)
    {
        double radius = UiScale.ItemIcon * 9.25 / 24 * (1 + .12 * Math.Sin(Math.PI * phase));
        var pen = new Pen(selected ? ThemeInk.AccentBlueTextBrush : ThemeInk.TextPrimaryBrush, UiScale.ItemIcon * 1.5 / 24);
        double x = center.X, y = center.Y;
        context.DrawEllipse(null, pen, center, radius, radius);
        double dy = radius / 3, dx = Math.Sqrt(radius * radius - dy * dy);
        context.DrawLine(pen, new Point(x - dx, y - dy), new Point(x + dx, y - dy));
        context.DrawLine(pen, new Point(x - dx, y + dy), new Point(x + dx, y + dy));

        var meridians = new StreamGeometry();
        using (var path = meridians.Open())
        {
            // 六条等间距经线，每次只投影可见的三条。以四分之一椭圆拼接南北两段。
            double offset = phase * 2 % 1;
            const double k = .5522847498;
            for (int i = 0; i < 3; i++)
            {
                double a = radius * Math.Sin((i + offset - 1.5) * Math.PI / 3);
                path.BeginFigure(new Point(x, y - radius), false);
                path.CubicBezierTo(new Point(x + k * a, y - radius), new Point(x + a, y - k * radius), new Point(x + a, y));
                path.CubicBezierTo(new Point(x + a, y + k * radius), new Point(x + k * a, y + radius), new Point(x, y + radius));
                path.EndFigure(false);
            }
        }
        context.DrawGeometry(null, pen, meridians);
    }
}

// 同一份布局给官方组件和系统无障碍树。键盘、滚动与提示仍由原生控件处理。
internal sealed class SaltRegion : Decorator
{
    private readonly Panel _items;
    private readonly string _kind;
    internal bool Vertical { get; set; }
    internal bool NativeGlyphs { get; init; }
    internal bool HasMovingIndicator { get; init; }
    private readonly Dictionary<Button, (string Icon, string Key)> _symbols = [];
    private readonly Dictionary<Button, double> _motion = [];
    private CancellationTokenSource? _pending;
    private Bitmap? _frame;
    private Size _frameSize;
    private Button? _animated;
    private double _phase = 1;
    private string? _request;
    private bool _queued;
    internal bool Ready => _frame != null;

    public SaltRegion(Panel items, string kind)
    {
        _kind = kind;
        _items = items;
        Child = items;
        ActualThemeVariantChanged += (_, _) => Refresh();
        AttachedToVisualTree += (_, _) => Refresh();
        DetachedFromVisualTree += (_, _) => Reset();
    }

    public void Clear()
    {
        _symbols.Clear();
        _motion.Clear();
        Reset();
    }

    private void Reset()
    {
        _pending?.Cancel();
        _pending?.Dispose();
        _pending = null;
        _request = null;
        SetFrame(null);
    }

    public void Bind(Button button, Action choose, string icon = "", string key = "")
    {
        _symbols.Add(button, (icon, key));
        button.FocusAdorner = null;
        button.PropertyChanged += (_, e) =>
        {
            if (e.Property == ContentControl.ContentProperty || e.Property == IsVisibleProperty) Refresh();
            if (e.Property == Button.IsPressedProperty) Animate(button);
        };
        button.PointerEntered += (_, _) => Animate(button);
        button.PointerExited += (_, _) => Animate(button);
        button.GotFocus += (_, _) => InvalidateVisual();
        button.LostFocus += (_, _) => InvalidateVisual();
        // 原生按钮同步处理鼠标、键盘和辅助技术，绘制回包不触发导航。
        button.Click += (_, _) => choose();
    }

    // 原生按钮在绘制完成后透明，直接移动可见字形，保持命中区和缓存坐标不变。
    internal bool Pulse(Button button)
    {
        if (!_symbols.TryGetValue(button, out var symbol)) return false;
        bool globe = symbol.Icon == "IconGlobe";
        if (!Ready && !globe) return false;
        if (_animated?.Content is Grid previous && previous.Children[0] is NavigationGlobe old)
        {
            old.Phase = 1;
            old.InvalidateVisual();
        }
        _animated = button;
        _ = MotionEngine.Transition(this, globe ? 500 : 470, p =>
        {
            _phase = p;
            if (globe)
            {
                // 还原帧时钟的线性时间，再用对称缓动，避免起步时经线过快。
                double t = 1 - Math.Cbrt(1 - p);
                _phase = t * t * (3 - 2 * t);
                if (button.Content is Grid row && row.Children[0] is NavigationGlobe native)
                {
                    native.Phase = _phase;
                    native.InvalidateVisual();
                }
            }
            InvalidateVisual();
        }, fromFirstFrame: true);
        return true;
    }

    private void Animate(Button button)
    {
        double start = _motion.GetValueOrDefault(button);
        double end = button.IsPressed ? -1 : button.IsPointerOver ? 1 : 0;
        _ = MotionEngine.Transition(button, Ready && MotionEngine.Enabled ? button.IsPressed ? 90 : 210 : 0, p =>
        {
            if (!_symbols.ContainsKey(button)) return;
            _motion[button] = Ready && MotionEngine.Enabled ? start + (end - start) * p : 0;
            InvalidateVisual();
        });
    }

    protected override Size ArrangeOverride(Size size)
    {
        if (Ready && size != _frameSize) Reset();
        var result = base.ArrangeOverride(size);
        Refresh();
        return result;
    }

    public void Refresh()
    {
        InvalidateVisual();
        if (_queued || !this.IsAttachedToVisualTree()) return;
        _queued = true;
        Dispatcher.UIThread.Post(UpdateFrame, DispatcherPriority.Loaded);
    }

    private IEnumerable<Control> VisibleItems() => _items.Children.Where(c => c.IsVisible &&
        (c is Button || c is Border { Child: TextBlock { IsVisible: true } }));

    private async void UpdateFrame()
    {
        _queued = false;
        // 研究台侧栏保持首帧的原生字形，避免异步位图替换后尺寸变化。
        if (NativeGlyphs || TopLevel.GetTopLevel(this) is not { } root || !SaltHost.Available) { Reset(); return; }
        double scale = root.RenderScaling;
        int Px(double x) => (int)Math.Round(scale * x);
        var requestedSize = Bounds.Size;
        int w = Px(Bounds.Width), h = Px(Bounds.Height);
        if (w < 1 || h < 1 || (long)w * h > 4_000_000) { Reset(); return; }
        int dark = ActualThemeVariant == ThemeVariant.Dark ? 1 : 0;
        // 上下两层分别保存普通和选中字形。切换时直接取用，不等待子进程。
        var header = FormattableString.Invariant($"{(Vertical ? "nav" : _kind)},{w},{2 * h},{scale},{dark}:{FontManagerService.CurrentFontPreset}");
        var message = new StringBuilder(header);
        foreach (var item in VisibleItems())
        {
            var point = item.TranslatePoint(default, this);
            if (point is not { } pos || item.Bounds.Width <= 0 || item.Bounds.Height <= 0) { Reset(); return; }
            string label, icon = "", key = "";
            if (item is Button b)
            {
                (icon, key) = _symbols[b];
                label = b.Content switch
                {
                    string text => text,
                    TextBlock caption => caption.Text ?? "",
                    StackPanel row when row.Children.LastOrDefault() is TextBlock labelBlock => labelBlock.Text ?? "",
                    _ => Avalonia.Automation.AutomationProperties.GetName(b) ?? "",
                };
                if (_kind == "nav" && b.Content is Grid { Children.Count: 3 } nav && !nav.Children[1].IsVisible) key = "";
                if (_kind == "tabs" && !Vertical) icon = "";
            }
            else label = ((TextBlock)((Border)item).Child!).Text ?? "";
            if (label.Length == 0) { Reset(); return; }
            string encoded = Convert.ToBase64String(Encoding.UTF8.GetBytes(label));
            string fields = $"{Px(item.Bounds.Width)},{Px(item.Bounds.Height)},{icon},{encoded},{key}";
            message.Append($"|{Px(pos.X)},{Px(pos.Y)},{fields},0");
            if (item is Button) message.Append($"|{Px(pos.X)},{Px(pos.Y) + h},{fields},1");
        }
        if (message.Length == header.Length) { Reset(); return; }
        string request = message.ToString();
        if (_request == request) return;
        _pending?.Cancel();
        _pending?.Dispose();
        SetFrame(null);
        _request = request;
        _pending = new();
        var token = _pending.Token;
        try
        {
            var reply = await Task.Run(() => SaltHost.Request(request, token), token);
            if (token.IsCancellationRequested) return;
            if (reply == null) { Reset(); return; }
            using var bytes = new MemoryStream(reply);
            var bitmap = new Bitmap(bytes);
            if (bitmap.PixelSize != new PixelSize(w, 2 * h)) { bitmap.Dispose(); Reset(); return; }
            _frameSize = requestedSize;
            SetFrame(bitmap);
        }
        catch (OperationCanceledException) when (token.IsCancellationRequested) { }
        catch (Exception ex) { if (token.IsCancellationRequested) return; Reset(); System.Diagnostics.Trace.TraceWarning("导航绘制失败。" + ex.GetType().Name); }
    }

    private void SetFrame(Bitmap? next)
    {
        if (next == _frame) return;
        _frame?.Dispose();
        _frame = next;
        _items.Opacity = Ready ? 0 : 1;
        InvalidateVisual();
    }

    // 只变换图标区域，文字、快捷键及整行命中范围保持原位。
    private void DrawSymbol(DrawingContext ctx, Bitmap image, Rect source, Rect row, Button button)
    {
        string icon = _symbols[button].Icon;
        bool compact = row.Width <= UiScale.Rail;
        double inset = UiScale.Gap;
        double width = compact ? row.Width : inset + UiScale.Group;
        double cut = source.Width * width / row.Width;
        if (!compact)
            ctx.DrawImage(image, new Rect(source.X + cut, source.Y, source.Width - cut, source.Height),
                new Rect(row.X + width, row.Y, row.Width - width, row.Height));
        double x = compact ? row.Center.X : row.X + inset + UiScale.ItemIcon / 2;
        double y = row.Center.Y, lift = Math.Sin(Math.PI * _phase), swing = Math.Sin(2 * Math.PI * _phase);
        if (icon == "IconGlobe")
        {
            NavigationGlobe.Draw(ctx, new Point(x, y), button == _animated && MotionEngine.Enabled ? _phase : 1,
                button.Classes.Contains("current"));
            return;
        }
        if (icon == "IconOrders")
        {
            for (int i = 0; i < 2; i++)
                ctx.DrawImage(image, new Rect(source.X, source.Y + i * source.Height / 2, cut, source.Height / 2),
                    new Rect(row.X + (1 - 2 * i) * UiScale.Unit * swing, row.Y + i * row.Height / 2, width, row.Height / 2));
            return;
        }
        double turn = icon switch
        {
            "IconSettings" or "IconSector" => 2 * Math.PI * _phase,
            "IconCrypto" or "IconResearch" or "IconBell" => .32 * swing,
            _ => 0
        };
        double zoom = 1 + (icon == "IconPrediction" ? .2 * swing : .12 * lift);
        double dx = icon == "IconCrypto" ? UiScale.Unit * swing : 0;
        double dy = turn == 0 ? -UiScale.Unit * lift : 0;
        using (ctx.PushTransform(Matrix.CreateTranslation(-x, -y) * Matrix.CreateScale(zoom, zoom) *
            Matrix.CreateRotation(turn) * Matrix.CreateTranslation(x + dx, y + dy)))
            ctx.DrawImage(image, new Rect(source.X, source.Y, cut, source.Height), new Rect(row.X, row.Y, width, row.Height));
    }

    public override void Render(DrawingContext context)
    {
        if (Bounds.Width <= 0 || Bounds.Height <= 0) return;
        double sx = (_frame?.Size.Width ?? 0) / Bounds.Width, sy = (_frame?.Size.Height ?? 0) / (2 * Bounds.Height);
        foreach (var item in VisibleItems())
        {
            if (item.TranslatePoint(default, this) is not { } p) continue;
            var rect = new Rect(p, item.Bounds.Size);
            bool keyboard = item is Button && item.Classes.Contains(":focus-visible");
            // 主题底色可能不透明，必须先铺底再画字形与指示线。
            if (keyboard || (Ready && item is Button button && (button.IsPointerOver || button.IsPressed)))
                context.DrawRectangle(keyboard || item is Button { IsPressed: true } ? ThemeInk.SurfaceSelectedBrush : ThemeInk.SurfaceHoverBrush,
                    null, rect, UiScale.PanelRadius, UiScale.PanelRadius);
            bool selected = item.Classes.Contains("current") ||
                item.Classes.Contains("apple-seg-active");
            var source = new Rect(p.X * sx, (p.Y + (selected ? Bounds.Height : 0)) * sy,
                rect.Width * sx, rect.Height * sy);
            var target = rect;
            if (item is Button key && _motion.TryGetValue(key, out var amount) && amount != 0 && MotionEngine.Enabled)
            {
                if (rect.Width <= UiScale.Rail || amount < 0)
                {
                    double zoom = 1 + amount * (rect.Width <= UiScale.Rail ? .10 : .04);
                    target = new Rect(rect.Center.X - rect.Width * zoom / 2, rect.Center.Y - rect.Height * zoom / 2,
                        rect.Width * zoom, rect.Height * zoom);
                }
                else target = rect.Translate(_kind == "tabs" && !Vertical || _kind == "dock"
                    ? new Vector(0, -amount) : new Vector(UiScale.Fine * amount, 0));
            }
            if (_frame != null && item is Button b && (_symbols[b].Icon == "IconGlobe" ||
                b == _animated && _phase < 1 && MotionEngine.Enabled))
                DrawSymbol(context, _frame, source, rect, b);
            else if (_frame != null) context.DrawImage(_frame, source, target);
            if (selected && _kind == "tabs" && !HasMovingIndicator && rect.Width > 2 * UiScale.Gap)
                context.FillRectangle(UiFactory.ResBrush("AccentBlueBrush"), new Rect(rect.X + UiScale.Gap,
                    rect.Bottom - UiScale.Fine, rect.Width - 2 * UiScale.Gap, UiScale.Fine));
            if (keyboard)
                context.DrawEllipse(ThemeInk.AccentBlueTextBrush, null,
                    new Point(rect.Left + UiScale.Gap, rect.Center.Y), UiScale.Fine, UiScale.Fine);
        }
    }
}
