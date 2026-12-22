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
        var timer = new DispatcherTimer(DispatcherPriority.Background) { Interval = TimeSpan.FromMilliseconds(33) };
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
    /// <summary>
    /// <summary>
    /// 切页同步预置初始帧：必须在元素挂载/可见之前调用，彻底消灭首帧以终点态闪现再拉回起点的“抽动”根因。
    /// </summary>
    public static void PreparePageEntrance(Control? element, double startY = 12.0, double startScale = 0.986)
    {
        if (element == null) return;
        var (_, sc, tt) = EnsureFluidTransform(element);
        element.Opacity = 0.0;
        sc.ScaleX = startScale;
        sc.ScaleY = startScale;
        tt.X = 0.0;
        tt.Y = startY;
    }

    /// <summary>
    /// Apple macOS Pro 120fps 纯 GPU 空间浮现切页动效（零首帧回弹抽动）：
    /// Scale(0.986 → 1.0) + TranslateY(12px → 0) + Opacity(0 → 1)，265ms Quartic Ease-Out。
    /// </summary>
    public static void PlayPageEntrance(Control? element)
    {
        if (element == null) return;
        RunFluidReveal(element, startX: 0.0, startY: 12.0, startScale: 0.986, durationMs: 265.0);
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

    private static void RunFluidReveal(Control target, double startX, double startY, double startScale, double durationMs)
    {
        var st = TabAnims.GetOrCreateValue(target);
        int gen = ++st.Gen;
        var (_, sc, tt) = EnsureFluidTransform(target);

        var tl = TopLevel.GetTopLevel(target);
        if (tl == null)
        {
            target.Opacity = 1.0;
            sc.ScaleX = 1.0;
            sc.ScaleY = 1.0;
            tt.X = 0.0;
            tt.Y = 0.0;
            return;
        }

        // 同步设好首帧起点，确保合成器第一帧直接从起点开始单调推进，永不闪跳
        target.Opacity = 0.0;
        sc.ScaleX = startScale;
        sc.ScaleY = startScale;
        tt.X = startX;
        tt.Y = startY;

        var sw = Stopwatch.StartNew();
        void Step(TimeSpan _)
        {
            if (st.Gen != gen) return;
            double p = Math.Clamp(sw.Elapsed.TotalMilliseconds / durationMs, 0.0, 1.0);
            // Apple 标准高速启动 + 长阻尼收敛曲线 (Quartic Ease-Out)
            double ease = 1.0 - Math.Pow(1.0 - p, 4.0);
            // 透明度比空间位移稍快完成，避免半透明拖影
            double opEase = 1.0 - Math.Pow(1.0 - Math.Clamp(p / 0.72, 0.0, 1.0), 3.0);

            target.Opacity = opEase;
            double curScale = startScale + (1.0 - startScale) * ease;
            sc.ScaleX = curScale;
            sc.ScaleY = curScale;
            tt.X = startX * (1.0 - ease);
            tt.Y = startY * (1.0 - ease);

            if (p < 1.0)
            {
                tl.RequestAnimationFrame(Step);
            }
            else
            {
                target.Opacity = 1.0;
                sc.ScaleX = 1.0;
                sc.ScaleY = 1.0;
                tt.X = 0.0;
                tt.Y = 0.0;
            }
        }
        tl.RequestAnimationFrame(Step);
    }

    /// <summary>120fps Apple 阻尼弹簧微按压反馈（1.0 -> 0.962 -> 1.008 -> 1.0，跟手弹性，零背景闪烁）。</summary>
    public static void PlayTactileSpring(Control? target)
    {
        if (target == null) return;
        var tl = TopLevel.GetTopLevel(target);
        if (tl == null) return;
        var st = TabAnims.GetOrCreateValue(target);
        int gen = ++st.Gen;
        var (_, sc, _) = EnsureFluidTransform(target);
        var sw = Stopwatch.StartNew();
        const double dur = 210.0;
        void Step(TimeSpan _)
        {
            if (st.Gen != gen) return;
            double p = Math.Clamp(sw.Elapsed.TotalMilliseconds / dur, 0.0, 1.0);
            double s;
            if (p < 0.28)
            {
                double t = p / 0.28;
                s = 1.0 - 0.038 * (1.0 - Math.Pow(1.0 - t, 2.0));
            }
            else
            {
                // 轻度过冲欠阻尼弹簧回弹（Apple 经典触觉曲线）
                double t = (p - 0.28) / 0.72;
                double decay = Math.Exp(-5.2 * t);
                s = 1.0 - 0.038 * decay * Math.Cos(Math.PI * 1.45 * t);
            }
            sc.ScaleX = s;
            sc.ScaleY = s;
            if (p < 1.0) tl.RequestAnimationFrame(Step);
            else { sc.ScaleX = 1.0; sc.ScaleY = 1.0; }
        }
        tl.RequestAnimationFrame(Step);
    }

    /// <summary>120fps 底部抽屉平滑展开/收起高度动效（配合纯透明度淡入淡出）。</summary>
    public static void PlayDrawerHeight(Control? target, bool open, double expandedHeight, double durationMs = 210)
    {
        if (target == null) return;
        var st = TabAnims.GetOrCreateValue(target);
        int gen = ++st.Gen;
        var tl = TopLevel.GetTopLevel(target);
        if (tl == null)
        {
            target.IsVisible = open;
            target.Height = open ? expandedHeight : 0;
            target.Opacity = open ? 1.0 : 0.0;
            return;
        }

        if (open) target.IsVisible = true;
        double startH = double.IsNaN(target.Height) ? (open ? 0 : expandedHeight) : target.Height;
        double endH = open ? expandedHeight : 0.0;
        double startO = target.Opacity;
        double endO = open ? 1.0 : 0.0;
        var sw = Stopwatch.StartNew();

        void Step(TimeSpan _)
        {
            if (st.Gen != gen) return;
            double p = Math.Clamp(sw.Elapsed.TotalMilliseconds / durationMs, 0.0, 1.0);
            double ease = 1.0 - Math.Pow(1.0 - p, 3.0);
            target.Height = startH + (endH - startH) * ease;
            target.Opacity = startO + (endO - startO) * ease;
            if (p < 1.0)
            {
                tl.RequestAnimationFrame(Step);
            }
            else
            {
                target.Height = endH;
                target.Opacity = endO;
                if (!open) target.IsVisible = false;
            }
        }
        tl.RequestAnimationFrame(Step);
    }

    /// <summary>左侧导航指示条已按用户要求移除，保留兼容空方法。</summary>
    public static void PlayRailPillSlide(Control? indicator, double fromY, double toY)
    {
        // Intentionally no-op: left rail vertical pill removed.
    }

    /// <summary>源自 DawnUI `01/bell-toggle`：新通知到达时铃铛阻尼摆动 + 未读角标弹性弹出。</summary>
    public static void PlayBellRing(Control? bellIcon, Control? badge = null)
    {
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

    /// <summary>源自 DawnUI `06/private-balance`：隐私掩码切换柔和缩放淡变。</summary>
    public static void PlayPrivacyMaskMorph(Control? target)
    {
        if (target == null) return;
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

    /// <summary>Win11 Fluent 原生下拉/扩展菜单 120fps 平滑垂直滑入 + 淡入（仅平移与透明度，零 ScaleY 防止裁切 Popup 视口）。</summary>
    public static void PlayDropdownPopupIn(Control? surface)
    {
        if (surface == null) return;
        var anim = new Animation
        {
            Duration = TimeSpan.FromMilliseconds(135),
            Easing = new CubicEaseOut(),
            FillMode = FillMode.None,
            Children =
            {
                new KeyFrame
                {
                    Cue = new Cue(0.0),
                    Setters =
                    {
                        new Setter(Visual.OpacityProperty, 0.92),
                        new Setter(TranslateTransform.YProperty, -6.0),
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
        _ = anim.RunAsync(surface).ContinueWith(_ =>
        {
            Avalonia.Threading.Dispatcher.UIThread.Post(() =>
            {
                surface.Opacity = 1.0;
            });
        });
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
        _ = anim.RunAsync(element).ContinueWith(_ =>
        {
            Avalonia.Threading.Dispatcher.UIThread.Post(() =>
            {
                // 稳态复位：防止高速切页或窗口缩放打断动画导致界面卡在半透明态
                element.Opacity = 1.0;
            });
        });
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

    /// <summary>源自 LeiBox `liquid-glass-toast`：弹性滑入 + 轻微过冲回稳。</summary>
    public static void PlayToastIn(Control toast)
    {
        toast.IsVisible = true;
        toast.RenderTransformOrigin = RelativePoint.Center;
        var anim = new Animation
        {
            Duration = TimeSpan.FromMilliseconds(240),
            Easing = new CubicEaseOut(),
            FillMode = FillMode.Forward,
            Children =
            {
                new KeyFrame { Cue = new Cue(0.0), Setters = { new Setter(Visual.OpacityProperty, 0.0), new Setter(TranslateTransform.XProperty, 28.0), new Setter(ScaleTransform.ScaleXProperty, 0.96), new Setter(ScaleTransform.ScaleYProperty, 0.96) } },
                new KeyFrame { Cue = new Cue(0.72), Setters = { new Setter(Visual.OpacityProperty, 1.0), new Setter(TranslateTransform.XProperty, -3.0), new Setter(ScaleTransform.ScaleXProperty, 1.01), new Setter(ScaleTransform.ScaleYProperty, 1.01) } },
                new KeyFrame { Cue = new Cue(1.0), Setters = { new Setter(Visual.OpacityProperty, 1.0), new Setter(TranslateTransform.XProperty, 0.0), new Setter(ScaleTransform.ScaleXProperty, 1.0), new Setter(ScaleTransform.ScaleYProperty, 1.0) } },
            },
        };
        _ = anim.RunAsync(toast);
    }

    /// <summary>已禁用指针动态光斑边框（彻底消除鼠标划过/点击时卡片闪烁及覆盖选中边框的问题，零额外 GC 与重绘）。</summary>
    public static void AttachPointerSpotlight(Border card, string accentHex = "#60A5FA")
    {
        // Intentionally no-op: keep card borders calm, stable, and 0% CPU overhead on hover.
    }

    /// <summary>源自 LeiBox `tactile-push-button`：按压微缩 + 松手弹性回弹。</summary>
    public static void AttachTactilePress(Control control)
    {
        control.RenderTransformOrigin = RelativePoint.Center;
        control.PointerPressed += (_, _) =>
        {
            var down = new Animation
            {
                Duration = TimeSpan.FromMilliseconds(75),
                Easing = new CubicEaseOut(),
                FillMode = FillMode.Forward,
                Children =
                {
                    new KeyFrame { Cue = new Cue(1.0), Setters = { new Setter(ScaleTransform.ScaleXProperty, 0.972), new Setter(ScaleTransform.ScaleYProperty, 0.972) } },
                },
            };
            _ = down.RunAsync(control);
        };
        void Release()
        {
            var up = new Animation
            {
                Duration = TimeSpan.FromMilliseconds(150),
                Easing = new CubicEaseOut(),
                FillMode = FillMode.None,
                Children =
                {
                    new KeyFrame { Cue = new Cue(0.6), Setters = { new Setter(ScaleTransform.ScaleXProperty, 1.012), new Setter(ScaleTransform.ScaleYProperty, 1.012) } },
                    new KeyFrame { Cue = new Cue(1.0), Setters = { new Setter(ScaleTransform.ScaleXProperty, 1.0), new Setter(ScaleTransform.ScaleYProperty, 1.0) } },
                },
            };
            _ = up.RunAsync(control);
        }
        control.PointerReleased += (_, _) => Release();
        control.PointerExited += (_, _) => Release();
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
    private sealed class TabAnimState { public int Gen; }
    private static readonly ConditionalWeakTable<Control, TabAnimState> TabAnims = new();

    /// <summary>
    /// 子模块/分段切换 120fps Apple 方向性流体滑入（同步预置起点零回弹抽动）：
    /// 支持正负 slideX 控制滑入方向，搭配 0.992 → 1.0 微缩放与 225ms Quartic 阻尼收敛。
    /// </summary>
    public static void PlayTabCrossFade(Control? target, double slideX = 14.0)
    {
        if (target == null) return;
        RunFluidReveal(target, startX: slideX, startY: 0.0, startScale: 0.992, durationMs: 225.0);
    }

    /// <summary>
    /// 120fps 单时钟同步卡片瀑布流错峰浮现（同步预置首帧，100% 杜绝旧 Avalonia Animation 首帧闪烁）。
    /// </summary>
    public static void PlayStaggeredEntrance(IEnumerable<Control> items, int stepDelayMs = 34)
    {
        var list = items.Where(x => x != null).ToList();
        if (list.Count == 0) return;

        TopLevel? tl = null;
        foreach (var it in list)
        {
            tl ??= TopLevel.GetTopLevel(it);
        }
        if (tl == null) return;

        var entries = new List<(Control Ctrl, ScaleTransform Sc, TranslateTransform Tt, TabAnimState St, int Gen, double DelayMs)>(list.Count);
        for (int i = 0; i < list.Count; i++)
        {
            var ctrl = list[i];
            var st = TabAnims.GetOrCreateValue(ctrl);
            int gen = ++st.Gen;
            var (_, sc, tt) = EnsureFluidTransform(ctrl);
            ctrl.Opacity = 0.0;
            sc.ScaleX = 0.978;
            sc.ScaleY = 0.978;
            tt.X = 0.0;
            tt.Y = 13.0;
            entries.Add((ctrl, sc, tt, st, gen, Math.Min(280.0, i * (double)stepDelayMs)));
        }

        const double itemDur = 260.0;
        var sw = Stopwatch.StartNew();

        void Step(TimeSpan _)
        {
            double elapsed = sw.Elapsed.TotalMilliseconds;
            bool anyAlive = false;
            foreach (var (ctrl, sc, tt, st, gen, delay) in entries)
            {
                if (st.Gen != gen) continue;
                double local = elapsed - delay;
                if (local <= 0.0)
                {
                    anyAlive = true;
                    continue;
                }
                double p = Math.Clamp(local / itemDur, 0.0, 1.0);
                double ease = 1.0 - Math.Pow(1.0 - p, 4.0);
                double op = 1.0 - Math.Pow(1.0 - Math.Clamp(p / 0.7, 0.0, 1.0), 3.0);
                ctrl.Opacity = op;
                double curS = 0.978 + 0.022 * ease;
                sc.ScaleX = curS;
                sc.ScaleY = curS;
                tt.Y = 13.0 * (1.0 - ease);
                if (p < 1.0) anyAlive = true;
                else
                {
                    ctrl.Opacity = 1.0;
                    sc.ScaleX = 1.0;
                    sc.ScaleY = 1.0;
                    tt.Y = 0.0;
                }
            }
            if (anyAlive) tl.RequestAnimationFrame(Step);
        }

        tl.RequestAnimationFrame(Step);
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
