using System.Diagnostics;
using System.Text.Json;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Controls.Shapes;
using Avalonia.Input;
using Avalonia.Layout;
using Avalonia.Media;
using Avalonia.Threading;
using Avalonia.VisualTree;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Controls;

/// <summary>本机诊断和模型对话隔离，本机结果不加入对话历史。</summary>
public sealed partial class LumenCopilotWindow : Window
{
    private readonly WorkstationHost _host;
    private readonly Func<string> _getActiveContext;
    private readonly List<Dictionary<string, string>> _chatHistory = [];

    private readonly TextBlock _ctxBadgeTxt;
    private readonly TextBlock _modelBadgeTxt;
    private readonly SkiaThinkingOrbControl _headerOrb = new() { Width = 34, Height = 34, State = ThinkingOrbState.Idle, Margin = new Thickness(0, 0, 8, 0) };
    private readonly StackPanel _feedSp = new() { Spacing = UiScale.Gap };
    private readonly ScrollViewer _feedScroll;
    private readonly TextBox _promptBox;
    private readonly Button _btnSend;
    private readonly Button _btnJumpBottom;
    private CancellationTokenSource? _activeGenCts;
    private bool _userScrolledUp;
    private bool _busy;
    private bool _closingSession;

    internal void EndSession()
    {
        _closingSession = true;
        _activeGenCts?.Cancel();
        _pin = null;
        _chatHistory.Clear();
        _promptBox.Text = "";
        _feedSp.Children.Clear();
        Close();
    }

    public LumenCopilotWindow(WorkstationHost host, Func<string> getActiveContext)
    {
        _host = host;
        _getActiveContext = getActiveContext;

        Title = "AI Copilot";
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
        var logo = _headerOrb;
        var titleSp = new StackPanel { Spacing = UiScale.Unit };
        var titleRow = new Grid { ColumnDefinitions = new("Auto,*"), ColumnSpacing = UiScale.Gap, VerticalAlignment = VerticalAlignment.Center };
        titleRow.Children.Add(new TextBlock { Text = "AI Copilot", Tag = "keep_locale", FontSize = UiScale.Label, FontWeight = FontWeight.SemiBold, VerticalAlignment = VerticalAlignment.Center });
        var modelBadge = UiFactory.Badge("模型待核对", out _modelBadgeTxt, "#94A3B8", "#2494A3B8");
        _modelBadgeTxt.Bind(TextBlock.ForegroundProperty, UiFactory.DynRes("TextPrimaryBrush"));
        _modelBadgeTxt.TextTrimming = TextTrimming.CharacterEllipsis;
        modelBadge.HorizontalAlignment = HorizontalAlignment.Left;
        Grid.SetColumn(modelBadge, 1);
        titleRow.Children.Add(modelBadge);
        var ctxBadge = UiFactory.Badge("上下文：同步中…", out _ctxBadgeTxt, "#A78BFA", "#24A78BFA");
        _ctxBadgeTxt.Bind(TextBlock.ForegroundProperty, UiFactory.DynRes("TextPrimaryBrush"));
        ctxBadge.HorizontalAlignment = HorizontalAlignment.Left;
        titleSp.Children.Add(titleRow);
        titleSp.Children.Add(ctxBadge);

        var hdrBtns = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Unit, VerticalAlignment = VerticalAlignment.Center };
        var bCfgLlm = new Button { Content = "切换模型", Classes = { "ghost" }, Padding = new Thickness(8, 3.5), FontSize = UiScale.Caption };
        bCfgLlm.Click += (_, _) => _host.NavigateToSettingsSection("llm");
        var bClear = new Button { Content = "清空对话", Classes = { "ghost" }, Padding = new Thickness(8, 3.5), FontSize = UiScale.Caption };
        bClear.Click += (_, _) =>
        {
            CancelActiveGeneration();
            _pin = null;
            _chatHistory.Clear();
            _feedSp.Children.Clear();
            AddMessageCard("Lumen Co-Pilot", "已清空对话。本机检查可在模型离线时使用。", isUser: false);
        };
        var bClose = new Button { Content = UiFactory.MakeIcon("IconClose", 12), Classes = { "icon-btn" }, Width = 28, Height = UiScale.DenseRow };
        bClose.Click += (_, _) => Hide();
        hdrBtns.Children.Add(bCfgLlm); hdrBtns.Children.Add(bClear); hdrBtns.Children.Add(bClose);

        Grid.SetColumn(logo, 0); Grid.SetColumn(titleSp, 1); Grid.SetColumn(hdrBtns, 2);
        hdr.Children.Add(logo); hdr.Children.Add(titleSp); hdr.Children.Add(hdrBtns);
        hdr.PointerPressed += (_, e) =>
        {
            if (e.Source is Button || e.Source is Visual child && child.FindAncestorOfType<Button>() != null) return;
            if (e.GetCurrentPoint(this).Properties.IsLeftButtonPressed) BeginMoveDrag(e);
        };

        var hdrWrap = new Border { Child = hdr };
        hdrWrap.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));

        // ─── 2. 快捷机构指令胶囊 ──────────────────────────────────────
        var quickWrap = new WrapPanel { Orientation = Orientation.Horizontal, Margin = new Thickness(16, 10, 16, 6) };
        AddResearchTools(quickWrap);
        foreach (var (lbl, q) in new[]
        {
            ("实盘持仓", "__LIVE__"),
            ("账户来源", "__SOURCES__"),
            ("持仓集中度", "__WEIGHTS__"),
            ("待审批提案", "__PROPOSALS__"),
            ("读取对账结果", "__RECONCILE__"),
        })
        {
            string capQ = q;
            var btn = new Button { Content = lbl, Classes = { "ghost" }, Padding = new Thickness(9, 4), FontSize = UiScale.Caption, Margin = new Thickness(0, 0, 6, 6) };
            btn.Click += async (_, _) => await HandlePromptAsync(capQ);
            quickWrap.Children.Add(btn);
        }

        // ─── 3. 对话滚动区（DawnUI `09/streaming-answer`：向上翻阅时自动暂停跟随并浮现「↓ 回到最新」胶囊） ─
        _feedScroll = new ScrollViewer { Padding = new Thickness(16, 4, 16, 12), Content = _feedSp };
        _btnJumpBottom = new Button
        {
            Content = "↓ 新内容 · 回到最新",
            Classes = { "primary" },
            CornerRadius = UiScale.Medium,
            Padding = UiScale.ButtonPadding,
            FontSize = UiScale.Caption,
            HorizontalAlignment = HorizontalAlignment.Center,
            VerticalAlignment = VerticalAlignment.Bottom,
            Margin = new Thickness(0, 0, 0, 10),
            IsVisible = false,
            ZIndex = 10,
        };
        _btnJumpBottom.Click += (_, _) =>
        {
            _userScrolledUp = false;
            _btnJumpBottom.IsVisible = false;
            _feedScroll.ScrollToEnd();
        };
        _feedScroll.ScrollChanged += (_, _) =>
        {
            double maxOff = Math.Max(0, _feedScroll.Extent.Height - _feedScroll.Viewport.Height);
            bool atBottom = maxOff - _feedScroll.Offset.Y < 32;
            _userScrolledUp = !atBottom;
            if (atBottom) _btnJumpBottom.IsVisible = false;
        };
        var feedHost = new Grid();
        feedHost.Children.Add(_feedScroll);
        feedHost.Children.Add(_btnJumpBottom);

        // ─── 4. 底部输入区（DawnUI `09/prompt-composer`：发送键在原位变形为「停止」键） ─
        _promptBox = UiFactory.MakeInput("向模型提问，回车发送");
        _promptBox.Classes.Add("login-field");
        _promptBox.CornerRadius = UiScale.Medium;
        _promptBox.MinHeight = UiScale.Tab;
        _promptBox.KeyDown += async (_, e) =>
        {
            if (e.Key == Key.Enter)
            {
                e.Handled = true;
                await SubmitFromBoxAsync();
            }
        };
        _btnSend = new Button { Content = "发送", Classes = { "primary" }, Padding = new Thickness(16, 6), MinHeight = UiScale.Tab };
        _btnSend.Click += async (_, _) =>
        {
            if (_busy) { CancelActiveGeneration(); return; }
            await SubmitFromBoxAsync();
        };
        var inputGrid = new Grid { ColumnDefinitions = new ColumnDefinitions("*,8,Auto"), Margin = new Thickness(16, 10, 16, 14) };
        Grid.SetColumn(_promptBox, 0); Grid.SetColumn(_btnSend, 2);
        inputGrid.Children.Add(_promptBox); inputGrid.Children.Add(_btnSend);

        var inputWrap = new Border { Child = inputGrid };
        inputWrap.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));

        var layout = new Grid { RowDefinitions = new RowDefinitions("Auto,Auto,*,Auto") };
        Grid.SetRow(hdrWrap, 0); Grid.SetRow(quickWrap, 1); Grid.SetRow(feedHost, 2); Grid.SetRow(inputWrap, 3);
        layout.Children.Add(hdrWrap); layout.Children.Add(quickWrap); layout.Children.Add(feedHost); layout.Children.Add(inputWrap);

        var shell = new Border
        {
            CornerRadius = UiScale.Medium,
            BorderThickness = new Thickness(0),
            ClipToBounds = true, Child = layout,
        };
        shell.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceBaseBrush"));
        Content = shell;

        Opened += (_, _) =>
        {
            NativeWindowChrome.ApplyWin11Chrome(this, NativeWindowChrome.IsCurrentThemeDark, WorkstationTheme.Backdrop);
            RefreshContext();
            LocaleService.ApplyToTree(this);
            _ = RefreshConfiguredModelBadgeAsync();
            MotionEngine.PlayCommandPaletteIn(shell);
            _promptBox.Focus();
        };
        Closing += (_, e) =>
        {
            if (_closingSession) return;
            e.Cancel = true;
            Hide();
        };
        KeyDown += (_, e) =>
        {
            if (e.Key == Key.Escape) { e.Handled = true; Hide(); }
        };

        Welcome();
    }

    private void Welcome() => AddMessageCard("本机工具", "研究工具先在本机展示摘要，确认后交给模型。账户工具仅在本机显示。输入框会直接发送问题。", false);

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
        NativeWindowChrome.ApplyWin11Chrome(this, NativeWindowChrome.IsCurrentThemeDark, WorkstationTheme.Backdrop);
        Activate();
        _ = RefreshConfiguredModelBadgeAsync();
        _promptBox.Focus();
    }

    private AccountScope? _context;
    public void RefreshContext()
    {
        var scope = _host.Accounts;
        if (_context != null && _context != scope)
        {
            CancelActiveGeneration();
            _pin = null;
            _chatHistory.Clear();
            _feedSp.Children.Clear();
            Welcome();
        }
        _context = scope;
        _ctxBadgeTxt.Text = $"{scope.StockName}   /   {scope.CryptoName}";
    }

    internal void PrepareQuestion(string text, Window owner)
    {
        ShowCentered(owner);
        if (string.IsNullOrWhiteSpace(_promptBox.Text)) _promptBox.Text = text;
        else _host.Notify("已有未发送的草稿，已保留原文");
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

    private void CancelActiveGeneration()
    {
        try { _activeGenCts?.Cancel(); } catch { }
    }

    private (Border Card, DispatcherTimer Timer, TextBlock StatusTxt, SkiaAgentTimelineControl Timeline) AppendThinkingCard(string stageText, ThinkingOrbState orbState = ThinkingOrbState.Thinking)
    {
        _headerOrb.State = orbState;
        var orb = new SkiaThinkingOrbControl { Width = 54, Height = 54, State = orbState, VerticalAlignment = VerticalAlignment.Center };
        var timeline = new SkiaAgentTimelineControl([
            "提交本次请求",
            "等待响应",
            "展示结果",
        ]);

        var sw = Stopwatch.StartNew();
        var stTxt = new TextBlock { Text = $"{stageText} (0.0s)", FontSize = UiScale.Body, FontWeight = FontWeight.SemiBold, VerticalAlignment = VerticalAlignment.Center, TextWrapping = TextWrapping.Wrap };
        var txtCol = new StackPanel { Spacing = UiScale.Unit, VerticalAlignment = VerticalAlignment.Center };
        txtCol.Children.Add(stTxt);
        txtCol.Children.Add(timeline);

        var row = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,12,*"), Margin = new Thickness(12, 10) };
        Grid.SetColumn(orb, 0); Grid.SetColumn(txtCol, 2);
        row.Children.Add(orb); row.Children.Add(txtCol);

        var card = new Border
        {
            CornerRadius = UiScale.Medium,
            BorderThickness = default,
            Child = row,
        };
        card.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceGroupBrush"));
        card.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));

        var timer = new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(150) };
        timer.Tick += (_, _) =>
        {
            double sec = sw.Elapsed.TotalSeconds;
            stTxt.Text = $"{stageText} ({sec:F1}s)";
            if (sec >= 0.6) timeline.AdvanceTo(1);
        };
        timer.Start();

        _feedSp.Children.Add(card);
        if (!_userScrolledUp) _feedScroll.ScrollToEnd();
        return (card, timer, stTxt, timeline);
    }

    private async Task<string> ReadLocalAsync(string command, AccountScope scope)
    {
        async Task<JsonElement> Read(string path)
        {
            var res = await _host.Api.GetAsync(path, suppressAuthEvent: true, timeoutSec: 10);
            return res.Ok && res.Data.GetBool("ok", true) ? res.Data : default;
        }
        if (command == "__LIVE__")
        {
            var status = await Read(scope.StatusUrl() + "&fresh=1");
            var radar = _host.ReadStock(status);
            if (radar.ValueKind != JsonValueKind.Object)
                return $"{scope.StockName} 暂无可核实的实盘快照，请在首页读取券商快照或检查授权。";
            var account = radar.GetObj("account");
            string Money(double? n) => n is double value ? $"${value:N2}" : "—";
            string stamp = DateTimeOffset.TryParse(radar.GetStr("generated_utc"), out var time)
                ? time.AtDisplayZone().ToString("MM-dd HH:mm") : "时间待核";
            var summary = new List<string> { $"{scope.StockName}  ·  实盘只读  ·  {stamp}",
                $"净值 {Money(account.GetDouble("liquidation_value_usd"))}    现金 {Money(account.GetDouble("cash_balance_usd"))}" };
            var rows = radar.GetArr("positions");
            if (rows.Count == 0) summary.Add(radar.TryProp("positions", out var p) && p.ValueKind == JsonValueKind.Array ? "当前无持仓" : "快照未提供持仓明细");
            foreach (var row in rows.OrderByDescending(x => Math.Abs(x.GetNum("market_value_usd"))).Take(10))
                summary.Add($"{row.GetStr("symbol", "ticker")}    市值 {Money(row.GetDouble("market_value_usd"))}    浮盈亏 {Money(row.GetDouble("open_pnl_usd", "unrealized_pnl"))}");
            if (rows.Count > 10) summary.Add($"共 {rows.Count} 项，按市值绝对值列出前十项。");
            return string.Join("\n", summary);
        }
        if (command == "__SOURCES__")
        {
            var results = await Task.WhenAll(Read(scope.StatusUrl()), Read(scope.CryptoUrl), Read("/api/settings"));
            string channel = results[2].GetObj("config").GetStr("venue");
            var reason = scope.StatusIssue(results[0]);
            string broker = _host.ReadStock(results[0]).ValueKind == JsonValueKind.Object ? "已有只读快照" : "未见只读快照";
            string wallet = scope.MatchesCrypto(results[1]) && results[1].GetObj("alpha_x").GetDouble("equity_usd").HasValue
                ? "已返回净值" : "暂无可核实的净值";
            return $"交易渠道    {(channel.Length > 0 ? MarketChannel.VenueName(channel) : "未核实")}\n" +
                $"{scope.StockName}    {(reason.Length == 0 ? "渠道匹配" : reason)}，{broker}\n{scope.CryptoName}    {wallet}\n" +
                "行情可以独立订阅。美股账户空白时，可回首页点击「读取券商快照」。";
        }
        if (command == "__RECONCILE__")
        {
            var report = await Read("/api/reconcile/status");
            var rows = report.GetArr("rows").ToArray();
            if (!MarketChannel.Confirmed(report, "ok") || rows.Length == 0) return "暂无对账记录。请前往风控核对。";
            int drift = rows.Count(r => r.GetStr("status") == "DRIFT");
            return $"最近对账共 {rows.Length} 项，差异 {drift} 项，待核实 {rows.Count(r => r.GetStr("status") is not ("MATCHED" or "DRIFT"))} 项。";
        }
        var data = await Read("/api/risk/portfolio-analytics");
        if (!MarketChannel.Confirmed(data, "ok") || data.GetStr("source") != "actual_ledger_only") return "暂时无法核实持仓来源。";
        var lines = new List<string>();
        foreach (var account in data.GetArr("accounts"))
        {
            var key = PrismQuantDesktop.Views.RiskVaultView.LedgerKey.From(account);
            if (!key.Matches(scope) || !(account.GetDouble("nav_usd") > 0)) continue;
            var weights = data.GetArr("euler_risk_contributions").Where(r =>
                PrismQuantDesktop.Views.RiskVaultView.LedgerKey.From(r) == key &&
                r.GetDouble("weight_pct").HasValue && r.GetStr("symbol").Length > 0)
                .OrderByDescending(r => Math.Abs(r.GetNum("weight_pct"))).Take(3)
                .Select(r => $"{r.GetStr("symbol")} {r.GetNum("weight_pct"):0.##}%").ToArray();
            if (weights.Length > 0) lines.Add($"{key.Label}    {string.Join("    ", weights)}");
        }
        return lines.Count > 0 ? "按各账户净值计算，列出绝对占比最大的前三项\n" + string.Join("\n", lines) : "没有可核实的持仓权重，请检查账户来源。";
    }

    private Task HandlePromptAsync(string prompt) => GenerateAsync(prompt, false);

    private async Task GenerateAsync(string prompt, bool research)
    {
        if (_busy || _host.PrivacyMasked || _closingSession) return;
        RefreshContext();
        var scope = _host.Accounts;
        long session = DesktopCacheService.SessionVersion;
        _busy = true;
        _activeGenCts?.Dispose();
        _activeGenCts = new CancellationTokenSource();
        var ct = _activeGenCts.Token;

        // DawnUI `09/prompt-composer`：发送键原位变形为红色「停止」键
        _btnSend.Content = LocaleService.T("停止", "Stop");
        UiFactory.SetExclusiveClass(_btnSend, "danger", "primary", true);
        bool Current() => !ct.IsCancellationRequested && !_host.PrivacyMasked && !_closingSession &&
            scope == _host.Accounts && session == DesktopCacheService.SessionVersion;

        try
        {
            if (prompt == "__PROPOSALS__")
            {
                AddMessageCard("你", LocaleService.Tr("拉取待审批 MCP Agent 提案队列"), isUser: true);
                var (tc, tt, _, tl) = AppendThinkingCard("正在拉取 MCP 审批提案队列…", ThinkingOrbState.Searching);
                try { await LoadProposalsAsync(); tl.MarkCompleted(true); }
                finally { tt.Stop(); _feedSp.Children.Remove(tc); }
                return;
            }
            if (!research && (prompt.Contains("我的持仓") || prompt.Contains("查询持仓") || prompt.Contains("读取持仓") ||
                prompt.Contains("实盘") && (prompt.Contains("持仓") || prompt.Contains("净值") || prompt.Contains("资产") || prompt.Contains("账户") || prompt.Contains("数据"))))
                prompt = "__LIVE__";
            if (prompt is "__LIVE__" or "__SOURCES__" or "__WEIGHTS__" or "__RECONCILE__")
            {
                var (card, timer, _, _) = AppendThinkingCard("读取节点记录…", ThinkingOrbState.Searching);
                try
                {
                    string report = await ReadLocalAsync(prompt, scope);
                    if (Current()) await StreamMessageCardAsync("本机检查", report, showQuickLinks: true, ct: ct);
                }
                finally { timer.Stop(); _feedSp.Children.Remove(card); _headerOrb.State = ThinkingOrbState.Idle; }
                return;
            }

            if (prompt.Trim('？', '?', ' ') is "你能做什么" or "你可以做什么" or "你能干什么")
            {
                Welcome();
                return;
            }
            if (!research) AddMessageCard("你", prompt, isUser: true);
            if (!research) _chatHistory.Add(new Dictionary<string, string> { ["role"] = "user", ["content"] = prompt });
            while (_chatHistory.Count > 12) _chatHistory.RemoveAt(0);

            var (thinkCard, thinkTimer, _, timeline) = AppendThinkingCard($"正在调用 {_modelBadgeTxt.Text} 进行实时推理…");

            try
            {
                var llmRes = await _host.Api.PostAsync("/api/copilot/chat", research ? (object)new { prompt } : new
                {
                    prompt,
                    messages = _chatHistory,
                    active_view = _getActiveContext(),
                    active_venue = _host.ActiveTradfiVenue,
                }, suppressAuthEvent: true, timeoutSec: 120);

                thinkTimer.Stop();
                if (!Current())
                {
                    timeline.MarkCompleted(false);
                    _headerOrb.State = ThinkingOrbState.Idle;
                    _feedSp.Children.Remove(thinkCard);
                    if (IsVisible && !_closingSession && !_host.PrivacyMasked) AddMessageCard("AI Copilot", "已停止本次请求。", false);
                    return;
                }

                if (llmRes.Ok && llmRes.Data.GetBool("ok"))
                {
                    timeline.AdvanceTo(2);
                    timeline.MarkCompleted(true);
                    _headerOrb.State = ThinkingOrbState.Success;
                    string reply = llmRes.Data.GetStr("reply");
                    string prov = llmRes.Data.GetStrOr("provider_label", llmRes.Data.GetStrOr("provider", "LLM"));
                    string mod = llmRes.Data.GetStr("model");
                    double ms = llmRes.Data.GetNum("latency_ms", llmRes.LatencyMs);
                    if (!string.IsNullOrWhiteSpace(mod))
                        _modelBadgeTxt.Text = $"{llmRes.Data.GetStrOr("provider", "llm")} · {mod}";

                    if (!research) _chatHistory.Add(new Dictionary<string, string> { ["role"] = "assistant", ["content"] = reply });
                    string senderTag = $"Lumen AI · {prov} ({mod}) · {ms / 1000.0:F1}s";
                    _feedSp.Children.Remove(thinkCard);
                    await StreamMessageCardAsync(senderTag, reply, preserveText: true, ct: ct);
                }
                else
                {
                    timeline.MarkCompleted(false);
                    _headerOrb.State = ThinkingOrbState.Error;
                    _feedSp.Children.Remove(thinkCard);
                    if (!research && _chatHistory.Count > 0) _chatHistory.RemoveAt(_chatHistory.Count - 1);
                    AddErrorCardWithConfigLink("未收到模型回复。请检查模型服务是否已启动、地址与模型名称是否正确。上方本机工具仍可使用。");
                }
            }
            catch (Exception)
            {
                _headerOrb.State = ThinkingOrbState.Error;
                thinkTimer.Stop();
                _feedSp.Children.Remove(thinkCard);
                if (Current()) AddErrorCardWithConfigLink("模型请求失败，请检查网关连接。");
            }
        }
        finally
        {
            _busy = false;
            UiFactory.SetExclusiveClass(_btnSend, "primary", "danger", true);
            _btnSend.Content = LocaleService.T("发送", "Send");
            _promptBox.Focus();
        }
    }

    private void AddErrorCardWithConfigLink(string errText)
    {
        var sp = new StackPanel { Spacing = UiScale.Gap };
        sp.Children.Add(new TextBlock
        {
            Text = $"Lumen AI · 连接提示 · {DateTime.Now:HH:mm:ss}",
            FontSize = UiScale.Micro,
            Classes = { "caption", "mono" },
            Foreground = new SolidColorBrush(Color.Parse("#F59E0B")),
        });
        sp.Children.Add(new TextBlock { Text = errText, FontSize = UiScale.Caption, TextWrapping = TextWrapping.Wrap, LineHeight = 18 });
        var btn = new Button { Content = "前往配置 LLM 大模型网关 →", Classes = { "primary" }, Padding = new Thickness(12, 5), FontSize = UiScale.Caption, HorizontalAlignment = HorizontalAlignment.Left };
        btn.Click += (_, _) => _host.NavigateToSettingsSection("llm");
        sp.Children.Add(btn);

        var card = new Border
        {
            CornerRadius = UiScale.Medium,
            BorderThickness = default,
            BorderBrush = new SolidColorBrush(Color.Parse("#66F59E0B")),
            Padding = new Thickness(13, 10),
            Child = sp,
        };
        card.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceGroupBrush"));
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

    private async Task StreamMessageCardAsync(string sender, string fullText, bool showQuickLinks = false, bool preserveText = false, CancellationToken ct = default)
    {
        var sp = new StackPanel { Spacing = UiScale.Unit };
        sp.Children.Add(new TextBlock
        {
            Text = $"{sender} · {DateTime.Now:HH:mm:ss}",
            FontSize = UiScale.Micro,
            Classes = { "caption", "mono" },
            Foreground = UiFactory.ResBrush("AccentBlueTextBrush", "#60A5FA"),
        });
        var bodyTb = new TextBlock { Tag = preserveText ? "keep_locale" : null, Text = "", FontSize = UiScale.Body, TextWrapping = TextWrapping.Wrap, LineHeight = 20 };
        sp.Children.Add(bodyTb);

        var card = new Border
        {
            CornerRadius = UiScale.Medium,
            BorderThickness = default,
            Padding = new Thickness(13, 10),
            Child = sp,
        };
        card.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceGroupBrush"));
        card.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));
        _feedSp.Children.Add(card);

        if (ct.IsCancellationRequested) return;
        bodyTb.Text = fullText;
        MotionEngine.PlayTabCrossFade(card, 0);
        await Task.CompletedTask;

        if (showQuickLinks)
        {
            var links = new WrapPanel { Orientation = Orientation.Horizontal, Margin = new Thickness(0, 4, 0, 0) };
            Button LinkBtn(string label, Action act)
            {
                var b = new Button { Content = label, Classes = { "ghost" }, Padding = new Thickness(9, 3.5), FontSize = UiScale.Caption, Margin = new Thickness(0, 0, 6, 2) };
                b.Click += (_, _) => act();
                return b;
            }
            links.Children.Add(LinkBtn("实盘持仓 →", () => { Hide(); _host.Navigate("live"); }));
            links.Children.Add(LinkBtn("风控与对账 →", () => { Hide(); _host.Navigate("risk"); }));
            links.Children.Add(LinkBtn("美股券商设置 →", () => { Hide(); _host.NavigateToSettingsSection("tradfi-broker"); }));
            sp.Children.Add(links);
        }
        _feedScroll.ScrollToEnd();
    }

    private void AddProposalApprovalCard(string id, string title, string summary)
    {
        var sp = new StackPanel { Spacing = UiScale.Unit };
        var hdr = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
        hdr.Children.Add(new TextBlock { Text = $"{title} ({id})", FontSize = UiScale.Body, FontWeight = FontWeight.SemiBold, TextWrapping = TextWrapping.Wrap });
        var bd = UiFactory.Badge("待审批", out _, "#F59E0B", "#24F59E0B");
        Grid.SetColumn(bd, 1); hdr.Children.Add(bd);
        sp.Children.Add(hdr);
        sp.Children.Add(new TextBlock { Text = summary, FontSize = UiScale.Caption, Classes = { "muted" }, TextWrapping = TextWrapping.Wrap });

        var btns = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Gap };
        var bApprove = new Button { Content = "批准放行", Classes = { "success" }, Padding = new Thickness(10, 4), FontSize = UiScale.Caption };
        var bReject = new Button { Content = "驳回", Classes = { "danger" }, Padding = new Thickness(10, 4), FontSize = UiScale.Caption };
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

        var card = new Border { CornerRadius = UiScale.Medium, BorderThickness = default, Padding = new Thickness(12, 9), Child = sp };
        card.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceGroupBrush"));
        card.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("AccentBlueBrush"));
        _feedSp.Children.Add(card);
        _feedScroll.ScrollToEnd();
    }

    private void AddMessageCard(string sender, string text, bool isUser)
    {
        var sp = new StackPanel { Spacing = UiScale.Unit };
        sp.Children.Add(new TextBlock
        {
            Text = $"{sender} · {DateTime.Now:HH:mm:ss}",
            FontSize = UiScale.Micro,
            Classes = { "caption", "mono" },
            Foreground = isUser ? UiFactory.ResBrush("AccentBlueTextBrush", "#60A5FA") : UiFactory.ResBrush("TextMutedBrush", "#94A3B8"),
        });
        sp.Children.Add(new TextBlock { Tag = isUser ? "keep_locale" : null, Text = text, FontSize = UiScale.Body, TextWrapping = TextWrapping.Wrap, LineHeight = 20 });

        var card = new Border
        {
            CornerRadius = UiScale.Medium,
            BorderThickness = default,
            Padding = new Thickness(13, 9),
            Child = sp,
        };
        card.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension(isUser ? "SurfaceSelectedBrush" : "SurfaceGroupBrush"));
        card.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));
        _feedSp.Children.Add(card);
        _feedScroll.ScrollToEnd();
    }
}
