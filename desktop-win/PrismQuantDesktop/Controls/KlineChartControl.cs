using System.Diagnostics;
using System.Globalization;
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

public sealed record CandleBar(long Ts, double Open, double High, double Low, double Close, double Volume);

/// <summary>
/// 1:1 复刻 TradingView Lightweight Charts v5 美学与交互的纯 Avalonia Skia GPU 120fps 真亚克力 K 线引擎：
/// - 通过 ISkiaSharpApiLeaseFeature 直接绘制在主窗口 WinUIComposition 视觉树上，100% 穿透 Win11 原生亚克力毛玻璃（零死黑 HWND Airspace）
/// - 完整支持红绿蜡烛、底部成交量、MA20/EMA50/BOLL、最新价虚线标签、滚轮光标锚点无级缩放、左键拖拽平移、双击重置、十字光标 OHLCV 联动、100ms 增量推流与原生磨砂加载环
/// </summary>
public sealed class KlineChartControl : Control
{
    private static SKTypeface UiRegular = SKTypeface.FromFamilyName("Microsoft YaHei UI", SKFontStyleWeight.Normal, SKFontStyleWidth.Normal, SKFontStyleSlant.Upright) ?? SKTypeface.Default;
    private static SKTypeface UiSemiBold = SKTypeface.FromFamilyName("Microsoft YaHei UI", SKFontStyleWeight.SemiBold, SKFontStyleWidth.Normal, SKFontStyleSlant.Upright) ?? SKTypeface.Default;
    private static event Action? GlobalFontChanged;

    private static readonly SKColor UpColor = new(0x0E, 0xCB, 0x81);
    private static readonly SKColor DownColor = new(0xF6, 0x46, 0x5D);
    private static readonly SKColor Ma20Color = new(0x38, 0xBD, 0xF8);
    private static readonly SKColor Ema50Color = new(0xF0, 0xB9, 0x0B);
    private static readonly SKColor BollLineColor = new(0xA7, 0x8B, 0xFA, 0xCC);
    private static readonly SKColor BollFillColor = new(0xA7, 0x8B, 0xFA, 0x16);
    private static readonly SKPathEffect Dash3x3 = SKPathEffect.CreateDash([3f, 3f], 0);
    private static readonly SKPathEffect Dash4x4 = SKPathEffect.CreateDash([4f, 4f], 0);
    private static readonly SKPathEffect Dash4x3 = SKPathEffect.CreateDash([4f, 3f], 0);

    public static void SetGlobalFont(string familyName, string? regularTtfPath, string? boldTtfPath)
    {
        try
        {
            SKTypeface? reg = (!string.IsNullOrEmpty(regularTtfPath) && System.IO.File.Exists(regularTtfPath))
                ? SKTypeface.FromFile(regularTtfPath)
                : SKTypeface.FromFamilyName(familyName, SKFontStyleWeight.Normal, SKFontStyleWidth.Normal, SKFontStyleSlant.Upright);
            SKTypeface? bold = (!string.IsNullOrEmpty(boldTtfPath) && System.IO.File.Exists(boldTtfPath))
                ? SKTypeface.FromFile(boldTtfPath)
                : SKTypeface.FromFamilyName(familyName, SKFontStyleWeight.SemiBold, SKFontStyleWidth.Normal, SKFontStyleSlant.Upright);
            if (reg != null) UiRegular = reg;
            if (bold != null) UiSemiBold = bold;
        }
        catch { }
        GlobalFontChanged?.Invoke();
    }

    private List<CandleBar> _bars = [];
    private double[] _ma20 = [];
    private double[] _ema50 = [];
    private double[] _bollMid = [];
    private double[] _bollUp = [];
    private double[] _bollDn = [];
    private double[] _macdDif = [];
    private double[] _macdDea = [];
    private double[] _macdHist = [];
    private double[] _rsi14 = [];

    private bool _isLightTheme;
    private bool _isGlassBackdrop = true;
    private bool _showMa20 = true;
    private bool _showEma50 = true;
    private bool _showBoll;
    private bool _showMacd = true;
    private bool _showRsi;
    private string _intervalLabel = "1h";

    private bool _loading;
    private string _loadingText = "正在加载 K 线…";
    private bool _hasLiveTick;
    private long _lastLiveBarTs;
    private readonly DispatcherTimer _spinTimer;
    private readonly Stopwatch _spinWatch = Stopwatch.StartNew();
    private double _spinStartSec;

    // 视口与交互状态
    private double _visibleCount = 96.0;
    private double _rightOffset = 5.5;
    private bool _isDragging;
    private Point _dragStartPt;
    private double _dragStartOffset;
    private DateTime _lastPressAt = DateTime.MinValue;
    private bool _isHovering;
    private Point _hoverPt;
    private int _lastReportedIdx = -2;

    public bool IsLightTheme
    {
        get => _isLightTheme;
        set { _isLightTheme = value; InvalidateVisual(); }
    }

    public bool IsGlassBackdrop
    {
        get => _isGlassBackdrop;
        set { _isGlassBackdrop = value; InvalidateVisual(); }
    }

    public bool ShowMa20 { get => _showMa20; set { _showMa20 = value; InvalidateVisual(); } }
    public bool ShowEma50 { get => _showEma50; set { _showEma50 = value; InvalidateVisual(); } }
    public bool ShowBoll { get => _showBoll; set { _showBoll = value; InvalidateVisual(); } }
    public bool ShowMacd { get => _showMacd; set { _showMacd = value; InvalidateVisual(); } }
    public bool ShowRsi { get => _showRsi; set { _showRsi = value; InvalidateVisual(); } }
    public string IntervalLabel { get => _intervalLabel; set { _intervalLabel = string.IsNullOrWhiteSpace(value) ? "1h" : value; InvalidateVisual(); } }

    public event Action<string>? HoverOhlcChanged;

    public KlineChartControl()
    {
        ClipToBounds = true;
        Cursor = new Cursor(StandardCursorType.Cross);
        _spinTimer = new DispatcherTimer(TimeSpan.FromMilliseconds(33), DispatcherPriority.Render, OnSpinTick);

        DetachedFromVisualTree += (_, _) =>
        {
            GlobalFontChanged -= OnGlobalFontChanged;
            _spinTimer.Stop();
        };
        AttachedToVisualTree += (_, _) =>
        {
            GlobalFontChanged -= OnGlobalFontChanged;
            GlobalFontChanged += OnGlobalFontChanged;
            if (_loading) _spinTimer.Start();
            InvalidateVisual();
        };
    }

    private void OnSpinTick(object? sender, EventArgs e)
    {
        if (!_loading) { _spinTimer.Stop(); return; }
        // 门禁：不可见 / 窗口失焦 / 最小化时不重绘并降到 300ms 休眠节拍；加载超过 90s 视为悬挂自动熄火
        if (_spinWatch.Elapsed.TotalSeconds - _spinStartSec > 90) { _loading = false; _spinTimer.Stop(); InvalidateVisual(); return; }
        if (!UiActivityGate.Pass(this, _spinTimer, 33)) return;
        InvalidateVisual();
    }

    private void OnGlobalFontChanged() => Dispatcher.UIThread.Post(InvalidateVisual);

    public void ApplyFont(string _) => InvalidateVisual();

    public void SetLoading(bool loading, string? text = null)
    {
        _loading = loading;
        if (!string.IsNullOrWhiteSpace(text)) _loadingText = text;
        if (_loading) { _spinStartSec = _spinWatch.Elapsed.TotalSeconds; _spinTimer.Start(); }
        else _spinTimer.Stop();
        InvalidateVisual();
    }

    public void SetCandles(List<CandleBar> bars, bool resetViewport = true)
    {
        _bars = bars ?? [];
        _loading = false;
        _hasLiveTick = false;
        _lastLiveBarTs = 0;
        _spinTimer.Stop();
        RecomputeIndicators();
        if (resetViewport || _visibleCount < 10)
            ResetViewportCore();
        else
            ClampViewport();
        _lastReportedIdx = -2;
        EmitOhlcForIndex(_bars.Count - 1);
        InvalidateVisual();
    }

    /// <summary>
    /// 静默合并定时校准的 K 线数组（防止滞后的后端快照/缓存把本地已推进的 WS 或夜盘实时柱覆写回跳）。
    /// </summary>
    public void MergeSyncedCandles(List<CandleBar> serverBars)
    {
        if (serverBars == null || serverBars.Count == 0) return;
        if (_bars.Count == 0)
        {
            SetCandles(serverBars, resetViewport: false);
            return;
        }

        var localLast = _bars[^1];
        var serverLast = serverBars[^1];
        var merged = new List<CandleBar>(serverBars);

        if (serverLast.Ts < localLast.Ts)
        {
            // 后端 K 线仍停留在较早历史柱（例如美股 23H 夜盘或 WS 刚开新柱），保留本地更新时间戳的实时柱不回跳
            foreach (var b in _bars)
            {
                if (b.Ts > serverLast.Ts)
                    merged.Add(b);
            }
        }
        else if (serverLast.Ts == localLast.Ts && _hasLiveTick && _lastLiveBarTs == localLast.Ts)
        {
            // 同一根未收盘柱：保留服务端 Open 与较大成交量，用本地最新实时 Close 防止回弹跳变
            double high = Math.Max(serverLast.High, localLast.High);
            double low = Math.Min(serverLast.Low, localLast.Low);
            double close = localLast.Close;
            if (close > high) high = close;
            if (close < low) low = close;
            merged[^1] = new CandleBar(
                serverLast.Ts,
                serverLast.Open,
                high,
                low,
                close,
                Math.Max(serverLast.Volume, localLast.Volume));
        }
        else if (serverLast.Ts > localLast.Ts)
        {
            // 服务端正式补齐了更新周期的 K 线，平滑采纳并重置实时标记
            _hasLiveTick = false;
            _lastLiveBarTs = 0;
        }

        _bars = merged;
        _loading = false;
        _spinTimer.Stop();
        RecomputeIndicators();
        ClampViewport();
        _lastReportedIdx = -2;
        if (!_isHovering) EmitOhlcForIndex(_bars.Count - 1);
        InvalidateVisual();
    }

    public void UpdateLastBar(CandleBar bar)
    {
        if (bar.Ts <= 0 || bar.Close <= 0) return;
        if (_bars.Count > 0 && _bars[^1].Ts == bar.Ts)
            _bars[^1] = bar;
        else if (_bars.Count == 0 || bar.Ts > _bars[^1].Ts)
            _bars.Add(bar);
        else
            return;

        _hasLiveTick = true;
        _lastLiveBarTs = _bars[^1].Ts;
        RecomputeIndicators();
        ClampViewport();
        if (!_isHovering)
            EmitOhlcForIndex(_bars.Count - 1);
        InvalidateVisual();
    }

    /// <summary>
    /// 用实时成交价/中间价推进当前 K 线或按周期桶新开实时柱（严禁拿数小时后的夜盘实时价去篡改已收盘历史柱）。
    /// </summary>
    public void ApplyLivePrice(double px, long intervalSec, bool allowNewBar, long quoteTsSec = 0, bool gapOpen = false)
    {
        if (px <= 0 || _bars.Count == 0) return;
        var last = _bars[^1];
        long refNow = quoteTsSec > 0 ? quoteTsSec : DateTimeOffset.UtcNow.ToUnixTimeSeconds();
        if (intervalSec > 0)
        {
            long bucket = refNow - (refNow % intervalSec);
            if (bucket >= last.Ts + intervalSec)
            {
                if (!allowNewBar)
                {
                    // 若当前报价已远超旧历史柱周期且不允许开新柱，直接跳过，避免强改已收盘旧柱
                    if (bucket >= last.Ts + intervalSec * 2) return;
                }
                else
                {
                    bool isGap = gapOpen || (bucket > last.Ts + intervalSec);
                    double openPx = isGap ? px : last.Close;
                    _bars.Add(new CandleBar(bucket, openPx, Math.Max(openPx, px), Math.Min(openPx, px), px, 0));
                    _hasLiveTick = true;
                    _lastLiveBarTs = bucket;
                    RecomputeIndicators();
                    ClampViewport();
                    if (!_isHovering) EmitOhlcForIndex(_bars.Count - 1);
                    InvalidateVisual();
                    return;
                }
            }
        }
        if (Math.Abs(last.Close - px) < 1e-12 && px <= last.High && px >= last.Low) return;
        _bars[^1] = last with { Close = px, High = Math.Max(last.High, px), Low = Math.Min(last.Low, px) };
        _hasLiveTick = true;
        _lastLiveBarTs = last.Ts;
        RecomputeIndicators();
        if (!_isHovering) EmitOhlcForIndex(_bars.Count - 1);
        InvalidateVisual();
    }

    public void ResetViewport()
    {
        ResetViewportCore();
        InvalidateVisual();
    }

    private void ResetViewportCore()
    {
        int n = _bars.Count;
        if (n <= 0)
        {
            _visibleCount = 80;
            _rightOffset = 5.0;
            return;
        }
        _visibleCount = n > 100 ? 96.0 : Math.Max(18.0, n + 4.0);
        _rightOffset = Math.Min(6.0, Math.Max(2.0, _visibleCount * 0.06));
        ClampViewport();
    }

    private void ClampViewport()
    {
        int n = _bars.Count;
        if (n <= 0) return;
        double maxVis = Math.Max(24.0, n + 20.0);
        _visibleCount = Math.Clamp(_visibleCount, 12.0, maxVis);
        double minOff = -(n - Math.Min(n, 4));
        double maxOff = Math.Max(8.0, _visibleCount * 0.45);
        _rightOffset = Math.Clamp(_rightOffset, minOff, maxOff);
    }

    private void RecomputeIndicators()
    {
        int n = _bars.Count;
        _ma20 = new double[n];
        _ema50 = new double[n];
        _bollMid = new double[n];
        _bollUp = new double[n];
        _bollDn = new double[n];
        _macdDif = new double[n];
        _macdDea = new double[n];
        _macdHist = new double[n];
        _rsi14 = new double[n];
        if (n == 0) return;

        double sum20 = 0;
        double k50 = 2.0 / 51.0;
        double k12 = 2.0 / 13.0;
        double k26 = 2.0 / 27.0;
        double k9 = 2.0 / 10.0;
        double ema = _bars[0].Close;
        double ema12 = _bars[0].Close;
        double ema26 = _bars[0].Close;
        double dea = 0.0;
        double avgGain = 0.0, avgLoss = 0.0;

        for (int i = 0; i < n; i++)
        {
            double c = _bars[i].Close;
            sum20 += c;
            if (i >= 20) sum20 -= _bars[i - 20].Close;
            if (i >= 19)
            {
                double mean = sum20 / 20.0;
                _ma20[i] = mean;
                _bollMid[i] = mean;
                double sq = 0;
                for (int j = i - 19; j <= i; j++)
                {
                    double d = _bars[j].Close - mean;
                    sq += d * d;
                }
                double sd = Math.Sqrt(sq / 20.0);
                _bollUp[i] = mean + 2.0 * sd;
                _bollDn[i] = mean - 2.0 * sd;
            }
            else
            {
                _ma20[i] = double.NaN;
                _bollMid[i] = double.NaN;
                _bollUp[i] = double.NaN;
                _bollDn[i] = double.NaN;
            }

            ema = i == 0 ? c : (c - ema) * k50 + ema;
            _ema50[i] = i >= 8 ? ema : double.NaN;

            // MACD (12, 26, 9)
            ema12 = i == 0 ? c : (c - ema12) * k12 + ema12;
            ema26 = i == 0 ? c : (c - ema26) * k26 + ema26;
            double dif = ema12 - ema26;
            dea = i == 0 ? dif : (dif - dea) * k9 + dea;
            _macdDif[i] = i >= 12 ? dif : double.NaN;
            _macdDea[i] = i >= 12 ? dea : double.NaN;
            _macdHist[i] = i >= 12 ? (dif - dea) * 2.0 : double.NaN;

            // RSI (14) Wilder 平滑
            if (i == 0)
            {
                _rsi14[i] = double.NaN;
            }
            else
            {
                double diff = c - _bars[i - 1].Close;
                double g = diff > 0 ? diff : 0.0;
                double l = diff < 0 ? -diff : 0.0;
                if (i <= 14)
                {
                    avgGain += g / 14.0;
                    avgLoss += l / 14.0;
                    _rsi14[i] = i == 14 ? (avgLoss < 1e-12 ? 100.0 : 100.0 - 100.0 / (1.0 + avgGain / avgLoss)) : double.NaN;
                }
                else
                {
                    avgGain = (avgGain * 13.0 + g) / 14.0;
                    avgLoss = (avgLoss * 13.0 + l) / 14.0;
                    _rsi14[i] = avgLoss < 1e-12 ? 100.0 : 100.0 - 100.0 / (1.0 + avgGain / avgLoss);
                }
            }
        }
    }

    // ─── 指针交互（滚轮缩放 / 拖拽平移 / 双击重置 / 十字光标） ────────

    protected override void OnPointerWheelChanged(PointerWheelEventArgs e)
    {
        base.OnPointerWheelChanged(e);
        if (_bars.Count == 0) return;
        var pos = e.GetPosition(this);
        double plotW = Math.Max(40.0, Bounds.Width - ResolveRightAxisWidth());
        double frac = Math.Clamp(pos.X / plotW, 0.0, 1.0);

        double oldEnd = (_bars.Count - 1) + _rightOffset;
        double oldStart = oldEnd - _visibleCount;
        double anchorIdx = oldStart + frac * _visibleCount;

        double factor = e.Delta.Y > 0 ? 0.85 : 1.17;
        double newVis = Math.Clamp(_visibleCount * factor, 12.0, Math.Max(24.0, _bars.Count + 24.0));
        double newStart = anchorIdx - frac * newVis;
        double newEnd = newStart + newVis;

        _visibleCount = newVis;
        _rightOffset = newEnd - (_bars.Count - 1);
        ClampViewport();
        InvalidateVisual();
        e.Handled = true;
    }

    protected override void OnPointerPressed(PointerPressedEventArgs e)
    {
        base.OnPointerPressed(e);
        var props = e.GetCurrentPoint(this).Properties;
        if (!props.IsLeftButtonPressed) return;

        var now = DateTime.UtcNow;
        if ((now - _lastPressAt).TotalMilliseconds < 320)
        {
            _lastPressAt = DateTime.MinValue;
            ResetViewport();
            e.Handled = true;
            return;
        }
        _lastPressAt = now;

        _isDragging = true;
        _dragStartPt = e.GetPosition(this);
        _dragStartOffset = _rightOffset;
        e.Pointer.Capture(this);
        Cursor = new Cursor(StandardCursorType.Hand);
        e.Handled = true;
    }

    protected override void OnPointerMoved(PointerEventArgs e)
    {
        base.OnPointerMoved(e);
        _hoverPt = e.GetPosition(this);
        _isHovering = true;

        if (_isDragging && _bars.Count > 0)
        {
            double plotW = Math.Max(40.0, Bounds.Width - ResolveRightAxisWidth());
            double dx = _hoverPt.X - _dragStartPt.X;
            double deltaBars = dx / plotW * _visibleCount;
            _rightOffset = _dragStartOffset - deltaBars;
            ClampViewport();
        }
        else if (_bars.Count > 0)
        {
            int idx = HitTestBarIndex(_hoverPt.X);
            if (idx != _lastReportedIdx)
            {
                _lastReportedIdx = idx;
                EmitOhlcForIndex(idx >= 0 ? idx : _bars.Count - 1);
            }
        }

        InvalidateVisual();
    }

    protected override void OnPointerReleased(PointerReleasedEventArgs e)
    {
        base.OnPointerReleased(e);
        if (_isDragging)
        {
            _isDragging = false;
            e.Pointer.Capture(null);
            Cursor = new Cursor(StandardCursorType.Cross);
            InvalidateVisual();
        }
    }

    protected override void OnPointerExited(PointerEventArgs e)
    {
        base.OnPointerExited(e);
        if (!_isDragging)
        {
            _isHovering = false;
            _lastReportedIdx = -2;
            if (_bars.Count > 0) EmitOhlcForIndex(_bars.Count - 1);
            InvalidateVisual();
        }
    }

    private float ResolveRightAxisWidth()
    {
        if (_bars.Count == 0) return 68f;
        double refPx = _bars[^1].Close;
        return refPx >= 10000 ? 78f : (refPx >= 1000 ? 72f : 66f);
    }

    private int HitTestBarIndex(double x)
    {
        if (_bars.Count == 0) return -1;
        double plotW = Math.Max(40.0, Bounds.Width - ResolveRightAxisWidth());
        if (x < 0 || x > plotW) return -1;
        double endIdx = (_bars.Count - 1) + _rightOffset;
        double startIdx = endIdx - _visibleCount;
        int idx = (int)Math.Round(startIdx + (x / plotW) * _visibleCount);
        return Math.Clamp(idx, 0, _bars.Count - 1);
    }

    private void EmitOhlcForIndex(int idx)
    {
        if (_bars.Count == 0 || idx < 0 || idx >= _bars.Count) return;
        var b = _bars[idx];
        double chg = b.Open > 0 ? ((b.Close - b.Open) / b.Open) * 100.0 : 0.0;
        string sign = chg >= 0 ? "+" : "";
        string msg = $"{FmtTsFull(b.Ts)}  O {FmtPrice(b.Open)}  H {FmtPrice(b.High)}  L {FmtPrice(b.Low)}  C {FmtPrice(b.Close)} ({sign}{chg:F2}%)  {LocaleService.T("量", "Vol")} {FmtVolume(b.Volume)}";
        HoverOhlcChanged?.Invoke(msg);
    }

    // ─── Skia GPU 零拷贝渲染管线 ────────────────────────────────────

    public override void Render(DrawingContext context)
    {
        base.Render(context);
        if (Bounds.Width < 10 || Bounds.Height < 10) return;

        var snap = new KlineRenderState
        {
            Bounds = new Rect(0, 0, Bounds.Width, Bounds.Height),
            Bars = _bars,
            Ma20 = _ma20,
            Ema50 = _ema50,
            BollUp = _bollUp,
            BollDn = _bollDn,
            MacdDif = _macdDif,
            MacdDea = _macdDea,
            MacdHist = _macdHist,
            Rsi14 = _rsi14,
            IsLight = _isLightTheme,
            IsGlass = _isGlassBackdrop,
            ShowMa20 = _showMa20,
            ShowEma50 = _showEma50,
            ShowBoll = _showBoll,
            ShowMacd = _showMacd,
            ShowRsi = _showRsi,
            Interval = _intervalLabel,
            VisibleCount = _visibleCount,
            RightOffset = _rightOffset,
            RightAxisW = ResolveRightAxisWidth(),
            IsHovering = _isHovering && !_isDragging,
            HoverPt = _hoverPt,
            Loading = _loading,
            LoadingText = _loadingText,
            SpinAngleDeg = (float)((_spinWatch.Elapsed.TotalSeconds * 340.0) % 360.0),
        };
        context.Custom(new KlineDrawOp(snap));
    }

    private sealed class KlineRenderState
    {
        public Rect Bounds;
        public required List<CandleBar> Bars;
        public required double[] Ma20;
        public required double[] Ema50;
        public required double[] BollUp;
        public required double[] BollDn;
        public required double[] MacdDif;
        public required double[] MacdDea;
        public required double[] MacdHist;
        public required double[] Rsi14;
        public bool IsLight;
        public bool IsGlass;
        public bool ShowMa20;
        public bool ShowEma50;
        public bool ShowBoll;
        public bool ShowMacd;
        public bool ShowRsi;
        public string Interval = "1h";
        public double VisibleCount;
        public double RightOffset;
        public float RightAxisW;
        public bool IsHovering;
        public Point HoverPt;
        public bool Loading;
        public string LoadingText = "";
        public float SpinAngleDeg;
    }

    private sealed class KlineDrawOp(KlineRenderState s) : ICustomDrawOperation
    {
        public Rect Bounds => s.Bounds;
        public void Dispose() { }
        public bool Equals(ICustomDrawOperation? other) => false;
        public bool HitTest(Point p) => s.Bounds.Contains(p);

        public void Render(ImmediateDrawingContext context)
        {
            if (s.Bounds.Width < 20 || s.Bounds.Height < 20) return;
            var leaseFeature = context.TryGetFeature<ISkiaSharpApiLeaseFeature>();
            if (leaseFeature == null) return;
            using var lease = leaseFeature.Lease();
            var canvas = lease.SkCanvas;
            try { DrawAll(canvas, s); } catch { }
        }
    }

    private static void DrawAll(SKCanvas c, KlineRenderState s)
    {
        float w = (float)s.Bounds.Width;
        float h = (float)s.Bounds.Height;
        float rightW = s.RightAxisW;
        float bottomH = 26f;
        float plotW = Math.Max(40f, w - rightW);
        float totalChartH = Math.Max(60f, h - bottomH);
        bool drawMacd = s.ShowMacd && totalChartH >= 240f;
        bool drawRsi = s.ShowRsi && totalChartH >= 240f;
        float macdH = drawMacd ? Math.Clamp(totalChartH * (drawRsi ? 0.17f : 0.21f), 58f, 110f) : 0f;
        float rsiH = drawRsi ? Math.Clamp(totalChartH * (drawMacd ? 0.17f : 0.21f), 58f, 110f) : 0f;
        float plotH = Math.Max(90f, totalChartH - macdH - rsiH);
        float macdTop = plotH;
        float rsiTop = plotH + macdH;

        // 1. 背景层：玻璃模式下完全透出 Win11 原生亚克力毛玻璃（仅叠极轻柔玻璃柔光），纯色模式绘制实底
        SKColor bgCol = s.IsGlass
            ? (s.IsLight ? new SKColor(0xFF, 0xFF, 0xFF, 0x2E) : new SKColor(0x14, 0x16, 0x1C, 0x16))
            : (s.IsLight ? new SKColor(0xF8, 0xF8, 0xFA, 0xFF) : new SKColor(0x18, 0x18, 0x1B, 0xFF));
        SKColor gridCol = s.IsLight ? new SKColor(0x18, 0x18, 0x1B, 0x14) : new SKColor(0xFF, 0xFF, 0xFF, 0x12);
        SKColor axisBorderCol = s.IsLight ? new SKColor(0x18, 0x18, 0x1B, 0x26) : new SKColor(0xFF, 0xFF, 0xFF, 0x22);
        SKColor textCol = s.IsLight ? new SKColor(0x47, 0x55, 0x69, 0xFF) : new SKColor(0xB4, 0xBC, 0xC8, 0xFF);
        SKColor crossCol = s.IsLight ? new SKColor(0x00, 0x67, 0xC0, 0x8C) : new SKColor(0x60, 0xA5, 0xFA, 0x99);
        SKColor crossTagBg = s.IsLight ? new SKColor(0x00, 0x67, 0xC0, 0xFF) : new SKColor(0x25, 0x63, 0xEB, 0xFF);

        using var bgPaint = new SKPaint { Color = bgCol, Style = SKPaintStyle.Fill };
        c.DrawRect(0, 0, w, h, bgPaint);

        using var axisPaint = MakeTextPaint(UiRegular, 11f, textCol);
        using var boldPaint = MakeTextPaint(UiSemiBold, 11f, SKColors.White);
        using var legendPaint = MakeTextPaint(UiSemiBold, 11.2f, Ma20Color);

        // 空状态
        if (s.Bars.Count == 0)
        {
            if (!s.Loading)
            {
                axisPaint.TextAlign = SKTextAlign.Center;
                c.DrawText("暂无 K 线数据", w * 0.5f, h * 0.5f, axisPaint);
            }
            if (s.Loading) DrawLoadingOverlay(c, w, h, s.IsLight, s.LoadingText, s.SpinAngleDeg);
            return;
        }

        int n = s.Bars.Count;
        double endIdx = (n - 1) + s.RightOffset;
        double startIdx = endIdx - s.VisibleCount;
        int i0 = Math.Clamp((int)Math.Floor(startIdx) - 1, 0, n - 1);
        int i1 = Math.Clamp((int)Math.Ceiling(endIdx) + 1, 0, n - 1);

        // 计算可见区价格范围与最大成交量
        double minP = double.MaxValue, maxP = double.MinValue, maxVol = 0;
        for (int i = i0; i <= i1; i++)
        {
            var b = s.Bars[i];
            if (b.Low < minP) minP = b.Low;
            if (b.High > maxP) maxP = b.High;
            if (b.Volume > maxVol) maxVol = b.Volume;
            if (s.ShowMa20 && !double.IsNaN(s.Ma20[i])) { minP = Math.Min(minP, s.Ma20[i]); maxP = Math.Max(maxP, s.Ma20[i]); }
            if (s.ShowEma50 && !double.IsNaN(s.Ema50[i])) { minP = Math.Min(minP, s.Ema50[i]); maxP = Math.Max(maxP, s.Ema50[i]); }
            if (s.ShowBoll && !double.IsNaN(s.BollUp[i])) { maxP = Math.Max(maxP, s.BollUp[i]); minP = Math.Min(minP, s.BollDn[i]); }
        }
        if (minP >= maxP || !double.IsFinite(minP))
        {
            double mid = s.Bars[^1].Close;
            minP = mid * 0.99;
            maxP = mid * 1.01;
        }
        double padRange = (maxP - minP) * 0.08;
        minP -= padRange;
        maxP += padRange;

        float priceTop = 26f;
        float volZoneH = Math.Max(24f, plotH * 0.20f);
        float priceBottom = plotH - volZoneH - 4f;
        float priceSpanH = Math.Max(20f, priceBottom - priceTop);

        float XOf(double idx) => (float)((idx - startIdx) / s.VisibleCount * plotW);
        float YOfPrice(double px) => (float)(priceTop + (maxP - px) / (maxP - minP) * priceSpanH);

        // 2. 绘制网格线 & 价格/时间刻度
        using var gridPaint = new SKPaint { Color = gridCol, StrokeWidth = 1f, IsAntialias = false };
        using var axisLinePaint = new SKPaint { Color = axisBorderCol, StrokeWidth = 1f, IsAntialias = false };

        double priceStep = NiceStep(maxP - minP, Math.Max(4, (int)(priceSpanH / 46f)));
        double firstTick = Math.Ceiling(minP / priceStep) * priceStep;
        axisPaint.TextAlign = SKTextAlign.Left;
        for (double p = firstTick; p <= maxP; p += priceStep)
        {
            float y = MathF.Round(YOfPrice(p)) + 0.5f;
            if (y < 6f || y > plotH - 4f) continue;
            c.DrawLine(0, y, plotW, y, gridPaint);
            c.DrawText(FmtPrice(p), plotW + 8f, y + 4f, axisPaint);
        }

        // 时间网格（均匀 6~9 条）
        int approxCols = Math.Clamp((int)(plotW / 125f), 4, 10);
        int idxStep = Math.Max(1, (int)Math.Ceiling(s.VisibleCount / approxCols));
        int firstBarTick = Math.Max(0, ((i0 / idxStep) + 1) * idxStep);
        float lastLabelRight = -100f;
        axisPaint.TextAlign = SKTextAlign.Center;
        for (int i = firstBarTick; i <= i1; i += idxStep)
        {
            float x = MathF.Round(XOf(i)) + 0.5f;
            if (x < 16f || x > plotW - 16f) continue;
            c.DrawLine(x, 0, x, totalChartH, gridPaint);
            string lbl = FmtTsAxis(s.Bars[i].Ts, s.Interval);
            float lw = axisPaint.MeasureText(lbl);
            if (x - lw * 0.5f > lastLabelRight + 10f)
            {
                c.DrawText(lbl, x, totalChartH + 17f, axisPaint);
                lastLabelRight = x + lw * 0.5f;
            }
        }

        // 坐标轴边框线
        c.DrawLine(plotW + 0.5f, 0, plotW + 0.5f, h, axisLinePaint);
        c.DrawLine(0, totalChartH + 0.5f, w, totalChartH + 0.5f, axisLinePaint);
        if (drawMacd) c.DrawLine(0, macdTop + 0.5f, w, macdTop + 0.5f, axisLinePaint);
        if (drawRsi) c.DrawLine(0, rsiTop + 0.5f, w, rsiTop + 0.5f, axisLinePaint);

        // 3. 裁剪主绘图区域并绘制成交量、布林带、K 线蜡烛、均线
        c.Save();
        c.ClipRect(new SKRect(0, 0, plotW, plotH));

        float barStep = (float)(plotW / Math.Max(1.0, s.VisibleCount));
        float bodyW = Math.Clamp(barStep * 0.68f, 1.4f, 18f);
        float volW = Math.Clamp(barStep * 0.72f, 1.2f, 18f);

        // 3a. 底部成交量柱
        if (maxVol > 0)
        {
            using var volUpPaint = new SKPaint { Color = new SKColor(0x0E, 0xCB, 0x81, 0x46), Style = SKPaintStyle.Fill };
            using var volDnPaint = new SKPaint { Color = new SKColor(0xF6, 0x46, 0x5D, 0x46), Style = SKPaintStyle.Fill };
            for (int i = i0; i <= i1; i++)
            {
                var b = s.Bars[i];
                if (b.Volume <= 0) continue;
                float x = XOf(i);
                float vh = Math.Max(1.5f, (float)(b.Volume / maxVol * (volZoneH - 4f)));
                c.DrawRect(x - volW * 0.5f, plotH - vh, volW, vh, b.Close >= b.Open ? volUpPaint : volDnPaint);
            }
        }

        // 3b. 布林带柔光填充与虚线上下轨
        if (s.ShowBoll)
        {
            DrawBollinger(c, s.BollUp, s.BollDn, i0, i1, XOf, YOfPrice);
        }

        // 3c. K 线蜡烛（影线 + 实体）
        using var upPaint = new SKPaint { Color = UpColor, Style = SKPaintStyle.Fill, IsAntialias = true };
        using var dnPaint = new SKPaint { Color = DownColor, Style = SKPaintStyle.Fill, IsAntialias = true };
        using var upWick = new SKPaint { Color = UpColor, StrokeWidth = Math.Clamp(barStep * 0.14f, 1.0f, 1.5f), IsAntialias = true };
        using var dnWick = new SKPaint { Color = DownColor, StrokeWidth = Math.Clamp(barStep * 0.14f, 1.0f, 1.5f), IsAntialias = true };

        for (int i = i0; i <= i1; i++)
        {
            var b = s.Bars[i];
            bool up = b.Close >= b.Open;
            float x = XOf(i);
            float yH = YOfPrice(b.High);
            float yL = YOfPrice(b.Low);
            float yO = YOfPrice(b.Open);
            float yC = YOfPrice(b.Close);

            c.DrawLine(x, yH, x, yL, up ? upWick : dnWick);

            float top = Math.Min(yO, yC);
            float bh = Math.Max(1.2f, Math.Abs(yC - yO));
            var rect = new SKRect(x - bodyW * 0.5f, top, x + bodyW * 0.5f, top + bh);
            if (bodyW >= 4.5f && bh >= 3f)
                c.DrawRoundRect(rect, 0.9f, 0.9f, up ? upPaint : dnPaint);
            else
                c.DrawRect(rect, up ? upPaint : dnPaint);
        }

        // 3d. MA20 / EMA50 平滑抗锯齿曲线
        if (s.ShowMa20) DrawLineSeries(c, s.Ma20, i0, i1, Ma20Color, 1.55f, XOf, YOfPrice);
        if (s.ShowEma50) DrawLineSeries(c, s.Ema50, i0, i1, Ema50Color, 1.55f, XOf, YOfPrice);

        // 3e. 最新价水平虚线
        var lastBar = s.Bars[^1];
        bool lastUp = lastBar.Close >= lastBar.Open;
        SKColor lastCol = lastUp ? UpColor : DownColor;
        float lastY = MathF.Round(YOfPrice(lastBar.Close)) + 0.5f;
        if (lastY >= 0 && lastY <= plotH)
        {
            using var dashPaint = new SKPaint
            {
                Color = lastCol.WithAlpha(0xB8),
                StrokeWidth = 1f,
                PathEffect = Dash3x3,
            };
            c.DrawLine(0, lastY, plotW, lastY, dashPaint);
        }

        // 3f. 十字光标虚线（计算全局悬停索引，贯穿主图与副图）
        int hoverIdx = -1;
        float hoverX = 0, hoverY = 0;
        if (s.IsHovering && s.HoverPt.X >= 0 && s.HoverPt.X <= plotW && s.HoverPt.Y >= 0 && s.HoverPt.Y <= totalChartH)
        {
            hoverIdx = Math.Clamp((int)Math.Round(startIdx + (s.HoverPt.X / plotW) * s.VisibleCount), 0, n - 1);
            hoverX = MathF.Round(XOf(hoverIdx)) + 0.5f;
            hoverY = MathF.Round((float)s.HoverPt.Y) + 0.5f;

            using var chPaint = new SKPaint
            {
                Color = crossCol,
                StrokeWidth = 1f,
                PathEffect = Dash4x4,
            };
            c.DrawLine(hoverX, 0, hoverX, plotH, chPaint);
            if (hoverY <= plotH)
                c.DrawLine(0, hoverY, plotW, hoverY, chPaint);
        }

        // 3g. 左上角指标图例（跟随十字光标实时读数）
        int legendIdx = hoverIdx >= 0 ? hoverIdx : n - 1;
        float lx = 10f;
        float ly = 16f;
        legendPaint.TextAlign = SKTextAlign.Left;
        if (s.ShowMa20 && !double.IsNaN(s.Ma20[legendIdx]))
        {
            string t = $"MA20  {FmtPrice(s.Ma20[legendIdx])}";
            legendPaint.Color = Ma20Color;
            c.DrawText(t, lx, ly, legendPaint);
            lx += legendPaint.MeasureText(t) + 14f;
        }
        if (s.ShowEma50 && !double.IsNaN(s.Ema50[legendIdx]))
        {
            string t = $"EMA50  {FmtPrice(s.Ema50[legendIdx])}";
            legendPaint.Color = Ema50Color;
            c.DrawText(t, lx, ly, legendPaint);
            lx += legendPaint.MeasureText(t) + 14f;
        }
        if (s.ShowBoll && !double.IsNaN(s.BollUp[legendIdx]))
        {
            string t = $"BOLL  {FmtPrice(s.BollUp[legendIdx])} / {FmtPrice(s.BollDn[legendIdx])}";
            legendPaint.Color = BollLineColor;
            c.DrawText(t, lx, ly, legendPaint);
        }

        c.Restore();

        // 3h. 副图 1：MACD (12, 26, 9) 联动渲染
        if (drawMacd)
        {
            DrawMacdSubPane(c, s, i0, i1, plotW, macdTop, macdH, barStep, XOf, hoverIdx, hoverX, crossCol, axisPaint, legendPaint, gridPaint);
        }

        // 3i. 副图 2：RSI (14) 联动渲染
        if (drawRsi)
        {
            DrawRsiSubPane(c, s, i0, i1, plotW, rsiTop, rsiH, XOf, hoverIdx, hoverX, crossCol, axisPaint, legendPaint, gridPaint);
        }

        // 4. 右轴最新价高亮胶囊
        if (lastY >= 8f && lastY <= plotH - 8f)
        {
            DrawAxisPill(c, plotW + 3f, lastY - 9.5f, rightW - 6f, 19f, lastCol, SKColors.White, FmtPrice(lastBar.Close), boldPaint);
        }

        // 5. 十字光标右轴价格胶囊 + 底轴时间胶囊 + 智能避让玻璃 OHLCV/指标悬浮卡
        if (hoverIdx >= 0)
        {
            double hoverPx = maxP - ((hoverY - priceTop) / priceSpanH) * (maxP - minP);
            if (hoverY >= priceTop - 4f && hoverY <= priceBottom + 4f)
            {
                DrawAxisPill(c, plotW + 3f, hoverY - 9.5f, rightW - 6f, 19f, crossTagBg, SKColors.White, FmtPrice(hoverPx), boldPaint);
            }
            string tsLbl = FmtTsShort(s.Bars[hoverIdx].Ts, s.Interval);
            float tw = Math.Max(78f, boldPaint.MeasureText(tsLbl) + 16f);
            float tx = Math.Clamp(hoverX - tw * 0.5f, 2f, Math.Max(2f, plotW - tw - 2f));
            DrawAxisPill(c, tx, totalChartH + 3f, tw, 20f, crossTagBg, SKColors.White, tsLbl, boldPaint);

            DrawHoverTooltipCard(c, s, hoverIdx, hoverX, Math.Clamp(hoverY, 24f, plotH - 20f), plotW, plotH);
        }

        // 6. 原生 120fps 磨砂加载遮罩
        if (s.Loading)
            DrawLoadingOverlay(c, w, h, s.IsLight, s.LoadingText, s.SpinAngleDeg);
    }

    private static void DrawMacdSubPane(
        SKCanvas c, KlineRenderState s, int i0, int i1, float plotW, float top, float height, float barStep,
        Func<double, float> xOf, int hoverIdx, float hoverX, SKColor crossCol, SKPaint axisPaint, SKPaint legendPaint, SKPaint gridPaint)
    {
        double maxAbs = 1e-6;
        for (int i = i0; i <= i1; i++)
        {
            if (double.IsFinite(s.MacdDif[i])) maxAbs = Math.Max(maxAbs, Math.Abs(s.MacdDif[i]));
            if (double.IsFinite(s.MacdDea[i])) maxAbs = Math.Max(maxAbs, Math.Abs(s.MacdDea[i]));
            if (double.IsFinite(s.MacdHist[i])) maxAbs = Math.Max(maxAbs, Math.Abs(s.MacdHist[i]));
        }
        maxAbs *= 1.15;

        float padTop = 18f;
        float padBot = 6f;
        float spanH = Math.Max(16f, height - padTop - padBot);
        float zeroY = top + padTop + spanH * 0.5f;
        float YOf(double v) => (float)(zeroY - (v / maxAbs) * (spanH * 0.5));

        c.Save();
        c.ClipRect(new SKRect(0, top, plotW, top + height));
        c.DrawLine(0, MathF.Round(zeroY) + 0.5f, plotW, MathF.Round(zeroY) + 0.5f, gridPaint);

        float histW = Math.Clamp(barStep * 0.62f, 1.2f, 14f);
        using var hUp = new SKPaint { Color = UpColor.WithAlpha(0x9C), Style = SKPaintStyle.Fill };
        using var hDn = new SKPaint { Color = DownColor.WithAlpha(0x9C), Style = SKPaintStyle.Fill };
        for (int i = i0; i <= i1; i++)
        {
            double v = s.MacdHist[i];
            if (!double.IsFinite(v)) continue;
            float x = xOf(i);
            float y = YOf(v);
            float t = Math.Min(zeroY, y);
            float bh = Math.Max(1f, Math.Abs(y - zeroY));
            c.DrawRect(x - histW * 0.5f, t, histW, bh, v >= 0 ? hUp : hDn);
        }

        DrawLineSeries(c, s.MacdDif, i0, i1, Ma20Color, 1.3f, xOf, YOf);
        DrawLineSeries(c, s.MacdDea, i0, i1, Ema50Color, 1.3f, xOf, YOf);

        if (hoverIdx >= 0)
        {
            using var chP = new SKPaint { Color = crossCol, StrokeWidth = 1f, PathEffect = Dash4x4 };
            c.DrawLine(hoverX, top, hoverX, top + height, chP);
        }

        int li = hoverIdx >= 0 ? hoverIdx : s.Bars.Count - 1;
        legendPaint.TextAlign = SKTextAlign.Left;
        float lx = 10f;
        float ly = top + 13.5f;
        legendPaint.Color = s.IsLight ? new SKColor(0x47, 0x55, 0x69) : new SKColor(0x94, 0xA3, 0xB8);
        c.DrawText("MACD(12,26,9)", lx, ly, legendPaint);
        lx += legendPaint.MeasureText("MACD(12,26,9)") + 10f;
        if (li >= 0 && double.IsFinite(s.MacdDif[li]))
        {
            string s1 = $"DIF {s.MacdDif[li]:0.000}";
            legendPaint.Color = Ma20Color; c.DrawText(s1, lx, ly, legendPaint); lx += legendPaint.MeasureText(s1) + 10f;
            string s2 = $"DEA {s.MacdDea[li]:0.000}";
            legendPaint.Color = Ema50Color; c.DrawText(s2, lx, ly, legendPaint); lx += legendPaint.MeasureText(s2) + 10f;
            string s3 = $"HIST {s.MacdHist[li]:0.000}";
            legendPaint.Color = s.MacdHist[li] >= 0 ? UpColor : DownColor; c.DrawText(s3, lx, ly, legendPaint);
        }
        c.Restore();

        // 右轴刻度
        axisPaint.TextAlign = SKTextAlign.Left;
        c.DrawText(maxAbs.ToString("0.##", CultureInfo.InvariantCulture), plotW + 8f, top + padTop + 4f, axisPaint);
        c.DrawText("0", plotW + 8f, zeroY + 4f, axisPaint);
        c.DrawText((-maxAbs).ToString("0.##", CultureInfo.InvariantCulture), plotW + 8f, top + height - 4f, axisPaint);
    }

    private static void DrawRsiSubPane(
        SKCanvas c, KlineRenderState s, int i0, int i1, float plotW, float top, float height,
        Func<double, float> xOf, int hoverIdx, float hoverX, SKColor crossCol, SKPaint axisPaint, SKPaint legendPaint, SKPaint gridPaint)
    {
        float padTop = 18f;
        float padBot = 6f;
        float spanH = Math.Max(16f, height - padTop - padBot);
        float YOf(double v) => (float)(top + padTop + (100.0 - Math.Clamp(v, 0, 100)) / 100.0 * spanH);

        float y70 = MathF.Round(YOf(70)) + 0.5f;
        float y30 = MathF.Round(YOf(30)) + 0.5f;

        c.Save();
        c.ClipRect(new SKRect(0, top, plotW, top + height));

        using var bandFill = new SKPaint { Color = new SKColor(0xA7, 0x8B, 0xFA, 0x10), Style = SKPaintStyle.Fill };
        c.DrawRect(0, y70, plotW, y30 - y70, bandFill);
        using var dash = new SKPaint { Color = gridPaint.Color.WithAlpha(0x36), StrokeWidth = 1f, PathEffect = Dash3x3 };
        c.DrawLine(0, y70, plotW, y70, dash);
        c.DrawLine(0, y30, plotW, y30, dash);

        DrawLineSeries(c, s.Rsi14, i0, i1, new SKColor(0xA7, 0x8B, 0xFA), 1.45f, xOf, YOf);

        if (hoverIdx >= 0)
        {
            using var chP = new SKPaint { Color = crossCol, StrokeWidth = 1f, PathEffect = Dash4x4 };
            c.DrawLine(hoverX, top, hoverX, top + height, chP);
        }

        int li = hoverIdx >= 0 ? hoverIdx : s.Bars.Count - 1;
        legendPaint.TextAlign = SKTextAlign.Left;
        string rTxt = li >= 0 && double.IsFinite(s.Rsi14[li]) ? $"RSI(14)  {s.Rsi14[li]:F1}" : "RSI(14)  --";
        legendPaint.Color = new SKColor(0xA7, 0x8B, 0xFA);
        c.DrawText(rTxt, 10f, top + 13.5f, legendPaint);
        c.Restore();

        axisPaint.TextAlign = SKTextAlign.Left;
        c.DrawText("70", plotW + 8f, y70 + 4f, axisPaint);
        c.DrawText("30", plotW + 8f, y30 + 4f, axisPaint);
    }

    private static void DrawHoverTooltipCard(SKCanvas c, KlineRenderState s, int idx, float hoverX, float hoverY, float plotW, float plotH)
    {
        if (plotW < 260f || plotH < 140f) return;
        var b = s.Bars[idx];
        double chg = b.Open > 0 ? (b.Close - b.Open) / b.Open * 100.0 : 0.0;
        var rows = new List<(string K, string V, SKColor? Col)>
        {
            (LocaleService.Tr("开盘"), FmtPrice(b.Open), null),
            (LocaleService.Tr("最高"), FmtPrice(b.High), null),
            (LocaleService.Tr("最低"), FmtPrice(b.Low), null),
            (LocaleService.Tr("收盘"), FmtPrice(b.Close), b.Close >= b.Open ? UpColor : DownColor),
            (LocaleService.Tr("涨跌"), $"{(chg >= 0 ? "+" : "")}{chg:0.00}%", chg >= 0 ? UpColor : DownColor),
            (LocaleService.Tr("成交量"), FmtVolume(b.Volume), null),
        };
        if (s.ShowMa20 && double.IsFinite(s.Ma20[idx])) rows.Add(("MA20", FmtPrice(s.Ma20[idx]), Ma20Color));
        if (s.ShowEma50 && double.IsFinite(s.Ema50[idx])) rows.Add(("EMA50", FmtPrice(s.Ema50[idx]), Ema50Color));
        if (s.ShowMacd && double.IsFinite(s.MacdDif[idx])) rows.Add(("MACD", $"{s.MacdDif[idx]:0.000}", Ma20Color));
        if (s.ShowRsi && double.IsFinite(s.Rsi14[idx])) rows.Add(("RSI(14)", $"{s.Rsi14[idx]:F1}", new SKColor(0xA7, 0x8B, 0xFA)));

        float cardW = 158f;
        float rowH = 16.5f;
        float cardH = 26f + rows.Count * rowH + 6f;
        float cx = hoverX + 16f + cardW <= plotW - 6f ? hoverX + 16f : Math.Max(8f, hoverX - cardW - 16f);
        float cy = Math.Clamp(hoverY - cardH * 0.4f, 28f, Math.Max(28f, plotH - cardH - 8f));

        var rect = new SKRect(cx, cy, cx + cardW, cy + cardH);
        using var bgP = new SKPaint
        {
            Color = s.IsLight ? new SKColor(0xFF, 0xFF, 0xFF, 0xE6) : new SKColor(0x16, 0x19, 0x22, 0xE2),
            Style = SKPaintStyle.Fill,
            IsAntialias = true,
        };
        using var bdP = new SKPaint
        {
            Color = s.IsLight ? new SKColor(0x0F, 0x17, 0x2A, 0x24) : new SKColor(0xFF, 0xFF, 0xFF, 0x22),
            Style = SKPaintStyle.Stroke,
            StrokeWidth = 1f,
            IsAntialias = true,
        };
        c.DrawRoundRect(rect, 8f, 8f, bgP);
        c.DrawRoundRect(rect, 8f, 8f, bdP);

        SKColor kCol = s.IsLight ? new SKColor(0x64, 0x74, 0x8B) : new SKColor(0x94, 0xA3, 0xB8);
        SKColor vCol = s.IsLight ? new SKColor(0x0F, 0x17, 0x2A) : new SKColor(0xF1, 0xF5, 0xF9);
        using var hdrP = MakeTextPaint(UiSemiBold, 10.5f, vCol);
        using var keyP = MakeTextPaint(UiRegular, 10.5f, kCol);
        using var valP = MakeTextPaint(UiSemiBold, 10.5f, vCol, SKTextAlign.Right);

        c.DrawText(FmtTsFull(b.Ts), cx + 10f, cy + 16f, hdrP);
        using var divP = new SKPaint { Color = bdP.Color, StrokeWidth = 1f };
        c.DrawLine(cx + 8f, cy + 22f, cx + cardW - 8f, cy + 22f, divP);

        float ry = cy + 36f;
        foreach (var (k, v, col) in rows)
        {
            c.DrawText(k, cx + 10f, ry, keyP);
            valP.Color = col ?? vCol;
            c.DrawText(v, cx + cardW - 10f, ry, valP);
            ry += rowH;
        }
    }

    private static void DrawLineSeries(SKCanvas c, double[] values, int i0, int i1, SKColor color, float width, Func<double, float> xOf, Func<double, float> yOf)
    {
        using var path = new SKPath();
        bool started = false;
        for (int i = i0; i <= i1; i++)
        {
            double v = values[i];
            if (double.IsNaN(v) || !double.IsFinite(v)) { started = false; continue; }
            float x = xOf(i);
            float y = yOf(v);
            if (!started) { path.MoveTo(x, y); started = true; }
            else path.LineTo(x, y);
        }
        using var paint = new SKPaint
        {
            Color = color,
            Style = SKPaintStyle.Stroke,
            StrokeWidth = width,
            StrokeJoin = SKStrokeJoin.Round,
            StrokeCap = SKStrokeCap.Round,
            IsAntialias = true,
        };
        c.DrawPath(path, paint);
    }

    private static void DrawBollinger(SKCanvas c, double[] up, double[] dn, int i0, int i1, Func<double, float> xOf, Func<double, float> yOf)
    {
        var ptsUp = new List<SKPoint>();
        var ptsDn = new List<SKPoint>();
        for (int i = i0; i <= i1; i++)
        {
            if (double.IsNaN(up[i]) || double.IsNaN(dn[i])) continue;
            float x = xOf(i);
            ptsUp.Add(new SKPoint(x, yOf(up[i])));
            ptsDn.Add(new SKPoint(x, yOf(dn[i])));
        }
        if (ptsUp.Count < 2) return;

        using var fillPath = new SKPath();
        fillPath.MoveTo(ptsUp[0]);
        for (int i = 1; i < ptsUp.Count; i++) fillPath.LineTo(ptsUp[i]);
        for (int i = ptsDn.Count - 1; i >= 0; i--) fillPath.LineTo(ptsDn[i]);
        fillPath.Close();
        using var fillPaint = new SKPaint { Color = BollFillColor, Style = SKPaintStyle.Fill, IsAntialias = true };
        c.DrawPath(fillPath, fillPaint);

        using var linePaint = new SKPaint
        {
            Color = BollLineColor,
            Style = SKPaintStyle.Stroke,
            StrokeWidth = 1.1f,
            PathEffect = Dash4x3,
            IsAntialias = true,
        };
        using var pUp = new SKPath();
        pUp.MoveTo(ptsUp[0]);
        for (int i = 1; i < ptsUp.Count; i++) pUp.LineTo(ptsUp[i]);
        c.DrawPath(pUp, linePaint);

        using var pDn = new SKPath();
        pDn.MoveTo(ptsDn[0]);
        for (int i = 1; i < ptsDn.Count; i++) pDn.LineTo(ptsDn[i]);
        c.DrawPath(pDn, linePaint);
    }

    internal static SKPaint MakeTextPaint(SKTypeface tf, float size, SKColor color, SKTextAlign align = SKTextAlign.Left) => new()
    {
        Typeface = tf,
        TextSize = size,
        Color = color,
        TextAlign = align,
        IsAntialias = true,
        SubpixelText = true,
        LcdRenderText = false,
        HintingLevel = SKPaintHinting.Slight,
    };

    internal static void DrawAxisPill(SKCanvas c, float x, float y, float w, float h, SKColor bg, SKColor fg, string text, SKPaint textPaint)
    {
        using var bgP = new SKPaint { Color = bg, Style = SKPaintStyle.Fill, IsAntialias = true };
        c.DrawRoundRect(new SKRect(x, y, x + w, y + h), 4f, 4f, bgP);
        textPaint.Color = fg;
        textPaint.TextAlign = SKTextAlign.Center;
        c.DrawText(text, x + w * 0.5f, y + h * 0.5f + 4f, textPaint);
    }

    internal static void DrawLoadingOverlay(SKCanvas c, float w, float h, bool isLight, string text, float angleDeg)
    {
        using var veil = new SKPaint
        {
            Color = isLight ? new SKColor(0xF8, 0xFA, 0xFC, 0x9E) : new SKColor(0x10, 0x12, 0x18, 0x8E),
            Style = SKPaintStyle.Fill,
        };
        c.DrawRect(0, 0, w, h, veil);

        using var txtP = MakeTextPaint(
            UiSemiBold,
            12f,
            isLight ? new SKColor(0x1E, 0x29, 0x3B, 0xFF) : new SKColor(0xE2, 0xE8, 0xF0, 0xFF));
        string label = LocaleService.Tr(string.IsNullOrWhiteSpace(text) ? "正在加载…" : text);
        float tw = txtP.MeasureText(label);
        float pillW = tw + 56f;
        float pillH = 36f;
        float px = (w - pillW) * 0.5f;
        float py = (h - pillH) * 0.5f;

        using var cardBg = new SKPaint
        {
            Color = isLight ? new SKColor(0xFF, 0xFF, 0xFF, 0xEB) : new SKColor(0x1D, 0x20, 0x28, 0xEB),
            Style = SKPaintStyle.Fill,
            IsAntialias = true,
        };
        using var cardBd = new SKPaint
        {
            Color = isLight ? new SKColor(0x0F, 0x17, 0x2A, 0x20) : new SKColor(0xFF, 0xFF, 0xFF, 0x22),
            Style = SKPaintStyle.Stroke,
            StrokeWidth = 1f,
            IsAntialias = true,
        };
        var rect = new SKRect(px, py, px + pillW, py + pillH);
        c.DrawRoundRect(rect, 18f, 18f, cardBg);
        c.DrawRoundRect(rect, 18f, 18f, cardBd);

        // 旋转加载环
        float cx = px + 22f;
        float cy = py + pillH * 0.5f;
        float r = 7.5f;
        using var trackP = new SKPaint { Color = new SKColor(0x3B, 0x82, 0xF6, 0x3D), Style = SKPaintStyle.Stroke, StrokeWidth = 2.2f, IsAntialias = true };
        c.DrawCircle(cx, cy, r, trackP);
        using var arcP = new SKPaint { Color = new SKColor(0x3B, 0x82, 0xF6, 0xFF), Style = SKPaintStyle.Stroke, StrokeWidth = 2.2f, StrokeCap = SKStrokeCap.Round, IsAntialias = true };
        using var arcPath = new SKPath();
        arcPath.AddArc(new SKRect(cx - r, cy - r, cx + r, cy + r), angleDeg, 105f);
        c.DrawPath(arcPath, arcP);

        c.DrawText(label, px + 38f, py + pillH * 0.5f + 4.2f, txtP);
    }

    internal static double NiceStep(double range, int targetTicks)
    {
        if (range <= 0 || !double.IsFinite(range)) return 1.0;
        double rough = range / Math.Max(1, targetTicks);
        double pow10 = Math.Pow(10, Math.Floor(Math.Log10(rough)));
        double frac = rough / pow10;
        double nice = frac <= 1.2 ? 1.0 : frac <= 2.4 ? 2.0 : frac <= 5.5 ? 5.0 : 10.0;
        return nice * pow10;
    }

    private static string FmtPrice(double v)
    {
        if (!double.IsFinite(v)) return "--";
        double a = Math.Abs(v);
        if (a >= 1000) return v.ToString("N2", CultureInfo.InvariantCulture);
        if (a >= 1) return v.ToString("0.00", CultureInfo.InvariantCulture);
        if (a >= 0.01) return v.ToString("0.0000", CultureInfo.InvariantCulture);
        return v.ToString("0.00000", CultureInfo.InvariantCulture);
    }

    private static string FmtVolume(double v)
    {
        if (!double.IsFinite(v) || v <= 0) return "0";
        if (v >= 1_000_000_000) return $"{v / 1_000_000_000:0.##}B";
        if (v >= 1_000_000) return $"{v / 1_000_000:0.##}M";
        if (v >= 1_000) return $"{v / 1_000:0.##}K";
        return v.ToString("0.##", CultureInfo.InvariantCulture);
    }

    private static string FmtTsAxis(long ts, string interval)
    {
        if (ts <= 0) return "";
        long sec = ts > 100_000_000_000L ? ts / 1000L : ts;
        var dt = DateTimeOffset.FromUnixTimeSeconds(sec).ToLocalTime();
        string iv = (interval ?? "").ToLowerInvariant();
        if (iv is "1d" or "1w" or "1mo") return dt.ToString("MM-dd");
        return dt.Hour == 0 && dt.Minute == 0
            ? (LocaleService.IsEnglish ? dt.ToString("MMM d", CultureInfo.InvariantCulture) : dt.ToString("M月d日"))
            : dt.ToString("HH:mm");
    }

    private static string FmtTsShort(long ts, string interval)
    {
        if (ts <= 0) return "";
        long sec = ts > 100_000_000_000L ? ts / 1000L : ts;
        var dt = DateTimeOffset.FromUnixTimeSeconds(sec).ToLocalTime();
        string iv = (interval ?? "").ToLowerInvariant();
        return iv is "1d" or "1w" or "1mo" ? dt.ToString("yyyy-MM-dd") : dt.ToString("MM-dd HH:mm");
    }

    private static string FmtTsFull(long ts)
    {
        if (ts <= 0) return "";
        long sec = ts > 100_000_000_000L ? ts / 1000L : ts;
        return DateTimeOffset.FromUnixTimeSeconds(sec).ToLocalTime().ToString("yyyy-MM-dd HH:mm");
    }
}




