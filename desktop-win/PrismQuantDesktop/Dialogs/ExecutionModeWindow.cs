using System.Globalization;
using System.Text.Json;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Input;
using Avalonia.Layout;
using Avalonia.Media;
using PrismQuantDesktop.Controls;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Dialogs;

public sealed class ExecutionModeWindow : Window
{
    private readonly WorkstationHost _host;
    private readonly long _session = DesktopCacheService.SessionVersion;
    private readonly string _endpoint;
    private readonly TextBlock _title = Line("正在核对授权…", UiScale.Value, true);
    private readonly TextBlock _state = Line("");
    private readonly TextBlock _account = Line("—", 14, true);
    private readonly TextBlock _strategy = Line("—", 14, true);
    private readonly TextBlock _product = Line("—");
    private readonly TextBlock _limits = Line("—");
    private readonly TextBlock _activity = Line("未核实");
    private readonly TextBlock _notice = Line("");
    private readonly TextBox _limit = UiFactory.MakeInput("至少 1.00", mono: true);
    private readonly TextBox _phrase = UiFactory.MakeInput("输入“确认实盘”");
    private readonly TextBox _code = UiFactory.MakeInput("六位动态口令", isPassword: true);
    private readonly CheckBox _manualRead = new() { Content = "我已完整阅读实盘交易手册" };
    private readonly CheckBox _risk = new() { Content = "我理解策略可自动提交真实委托，并承担资金损失风险" };
    private readonly Button _manual = Action("阅读实盘交易手册");
    private readonly Button _back = Action("返回授权", "primary");
    private readonly Button _vault = Action("前往金库");
    private readonly Button _arm = Action("开启量化实盘授权", "danger");
    private readonly Button _disarm = Action("停用实盘并切回模拟", "primary");
    private readonly Button _confirmStop = Action("确认切回模拟", "primary");
    private readonly Button _cancelStop = Action("取消");
    private readonly Button _refresh = Action("重新核对");
    private readonly StackPanel _form = new() { Spacing = UiScale.Gap };
    private readonly StackPanel _confirmation = new() { Spacing = UiScale.Gap, IsVisible = false };
    private readonly MarkdownViewerControl _reader = new();
    private readonly Grid _manualPane = new() { RowDefinitions = new RowDefinitions("Auto,*,Auto"), IsVisible = false };
    private readonly Grid _main = new() { RowDefinitions = new RowDefinitions("Auto,*,Auto") };
    private readonly Grid _inputs = new() { ColumnDefinitions = new ColumnDefinitions("*,*,*") };
    private readonly Control _codeGroup;
    private ExecutionAuthorization? _snapshot;
    private bool _busy, _closed, _allowed, _seenManual, _failed, _submitting;
    private string _reason = "";
    public bool Verified { get; private set; }
    public bool OpenVault { get; private set; }
    public bool Requested { get; private set; }
    private bool Current => !_closed && !_host.PrivacyMasked && DesktopCacheService.SessionVersion == _session &&
        _host.Api.BaseUrl == _endpoint && !_host.Api.AuthRequired;

    private static Button Action(string text, string style = "ghost") =>
        new() { Content = text, Classes = { style }, Height = UiScale.Tab, Padding = UiScale.ButtonPadding, FontSize = UiScale.Body };
    private static TextBlock Line(string text, double size = 13, bool bold = false) => new()
    {
        Text = text, TextWrapping = TextWrapping.Wrap, FontSize = size, FontWeight = bold ? FontWeight.SemiBold : FontWeight.Normal,
        VerticalAlignment = VerticalAlignment.Center,
    };
    private static StackPanel Row(params Control[] items)
    {
        var row = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Gap, VerticalAlignment = VerticalAlignment.Center };
        foreach (var item in items) row.Children.Add(item);
        return row;
    }

    public ExecutionModeWindow(WorkstationHost host)
    {
        _host = host;
        _endpoint = host.Api.BaseUrl;
        Title = "PrismQuant   ·   交易授权";
        SystemDecorations = SystemDecorations.None;
        Width = 720;
        Height = 600;
        MinWidth = UiScale.Compact;
        MinHeight = 432;
        ShowInTaskbar = false;
        WindowStartupLocation = WindowStartupLocation.CenterOwner;
        Background = Brushes.Transparent;
        var root = new Grid { Margin = new Thickness(UiScale.Group, UiScale.Section) };
        root.Children.Add(_main);
        root.Children.Add(_manualPane);
        Content = new Border { Child = root, [!Border.BackgroundProperty] = UiFactory.DynRes("SurfacePopupGlassBrush") };

        var head = new Grid { ColumnDefinitions = new("Auto,*,Auto,Auto"), Background = Brushes.Transparent, ColumnSpacing = UiScale.Inset,
            Margin = new Thickness(0, 0, 0, UiScale.Section) };
        head.Children.Add(new Border { Classes = { "settings-group" }, [!Border.BackgroundProperty] = UiFactory.DynRes("SurfaceHoverBrush"), Padding = new Thickness(UiScale.Inset),
            Child = UiFactory.MakeIcon("IconShield", UiScale.Value, UiFactory.ResBrush("AccentBlueTextBrush")) });
        Grid.SetColumn(_title, 1);
        head.Children.Add(_title);
        Grid.SetColumn(_refresh, 2);
        head.Children.Add(_refresh);
        var dismiss = Action("×");
        ToolTip.SetTip(dismiss, "关闭");
        dismiss.Click += (_, _) => Close();
        Grid.SetColumn(dismiss, 3);
        head.Children.Add(dismiss);
        head.PointerPressed += (_, e) =>
        {
            if (!dismiss.IsPointerOver && !_refresh.IsPointerOver && e.GetCurrentPoint(this).Properties.IsLeftButtonPressed)
                BeginMoveDrag(e);
        };
        _main.Children.Add(head);
        var stack = new StackPanel { Spacing = UiScale.Inset };
        stack.Margin = new Thickness(0, 0, UiScale.Group, 0);
        var scroller = new ScrollViewer { Content = stack, Margin = new Thickness(0, 0, -UiScale.Group, 0) };
        Grid.SetRow(scroller, 1);
        _main.Children.Add(scroller);
        var summary = new StackPanel { Spacing = UiScale.Inset };
        void Detail(string name, TextBlock value)
        {
            var row = new Grid { ColumnDefinitions = new($"{UiScale.BrandIcon},*"), ColumnSpacing = UiScale.Gap };
            var label = Line(name, UiScale.Caption);
            label.Classes.Add("muted");
            row.Children.Add(label);
            Grid.SetColumn(value, 1);
            row.Children.Add(value);
            summary.Children.Add(row);
        }
        Detail("交易账户", _account);
        Detail("执行策略", _strategy);
        Detail("交易范围", _product);
        Detail("授权限制", _limits);
        Detail("引擎状态", _activity);
        stack.Children.Add(new Border { Classes = { "settings-group" }, [!Border.BackgroundProperty] = UiFactory.DynRes("SurfaceHoverBrush"), Child = summary, Padding = UiScale.PanelPadding });
        stack.Children.Add(_state);
        var amount = UiFactory.FieldGroup("资金上限（美元）", _limit, 0);
        var phrase = UiFactory.FieldGroup("确认短语", _phrase, 0);
        _codeGroup = UiFactory.FieldGroup("验证器", _code, 0);
        _limit.Height = _code.Height = _phrase.Height = UiScale.Tab;
        _limit.MaxLength = 18;
        _code.MaxLength = 6;
        _phrase.MaxLength = 16;
        _inputs.ColumnSpacing = UiScale.Inset;
        Grid.SetColumn(phrase, 1);
        Grid.SetColumn(_codeGroup, 2);
        _inputs.Children.Add(amount);
        _inputs.Children.Add(phrase);
        _inputs.Children.Add(_codeGroup);
        _form.Children.Add(_inputs);
        var terms = new Grid { ColumnDefinitions = new("*,Auto"), ColumnSpacing = UiScale.Gap };
        Grid.SetColumn(_manual, 1);
        terms.Children.Add(_manualRead);
        terms.Children.Add(_manual);
        _form.Children.Add(terms);
        _form.Children.Add(_risk);
        var consent = new Border { Classes = { "settings-group" }, [!Border.BackgroundProperty] = UiFactory.DynRes("SurfaceHoverBrush"), Padding = UiScale.PanelPadding, Child = _form };
        _form.PropertyChanged += (_, e) => { if (e.Property == IsVisibleProperty) consent.IsVisible = _form.IsVisible; };
        stack.Children.Add(consent);
        _confirmation.Children.Add(Line("切回模拟将关闭本节点的量化实盘和预测市场实盘授权。", 14, true));
        _confirmation.Children.Add(Line("不会自动撤销未成交委托或平掉现有仓位。请在相应账户核对委托与持仓。"));
        stack.Children.Add(_confirmation);

        var actions = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), ColumnSpacing = UiScale.Gap,
            Margin = new Thickness(0, 12, 0, 0) };
        actions.Children.Add(_notice);
        var close = Action("关闭");
        close.Click += (_, _) => Close();
        var buttons = Row(close, _vault, _arm, _disarm, _cancelStop, _confirmStop);
        Grid.SetColumn(buttons, 1);
        actions.Children.Add(buttons);
        Grid.SetRow(actions, 2);
        _main.Children.Add(actions);

        _manualPane.Children.Add(Line("实盘交易手册", 18, true));
        Grid.SetRow(_reader, 1);
        _reader.Margin = new Thickness(0, 14, -UiScale.Group, 14);
        _manualPane.Children.Add(_reader);
        Grid.SetRow(_back, 2);
        _back.HorizontalAlignment = HorizontalAlignment.Right;
        _manualPane.Children.Add(_back);
        _manual.Click += async (_, _) => await OpenManualAsync();
        _back.Click += (_, _) =>
        {
            _manualPane.IsVisible = false;
            _main.IsVisible = true;
            EnableActions();
        };
        _refresh.Click += async (_, _) => await LoadAsync();
        _vault.Click += (_, _) => { OpenVault = true; Close(); };
        _arm.Click += async (_, _) => await ApplyAsync(true);
        _disarm.Click += (_, _) =>
        {
            if (_busy || !_disarm.IsVisible || !Current) return;
            _confirmation.IsVisible = true;
            EnableActions();
        };
        _cancelStop.Click += (_, _) => { _confirmation.IsVisible = false; EnableActions(); };
        _confirmStop.Click += async (_, _) => await ApplyAsync(false);
        foreach (var input in new[] { _phrase, _code, _limit })
            input.PropertyChanged += (_, e) => { if (e.Property == TextBox.TextProperty) EnableActions(); };
        _manualRead.IsCheckedChanged += (_, _) => EnableActions();
        _risk.IsCheckedChanged += (_, _) => EnableActions();
        KeyDown += (_, e) => { if (e.Key == Key.Escape && !_busy) Close(); };
        NativeWindowChrome.ApplyWin11Acrylic(this);
        Opened += async (_, _) =>
        {
            _host.PrivacyMaskChanged += OnPrivacyChanged;
            _host.AccountChanged += OnAccountChanged;
            if (!Current) { Close(); return; }
            MotionEngine.PlayDialogIn(root);
            await LoadAsync();
        };
        Closing += (_, e) =>
        {
            if (_submitting && Current && e.CloseReason == WindowCloseReason.WindowClosing) e.Cancel = true;
        };
        Closed += (_, _) =>
        {
            _closed = true;
            _host.PrivacyMaskChanged -= OnPrivacyChanged;
            _host.AccountChanged -= OnAccountChanged;
            ClearConsent();
        };
        EnableActions();
    }

    private void OnPrivacyChanged(bool hidden) { if (hidden) Close(); }
    private void OnAccountChanged() => Close();

    private void ClearConsent()
    {
        _seenManual = false;
        _risk.IsChecked = _manualRead.IsChecked = false;
        _code.Text = _phrase.Text = "";
        _confirmation.IsVisible = false;
    }

    private bool Ready => Current && _main.IsVisible && !_confirmation.IsVisible && _allowed && _snapshot is { Off: true } cfg && _seenManual &&
        _manualRead.IsChecked == true && _risk.IsChecked == true && _phrase.Text == "确认实盘" &&
        ExecutionAuthorization.TryLimit(_limit.Text, out _) &&
        (!cfg.Enrolled || _code.Text is { Length: 6 } code && code.All(char.IsAsciiDigit));

    private void EnableActions()
    {
        bool stop = _confirmation.IsVisible;
        _form.IsVisible = _snapshot is { Off: true } && !stop && !_failed && !Verified;
        _form.IsEnabled = _allowed && !_busy;
        _codeGroup.IsVisible = _code.IsVisible = _snapshot?.Enrolled == true;
        Grid.SetColumnSpan(_inputs.Children[1], _codeGroup.IsVisible ? 1 : 2);
        _inputs.ColumnDefinitions[2].Width = _codeGroup.IsVisible ? new GridLength(1, GridUnitType.Star) : new GridLength(0);
        _manualRead.IsEnabled = _seenManual && _allowed && !_busy;
        _risk.IsEnabled = _allowed && !_busy;
        _arm.IsVisible = _form.IsVisible && _snapshot?.Sealed != true;
        _arm.IsEnabled = !_busy && Ready;
        _vault.IsVisible = !stop && _snapshot is { Sealed: true, Off: true };
        _confirmStop.IsVisible = _cancelStop.IsVisible = stop;
        _disarm.IsVisible = !stop && (_snapshot is not { Off: true } || _failed);
        _disarm.IsEnabled = _confirmStop.IsEnabled = _refresh.IsEnabled = _cancelStop.IsEnabled = _vault.IsEnabled = !_busy;
        if (_busy || _failed || Verified) return;
        if (stop) Message("请核对停用影响。", true);
        else if (!_allowed) Message(_reason, _snapshot?.On != true);
        else
            Message(!ExecutionAuthorization.TryLimit(_limit.Text, out _) ? "上限至少 1 美元，最多两位小数。" :
                !_seenManual ? "请先阅读实盘交易手册。" : !Ready ? "完成确认后方可授权。" : "确认后可产生真实交易。", Ready);
    }

    private void Message(string text, bool warning = false)
    {
        _notice.Text = text;
        _notice.FontWeight = warning ? FontWeight.SemiBold : FontWeight.Normal;
        _notice.Classes.Set("muted", !warning);
    }

    private async Task<JsonElement> ReadAsync(string path)
    {
        if (!Current) return default;
        var result = await _host.Api.GetAsync(path, timeoutSec: 10);
        return Current && result.Ok && !result.FromCache ? result.Data : default;
    }

    private async Task LoadAsync()
    {
        if (_busy || !Current) return;
        _busy = true;
        _failed = Verified = _allowed = false;
        ClearConsent();
        EnableActions();
        Message("正在核对节点配置…");
        try
        {
            var cfg = ExecutionAuthorization.Read(await ReadAsync("/api/settings"));
            var status = cfg is { Supported: true } ? await ReadAsync($"/api/status?venue={cfg.Venue}&fresh=1") : default;
            if (Current) Render(cfg, status);
        }
        finally { _busy = false; EnableActions(); }
    }

    private string Blocker(ExecutionAuthorization cfg, JsonElement status)
    {
        if (!Uri.TryCreate(_endpoint, UriKind.Absolute, out var url) || !url.IsLoopback && url.Scheme != Uri.UriSchemeHttps)
            return "开启授权须连接本机或加密节点。";
        return cfg.Blocker(_host.Accounts, status);
    }

    private void Render(ExecutionAuthorization? cfg, JsonElement status)
    {
        _snapshot = cfg;
        _reason = cfg == null ? "无法核实配置。仍可提交停用请求。" : Blocker(cfg, status);
        _allowed = _reason.Length == 0;
        _limit.Text = cfg?.Limit.ToString("0.00", CultureInfo.InvariantCulture) ?? "";
        if (cfg == null)
        {
            _title.Text = "实盘授权待核实";
            _account.Text = _product.Text = _strategy.Text = _limits.Text = _activity.Text = "—";
            _state.Text = "请检查节点连接和设置版本后重新核对。";
            return;
        }
        string state = cfg.On ? "已授权" : cfg.Off ? "已关闭" : "部分实盘权限仍开启";
        _title.Text = $"量化实盘{state}";
        string venue = MarketChannel.VenueName(cfg.Venue);
        _account.Text = $"{venue}  ·  {cfg.ProductLabel}  ·  {(cfg.Mode == "live" ? "实盘" : "模拟盘")}";
        _strategy.Text = cfg.CurrentStrategy switch
        {
            "core_index" => "核心指数  ·  core_index",
            "pure_math_cta" => "纯数学动量  ·  pure_math_cta",
            "meta_carry_4h" => "四小时资金费率策略  ·  meta_carry_4h",
            _ => cfg.CurrentStrategy,
        };
        string dry = cfg.DryRun ? "订单演练已开" : "订单演练已关";
        _product.Text = cfg.Crypto ? $"{cfg.ScopeLabel}  ·  合约杠杆 {cfg.Leverage} 倍  ·  {dry}" :
            $"美股券商会话  ·  无法远程核实权限范围  ·  {dry}";
        _limits.Text = $"当前上限 {cfg.Limit:N2} 美元  ·  {(cfg.AllStrategies ? "全部策略已解锁" : "仅限已获准策略")}";
        _activity.Text = cfg.Activity(status);
        _state.Text = cfg.Prediction ? "预测市场实盘也已开启。切回模拟会一并停用。" :
            cfg.On ? "节点已允许自动下单。策略运行情况请核对引擎日志。" :
            _reason.Length > 0 ? "请先处理下方提示，再重新核对授权。" :
            "授权后，符合条件的策略可提交真实委托。此操作不会启动策略进程。";
    }

    private async Task OpenManualAsync()
    {
        if (_busy || !_allowed || !Current) return;
        _busy = true;
        _seenManual = false;
        _manualRead.IsChecked = false;
        EnableActions();
        Message("正在读取手册…");
        try
        {
            var docs = await ReadAsync("/api/docs/manuals");
            if (!Current) return;
            if (ExecutionAuthorization.Flag(docs, "ok") != true ||
                !docs.TryProp("live_manual_md", out var doc) || doc.ValueKind != JsonValueKind.String ||
                string.IsNullOrWhiteSpace(doc.GetString())) return;
            _reader.RenderMarkdown(doc.GetString()!);
            if (_reader.Content is ScrollViewer scroll) scroll.ScrollToHome();
            _main.IsVisible = false;
            _manualPane.IsVisible = true;
            _seenManual = true;
        }
        finally
        {
            _busy = false;
            EnableActions();
            if (!_seenManual) Message("手册未能读取，请检查节点后重试。", true);
        }
    }

    private static string Failure(ApiResult result) => result.StatusCode == 409
        ? "配置已变化。请重新核对后再决定。"
        : result.Data.GetStr("code") switch
        {
            "CSRF_INVALID" => "会话验证已过期。请重新核对，没有自动重发。",
            "PAPER_FREEZE_ACTIVE" or "LEFT_TRACK_FROZEN" => "模拟账户已冻结，无法开启。",
            "KILL_SWITCH_ACTIVE" => "急停已触发，无法开启。",
            "MFA_CODE_REQUIRED" or "MFA_AUTH_FAILED" => "动态口令未通过，请重新核对。",
            "API_SCOPE_BLOCKED" => "交易权限检查未通过。",
            _ => "请求或回执未核实。请先核对当前状态。",
        };

    private async Task ApplyAsync(bool arm)
    {
        if (_busy || !Current || (arm ? !Ready : !_confirmation.IsVisible)) return;
        _busy = true;
        _failed = Verified = false;
        EnableActions();
        Message(arm ? "正在复核授权范围…" : "正在停用实盘…");
        var basis = _snapshot;
        decimal amount = 0;
        try
        {
            object request = new { mode = "paper" };
            if (arm)
            {
                if (basis == null || !ExecutionAuthorization.TryLimit(_limit.Text, out amount)) return;
                var fresh = ExecutionAuthorization.Read(await ReadAsync("/api/settings"));
                var status = await ReadAsync($"/api/status?venue={basis.Venue}&fresh=1");
                if (!Current) return;
                string reason = fresh != basis ? "配置已变化，请重新核对。" : Blocker(basis, status);
                if (reason.Length > 0 || !Ready || !ExecutionAuthorization.TryLimit(_limit.Text, out var check) || check != amount)
                {
                    Render(fresh, status);
                    _failed = true;
                    Message(reason.Length == 0 ? "确认内容已变化，请重新核对。" : reason, true);
                    return;
                }
                var fields = new Dictionary<string, object>
                {
                    ["mode"] = "live", ["expected"] = basis.Expected, ["live_capital_cap_usd"] = amount,
                    ["acknowledge_risk"] = true, ["live_manual_read"] = true, ["confirm_phrase"] = _phrase.Text!,
                };
                if (basis.Enrolled) fields["totp_code"] = _code.Text!;
                request = fields;
            }
            _submitting = Requested = true;
            ClearConsent();
            Message(arm ? "正在提交并核对授权…" : "正在核对停用结果…");
            var result = await _host.Api.PostAsync("/api/execution-mode", request);
            if (!Current) return;

            // 回执和最新配置须相互印证。即使请求超时，也只读回一次。
            var data = await ReadAsync("/api/settings");
            if (!Current) return;
            var latest = ExecutionAuthorization.Read(data);
            var statusAfter = latest is { Supported: true }
                ? await ReadAsync($"/api/status?venue={latest.Venue}&fresh=1") : default;
            if (!Current) return;
            Render(latest, statusAfter);
            Verified = result.Ok && (arm
                ? basis!.MatchesReceipt(result.Data, amount) && basis.MatchesArmed(latest, amount)
                : ExecutionAuthorization.Flag(result.Data, "ok") == true && IsPaper(result.Data) &&
                  ExecutionAuthorization.Flag(data, "ok") != false && IsPaper(data.GetObj("config")) &&
                  ExecutionAuthorization.Flag(data.GetObj("config"), "prediction_live_enabled") == false);
            _failed = !Verified;
            if (Verified && !arm) _state.Text = "本节点的量化实盘和预测市场实盘权限均已关闭。";
            if (Verified)
                Message(arm ? "授权已核实，未启动策略。" : "已切回模拟，请另行核对委托与持仓。");
            else Message(Failure(result), true);
        }
        finally
        {
            _allowed = _submitting = false;
            ClearConsent();
            _busy = false;
            EnableActions();
        }
    }

    private static bool IsPaper(JsonElement data) => data.GetStr("execution_mode") == "paper" &&
        ExecutionAuthorization.Flag(data, "live_auto_trade_enabled") == false;
}
