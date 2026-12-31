using System.Globalization;
using System.Text.Json;
using PrismQuantDesktop.Services;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Input;
using Avalonia.Media;
using Avalonia.Platform;
using Avalonia.Rendering.SceneGraph;
using Avalonia.Skia;
using Avalonia.Threading;
using SkiaSharp;

namespace PrismQuantDesktop.Controls;

/// <summary>
/// 120fps 纯 Skia GPU 真亚克力 N×N 矩阵热力图控件：
/// - CorrelationMode=true：-1.0 ~ +1.0 红蓝对称色阶（多因子相关性热力矩阵）
/// - CorrelationMode=false：0.0 ~ 1.0 概率热力色阶（HMM 4×4 马尔可夫状态转移矩阵）
/// </summary>
public sealed class SkiaMatrixHeatmap : Control
{
    private static SKTypeface UiRegular = SKTypeface.FromFamilyName("Microsoft YaHei UI", SKFontStyleWeight.Normal, SKFontStyleWidth.Normal, SKFontStyleSlant.Upright) ?? SKTypeface.Default;
    private static SKTypeface UiSemiBold = SKTypeface.FromFamilyName("Microsoft YaHei UI", SKFontStyleWeight.SemiBold, SKFontStyleWidth.Normal, SKFontStyleSlant.Upright) ?? SKTypeface.Default;
    private static event Action? GlobalFontChanged;

    internal static void SetGlobalFont(SKTypeface? reg, SKTypeface? bold)
    {
        if (reg != null) UiRegular = reg;
        if (bold != null) UiSemiBold = bold;
        GlobalFontChanged?.Invoke();
    }

    private string[] _rowLabels = [];
    private string[] _colLabels = [];
    private double[,] _values = new double[0, 0];
    private int _hoverRow = -1, _hoverCol = -1;
    private float _gridLeft, _gridTop, _cellW, _cellH;
    private bool _isLight;

    public bool CorrelationMode { get; set; } = true;
    public bool ShowPercent { get; set; }
    internal bool NumberedAxes { get; init; }
    public string EmptyText { get; set; } = "暂无矩阵数据";
    public bool IsLightTheme { get => _isLight; set { _isLight = value; InvalidateVisual(); } }

    public SkiaMatrixHeatmap()
    {
        ClipToBounds = true;
        AttachedToVisualTree += (_, _) =>
        {
            GlobalFontChanged -= OnFontChanged;
            GlobalFontChanged += OnFontChanged;
            InvalidateVisual();
        };
        DetachedFromVisualTree += (_, _) => GlobalFontChanged -= OnFontChanged;
    }

    private void OnFontChanged() => Dispatcher.UIThread.Post(InvalidateVisual);

    public bool SetCorrelation(JsonElement matrix)
    {
        var names = matrix.GetArr("labels").Select(x => x.ValueKind == JsonValueKind.String ? x.GetString() ?? "" : "").ToArray();
        var rows = matrix.GetArr("values");
        bool Clear()
        {
            SetMatrix([], [], new double[0, 0]);
            return false;
        }
        if (names.Length < 2 || names.Any(string.IsNullOrWhiteSpace) || names.Length != rows.Count ||
            rows.Any(r => r.ValueKind != JsonValueKind.Array || r.GetArrayLength() != names.Length)) return Clear();
        var values = new double[names.Length, names.Length];
        for (int i = 0; i < names.Length; i++)
        {
            int j = 0;
            foreach (var cell in rows[i].EnumerateArray())
            {
                if (cell.ValueKind != JsonValueKind.Number || !cell.TryGetDouble(out var x) || x is < -1 or > 1) return Clear();
                values[i, j++] = x;
            }
        }
        SetMatrix(names, names, values);
        return true;
    }

    public void SetMatrix(string[] rowLabels, string[] colLabels, double[,] values)
    {
        _hoverRow = _hoverCol = -1;
        ToolTip.SetTip(this, null);
        _rowLabels = rowLabels ?? [];
        _colLabels = colLabels ?? [];
        _values = values ?? new double[0, 0];
        InvalidateVisual();
    }

    protected override void OnPointerMoved(PointerEventArgs e)
    {
        base.OnPointerMoved(e);
        if (_cellW <= 1 || _cellH <= 1) return;
        var p = e.GetPosition(this);
        int c = (int)Math.Floor((p.X - _gridLeft) / _cellW);
        int r = (int)Math.Floor((p.Y - _gridTop) / _cellH);
        if (r < 0 || r >= _values.GetLength(0) || c < 0 || c >= _values.GetLength(1)) { r = -1; c = -1; }
        if (r != _hoverRow || c != _hoverCol)
        {
            _hoverRow = r; _hoverCol = c;
            string? tip = null;
            if (r >= 0 && r < _rowLabels.Length && c >= 0 && c < _colLabels.Length)
            {
                double value = _values[r, c];
                string display = !double.IsFinite(value) ? "—" : value.ToString(ShowPercent ? "P2" : "0.0000", CultureInfo.InvariantCulture);
                tip = $"{_rowLabels[r]}  ×  {_colLabels[c]}\n{display}";
            }
            ToolTip.SetTip(this, tip);
            InvalidateVisual();
        }
    }

    protected override void OnPointerExited(PointerEventArgs e)
    {
        base.OnPointerExited(e);
        ToolTip.SetTip(this, null);
        if (_hoverRow != -1 || _hoverCol != -1) { _hoverRow = -1; _hoverCol = -1; InvalidateVisual(); }
    }

    public override void Render(DrawingContext context)
    {
        base.Render(context);
        if (Bounds.Width < 30 || Bounds.Height < 30) return;
        int rows = _values.GetLength(0);
        int cols = _values.GetLength(1);
        float w = (float)Bounds.Width;
        float h = (float)Bounds.Height;
        _gridLeft = NumberedAxes ? 34f : Math.Clamp(w * 0.20f, 54f, 92f);
        _gridTop = 24f;
        _cellW = cols > 0 ? Math.Max(0f, (w - _gridLeft - 8f) / cols) : 0;
        _cellH = rows > 0 ? Math.Max(0f, (h - _gridTop - 8f) / rows) : 0;
        context.Custom(new MatrixDrawOp(new Rect(0, 0, w, h), _rowLabels, _colLabels, _values, _gridLeft, _gridTop, _cellW, _cellH, _hoverRow, _hoverCol, CorrelationMode, ShowPercent, EmptyText, _isLight, NumberedAxes));
    }

    private sealed class MatrixDrawOp(
        Rect bounds, string[] rLbl, string[] cLbl, double[,] vals,
        float gx, float gy, float cw, float ch,
        int hRow, int hCol, bool corrMode, bool showPct, string emptyText, bool isLight, bool numbered) : ICustomDrawOperation
    {
        public Rect Bounds => bounds;
        public void Dispose() { }
        public bool Equals(ICustomDrawOperation? other) => false;
        public bool HitTest(Point p) => bounds.Contains(p);

        public void Render(ImmediateDrawingContext context)
        {
            var leaseFeature = context.TryGetFeature<ISkiaSharpApiLeaseFeature>();
            if (leaseFeature == null) return;
            using var lease = leaseFeature.Lease();
            var c = lease.SkCanvas;
            float w = (float)bounds.Width;
            float h = (float)bounds.Height;
            if (w < 24f || h < 24f) return;

            SKColor txtP = isLight ? new SKColor(0x1E, 0x29, 0x3B) : new SKColor(0xE2, 0xE8, 0xF0);
            SKColor txtM = isLight ? new SKColor(0x64, 0x74, 0x8B) : new SKColor(0x94, 0xA3, 0xB8);

            using var lblPaint = KlineChartControl.MakeTextPaint(UiRegular, 10.5f, txtM);
            using var valPaint = KlineChartControl.MakeTextPaint(UiSemiBold, 10.8f, SKColors.White, SKTextAlign.Center);

            int rows = vals.GetLength(0);
            int cols = vals.GetLength(1);
            if (rows == 0 || cols == 0)
            {
                lblPaint.TextAlign = SKTextAlign.Center;
                c.DrawText(LocaleService.Tr(emptyText), w * 0.5f, h * 0.5f + 4f, lblPaint);
                return;
            }

            // 列头
            lblPaint.TextAlign = SKTextAlign.Center;
            for (int j = 0; j < cols; j++)
            {
                string t = numbered ? (j + 1).ToString("00") : j < cLbl.Length ? cLbl[j] : $"C{j + 1}";
                lblPaint.Color = j == hCol ? txtP : txtM;
                c.DrawText(Trunc(LocaleService.Tr(t), lblPaint, cw - 4f), gx + j * cw + cw * 0.5f, gy - 7f, lblPaint);
            }

            // 行头与矩阵格
            float gap = 3f;
            for (int i = 0; i < rows; i++)
            {
                string rt = numbered ? (i + 1).ToString("00") : i < rLbl.Length ? rLbl[i] : $"R{i + 1}";
                lblPaint.TextAlign = SKTextAlign.Right;
                lblPaint.Color = i == hRow ? txtP : txtM;
                if (ch >= 13) c.DrawText(Trunc(LocaleService.Tr(rt), lblPaint, gx - 8f), gx - 6f, gy + i * ch + ch * 0.5f + 3.8f, lblPaint);

                for (int j = 0; j < cols; j++)
                {
                    double v = vals[i, j];
                    var rect = new SKRect(gx + j * cw + gap * 0.5f, gy + i * ch + gap * 0.5f, gx + (j + 1) * cw - gap * 0.5f, gy + (i + 1) * ch - gap * 0.5f);
                    bool hi = i == hRow && j == hCol;
                    bool cross = i == hRow || j == hCol;

                    SKColor fill = CellColor(v, corrMode, isLight);
                    using var fp = new SKPaint { Color = fill, Style = SKPaintStyle.Fill, IsAntialias = true };
                    c.DrawRoundRect(rect, 4f, 4f, fp);

                    if (hi || cross)
                    {
                        using var bp = new SKPaint
                        {
                            Color = hi ? new SKColor(0xFF, 0xFF, 0xFF, 0xD8) : new SKColor(0x60, 0xA5, 0xFA, 0x66),
                            Style = SKPaintStyle.Stroke, StrokeWidth = hi ? 1.5f : 1f, IsAntialias = true,
                        };
                        c.DrawRoundRect(rect, 4f, 4f, bp);
                    }

                    string txt = !double.IsFinite(v) ? "--"
                        : showPct ? $"{v * 100.0:F1}%"
                        : Math.Abs(v) < .005 ? "0.00" : v.ToString("0.00", CultureInfo.InvariantCulture);
                    valPaint.Color = isLight && Math.Abs(v) < 0.72 ? txtP : SKColors.White;
                    if (ch >= 16 && valPaint.MeasureText(txt) + 3 <= rect.Width)
                        c.DrawText(txt, rect.MidX, rect.MidY + 3.8f, valPaint);
                }
            }
        }

        private static SKColor CellColor(double v, bool corr, bool light)
        {
            if (!double.IsFinite(v)) return new SKColor(0x47, 0x55, 0x69, 0x33);
            if (corr)
            {
                double a = Math.Clamp(Math.Abs(v), 0, 1);
                byte alpha = (byte)(light ? (28 + a * 165) : (32 + a * 158));
                return v >= 0 ? new SKColor(0x3B, 0x82, 0xF6, alpha) : new SKColor(0xEF, 0x44, 0x44, alpha);
            }
            else
            {
                double p = Math.Clamp(v, 0, 1);
                byte alpha = (byte)(light ? (26 + p * 170) : (28 + p * 162));
                return p >= 0.5 ? new SKColor(0x10, 0xB9, 0x81, alpha) : new SKColor(0x38, 0xBD, 0xF8, alpha);
            }
        }

        private static string Trunc(string s, SKPaint p, float maxW)
        {
            if (maxW <= 0) return "";
            if (p.MeasureText(s) <= maxW) return s;
            while (s.Length > 0 && p.MeasureText(s + "…") > maxW) s = s[..^1];
            return s.Length == 0 ? "" : s + "…";
        }
    }
}
