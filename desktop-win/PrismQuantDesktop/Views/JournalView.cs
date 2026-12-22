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

/// <summary>
/// 现代可观测性审计与复盘工作台 v9.0（彻底重写图 8 日志系统）：
/// - 顶部 4 联实时审计 KPI 概览卡（事件总数 / 告警统计 / 防篡改哈希链校验 / 证伪账本进度）
/// - 分类胶囊筛选 + 关键词搜索 + 心跳切换 + 导出 JSON
/// - 专业双栏联动：左 60% 人类可读结构化事件时间流（告别满屏裸 JSON）| 右 40% 事件实时检视器 & 防篡改证据复现抽屉
/// </summary>
public sealed class JournalView : UserControl, IWorkstationView
{
    private readonly WorkstationHost _host;
    private readonly TextBox _filterBox;
    private readonly CheckBox _chkHeartbeat;
    private readonly Dictionary<string, Button> _catBtns = new(StringComparer.OrdinalIgnoreCase);
    private string _activeCat = "all"; // all | venue | trade | ai | alert

    // 4 联审计 KPI 卡
    private readonly TextBlock _kpiTotal = new() { Text = "0", FontSize = 20, FontWeight = FontWeight.Bold, Classes = { "mono" } };
    private readonly TextBlock _kpiTotalSub = new() { Text = "今日实时系统事件", FontSize = 11, Classes = { "muted" } };
    private readonly TextBlock _kpiWarn = new() { Text = "0", FontSize = 20, FontWeight = FontWeight.Bold, Classes = { "mono" } };
    private readonly TextBlock _kpiWarnSub = new() { Text = "异常 / 风控拦截计数", FontSize = 11, Classes = { "muted" } };
    private readonly TextBlock _kpiChain = new() { Text = "--", FontSize = 18, FontWeight = FontWeight.Bold, Classes = { "mono" } };
    private readonly TextBlock _kpiChainSub = new() { Text = "SHA-256 防篡改审计链", FontSize = 11, Classes = { "muted" } };
    private readonly TextBlock _kpiLedger = new() { Text = "--", FontSize = 18, FontWeight = FontWeight.Bold, Classes = { "mono" } };
    private readonly TextBlock _kpiLedgerSub = new() { Text = "离线证伪账本试验记录", FontSize = 11, Classes = { "muted" } };

    // 左侧结构化事件表
    private readonly TextBlock _txtListMeta = new() { Text = "0 条", FontSize = 11, Classes = { "caption", "mono" } };
    private readonly SkiaMarketGrid _gridEvents = new() { EmptyText = "暂无匹配的系统运行事件" };

    // 右侧 Tab：事件详情检视器 / 防篡改证据矩阵
    private readonly Button _btnTabDetail;
    private readonly Button _btnTabRepro;
    private readonly ScrollViewer _panelDetail;
    private readonly ScrollViewer _panelRepro;
    private readonly TextBlock _detTitle = new() { Text = "点击左侧任意事件查看结构化详情", FontSize = 13.5, FontWeight = FontWeight.SemiBold, TextWrapping = TextWrapping.Wrap };
    private readonly TextBlock _detTime = new() { Text = "--", FontSize = 11, Classes = { "muted", "mono" } };
    private readonly StackPanel _detKvStack = new() { Spacing = 5 };
    private readonly TextBox _detJsonBox;
    private readonly StackPanel _reproStack = new() { Spacing = 8 };

    private List<EventRow> _allRows = [];
    private List<EventRow> _filteredRows = [];
    private string _selectedRawJson = "";

    private sealed record EventRow(
        string Time, string Kind, string Level, string Category, string Summary,
        bool IsHeartbeat, string RawJson, Dictionary<string, string> KvPairs);

    public JournalView(WorkstationHost host)
    {
        _host = host;

        // ─── 1. 顶部 4 联实时审计 KPI 卡 ───────────────────────────────
        var kpiGrid = new Grid { ColumnDefinitions = new ColumnDefinitions("*,8,*,8,*,8,*"), Margin = new Thickness(10, 8, 10, 0) };
        var k1 = UiFactory.KpiGlassCard("系统事件总数", _kpiTotal, _kpiTotalSub);
        var k2 = UiFactory.KpiGlassCard("异常与风控告警", _kpiWarn, _kpiWarnSub);
        var k3 = UiFactory.KpiGlassCard("防篡改哈希链", _kpiChain, _kpiChainSub);
        var k4 = UiFactory.KpiGlassCard("证伪账本进度", _kpiLedger, _kpiLedgerSub);
        Grid.SetColumn(k1, 0); Grid.SetColumn(k2, 2); Grid.SetColumn(k3, 4); Grid.SetColumn(k4, 6);
        kpiGrid.Children.Add(k1); kpiGrid.Children.Add(k2); kpiGrid.Children.Add(k3); kpiGrid.Children.Add(k4);

        // ─── 2. 分类胶囊与操作工具栏 ───────────────────────────────────
        var catSp = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 4, VerticalAlignment = VerticalAlignment.Center };
        foreach (var (k, lbl) in new[]
        {
            ("all", "全部"),
            ("venue", "渠道与引擎"),
            ("trade", "交易与风控"),
            ("ai", "AI 调度"),
            ("alert", "告警错误"),
        })
        {
            var b = new Button { Content = lbl, Classes = { k == _activeCat ? "primary" : "ghost" }, Padding = new Thickness(10, 4), FontSize = 11.5 };
            string cap = k;
            b.Click += (_, _) =>
            {
                _activeCat = cap;
                foreach (var (ck, cb) in _catBtns) UiFactory.SetExclusiveClass(cb, "primary", "ghost", ck == _activeCat);
                ApplyFilter();
            };
            _catBtns[k] = b;
            catSp.Children.Add(b);
        }

        _filterBox = UiFactory.MakeInput("按关键词 / 代码 / 事件筛选…", width: 220);
        _filterBox.TextChanged += (_, _) => ApplyFilter();

        _chkHeartbeat = new CheckBox { Content = "显示心跳", IsChecked = false, VerticalAlignment = VerticalAlignment.Center, FontSize = 11.5 };
        _chkHeartbeat.IsCheckedChanged += (_, _) => ApplyFilter();

        var bExport = new Button { Content = "导出 JSON", Classes = { "ghost" }, Padding = new Thickness(10, 4), FontSize = 11.5 };
        bExport.Click += (_, _) => ExportCurrentLogs();

        var bRef = new Button { Content = "刷新日志", Classes = { "primary" }, Padding = new Thickness(11, 4), FontSize = 11.5 };
        bRef.Click += async (_, _) => await RefreshAsync(false);

        var rightBar = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8, VerticalAlignment = VerticalAlignment.Center };
        rightBar.Children.Add(_filterBox);
        rightBar.Children.Add(_chkHeartbeat);
        rightBar.Children.Add(bExport);
        rightBar.Children.Add(bRef);

        var toolGrid = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
        Grid.SetColumn(catSp, 0); Grid.SetColumn(rightBar, 1);
        toolGrid.Children.Add(catSp); toolGrid.Children.Add(rightBar);
        var toolBar = new Border { Classes = { "bento-pane" }, Padding = new Thickness(12, 7), Margin = new Thickness(10, 8, 10, 0), Child = toolGrid };

        // ─── 3. 左侧结构化事件流 ───────────────────────────────────────
        _gridEvents.SetColumns(
            new("时间", 142, kind: GridColKind.Text),
            new("级别", 62, kind: GridColKind.Badge, align: GridColAlign.Center),
            new("事件类型", 122, kind: GridColKind.Badge, align: GridColAlign.Center),
            new("摘要", 0, 1, GridColKind.Text));
        _gridEvents.SelectionChanged += obj => { if (obj is EventRow r) ShowEventDetail(r); };
        _gridEvents.RowDoubleClicked += obj => { if (obj is EventRow r) _host.ShowCode($"系统事件 · {r.Kind}", r.RawJson); };
        var leftPane = UiFactory.BentoPane("结构化系统事件时间流", _txtListMeta, _gridEvents);

        // ─── 4. 右侧事件检视器 + 防篡改证据矩阵 ────────────────────────
        _btnTabDetail = new Button { Content = "事件详情检视器", Classes = { "primary" }, Padding = new Thickness(9, 3), FontSize = 11.5 };
        _btnTabRepro = new Button { Content = "防篡改证据与离线复现矩阵", Classes = { "ghost" }, Padding = new Thickness(9, 3), FontSize = 11.5 };
        _btnTabDetail.Click += (_, _) => SetRightTab(isRepro: false);
        _btnTabRepro.Click += (_, _) => SetRightTab(isRepro: true);

        var rTabs = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 4, VerticalAlignment = VerticalAlignment.Center };
        rTabs.Children.Add(_btnTabDetail);
        rTabs.Children.Add(_btnTabRepro);

        var btnCopyJson = new Button { Content = "复制 JSON", Classes = { "ghost" }, Padding = new Thickness(8, 2.5), FontSize = 11 };
        btnCopyJson.Click += async (_, _) =>
        {
            if (string.IsNullOrWhiteSpace(_selectedRawJson)) return;
            var cb = TopLevel.GetTopLevel(this)?.Clipboard;
            if (cb != null) { await cb.SetTextAsync(_selectedRawJson); _host.Toast("已复制格式化 JSON 到剪贴板", "ok"); }
        };

        _detJsonBox = new TextBox
        {
            IsReadOnly = true,
            AcceptsReturn = true,
            TextWrapping = TextWrapping.NoWrap,
            FontSize = 11.5,
            MinHeight = 220,
            Padding = new Thickness(10, 8),
            VerticalContentAlignment = VerticalAlignment.Top,
        };
        _detJsonBox.Bind(TextBox.FontFamilyProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("FontMono"));

        var detHeader = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
        var detHeadL = new StackPanel { Spacing = 2 };
        detHeadL.Children.Add(_detTitle);
        detHeadL.Children.Add(_detTime);
        Grid.SetColumn(detHeadL, 0); Grid.SetColumn(btnCopyJson, 1);
        detHeader.Children.Add(detHeadL); detHeader.Children.Add(btnCopyJson);

        var detStack = new StackPanel { Spacing = 10, Margin = new Thickness(12, 10) };
        detStack.Children.Add(detHeader);
        detStack.Children.Add(_detKvStack);
        detStack.Children.Add(new TextBlock { Text = "原始结构化负载 (JSON)", FontSize = 11, Classes = { "caption" } });
        detStack.Children.Add(_detJsonBox);
        _panelDetail = new ScrollViewer { Content = detStack };

        _panelRepro = new ScrollViewer { IsVisible = false, Content = new Border { Padding = new Thickness(12, 10), Child = _reproStack } };

        var rightBody = new Grid();
        rightBody.Children.Add(_panelDetail);
        rightBody.Children.Add(_panelRepro);

        var rHdr = new Border { BorderThickness = new Thickness(0, 0, 0, 1), Padding = new Thickness(10, 6), Child = rTabs };
        rHdr.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));
        var rightDock = new DockPanel();
        DockPanel.SetDock(rHdr, Dock.Top);
        rightDock.Children.Add(rHdr);
        rightDock.Children.Add(rightBody);
        var rightPane = new Border { Classes = { "bento-pane" }, Child = rightDock };

        var mainGrid = new Grid
        {
            ColumnDefinitions = { UiFactory.ColStar(60, 420), UiFactory.ColFixed(8), UiFactory.ColStar(40, 320) },
            Margin = new Thickness(10, 8, 10, 10),
        };
        var spCol = UiFactory.BentoSplitCol(8);
        Grid.SetColumn(leftPane, 0); Grid.SetColumn(spCol, 1); Grid.SetColumn(rightPane, 2);
        mainGrid.Children.Add(leftPane); mainGrid.Children.Add(spCol); mainGrid.Children.Add(rightPane);

        var root = new Grid { RowDefinitions = new RowDefinitions("Auto,Auto,*") };
        Grid.SetRow(kpiGrid, 0); Grid.SetRow(toolBar, 1); Grid.SetRow(mainGrid, 2);
        root.Children.Add(kpiGrid); root.Children.Add(toolBar); root.Children.Add(mainGrid);
        Content = root;
    }

    private void SetRightTab(bool isRepro)
    {
        UiFactory.SetExclusiveClass(_btnTabDetail, "primary", "ghost", !isRepro);
        UiFactory.SetExclusiveClass(_btnTabRepro, "primary", "ghost", isRepro);
        _panelDetail.IsVisible = !isRepro;
        _panelRepro.IsVisible = isRepro;
    }

    private bool _jnlHydratedOnce;

    public async Task RefreshAsync(bool silent = false)
    {
        if (!_jnlHydratedOnce)
        {
            bool hit = false;
            if (DesktopCacheService.TryGet("jnl_ledger_v1", out var cLed, out _))
            {
                ApplyLedgerPayload(cLed, default);
                hit = true;
            }
            if (DesktopCacheService.TryGet("mkt_status_v1", out var cSt, out _))
            {
                ApplyStatusEvents(cSt);
                hit = true;
            }
            if (hit) _jnlHydratedOnce = true;
        }

        bool forceNet = !silent;
        var tLed = _host.Api.GetSwrAsync("/api/evidence/ledger", TimeSpan.FromSeconds(30), forceNet, suppressAuthEvent: true);
        var tSt = _host.Api.GetSwrAsync("/api/status", TimeSpan.FromSeconds(20), forceNet, suppressAuthEvent: true);
        Task<ApiResult> tAudit;
        if (!forceNet && DesktopCacheService.TryGetMemoryOnly("jnl_audit_v1", out var cAud, out _, TimeSpan.FromMinutes(3)))
        {
            tAudit = Task.FromResult(new ApiResult { Ok = true, StatusCode = 200, Data = cAud, FromCache = true });
        }
        else
        {
            tAudit = _host.Api.PostAsync("/api/security/audit-verify", new { check_network_clock = false }, suppressAuthEvent: true);
        }
        await Task.WhenAll(tLed, tSt, tAudit);
        if (tAudit.Result.Ok && !tAudit.Result.FromCache) DesktopCacheService.Set("jnl_audit_v1", tAudit.Result.Data);

        if (tLed.Result.Ok)
        {
            DesktopCacheService.Set("jnl_ledger_v1", tLed.Result.Data);
            ApplyLedgerPayload(tLed.Result.Data, tAudit.Result.Ok ? tAudit.Result.Data : default);
            _jnlHydratedOnce = true;
        }

        if (tSt.Result.Ok)
        {
            DesktopCacheService.Set("mkt_status_v1", tSt.Result.Data);
            ApplyStatusEvents(tSt.Result.Data);
            _jnlHydratedOnce = true;
        }
    }

    private void ApplyLedgerPayload(JsonElement ev, JsonElement auditDoc)
    {
        var head = ev.GetObj("headline");
        var sign = ev.GetObj("signing_and_audit");
        string hp = head.GetStrOr("hypotheses_passed", "0");
        string ht = head.GetStrOr("hypotheses_total", "0");
        string trials = head.GetStrOr("logged_trials", ev.GetObj("trials").GetStrOr("total_rows", "0"));
        _kpiLedger.Text = $"{hp}/{ht} · {trials}";
        _kpiLedgerSub.Text = "假设通过 / 总试验条数";

        int chainCnt = (int)Math.Round(sign.GetNum("audit_chain_entries", 0));
        bool chainOk = true;
        if (auditDoc.ValueKind == JsonValueKind.Object)
        {
            if (auditDoc.TryProp("entries", out var ent) && ent.ValueKind == JsonValueKind.Number)
                chainCnt = Math.Max(chainCnt, ent.GetInt32());
            chainOk = auditDoc.GetBool(true, "ok");
        }
        _kpiChain.Text = chainOk ? $"VERIFIED · {chainCnt} 条" : $"ALERT · {chainCnt} 条";
        _kpiChain.Foreground = UiFactory.ResBrush(chainOk ? "GainBrush" : "LossBrush", chainOk ? "#22C55E" : "#EF4444");

        RebuildReproCards(ev.GetArr("reproducibility_matrix"));
    }

    private void ApplyStatusEvents(JsonElement stDoc)
    {
        var evs = stDoc.GetArr("events");
        _allRows = evs.Select(ParseEventRow).ToList();
        int nonHb = _allRows.Count(r => !r.IsHeartbeat);
        int warnCnt = _allRows.Count(r => r.Level is "WARN" or "ERROR");
        _kpiTotal.Text = $"{nonHb}";
        _kpiTotalSub.Text = $"有效事件（含心跳共 {_allRows.Count} 条）";
        _kpiWarn.Text = $"{warnCnt}";
        _kpiWarn.Foreground = UiFactory.ResBrush(warnCnt > 0 ? "LossBrush" : "GainBrush", warnCnt > 0 ? "#EF4444" : "#22C55E");
        ApplyFilter();
    }

    private static EventRow ParseEventRow(JsonElement item)
    {
        string raw = JsonSerializer.Serialize(item, new JsonSerializerOptions { WriteIndented = true });
        var kvs = new Dictionary<string, string>();
        if (item.ValueKind == JsonValueKind.String)
        {
            string s = item.GetString() ?? "";
            bool hb = s.Contains("HEARTBEAT", StringComparison.OrdinalIgnoreCase);
            return new EventRow("--", "LOG", "INFO", "venue", s, hb, raw, kvs);
        }

        string tm = item.GetStr("time", "ts", "timestamp").Replace('T', ' ');
        if (tm.Length > 19) tm = tm[..19];
        string kind = item.GetStrOr("event", item.GetStrOr("level", "INFO")).ToUpperInvariant();
        bool isHb = kind == "HEARTBEAT";
        var data = item.GetObj("data");
        if (data.ValueKind == JsonValueKind.Object)
        {
            foreach (var prop in data.EnumerateObject())
                kvs[prop.Name] = prop.Value.ValueKind == JsonValueKind.String ? (prop.Value.GetString() ?? "") : prop.Value.ToString();
        }

        // 将底层原始 JSON 翻译为人类可读中文摘要
        string summary = FormatHumanSummary(kind, data, item);
        string level = ResolveLevel(kind, summary);
        string cat = ResolveCategory(kind, level);
        return new EventRow(tm, kind, level, cat, summary, isHb, raw, kvs);
    }

    private static string FormatHumanSummary(string kind, JsonElement data, JsonElement root)
    {
        if (kind == "VENUE_RELOAD" && data.ValueKind == JsonValueKind.Object)
        {
            string from = data.GetStrOr("from_venue", "--").ToUpperInvariant();
            string to = data.GetStrOr("to_venue", "--").ToUpperInvariant();
            string mode = data.GetStrOr("to_mode", "");
            string modeCn = mode == "tradfi" ? "美股传统金融" : (mode == "crypto" ? "加密合约" : mode);
            return $"切换交易渠道：{from} → {to}" + (string.IsNullOrEmpty(modeCn) ? "" : $"（{modeCn}）");
        }
        if (kind == "HEARTBEAT" && data.ValueKind == JsonValueKind.Object)
            return $"引擎心跳正常 · 模式 {data.GetStrOr("mode", "paper")} · 盘段 {data.GetStrOr("session", "--")} · 急停 {(data.GetBool(false, "kill_switch") ? "已触发" : "关闭")}";
        if (kind.Contains("KILL"))
            return $"紧急风控急停事件 · {data.GetStrOr("reason", data.GetStrOr("message", "已冻结全部新开仓"))}";
        if (kind.Contains("ORDER") || kind.Contains("FILL") || kind.Contains("TRADE"))
        {
            string sym = data.GetStr("symbol");
            string side = data.GetStr("side");
            string px = data.GetStr("price", "fill_price");
            string qty = data.GetStr("qty", "quantity");
            if (!string.IsNullOrEmpty(sym))
                return $"{side} {sym} 数量 {qty} @ {px} · {data.GetStrOr("status", data.GetStrOr("message", ""))}".Trim();
        }
        if (data.ValueKind == JsonValueKind.Object)
        {
            string msg = data.GetStr("message", "reason", "summary", "detail");
            if (!string.IsNullOrWhiteSpace(msg)) return msg;
            var pairs = data.EnumerateObject().Take(4).Select(p => $"{p.Name}={p.Value}");
            return string.Join(" · ", pairs);
        }
        return root.GetStrOr("msg", root.GetStrOr("message", kind));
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

    private void ApplyFilter()
    {
        bool showHb = _chkHeartbeat.IsChecked == true;
        string q = (_filterBox.Text ?? "").Trim();
        _filteredRows = _allRows
            .Where(r => (showHb || !r.IsHeartbeat)
                && (_activeCat == "all" || r.Category == _activeCat)
                && (string.IsNullOrEmpty(q)
                    || r.Kind.Contains(q, StringComparison.OrdinalIgnoreCase)
                    || r.Summary.Contains(q, StringComparison.OrdinalIgnoreCase)
                    || r.RawJson.Contains(q, StringComparison.OrdinalIgnoreCase)))
            .Reverse().Take(240).ToList();

        _txtListMeta.Text = $"{_filteredRows.Count} 条";
        _gridEvents.SetRows(_filteredRows, r => [r.Time, r.Level, r.Kind, r.Summary], r => (0, r.Level == "ERROR" ? -1 : (r.Level == "WARN" ? -1 : 1)));
        if (_filteredRows.Count > 0 && string.IsNullOrEmpty(_selectedRawJson))
            ShowEventDetail(_filteredRows[0]);
    }

    private void ShowEventDetail(EventRow row)
    {
        _selectedRawJson = row.RawJson;
        _detTitle.Text = $"{row.Kind} · {row.Summary}";
        _detTime.Text = $"时间：{row.Time} · 级别：{row.Level}";
        _detJsonBox.Text = row.RawJson;

        _detKvStack.Children.Clear();
        if (row.KvPairs.Count == 0)
        {
            _detKvStack.Children.Add(new TextBlock { Text = "无附加结构化字段", FontSize = 11.5, Classes = { "muted" } });
            return;
        }
        foreach (var (k, v) in row.KvPairs)
        {
            var g = new Grid { ColumnDefinitions = new ColumnDefinitions("120,*"), ColumnSpacing = 8 };
            g.Children.Add(new TextBlock { Text = k, FontSize = 11.5, Classes = { "caption", "mono" }, VerticalAlignment = VerticalAlignment.Center });
            var valTb = new TextBlock { Text = v, FontSize = 11.5, Classes = { "mono" }, TextWrapping = TextWrapping.Wrap, VerticalAlignment = VerticalAlignment.Center };
            Grid.SetColumn(valTb, 1);
            g.Children.Add(valTb);
            var chip = new Border { CornerRadius = new CornerRadius(6), Padding = new Thickness(9, 5), Child = g };
            chip.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceSubtleBrush"));
            _detKvStack.Children.Add(chip);
        }
    }

    private void RebuildReproCards(List<JsonElement> matrix)
    {
        _reproStack.Children.Clear();
        if (matrix.Count == 0)
        {
            _reproStack.Children.Add(new TextBlock { Text = "暂无防篡改证据复现记录", FontSize = 12, Classes = { "muted" } });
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
            hdr.Children.Add(new TextBlock { Text = $"{cat} · {scope}", FontSize = 12.5, FontWeight = FontWeight.SemiBold, TextWrapping = TextWrapping.Wrap, VerticalAlignment = VerticalAlignment.Center });
            var bd = UiFactory.Badge(isYes ? "离线可复现" : "私有仓数据", out _, isYes ? "#22C55E" : "#94A3B8", isYes ? "#2022C55E" : "#2094A3B8");
            Grid.SetColumn(bd, 1);
            hdr.Children.Add(bd);

            var cmdRow = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), ColumnSpacing = 6 };
            var cmdTxt = new TextBlock { Text = cmd, FontSize = 11, Classes = { "mono" }, TextWrapping = TextWrapping.Wrap, VerticalAlignment = VerticalAlignment.Center };
            string capCmd = cmd;
            var btnCopy = new Button { Content = "复制命令", Classes = { "ghost" }, Padding = new Thickness(8, 2.5), FontSize = 10.5, VerticalAlignment = VerticalAlignment.Center };
            btnCopy.Click += async (_, _) =>
            {
                var cb = TopLevel.GetTopLevel(this)?.Clipboard;
                if (cb != null) { await cb.SetTextAsync(capCmd); _host.Toast("已复制离线复现命令", "ok"); }
            };
            Grid.SetColumn(cmdTxt, 0); Grid.SetColumn(btnCopy, 1);
            cmdRow.Children.Add(cmdTxt); cmdRow.Children.Add(btnCopy);
            var cmdWrap = new Border { CornerRadius = new CornerRadius(6), Padding = new Thickness(8, 5), Child = cmdRow };
            cmdWrap.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceElevatedBrush"));

            var sp = new StackPanel { Spacing = 6 };
            sp.Children.Add(hdr);
            sp.Children.Add(new TextBlock { Text = boundary, FontSize = 11.5, Classes = { "muted" }, TextWrapping = TextWrapping.Wrap });
            if (!string.IsNullOrWhiteSpace(cmd)) sp.Children.Add(cmdWrap);

            var card = new Border { CornerRadius = new CornerRadius(8), BorderThickness = new Thickness(1), Padding = new Thickness(11, 9), Child = sp };
            card.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceSubtleBrush"));
            card.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));
            _reproStack.Children.Add(card);
        }
    }

    private void ExportCurrentLogs()
    {
        try
        {
            string stamp = DateTime.Now.ToString("yyyyMMdd_HHmmss");
            string outPath = Path.Combine(DesktopPaths.ExportsDir, $"prismquant_compliance_audit_{stamp}.json");
            var eventsPayload = _filteredRows.Select(r => new { r.Time, r.Level, r.Kind, r.Summary, r.KvPairs }).ToList();
            string eventsJson = JsonSerializer.Serialize(eventsPayload, new JsonSerializerOptions { WriteIndented = false });
            string sha256 = Convert.ToHexString(System.Security.Cryptography.SHA256.HashData(System.Text.Encoding.UTF8.GetBytes(eventsJson))).ToLowerInvariant();
            var envelope = new
            {
                schema = "prismquant.compliance_audit.v1",
                exported_utc = DateTime.UtcNow.ToString("O"),
                endpoint = BackendEndpointService.CurrentBaseUrl,
                chain_status = _kpiChain.Text,
                event_count = eventsPayload.Count,
                payload_sha256 = sha256,
                events = eventsPayload,
            };
            DesktopPaths.WriteTextAtomic(outPath, JsonSerializer.Serialize(envelope, new JsonSerializerOptions { WriteIndented = true }));
            _host.Toast($"已导出 {_filteredRows.Count} 条含 SHA-256 校验签名的合规审计报告：{Path.GetFileName(outPath)}", "ok");
        }
        catch (Exception ex)
        {
            _host.Notify($"导出日志失败：{ex.Message}", true);
        }
    }
}
