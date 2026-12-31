using System.Globalization;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Controls.Documents;
using Avalonia.Input;
using Avalonia.Media;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Controls;

/// <summary>从最优价向外累计挂单，横轴按真实价格间距绘制，指针选取最近的实际档位。</summary>
internal sealed class DepthProfile : Control
{
    private QuoteDisplay.Depth? _levels;
    private string _title = "";
    private double? _cursor;

    public DepthProfile()
    {
        ClipToBounds = true;
        Cursor = new Cursor(StandardCursorType.Cross);
    }

    public void Update(QuoteDisplay.Depth? depth, string title)
    {
        _levels = depth;
        _title = title;
        InvalidateVisual();
    }

    protected override void OnPointerMoved(PointerEventArgs e)
    {
        base.OnPointerMoved(e);
        _cursor = e.GetPosition(this).X;
        InvalidateVisual();
    }

    protected override void OnPointerExited(PointerEventArgs e)
    {
        base.OnPointerExited(e);
        _cursor = null;
        InvalidateVisual();
    }

    public override void Render(DrawingContext context)
    {
        base.Render(context);
        double w = Bounds.Width, h = Bounds.Height;
        if (w < 130 || h < 80 || _levels is not { Bids.Count: > 0, Asks.Count: > 0 } book) return;

        var text = UiFactory.ResBrush("TextPrimaryBrush");
        var muted = UiFactory.ResBrush("TextSecondaryBrush");
        var gain = UiFactory.ResBrush("GainBrush");
        var loss = UiFactory.ResBrush("LossBrush");
        var rule = new Pen(UiFactory.ResBrush("BorderSubtleBrush"));
        var face = new Typeface(TextElement.GetFontFamily(this));
        void Print(string value, double x, double y, IBrush color, double align = 0, double size = 11)
        {
            var label = new FormattedText(value, CultureInfo.CurrentCulture, FlowDirection.LeftToRight, face, size, color);
            context.DrawText(label, new Point(Math.Clamp(x - align * label.Width, 0, Math.Max(0, w - label.Width)), y));
        }

        context.FillRectangle(Brushes.Transparent, new Rect(0, 0, w, h));
        double mid = (book.Ask + book.Bid) / 2;
        double left = book.Bids[^1].Price, right = book.Asks[^1].Price;
        double extent = Math.Max(right - mid, mid - left);
        double bids = book.Bids.Sum(p => p.Size ?? 0), asks = book.Asks.Sum(p => p.Size ?? 0);
        double peak = Math.Max(bids, asks);
        if (peak <= 0 || extent <= 0 || !double.IsFinite(peak + extent)) return;
        bool tall = h >= 220;
        double top = tall ? 72 : 33, bottom = h - 24;
        double X(double price) => w / 2 + (w / 2 - 16) * ((price - mid) / extent);
        double Y(double size) => bottom - (bottom - top) * (size / peak);
        string unit = book.Unit.Length == 0 ? "" : $" {book.Unit}";
        Print(_title, 12, 8, text, size: 12);
        if (tall)
        {
            Print($"买盘  {QuoteDisplay.Quantity(bids)}{unit}", 12, 34, gain, size: 14);
            Print($"卖盘  {QuoteDisplay.Quantity(asks)}{unit}", w - 12, 34, loss, 1, 14);
        }
        else if (w > 540 && !_cursor.HasValue)
        {
            Print($"买盘  {QuoteDisplay.Quantity(bids)}{unit}", w / 2 - 12, 8, gain, 1);
            Print($"卖盘  {QuoteDisplay.Quantity(asks)}{unit}", w / 2 + 12, 8, loss);
        }
        int ticks = tall ? 4 : 2;
        for (int i = 0; i <= ticks; i++)
        {
            double y = Y(peak * i / ticks);
            context.DrawLine(rule, new Point(12, y), new Point(w - 12, y));
        }
        context.DrawLine(rule, new(w / 2, top), new(w / 2, bottom));
        Print(QuoteDisplay.Price(left), X(left), bottom + 4, muted, .5);
        Print(QuoteDisplay.Price(right), X(right), bottom + 4, muted, .5);
        if (Math.Min(w / 2 - X(left), X(right) - w / 2) > 116)
            Print($"中间价  {QuoteDisplay.Price(mid)}", w / 2, bottom + 4, muted, .5);

        double nearest = double.MaxValue, hitX = 0, hitY = 0;
        IBrush hitColor = text;
        string detail = "";
        void DrawSide(List<(double Price, double? Size)> side, IBrush brush, string name)
        {
            var shape = new StreamGeometry();
            double sum = 0;
            using (var path = shape.Open())
            {
                path.BeginFigure(new Point(X(side[0].Price), bottom), true);
                foreach (var (price, size) in side)
                {
                    double x = X(price);
                    path.LineTo(new(x, Y(sum)));
                    sum += size ?? 0;
                    path.LineTo(new(x, Y(sum)));
                    if (_cursor is not double pointer || Math.Abs(pointer - x) >= nearest) continue;
                    nearest = Math.Abs(pointer - x);
                    hitX = x;
                    hitY = Y(sum);
                    hitColor = brush;
                    detail = $"{name}  {QuoteDisplay.Price(price)}   累计  {QuoteDisplay.Quantity(sum)}{unit}";
                }
                double end = X(side[^1].Price) + (name == "买" ? -4 : 4);
                path.LineTo(new(end, Y(sum)));
                path.LineTo(new(end, bottom), false);
                path.EndFigure(false);
            }
            using (context.PushOpacity(.15)) context.DrawGeometry(brush, null, shape);
            context.DrawGeometry(null, new Pen(brush, 1.7), shape);
        }

        DrawSide(book.Bids, gain, "买");
        DrawSide(book.Asks, loss, "卖");
        if (detail.Length > 0)
        {
            context.DrawLine(new Pen(hitColor), new(hitX, top), new(hitX, bottom));
            context.DrawEllipse(hitColor, null, new(hitX, hitY), 3.5, 3.5);
            Print(detail, w - 12, 8, hitColor, 1);
        }
        else if (w >= 490) Print($"买 {book.Bids.Count} / 卖 {book.Asks.Count} 档", w - 12, 8, muted, 1);
    }
}
