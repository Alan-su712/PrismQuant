using System.Globalization;
using System.Text.Json;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Input;
using Avalonia.Layout;
using Avalonia.Media;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Dialogs;

// 主窗引导只在用户明确选择后才保存模拟参数，浏览行情示例不会变更交易模式。
public sealed class OnboardingWindow : Window
{
    private readonly WorkstationHost _host;
    private readonly GuideFrame _guide;
    private readonly Control[] _pages;
    private readonly Button _manual = new() { Content = "完成并阅读教程", Classes = { "ghost" }, Height = UiScale.Tab };
    private readonly TextBlock _auth = new() { Text = "正在检查登录方式…", Classes = { "muted" }, TextWrapping = TextWrapping.Wrap };
    private readonly CheckBox _protect = new() { Content = "启用本机管理员密码", IsVisible = false };
    private readonly TextBox _user = UiFactory.MakeInput("管理员用户名", 0);
    private readonly TextBox _password = UiFactory.MakeInput("至少 6 位", 0, isPassword: true);
    private readonly TextBox _symbols = UiFactory.MakeInput("美股代码，以逗号分隔", 0, mono: true);
    private readonly TextBox _lookback = UiFactory.MakeInput("20", 0, mono: true);
    private readonly TextBox _vol = UiFactory.MakeInput("15", 0, mono: true);
    private readonly TextBox _stop = UiFactory.MakeInput("0.085", 0, mono: true);
    private readonly CheckBox _apply = new() { Content = "完成时确认并应用到模拟策略" };
    private readonly TextBlock _summary = new() { TextWrapping = TextWrapping.Wrap };
    private long _session = DesktopCacheService.SessionVersion;
    private string _mode = "zero_api";
    private int _step;
    private bool _busy;
    public bool Completed { get; private set; }
    public bool OpenManualAfter { get; private set; }

    public OnboardingWindow(WorkstationHost host, int startStep = 0)
    {
        _host = host;
        Title = "PrismQuant · 使用引导";
        WindowStartupLocation = WindowStartupLocation.CenterOwner;
        _guide = new GuideFrame(this, ["使用方式", "外观与登录", "渠道", "策略参数", "确认"], MoveTo, extra: _manual);
        Content = _guide;
        _pages = [Modes(), Preferences(), Channels(), Strategy(), Review()];
        _guide.Skip.Content = "跳过引导";
        _guide.Skip.Click += async (_, _) => await CompleteAsync(skip: true, manual: false);
        _guide.Back.Click += (_, _) => MoveTo(_step - 1);
        _guide.Next.Click += async (_, _) =>
        {
            if (_step == 1 && _protect.IsChecked == true && !await SaveLoginAsync()) return;
            if (_step < 4) MoveTo(_step + 1);
            else await CompleteAsync(skip: false, manual: false);
        };
        _manual.Click += async (_, _) => await CompleteAsync(skip: false, manual: true);
        KeyDown += (_, e) => { if (e.Key == Key.Escape && !_busy) Close(false); };
        Closed += (_, _) => _password.Text = "";
        Opened += async (_, _) =>
        {
            MoveTo(startStep);
            LocaleService.ApplyToTree(this);
            await ReadLoginAsync();
        };
    }

    private bool Current => IsVisible && _session == DesktopCacheService.SessionVersion && !_host.PrivacyMasked;
    private void Error(string text)
    {
        _guide.Status.Text = text;
        _guide.Status.IsVisible = true;
    }

    private void Busy(bool active)
    {
        _busy = active;
        _guide.SetBusy(active);
    }

    private void MoveTo(int step)
    {
        if (_busy) return;
        if (step > 1 && _protect.IsChecked == true)
        {
            Error("请先保存登录保护，或取消勾选。");
            return;
        }
        _step = Math.Clamp(step, 0, 4);
        _manual.IsVisible = _step == 4;
        _guide.Skip.IsVisible = _protect.IsChecked != true;
        _guide.Next.Content = _step switch { 4 => "完成", 1 when _protect.IsChecked == true => "保存密码并继续", _ => "下一步" };
        var (title, detail, preview) = _step switch
        {
            0 => ("从哪里开始？", "这里选的是引导偏好。连接账户和开启实盘需要单独操作。", _mode),
            1 => ("外观与登录", "字体和窗口材质会立即应用。启用密码后，再次登录需要验证。", null),
            2 => ("查看行情来源", "前往设置连接所需渠道。实际可用的报价、深度和交易能力取决于账户与订阅。", null),
            3 => ("试选趋势策略参数", "预设只填入下方表单。勾选应用后，完成前还需核对模拟账户和参数。", null),
            _ => ("确认并开始使用", "按下列快捷键可在主窗直接切换工作区。", "engineer"),
        };
        _summary.Text = _apply.IsChecked == true
            ? $"待确认的模拟策略 · 回看 {_lookback.Text} 天，目标波动 {_vol.Text}%，止损比例 {_stop.Text}"
            : "保持现有策略参数";
        _guide.ShowStep(_step, title, detail, _pages[_step], preview);
        if (!LocaleService.IsDefaultChinese) LocaleService.ApplyToTree(_pages[_step]);
    }

    private Control Modes()
    {
        var stack = new StackPanel { Spacing = UiScale.Section };
        void Add(string key, string name, string summary)
        {
            var radio = new RadioButton
            {
                GroupName = "usage", IsChecked = key == _mode, Content = new StackPanel
                {
                    Spacing = UiScale.Unit,
                    Children =
                    {
                        new TextBlock { Text = name, FontSize = UiScale.Label, FontWeight = FontWeight.SemiBold },
                        new TextBlock { Text = summary, Classes = { "muted" }, TextWrapping = TextWrapping.Wrap },
                    },
                },
            };
            radio.IsCheckedChanged += (_, _) =>
            {
                if (radio.IsChecked != true || _mode == key) return;
                _mode = key;
                _guide.ShowSample(key);
            };
            stack.Children.Add(radio);
        }
        Add("zero_api", "先用模拟环境", "先看走势、练习操作，不需要券商凭据。");
        Add("broker_live", "了解渠道接入", "查看可连接的券商和交易所，试用图表。");
        stack.Children.Add(Feedback());
        return stack;
    }

    private Control Preferences()
    {
        var material = UiFactory.MakeCombo([("亚克力", "acrylic"), ("云母", "mica"), ("纯色", "solid"), ("Apple Liquid Glass", "liquid")], 208, 0);
        UiFactory.SelectComboTag(material, _host.BackdropMode);
        material.SelectionChanged += (_, _) => _host.ApplyBackdrop(UiFactory.GetComboTag(material, "acrylic"));
        var font = UiFactory.MakeCombo([("MiSans", "misans"), ("微软雅黑", "yahei_ui"), ("思源黑体", "noto_sc"), ("系统默认", "win11_default")], 208, 0);
        UiFactory.SelectComboTag(font, _host.FontPreset);
        font.SelectionChanged += (_, _) => _host.ApplyFont(UiFactory.GetComboTag(font, "misans"), _host.FontRenderMode);
        _user.Text = "admin";
        var login = Fields(("管理员用户名", _user), ("登录密码", _password));
        login.IsVisible = false;
        _protect.IsCheckedChanged += (_, _) =>
        {
            login.IsVisible = _protect.IsChecked == true;
            if (!login.IsVisible) _password.Text = "";
            _guide.Next.Content = login.IsVisible ? "保存密码并继续" : "下一步";
            _guide.Skip.IsVisible = !login.IsVisible;
        };
        return new StackPanel
        {
            Spacing = UiScale.Section,
            Children = { Fields(("窗口材质", material), ("界面字体", font)), _auth, _protect, login },
        };
    }

    private static Control Fields(params (string Label, Control Input)[] fields)
    {
        var grid = new Grid { ColumnSpacing = UiScale.Section };
        foreach (var (label, input) in fields)
        {
            grid.ColumnDefinitions.Add(new ColumnDefinition(1, GridUnitType.Star));
            var group = UiFactory.FieldGroup(label, input, 0);
            Grid.SetColumn(group, grid.Children.Count);
            grid.Children.Add(group);
        }
        return grid;
    }

    private static Control Channels()
    {
        var list = new StackPanel { Spacing = UiScale.Inset };
        void Group(string title, VenueBrandLogos.VenueMeta[] venues)
        {
            list.Children.Add(new TextBlock { Text = title, FontWeight = FontWeight.SemiBold });
            var items = new WrapPanel { ItemSpacing = UiScale.Section, LineSpacing = UiScale.Gap };
            foreach (var venue in venues)
                items.Children.Add(new StackPanel
                {
                    Orientation = Orientation.Horizontal, Spacing = UiScale.Gap,
                    Children =
                    {
                        VenueBrandLogos.CreateBadge(venue, UiScale.Group),
                        new TextBlock { Text = LocaleService.IsDefaultChinese || LocaleService.IsTraditionalChinese ? LocaleService.Tr(venue.NameCn) : venue.NameEn, Tag = "keep_locale", VerticalAlignment = VerticalAlignment.Center },
                    },
                });
            list.Children.Add(items);
        }
        Group("美股与期权", VenueBrandLogos.UsBrokers);
        Group("加密市场", VenueBrandLogos.CryptoExchanges);
        Group("预测市场", VenueBrandLogos.PredictionVenues);
        list.Children.Add(new TextBlock { Classes = { "muted" }, TextWrapping = TextWrapping.Wrap,
            Text = "模型服务也可在设置的「模型网关」中单独选择。配置模型不会授予交易权限。" });
        return list;
    }

    private Control Strategy()
    {
        var presets = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Group };
        void Preset(string label, string universe, string days, string vol, string loss, bool selected = false)
        {
            var radio = new RadioButton { Content = label, GroupName = "trend", IsChecked = selected };
            void Apply()
            {
                _symbols.Text = universe;
                _lookback.Text = days;
                _vol.Text = vol;
                _stop.Text = loss;
            }
            if (selected) Apply();
            radio.IsCheckedChanged += (_, _) => { if (radio.IsChecked == true) Apply(); };
            presets.Children.Add(radio);
        }
        Preset("低波动", "SPY, QQQ, TLT, GLD, SHY", "30", "10", "0.05");
        Preset("均衡", "SPY, QQQ, NVDA, AAPL, MSFT, GLD, TLT", "20", "15", "0.085", true);
        Preset("动量", "NVDA, AVGO, MU, META, AMZN, TSLA, QQQ", "12", "22", "0.10");
        return new StackPanel
        {
            Spacing = UiScale.Section,
            Children =
            {
                presets, Fields(("美股标的（逗号分隔）", _symbols)),
                Fields(("回看天数", _lookback), ("目标年化波动（%）", _vol), ("单标的止损比例（0 至 1）", _stop)),
                _apply,
            },
        };
    }

    private Control Review()
    {
        var list = new StackPanel { Spacing = UiScale.Section };
        list.Children.Add(_summary);
        foreach (var (key, text) in new[] { ("1", "投资总览"), ("3", "市场终端"), ("6", "研究台"), ("7", "预测市场"), ("8", "组合风控") })
            list.Children.Add(new TextBlock { Text = $"Ctrl + {key}     {text}" });
        list.Children.Add(Feedback());
        return list;
    }

    private static Button Feedback()
    {
        var button = new Button { Content = "反馈预览版问题 ↗", Classes = { "ghost" }, Height = UiScale.Control };
        button.Click += (_, _) =>
        {
            try { System.Diagnostics.Process.Start(new System.Diagnostics.ProcessStartInfo("https://github.com/Alan-su712/PrismQuant/issues") { UseShellExecute = true }); }
            catch { ToolTip.SetTip(button, "无法打开浏览器"); }
        };
        return button;
    }

    private async Task ReadLoginAsync()
    {
        var res = await _host.Api.GetAsync("/api/auth/status", suppressAuthEvent: true);
        if (!Current) return;
        bool? enabled = res.Ok && !res.FromCache && ExecutionAuthorization.Flag(res.Data, "ok") == true
            ? ExecutionAuthorization.Flag(res.Data, "enabled") : null;
        _auth.Text = enabled switch { true => "管理员登录保护已启用。", false => "本机当前免密登录。", _ => "未能核实登录状态，请稍后重新打开引导。" };
        _protect.IsVisible = enabled == false;
    }

    private async Task<bool> SaveLoginAsync()
    {
        if (_busy || !Current) return false;
        string name = _user.Text?.Trim() ?? "";
        if (name.Length == 0 || _password.Text is not { Length: >= 6 and <= 128 } password)
        {
            Error("请输入用户名和 6 至 128 位密码。");
            return false;
        }
        string endpoint = _host.Api.BaseUrl;
        Busy(true);
        try
        {
            if (!await FirstRunSetupWindow.EnableLoginAsync(_host.Api, name, password, () => Current) ||
                !IsVisible || _host.PrivacyMasked || DesktopCacheService.SessionVersion != _session + 1)
            {
                Error("未能核实管理员登录状态，请重新打开引导查看。");
                return false;
            }
            _session++;
            _protect.IsChecked = false;
            _protect.IsVisible = false;
            _auth.Text = "管理员登录保护已启用。";
            return true;
        }
        finally
        {
            _password.Text = "";
            Busy(false);
            if (!IsVisible && _host.OwnerWindow is MainWindow owner)
                await owner.RefreshAfterSetupAsync(_session, endpoint);
        }
    }

    private async Task<bool> SaveStrategyAsync()
    {
        string symbols = _symbols.Text?.Trim() ?? "";
        if (symbols.Length == 0 || !int.TryParse(_lookback.Text, out int days) || days <= 0 ||
            !decimal.TryParse(_vol.Text, NumberStyles.AllowDecimalPoint, CultureInfo.InvariantCulture, out var vol) || vol <= 0 ||
            !decimal.TryParse(_stop.Text, NumberStyles.AllowDecimalPoint, CultureInfo.InvariantCulture, out var stop) || stop is <= 0 or >= 1)
        {
            Error("请核对标的、正整数天数、正波动率和介于 0 与 1 之间的止损比例。");
            return false;
        }
        static bool Paper(JsonElement config) => config.GetStr("execution_mode") == "paper" &&
            ExecutionAuthorization.Flag(config, "live_auto_trade_enabled") == false &&
            ExecutionAuthorization.Flag(config, "prediction_live_enabled") == false;
        var read = await _host.Api.GetAsync("/api/settings");
        var config = read.Data.GetObj("config");
        string venue = config.GetStr("venue");
        if (!Current || !read.Ok || read.FromCache || !Paper(config) || venue.Length == 0 ||
            !config.TryProp("updated_at", out var version) || version.ValueKind != JsonValueKind.String)
        {
            Error("未核实模拟账户及配置版本。可返回策略参数，取消应用并保留原设置。");
            return false;
        }
        string message = $"模拟账户 · {venue}\n{symbols}\n回看 {days} 天，目标年化波动 {vol}%，止损比例 {stop}。";
        if (!await PrismDialog.ShowConfirmAsync("核对模拟策略", message, PrismDialogTone.Warning, "应用参数", "取消") || !Current)
            return false;
        _apply.IsChecked = false;
        var result = await _host.Api.PostAsync("/api/settings", new
        {
            expected_settings = new { venue, execution_mode = "paper", updated_at = version.GetString() },
            config = new
            {
                us_custom_universe = symbols,
                strategy_overrides = new { cta_lookback_days = days, cta_target_vol_pct = vol },
                risk_overrides = new { stop_loss_pct = stop },
            },
        });
        if (!Current) return false;
        var check = await _host.Api.GetAsync("/api/settings");
        var saved = check.Data.GetObj("config");
        var strategy = saved.GetObj("strategy_overrides");
        static bool Matches(JsonElement data, string key, decimal expected) => data.TryProp(key, out var val) &&
            val.ValueKind == JsonValueKind.Number && val.TryGetDecimal(out var actual) && actual == expected;
        if (!Current || !result.Ok || ExecutionAuthorization.Flag(result.Data, "ok") != true ||
            !check.Ok || check.FromCache || !Paper(saved) || saved.GetStr("venue") != venue ||
            saved.GetStr("us_custom_universe") != symbols || !Matches(strategy, "cta_lookback_days", days) ||
            !Matches(strategy, "cta_target_vol_pct", vol) || !Matches(saved.GetObj("risk_overrides"), "stop_loss_pct", stop))
        {
            _summary.Text = "本次参数未核实，已取消自动应用";
            Error(result.StatusCode == 409 ? "配置已变化，请回到策略参数重新核对。" : "未能确认保存结果，请到设置核对。不会重发。");
            return false;
        }
        _summary.Text = "模拟参数已核实";
        return true;
    }

    private async Task CompleteAsync(bool skip, bool manual)
    {
        if (_busy) return;
        if (!Current) { Error("会话已变更或界面已隐匿，请重新打开引导。"); return; }
        if (_protect.IsChecked == true) { Error("请先确认登录设置。"); return; }
        Busy(true);
        try
        {
            if (!skip && _apply.IsChecked == true && !await SaveStrategyAsync()) return;
            if (!Current) return;
            var res = await _host.Api.PostAsync("/api/onboarding/complete",
                new { completed = true, launch_mode = _mode }, suppressAuthEvent: true);
            if (!Current || !res.Ok || ExecutionAuthorization.Flag(res.Data, "ok") != true ||
                ExecutionAuthorization.Flag(res.Data, "onboarding_completed") != true || res.Data.GetStr("launch_mode") != _mode)
            {
                Error("引导偏好未获确认，请检查连接。");
                return;
            }
            Completed = true;
            OpenManualAfter = manual;
            Close(true);
        }
        finally { Busy(false); }
    }
}
