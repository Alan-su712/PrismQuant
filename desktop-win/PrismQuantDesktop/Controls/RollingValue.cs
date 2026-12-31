using Avalonia;
using Avalonia.Controls;
using Avalonia.Media;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Controls;

// 只移入新读数有变化的数字，符号、小数点与未变位保持静止。
internal sealed class RollingValue : Decorator
{
    private readonly TextBlock _label;
    private double _offset;
    private int _changed;

    internal RollingValue(TextBlock label)
    {
        Child = _label = label;
        DetachedFromVisualTree += (_, _) => Stop();
    }

    internal void Display(string value, int direction)
    {
        string previous = _label.Text ?? "";
        if (previous == value) return;
        _label.Text = value;
        Stop();
        if (direction == 0 || !IsEffectivelyVisible || !MotionEngine.Enabled || value.Length > 30) return;
        for (int i = 0; i < value.Length; i++)
        {
            int before = i + previous.Length - value.Length;
            if (char.IsAsciiDigit(value[i]) && (before < 0 || previous[before] != value[i])) _changed |= 1 << i;
        }
        if (_changed == 0) return;
        _label.Opacity = 0;
        _ = MotionEngine.Transition(this, 320, progress =>
        {
            if (_changed == 0) return;
            if (progress >= 1) Stop();
            else
            {
                _offset = direction * (1 - progress);
                InvalidateVisual();
            }
        });
    }

    internal void Stop()
    {
        _changed = 0;
        _label.Opacity = 1;
        InvalidateVisual();
    }

    public override void Render(DrawingContext context)
    {
        if (_changed == 0 || _label.Text is not { Length: > 0 } text) return;
        var layout = _label.TextLayout;
        double start = 0;
        for (int i = 0; i < text.Length; i++)
        {
            if ((_changed & (1 << i)) == 0) continue;
            var digit = layout.HitTestTextPosition(i);
            Draw(start, digit.X, 0);
            Draw(digit.X, digit.Right, _offset * _label.FontSize * (.46 + (text.Length - i) * .024));
            start = digit.Right;
        }
        Draw(start, Bounds.Width, 0);

        void Draw(double left, double right, double y)
        {
            if (right <= left) return;
            using var clip = context.PushClip(new Rect(left, 0, right - left, Bounds.Height));
            using var move = context.PushTransform(Matrix.CreateTranslation(0, y));
            layout.Draw(context, default);
        }
    }
}
