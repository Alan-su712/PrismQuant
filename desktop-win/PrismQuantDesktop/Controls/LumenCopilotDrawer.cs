using System.Diagnostics;
using System.Text.Json;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Controls.Shapes;
using Avalonia.Input;
using Avalonia.Layout;
using Avalonia.Media;
using Avalonia.Threading;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Controls;

/// <summary>
/// Lumen AI Co-Pilot 独立可自由拖动居中亚克力指挥官窗口（Ctrl+J 呼出）：
/// - 真正接入后端 POST /api/copilot/chat，直连用户配置的真实大模型（Ollama / DeepSeek / OpenAI / Gemini / Qwen / OpenRouter 等）
/// - 自动注入嘉信实盘只读账户与 8 笔持仓、Alpha-X 加密、Polymarket 预测与风控预警作为只读上下文
/// - 支持真正的多轮上下文对话记忆、真实模型标识与耗时展示，绝不使用假模板冒充 AI
/// </summary>
public sealed class LumenCopilotWindow : Window
{
    private readonly WorkstationHost _host;
    private readonly Func<string> _getActiveContext;
    private readonly List<Dictionary<string, string>> _chatHistory = [];

    private readonly TextBlock _ctxBadgeTxt;
    private readonly TextBlock _modelBadgeTxt;
    private readonly StackPanel _feedSp = new() { Spacing = 10 };
    private readonly ScrollViewer _feedScroll;
    private readonly TextBox _promptBox;
    private readonly Button _btnSend;
    private bool _busy;

    public LumenCopilotWindow(WorkstationHost host, Func<string> getActiveContext)
    {
        _host = host;
        _getActiveContext = getActiveContext;

        Title = "Lumen AI Co-Pilot 指挥官";
        Width = 680;
        Height = 660;
        MinWidth = 480;
        MinHeight = 460;
        CanResize = true;
        WindowStartupLocation = WindowStartupLocation.CenterOwner;
        SystemDecorations = SystemDecorations.None;
        Background = Brushes.Transparent;

        // ─── 1. 可自由拖动顶栏 ────────────────────────────────────────
        var hdr = new Grid
        {
            ColumnDefinitions = new ColumnDefinitions("Auto,*,Auto"),
            Margin = new Thickness(16, 12, 12, 10),
            Background = Brushes.Transparent,
        };
        var logo = UiFactory.MakePrismLogo(24);
        logo.Margin = new Thickness(0, 0, 10, 0);
        var titleSp = new StackPanel { Spacing = 3 };
        var titleRow = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8, VerticalAlignment = VerticalAlignment.Center };
        titleRow.Children.Add(new TextBlock { Text = "Lumen AI Co-Pilot 指挥官", FontSize = 14.5, FontWeight = FontWeight.SemiBold, VerticalAlignment = VerticalAlignment.Center });
        var modelBadge = UiFactory.Badge("真实大模型直连", out _modelBadgeTxt, "#22C55E", "#2422C55E");
        titleRow.Children.Add(modelBadge);
        var ctxBadge = UiFactory.Badge("上下文：同步中…", out _ctxBadgeTxt, "#A78BFA", "#24A78BFA");
        ctxBadge.HorizontalAlignment = HorizontalAlignment.Left;
        titleSp.Children.Add(titleRow);
        titleSp.Children.Add(ctxBadge);

        var hdrBtns = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 4, VerticalAlignment = VerticalAlignment.Center };
        var bCfgLlm = new Button { Content = "切换模型", Classes = { "ghost" }, Padding = new Thickness(8, 3.5), FontSize = 11 };
        bCfgLlm.Click += (_, _) => _host.NavigateToSettingsSection("llm");
        var bClear = new Button { Content = "清空对话", Classes = { "ghost" }, Padding = new Thickness(8, 3.5), FontSize = 11 };
        bClear.Click += (_, _) =>
        {
            _chatHistory.Clear();
            _feedSp.Children.Clear();
            AddMessageCard("Lumen Co-Pilot", "多轮对话记忆已清空。你可以自由提问任何量化问题、让我分析你的嘉信实盘持仓，或审批 MCP Agent 提案。", isUser: false);
        };
        var bClose = new Button { Content = UiFactory.MakeIcon("IconClose", 12), Classes = { "icon-btn" }, Width = 28, Height = 28 };
        bClose.Click += (_, _) => Hide();
        hdrBtns.Children.Add(bCfgLlm); hdrBtns.Children.Add(bClear); hdrBtns.Children.Add(bClose);

        Grid.SetColumn(logo, 0); Grid.SetColumn(titleSp, 1); Grid.SetColumn(hdrBtns, 2);
        hdr.Children.Add(logo); hdr.Children.Add(titleSp); hdr.Children.Add(hdrBtns);
        hdr.PointerPressed += (_, e) =>
        {
            if (e.Source is Button) return;
            if (e.GetCurrentPoint(this).Properties.IsLeftButtonPressed) BeginMoveDrag(e);
        };

        var hdrWrap = new Border { BorderThickness = new Thickness(0, 0, 0, 1), Child = hdr };
        hdrWrap.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));

        // ─── 2. 快捷机构指令胶囊 ──────────────────────────────────────
        var quickWrap = new WrapPanel { Orientation = Orientation.Horizontal, Margin = new Thickness(16, 10, 16, 6) };
        foreach (var (lbl, q) in new[]
        {
            ("分析嘉信实盘持仓与风险", "请逐项分析我嘉信理财（Charles Schwab）实盘账户当前的净值、盈亏、单票集中度风险，并给出具体的降集中度与对冲建议"),
            ("今日跨市场作战简报", "请结合我当前美股实盘、模拟盘、Alpha-X 加密和 Polymarket 预测市场数据，生成一份简洁的今日作战简报"),
            ("诊断组合风控与杠杆", "请检查我跨市场的仓位、现金缓冲与保证金风险，告诉我最需要优先处理的 3 个风险点"),
            ("拉取 Agent 待审批提案", "__PROPOSALS__"),
            ("执行全市场对账审计", "__RECONCILE__"),
        })
        {
            string capQ = q;
            var btn = new Button { Content = lbl, Classes = { "ghost" }, Padding = new Thickness(9, 4), FontSize = 11.5, Margin = new Thickness(0, 0, 6, 6) };
            btn.Click += async (_, _) => await HandlePromptAsync(capQ);
            quickWrap.Children.Add(btn);
        }

        // ─── 3. 对话滚动区 ────────────────────────────────────────────
        _feedScroll = new ScrollViewer { Padding = new Thickness(16, 4, 16, 12), Content = _feedSp };

        // ─── 4. 底部输入区 ────────────────────────────────────────────
        _promptBox = UiFactory.MakeInput("自由提问或输入「分析我的嘉信实盘账户」，按 Enter 发送…");
        _promptBox.MinHeight = 36;
        _promptBox.KeyDown += async (_, e) =>
        {
            if (e.Key == Key.Enter)
            {
                e.Handled = true;
                await SubmitFromBoxAsync();
            }
        };
        _btnSend = new Button { Content = "发送", Classes = { "primary" }, Padding = new Thickness(16, 6), MinHeight = 36 };
        _btnSend.Click += async (_, _) => await SubmitFromBoxAsync();
        var inputGrid = new Grid { ColumnDefinitions = new ColumnDefinitions("*,8,Auto"), Margin = new Thickness(16, 10, 16, 14) };
        Grid.SetColumn(_promptBox, 0); Grid.SetColumn(_btnSend, 2);
        inputGrid.Children.Add(_promptBox); inputGrid.Children.Add(_btnSend);

        var inputWrap = new Border { BorderThickness = new Thickness(0, 1, 0, 0), Child = inputGrid };
        inputWrap.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));

        var layout = new Grid { RowDefinitions = new RowDefinitions("Auto,Auto,*,Auto") };
        Grid.SetRow(hdrWrap, 0); Grid.SetRow(quickWrap, 1); Grid.SetRow(_feedScroll, 2); Grid.SetRow(inputWrap, 3);
        layout.Children.Add(hdrWrap); layout.Children.Add(quickWrap); layout.Children.Add(_feedScroll); layout.Children.Add(inputWrap);

        var shell = new Border
        {
            CornerRadius = new CornerRadius(8),
            BorderThickness = new Thickness(0),
            Child = layout,
        };
        shell.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfacePopupGlassBrush"));
        Content = shell;

        Opened += (_, _) =>
        {
            NativeWindowChrome.ApplyWin11Acrylic(this);
            RefreshContext();
            LocaleService.ApplyToTree(this);
            _ = RefreshConfiguredModelBadgeAsync();
            MotionEngine.PlayCommandPaletteIn(shell);
            _promptBox.Focus();
        };
        Closing += (_, e) =>
        {
            e.Cancel = true;
            Hide();
        };
        KeyDown += (_, e) =>
        {
            if (e.Key == Key.Escape) { e.Handled = true; Hide(); }
        };

        AddMessageCard("Lumen Co-Pilot", "你好！我已直连你在「设置 → LLM 大模型网关」中配置的真实大模型，并实时只读挂载你的嘉信理财实盘、加密与预测市场账本。\n拖动顶栏可自由摆放此窗口，直接打字即可多轮自然对话。", isUser: false);
    }

    private async Task RefreshConfiguredModelBadgeAsync()
    {
        try
        {
            var r = await _host.Api.GetAsync("/api/settings", suppressAuthEvent: true, timeoutSec: 6);
            if (!r.Ok) return;
            var cfg = r.Data.GetObj("config").ValueKind == JsonValueKind.Object ? r.Data.GetObj("config") : r.Data;
            string prov = cfg.GetStrOr("llm_provider", "ollama");
            string mod = cfg.GetStrOr("llm_model", "");
            if (!string.IsNullOrWhiteSpace(mod))
                _modelBadgeTxt.Text = $"{prov} · {mod}";
        }
        catch { }
    }

    public void ShowCentered(Window? owner)
    {
        RefreshContext();
        if (!IsVisible)
        {
            if (owner != null && owner.IsVisible)
            {
                double scale = owner.RenderScaling > 0 ? owner.RenderScaling : 1.0;
                int x = owner.Position.X + (int)Math.Round((owner.Bounds.Width - Width) * 0.5 * scale);
                int y = owner.Position.Y + (int)Math.Round((owner.Bounds.Height - Height) * 0.5 * scale);
                Position = new PixelPoint(Math.Max(20, x), Math.Max(20, y));
                WindowStartupLocation = WindowStartupLocation.Manual;
            }
            Show();
        }
        if (WindowState == WindowState.Minimized) WindowState = WindowState.Normal;
        NativeWindowChrome.ApplyWin11Acrylic(this);
        Activate();
        _ = RefreshConfiguredModelBadgeAsync();
        _promptBox.Focus();
    }

    public void RefreshContext()
    {
        _ctxBadgeTxt.Text = $"上下文：{_getActiveContext()}";
    }

    public void AskExternally(string question, Window? owner = null)
    {
        ShowCentered(owner);
        _ = HandlePromptAsync(question);
    }

    private async Task SubmitFromBoxAsync()
    {
        if (_busy) return;
        string txt = (_promptBox.Text ?? "").Trim();
        if (string.IsNullOrEmpty(txt)) return;
        _promptBox.Text = "";
        await HandlePromptAsync(txt);
    }

    private (Border Card, DispatcherTimer Timer, TextBlock StatusTxt) AppendThinkingCard(string stageText)
    {
        var dots = new Ellipse[3];
        var dotsSp = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 5, VerticalAlignment = VerticalAlignment.Center };
        for (int i = 0; i < 3; i++)
        {
            dots[i] = new Ellipse { Width = 6, Height = 6, Fill = new SolidColorBrush(Color.Parse("#60A5FA")), Opacity = 0.35 };
            dotsSp.Children.Add(dots[i]);
        }

        var sw = Stopwatch.StartNew();
        var stTxt = new TextBlock { Text = $"{stageText} (0.0s)", FontSize = 12, FontWeight = FontWeight.Medium, VerticalAlignment = VerticalAlignment.Center };
        var topRow = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 10, VerticalAlignment = VerticalAlignment.Center };
        topRow.Children.Add(dotsSp);
        topRow.Children.Add(stTxt);

        var prog = new ProgressBar { IsIndeterminate = true, Height = 2.5, MinHeight = 2.5, Margin = new Thickness(0, 6, 0, 0) };
        var body = new StackPanel();
        body.Children.Add(topRow);
        body.Children.Add(prog);

        var card = new Border
        {
            CornerRadius = new CornerRadius(10),
            BorderThickness = new Thickness(1),
            Padding = new Thickness(13, 10),
            Child = body,
        };
        card.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceSubtleBrush"));
        card.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("AccentBlueBrush"));

        int tick = 0;
        var timer = new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(160) };
        timer.Tick += (_, _) =>
        {
            tick++;
            for (int i = 0; i < 3; i++)
                dots[i].Opacity = ((tick + i) % 3 == 0) ? 1.0 : 0.32;
            stTxt.Text = $"{stageText} ({sw.Elapsed.TotalSeconds:F1}s)";
        };
        timer.Start();

        _feedSp.Children.Add(card);
        _feedScroll.ScrollToEnd();
        return (card, timer, stTxt);
    }

    private async Task HandlePromptAsync(string prompt)
    {
        if (_busy) return;
        _busy = true;
        _btnSend.IsEnabled = false;
        _btnSend.Content = "推理中…";
        RefreshContext();

        try
        {
            if (prompt == "__PROPOSALS__")
            {
                AddMessageCard("你", "拉取待审批 MCP Agent 提案队列", isUser: true);
                var (tc, tt, _) = AppendThinkingCard("正在拉取 MCP 审批提案队列…");
                try { await LoadProposalsAsync(); }
                finally { tt.Stop(); _feedSp.Children.Remove(tc); }
                return;
            }
            if (prompt == "__RECONCILE__")
            {
                AddMessageCard("你", "执行全市场账本对账审计", isUser: true);
                var (tc, tt, _) = AppendThinkingCard("正在比对三市场账本与渠道快照…");
                try
                {
                    var rec = await _host.Api.PostAsync("/api/reconcile/run", new { });
                    tt.Stop(); _feedSp.Children.Remove(tc);
                    if (rec.Ok)
                    {
                        int drifts = (int)rec.Data.GetNum("drift_count", 0);
                        await StreamMessageCardAsync("Lumen Co-Pilot · 对账引擎", drifts == 0
                            ? $"全市场 {rec.Data.GetNum("domains_checked"):0} 个托管域对账完成，零漂移（RECONCILED），已写入 SHA-256 防篡改审计链。"
                            : $"⚠ 检测到 {drifts} 项账本漂移！建议立即前往「风控 → 实时对账中心」核查。");
                        if (drifts > 0) AudioRadarService.PlayRiskSiren();
                    }
                    else AddMessageCard("Lumen Co-Pilot", $"对账接口返回错误：{rec.Error}", isUser: false);
                }
                finally { tt.Stop(); _feedSp.Children.Remove(tc); }
                return;
            }

            AddMessageCard("你", prompt, isUser: true);
            _chatHistory.Add(new Dictionary<string, string> { ["role"] = "user", ["content"] = prompt });
            while (_chatHistory.Count > 12) _chatHistory.RemoveAt(0);

            var (thinkCard, thinkTimer, _) = AppendThinkingCard($"正在调用 {_modelBadgeTxt.Text} 进行实时推理…");

            try
            {
                // 真正调用后端大模型多轮对话网关（支持本地 Ollama 冷加载最长 120s，绝不用假模板敷衍）
                var llmRes = await _host.Api.PostAsync("/api/copilot/chat", new
                {
                    prompt,
                    messages = _chatHistory,
                    active_view = _getActiveContext(),
                    active_venue = _host.ActiveTradfiVenue,
                }, suppressAuthEvent: true, timeoutSec: 120);

                thinkTimer.Stop();
                _feedSp.Children.Remove(thinkCard);

                if (llmRes.Ok && llmRes.Data.GetBool("ok"))
                {
                    string reply = llmRes.Data.GetStr("reply");
                    string prov = llmRes.Data.GetStrOr("provider_label", llmRes.Data.GetStrOr("provider", "LLM"));
                    string mod = llmRes.Data.GetStr("model");
                    double ms = llmRes.Data.GetNum("latency_ms", llmRes.LatencyMs);
                    if (!string.IsNullOrWhiteSpace(mod))
                        _modelBadgeTxt.Text = $"{llmRes.Data.GetStrOr("provider", "llm")} · {mod}";

                    _chatHistory.Add(new Dictionary<string, string> { ["role"] = "assistant", ["content"] = reply });
                    string senderTag = $"Lumen AI · {prov} ({mod}) · {ms / 1000.0:F1}s";
                    await StreamMessageCardAsync(senderTag, reply, showQuickLinks: false);
                }
                else
                {
                    // 失败时明确告知真实原因并提供一键跳转模型网关设置，绝不伪造固定答复
                    string errMsg = llmRes.Data.ValueKind == JsonValueKind.Object && !string.IsNullOrWhiteSpace(llmRes.Data.GetStr("error"))
                        ? llmRes.Data.GetStr("error")
                        : (!string.IsNullOrWhiteSpace(llmRes.Error) ? llmRes.Error : "大模型接口无响应");
                    AddErrorCardWithConfigLink($"真实大模型调用未成功：{errMsg}");
                }
            }
            catch (Exception ex)
            {
                thinkTimer.Stop();
                _feedSp.Children.Remove(thinkCard);
                AddErrorCardWithConfigLink($"调用大模型出现异常：{ex.Message}");
            }
        }
        finally
        {
            _busy = false;
            _btnSend.IsEnabled = true;
            _btnSend.Content = "发送";
            _promptBox.Focus();
        }
    }

    private void AddErrorCardWithConfigLink(string errText)
    {
        var sp = new StackPanel { Spacing = 8 };
        sp.Children.Add(new TextBlock
        {
            Text = $"Lumen AI · 连接提示 · {DateTime.Now:HH:mm:ss}",
            FontSize = 10.5,
            Classes = { "caption", "mono" },
            Foreground = new SolidColorBrush(Color.Parse("#F59E0B")),
        });
        sp.Children.Add(new TextBlock { Text = errText, FontSize = 12, TextWrapping = TextWrapping.Wrap, LineHeight = 18 });
        var btn = new Button { Content = "前往配置 LLM 大模型网关 →", Classes = { "primary" }, Padding = new Thickness(12, 5), FontSize = 11.5, HorizontalAlignment = HorizontalAlignment.Left };
        btn.Click += (_, _) => _host.NavigateToSettingsSection("llm");
        sp.Children.Add(btn);

        var card = new Border
        {
            CornerRadius = new CornerRadius(10),
            BorderThickness = new Thickness(1),
            BorderBrush = new SolidColorBrush(Color.Parse("#66F59E0B")),
            Padding = new Thickness(13, 10),
            Child = sp,
        };
        card.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceSubtleBrush"));
        _feedSp.Children.Add(card);
        _feedScroll.ScrollToEnd();
    }

    private async Task LoadProposalsAsync()
    {
        var res = await _host.Api.GetAsync("/api/agent-hub/overview", suppressAuthEvent: true, timeoutSec: 12);
        if (!res.Ok)
        {
            AddMessageCard("Lumen Co-Pilot", $"获取 Agent 提案队列失败：{res.Error}", isUser: false);
            return;
        }
        var props = res.Data.GetArr("proposals");
        var pending = props.Where(p =>
            string.Equals(p.GetStr("status"), "PENDING_HUMAN_APPROVAL", StringComparison.OrdinalIgnoreCase)
            || string.Equals(p.GetStr("status"), "pending", StringComparison.OrdinalIgnoreCase)).Take(5).ToList();
        if (pending.Count == 0)
        {
            await StreamMessageCardAsync("Lumen Co-Pilot", $"当前无待人工审批的 MCP Agent 提案（历史累计 {props.Count} 条）。");
            return;
        }
        foreach (var p in pending)
        {
            string pid = p.GetStrOr("proposal_id", p.GetStr("id"));
            string title = $"{p.GetStr("side")} {p.GetStr("symbol")} · ${p.GetNum("notional_usd"):N0} ({p.GetStr("venue")})";
            string summary = p.GetStrOr("rationale", p.GetStrOr("summary", "等待人工风控审批"));
            AddProposalApprovalCard(pid, title, summary);
        }
    }

    private async Task StreamMessageCardAsync(string sender, string fullText, bool showQuickLinks = false)
    {
        var sp = new StackPanel { Spacing = 5 };
        sp.Children.Add(new TextBlock
        {
            Text = $"{sender} · {DateTime.Now:HH:mm:ss}",
            FontSize = 10.5,
            Classes = { "caption", "mono" },
            Foreground = UiFactory.ResBrush("AccentBlueTextBrush", "#60A5FA"),
        });
        var bodyTb = new TextBlock { Text = "", FontSize = 12.5, TextWrapping = TextWrapping.Wrap, LineHeight = 20 };
        sp.Children.Add(bodyTb);

        var card = new Border
        {
            CornerRadius = new CornerRadius(10),
            BorderThickness = new Thickness(1),
            Padding = new Thickness(13, 10),
            Child = sp,
        };
        card.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceSubtleBrush"));
        card.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));
        _feedSp.Children.Add(card);

        int step = Math.Max(4, fullText.Length / 48);
        for (int i = step; i < fullText.Length; i += step)
        {
            bodyTb.Text = fullText[..i] + "▍";
            _feedScroll.ScrollToEnd();
            await Task.Delay(12);
        }
        bodyTb.Text = fullText;

        if (showQuickLinks)
        {
            var links = new WrapPanel { Orientation = Orientation.Horizontal, Margin = new Thickness(0, 4, 0, 0) };
            Button LinkBtn(string label, Action act)
            {
                var b = new Button { Content = label, Classes = { "ghost" }, Padding = new Thickness(9, 3.5), FontSize = 11, Margin = new Thickness(0, 0, 6, 2) };
                b.Click += (_, _) => act();
                return b;
            }
            links.Children.Add(LinkBtn("前往组合风控与对账 →", () => _host.Navigate("risk")));
            links.Children.Add(LinkBtn("前往图表交易 →", () => _host.Navigate("trade")));
            sp.Children.Add(links);
        }
        _feedScroll.ScrollToEnd();
    }

    private void AddProposalApprovalCard(string id, string title, string summary)
    {
        var sp = new StackPanel { Spacing = 6 };
        var hdr = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
        hdr.Children.Add(new TextBlock { Text = $"{title} ({id})", FontSize = 12.5, FontWeight = FontWeight.SemiBold, TextWrapping = TextWrapping.Wrap });
        var bd = UiFactory.Badge("待审批", out _, "#F59E0B", "#24F59E0B");
        Grid.SetColumn(bd, 1); hdr.Children.Add(bd);
        sp.Children.Add(hdr);
        sp.Children.Add(new TextBlock { Text = summary, FontSize = 11.5, Classes = { "muted" }, TextWrapping = TextWrapping.Wrap });

        var btns = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8 };
        var bApprove = new Button { Content = "批准放行", Classes = { "success" }, Padding = new Thickness(10, 4), FontSize = 11 };
        var bReject = new Button { Content = "驳回", Classes = { "danger" }, Padding = new Thickness(10, 4), FontSize = 11 };
        bApprove.Click += async (_, _) =>
        {
            var r = await _host.Api.PostAsync("/api/agent-hub/proposals/decide", new { proposal_id = id, decision = "approve", note = "Approved via Lumen Co-Pilot" });
            _host.Notify(r.Ok ? $"已批准提案 {id}" : r.Error, !r.Ok);
            bApprove.IsEnabled = bReject.IsEnabled = false;
        };
        bReject.Click += async (_, _) =>
        {
            var r = await _host.Api.PostAsync("/api/agent-hub/proposals/decide", new { proposal_id = id, decision = "reject", note = "Rejected via Lumen Co-Pilot" });
            _host.Notify(r.Ok ? $"已驳回提案 {id}" : r.Error, !r.Ok);
            bApprove.IsEnabled = bReject.IsEnabled = false;
        };
        btns.Children.Add(bApprove); btns.Children.Add(bReject);
        sp.Children.Add(btns);

        var card = new Border { CornerRadius = new CornerRadius(9), BorderThickness = new Thickness(1), Padding = new Thickness(12, 9), Child = sp };
        card.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceCardBrush"));
        card.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("AccentBlueBrush"));
        _feedSp.Children.Add(card);
        _feedScroll.ScrollToEnd();
    }

    private void AddMessageCard(string sender, string text, bool isUser)
    {
        var sp = new StackPanel { Spacing = 4 };
        sp.Children.Add(new TextBlock
        {
            Text = $"{sender} · {DateTime.Now:HH:mm:ss}",
            FontSize = 10.5,
            Classes = { "caption", "mono" },
            Foreground = isUser ? UiFactory.ResBrush("AccentBlueTextBrush", "#60A5FA") : UiFactory.ResBrush("TextMutedBrush", "#94A3B8"),
        });
        sp.Children.Add(new TextBlock { Text = text, FontSize = 12.5, TextWrapping = TextWrapping.Wrap, LineHeight = 20 });

        var card = new Border
        {
            CornerRadius = new CornerRadius(10),
            BorderThickness = new Thickness(1),
            Padding = new Thickness(13, 9),
            Child = sp,
        };
        card.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension(isUser ? "AccentBlueBgBrush" : "SurfaceSubtleBrush"));
        card.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));
        _feedSp.Children.Add(card);
        _feedScroll.ScrollToEnd();
    }
}
