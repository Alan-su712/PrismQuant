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

public sealed record ResonanceTelemetry(
    double? AdvancingPercent,
    string RegimeLabel,
    string UsHeadline,
    string UsSub,
    double UsBias,
    string CryptoHeadline,
    string CryptoSub,
    double CryptoBias,
    string PredHeadline,
    string PredSub,
    double PredBias,
    string RiskHeadline);

/// <summary>
/// Lumen OS 2.0 旗舰 · 次世代 3D 全息棱镜量子星仪 (Interactive 3D Holo-Prism Core)：
/// - 真 3D 透视投影 + 深度分层遮挡（Z-Layered Back → 3D 折射棱镜晶体核 → Z-Layered Front）
/// - 品牌标志性 3D 旋转八面体棱镜核心（带菲涅尔边缘高光、法线漫反射光照、内部逆旋量子晶格与双轴全息陀螺仪）
/// - 3D 赛博透视网格底座 + 扩散雷达脉冲波 + 200 颗景深 Bokeh 流动性粒子云 + 三条倾角能量轨道与光彗拖尾
/// - 完整交互：左键拖拽 360° 环绕旋转、滚轮平滑缩放景深、双击复位视角、点击三市场全息节点卡直达对应页面
/// - 稳态守卫：窗口拖拽缩放/最小化/不可见时自动休眠，彻底杜绝 SwapChain 竞争与零尺寸着色器崩溃
/// </summary>
public sealed class SkiaResonanceCanvas : Control
{
    private static SKTypeface UiReg => SkiaMarketGrid.ResolveTextFace(false);
    private static SKTypeface UiBold => SkiaMarketGrid.ResolveTextFace(true);

    /// <summary>由 MainWindow 在窗口高速拖拽缩放期间短暂置 true，防止 WinUIComposition 高频重建掉帧/黑屏。</summary>
    public static volatile bool GlobalResizePaused;

    private const int StarCount = 200;
    private readonly float[] _sx = new float[StarCount];
    private readonly float[] _sy = new float[StarCount];
    private readonly float[] _sz = new float[StarCount];
    private readonly float[] _sp = new float[StarCount];
    private readonly float[] _sr = new float[StarCount];

    private readonly Stopwatch _sw = Stopwatch.StartNew();
    private TopLevel? _topLevel;
    private bool _attached;
    private ResonanceTelemetry _data = new(null, "样本上涨占比",
        "暂无美股报价", "—", 0, "暂无加密报价", "—", 0, "暂无预测事件", "—", 0, "暂无样本");
    private bool _isLight;

    // 交互式 3D 相机姿态（悬停视差 + 拖拽自旋 + 滚轮缩放）
    private float _camYawOffset;
    private float _targetYawOffset;
    private float _camPitch = 0.32f;
    private float _targetPitch = 0.32f;
    private float _camZoom = 1.0f;
    private float _targetZoom = 1.0f;
    private bool _dragging;
    private bool _dragMoved;
    private double _dragLastX;
    private double _dragLastY;
    private int _hoverCard = -1; // 0=US, 1=Crypto, 2=Pred
    private readonly SKRect[] _cardRects = new SKRect[3];

    public event Action<string>? NodeClicked;

    public bool IsLightTheme
    {
        get => _isLight;
        set { _isLight = value; InvalidateVisual(); }
    }

    public SkiaResonanceCanvas()
    {
        ClipToBounds = true;
        Cursor = new Cursor(StandardCursorType.Hand);

        // 黄金螺旋 3D 球壳 + 外圈星尘粒子云
        float golden = MathF.PI * (3f - MathF.Sqrt(5f));
        for (int i = 0; i < StarCount; i++)
        {
            float y = 1f - (i / (float)(StarCount - 1)) * 2f;
            float r = MathF.Sqrt(MathF.Max(0f, 1f - y * y));
            float th = golden * i;
            float rad = i < 140
                ? 0.94f + ((i * 37) % 100) / 100f * 0.24f
                : 1.35f + ((i * 53) % 100) / 100f * 0.65f;
            _sx[i] = MathF.Cos(th) * r * rad;
            _sy[i] = y * rad * (i >= 140 ? 0.55f : 1f);
            _sz[i] = MathF.Sin(th) * r * rad;
            _sp[i] = (i * 0.618f) % 1f * MathF.PI * 2f;
            _sr[i] = 0.85f + ((i * 19) % 10) / 10f * 1.15f;
        }

        PointerMoved += (_, e) =>
        {
            var pt = e.GetPosition(this);
            if (_dragging)
            {
                double dx = pt.X - _dragLastX;
                double dy = pt.Y - _dragLastY;
                if (Math.Abs(dx) > 1.5 || Math.Abs(dy) > 1.5) _dragMoved = true;
                _dragLastX = pt.X;
                _dragLastY = pt.Y;
                _targetYawOffset += (float)(dx * 0.0085);
                _targetPitch = Math.Clamp(_targetPitch + (float)(dy * 0.0055), -0.35f, 0.82f);
                if (!MotionEngine.Enabled) InvalidateVisual();
            }
            else if (Bounds.Width > 40 && Bounds.Height > 40)
            {
                int hit = HitTestCard((float)pt.X, (float)pt.Y);
                _hoverCard = hit;
                if (!MotionEngine.Enabled) { InvalidateVisual(); return; }
                float nx = (float)((pt.X / Bounds.Width) * 2.0 - 1.0);
                float ny = (float)((pt.Y / Bounds.Height) * 2.0 - 1.0);
                _targetPitch = Math.Clamp(0.32f + ny * 0.22f, -0.15f, 0.75f);
                _targetYawOffset = nx * 0.30f;
            }
        };

        PointerPressed += (_, e) =>
        {
            var props = e.GetCurrentPoint(this).Properties;
            if (!props.IsLeftButtonPressed) return;
            var pt = e.GetPosition(this);
            if (e.ClickCount == 2)
            {
                // 双击平滑复位默认 3D 黄金视角
                _targetYawOffset = 0f;
                _targetPitch = 0.32f;
                _targetZoom = 1.0f;
                if (!MotionEngine.Enabled) InvalidateVisual();
                return;
            }
            _dragging = true;
            _dragMoved = false;
            _dragLastX = pt.X;
            _dragLastY = pt.Y;
            e.Pointer.Capture(this);
        };

        PointerReleased += (_, e) =>
        {
            if (!_dragging) return;
            _dragging = false;
            e.Pointer.Capture(null);
            if (!_dragMoved)
            {
                var pt = e.GetPosition(this);
                int hit = HitTestCard((float)pt.X, (float)pt.Y);
                if (hit == 0) NodeClicked?.Invoke("market");
                else if (hit == 1) NodeClicked?.Invoke("crypto");
                else if (hit == 2) NodeClicked?.Invoke("prediction");
            }
        };

        PointerWheelChanged += (_, e) =>
        {
            float delta = (float)e.Delta.Y;
            if (MathF.Abs(delta) > 0.01f)
            {
                _targetZoom = Math.Clamp(_targetZoom + delta * 0.08f, 0.78f, 1.38f);
                if (!MotionEngine.Enabled) InvalidateVisual();
                e.Handled = true;
            }
        };

        PointerExited += (_, _) =>
        {
            _hoverCard = -1;
            if (!MotionEngine.Enabled) { InvalidateVisual(); return; }
            if (!_dragging)
            {
                _targetPitch = 0.32f;
                _targetYawOffset = 0f;
            }
        };

        // 瘦身计划：不再占用 TopLevel 的 VSync RequestAnimationFrame 永续循环（空闲也强制合成器 60~144Hz 满载），
        // 改为低频 DispatcherTimer：交互/相机未收敛 ~30fps，纯环境动画 20fps；不可见 / 窗口失焦 / 最小化时 300ms 休眠节拍零绘制。
        _frameTimer = new DispatcherTimer(TimeSpan.FromMilliseconds(IdleFrameMs), DispatcherPriority.Render, OnFrameTick);
        _frameTimer.Stop();
        AttachedToVisualTree += (_, _) =>
        {
            _attached = true;
            _lastTickTicks = Stopwatch.GetTimestamp();
            _topLevel = TopLevel.GetTopLevel(this);
            if (_topLevel is Window w)
            {
                w.Activated += OnHostWindowActivated;
            }
            if (MotionEngine.Enabled) _frameTimer.Start();
        };
        DetachedFromVisualTree += (_, _) =>
        {
            _attached = false;
            _frameTimer.Stop();
            if (_topLevel is Window w)
            {
                w.Activated -= OnHostWindowActivated;
            }
            _topLevel = null;
        };
    }

    private const int ActiveFrameMs = 33;
    private const int IdleFrameMs = 50;
    private readonly DispatcherTimer _frameTimer;
    private long _lastTickTicks;

    private void OnHostWindowActivated(object? sender, EventArgs e)
    {
        if (MotionEngine.Enabled && _attached && !_frameTimer.IsEnabled) _frameTimer.Start();
    }

    private bool CameraSettling()
        => MathF.Abs(_targetPitch - _camPitch) > 0.002f
        || MathF.Abs(_targetYawOffset - _camYawOffset) > 0.002f
        || MathF.Abs(_targetZoom - _camZoom) > 0.002f;

    private void OnFrameTick(object? sender, EventArgs e)
    {
        if (!MotionEngine.Enabled) { _frameTimer.Stop(); return; }
        if (!_attached || GlobalResizePaused) return;
        bool interactive = _dragging || _hoverCard >= 0 || CameraSettling();
        if (!UiActivityGate.Pass(this, _frameTimer, interactive ? ActiveFrameMs : IdleFrameMs)) return;

        long now = Stopwatch.GetTimestamp();
        float dtFrames = Math.Clamp((float)((now - _lastTickTicks) * 1000.0 / Stopwatch.Frequency) / 16.667f, 0.5f, 6f);
        _lastTickTicks = now;

        if (Bounds.Width >= 120 && Bounds.Height >= 120)
        {
            // 平滑系数按实际帧间隔折算，30fps 下手感与原 60fps 完全一致
            float kCam = 1f - MathF.Pow(1f - 0.12f, dtFrames);
            float kZoom = 1f - MathF.Pow(1f - 0.14f, dtFrames);
            _camPitch += (_targetPitch - _camPitch) * kCam;
            _camYawOffset += (_targetYawOffset - _camYawOffset) * kCam;
            _camZoom += (_targetZoom - _camZoom) * kZoom;
            InvalidateVisual();
        }
    }

    private int HitTestCard(float x, float y)
    {
        for (int i = 0; i < 3; i++)
        {
            if (_cardRects[i].Width > 10 && _cardRects[i].Contains(x, y))
                return i;
        }
        return -1;
    }

    public void UpdateTelemetry(ResonanceTelemetry telemetry)
    {
        _data = telemetry;
        if (_attached && MotionEngine.Enabled && !_frameTimer.IsEnabled) _frameTimer.Start();
        InvalidateVisual();
    }

    public override void Render(DrawingContext context)
    {
        base.Render(context);
        if (GlobalResizePaused || Bounds.Width < 120 || Bounds.Height < 120) return;

        bool animate = MotionEngine.Enabled;
        context.Custom(new DrawOp(
            new Rect(0, 0, Bounds.Width, Bounds.Height),
            _data, _sx, _sy, _sz, _sp, _sr,
            animate ? (float)_sw.Elapsed.TotalSeconds : 0, animate ? _camYawOffset : _targetYawOffset,
            animate ? _camPitch : _targetPitch, animate ? _camZoom : _targetZoom, _hoverCard, _cardRects));
    }

    private readonly struct Vec3(float x, float y, float z)
    {
        public readonly float X = x;
        public readonly float Y = y;
        public readonly float Z = z;
    }

    private sealed class DrawOp(
        Rect bounds, ResonanceTelemetry data,
        float[] sx, float[] sy, float[] sz, float[] sp, float[] sr,
        float sec, float yawOff, float pitch, float zoom, int hoverCard, SKRect[] cardRects) : ICustomDrawOperation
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

            try
            {
                RenderScene(c);
            }
            catch
            {
                // 渲染隔离保护：任何极端窗口缩变帧都不允许破坏整窗 Avalonia 渲染管线
            }
        }

        private void RenderScene(SKCanvas c)
        {
            float w = (float)bounds.Width, h = (float)bounds.Height;
            if (w < 120f || h < 120f) return;

            float cx = w * 0.5f, cy = h * 0.49f;
            float globeR = Math.Clamp(MathF.Min(w * 0.19f, h * 0.33f) * zoom, 52f, MathF.Min(w, h) * 0.42f);
            float fov = MathF.Max(120f, globeR * 4.5f);
            float yaw = sec * 0.28f + yawOff;

            var coreCol = data.AdvancingPercent switch
            {
                > 50 => new SKColor(0x30, 0xDD, 0xAE),
                < 50 => new SKColor(0xF8, 0x76, 0x89),
                _ => new SKColor(0x77, 0xAE, 0xFA),
            };
            var secCol = new SKColor(0x81, 0x8C, 0xF8);

            float cY = MathF.Cos(yaw), sY = MathF.Sin(yaw);
            float cP = MathF.Cos(pitch), sP = MathF.Sin(pitch);

            Vec3 TransformCam(float x, float y, float z)
            {
                float x1 = x * cY - z * sY;
                float z1 = x * sY + z * cY;
                float y2 = y * cP - z1 * sP;
                float z2 = y * sP + z1 * cP;
                return new Vec3(x1, y2, z2);
            }

            SKPoint ProjectCam(Vec3 v, out float depth, out float scale)
            {
                float denom = MathF.Max(40f, fov + v.Z + globeR * 2.1f);
                scale = fov / denom;
                depth = Math.Clamp((v.Z / MathF.Max(1f, globeR * 1.55f) + 1f) * 0.5f, 0f, 1f); // 0=前, 1=后
                return new SKPoint(cx + v.X * scale * 1.46f, cy + v.Y * scale * 1.46f);
            }

            SKPoint Project(float x, float y, float z, out float depth)
            {
                var v = TransformCam(x, y, z);
                return ProjectCam(v, out depth, out _);
            }

            // ─── 1. 深空体积辉光 & 3D 赛博透视网格底座 + 扩散雷达脉冲波 ─────────
            float glowRad = MathF.Max(10f, globeR * 2.55f);
            using (var bgGlow = new SKPaint
            {
                IsAntialias = true,
                Shader = SKShader.CreateRadialGradient(
                    new SKPoint(cx, cy), glowRad,
                    [coreCol.WithAlpha(0x38), secCol.WithAlpha(0x1A), SKColors.Transparent],
                    [0f, 0.48f, 1f], SKShaderTileMode.Clamp),
            })
            {
                c.DrawCircle(cx, cy, glowRad, bgGlow);
            }

            // 底部 3D 全息投影底座（同心透视环 + 12 条径向刻度线 + 向上激光投影锥）
            float pedY = globeR * 1.24f;
            var pedCenter = Project(0f, pedY, 0f, out _);
            float coneTopY = cy;
            if (MathF.Abs(pedCenter.Y - coneTopY) > 6f)
            {
                using var conePath = new SKPath();
                var pL = Project(-globeR * 0.86f, pedY, 0f, out _);
                var pR = Project(globeR * 0.86f, pedY, 0f, out _);
                conePath.MoveTo(pL);
                conePath.LineTo(pR);
                conePath.LineTo(cx + globeR * 0.34f, cy + globeR * 0.2f);
                conePath.LineTo(cx - globeR * 0.34f, cy + globeR * 0.2f);
                conePath.Close();
                using var coneP = new SKPaint
                {
                    IsAntialias = true,
                    Shader = SKShader.CreateLinearGradient(
                        new SKPoint(cx, pedCenter.Y), new SKPoint(cx, cy),
                        [coreCol.WithAlpha(0x28), coreCol.WithAlpha(0x03)],
                        [0f, 1f], SKShaderTileMode.Clamp),
                };
                c.DrawPath(conePath, coneP);
            }

            for (int ring = 1; ring <= 4; ring++)
            {
                float rr = globeR * (0.48f + ring * 0.42f);
                using var path = new SKPath();
                for (int k = 0; k <= 56; k++)
                {
                    float a = k / 56f * MathF.PI * 2f;
                    var p = Project(MathF.Cos(a) * rr, pedY, MathF.Sin(a) * rr, out _);
                    if (k == 0) path.MoveTo(p); else path.LineTo(p);
                }
                using var pedP = new SKPaint
                {
                    IsAntialias = true,
                    Style = SKPaintStyle.Stroke,
                    StrokeWidth = ring == 1 ? 1.25f : 0.75f,
                    Color = coreCol.WithAlpha((byte)Math.Clamp(62 - ring * 11, 12, 70)),
                };
                c.DrawPath(path, pedP);
            }

            using (var spokeP = new SKPaint { IsAntialias = true, Style = SKPaintStyle.Stroke, StrokeWidth = 0.65f, Color = coreCol.WithAlpha(0x20) })
            {
                for (int s = 0; s < 12; s++)
                {
                    float a = s / 12f * MathF.PI * 2f;
                    var p0 = Project(MathF.Cos(a) * globeR * 0.55f, pedY, MathF.Sin(a) * globeR * 0.55f, out _);
                    var p1 = Project(MathF.Cos(a) * globeR * 2.15f, pedY, MathF.Sin(a) * globeR * 2.15f, out _);
                    c.DrawLine(p0, p1, spokeP);
                }
            }

            // 周期性 3D 雷达脉冲波纹
            float pulsePhase = (sec * 0.42f) % 1f;
            float pulseR = globeR * (0.45f + pulsePhase * 1.78f);
            using (var pulsePath = new SKPath())
            {
                for (int k = 0; k <= 48; k++)
                {
                    float a = k / 48f * MathF.PI * 2f;
                    var p = Project(MathF.Cos(a) * pulseR, pedY, MathF.Sin(a) * pulseR, out _);
                    if (k == 0) pulsePath.MoveTo(p); else pulsePath.LineTo(p);
                }
                byte pAlpha = (byte)((1f - pulsePhase) * 110f);
                using var pulseP = new SKPaint { IsAntialias = true, Style = SKPaintStyle.Stroke, StrokeWidth = 1.6f, Color = coreCol.WithAlpha(pAlpha) };
                c.DrawPath(pulsePath, pulseP);
            }

            // ─── 2. 后景层 (Z > 0)：背面全息球壳 + 背面能量轨道 + 背面粒子云 ────
            void DrawWireSpherePass(bool frontPass)
            {
                using var wireP = new SKPaint
                {
                    IsAntialias = true,
                    Style = SKPaintStyle.Stroke,
                    StrokeWidth = frontPass ? 0.92f : 0.65f,
                    Color = frontPass ? new SKColor(0x60, 0xA5, 0xFA, 0x42) : new SKColor(0x38, 0xBD, 0xF8, 0x1A),
                };
                for (int lat = -2; lat <= 2; lat++)
                {
                    float phi = lat * 0.46f;
                    float ry = MathF.Sin(phi) * globeR;
                    float rr = MathF.Cos(phi) * globeR;
                    SKPoint prev = default;
                    float prevD = 0f;
                    for (int k = 0; k <= 44; k++)
                    {
                        float th = k / 44f * MathF.PI * 2f;
                        var pt = Project(MathF.Cos(th) * rr, ry, MathF.Sin(th) * rr, out float d);
                        if (k > 0)
                        {
                            bool isFront = (d + prevD) * 0.5f < 0.50f;
                            if (isFront == frontPass) c.DrawLine(prev, pt, wireP);
                        }
                        prev = pt; prevD = d;
                    }
                }
                for (int lon = 0; lon < 8; lon++)
                {
                    float th = lon / 8f * MathF.PI;
                    float cT = MathF.Cos(th), sT = MathF.Sin(th);
                    SKPoint prev = default;
                    float prevD = 0f;
                    for (int k = 0; k <= 36; k++)
                    {
                        float phi = k / 36f * MathF.PI * 2f;
                        var pt = Project(MathF.Cos(phi) * cT * globeR, MathF.Sin(phi) * globeR, MathF.Cos(phi) * sT * globeR, out float d);
                        if (k > 0)
                        {
                            bool isFront = (d + prevD) * 0.5f < 0.50f;
                            if (isFront == frontPass) c.DrawLine(prev, pt, wireP);
                        }
                        prev = pt; prevD = d;
                    }
                }
            }

            void Draw3DOrbitPass(float tiltX, float tiltZ, float radius, SKColor col, float speed, float phase, bool frontPass)
            {
                float cX = MathF.Cos(tiltX), sX = MathF.Sin(tiltX);
                float cZ = MathF.Cos(tiltZ), sZ = MathF.Sin(tiltZ);
                SKPoint OrbitPt(float ang, out float dep)
                {
                    float ox = MathF.Cos(ang) * radius;
                    float oz = MathF.Sin(ang) * radius;
                    float y1 = -oz * sX;
                    float z1 = oz * cX;
                    float x2 = ox * cZ - y1 * sZ;
                    float y2 = ox * sZ + y1 * cZ;
                    return Project(x2, y2, z1, out dep);
                }

                SKPoint prev = default;
                float prevD = 0f;
                using var orbitP = new SKPaint
                {
                    IsAntialias = true,
                    Style = SKPaintStyle.Stroke,
                    StrokeWidth = frontPass ? 1.85f : 0.95f,
                    Color = frontPass ? col.WithAlpha(0xA8) : col.WithAlpha(0x2C),
                };
                for (int k = 0; k <= 72; k++)
                {
                    float a = k / 72f * MathF.PI * 2f;
                    var pt = OrbitPt(a, out float d);
                    if (k > 0)
                    {
                        bool isFront = (d + prevD) * 0.5f < 0.50f;
                        if (isFront == frontPass) c.DrawLine(prev, pt, orbitP);
                    }
                    prev = pt; prevD = d;
                }

                // 3D 光彗拖尾（按前后景分离绘制，产生穿梭遮挡立体感）
                float headAng = sec * speed + phase;
                for (int tIdx = 14; tIdx >= 0; tIdx--)
                {
                    float frac = 1f - tIdx / 14f;
                    var pt = OrbitPt(headAng - tIdx * 0.052f, out float d);
                    bool isFront = d < 0.50f;
                    if (isFront != frontPass) continue;
                    float szDot = (1.5f + frac * 3.6f) * (1.28f - d * 0.48f);
                    if (tIdx == 0)
                    {
                        using var hGlow = new SKPaint { IsAntialias = true, Color = col.WithAlpha(0x78) };
                        c.DrawCircle(pt, szDot * 2.1f, hGlow);
                    }
                    using var tp = new SKPaint { IsAntialias = true, Color = tIdx == 0 ? SKColors.White : col.WithAlpha((byte)(frac * (frontPass ? 235 : 115))) };
                    c.DrawCircle(pt, szDot, tp);
                }
            }

            void DrawParticlePass(bool frontPass)
            {
                using var starP = new SKPaint { IsAntialias = true, Style = SKPaintStyle.Fill };
                for (int i = 0; i < sx.Length; i++)
                {
                    float breath = 1f + 0.055f * MathF.Sin(sec * 2.1f + sp[i]);
                    var pt = Project(sx[i] * globeR * breath, sy[i] * globeR * breath, sz[i] * globeR * breath, out float d);
                    bool isFront = d < 0.50f;
                    if (isFront != frontPass) continue;
                    float alphaF = Math.Clamp(1.10f - d * 0.86f, 0.14f, 0.98f);
                    var cDot = (i % 3) switch
                    {
                        0 => new SKColor(0x60, 0xA5, 0xFA),
                        1 => new SKColor(0xF5, 0x9E, 0x0B),
                        _ => new SKColor(0xA7, 0x8B, 0xFA),
                    };
                    float rad = sr[i] * (0.75f + alphaF * 1.15f);
                    if (frontPass && i % 9 == 0)
                    {
                        starP.Color = cDot.WithAlpha((byte)(alphaF * 58));
                        c.DrawCircle(pt, rad * 2.7f, starP);
                    }
                    starP.Color = cDot.WithAlpha((byte)(alphaF * 228));
                    c.DrawCircle(pt, rad, starP);
                }
            }

            // 后半空间渲染
            DrawWireSpherePass(frontPass: false);
            Draw3DOrbitPass(0.46f, 0.24f, globeR * 1.48f, new SKColor(0x38, 0xBD, 0xF8), 0.92f, 0.0f, frontPass: false);
            Draw3DOrbitPass(-0.52f, -0.32f, globeR * 1.64f, new SKColor(0xF5, 0x9E, 0x0B), 0.76f, 2.1f, frontPass: false);
            Draw3DOrbitPass(0.18f, -0.62f, globeR * 1.38f, new SKColor(0xA7, 0x8B, 0xFA), 1.08f, 4.2f, frontPass: false);
            DrawParticlePass(frontPass: false);

            // ─── 3. 中央品牌灵魂：真 3D 折射八面体棱镜核心 (3D Holo-Prism Core) ────
            Draw3DPrismCore(c, cx, cy, globeR * 0.72f, sec, coreCol, secCol, TransformCam);

            // ─── 4. 前景层 (Z <= 0)：正面球壳 + 正面能量轨道光彗 + 前景粒子 ───────
            DrawWireSpherePass(frontPass: true);
            Draw3DOrbitPass(0.46f, 0.24f, globeR * 1.48f, new SKColor(0x38, 0xBD, 0xF8), 0.92f, 0.0f, frontPass: true);
            Draw3DOrbitPass(-0.52f, -0.32f, globeR * 1.64f, new SKColor(0xF5, 0x9E, 0x0B), 0.76f, 2.1f, frontPass: true);
            Draw3DOrbitPass(0.18f, -0.62f, globeR * 1.38f, new SKColor(0xA7, 0x8B, 0xFA), 1.08f, 4.2f, frontPass: true);
            DrawParticlePass(frontPass: true);

            // ─── 5. 中央全息共振 HUD 数值盘（通透悬浮于 3D 棱镜前） ─────────────
            float coreR = Math.Clamp(globeR * 0.44f, 38f, 52f);
            using (var coreBg = new SKPaint
            {
                IsAntialias = true,
                Shader = SKShader.CreateRadialGradient(
                    new SKPoint(cx, cy - coreR * 0.2f), MathF.Max(8f, coreR * 1.15f),
                    [new SKColor(0x13, 0x20, 0x38, 0xBE), new SKColor(0x09, 0x0E, 0x1A, 0xD2)],
                    [0f, 1f], SKShaderTileMode.Clamp),
            })
            {
                c.DrawCircle(cx, cy, coreR, coreBg);
            }
            using (var outerArc = new SKPaint { IsAntialias = true, Style = SKPaintStyle.Stroke, StrokeWidth = 2.8f, StrokeCap = SKStrokeCap.Round, Color = coreCol })
            using (var gyroArc = new SKPaint { IsAntialias = true, Style = SKPaintStyle.Stroke, StrokeWidth = 1.25f, Color = coreCol.WithAlpha(0x88) })
            using (var gyroArc2 = new SKPaint { IsAntialias = true, Style = SKPaintStyle.Stroke, StrokeWidth = 1.0f, Color = secCol.WithAlpha(0x70) })
            {
                float sweep = (float)Math.Clamp((data.AdvancingPercent ?? 0) / 100, 0, 1) * 360f;
                c.DrawArc(new SKRect(cx - coreR, cy - coreR, cx + coreR, cy + coreR), -90f, sweep, false, outerArc);
                float gRot = (sec * 44f) % 360f;
                c.DrawArc(new SKRect(cx - coreR - 6f, cy - coreR - 6f, cx + coreR + 6f, cy + coreR + 6f), gRot, 74f, false, gyroArc);
                c.DrawArc(new SKRect(cx - coreR - 6f, cy - coreR - 6f, cx + coreR + 6f, cy + coreR + 6f), gRot + 180f, 74f, false, gyroArc);
                c.DrawArc(new SKRect(cx - coreR - 11f, cy - coreR - 11f, cx + coreR + 11f, cy + coreR + 11f), -gRot * 0.7f, 52f, false, gyroArc2);
                c.DrawArc(new SKRect(cx - coreR - 11f, cy - coreR - 11f, cx + coreR + 11f, cy + coreR + 11f), -gRot * 0.7f + 180f, 52f, false, gyroArc2);
            }

            DrawCenteredText(c, data.AdvancingPercent.HasValue ? $"{data.AdvancingPercent:0}%" : "—", cx, cy - 1f, 20f, UiBold, SKColors.White);
            DrawCenteredText(c, LocaleService.Tr(data.RegimeLabel), cx, cy + 14f, 8.6f, UiBold, coreCol);
            DrawCenteredText(c, LocaleService.Tr(data.RiskHeadline), cx, cy + 27f, 8.2f, UiReg, new SKColor(0xB8, 0xC6, 0xDB));

            // ─── 6. 3D 激光能量锚定 + 悬浮三市场全息节点卡（可点击直达） ─────────
            float cardW = Math.Clamp(w * 0.25f, 168f, 220f);
            float cardH = 60f;
            float parX = Math.Clamp(yawOff * 16f, -24f, 24f);
            float parY = Math.Clamp((pitch - 0.32f) * 14f, -18f, 18f);

            var pUs = new SKPoint(Math.Clamp(cx - Math.Min(w * 0.34f, globeR * 2.25f) + parX, cardW * 0.5f + 10f, w - cardW * 0.5f - 10f), Math.Clamp(cy - globeR * 0.72f + parY, cardH * 0.5f + 8f, h - cardH * 0.5f - 8f));
            var pCr = new SKPoint(Math.Clamp(cx + Math.Min(w * 0.34f, globeR * 2.25f) + parX, cardW * 0.5f + 10f, w - cardW * 0.5f - 10f), Math.Clamp(cy - globeR * 0.72f + parY, cardH * 0.5f + 8f, h - cardH * 0.5f - 8f));
            var pPm = new SKPoint(Math.Clamp(cx - parX * 0.5f, cardW * 0.5f + 10f, w - cardW * 0.5f - 10f), Math.Clamp(cy + globeR * 1.14f - parY * 0.5f, cardH * 0.5f + 8f, h - cardH * 0.5f - 18f));

            var anchorUs = Project(-globeR * 0.84f, -globeR * 0.34f, -globeR * 0.32f, out _);
            var anchorCr = Project(globeR * 0.84f, -globeR * 0.34f, -globeR * 0.32f, out _);
            var anchorPm = Project(0f, globeR * 0.84f, -globeR * 0.38f, out _);

            DrawLaserTether(c, anchorUs, pUs, new SKColor(0x38, 0xBD, 0xF8), sec);
            DrawLaserTether(c, anchorCr, pCr, new SKColor(0xF5, 0x9E, 0x0B), sec + 0.8f);
            DrawLaserTether(c, anchorPm, pPm, new SKColor(0xA7, 0x8B, 0xFA), sec + 1.6f);

            cardRects[0] = DrawHoloCard(c, pUs, cardW, cardH, "美股市场", data.UsHeadline, data.UsSub, new SKColor(0x38, 0xBD, 0xF8), data.UsBias, hoverCard == 0, sec);
            cardRects[1] = DrawHoloCard(c, pCr, cardW, cardH, "加密市场", data.CryptoHeadline, data.CryptoSub, new SKColor(0xF5, 0x9E, 0x0B), data.CryptoBias, hoverCard == 1, sec + 0.5f);
            cardRects[2] = DrawHoloCard(c, pPm, cardW, cardH, "预测市场", data.PredHeadline, data.PredSub, new SKColor(0xA7, 0x8B, 0xFA), data.PredBias, hoverCard == 2, sec + 1.1f);

            // 右下角 3D 交互微提示（精简留边，防止被右边缘裁切）
            using var hintP = new SKPaint { IsAntialias = true, SubpixelText = true, LcdRenderText = false, Color = new SKColor(0x7C, 0x8E, 0xA8, 0xB8), Typeface = UiReg, TextSize = 9.5f, TextAlign = SKTextAlign.Right };
            c.DrawText(LocaleService.T("拖动旋转 · 滚轮缩放 · 点击卡片直达 · 双击复位", "Drag orbit · Scroll zoom · Click card · Dbl-click reset"), w - 16f, h - 8f, hintP);
        }

        /// <summary>绘制 PrismQuant 标志性 3D 旋转八面体折射棱镜晶体（带法线光照 + Z 深度排序 + 菲涅尔棱线高光）。</summary>
        private static void Draw3DPrismCore(
            SKCanvas c, float cx, float cy, float size, float sec,
            SKColor colA, SKColor colB,
            Func<float, float, float, Vec3> transformCam)
        {
            // 双层晶体：外层八面体棱镜 + 内层逆旋能量晶格
            float spin = sec * 0.55f;
            float cS = MathF.Cos(spin), sS = MathF.Sin(spin);
            float hTop = size * 1.16f;
            float rEq = size * 0.82f;

            Vec3 RotLocal(float x, float y, float z) => new(x * cS - z * sS, y, x * sS + z * cS);

            Vec3[] rawVerts =
            [
                RotLocal(0, -hTop, 0),    // 0: 顶
                RotLocal(0, hTop, 0),     // 1: 底
                RotLocal(rEq, 0, 0),      // 2: +X
                RotLocal(0, 0, rEq),      // 3: +Z
                RotLocal(-rEq, 0, 0),     // 4: -X
                RotLocal(0, 0, -rEq),     // 5: -Z
            ];

            var camVerts = new Vec3[6];
            var scrVerts = new SKPoint[6];
            float fov = MathF.Max(120f, size * 6.2f);
            for (int i = 0; i < 6; i++)
            {
                camVerts[i] = transformCam(rawVerts[i].X, rawVerts[i].Y, rawVerts[i].Z);
                float scale = fov / MathF.Max(40f, fov + camVerts[i].Z + size * 2.9f);
                scrVerts[i] = new SKPoint(cx + camVerts[i].X * scale * 1.46f, cy + camVerts[i].Y * scale * 1.46f);
            }

            int[][] faces =
            [
                [0, 2, 3], [0, 3, 4], [0, 4, 5], [0, 5, 2],
                [1, 3, 2], [1, 4, 3], [1, 5, 4], [1, 2, 5],
            ];

            // 零 GC 分配原地插入排序（8 面 Z 深度从后到前，跑满 120fps+ 零压力）
            Span<int> order = stackalloc int[8];
            Span<float> depths = stackalloc float[8];
            Span<float> lights = stackalloc float[8];
            for (int i = 0; i < 8; i++)
            {
                var f = faces[i];
                var a = camVerts[f[0]];
                var b = camVerts[f[1]];
                var d = camVerts[f[2]];
                float avgZ = (a.Z + b.Z + d.Z) * (1f / 3f);
                float ux = b.X - a.X, uy = b.Y - a.Y, uz = b.Z - a.Z;
                float vx = d.X - a.X, vy = d.Y - a.Y, vz = d.Z - a.Z;
                float nx = uy * vz - uz * vy;
                float ny = uz * vx - ux * vz;
                float nz = ux * vy - uy * vx;
                float nLen = MathF.Max(1e-4f, MathF.Sqrt(nx * nx + ny * ny + nz * nz));
                float ndotl = MathF.Abs((nx * -0.45f + ny * -0.55f + nz * -0.70f) / nLen);

                int j = i;
                while (j > 0 && depths[j - 1] < avgZ)
                {
                    order[j] = order[j - 1];
                    depths[j] = depths[j - 1];
                    lights[j] = lights[j - 1];
                    j--;
                }
                order[j] = i;
                depths[j] = avgZ;
                lights[j] = ndotl;
            }

            using var path = new SKPath();
            using var fillP = new SKPaint { IsAntialias = true, Style = SKPaintStyle.Fill };
            using var edgeP = new SKPaint { IsAntialias = true, Style = SKPaintStyle.Stroke };
            for (int i = 0; i < 8; i++)
            {
                var face = faces[order[i]];
                float avgZ = depths[i];
                float light = lights[i];
                var p0 = scrVerts[face[0]];
                var p1 = scrVerts[face[1]];
                var p2 = scrVerts[face[2]];
                path.Reset();
                path.MoveTo(p0);
                path.LineTo(p1);
                path.LineTo(p2);
                path.Close();

                byte fillA = (byte)Math.Clamp(22 + light * 46, 18, 76);
                var faceTint = face[0] == 0 ? colA : colB;
                fillP.Color = faceTint.WithAlpha(fillA);
                c.DrawPath(path, fillP);

                byte edgeA = (byte)Math.Clamp(72 + light * 138, 65, 220);
                edgeP.StrokeWidth = avgZ < 0 ? 1.35f : 0.75f;
                edgeP.Color = avgZ < 0 ? SKColors.White.WithAlpha(edgeA) : faceTint.WithAlpha((byte)(edgeA * 0.65f));
                c.DrawPath(path, edgeP);
            }

            // 顶底双尖端星芒高光
            foreach (int tipIdx in new[] { 0, 1 })
            {
                var tp = scrVerts[tipIdx];
                using var tipGlow = new SKPaint { IsAntialias = true, Color = colA.WithAlpha(0x66) };
                using var tipDot = new SKPaint { IsAntialias = true, Color = SKColors.White.WithAlpha(0xDD) };
                c.DrawCircle(tp, 5.5f, tipGlow);
                c.DrawCircle(tp, 2.0f, tipDot);
            }
        }

        private static void DrawLaserTether(SKCanvas c, SKPoint globePt, SKPoint cardPt, SKColor col, float phaseSec)
        {
            float dx = cardPt.X - globePt.X, dy = cardPt.Y - globePt.Y;
            if (dx * dx + dy * dy < 4f) return;

            using var beam = new SKPaint
            {
                IsAntialias = true,
                Style = SKPaintStyle.Stroke,
                StrokeWidth = 1.35f,
                Shader = SKShader.CreateLinearGradient(globePt, cardPt, [col.WithAlpha(0xD8), col.WithAlpha(0x32)], [0f, 1f], SKShaderTileMode.Clamp),
            };
            c.DrawLine(globePt, cardPt, beam);

            // 沿激光能量束流动的光脉冲节点
            float t = (phaseSec * 0.55f) % 1f;
            var pulsePt = new SKPoint(globePt.X + dx * t, globePt.Y + dy * t);
            using var pGlow = new SKPaint { IsAntialias = true, Color = col.WithAlpha(0x88) };
            using var pCore = new SKPaint { IsAntialias = true, Color = SKColors.White };
            c.DrawCircle(pulsePt, 4.2f, pGlow);
            c.DrawCircle(pulsePt, 1.8f, pCore);

            using var glow = new SKPaint { IsAntialias = true, Color = col.WithAlpha(0x5A) };
            using var dot = new SKPaint { IsAntialias = true, Color = SKColors.White };
            c.DrawCircle(globePt, 5.5f, glow);
            c.DrawCircle(globePt, 2.5f, dot);
        }

        private static SKRect DrawHoloCard(SKCanvas c, SKPoint pt, float bw, float bh, string tag, string head, string sub, SKColor accent, double bias, bool hovered, float sec)
        {
            float liftY = hovered ? -3.0f : 0f;
            var rect = new SKRect(pt.X - bw * 0.5f, pt.Y - bh * 0.5f + liftY, pt.X + bw * 0.5f, pt.Y + bh * 0.5f + liftY);
            using var rr = new SKRoundRect(rect, 10f, 10f);

            // 3D 悬浮投影底影
            var shadowRect = new SKRect(rect.Left + 2f, rect.Top + (hovered ? 8f : 5f), rect.Right + 2f, rect.Bottom + (hovered ? 8f : 5f));
            using (var shadowP = new SKPaint { IsAntialias = true, Color = new SKColor(0x02, 0x05, 0x0C, hovered ? (byte)0x88 : (byte)0x5C) })
                c.DrawRoundRect(shadowRect, 10f, 10f, shadowP);

            using var fill = new SKPaint
            {
                IsAntialias = true,
                Shader = SKShader.CreateLinearGradient(
                    new SKPoint(rect.Left, rect.Top), new SKPoint(rect.Right, rect.Bottom),
                    [
                        hovered ? new SKColor(0x1E, 0x2B, 0x46, 0xEC) : new SKColor(0x15, 0x1E, 0x32, 0xE2),
                        hovered ? new SKColor(0x11, 0x18, 0x2B, 0xE6) : new SKColor(0x0C, 0x11, 0x1E, 0xDC),
                    ],
                    [0f, 1f], SKShaderTileMode.Clamp),
            };
            using var stroke = new SKPaint
            {
                IsAntialias = true,
                Style = SKPaintStyle.Stroke,
                StrokeWidth = hovered ? 1.65f : 1.15f,
                Shader = SKShader.CreateLinearGradient(
                    new SKPoint(rect.Left, rect.Top), new SKPoint(rect.Right, rect.Bottom),
                    [accent.WithAlpha(hovered ? (byte)0xFF : (byte)0xCC), accent.WithAlpha(hovered ? (byte)0x88 : (byte)0x38)],
                    [0f, 1f], SKShaderTileMode.Clamp),
            };
            c.DrawRoundRect(rr, fill);
            c.DrawRoundRect(rr, stroke);

            // 顶部静态细腻高光细线（去除流光扫线）
            using (var sheen = new SKPaint { IsAntialias = true, StrokeWidth = 1.0f, Color = new SKColor(0xFF, 0xFF, 0xFF, hovered ? (byte)0x38 : (byte)0x20) })
                c.DrawLine(rect.Left + 12f, rect.Top + 1f, rect.Right - 12f, rect.Top + 1f, sheen);

            // 科幻 HUD 对角圆角高光角标（严格贴合卡片 10px 圆角弧线，避免直角折线超出圆角）
            using (var hudCorner = new SKPaint
            {
                IsAntialias = true,
                Style = SKPaintStyle.Stroke,
                StrokeWidth = hovered ? 2.0f : 1.65f,
                StrokeCap = SKStrokeCap.Round,
                StrokeJoin = SKStrokeJoin.Round,
                Color = accent.WithAlpha(hovered ? (byte)0xF2 : (byte)0xA8),
            })
            using (var cornerPath = new SKPath())
            {
                const float r = 10f;
                const float d = r * 2f;
                const float arm = 5f;

                // 左上圆角弧 + 短延伸臂
                cornerPath.MoveTo(rect.Left, rect.Top + r + arm);
                cornerPath.ArcTo(new SKRect(rect.Left, rect.Top, rect.Left + d, rect.Top + d), 180f, 90f, false);
                cornerPath.LineTo(rect.Left + r + arm, rect.Top);

                // 右下圆角弧 + 短延伸臂
                cornerPath.MoveTo(rect.Right, rect.Bottom - r - arm);
                cornerPath.ArcTo(new SKRect(rect.Right - d, rect.Bottom - d, rect.Right, rect.Bottom), 0f, 90f, false);
                cornerPath.LineTo(rect.Right - r - arm, rect.Bottom);

                c.DrawPath(cornerPath, hudCorner);
            }

            // 左侧能量条
            using (var bar = new SKPaint { IsAntialias = true, Color = accent })
                c.DrawRoundRect(new SKRect(rect.Left + 5f, rect.Top + 10f, rect.Left + 8f, rect.Bottom - 10f), 2f, 2f, bar);

            c.Save();
            c.ClipRoundRect(rr, SKClipOperation.Intersect, true);
            using var pTag = new SKPaint { IsAntialias = true, SubpixelText = true, LcdRenderText = false, Color = accent, Typeface = UiBold, TextSize = 9.2f };
            c.DrawText(LocaleService.Tr(tag), rect.Left + 15f, rect.Top + 17f, pTag);

            using var pHead = new SKPaint { IsAntialias = true, SubpixelText = true, LcdRenderText = false, Color = SKColors.White, Typeface = UiBold, TextSize = 12f };
            string Fit(string value, SKPaint paint)
            {
                string full = LocaleService.Tr(value);
                if (paint.MeasureText(full) <= rect.Width - 24f) return full;
                int end = Math.Min(full.Length, 48);
                while (end > 0 && paint.MeasureText(full[..end] + "…") > rect.Width - 24f) end--;
                if (end > 0 && char.IsHighSurrogate(full[end - 1])) end--;
                return full[..end] + "…";
            }
            c.DrawText(Fit(head, pHead), rect.Left + 15f, rect.Top + 35f, pHead);

            using var pSub = new SKPaint { IsAntialias = true, SubpixelText = true, LcdRenderText = false, Color = new SKColor(0x9C, 0xAC, 0xC2), Typeface = UiReg, TextSize = 9.6f };
            c.DrawText(Fit(sub, pSub), rect.Left + 15f, rect.Top + 50f, pSub);
            c.Restore();

            var biasCol = bias == 0 ? new SKColor(0x8C, 0x9C, 0xAC) : bias > 0 ? new SKColor(0x22, 0xC5, 0x5E) : new SKColor(0xEF, 0x44, 0x44);
            using var bGlow = new SKPaint { IsAntialias = true, Color = biasCol.WithAlpha(0x60) };
            using var bDot = new SKPaint { IsAntialias = true, Color = biasCol };
            c.DrawCircle(rect.Right - 13f, rect.Top + 13f, hovered ? 7f : 5.5f, bGlow);
            c.DrawCircle(rect.Right - 13f, rect.Top + 13f, 3.2f, bDot);

            return rect;
        }

        private static void DrawCenteredText(SKCanvas c, string txt, float cx, float y, float size, SKTypeface tf, SKColor col)
        {
            using var p = new SKPaint { IsAntialias = true, SubpixelText = true, LcdRenderText = false, Color = col, Typeface = tf, TextSize = size, TextAlign = SKTextAlign.Center };
            c.DrawText(txt, cx, y, p);
        }
    }
}

