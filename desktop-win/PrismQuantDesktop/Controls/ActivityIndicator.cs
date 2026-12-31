using System.Diagnostics;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Layout;
using Avalonia.Media;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Controls;

// 窗口实际重绘时才请求下一帧。隐藏、离树或减少动效后没有常驻计时器。
internal sealed class ActivityIndicator : Control
{
    private bool _pending;
    private readonly bool _track;
    private readonly bool _onAccent;
    internal ActivityIndicator(bool track = false, bool onAccent = false)
    {
        _track = track;
        _onAccent = onAccent;
        IsHitTestVisible = false;
        if (!track) Width = UiScale.Large;
        Height = track ? UiScale.Fine : UiScale.Heading;
        VerticalAlignment = track ? VerticalAlignment.Bottom : VerticalAlignment.Center;
    }

    internal static double Pulse(double phase, int index)
    {
        double crest = Math.Max(0, Math.Cos(Math.Tau * (phase - index * .105)));
        return .22 + .78 * crest * crest;
    }

    public override void Render(DrawingContext context)
    {
        double w = Bounds.Width, h = Bounds.Height;
        if (w <= 0 || h <= 0 || !IsEffectivelyVisible) return;
        bool animate = MotionEngine.Enabled;
        double phase = animate ? Stopwatch.GetTimestamp() / (double)Stopwatch.Frequency / 1.1 % 1 : .21;
        var brush = _onAccent ? Brushes.White : UiFactory.ResBrush("AccentBlueTextBrush");
        if (_track)
        {
            using (context.PushOpacity(.16)) context.DrawRectangle(brush, null, new Rect(Bounds.Size));
            double span = w * .26;
            using (context.PushClip(new Rect(Bounds.Size)))
                context.DrawRectangle(brush, null, new Rect(phase * (w + span) - span, 0, span, h));
        }
        else
        {
            double pitch = w / 5;
            for (int i = 0; i < 5; i++)
            {
                double pulse = Pulse(phase, i);
                double height = h * pulse;
                using (context.PushOpacity(.4 + pulse * .6))
                    context.DrawRectangle(brush, null, new Rect((i + .22) * pitch, (h - height) / 2,
                        pitch * .56, height), UiScale.Fine, UiScale.Fine);
            }
        }
        if (!animate || _pending || TopLevel.GetTopLevel(this) is not { } top) return;
        _pending = true;
        top.RequestAnimationFrame(_ =>
        {
            _pending = false;
            if (IsEffectivelyVisible && TopLevel.GetTopLevel(this) == top) InvalidateVisual();
        });
    }
}
