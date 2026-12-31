// 由 SaltUI 的 Switcher.kt 移植，版权与变更见 Assets/SaltUI-NOTICE.txt。
using Avalonia;
using Avalonia.Controls;
using Avalonia.Media;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Controls;

public sealed class SaltSwitchMark : Control
{
    public static readonly StyledProperty<bool?> CheckedProperty =
        AvaloniaProperty.Register<SaltSwitchMark, bool?>(nameof(Checked));

    public bool? Checked { get => GetValue(CheckedProperty); set => SetValue(CheckedProperty, value); }
    private double _expansion = 1;
    private readonly TranslateTransform _slide = new();

    public SaltSwitchMark() => RenderTransform = _slide;

    protected override void OnPropertyChanged(AvaloniaPropertyChangedEventArgs change)
    {
        base.OnPropertyChanged(change);
        if (change.Property != CheckedProperty) return;
        double start = _expansion, end = Checked == true ? 0 : 1;
        // 命中与拖动由原生开关负责，只补偿点击切换时的图形位移。
        double offset = TemplatedParent is ToggleSwitch { IsPressed: true } ? 0 :
            (end - start) * UiScale.SwitchTravel;
        _ = MotionEngine.Transition(this, 200, p =>
        {
            _slide.X = offset * (1 - p);
            _expansion = start + (end - start) * p;
            InvalidateVisual();
        });
    }

    public override void Render(DrawingContext context)
    {
        var center = new Point(Bounds.Width / 2, Bounds.Height / 2);
        var ink = UiFactory.ResBrush("SwitchMarkBrush");
        double ring = UiScale.Gap - UiScale.Unit / 2d;
        if (_expansion > 0)
        {
            using var opacity = context.PushOpacity(_expansion);
            context.DrawEllipse(null, new Pen(ink, UiScale.Unit), center, ring, ring);
        }
        if (_expansion < 1)
        {
            using var opacity = context.PushOpacity(1 - _expansion);
            context.DrawRectangle(UiFactory.ResBrush("SwitchOnMarkBrush"), null, new Rect(center.X - UiScale.Fine, center.Y - UiScale.Gap,
                UiScale.Unit, UiScale.Section), UiScale.Fine, UiScale.Fine);
        }
    }
}
