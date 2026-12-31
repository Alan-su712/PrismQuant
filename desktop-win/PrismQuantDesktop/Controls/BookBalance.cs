using Avalonia;
using Avalonia.Animation;
using Avalonia.Animation.Easings;
using Avalonia.Controls;
using Avalonia.Layout;
using Avalonia.Media;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Controls;

/// <summary>按可见档位的真实数量显示买卖占比。仅过渡图形，数值立即更新。</summary>
internal sealed class BookBalance : Grid
{
    private readonly TextBlock _bid = new() { Text = "买盘 —", FontSize = UiScale.Caption, [!TextBlock.ForegroundProperty] = UiFactory.DynRes("GainBrush") };
    private readonly TextBlock _ask = new() { Text = "卖盘 —", FontSize = UiScale.Caption, HorizontalAlignment = HorizontalAlignment.Right, [!TextBlock.ForegroundProperty] = UiFactory.DynRes("LossBrush") };
    private readonly Border _bar = new() { Height = 4, CornerRadius = new CornerRadius(2), ClipToBounds = true };
    private readonly ScaleTransform _fill = new(0, 1);

    public BookBalance()
    {
        RowDefinitions = new RowDefinitions("Auto,4");
        RowSpacing = UiScale.Unit;
        Children.Add(_bid);
        Children.Add(_ask);
        _bar.Child = new Border
        {
            [!Border.BackgroundProperty] = UiFactory.DynRes("GainBrush"),
            RenderTransformOrigin = RelativePoint.TopLeft,
            RenderTransform = _fill,
        };
        SetRow(_bar, 1);
        Children.Add(_bar);
        Update(0, 0);
    }

    public void Update(double? bidSize, double? askSize)
    {
        if (bidSize is not double bid || askSize is not double ask || !double.IsFinite(bid + ask)
            || bid + ask <= 0 || bid < 0 || ask < 0)
        {
            _bid.Text = "买盘 —";
            _ask.Text = "卖盘 —";
            _fill.Transitions = null;
            _fill.ScaleX = 0;
            _bar.Background = UiFactory.ResBrush("BorderHoverBrush");
            return;
        }

        double fraction = bid / (bid + ask);
        int pct = (int)Math.Round(fraction * 100);
        _bid.Text = pct == 0 && bid > 0 ? "买盘 <1%" : pct == 100 && ask > 0 ? "买盘 >99%" : $"买盘 {pct}%";
        _ask.Text = pct == 100 && ask > 0 ? "卖盘 <1%" : pct == 0 && bid > 0 ? "卖盘 >99%" : $"卖盘 {100 - pct}%";
        _bar.Background = UiFactory.ResBrush("LossBrush");
        if (!MotionEngine.Enabled) _fill.Transitions = null;
        _fill.ScaleX = fraction;
        if (_fill.Transitions == null && MotionEngine.Enabled)
            _fill.Transitions = new Transitions
            {
                new DoubleTransition { Property = ScaleTransform.ScaleXProperty, Duration = TimeSpan.FromMilliseconds(180), Easing = new CubicEaseOut() },
            };
    }
}
