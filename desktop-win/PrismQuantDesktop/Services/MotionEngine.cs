using System.Diagnostics;
using System.Runtime.CompilerServices;
using Avalonia;
using Avalonia.Animation;
using Avalonia.Animation.Easings;
using Avalonia.Controls;
using Avalonia.Media;
using Avalonia.Styling;
using Avalonia.Threading;
using Avalonia.VisualTree;
using PrismQuantDesktop.Controls;

namespace PrismQuantDesktop.Services;

/// <summary>按窗口帧时钟推进过渡。键盘、指针和减少动效共用同一个收尾逻辑。</summary>
public static class MotionEngine
{
    private sealed class NumAnimState
    {
        public double LastValue;
        public int Version;
    }

    private static readonly ConditionalWeakTable<TextBlock, NumAnimState> NumStates = new();

    public static bool ReduceMotion { get; set; }
    public static bool Enabled => !ReduceMotion && System.Windows.Forms.SystemInformation.IsMenuAnimationEnabled;

    // 原值立即可读，数位和强调色只表现变化方向。
    public static void AnimateNumericValue(TextBlock tb, double newValue, Func<double, string> formatter, IBrush? settleBrush = null)
    {
        if (!double.IsFinite(newValue)) return;
        var state = NumStates.GetValue(tb, _ => new NumAnimState { LastValue = newValue });
        int version = ++state.Version;
        double diff = newValue - state.LastValue;
        state.LastValue = newValue;
        string next = formatter(newValue);
        if (tb.Parent is RollingValue number) number.Display(next, Math.Sign(diff));
        else tb.Text = next;
        void Settle()
        {
            if (settleBrush != null) tb.Foreground = settleBrush;
            else tb.ClearValue(TextBlock.ForegroundProperty);
        }
        if (Math.Abs(diff) < 1e-6 || !Enabled || !tb.IsEffectivelyVisible || TopLevel.GetTopLevel(tb) == null)
        {
            Settle();
            return;
        }
        tb.Foreground = UiFactory.ResBrush(diff > 0 ? "GainBrush" : "LossBrush");
        DispatcherTimer.RunOnce(() => { if (version == state.Version) Settle(); }, TimeSpan.FromMilliseconds(290));
    }

    public static void PreparePageEntrance(Control? element)
    {
        if (element != null) element.Opacity = Enabled ? .9 : 1;
    }

    public static void PlayPageEntrance(Control? element)
    {
        if (element == null) return;
        Enter(element, 0, UiScale.Gap, .9, 290);
        PlayGroupEntrance(element);
    }

    // 只移动首层分组，跳过隐藏页、图表内部、行和输入控件。
    private static void PlayGroupEntrance(Control root)
    {
        if (!Enabled) return;
        // 内容切换时子面板可能还未挂到窗口，等布局完成，并丢弃已被替换的切换。
        var state = TabAnims.GetOrCreateValue(root);
        int generation = state.Gen;
        int order = 0;
        void Visit(Control item)
        {
            if (!item.IsVisible || order >= 8) return;
            if (item is Border b && (b.Classes.Contains("bento-pane") || b.Classes.Contains("settings-group")
                || b.Classes.Contains("apple-hero") || b.Classes.Contains("apple-tile")))
            {
                Enter(b, 0, UiScale.Unit, .92, 230, Math.Min(96, order++ * 32));
                return;
            }
            if (item is Panel panel)
                foreach (var child in panel.Children) Visit(child);
            else if (item is Decorator { Child: { } inner }) Visit(inner);
            else if (item is ContentControl { Content: Control content } and not Button) Visit(content);
        }
        Dispatcher.UIThread.Post(() =>
        {
            if (generation == state.Gen && Enabled && root.IsEffectivelyVisible && TopLevel.GetTopLevel(root) != null)
                Visit(root);
        }, DispatcherPriority.Loaded);
    }

    private static void Enter(Control target, double x, double y, double start, double duration, double delay = 0)
    {
        // 只移动本控件创建的变换，不能覆盖图表的缩放和平移。
        var state = TabAnims.GetOrCreateValue(target);
        if (target.RenderTransform == null) target.RenderTransform = state.Offset = new TranslateTransform();
        var move = target.RenderTransform == state.Offset ? state.Offset : null;
        _ = Transition(target, duration, p =>
        {
            target.Opacity = start + (1 - start) * p;
            if (move == null) return;
            double scale = TopLevel.GetTopLevel(target)?.RenderScaling ?? 1;
            move.X = Math.Round(x * (1 - p) * scale) / scale;
            move.Y = Math.Round(y * (1 - p) * scale) / scale;
            if (p == 1) target.InvalidateVisual();
        }, delay, fromFirstFrame: true);
    }

    private static (TransformGroup Group, ScaleTransform Scale, TranslateTransform Translate) EnsureFluidTransform(Control target)
    {
        target.RenderTransformOrigin = RelativePoint.Center;
        if (target.RenderTransform is TransformGroup tg
            && tg.Children.Count == 2
            && tg.Children[0] is ScaleTransform exSc
            && tg.Children[1] is TranslateTransform exTt)
        {
            return (tg, exSc, exTt);
        }

        var sc = new ScaleTransform(1.0, 1.0);
        var tt = new TranslateTransform(0.0, 0.0);
        var group = new TransformGroup();
        group.Children.Add(sc);
        group.Children.Add(tt);
        target.RenderTransform = group;
        return (group, sc, tt);
    }

    private static void Reveal(Control target, double start, double duration, double delay = 0)
        => _ = Transition(target, duration, p => target.Opacity = start + (1 - start) * p, delay);

    // 同一控件只有最后一次切换能写入终态，快速开合从当前帧继续。
    // 保持原生窗口不动，只让菜单内容轻微展开，避免反复重建毛玻璃。
    internal static void OpenMenu(Control content)
    {
        var scale = new ScaleTransform();
        content.RenderTransform = scale;
        _ = Transition(content, 210, p =>
        {
            content.Opacity = .65 + .35 * p;
            scale.ScaleX = scale.ScaleY = .96 + .04 * p;
        }, fromFirstFrame: true);
    }

    internal static Task Transition(Control target, double duration, Action<double> render, double delay = 0, bool fromFirstFrame = false)
    {
        var state = TabAnims.GetOrCreateValue(target);
        int gen = ++state.Gen;
        var top = TopLevel.GetTopLevel(target);
        if (top == null || duration <= 0 || !Enabled)
        {
            render(1);
            return Task.CompletedTask;
        }

        var finished = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
        var clock = fromFirstFrame ? new Stopwatch() : Stopwatch.StartNew();
        void Step(TimeSpan _)
        {
            if (gen != state.Gen) { finished.TrySetResult(); return; }
            if (!clock.IsRunning) clock.Start();
            double t = !ReduceMotion && TopLevel.GetTopLevel(target) == top
                ? Math.Clamp((clock.Elapsed.TotalMilliseconds - delay) / duration, 0, 1) : 1;
            render(1 - Math.Pow(1 - t, 3));
            if (t < 1) top.RequestAnimationFrame(Step);
            else finished.TrySetResult();
        }
        render(0);
        top.RequestAnimationFrame(Step);
        return finished.Task;
    }

    public static void PlayTactileSpring(Control? target)
    {
        if (target == null || !Enabled) return;
        var (_, scale, _) = EnsureFluidTransform(target);
        _ = Transition(target, 260, p =>
        {
            double value = 1 - .045 * Math.Sin(1.5 * Math.PI * p) * (1 - p);
            scale.ScaleX = scale.ScaleY = value;
        });
    }

    // 连续切换时从上一帧的高度继续，避免抽屉突然跳到起点。
    public static void PlayDrawerHeight(Control? target, bool open, double expandedHeight, double durationMs = 210)
    {
        if (target == null) return;
        double height = double.IsNaN(target.Height) ? (open ? 0 : expandedHeight) : target.Height;
        double opacity = target.IsVisible ? target.Opacity : 0;
        double end = open ? expandedHeight : 0;
        if (open) target.IsVisible = true;
        _ = Transition(target, durationMs, p =>
        {
            target.Height = height + (end - height) * p;
            target.Opacity = opacity + ((open ? 1 : 0) - opacity) * p;
            if (p >= 1 && !open) target.IsVisible = false;
        });
    }

    public static void PlayRailPillSlide(Control? indicator, double fromY, double toY)
    {
        if (indicator?.RenderTransform is not TranslateTransform shift) return;
        _ = Transition(indicator, fromY == toY ? 0 : 245, p => shift.Y = fromY + (toY - fromY) * p, fromFirstFrame: true);
    }

    /// <summary>源自 DawnUI `01/bell-toggle`：新通知到达时铃铛阻尼摆动 + 未读角标弹性弹出。</summary>
    public static void PlayBellRing(Control? bellIcon, Control? badge = null)
    {
        if (!Enabled) return;
        if (bellIcon != null)
        {
            bellIcon.RenderTransformOrigin = new RelativePoint(0.5, 0.15, RelativeUnit.Relative);
            var swing = new Animation
            {
                Duration = TimeSpan.FromMilliseconds(540),
                Easing = new CubicEaseOut(),
                FillMode = FillMode.None,
                Children =
                {
                    new KeyFrame { Cue = new Cue(0.0), Setters = { new Setter(RotateTransform.AngleProperty, 0.0) } },
                    new KeyFrame { Cue = new Cue(0.16), Setters = { new Setter(RotateTransform.AngleProperty, 22.0) } },
                    new KeyFrame { Cue = new Cue(0.34), Setters = { new Setter(RotateTransform.AngleProperty, -18.0) } },
                    new KeyFrame { Cue = new Cue(0.54), Setters = { new Setter(RotateTransform.AngleProperty, 12.0) } },
                    new KeyFrame { Cue = new Cue(0.74), Setters = { new Setter(RotateTransform.AngleProperty, -6.0) } },
                    new KeyFrame { Cue = new Cue(0.88), Setters = { new Setter(RotateTransform.AngleProperty, 2.5) } },
                    new KeyFrame { Cue = new Cue(1.0), Setters = { new Setter(RotateTransform.AngleProperty, 0.0) } },
                },
            };
            _ = swing.RunAsync(bellIcon);
        }
        if (badge != null)
        {
            badge.RenderTransformOrigin = RelativePoint.Center;
            var pop = new Animation
            {
                Duration = TimeSpan.FromMilliseconds(320),
                Easing = new CubicEaseOut(),
                FillMode = FillMode.None,
                Children =
                {
                    new KeyFrame { Cue = new Cue(0.0), Setters = { new Setter(ScaleTransform.ScaleXProperty, 0.55), new Setter(ScaleTransform.ScaleYProperty, 0.55) } },
                    new KeyFrame { Cue = new Cue(0.52), Setters = { new Setter(ScaleTransform.ScaleXProperty, 1.32), new Setter(ScaleTransform.ScaleYProperty, 1.32) } },
                    new KeyFrame { Cue = new Cue(0.80), Setters = { new Setter(ScaleTransform.ScaleXProperty, 0.94), new Setter(ScaleTransform.ScaleYProperty, 0.94) } },
                    new KeyFrame { Cue = new Cue(1.0), Setters = { new Setter(ScaleTransform.ScaleXProperty, 1.0), new Setter(ScaleTransform.ScaleYProperty, 1.0) } },
                },
            };
            _ = pop.RunAsync(badge);
        }
    }

    public static void CancelNumericValue(TextBlock label)
    {
        if (NumStates.TryGetValue(label, out var state))
        {
            state.Version++;
            NumStates.Remove(label);
            label.ClearValue(TextBlock.ForegroundProperty);
            if (label.Parent is RollingValue number) number.Stop();
        }
    }

    /// <summary>源自 DawnUI `06/private-balance`：隐私掩码切换柔和缩放淡变。</summary>
    public static void PlayPrivacyMaskMorph(Control? target)
    {
        if (target == null) return;
        if (target is TextBlock label) CancelNumericValue(label);
        if (!Enabled) return;
        target.RenderTransformOrigin = RelativePoint.Center;
        var anim = new Animation
        {
            Duration = TimeSpan.FromMilliseconds(200),
            Easing = new CubicEaseOut(),
            FillMode = FillMode.None,
            Children =
            {
                new KeyFrame { Cue = new Cue(0.0), Setters = { new Setter(Visual.OpacityProperty, 0.35), new Setter(ScaleTransform.ScaleXProperty, 0.96), new Setter(ScaleTransform.ScaleYProperty, 0.96) } },
                new KeyFrame { Cue = new Cue(1.0), Setters = { new Setter(Visual.OpacityProperty, 1.0), new Setter(ScaleTransform.ScaleXProperty, 1.0), new Setter(ScaleTransform.ScaleYProperty, 1.0) } },
            },
        };
        _ = anim.RunAsync(target).ContinueWith(_ =>
        {
            Avalonia.Threading.Dispatcher.UIThread.Post(() =>
            {
                target.Opacity = 1.0;
            });
        });
    }

    /// <summary>Raycast / Linear 级命令面板弹簧缩放进场。</summary>
    public static void PlayCommandPaletteIn(Control? card)
    {
        if (card == null || !Enabled) return;
        card.RenderTransformOrigin = RelativePoint.Center;
        var anim = new Animation
        {
            Duration = TimeSpan.FromMilliseconds(180),
            Easing = new CubicEaseOut(),
            FillMode = FillMode.None,
            Children =
            {
                new KeyFrame
                {
                    Cue = new Cue(0.0),
                    Setters =
                    {
                        new Setter(Visual.OpacityProperty, 0.0),
                        new Setter(TranslateTransform.YProperty, -14.0),
                        new Setter(ScaleTransform.ScaleXProperty, 0.96),
                        new Setter(ScaleTransform.ScaleYProperty, 0.96),
                    },
                },
                new KeyFrame
                {
                    Cue = new Cue(1.0),
                    Setters =
                    {
                        new Setter(Visual.OpacityProperty, 1.0),
                        new Setter(TranslateTransform.YProperty, 0.0),
                        new Setter(ScaleTransform.ScaleXProperty, 1.0),
                        new Setter(ScaleTransform.ScaleYProperty, 1.0),
                    },
                },
            },
        };
        _ = anim.RunAsync(card);
    }

    public static void PlayFlyoutIn(Control? element, double offsetY = -6)
    {
        if (element == null || !Enabled) return;
        var anim = new Animation
        {
            Duration = TimeSpan.FromMilliseconds(130),
            Easing = new CubicEaseOut(),
            FillMode = FillMode.None,
            Children =
            {
                new KeyFrame
                {
                    Cue = new Cue(0.0),
                    Setters =
                    {
                        new Setter(Visual.OpacityProperty, 0.90),
                        new Setter(TranslateTransform.YProperty, offsetY * 0.65),
                    },
                },
                new KeyFrame
                {
                    Cue = new Cue(1.0),
                    Setters =
                    {
                        new Setter(Visual.OpacityProperty, 1.0),
                        new Setter(TranslateTransform.YProperty, 0.0),
                    },
                },
            },
        };
        _ = anim.RunAsync(element).ContinueWith(_ =>
        {
            Avalonia.Threading.Dispatcher.UIThread.Post(() =>
            {
                // 稳态复位：防止高速切页或窗口缩放打断动画导致界面卡在半透明态
                element.Opacity = 1.0;
            });
        });
    }

    // 窗口由系统合成器完成入场。显示后保持底色、字号和命中区域稳定。
    public static void PlayDialogIn(Control? element)
    {
        if (element is null || !Enabled) return;
        var (_, _, offset) = EnsureFluidTransform(element);
        _ = Transition(element, 180, p => offset.Y = UiScale.Unit * (1 - p));
    }

    public static void PlayIconMicroAnimation(Control? icon, string semanticKey)
    {
        if (icon == null || !Enabled) return;
        var scale = new ScaleTransform();
        var rotate = new RotateTransform();
        var offset = new TranslateTransform();
        icon.RenderTransformOrigin = RelativePoint.Center;
        icon.RenderTransform = new TransformGroup { Children = { scale, rotate, offset } };
        _ = Transition(icon, 370, p =>
        {
            double lift = p == 1 ? 0 : Math.Sin(Math.PI * p);
            double swing = p == 1 ? 0 : Math.Sin(Math.PI * 2 * p);
            scale.ScaleX = scale.ScaleY = 1 + lift * .12;
            switch (semanticKey)
            {
                case "settings" or "general" or "refresh": rotate.Angle = 360 * p; break;
                case "research" or "notification": rotate.Angle = 16 * swing; break;
                case "trade" or "engine" or "tradfi-broker": offset.X = 2 * lift; offset.Y = -3 * lift; break;
                case "developer" or "journal" or "manuals" or "about": offset.X = 2.5 * swing; break;
                case "live" or "risk" or "security-vault" or "agent-hub": scale.ScaleX += .14 * swing; break;
                case "crypto-exchange": rotate.Angle = 18 * swing; offset.X = UiScale.Unit * swing; break;
                case "crypto": rotate.Angle = -12 * lift; break;
                default: offset.Y = -2 * lift; break;
            }
        });
    }

    public static void PlayDrawerSlide(Control drawer, Control? scrim, bool open, double hiddenOffsetX = -220)
        => _ = PlayDrawerSlideAsync(drawer, scrim, open, hiddenOffsetX);

    public static Task PlayDrawerSlideAsync(Control drawer, Control? scrim, bool open, double hiddenOffsetX = -220)
    {
        var slide = drawer.RenderTransform as TranslateTransform ?? new TranslateTransform();
        drawer.RenderTransform = slide;
        double start = drawer.IsVisible ? slide.X : hiddenOffsetX;
        double opacity = scrim is { IsVisible: true } ? scrim.Opacity : 0;
        double end = open ? 0 : hiddenOffsetX;
        drawer.IsVisible = true;
        if (scrim != null) scrim.IsVisible = true;
        return Transition(drawer, open ? 210 : 155, p =>
        {
            slide.X = start + (end - start) * p;
            if (scrim != null) scrim.Opacity = opacity + ((open ? 1 : 0) - opacity) * p;
            if (p >= 1 && !open)
            {
                drawer.IsVisible = false;
                if (scrim != null) scrim.IsVisible = false;
            }
        });
    }

    public static void PlayToastIn(Control toast)
    {
        toast.IsVisible = true;
        var shift = new TranslateTransform();
        toast.RenderTransform = shift;
        _ = Transition(toast, 190, p =>
        {
            shift.Y = (1 - p) * 9;
            toast.Opacity = p;
        });
    }

    /// <summary>已禁用指针动态光斑边框（彻底消除鼠标划过/点击时卡片闪烁及覆盖选中边框的问题，零额外 GC 与重绘）。</summary>
    public static void AttachPointerSpotlight(Border card, string accentHex = "#60A5FA")
    {
        // Intentionally no-op: keep card borders calm, stable, and 0% CPU overhead on hover.
    }

    // 标准按钮只缩放模板内层，保留固定的焦点框和命中区域。
    internal static void AnimatePress(Button button)
    {
        if (button.GetVisualChildren().FirstOrDefault() is Border { Name: "PART_Bg" } surface)
            Press(surface, button.IsPressed);
    }

    public static void AttachTactilePress(Control control)
    {
        void Feedback(bool down)
        {
            if (control is Button && control.GetVisualChildren().FirstOrDefault() is Border { Name: "PART_Bg" }) return;
            Press(control, down);
        }
        control.PointerPressed += (_, _) => Feedback(true);
        control.PointerReleased += (_, _) => Feedback(false);
        control.PointerCaptureLost += (_, _) => Feedback(false);
        control.PointerExited += (_, _) => Feedback(false);
    }

    private static void Press(Control surface, bool down)
    {
        if (surface.RenderTransform is not ScaleTransform scale)
        {
            if (!down || !Enabled || surface.RenderTransform != null) return;
            surface.RenderTransformOrigin = RelativePoint.Center;
            surface.RenderTransform = scale = new ScaleTransform();
        }
        double origin = scale.ScaleX;
        double target = down && Enabled ? Math.Max(.94, 1 - 3 / Math.Max(1, surface.Bounds.Width)) : 1;
        _ = Transition(surface, down ? 90 : 210, p =>
        {
            double bounce = down ? 0 : .012 * Math.Sin(p * Math.PI);
            scale.ScaleY = scale.ScaleX = origin + (target - origin) * p + bounce;
        });
    }

    public static void PlayToastOut(Control toast) => _ = PlayToastOutAsync(toast);

    public static Task PlayToastOutAsync(Control toast)
    {
        double start = toast.Opacity;
        return Transition(toast, 140, p =>
        {
            toast.Opacity = start * (1 - p);
            if (p >= 1) toast.IsVisible = false;
        });
    }

    private sealed class TabAnimState { public int Gen; public TranslateTransform? Offset; }
    private static readonly ConditionalWeakTable<Control, TabAnimState> TabAnims = new();

    public static void PlayTabCrossFade(Control? target, double slideX = 14.0)
    {
        if (target == null) return;
        Enter(target, Math.Clamp(slideX, -UiScale.Gap, UiScale.Gap), slideX == 0 ? UiScale.Unit : 0, .9, 240);
        if (target is Panel or UserControl) PlayGroupEntrance(target);
    }

    public static void PlayStaggeredEntrance(IEnumerable<Control> items, int stepDelayMs = 34)
    {
        int i = 0;
        foreach (var item in items)
            Reveal(item, .56, 185, Math.Min(110, i++ * stepDelayMs));
    }

    public static void PlayBannerReveal(Control? banner, bool show)
    {
        if (banner == null) return;
        banner.IsVisible = show;
        var (_, _, shift) = EnsureFluidTransform(banner);
        _ = Transition(banner, 200, p =>
        {
            banner.Opacity = show ? p : 1;
            shift.Y = show ? (p - 1) * 10 : 0;
        });
    }

    /// <summary>
    /// 实时连接状态指示点（瘦身计划）：原先用 IterationCount.Infinite 的 Opacity 呼吸动画会让合成器永久每帧重合成整窗（DWM），
    /// 是空闲态 CPU 空转的主要根因之一；现改为静态实心指示点（无任何动画、零重绘），保留方法签名以兼容调用方。
    /// </summary>
    public static void StartBreathPulse(Control? dot)
    {
        if (dot == null) return;
        dot.Opacity = 1.0;
    }
}
