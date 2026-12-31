using System.Diagnostics;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Media;
using Avalonia.Threading;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Dialogs;

// 只随窗口启停，换页不重置光斑的位置，也不参与输入命中。
internal sealed class GuideSky : Grid
{
    private readonly Stopwatch _clock = new();
    private readonly List<Action<double>> _lights = [];

    internal GuideSky(Window window)
    {
        IsHitTestVisible = false;
        SetRowSpan(this, 4);
        var timer = new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(33) };
        void Pause()
        {
            timer.Stop();
            _clock.Stop();
        }
        void Resume()
        {
            if (!window.IsActive || !IsEffectivelyVisible || Parent == null || !MotionEngine.Enabled) return;
            _clock.Start();
            timer.Start();
        }
        AttachedToVisualTree += (_, _) => Resume();
        DetachedFromVisualTree += (_, _) => Pause();
        window.Activated += (_, _) => Resume();
        window.Deactivated += (_, _) => Pause();
        window.Closed += (_, _) => Pause();
        timer.Tick += (_, _) =>
        {
            if (!MotionEngine.Enabled || !UiActivityGate.IsHostActive(this)) { Pause(); return; }
            Drift(_clock.Elapsed.TotalSeconds);
        };
    }

    private void Drift(double seconds)
    {
        if (!MotionEngine.Enabled) return;
        foreach (var move in _lights) move(seconds);
    }

    internal void Apply(bool dark, WindowBackdropKind material)
    {
        Background = new SolidColorBrush(Color.Parse(dark ? WorkstationTheme.Card.Night : WorkstationTheme.Subtle.Day),
            material == WindowBackdropKind.Solid ? 1 : .82);
        Children.Clear();
        _lights.Clear();
        void Light(double x, double y, double radius, string tone, double opacity, double speed, double dx, double dy)
        {
            var color = Color.Parse(tone);
            var wash = new RadialGradientBrush
            {
                RadiusX = new RelativeScalar(radius, RelativeUnit.Relative),
                RadiusY = new RelativeScalar(radius, RelativeUnit.Relative),
                GradientStops = { new(color, 0), new(Color.FromArgb(0, color.R, color.G, color.B), 1) },
            };
            void Move(double seconds)
            {
                double t = seconds * speed;
                wash.Center = wash.GradientOrigin = new RelativePoint(
                    x + dx * Math.Sin(t), y + dy * Math.Sin(t * .72), RelativeUnit.Relative);
            }
            Move(_clock.Elapsed.TotalSeconds);
            _lights.Add(Move);
            Children.Add(new Border { Background = wash, Opacity = opacity });
        }
        Light(.22, .05, .72, WorkstationTheme.Gain.Night, dark ? .4 : .22, .39, .15, .13);
        Light(.26, .13, .4, WorkstationTheme.Warn.Night, dark ? .18 : .08, .46, .1, -.08);
        Light(.57, 1, .95, WorkstationTheme.Accent.Day, dark ? .98 : .25, .32, -.2, -.14);
        Light(.99, .33, .76, WorkstationTheme.Accent.Night, dark ? .55 : .4, .43, -.12, .21);
        Light(.4, .52, .38, dark ? WorkstationTheme.Subtle.Night : WorkstationTheme.Card.Day, .65, .29, .1, -.06);
    }
}
