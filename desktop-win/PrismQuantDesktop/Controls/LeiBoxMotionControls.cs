using System.Diagnostics;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Input;
using Avalonia.Media;
using Avalonia.Platform;
using Avalonia.Rendering.SceneGraph;
using Avalonia.Skia;
using Avalonia.Threading;
using PrismQuantDesktop.Services;
using SkiaSharp;

namespace PrismQuantDesktop.Controls;

public enum ThinkingOrbState
{
    Idle,
    Thinking,
    Searching,
    Success,
    Error,
}

/// <summary>
/// LeiBox 高级原生 Skia GPU 动效组件套件（100% 纯原生 C# Avalonia 11 + Skia 120fps，零 WebView/HTML 依赖，不可见自动休眠 0% GPU）：
/// 1. SkiaThinkingOrbControl — 源自 LeiBox `thinking-orb` (Design Reference: Rayan Selmi · dissolve, MIT)
/// 2. SkiaBorderBeamOverlay  — 源自 LeiBox `border-beam` (Design Reference: Jakub Antalik · Libraries.dev, MIT)
/// 3. SkiaDotMatrixLoader    — 源自 LeiBox `ai-generating` (20×20 双焦点呼吸点阵加载反馈)
/// 4. SkiaSlideToConfirmControl — 源自 LeiBox `liquid-glass-slide-to-confirm` (液态玻璃滑动确认执行器)
/// </summary>
public sealed class SkiaThinkingOrbControl : Control
{
    private const int ParticleCount = 180;
    private readonly float[] _baseX = new float[ParticleCount];
    private readonly float[] _baseY = new float[ParticleCount];
    private readonly float[] _baseZ = new float[ParticleCount];
    private readonly float[] _phase = new float[ParticleCount];

    private readonly Stopwatch _sw = Stopwatch.StartNew();
    private readonly DispatcherTimer _timer;
    private ThinkingOrbState _state = ThinkingOrbState.Idle;
    private Point? _pointer;
    private float _energy = 0.25f;

    public ThinkingOrbState State
    {
        get => _state;
        set { _state = value; InvalidateVisual(); }
    }

    public SkiaThinkingOrbControl()
    {
        ClipToBounds = false;
        // 黄金螺旋 3D 球面均匀采样（180 颗粒子）
        float goldenAngle = MathF.PI * (3f - MathF.Sqrt(5f));
        for (int i = 0; i < ParticleCount; i++)
        {
            float y = 1f - (i / (float)(ParticleCount - 1)) * 2f;
            float r = MathF.Sqrt(MathF.Max(0f, 1f - y * y));
            float theta = goldenAngle * i;
            _baseX[i] = MathF.Cos(theta) * r;
            _baseY[i] = y;
            _baseZ[i] = MathF.Sin(theta) * r;
            _phase[i] = (i * 0.6180339f) % 1f * MathF.PI * 2f;
        }

        PointerMoved += (_, e) => _pointer = e.GetPosition(this);
        PointerExited += (_, _) => _pointer = null;

        _timer = new DispatcherTimer(TimeSpan.FromMilliseconds(33), DispatcherPriority.Render, (_, _) =>
        {
            // 空闲 / 成功态 100ms（10fps 低频环境呼吸）；思考 / 搜索 / 报错态 33ms；不可见 / 失焦 / 最小化时 300ms 休眠零绘制
            int targetMs = _state is ThinkingOrbState.Thinking or ThinkingOrbState.Searching or ThinkingOrbState.Error ? 33 : 100;
            if (!MotionEngine.Enabled || _timer == null || !UiActivityGate.Pass(this, _timer, targetMs)) return;
            float targetEnergy = _state switch
            {
                ThinkingOrbState.Thinking => 1.0f,
                ThinkingOrbState.Searching => 0.85f,
                ThinkingOrbState.Success => 0.45f,
                ThinkingOrbState.Error => 0.95f,
                _ => 0.22f,
            };
            _energy += (targetEnergy - _energy) * 0.12f;
            InvalidateVisual();
        });
        AttachedToVisualTree += (_, _) => _timer.Start();
        DetachedFromVisualTree += (_, _) => _timer.Stop();
    }

    public override void Render(DrawingContext context)
    {
        base.Render(context);
        if (Bounds.Width < 12 || Bounds.Height < 12) return;
        context.Custom(new DrawOp(
            new Rect(0, 0, Bounds.Width, Bounds.Height),
            _baseX, _baseY, _baseZ, _phase,
            MotionEngine.Enabled ? (float)_sw.Elapsed.TotalSeconds : 0, _state, _energy, MotionEngine.Enabled ? _pointer : null));
    }

    private sealed class DrawOp(
        Rect bounds, float[] bx, float[] by, float[] bz, float[] phase,
        float t, ThinkingOrbState state, float energy, Point? pointer) : ICustomDrawOperation
    {
        public Rect Bounds => bounds;
        public void Dispose() { }
        public bool Equals(ICustomDrawOperation? other) => false;
        public bool HitTest(Point p) => bounds.Contains(p);

        public void Render(ImmediateDrawingContext context)
        {
            var lease = context.TryGetFeature<ISkiaSharpApiLeaseFeature>()?.Lease();
            if (lease == null) return;
            using var _ = lease;
            var c = lease.SkCanvas;

            float w = (float)bounds.Width, h = (float)bounds.Height;
            float cx = w * 0.5f, cy = h * 0.5f;
            float baseR = MathF.Min(w, h) * 0.38f;

            var (colA, colB) = state switch
            {
                ThinkingOrbState.Thinking => (new SKColor(0x38, 0xBD, 0xF8), new SKColor(0xA7, 0x8B, 0xFA)),
                ThinkingOrbState.Searching => (new SKColor(0x60, 0xA5, 0xFA), new SKColor(0x22, 0xD3, 0xEE)),
                ThinkingOrbState.Success => (new SKColor(0x22, 0xC5, 0x5E), new SKColor(0x34, 0xD3, 0x99)),
                ThinkingOrbState.Error => (new SKColor(0xEF, 0x44, 0x44), new SKColor(0xF9, 0x73, 0x16)),
                _ => (new SKColor(0x60, 0xA5, 0xFA), new SKColor(0x81, 0x8C, 0xF8)),
            };

            // 柔光核晕
            using var halo = new SKPaint { IsAntialias = true };
            halo.Shader = SKShader.CreateRadialGradient(
                new SKPoint(cx, cy), baseR * 1.35f,
                [colA.WithAlpha((byte)(34 + 30 * energy)), SKColors.Transparent],
                [0f, 1f], SKShaderTileMode.Clamp);
            c.DrawCircle(cx, cy, baseR * 1.35f, halo);

            // 搜索态雷达扩散波环
            if (state == ThinkingOrbState.Searching)
            {
                float ringP = (t * 0.85f) % 1f;
                using var rp = new SKPaint
                {
                    IsAntialias = true,
                    Style = SKPaintStyle.Stroke,
                    StrokeWidth = 1.2f,
                    Color = colB.WithAlpha((byte)((1f - ringP) * 165)),
                };
                c.DrawCircle(cx, cy, baseR * (0.5f + ringP * 0.85f), rp);
            }

            float rotY = t * (0.55f + 1.35f * energy);
            float rotX = MathF.Sin(t * 0.65f) * 0.35f;
            float cosY = MathF.Cos(rotY), sinY = MathF.Sin(rotY);
            float cosX = MathF.Cos(rotX), sinX = MathF.Sin(rotX);

            using var dotPaint = new SKPaint { IsAntialias = true, Style = SKPaintStyle.Fill };
            float dotScale = MathF.Max(1.0f, baseR / 22f);

            for (int i = 0; i < bx.Length; i++)
            {
                float px = bx[i], py = by[i], pz = bz[i];
                float morph = state switch
                {
                    ThinkingOrbState.Thinking => 1f + 0.16f * MathF.Sin(t * 4.2f + phase[i] + py * 3.5f),
                    ThinkingOrbState.Searching => 1f + 0.12f * MathF.Cos(t * 5.0f + MathF.Atan2(pz, px) * 2f),
                    ThinkingOrbState.Error => 1f + 0.15f * MathF.Sin(t * 14f + i),
                    _ => 1f + 0.05f * MathF.Sin(t * 2.1f + phase[i]),
                };
                px *= morph; py *= morph; pz *= morph;

                // 3D 旋转
                float x1 = px * cosY - pz * sinY;
                float z1 = px * sinY + pz * cosY;
                float y2 = py * cosX - z1 * sinX;
                float z2 = py * sinX + z1 * cosX;

                float depth = (z2 + 1.4f) / 2.4f; // 0.16 ~ 1.0
                float sx = cx + x1 * baseR;
                float sy = cy + y2 * baseR;

                // 鼠标指针物理避让排斥（还原 dissolve ThinkingOrb 交互手感）
                if (pointer.HasValue)
                {
                    float dx = sx - (float)pointer.Value.X;
                    float dy = sy - (float)pointer.Value.Y;
                    float d2 = dx * dx + dy * dy;
                    float repR = baseR * 0.85f;
                    if (d2 > 1f && d2 < repR * repR)
                    {
                        float d = MathF.Sqrt(d2);
                        float push = (1f - d / repR) * baseR * 0.36f;
                        sx += (dx / d) * push;
                        sy += (dy / d) * push;
                    }
                }

                float mix = Math.Clamp((py + 1f) * 0.5f, 0f, 1f);
                byte r = (byte)(colA.Red + (colB.Red - colA.Red) * mix);
                byte g = (byte)(colA.Green + (colB.Green - colA.Green) * mix);
                byte b = (byte)(colA.Blue + (colB.Blue - colA.Blue) * mix);
                byte a = (byte)Math.Clamp((depth * 235f) * (0.45f + 0.55f * energy), 32f, 250f);

                dotPaint.Color = new SKColor(r, g, b, a);
                c.DrawCircle(sx, sy, (0.75f + depth * 0.95f) * dotScale, dotPaint);
            }
        }
    }
}

/// <summary>
/// 已禁用流光描边（按用户要求全站移除，保留类签名以保持兼容，零定时器、零绘制开销）。
/// </summary>
public sealed class SkiaBorderBeamOverlay : Control
{
    public double CornerRadiusPx { get; set; } = 12;
    public double DurationSec { get; set; } = 4.2;
    public float StrokeWidth { get; set; } = 1.6f;
    public Color BeamStartColor { get; set; } = Color.Parse("#38BDF8");
    public Color BeamMidColor { get; set; } = Color.Parse("#818CF8");
    public Color BeamEndColor { get; set; } = Color.Parse("#C084FC");

    public SkiaBorderBeamOverlay()
    {
        IsHitTestVisible = false;
        IsVisible = false;
    }
}

/// <summary>
/// 源自 LeiBox `ai-generating`（点阵加载）：
/// 14 × 7 克制呼吸点阵围绕双利萨茹移动焦点柔和脉动，替代呆板进度条。
/// </summary>
public sealed class SkiaDotMatrixLoader : Control
{
    private readonly Stopwatch _sw = Stopwatch.StartNew();
    private readonly DispatcherTimer _timer;

    public int Cols { get; set; } = 16;
    public int Rows { get; set; } = 6;
    public Color AccentColor { get; set; } = Color.Parse("#60A5FA");

    public SkiaDotMatrixLoader()
    {
        Width = 176;
        Height = 56;
        _timer = new DispatcherTimer(TimeSpan.FromMilliseconds(33), DispatcherPriority.Render, (_, _) =>
        {
            if (!MotionEngine.Enabled || _timer == null || !UiActivityGate.Pass(this, _timer, 33)) return;
            InvalidateVisual();
        });
        AttachedToVisualTree += (_, _) => _timer.Start();
        DetachedFromVisualTree += (_, _) => _timer.Stop();
    }

    public override void Render(DrawingContext context)
    {
        base.Render(context);
        if (Bounds.Width < 20 || Bounds.Height < 12) return;
        context.Custom(new DrawOp(
            new Rect(0, 0, Bounds.Width, Bounds.Height),
            Cols, Rows, MotionEngine.Enabled ? (float)_sw.Elapsed.TotalSeconds : 0,
            new SKColor(AccentColor.R, AccentColor.G, AccentColor.B)));
    }

    private sealed class DrawOp(Rect bounds, int cols, int rows, float t, SKColor accent) : ICustomDrawOperation
    {
        public Rect Bounds => bounds;
        public void Dispose() { }
        public bool Equals(ICustomDrawOperation? other) => false;
        public bool HitTest(Point p) => false;

        public void Render(ImmediateDrawingContext context)
        {
            var lease = context.TryGetFeature<ISkiaSharpApiLeaseFeature>()?.Lease();
            if (lease == null) return;
            using var _ = lease;
            var c = lease.SkCanvas;

            float w = (float)bounds.Width, h = (float)bounds.Height;
            float dx = w / Math.Max(1, cols);
            float dy = h / Math.Max(1, rows);

            // 双移动焦点（利萨茹柔和轨道）
            float f1x = w * (0.5f + 0.36f * MathF.Sin(t * 1.9f));
            float f1y = h * (0.5f + 0.34f * MathF.Cos(t * 1.4f));
            float f2x = w * (0.5f + 0.34f * MathF.Cos(t * 1.3f + 1.2f));
            float f2y = h * (0.5f + 0.32f * MathF.Sin(t * 2.1f + 0.7f));
            float rad = MathF.Max(w, h) * 0.36f;

            using var paint = new SKPaint { IsAntialias = true, Style = SKPaintStyle.Fill };
            for (int r = 0; r < rows; r++)
            {
                float py = (r + 0.5f) * dy;
                for (int col = 0; col < cols; col++)
                {
                    float px = (col + 0.5f) * dx;
                    float dx1 = px - f1x, dy1 = py - f1y;
                    float dx2 = px - f2x, dy2 = py - f2y;
                    float g1 = MathF.Exp(-(dx1 * dx1 + dy1 * dy1) / (rad * rad * 0.45f));
                    float g2 = MathF.Exp(-(dx2 * dx2 + dy2 * dy2) / (rad * rad * 0.45f));
                    float intensity = Math.Clamp(0.14f + (g1 + g2) * 0.72f, 0.12f, 1.0f);

                    paint.Color = intensity > 0.78f
                        ? new SKColor(0xE0, 0xF2, 0xFE, (byte)(intensity * 245))
                        : accent.WithAlpha((byte)(intensity * 235));
                    c.DrawCircle(px, py, 1.25f + intensity * 1.55f, paint);
                }
            }
        }
    }
}

/// <summary>
/// 源自 LeiBox `liquid-glass-slide-to-confirm`（玻璃滑动确认）：
/// 按住液态玻璃滑块拖至终点即可触发关键高危操作（如急停/实盘解锁），半途松手弹性回弹，到位绽放确认高光。
/// </summary>
public sealed class SkiaSlideToConfirmControl : Control
{
    private readonly string _promptText;
    private readonly string _confirmedText;
    private readonly SKColor _accent;
    private bool _dragging;
    private bool _confirmed;
    private int _keyboardStep;
    private IPointer? _dragPointer;
    private double _dragStartX;
    private double _progress; // 0.0 -> 1.0
    private readonly DispatcherTimer _springTimer;

    public event Action? Confirmed;

    public SkiaSlideToConfirmControl(string promptText, string confirmedText, string accentHex = "#EF4444")
    {
        _promptText = promptText;
        _confirmedText = confirmedText;
        var col = Color.Parse(accentHex);
        _accent = new SKColor(col.R, col.G, col.B);
        Height = UiScale.Toolbar;
        ClipToBounds = true;
        Cursor = new Cursor(StandardCursorType.Hand);
        Focusable = true;
        Avalonia.Automation.AutomationProperties.SetName(this, promptText + "，也可按右方向键至末端再按回车");

        _springTimer = new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(16) };
        _springTimer.Tick += (_, _) =>
        {
            if (!IsEffectivelyVisible) { _springTimer.Stop(); return; }
            double target = _confirmed ? 1.0 : 0.0;
            _progress += (target - _progress) * 0.22;
            if (Math.Abs(target - _progress) < 0.005)
            {
                _progress = target;
                _springTimer.Stop();
            }
            InvalidateVisual();
        };
        DetachedFromVisualTree += (_, _) => Reset();
        LostFocus += (_, _) => { if (!_confirmed) Reset(); };
        PointerCaptureLost += (_, _) => { if (_dragging) Reset(); };
        KeyDown += (_, e) =>
        {
            if (_confirmed || _dragging || !IsEffectivelyEnabled) return;
            if (e.Key is Key.Right or Key.Left)
            {
                e.Handled = true;
                _springTimer.Stop();
                _keyboardStep = Math.Clamp(_keyboardStep + (e.Key == Key.Right ? 1 : -1), 0, 4);
                _progress = _keyboardStep * .25;
                InvalidateVisual();
            }
            else if (e.Key == Key.Enter && _keyboardStep == 4)
            {
                e.Handled = true;
                Confirm();
            }
        };

        PointerPressed += (_, e) =>
        {
            if (_confirmed || _dragging || !IsEffectivelyEnabled ||
                e.GetCurrentPoint(this).Properties.PointerUpdateKind != PointerUpdateKind.LeftButtonPressed) return;
            _dragStartX = e.GetPosition(this).X;
            if (_dragStartX > Bounds.Height) return;
            Focus();
            _dragPointer = e.Pointer;
            _dragging = true;
            _springTimer.Stop();
            _keyboardStep = 0;
            _progress = 0;
            e.Pointer.Capture(this);
            InvalidateVisual();
        };

        PointerMoved += (_, e) =>
        {
            if (!_dragging || _confirmed || e.Pointer != _dragPointer) return;
            double span = TrackSpan();
            if (span <= 1) return;
            double dx = e.GetPosition(this).X - _dragStartX;
            _progress = Math.Clamp(dx / span, 0.0, 1.0);
            InvalidateVisual();
        };

        PointerReleased += (_, e) =>
        {
            if (!_dragging || e.Pointer != _dragPointer || e.InitialPressMouseButton != MouseButton.Left ||
                e.GetCurrentPoint(this).Properties.PointerUpdateKind != PointerUpdateKind.LeftButtonReleased) return;
            var end = e.GetPosition(this);
            _dragging = false;
            _dragPointer = null;
            e.Pointer.Capture(null);
            if (IsEffectivelyEnabled && TrackSpan() > 1 && end.X - _dragStartX >= TrackSpan() * .86 &&
                new Rect(Bounds.Size).Contains(end)) Confirm();
            else Reset();
        };
    }

    private void Confirm()
    {
        _confirmed = true;
        _progress = 1.0;
        InvalidateVisual();
        Confirmed?.Invoke();
    }

    internal void Reset()
    {
        _dragging = _confirmed = false;
        if (_dragPointer?.Captured == this) _dragPointer.Capture(null);
        _dragPointer = null;
        _keyboardStep = 0;
        if (MotionEngine.Enabled && IsEffectivelyVisible && TopLevel.GetTopLevel(this) != null && _progress > 0)
            _springTimer.Start();
        else { _progress = 0; _springTimer.Stop(); }
        InvalidateVisual();
    }

    private double TrackSpan() => Math.Max(1.0, Bounds.Width - Height - 8);

    public override void Render(DrawingContext context)
    {
        base.Render(context);
        if (Bounds.Width < 80 || Bounds.Height < 28) return;
        context.Custom(new DrawOp(
            new Rect(0, 0, Bounds.Width, Bounds.Height),
            (float)_progress, _dragging, _confirmed,
            LocaleService.Tr(_promptText), LocaleService.Tr(_confirmedText), _accent,
            ActualThemeVariant == Avalonia.Styling.ThemeVariant.Light, IsFocused));
    }

    private sealed class DrawOp(
        Rect bounds, float progress, bool dragging, bool confirmed,
        string prompt, string confirmedTxt, SKColor accent, bool light, bool focused) : ICustomDrawOperation
    {
        private static SKTypeface UiBold => SkiaMarketGrid.ResolveTextFace(true);
        public Rect Bounds => bounds;
        public void Dispose() { }
        public bool Equals(ICustomDrawOperation? other) => false;
        public bool HitTest(Point p) => bounds.Contains(p);

        public void Render(ImmediateDrawingContext context)
        {
            var lease = context.TryGetFeature<ISkiaSharpApiLeaseFeature>()?.Lease();
            if (lease == null) return;
            using var _ = lease;
            var c = lease.SkCanvas;

            float w = (float)bounds.Width, h = (float)bounds.Height;
            float pad = 4f;
            float inset = 0.75f;
            var trackRect = new SKRect(inset, inset, w - inset, h - inset);
            float r = trackRect.Height * 0.5f;
            using var trackRr = new SKRoundRect(trackRect, r, r);

            // 深色磨砂圆角胶囊轨道
            using var trackFill = new SKPaint { IsAntialias = true, Color = light ? new SKColor(0xEA, 0xEE, 0xF5) : new SKColor(0x14, 0x18, 0x24, 0xE6) };
            using var trackBorder = new SKPaint { IsAntialias = true, Style = SKPaintStyle.Stroke, StrokeWidth = 1.0f, Color = focused ? accent : accent.WithAlpha(0x66) };
            c.DrawRoundRect(trackRr, trackFill);

            // 圆形滑块精确居中于轨道内部（左右留出等宽内边距）
            float thumbD = trackRect.Height - pad * 2f;
            float maxTravel = MathF.Max(0f, trackRect.Width - pad * 2f - thumbD);
            float thumbX = trackRect.Left + pad + progress * maxTravel;
            float thumbY = trackRect.Top + pad;
            var thumbRect = new SKRect(thumbX, thumbY, thumbX + thumbD, thumbY + thumbD);

            // 进度液态胶囊填充：严格用圆角胶囊绘制且裁切在轨道内，绝不出现直角溢出
            c.Save();
            c.ClipRoundRect(trackRr, SKClipOperation.Intersect, true);
            if (progress > 0.008f || confirmed)
            {
                float fillRight = confirmed ? trackRect.Right : MathF.Min(trackRect.Right, thumbRect.Right + pad);
                var fillRect = new SKRect(trackRect.Left, trackRect.Top, MathF.Max(trackRect.Left + trackRect.Height, fillRight), trackRect.Bottom);
                using var fillRr = new SKRoundRect(fillRect, r, r);
                using var progP = new SKPaint
                {
                    IsAntialias = true,
                    Shader = SKShader.CreateLinearGradient(
                        new SKPoint(trackRect.Left, 0), new SKPoint(fillRect.Right, 0),
                        [accent.WithAlpha(0x2E), accent.WithAlpha(0x88)],
                        [0f, 1f], SKShaderTileMode.Clamp),
                };
                c.DrawRoundRect(fillRr, progP);
            }

            // 引导文字（随滑动淡出，置于滑块下方层级）
            string label = confirmed ? confirmedTxt : prompt;
            byte txtAlpha = confirmed ? (byte)245 : (byte)Math.Clamp((1f - progress * 1.35f) * 220f, 25f, 225f);
            using var txtP = new SKPaint
            {
                IsAntialias = true,
                SubpixelText = true,
                LcdRenderText = false,
                Typeface = UiBold,
                TextSize = 12f,
                TextAlign = SKTextAlign.Center,
                Color = light && !confirmed ? new SKColor(0x22, 0x33, 0x4A, txtAlpha) : new SKColor(0xF8, 0xFA, 0xFC, txtAlpha),
            };
            c.DrawText(label, w * 0.5f + (confirmed ? 0f : 14f), h * 0.5f + 4.3f, txtP);

            // 圆形滑块（严格同心圆角，微亮高光边，绝不超出轨道）
            float expand = dragging ? 1.0f : 0f;
            var drawThumb = new SKRect(thumbRect.Left - expand * 0.5f, thumbRect.Top - expand * 0.5f, thumbRect.Right + expand * 0.5f, thumbRect.Bottom + expand * 0.5f);
            float tr = drawThumb.Height * 0.5f;
            using var thumbRr = new SKRoundRect(drawThumb, tr, tr);
            using var thumbBg = new SKPaint
            {
                IsAntialias = true,
                Shader = SKShader.CreateLinearGradient(
                    new SKPoint(drawThumb.Left, drawThumb.Top), new SKPoint(drawThumb.Left, drawThumb.Bottom),
                    [accent.WithAlpha(0xF2), accent.WithAlpha(0xC2)],
                    [0f, 1f], SKShaderTileMode.Clamp),
            };
            using var thumbSpec = new SKPaint { IsAntialias = true, Style = SKPaintStyle.Stroke, StrokeWidth = 1.0f, Color = new SKColor(0xFF, 0xFF, 0xFF, 0x88) };
            c.DrawRoundRect(thumbRr, thumbBg);
            c.DrawRoundRect(thumbRr, thumbSpec);
            c.Restore();

            c.DrawRoundRect(trackRr, trackBorder);

            // 滑块箭头 / 勾号
            float icx = thumbRect.MidX, icy = thumbRect.MidY;
            using var icoP = new SKPaint
            {
                IsAntialias = true,
                Style = SKPaintStyle.Stroke,
                StrokeWidth = 2.0f,
                StrokeCap = SKStrokeCap.Round,
                StrokeJoin = SKStrokeJoin.Round,
                Color = SKColors.White,
            };
            using var ip = new SKPath();
            if (confirmed)
            {
                ip.MoveTo(icx - 5.5f, icy + 0.5f);
                ip.LineTo(icx - 1.5f, icy + 4.5f);
                ip.LineTo(icx + 6f, icy - 4.5f);
            }
            else
            {
                ip.MoveTo(icx - 3f, icy - 4.5f);
                ip.LineTo(icx + 2.5f, icy);
                ip.LineTo(icx - 3f, icy + 4.5f);
            }
            c.DrawPath(ip, icoP);
        }
    }
}


