using System.Diagnostics;
using System.Runtime.CompilerServices;
using Avalonia;
using Avalonia.Animation;
using Avalonia.Animation.Easings;
using Avalonia.Controls;
using Avalonia.Media;
using Avalonia.Styling;
using Avalonia.Threading;

namespace PrismQuantDesktop.Services;

/// <summary>
/// Avalonia 11 + WinUIComposition 全 GPU 120fps 物理动效引擎：
/// - 导航与设置图标专属语义微动效（齿轮旋转 / 烧杯摇匀 / 靶心聚焦 / 盾牌稳固脉冲等）
/// - CompactOverlay 侧边栏纯 GPU 滑出抽屉（右侧视图 0 布局重排）
/// - 页面切换、折叠卡片与浮层顺滑 GPU 过渡
/// - 专业交易终端级 120fps 滚数插值 + 涨跌背光脉冲动画
/// </summary>
public static class MotionEngine
{
    private sealed class NumAnimState
    {
        public double LastValue;
        public int Version;
    }

    private static readonly ConditionalWeakTable<TextBlock, NumAnimState> NumStates = new();
    private static readonly IBrush PulseGainBrush = new SolidColorBrush(Color.Parse("#22C55E"));
    private static readonly IBrush PulseLossBrush = new SolidColorBrush(Color.Parse("#EF4444"));

    /// <summary>
    /// 专业交易终端数字变动动效：数值变化时以 120fps CubicEaseOut 平滑滚数（240ms），
    /// 并伴随绿涨 / 红跌瞬时高亮脉冲，随后回落至最终颜色。首次写入零延迟直显。
    /// </summary>
    public static void AnimateNumericValue(TextBlock tb, double newValue, Func<double, string> formatter, IBrush? settleBrush = null)
    {
        if (!double.IsFinite(newValue)) return;

        if (!NumStates.TryGetValue(tb, out var state))
        {
            state = new NumAnimState { LastValue = newValue, Version = 0 };
            NumStates.Add(tb, state);
            tb.Text = formatter(newValue);
            if (settleBrush != null) tb.Foreground = settleBrush;
            return;
        }

        double oldValue = state.LastValue;
        state.LastValue = newValue;
        if (Math.Abs(newValue - oldValue) <= 1e-6)
        {
            tb.Text = formatter(newValue);
            if (settleBrush != null) tb.Foreground = settleBrush;
            return;
        }

        int ver = ++state.Version;
        bool isUp = newValue > oldValue;
        tb.Foreground = isUp ? PulseGainBrush : PulseLossBrush;

        const double durMs = 240.0;
        const double flashHoldMs = 340.0;
        var sw = Stopwatch.StartNew();
        var timer = new DispatcherTimer(DispatcherPriority.Render) { Interval = TimeSpan.FromMilliseconds(8) };
        timer.Tick += (_, _) =>
        {
            if (state.Version != ver)
            {
                timer.Stop();
                return;
            }
            double el = sw.Elapsed.TotalMilliseconds;
            double t = Math.Clamp(el / durMs, 0.0, 1.0);
            double ease = 1.0 - Math.Pow(1.0 - t, 3.0); // CubicEaseOut
            double cur = oldValue + (newValue - oldValue) * ease;
            tb.Text = formatter(t >= 1.0 ? newValue : cur);

            if (el >= flashHoldMs)
            {
                // 未显式指定 settleBrush 时必须清空本地值恢复 DynamicResource，杜绝切换浅色主题后白字隐身
                if (settleBrush != null) tb.Foreground = settleBrush;
                else tb.ClearValue(TextBlock.ForegroundProperty);
                timer.Stop();
            }
        };
        timer.Start();
    }
    public static void PlayPageEntrance(Control? element)
    {
        if (element == null) return;
        element.RenderTransformOrigin = RelativePoint.Center;
        var anim = new Animation
        {
            Duration = TimeSpan.FromMilliseconds(185),
            Easing = new CubicEaseOut(),
            FillMode = FillMode.None,
            Children =
            {
                new KeyFrame
                {
                    Cue = new Cue(0.0),
                    Setters =
                    {
                        new Setter(Visual.OpacityProperty, 0.55),
                        new Setter(TranslateTransform.YProperty, 9.0),
                        new Setter(ScaleTransform.ScaleXProperty, 0.988),
                        new Setter(ScaleTransform.ScaleYProperty, 0.988),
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
        _ = anim.RunAsync(element);
    }

    /// <summary>侧栏液态弹簧滑动指示胶囊（120fps 纯 GPU 过阻尼微弹性滑行）。</summary>
    public static void PlayRailPillSlide(Control? indicator, double fromY, double toY)
    {
        if (indicator == null) return;
        double delta = toY - fromY;
        double overshoot = toY + Math.Clamp(delta * 0.06, -4.0, 4.0);
        var anim = new Animation
        {
            Duration = TimeSpan.FromMilliseconds(260),
            Easing = new CubicEaseOut(),
            FillMode = FillMode.Forward,
            Children =
            {
                new KeyFrame { Cue = new Cue(0.0), Setters = { new Setter(TranslateTransform.YProperty, fromY), new Setter(ScaleTransform.ScaleYProperty, 0.86) } },
                new KeyFrame { Cue = new Cue(0.72), Setters = { new Setter(TranslateTransform.YProperty, overshoot), new Setter(ScaleTransform.ScaleYProperty, 1.04) } },
                new KeyFrame { Cue = new Cue(1.0), Setters = { new Setter(TranslateTransform.YProperty, toY), new Setter(ScaleTransform.ScaleYProperty, 1.0) } },
            },
        };
        _ = anim.RunAsync(indicator);
    }

    /// <summary>Raycast / Linear 级命令面板弹簧缩放进场。</summary>
    public static void PlayCommandPaletteIn(Control? card)
    {
        if (card == null) return;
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
        if (element == null) return;
        var anim = new Animation
        {
            Duration = TimeSpan.FromMilliseconds(160),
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
                        new Setter(TranslateTransform.YProperty, offsetY),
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
        _ = anim.RunAsync(element);
    }

    /// <summary>Win11 Fluent 原生下拉/扩展菜单 120fps 平滑垂直滑入 + 淡入（仅平移与透明度，零 ScaleY 防止裁切 Popup 视口）。</summary>
    public static void PlayDropdownPopupIn(Control? surface)
    {
        if (surface == null) return;
        var anim = new Animation
        {
            Duration = TimeSpan.FromMilliseconds(185),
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
                        new Setter(TranslateTransform.YProperty, -10.0),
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
        _ = anim.RunAsync(surface);
    }

    public static void PlayDialogIn(Control? element)
    {
        if (element == null) return;
        element.RenderTransformOrigin = RelativePoint.Center;
        var anim = new Animation
        {
            Duration = TimeSpan.FromMilliseconds(150),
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
                        new Setter(ScaleTransform.ScaleXProperty, 0.95),
                        new Setter(ScaleTransform.ScaleYProperty, 0.95),
                    },
                },
                new KeyFrame
                {
                    Cue = new Cue(1.0),
                    Setters =
                    {
                        new Setter(Visual.OpacityProperty, 1.0),
                        new Setter(ScaleTransform.ScaleXProperty, 1.0),
                        new Setter(ScaleTransform.ScaleYProperty, 1.0),
                    },
                },
            },
        };
        _ = anim.RunAsync(element);
    }

    /// <summary>
    /// 全部导航与设置分区图标专属语义微动效（Apple SF Symbols / Win11 Fluent 克制高级风格，120fps 纯 GPU 合成）。
    /// 彻底移除生硬左右摇晃与机械翻转：保留设置齿轮顺滑旋转，其余采用轻柔弹性缩放/微浮/微滑/聚焦脉冲。
    /// </summary>
    public static void PlayIconMicroAnimation(Control? icon, string semanticKey)
    {
        if (icon == null) return;
        icon.RenderTransformOrigin = RelativePoint.Center;
        string k = (semanticKey ?? "").Trim().ToLowerInvariant();

        Animation anim = k switch
        {
            // 设置齿轮：丝滑 180° 旋动 + 微弹
            "settings" or "general" => new Animation
            {
                Duration = TimeSpan.FromMilliseconds(360),
                Easing = new CubicEaseOut(),
                FillMode = FillMode.None,
                Children =
                {
                    new KeyFrame { Cue = new Cue(0.0), Setters = { new Setter(RotateTransform.AngleProperty, 0.0), new Setter(ScaleTransform.ScaleXProperty, 0.90), new Setter(ScaleTransform.ScaleYProperty, 0.90) } },
                    new KeyFrame { Cue = new Cue(0.55), Setters = { new Setter(ScaleTransform.ScaleXProperty, 1.16), new Setter(ScaleTransform.ScaleYProperty, 1.16) } },
                    new KeyFrame { Cue = new Cue(1.0), Setters = { new Setter(RotateTransform.AngleProperty, 180.0), new Setter(ScaleTransform.ScaleXProperty, 1.0), new Setter(ScaleTransform.ScaleYProperty, 1.0) } },
                },
            },
            // 铃铛通知：优雅清脆双摆振铃
            "alerts" => new Animation
            {
                Duration = TimeSpan.FromMilliseconds(340),
                Easing = new CubicEaseOut(),
                FillMode = FillMode.None,
                Children =
                {
                    new KeyFrame { Cue = new Cue(0.0), Setters = { new Setter(RotateTransform.AngleProperty, 0.0), new Setter(ScaleTransform.ScaleXProperty, 1.0), new Setter(ScaleTransform.ScaleYProperty, 1.0) } },
                    new KeyFrame { Cue = new Cue(0.25), Setters = { new Setter(RotateTransform.AngleProperty, -16.0), new Setter(ScaleTransform.ScaleXProperty, 1.12), new Setter(ScaleTransform.ScaleYProperty, 1.12) } },
                    new KeyFrame { Cue = new Cue(0.55), Setters = { new Setter(RotateTransform.AngleProperty, 14.0), new Setter(ScaleTransform.ScaleXProperty, 1.08), new Setter(ScaleTransform.ScaleYProperty, 1.08) } },
                    new KeyFrame { Cue = new Cue(0.80), Setters = { new Setter(RotateTransform.AngleProperty, -6.0) } },
                    new KeyFrame { Cue = new Cue(1.0), Setters = { new Setter(RotateTransform.AngleProperty, 0.0), new Setter(ScaleTransform.ScaleXProperty, 1.0), new Setter(ScaleTransform.ScaleYProperty, 1.0) } },
                },
            },
            // 闪电杠杆 / 策略星芒 / AI 神经网络：能量爆发微旋弹性脉冲
            "crypto-ops" or "strategy" or "llm" or "mission" => new Animation
            {
                Duration = TimeSpan.FromMilliseconds(310),
                Easing = new CubicEaseOut(),
                FillMode = FillMode.None,
                Children =
                {
                    new KeyFrame { Cue = new Cue(0.0), Setters = { new Setter(ScaleTransform.ScaleXProperty, 0.84), new Setter(ScaleTransform.ScaleYProperty, 0.84), new Setter(RotateTransform.AngleProperty, -12.0) } },
                    new KeyFrame { Cue = new Cue(0.52), Setters = { new Setter(ScaleTransform.ScaleXProperty, 1.22), new Setter(ScaleTransform.ScaleYProperty, 1.22), new Setter(RotateTransform.AngleProperty, 8.0) } },
                    new KeyFrame { Cue = new Cue(1.0), Setters = { new Setter(ScaleTransform.ScaleXProperty, 1.0), new Setter(ScaleTransform.ScaleYProperty, 1.0), new Setter(RotateTransform.AngleProperty, 0.0) } },
                },
            },
            // 图表/券商/云端：轻盈跃升回弹
            "trade" or "tradfi-broker" or "engine" => new Animation
            {
                Duration = TimeSpan.FromMilliseconds(280),
                Easing = new CubicEaseOut(),
                FillMode = FillMode.None,
                Children =
                {
                    new KeyFrame { Cue = new Cue(0.0), Setters = { new Setter(TranslateTransform.YProperty, 1.5), new Setter(ScaleTransform.ScaleXProperty, 0.92), new Setter(ScaleTransform.ScaleYProperty, 0.92) } },
                    new KeyFrame { Cue = new Cue(0.45), Setters = { new Setter(TranslateTransform.YProperty, -3.5), new Setter(ScaleTransform.ScaleXProperty, 1.15), new Setter(ScaleTransform.ScaleYProperty, 1.15) } },
                    new KeyFrame { Cue = new Cue(1.0), Setters = { new Setter(TranslateTransform.YProperty, 0.0), new Setter(ScaleTransform.ScaleXProperty, 1.0), new Setter(ScaleTransform.ScaleYProperty, 1.0) } },
                },
            },
            // 预测/靶心：精准收束锁靶
            "prediction" => new Animation
            {
                Duration = TimeSpan.FromMilliseconds(280),
                Easing = new CubicEaseOut(),
                FillMode = FillMode.None,
                Children =
                {
                    new KeyFrame { Cue = new Cue(0.0), Setters = { new Setter(ScaleTransform.ScaleXProperty, 1.0), new Setter(ScaleTransform.ScaleYProperty, 1.0) } },
                    new KeyFrame { Cue = new Cue(0.32), Setters = { new Setter(ScaleTransform.ScaleXProperty, 0.80), new Setter(ScaleTransform.ScaleYProperty, 0.80) } },
                    new KeyFrame { Cue = new Cue(0.70), Setters = { new Setter(ScaleTransform.ScaleXProperty, 1.16), new Setter(ScaleTransform.ScaleYProperty, 1.16) } },
                    new KeyFrame { Cue = new Cue(1.0), Setters = { new Setter(ScaleTransform.ScaleXProperty, 1.0), new Setter(ScaleTransform.ScaleYProperty, 1.0) } },
                },
            },
            // 加密/风控/金库/Agent：利落双脉冲解锁感
            "crypto" or "crypto-exchange" or "risk" or "security-vault" or "agent-hub" => new Animation
            {
                Duration = TimeSpan.FromMilliseconds(290),
                Easing = new CubicEaseOut(),
                FillMode = FillMode.None,
                Children =
                {
                    new KeyFrame { Cue = new Cue(0.0), Setters = { new Setter(ScaleTransform.ScaleXProperty, 0.88), new Setter(ScaleTransform.ScaleYProperty, 0.88), new Setter(Visual.OpacityProperty, 0.75) } },
                    new KeyFrame { Cue = new Cue(0.45), Setters = { new Setter(ScaleTransform.ScaleXProperty, 1.18), new Setter(ScaleTransform.ScaleYProperty, 1.18), new Setter(Visual.OpacityProperty, 1.0) } },
                    new KeyFrame { Cue = new Cue(1.0), Setters = { new Setter(ScaleTransform.ScaleXProperty, 1.0), new Setter(ScaleTransform.ScaleYProperty, 1.0), new Setter(Visual.OpacityProperty, 1.0) } },
                },
            },
            // 代码/日志/手册/关于：轻快侧滑微弹
            "developer" or "journal" or "manuals" or "about" => new Animation
            {
                Duration = TimeSpan.FromMilliseconds(250),
                Easing = new CubicEaseOut(),
                FillMode = FillMode.None,
                Children =
                {
                    new KeyFrame { Cue = new Cue(0.0), Setters = { new Setter(TranslateTransform.XProperty, -2.5), new Setter(ScaleTransform.ScaleXProperty, 0.94), new Setter(ScaleTransform.ScaleYProperty, 0.94) } },
                    new KeyFrame { Cue = new Cue(0.55), Setters = { new Setter(TranslateTransform.XProperty, 2.5), new Setter(ScaleTransform.ScaleXProperty, 1.12), new Setter(ScaleTransform.ScaleYProperty, 1.12) } },
                    new KeyFrame { Cue = new Cue(1.0), Setters = { new Setter(TranslateTransform.XProperty, 0.0), new Setter(ScaleTransform.ScaleXProperty, 1.0), new Setter(ScaleTransform.ScaleYProperty, 1.0) } },
                },
            },
            // 总览/市场/研究等：克制轻盈微浮回弹（零摇晃）
            _ => new Animation
            {
                Duration = TimeSpan.FromMilliseconds(230),
                Easing = new CubicEaseOut(),
                FillMode = FillMode.None,
                Children =
                {
                    new KeyFrame { Cue = new Cue(0.0), Setters = { new Setter(TranslateTransform.YProperty, 0.0), new Setter(ScaleTransform.ScaleXProperty, 0.95), new Setter(ScaleTransform.ScaleYProperty, 0.95) } },
                    new KeyFrame { Cue = new Cue(0.48), Setters = { new Setter(TranslateTransform.YProperty, -2.4), new Setter(ScaleTransform.ScaleXProperty, 1.10), new Setter(ScaleTransform.ScaleYProperty, 1.10) } },
                    new KeyFrame { Cue = new Cue(1.0), Setters = { new Setter(TranslateTransform.YProperty, 0.0), new Setter(ScaleTransform.ScaleXProperty, 1.0), new Setter(ScaleTransform.ScaleYProperty, 1.0) } },
                },
            },
        };

        _ = anim.RunAsync(icon);
    }

    public static void PlayDrawerSlide(Control drawer, Control? scrim, bool open, double hiddenOffsetX = -220)
        => _ = PlayDrawerSlideAsync(drawer, scrim, open, hiddenOffsetX);

    public static async Task PlayDrawerSlideAsync(Control drawer, Control? scrim, bool open, double hiddenOffsetX = -220)
    {
        try
        {
            if (open)
            {
                drawer.IsVisible = true;
                if (scrim != null) scrim.IsVisible = true;
                var aDrawer = new Animation
                {
                    Duration = TimeSpan.FromMilliseconds(185),
                    Easing = new CubicEaseOut(),
                    FillMode = FillMode.Forward,
                    Children =
                    {
                        new KeyFrame { Cue = new Cue(0.0), Setters = { new Setter(TranslateTransform.XProperty, hiddenOffsetX) } },
                        new KeyFrame { Cue = new Cue(1.0), Setters = { new Setter(TranslateTransform.XProperty, 0.0) } },
                    },
                };
                var tasks = new List<Task> { aDrawer.RunAsync(drawer) };
                if (scrim != null)
                {
                    var aScrim = new Animation
                    {
                        Duration = TimeSpan.FromMilliseconds(150),
                        Easing = new CubicEaseOut(),
                        FillMode = FillMode.Forward,
                        Children =
                        {
                            new KeyFrame { Cue = new Cue(0.0), Setters = { new Setter(Visual.OpacityProperty, 0.0) } },
                            new KeyFrame { Cue = new Cue(1.0), Setters = { new Setter(Visual.OpacityProperty, 1.0) } },
                        },
                    };
                    tasks.Add(aScrim.RunAsync(scrim));
                }
                await Task.WhenAll(tasks);
            }
            else
            {
                var aDrawer = new Animation
                {
                    Duration = TimeSpan.FromMilliseconds(145),
                    Easing = new CubicEaseOut(),
                    FillMode = FillMode.Forward,
                    Children =
                    {
                        new KeyFrame { Cue = new Cue(0.0), Setters = { new Setter(TranslateTransform.XProperty, 0.0) } },
                        new KeyFrame { Cue = new Cue(1.0), Setters = { new Setter(TranslateTransform.XProperty, hiddenOffsetX) } },
                    },
                };
                var tasks = new List<Task> { aDrawer.RunAsync(drawer) };
                if (scrim != null)
                {
                    var aScrim = new Animation
                    {
                        Duration = TimeSpan.FromMilliseconds(130),
                        Easing = new CubicEaseOut(),
                        FillMode = FillMode.Forward,
                        Children =
                        {
                            new KeyFrame { Cue = new Cue(0.0), Setters = { new Setter(Visual.OpacityProperty, 1.0) } },
                            new KeyFrame { Cue = new Cue(1.0), Setters = { new Setter(Visual.OpacityProperty, 0.0) } },
                        },
                    };
                    tasks.Add(aScrim.RunAsync(scrim));
                }
                await Task.WhenAll(tasks);
                drawer.IsVisible = false;
                if (scrim != null) scrim.IsVisible = false;
            }
        }
        catch { }
    }

    public static void PlayToastIn(Control toast)
    {
        toast.IsVisible = true;
        var anim = new Animation
        {
            Duration = TimeSpan.FromMilliseconds(170),
            Easing = new CubicEaseOut(),
            FillMode = FillMode.Forward,
            Children =
            {
                new KeyFrame { Cue = new Cue(0.0), Setters = { new Setter(Visual.OpacityProperty, 0.0), new Setter(TranslateTransform.XProperty, 18.0) } },
                new KeyFrame { Cue = new Cue(1.0), Setters = { new Setter(Visual.OpacityProperty, 1.0), new Setter(TranslateTransform.XProperty, 0.0) } },
            },
        };
        _ = anim.RunAsync(toast);
    }

    public static void PlayToastOut(Control toast) => _ = PlayToastOutAsync(toast);

    public static async Task PlayToastOutAsync(Control toast)
    {
        try
        {
            var anim = new Animation
            {
                Duration = TimeSpan.FromMilliseconds(140),
                Easing = new CubicEaseOut(),
                FillMode = FillMode.Forward,
                Children =
                {
                    new KeyFrame { Cue = new Cue(0.0), Setters = { new Setter(Visual.OpacityProperty, 1.0) } },
                    new KeyFrame { Cue = new Cue(1.0), Setters = { new Setter(Visual.OpacityProperty, 0.0) } },
                },
            };
            await anim.RunAsync(toast);
            toast.IsVisible = false;
        }
        catch { }
    }

    /// <summary>子标签页 / 步进向导丝滑水平切页（120fps 纯 GPU 位移 + 透明度过渡）。</summary>
    public static void PlayTabCrossFade(Control? target, double slideX = 12.0)
    {
        if (target == null) return;
        var anim = new Animation
        {
            Duration = TimeSpan.FromMilliseconds(190),
            Easing = new CubicEaseOut(),
            FillMode = FillMode.None,
            Children =
            {
                new KeyFrame
                {
                    Cue = new Cue(0.0),
                    Setters =
                    {
                        new Setter(Visual.OpacityProperty, 0.35),
                        new Setter(TranslateTransform.XProperty, slideX),
                    },
                },
                new KeyFrame
                {
                    Cue = new Cue(1.0),
                    Setters =
                    {
                        new Setter(Visual.OpacityProperty, 1.0),
                        new Setter(TranslateTransform.XProperty, 0.0),
                    },
                },
            },
        };
        _ = anim.RunAsync(target);
    }

    /// <summary>多卡片瀑布流依次进场动效（26ms 错峰交错上浮，机构终端级节奏感）。</summary>
    public static void PlayStaggeredEntrance(IEnumerable<Control> items, int stepDelayMs = 26)
    {
        int idx = 0;
        foreach (var item in items)
        {
            if (item == null) continue;
            int delay = Math.Min(260, idx * stepDelayMs);
            idx++;
            var anim = new Animation
            {
                Delay = TimeSpan.FromMilliseconds(delay),
                Duration = TimeSpan.FromMilliseconds(210),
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
                            new Setter(TranslateTransform.YProperty, 10.0),
                            new Setter(ScaleTransform.ScaleXProperty, 0.985),
                            new Setter(ScaleTransform.ScaleYProperty, 0.985),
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
            _ = anim.RunAsync(item);
        }
    }

    /// <summary>横幅/新手引导条纯 GPU 平滑展开或收起。</summary>
    public static void PlayBannerReveal(Control? banner, bool show)
    {
        if (banner == null) return;
        if (show)
        {
            banner.IsVisible = true;
            var anim = new Animation
            {
                Duration = TimeSpan.FromMilliseconds(200),
                Easing = new CubicEaseOut(),
                FillMode = FillMode.Forward,
                Children =
                {
                    new KeyFrame { Cue = new Cue(0.0), Setters = { new Setter(Visual.OpacityProperty, 0.0), new Setter(TranslateTransform.YProperty, -10.0) } },
                    new KeyFrame { Cue = new Cue(1.0), Setters = { new Setter(Visual.OpacityProperty, 1.0), new Setter(TranslateTransform.YProperty, 0.0) } },
                },
            };
            _ = anim.RunAsync(banner);
        }
        else
        {
            banner.IsVisible = false;
        }
    }

    /// <summary>实时连接状态指示点呼吸光晕脉冲（纯 GPU Opacity 周期循环，零 CPU 负担）。</summary>
    public static void StartBreathPulse(Control? dot)
    {
        if (dot == null) return;
        var anim = new Animation
        {
            Duration = TimeSpan.FromMilliseconds(2200),
            IterationCount = IterationCount.Infinite,
            PlaybackDirection = PlaybackDirection.Alternate,
            Easing = new SineEaseInOut(),
            Children =
            {
                new KeyFrame { Cue = new Cue(0.0), Setters = { new Setter(Visual.OpacityProperty, 1.0) } },
                new KeyFrame { Cue = new Cue(1.0), Setters = { new Setter(Visual.OpacityProperty, 0.42) } },
            },
        };
        _ = anim.RunAsync(dot);
    }
}
