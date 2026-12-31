using System.IO;
using System.Text.Json;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Input;
using Avalonia.Layout;
using Avalonia.Media;
using PrismQuantDesktop.Controls;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Views;

/// <summary>按发生时间核对运行事件、审计链与研究记录。</summary>
public sealed class JournalView : UserControl, IWorkstationView, IDisposable
{
    private readonly WorkstationHost _host;
    private readonly TextBox _filterBox;
    private readonly CheckBox _chkHeartbeat;
    private string _activeCat = "all"; // all | venue | trade | ai | alert
    private readonly WorkspaceTabs _categories;
    private readonly Button _export = new() { Content = "导出记录", Classes = { "ghost" } };

    // 4 联审计 KPI 卡
    private readonly TextBlock _kpiTotal = new() { Text = "--", FontSize = UiScale.Value, FontWeight = FontWeight.Bold, Classes = { "mono" } };
    private readonly TextBlock _kpiTotalSub = new() { Text = "等待事件流", FontSize = UiScale.Caption, Classes = { "muted" } };
    private readonly TextBlock _kpiWarn = new() { Text = "--", FontSize = UiScale.Value, FontWeight = FontWeight.Bold, Classes = { "mono" } };
    private readonly TextBlock _kpiWarnSub = new() { Text = "错误与预警", FontSize = UiScale.Caption, Classes = { "muted" } };
    private readonly TextBlock _kpiChain = new() { Text = "--", FontSize = UiScale.Heading, FontWeight = FontWeight.Bold, Classes = { "mono" } };
    private readonly TextBlock _kpiChainSub = new() { Text = "尚未收到校验结果", FontSize = UiScale.Caption, Classes = { "muted" } };
    private readonly TextBlock _kpiLedger = new() { Text = "--", FontSize = UiScale.Heading, FontWeight = FontWeight.Bold, Classes = { "mono" } };
    private readonly TextBlock _kpiLedgerSub = new() { Text = "通过假设 / 总假设 · 试验数", FontSize = UiScale.Caption, Classes = { "muted" } };

    // 左侧结构化事件表
    private readonly TextBlock _txtListMeta = new() { Text = "0 条", FontSize = UiScale.Caption, Classes = { "caption", "mono" } };
    private readonly SkiaMarketGrid _gridEvents = new() { EmptyText = "暂无匹配的系统运行事件" };

    // 右侧 Tab：事件详情检视器 / 防篡改证据矩阵
    private readonly Button _btnTabDetail;
    private readonly Button _btnTabRepro;
    private readonly ScrollViewer _panelDetail;
    private readonly ScrollViewer _panelRepro;
    private readonly TextBlock _detTitle = new() { Text = "暂无可查看的事件", FontSize = UiScale.Label, FontWeight = FontWeight.SemiBold, TextWrapping = TextWrapping.Wrap };
    private readonly TextBlock _detTime = new() { Text = "--", FontSize = UiScale.Caption, Classes = { "muted", "mono" } };
    private readonly StackPanel _detKvStack = new() { Spacing = UiScale.Unit };
    private static readonly JsonSerializerOptions DisplayFormat = new(JournalDisplay.Formatted)
    {
        Encoder = System.Text.Encodings.Web.JavaScriptEncoder.UnsafeRelaxedJsonEscaping,
    };
    private readonly TextBox _detJsonBox;
    private readonly Button _copyEvent = new() { Content = "复制记录", Classes = { "ghost" }, Padding = new Thickness(8, 2.5), FontSize = UiScale.Caption, IsVisible = false };
    private readonly StackPanel _payload = new() { Spacing = UiScale.Gap, IsVisible = false };
    private readonly StackPanel _reproStack = new() { Spacing = UiScale.Gap };

    private List<EventRow> _allRows = [];
    private List<EventRow> _filteredRows = [];
    private string _selectedRawJson = "";

    private sealed record EventRow(
        string Time, string Kind, string Level, string Category, string Summary,
        bool IsHeartbeat, string RawJson, Dictionary<string, string> KvPairs, DateTimeOffset? Instant);

    public JournalView(WorkstationHost host)
    {
        _host = host;

        // ─── 1. 顶部 4 联实时审计 KPI 卡 ───────────────────────────────
        var kpiGrid = new Border[] {
            UiFactory.KpiGlassCard("运行事件", _kpiTotal, _kpiTotalSub),
            UiFactory.KpiGlassCard("异常与告警", _kpiWarn, _kpiWarnSub),
            UiFactory.KpiGlassCard("审计链校验", _kpiChain, _kpiChainSub),
            UiFactory.KpiGlassCard("研究记录", _kpiLedger, _kpiLedgerSub) };

        // ─── 2. 分类胶囊与操作工具栏 ───────────────────────────────────
        _categories = new WorkspaceTabs([("all", "全部"), ("venue", "渠道与引擎"),
            ("trade", "交易与风控"), ("ai", "模型调度"), ("alert", "告警")], "all", category =>
        {
            _activeCat = category;
            _categories!.Select(category);
            ApplyFilter();
        });
        _filterBox = UiFactory.MakeSearch("搜索代码或事件", width: 180);
        _filterBox.TextChanged += (_, _) => ApplyFilter();

        _chkHeartbeat = new CheckBox { Content = "显示心跳", IsChecked = false, VerticalAlignment = VerticalAlignment.Center, FontSize = UiScale.Caption };
        _chkHeartbeat.IsCheckedChanged += (_, _) => ApplyFilter();

        _export.Click += (_, _) => ExportCurrentLogs();

        var bRef = new Button { Content = "刷新日志", Classes = { "primary" }, Padding = new Thickness(11, 4), FontSize = UiScale.Caption };
        bRef.Click += async (_, _) => await RefreshAsync(false);

        var rightBar = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Gap, VerticalAlignment = VerticalAlignment.Center };
        rightBar.Children.Add(_filterBox);
        rightBar.Children.Add(_chkHeartbeat);
        rightBar.Children.Add(_export);
        rightBar.Children.Add(bRef);

        var toolGrid = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
        Grid.SetColumn(_categories, 0); Grid.SetColumn(rightBar, 1);
        toolGrid.Children.Add(_categories); toolGrid.Children.Add(rightBar);
        var toolBar = UiFactory.CommandBar(toolGrid);

        // ─── 3. 左侧结构化事件流 ───────────────────────────────────────
        _gridEvents.SetColumns(
            new("时间", 153), new("级别", 68, kind: GridColKind.Badge, align: GridColAlign.Center),
            new("事件类型", 118),
            new("摘要", 0, 1, GridColKind.Text));
        _gridEvents.SelectionChanged += obj => { if (obj is EventRow r) ShowEventDetail(r); };
        _gridEvents.RowDoubleClicked += obj => { if (!_host.PrivacyMasked && obj is EventRow r) _host.ShowCode($"系统事件 · {r.Kind}", r.RawJson); };
        var leftPane = UiFactory.BentoPane("事件时间线", _txtListMeta, _gridEvents);

        // ─── 4. 右侧事件检视器 + 防篡改证据矩阵 ────────────────────────
        _btnTabDetail = new Button { Content = "事件详情", Classes = { "workspace-tab", "current" } };
        _btnTabRepro = new Button { Content = "复现记录", Classes = { "workspace-tab" } };
        _btnTabDetail.Click += (_, _) => SetRightTab(isRepro: false);
        _btnTabRepro.Click += (_, _) => SetRightTab(isRepro: true);

        var rTabs = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Unit, VerticalAlignment = VerticalAlignment.Center };
        rTabs.Children.Add(_btnTabDetail);
        rTabs.Children.Add(_btnTabRepro);

        var btnCopyJson = _copyEvent;
        btnCopyJson.Click += async (_, _) =>
        {
            if (_host.PrivacyMasked || string.IsNullOrWhiteSpace(_selectedRawJson)) return;
            var cb = TopLevel.GetTopLevel(this)?.Clipboard;
            if (cb != null) { await cb.SetTextAsync(_selectedRawJson); _host.Toast("已复制脱敏记录", "ok"); }
        };

        _detJsonBox = new TextBox
        {
            IsReadOnly = true,
            AcceptsReturn = true,
            TextWrapping = TextWrapping.Wrap,
            FontSize = UiScale.Caption,
            MinHeight = UiScale.Control * 3,
            Padding = new Thickness(10, 8),
            VerticalContentAlignment = VerticalAlignment.Top,
        };
        _detJsonBox.Bind(TextBox.FontFamilyProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("FontMono"));

        var detHeader = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
        var detHeadL = new StackPanel { Spacing = UiScale.Fine };
        detHeadL.Children.Add(_detTitle);
        detHeadL.Children.Add(_detTime);
        Grid.SetColumn(detHeadL, 0); Grid.SetColumn(btnCopyJson, 1);
        detHeader.Children.Add(detHeadL); detHeader.Children.Add(btnCopyJson);

        var detStack = new StackPanel { Spacing = UiScale.Gap, Margin = new Thickness(12, 10) };
        detStack.Children.Add(detHeader);
        detStack.Children.Add(_detKvStack);
        _payload.Children.Add(new TextBlock { Text = "结构化记录 · 敏感字段已遮蔽", FontSize = UiScale.Caption, Classes = { "caption" } });
        _payload.Children.Add(_detJsonBox);
        detStack.Children.Add(_payload);
        _panelDetail = new ScrollViewer { Content = detStack };

        _panelRepro = new ScrollViewer { IsVisible = false, Content = new Border { Padding = new Thickness(12, 10), Child = _reproStack } };

        var rightBody = new Grid();
        rightBody.Children.Add(_panelDetail);
        rightBody.Children.Add(_panelRepro);

        var rHdr = new Border { Padding = UiScale.SegmentPadding, Child = rTabs };
        var rightDock = new DockPanel();
        DockPanel.SetDock(rHdr, Dock.Top);
        rightDock.Children.Add(rHdr);
        rightDock.Children.Add(rightBody);
        var rightPane = new Border { Classes = { "bento-pane" }, Child = rightDock };

        var mainGrid = new Grid
        {
            ColumnDefinitions = { UiFactory.ColStar(60, 420), UiFactory.ColFixed(8), UiFactory.ColStar(40, 320) },
        };
        var spCol = UiFactory.BentoSplitCol(8);
        Grid.SetColumn(leftPane, 0); Grid.SetColumn(spCol, 1); Grid.SetColumn(rightPane, 2);
        mainGrid.Children.Add(leftPane); mainGrid.Children.Add(spCol); mainGrid.Children.Add(rightPane);

        var work = UiFactory.MonitorLayout(mainGrid, kpiGrid);
        Grid.SetRow(work, 1);
        Content = new Grid
        {
            RowDefinitions = new RowDefinitions("Auto,*"), RowSpacing = UiScale.Gap,
            Children = { toolBar, work },
        };
        _host.PrivacyMaskChanged += OnPrivacyChanged;
        if (_host.PrivacyMasked) OnPrivacyChanged(true);
    }

    internal void OpenReproduction() => SetRightTab(!_host.PrivacyMasked);

    private void SetRightTab(bool isRepro)
    {
        _btnTabDetail.Classes.Set("current", !isRepro);
        _btnTabRepro.Classes.Set("current", isRepro);
        _panelDetail.IsVisible = !isRepro;
        _panelRepro.IsVisible = isRepro;
        MotionEngine.PlayTabCrossFade(isRepro ? _panelRepro : _panelDetail);
    }

    private JsonElement _audit;
    private DateTime _lastAudit;
    private int _revision;

    public async Task RefreshAsync(bool silent = false)
    {
        long session = DesktopCacheService.SessionVersion;
        int revision = ++_revision;
        var ledger = _host.Api.GetSwrAsync("/api/evidence/ledger", TimeSpan.FromSeconds(30), !silent, suppressAuthEvent: true);
        var status = _host.Api.GetSwrAsync("/api/status", TimeSpan.FromSeconds(20), !silent, suppressAuthEvent: true);
        await Task.WhenAll(ledger, status);
        if (revision != _revision || session != DesktopCacheService.SessionVersion) return;
        ApplyLedgerPayload(ledger.Result.Ok ? ledger.Result.Data : default, _audit);
        ApplyStatusEvents(status.Result.Ok ? status.Result.Data : default);
        if (!silent || DateTime.UtcNow - _lastAudit >= TimeSpan.FromMinutes(3))
        {
            var res = await _host.Api.PostAsync("/api/security/audit-verify", new { check_network_clock = false }, suppressAuthEvent: true);
            if (revision != _revision || session != DesktopCacheService.SessionVersion) return;
            _lastAudit = DateTime.UtcNow;
            var verify = res.Ok && MarketChannel.Confirmed(res.Data, "ok") ? res.Data.GetObj("audit_chain").GetObj("verify") : default;
            _audit = verify.ValueKind == JsonValueKind.Object ? verify.Clone() : default;
            ApplyLedgerPayload(ledger.Result.Ok ? ledger.Result.Data : default, _audit);
        }
    }

    private void ApplyLedgerPayload(JsonElement ev, JsonElement auditDoc)
    {
        var head = ev.GetObj("headline");
        var passed = head.GetDouble("hypotheses_passed");
        var total = head.GetDouble("hypotheses_total");
        var trials = head.GetDouble("logged_trials") ?? ev.GetObj("trials").GetDouble("total_rows");
        _kpiLedger.Text = passed.HasValue && total.HasValue ? $"{passed:0}/{total:0}" : "--";
        _kpiLedgerSub.Text = trials.HasValue ? $"假设通过数 / 总数  ·  共 {trials:0} 次试验" : "假设通过数 / 总数";
        var verify = auditDoc.TryProp("audit_chain", out var chain)
            ? MarketChannel.Confirmed(auditDoc, "ok") ? chain.GetObj("verify") : default : auditDoc;
        double? count = verify.GetDouble("entries_checked");
        bool checkedResult = verify.TryProp("valid", out var valid) && valid.ValueKind is JsonValueKind.True or JsonValueKind.False;
        bool failed = checkedResult && !valid.GetBoolean();
        bool passedCheck = checkedResult && !failed && count is > 0 && count == Math.Truncate(count.Value);
        _kpiChain.Text = failed ? "校验异常" : passedCheck ? $"通过 · {count:0} 条" : checkedResult && count == 0 ? "暂无记录" : "未核验";
        _kpiChainSub.Text = failed ? "请在风控中心重新核验" : passedCheck ? "审计链完整性" : "暂无可验证的审计结果";
        _kpiChain.Foreground = UiFactory.ResBrush(failed ? "LossBrush" : passedCheck ? "GainBrush" : "TextSecondaryBrush", "#8798AC");

        RebuildReproCards(ev.GetArr("reproducibility_matrix").Select(JournalDisplay.Clean).ToList());
    }

    private void ApplyStatusEvents(JsonElement stDoc)
    {
        bool available = (!stDoc.TryProp("ok", out _) || MarketChannel.Confirmed(stDoc, "ok"))
            && stDoc.TryProp("events", out var events) && events.ValueKind == JsonValueKind.Array;
        _allRows = available ? stDoc.GetArr("events").Select(ParseEventRow).Reverse()
            .OrderByDescending(row => row.Instant).ToList() : [];
        int nonHb = _allRows.Count(r => !r.IsHeartbeat);
        int warnCnt = _allRows.Count(r => r.Level is "WARN" or "ERROR");
        _kpiTotal.Text = available ? $"{nonHb}" : "--";
        _kpiTotalSub.Text = available ? $"不含心跳  ·  共 {_allRows.Count} 条" : "尚未收到事件流";
        _kpiWarn.Text = available ? $"{warnCnt}" : "--";
        _kpiWarn.Foreground = UiFactory.ResBrush(warnCnt > 0 ? "LossBrush" : "TextPrimaryBrush", "#8798AC");
        ApplyFilter();
    }

    private static EventRow ParseEventRow(JsonElement source)
    {
        var item = JournalDisplay.Clean(source);
        string raw = JsonSerializer.Serialize(item, DisplayFormat);
        var fields = new Dictionary<string, string>();
        if (item.ValueKind == JsonValueKind.String)
        {
            string text = item.GetString() ?? "";
            return new("--", "LOG", "INFO", "venue", text, text.Contains("HEARTBEAT", StringComparison.OrdinalIgnoreCase),
                raw, fields, null);
        }

        string stamp = item.GetStr("time", "ts", "timestamp");
        DateTimeOffset? instant = DisplayClock.Parse(stamp);
        string time = instant?.AtDisplayZone().ToString("yyyy-MM-dd HH:mm:ss") ?? (stamp.Length > 0 ? stamp : "--");
        string kind = item.GetStrOr("event", item.GetStrOr("level", "INFO")).ToUpperInvariant();
        var data = item.GetObj("data");
        if (data.ValueKind == JsonValueKind.Object)
            foreach (var prop in data.EnumerateObject())
                fields[prop.Name] = prop.Value.ValueKind == JsonValueKind.Null ? "—" : prop.Value.ToString();

        string summary = FormatHumanSummary(kind, data, item);
        string level = item.GetStr("level", "severity").ToUpperInvariant() switch
        {
            "ERROR" or "CRITICAL" or "FATAL" => "ERROR",
            "WARN" or "WARNING" => "WARN",
            _ => ResolveLevel(kind, summary),
        };
        return new(time, kind, level, ResolveCategory(kind, level), summary, kind == "HEARTBEAT", raw, fields, instant);
    }

    private static string Mode(string mode) => mode switch
    {
        "paper" => "模拟", "live" => "实盘", "tradfi" => "美股", "crypto" => "加密", _ => "待核实",
    };

    private static string FormatHumanSummary(string kind, JsonElement data, JsonElement root)
    {
        if (kind == "VENUE_RELOAD")
            return $"{MarketChannel.VenueName(data.GetStrOr("from_venue", "—"))} → " +
                $"{MarketChannel.VenueName(data.GetStrOr("to_venue", "—"))}  ·  {Mode(data.GetStr("to_mode"))}";
        if (kind == "HEARTBEAT")
        {
            string stop = AccountScope.Stopped(data) switch { true => "已急停", false => "未急停", _ => "急停状态待核实" };
            return $"{Mode(data.GetStr("mode"))}  ·  {data.GetStrOr("session", "—")}  ·  {stop}";
        }
        string note = data.GetStr("message", "reason", "summary", "detail");
        if (note.Length == 0) note = root.GetStr("msg", "message");
        if (kind.Contains("KILL")) return note.Length > 0 ? note : "急停事件，状态待核实";
        string symbol = data.GetStr("symbol");
        if (symbol.Length > 0)
        {
            var parts = new List<string> { symbol };
            string side = data.GetStr("side").ToUpperInvariant();
            if (side.Length > 0) parts.Add(side switch { "BUY" => "买入", "SELL" => "卖出", _ => side });
            if (data.GetStr("qty", "quantity") is { Length: > 0 } qty) parts.Add($"数量 {qty}");
            if (data.GetStr("price", "fill_price") is { Length: > 0 } price) parts.Add($"价格 {price}");
            if (data.GetStr("status") is { Length: > 0 } state) parts.Add(state);
            if (note.Length > 0) parts.Add(note);
            if (parts.Count > 1) return string.Join("  ·  ", parts);
        }
        if (note.Length > 0) return note;
        if (data.ValueKind != JsonValueKind.Object) return kind;
        return string.Join("  ·  ", data.EnumerateObject().Take(4).Select(p => $"{p.Name}={p.Value}"));
    }

    private static string ResolveLevel(string kind, string summary)
    {
        if (kind.Contains("ERR") || kind.Contains("FAIL") || kind.Contains("KILL") || kind.Contains("CRASH")) return "ERROR";
        if (kind.Contains("WARN") || kind.Contains("BLOCK") || kind.Contains("REJECT") || kind.Contains("HALT") || summary.Contains("熔断")) return "WARN";
        return "INFO";
    }

    private static string ResolveCategory(string kind, string level)
    {
        if (level is "ERROR" or "WARN") return "alert";
        if (kind.Contains("AI") || kind.Contains("LLM") || kind.Contains("DISPATCH") || kind.Contains("SHADOW")) return "ai";
        if (kind.Contains("ORDER") || kind.Contains("FILL") || kind.Contains("RISK") || kind.Contains("ALPHA") || kind.Contains("POSITION")) return "trade";
        return "venue";
    }

    private static string EventTitle(string kind) => kind == "VENUE_RELOAD" ? "渠道切换" : kind;

    private void ApplyFilter()
    {
        bool showHb = _chkHeartbeat.IsChecked == true;
        string q = (_filterBox.Text ?? "").Trim();
        bool priority = _host.OwnerWindow is MainWindow { Options.AlertsFirst: true };
        IEnumerable<EventRow> source = _allRows;
        if (priority) source = source.OrderByDescending(r => r.Level is "ERROR" or "WARN");
        _filteredRows = _host.PrivacyMasked ? [] : source
            .Where(r => (showHb || !r.IsHeartbeat)
                && (_activeCat == "all" || r.Category == _activeCat)
                && (string.IsNullOrEmpty(q)
                    || r.Kind.Contains(q, StringComparison.OrdinalIgnoreCase)
                    || EventTitle(r.Kind).Contains(q, StringComparison.OrdinalIgnoreCase)
                    || r.Summary.Contains(q, StringComparison.OrdinalIgnoreCase)
                    || r.RawJson.Contains(q, StringComparison.OrdinalIgnoreCase)))
            .Take(240).ToList();
        _txtListMeta.Text = _host.PrivacyMasked ? "已隐匿" : $"{DisplayClock.Label}时间  ·  {_filteredRows.Count} 条" + (priority ? "  ·  告警优先" : "");
        _gridEvents.EmptyText = _host.PrivacyMasked ? "事件已隐匿" : "暂无匹配的事件";
        _export.IsEnabled = _filteredRows.Count != 0;
        _gridEvents.SetRows(_filteredRows, r => [r.Time, r.Level, EventTitle(r.Kind), r.Summary],
            r => (0, r.Level is "ERROR" or "WARN" ? -1 : 0));
        if (!_host.PrivacyMasked && _filteredRows.Count > 0)
        {
            var selected = _filteredRows.FirstOrDefault(r => r.RawJson == _selectedRawJson) ?? _filteredRows[0];
            _gridEvents.Highlight(selected);
            if (selected.RawJson != _selectedRawJson) ShowEventDetail(selected);
            return;
        }
        _copyEvent.IsVisible = _payload.IsVisible = false;
        _detTitle.Text = _host.PrivacyMasked ? "隐匿模式下隐藏事件详情" : "暂无可查看的事件";
        _detTime.Text = _host.PrivacyMasked ? "" : "有记录后可选择左侧事件查看相关字段";
        _detJsonBox.Text = _selectedRawJson = "";
        _detKvStack.Children.Clear();
    }

    private void ShowEventDetail(EventRow row)
    {
        if (_host.PrivacyMasked) return;
        _copyEvent.IsVisible = _payload.IsVisible = true;
        _selectedRawJson = row.RawJson;
        _detTitle.Text = $"{EventTitle(row.Kind)} · {row.Summary}";
        string time = row.Instant?.AtDisplayZone().ToString("yyyy-MM-dd HH:mm:ss zzz") ?? row.Time;
        _detTime.Text = $"{time}  ·  {row.Level}";
        _detJsonBox.Text = row.RawJson;

        _detKvStack.Children.Clear();
        if (row.KvPairs.Count == 0)
        {
            _detKvStack.Children.Add(new TextBlock { Text = "无附加结构化字段", FontSize = UiScale.Caption, Classes = { "muted" } });
            return;
        }
        foreach (var (k, v) in row.KvPairs)
        {
            var key = k switch { "from_venue" => "原渠道", "to_venue" => "当前渠道", "to_mode" => "当前市场", _ => k };
            var value = k switch { "from_venue" or "to_venue" => MarketChannel.VenueName(v), "to_mode" => Mode(v), _ => v };
            var g = new Grid { ColumnDefinitions = new ColumnDefinitions("120,*"), ColumnSpacing = UiScale.Gap };
            g.Children.Add(new TextBlock { Text = key, TextTrimming = TextTrimming.CharacterEllipsis, FontSize = UiScale.Caption, Classes = { "caption", "mono" }, VerticalAlignment = VerticalAlignment.Center });
            var valTb = new TextBlock { Text = value, FontSize = UiScale.Caption, Classes = { "mono" }, TextWrapping = TextWrapping.Wrap, VerticalAlignment = VerticalAlignment.Center };
            Grid.SetColumn(valTb, 1);
            g.Children.Add(valTb);
            var chip = new Border { Padding = UiScale.TabPadding, Child = g };
            chip.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceGroupBrush"));
            _detKvStack.Children.Add(chip);
        }
    }

    private void RebuildReproCards(List<JsonElement> matrix)
    {
        _reproStack.Children.Clear();
        if (matrix.Count == 0)
        {
            _reproStack.Children.Add(new TextBlock { Text = "暂无防篡改证据复现记录", FontSize = UiScale.Caption, Classes = { "muted" } });
            return;
        }
        foreach (var m in matrix)
        {
            string cat = m.GetStr("category");
            string scope = m.GetStr("scope");
            string repro = m.GetStrOr("reproducible_offline", "NO").ToUpperInvariant();
            string cmd = m.GetStr("command");
            string boundary = m.GetStr("boundary");
            bool isYes = repro == "YES" || repro == "TRUE";

            var hdr = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
            hdr.Children.Add(new TextBlock { Text = $"{cat} · {scope}", FontSize = UiScale.Body, FontWeight = FontWeight.SemiBold, TextWrapping = TextWrapping.Wrap, VerticalAlignment = VerticalAlignment.Center });
            var bd = UiFactory.Badge(isYes ? "离线可复现" : "私有仓数据", out _, isYes ? "#22C55E" : "#94A3B8", isYes ? "#2022C55E" : "#2094A3B8");
            Grid.SetColumn(bd, 1);
            hdr.Children.Add(bd);

            var cmdRow = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), ColumnSpacing = UiScale.Unit };
            var cmdTxt = new TextBlock { Text = cmd, FontSize = UiScale.Caption, Classes = { "mono" }, TextWrapping = TextWrapping.Wrap, VerticalAlignment = VerticalAlignment.Center };
            string capCmd = cmd;
            var btnCopy = new Button { Content = "复制命令", Classes = { "ghost" }, Padding = new Thickness(8, 2.5), FontSize = UiScale.Micro, VerticalAlignment = VerticalAlignment.Center };
            btnCopy.Click += async (_, _) =>
            {
                if (_host.PrivacyMasked) return;
                var cb = TopLevel.GetTopLevel(this)?.Clipboard;
                if (cb != null) { await cb.SetTextAsync(capCmd); _host.Toast("已复制离线复现命令", "ok"); }
            };
            Grid.SetColumn(cmdTxt, 0); Grid.SetColumn(btnCopy, 1);
            cmdRow.Children.Add(cmdTxt); cmdRow.Children.Add(btnCopy);
            var cmdWrap = new Border { CornerRadius = UiScale.Medium, Padding = new Thickness(8, 5), Child = cmdRow };
            cmdWrap.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceElevatedBrush"));

            var sp = new StackPanel { Spacing = UiScale.Unit };
            sp.Children.Add(hdr);
            sp.Children.Add(new TextBlock { Text = boundary, FontSize = UiScale.Caption, Classes = { "muted" }, TextWrapping = TextWrapping.Wrap });
            if (!string.IsNullOrWhiteSpace(cmd)) sp.Children.Add(cmdWrap);

            var card = new Border { CornerRadius = UiScale.Medium, BorderThickness = new Thickness(1), Padding = new Thickness(11, 9), Child = sp };
            card.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceGroupBrush"));
            card.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));
            _reproStack.Children.Add(card);
        }
    }

    private void ExportCurrentLogs()
    {
        if (_host.PrivacyMasked || _filteredRows.Count == 0)
        {
            _host.Toast(_host.PrivacyMasked ? "隐匿模式下不能导出事件" : "当前没有可导出的事件");
            return;
        }
        try
        {
            string stamp = DisplayClock.Now.ToString("yyyyMMdd_HHmmss_fff");
            string outPath = Path.Combine(DesktopPaths.ExportsDir, $"prismquant_compliance_audit_{stamp}.json");
            var eventsPayload = _filteredRows.Select(r => new
            {
                Time = r.Instant?.ToUniversalTime().ToString("O") ?? r.Time, r.Level, r.Kind, r.Summary, r.KvPairs,
            }).ToList();
            string eventsJson = JsonSerializer.Serialize(eventsPayload, new JsonSerializerOptions { WriteIndented = false });
            string sha256 = Convert.ToHexString(System.Security.Cryptography.SHA256.HashData(System.Text.Encoding.UTF8.GetBytes(eventsJson))).ToLowerInvariant();
            var envelope = new
            {
                schema = "prismquant.compliance_audit.v1",
                exported_utc = DateTime.UtcNow.ToString("O"),
                endpoint = new Uri(BackendEndpointService.CurrentBaseUrl).Authority,
                chain_status = _kpiChain.Text,
                event_count = eventsPayload.Count,
                payload_sha256 = sha256,
                events = eventsPayload,
            };
            DesktopPaths.WriteTextAtomic(outPath, JsonSerializer.Serialize(envelope, JournalDisplay.Formatted));
            _host.Toast($"已导出 {_filteredRows.Count} 条事件及其校验值 · {Path.GetFileName(outPath)}", "ok");
        }
        catch (Exception)
        {
            _host.Notify("导出失败，请检查目录权限和可用空间", true);
        }
    }

    private void OnPrivacyChanged(bool masked)
    {
        _reproStack.IsVisible = !masked;
        _btnTabRepro.IsEnabled = _filterBox.IsEnabled = !masked;
        if (masked)
        {
            _filterBox.Text = "";
            SetRightTab(false);
        }
        ApplyFilter();
    }

    public void Dispose()
    {
        _revision++;
        _host.PrivacyMaskChanged -= OnPrivacyChanged;
    }
}
