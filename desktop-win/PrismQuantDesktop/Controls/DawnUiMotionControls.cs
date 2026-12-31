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

/// <summary>
/// DawnUI MCP 原生 120fps Skia GPU 动效组件套件（100% 纯原生 C# Avalonia 11 + Skia GPU，不可见自动休眠 0% GPU）：
/// - 设计灵感与交互机制参考 DawnUI MCP (https://mcp.csuyincs.dpdns.org/mcp · Copyright 2026 清晨方白晓 / PolyForm-Noncommercial)
/// 1. SkiaAgentTimelineControl — DawnUI `09/agent-timeline`：AI 多阶段任务轨道逐步填充，完成后平滑折叠为状态圆点摘要
/// 2. SkiaHoldToConfirmButton  — DawnUI `07/hold-to-confirm` + `03/escapement-hold`：按住液位波浪上升确认，提前松手弹性退潮
/// 3. SkiaFluidGlassOverlay    — DawnUI `06/glass-metrics`：卡片内部独立双色极光流体轨迹与指针柔光响应
/// 4. SkiaStepProgressRail     — DawnUI `02/step-progress`：步进连线平滑填充与弹性对勾轨道
/// </summary>
public sealed class SkiaAgentTimelineControl : Control
{
    private readonly string[] _steps;
    private readonly DispatcherTimer _timer;
    private readonly Stopwatch _sw = Stopwatch.StartNew();
    private int _activeStep;
    private float _railProgress;
    private bool _completed;
    private bool _failed;
    private float TargetProgress => _completed || _failed ? 1f :
        Math.Clamp((_activeStep + 0.55f) / _steps.Length, 0.08f, 0.96f);

    public SkiaAgentTimelineControl(string[] steps)
    {
        _steps = steps.Length > 0 ? steps : ["采集三市场实盘快照", "调用真实大模型推理", "生成结构化量化诊断"];
        Height = _steps.Length * 24 + 8;
        _timer = new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(33) };
        _timer.Tick += (_, _) =>
        {
            if (!MotionEngine.Enabled || !UiActivityGate.Pass(this, _timer, 33)) return;
            _railProgress += (TargetProgress - _railProgress) * 0.10f;
            InvalidateVisual();
        };
        AttachedToVisualTree += (_, _) => _timer.Start();
        DetachedFromVisualTree += (_, _) => _timer.Stop();
    }

    public void AdvanceTo(int stepIndex)
    {
        _activeStep = Math.Clamp(stepIndex, 0, _steps.Length - 1);
        InvalidateVisual();
    }

    public void MarkCompleted(bool ok = true)
    {
        _completed = ok;
        _failed = !ok;
        _activeStep = _steps.Length;
        _railProgress = 1.0f;
        Height = UiScale.CompactControl; // DawnUI `agent-timeline`: 结束后折叠成一行状态圆点摘要
        _timer.Stop();
        InvalidateVisual();
    }

    public override void Render(DrawingContext context)
    {
        base.Render(context);
        if (Bounds.Width < 40 || Bounds.Height < 16) return;
        bool animate = MotionEngine.Enabled;
        context.Custom(new DrawOp(
            new Rect(0, 0, Bounds.Width, Bounds.Height),
            _steps.Select(LocaleService.Tr).ToArray(),
            _activeStep, animate ? _railProgress : TargetProgress, _completed, _failed,
            animate ? (float)_sw.Elapsed.TotalSeconds : 0));
    }

    private sealed class DrawOp(
        Rect bounds, string[] steps, int activeStep, float railProg, bool completed, bool failed, float t) : ICustomDrawOperation
    {
        private static SKTypeface UiReg => SkiaMarketGrid.ResolveTextFace(false);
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

            // 折叠态：单行状态圆点摘要
            if (completed || failed)
            {
                float cy = (float)bounds.Height * 0.5f;
                var col = completed ? new SKColor(0x22, 0xC5, 0x5E) : new SKColor(0xEF, 0x44, 0x44);
                using var dotP = new SKPaint { IsAntialias = true, Color = col };
                using var lineP = new SKPaint { IsAntialias = true, StrokeWidth = 1.5f, Color = col.WithAlpha(0x88) };
                float x = 8f;
                for (int i = 0; i < steps.Length; i++)
                {
                    if (i > 0) c.DrawLine(x - 10f, cy, x - 3.5f, cy, lineP);
                    c.DrawCircle(x, cy, 3.5f, dotP);
                    x += 16f;
                }
                using var tp = new SKPaint { IsAntialias = true, SubpixelText = true, LcdRenderText = false, Typeface = UiReg, TextSize = 11f, Color = new SKColor(0x94, 0xA3, 0xB8) };
                string summary = completed
                    ? LocaleService.T($"已完成全部 {steps.Length} 项推理管线步骤", $"Completed all {steps.Length} reasoning stages")
                    : LocaleService.T("推理管线异常中止", "Reasoning pipeline interrupted");
                c.DrawText(summary, x + 4f, cy + 3.8f, tp);
                return;
            }

            float rowH = 24f;
            float rx = 10f;
            float yStart = 12f;
            float yEnd = yStart + (steps.Length - 1) * rowH;

            // 轨道底线
            using var bgRail = new SKPaint { IsAntialias = true, StrokeWidth = 2f, StrokeCap = SKStrokeCap.Round, Color = new SKColor(0xFF, 0xFF, 0xFF, 0x22) };
            c.DrawLine(rx, yStart, rx, yEnd, bgRail);

            // 实时流动填充轨
            float fillY = yStart + (yEnd - yStart) * Math.Clamp(railProg, 0f, 1f);
            using var fgRail = new SKPaint
            {
                IsAntialias = true,
                StrokeWidth = 2.2f,
                StrokeCap = SKStrokeCap.Round,
                Shader = SKShader.CreateLinearGradient(
                    new SKPoint(rx, yStart), new SKPoint(rx, MathF.Max(yStart + 1f, fillY)),
                    [new SKColor(0x22, 0xC5, 0x5E), new SKColor(0x38, 0xBD, 0xF8)],
                    [0f, 1f], SKShaderTileMode.Clamp),
            };
            c.DrawLine(rx, yStart, rx, fillY, fgRail);

            for (int i = 0; i < steps.Length; i++)
            {
                float cy = yStart + i * rowH;
                bool done = i < activeStep;
                bool cur = i == activeStep;

                if (done)
                {
                    using var dp = new SKPaint { IsAntialias = true, Color = new SKColor(0x22, 0xC5, 0x5E) };
                    c.DrawCircle(rx, cy, 4.5f, dp);
                }
                else if (cur)
                {
                    float pulse = 4.5f + 2.2f * (0.5f + 0.5f * MathF.Sin(t * 5.2f));
                    using var halo = new SKPaint { IsAntialias = true, Color = new SKColor(0x38, 0xBD, 0xF8, 0x55) };
                    using var core = new SKPaint { IsAntialias = true, Color = new SKColor(0x38, 0xBD, 0xF8) };
                    c.DrawCircle(rx, cy, pulse, halo);
                    c.DrawCircle(rx, cy, 4.2f, core);
                }
                else
                {
                    using var idle = new SKPaint { IsAntialias = true, Color = new SKColor(0x47, 0x55, 0x69) };
                    c.DrawCircle(rx, cy, 3.2f, idle);
                }

                using var tp = new SKPaint
                {
                    IsAntialias = true,
                    SubpixelText = true,
                    LcdRenderText = false,
                    Typeface = cur ? UiBold : UiReg,
                    TextSize = 11.5f,
                    Color = done ? new SKColor(0xA7, 0xF3, 0xD0) : (cur ? SKColors.White : new SKColor(0x64, 0x74, 0x8B)),
                };
                c.DrawText(steps[i], rx + 14f, cy + 4f, tp);
            }
        }
    }
}

/// <summary>
/// 源自 DawnUI `07/hold-to-confirm`（长按液位上升确认按钮）：
/// 按住按钮时液态波浪自下而上淹没按钮，提前松手弹性退潮，长按蓄满即刻触发确认回调。
/// </summary>
public sealed class SkiaHoldToConfirmButton : Control
{
    private readonly string _idleText;
    private readonly string _holdingText;
    private readonly string _doneText;
    private readonly SKColor _accent;
    private readonly DispatcherTimer _timer;
    private readonly Stopwatch _sw = Stopwatch.StartNew();
    private readonly Stopwatch _press = new();
    private IPointer? _pointer;
    private bool _holding;
    private bool _confirmed;
    private bool _spaceDown;
    private float _level; // 0 -> 1

    public event Action? Confirmed;

    public SkiaHoldToConfirmButton(string idleText, string holdingText, string doneText, string accentHex = "#EF4444")
    {
        _idleText = idleText;
        _holdingText = holdingText;
        _doneText = doneText;
        var col = Color.Parse(accentHex);
        _accent = new SKColor(col.R, col.G, col.B);
        Height = UiScale.Tab;
        MinWidth = 148;
        Cursor = new Cursor(StandardCursorType.Hand);
        Focusable = true;
        Avalonia.Automation.AutomationProperties.SetName(this, idleText);

        _timer = new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(16) };
        _timer.Tick += (_, _) =>
        {
            if (_confirmed || !IsEffectivelyVisible || !IsEffectivelyEnabled) { Reset(); return; }
            if (_holding)
            {
                _level = MathF.Min(1, (float)_press.Elapsed.TotalSeconds);
                if (_level >= 1.0f)
                {
                    _confirmed = true;
                    _holding = false;
                    _timer.Stop();
                    _pointer?.Capture(null);
                    _pointer = null;
                    InvalidateVisual();
                    Confirmed?.Invoke();
                    return;
                }
            }
            else
            {
                _level = MathF.Max(0.0f, _level - 0.065f);
                if (_level <= 0.001f)
                {
                    _level = 0f;
                    _timer.Stop();
                }
            }
            InvalidateVisual();
        };

        void Start(IPointer? pointer)
        {
            if (_confirmed || _holding || !IsEffectivelyEnabled) return;
            Focus();
            _pointer = pointer;
            pointer?.Capture(this);
            _press.Restart();
            _level = 0;
            _holding = true;
            _timer.Start();
            InvalidateVisual();
        }
        PointerPressed += (_, e) =>
        {
            if (e.GetCurrentPoint(this).Properties.IsLeftButtonPressed) Start(e.Pointer);
        };
        PointerMoved += (_, e) =>
        {
            if (e.Pointer == _pointer && !new Rect(Bounds.Size).Contains(e.GetPosition(this))) Reset();
        };
        PointerReleased += (_, e) => { if (e.Pointer == _pointer) Reset(); };
        PointerCaptureLost += (_, _) => { if (_holding && _pointer != null) Reset(); };
        KeyDown += (_, e) =>
        {
            if (e.Key != Key.Space) return;
            e.Handled = true;
            if (_spaceDown || e.KeyModifiers != KeyModifiers.None) return;
            _spaceDown = true;
            Start(null);
        };
        KeyUp += (_, e) =>
        {
            if (e.Key != Key.Space) return;
            _spaceDown = false;
            if (_pointer == null && _holding) Reset();
        };
        LostFocus += (_, _) => { _spaceDown = false; if (_holding) Reset(); };
        DetachedFromVisualTree += (_, _) => Reset();
    }

    internal void Reset()
    {
        _holding = _confirmed = false;
        _press.Reset();
        var pointer = _pointer;
        _pointer = null;
        pointer?.Capture(null);
        if (MotionEngine.Enabled && _level > 0 && IsEffectivelyEnabled && IsEffectivelyVisible && TopLevel.GetTopLevel(this) != null) _timer.Start();
        else { _timer.Stop(); _level = 0; }
        InvalidateVisual();
    }

    public override void Render(DrawingContext context)
    {
        base.Render(context);
        if (Bounds.Width < 40 || Bounds.Height < 20) return;
        string txt = _confirmed ? _doneText : (_holding ? _holdingText : _idleText);
        context.Custom(new DrawOp(
            new Rect(0, 0, Bounds.Width, Bounds.Height),
            _level, _holding, _confirmed,
            LocaleService.Tr(txt), _accent, MotionEngine.Enabled ? (float)_sw.Elapsed.TotalSeconds : 0,
            ActualThemeVariant == Avalonia.Styling.ThemeVariant.Light, IsFocused));
    }

    private sealed class DrawOp(
        Rect bounds, float level, bool holding, bool confirmed, string label, SKColor accent, float t, bool light, bool focused) : ICustomDrawOperation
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
            var rect = new SKRect(0.5f, 0.5f, w - 0.5f, h - 0.5f);
            using var rr = new SKRoundRect(rect, 7f, 7f);

            using var bg = new SKPaint { IsAntialias = true, Color = accent.WithAlpha(0x20) };
            using var bd = new SKPaint { IsAntialias = true, Style = SKPaintStyle.Stroke, StrokeWidth = 1.1f, Color = accent.WithAlpha(holding || focused ? (byte)0xDD : (byte)0x88) };
            c.DrawRoundRect(rr, bg);

            if (level > 0.005f)
            {
                c.Save();
                c.ClipRoundRect(rr, SKClipOperation.Intersect, true);
                float waterY = h * (1f - level);
                using var wave = new SKPath();
                wave.MoveTo(0f, h);
                wave.LineTo(0f, waterY);
                float amp = confirmed ? 0f : (holding ? 3.2f : 1.5f);
                for (float x = 0f; x <= w + 4f; x += 6f)
                {
                    float y = waterY + amp * MathF.Sin(x * 0.08f + t * 9.5f);
                    wave.LineTo(x, y);
                }
                wave.LineTo(w, h);
                wave.Close();
                using var liq = new SKPaint
                {
                    IsAntialias = true,
                    Shader = SKShader.CreateLinearGradient(
                        new SKPoint(0, waterY), new SKPoint(0, h),
                        [accent.WithAlpha(0xF0), accent.WithAlpha(0xB8)],
                        [0f, 1f], SKShaderTileMode.Clamp),
                };
                c.DrawPath(wave, liq);
                c.Restore();
            }

            c.DrawRoundRect(rr, bd);

            using var tp = new SKPaint
            {
                IsAntialias = true,
                SubpixelText = true,
                LcdRenderText = false,
                Typeface = UiBold,
                TextSize = 12f,
                TextAlign = SKTextAlign.Center,
                Color = light && level <= .55f && !confirmed ? new SKColor(0x73, 0x20, 0x27) : SKColors.White,
            };
            c.DrawText(label, w * 0.5f, h * 0.5f + 4.2f, tp);
        }
    }
}

/// <summary>
/// 已禁用后台持续流体动画（保留签名兼容，零定时器、零空转 GPU 占用）。
/// </summary>
public sealed class SkiaFluidGlassOverlay : Control
{
    public SkiaFluidGlassOverlay(string hexA = "#3B82F6", string hexB = "#8B5CF6", float phaseOffset = 0f)
    {
        IsHitTestVisible = false;
        IsVisible = false;
    }
}

/// <summary>
/// 源自 DawnUI `02/step-progress`（连线平滑填充步进轨）：
/// 随当前引导步骤垂直平滑填充翡翠绿进度轨，配合步骤切换提供清晰视觉锚点。
/// </summary>
public sealed class SkiaStepProgressRail : Control
{
    private readonly int _totalSteps;
    private readonly DispatcherTimer _timer;
    private float _currentProgress;
    private float _targetProgress;

    public SkiaStepProgressRail(int totalSteps = 5)
    {
        _totalSteps = Math.Max(2, totalSteps);
        Width = 4;
        IsHitTestVisible = false;
        _timer = new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(16) };
        _timer.Tick += (_, _) =>
        {
            if (!IsEffectivelyVisible) { _timer.Stop(); return; }
            _currentProgress += (_targetProgress - _currentProgress) * 0.16f;
            if (MathF.Abs(_targetProgress - _currentProgress) < 0.002f)
            {
                _currentProgress = _targetProgress;
                _timer.Stop();
            }
            InvalidateVisual();
        };
        DetachedFromVisualTree += (_, _) => _timer.Stop();
    }

    public void SetStep(int stepIndex)
    {
        _targetProgress = Math.Clamp((float)stepIndex / (_totalSteps - 1), 0f, 1f);
        if (!MotionEngine.Enabled) { _currentProgress = _targetProgress; _timer.Stop(); }
        else if (!_timer.IsEnabled) _timer.Start();
        InvalidateVisual();
    }

    public override void Render(DrawingContext context)
    {
        base.Render(context);
        if (Bounds.Height < 20) return;
        context.Custom(new DrawOp(new Rect(0, 0, Bounds.Width, Bounds.Height), _currentProgress));
    }

    private sealed class DrawOp(Rect bounds, float prog) : ICustomDrawOperation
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

            float cx = (float)bounds.Width * 0.5f;
            float top = 16f, bot = (float)bounds.Height - 16f;
            if (bot <= top) return;

            using var bg = new SKPaint { IsAntialias = true, StrokeWidth = 2f, StrokeCap = SKStrokeCap.Round, Color = new SKColor(0xFF, 0xFF, 0xFF, 0x1E) };
            c.DrawLine(cx, top, cx, bot, bg);

            float fy = top + (bot - top) * prog;
            if (fy > top + 1f)
            {
                using var fg = new SKPaint
                {
                    IsAntialias = true,
                    StrokeWidth = 2.4f,
                    StrokeCap = SKStrokeCap.Round,
                    Shader = SKShader.CreateLinearGradient(
                        new SKPoint(cx, top), new SKPoint(cx, fy),
                        [new SKColor(0x10, 0xB9, 0x81), new SKColor(0x38, 0xBD, 0xF8)],
                        [0f, 1f], SKShaderTileMode.Clamp),
                };
                c.DrawLine(cx, top, cx, fy, fg);
            }
        }
    }
}

