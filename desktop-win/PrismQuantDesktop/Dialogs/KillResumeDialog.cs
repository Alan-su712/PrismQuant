using System.Text.Json;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Input;
using Avalonia.Layout;
using Avalonia.Media;
using PrismQuantDesktop.Controls;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Dialogs;

public sealed class KillResumeDialog : Window
{
    private readonly PrismApiClient _api;
    private readonly bool _isKill;
    private readonly long _session = DesktopCacheService.SessionVersion;
    private readonly TextBox? _totpBox, _factorBox;
    private readonly ComboBox? _authMethodCombo;
    private readonly StackPanel? _mfaPanel;
    private readonly SkiaSlideToConfirmControl? _slideConfirm;
    private readonly Button _retry = new() { Content = "重新核对金库", Classes = { "ghost" }, IsVisible = false };
    private readonly TextBlock _errTxt = new() { FontSize = UiScale.Caption, Classes = { "muted" }, TextWrapping = TextWrapping.Wrap };
    private bool _vaultEnrolled, _mfaStatusLoaded, _isSubmitting, _closed;
    private bool Current => !_closed && _session == DesktopCacheService.SessionVersion;
    public bool Succeeded { get; private set; }
    public string ResultMessage { get; private set; } = "";

    public KillResumeDialog(PrismApiClient api, bool isKill)
    {
        _api = api;
        _isKill = isKill;
        Title = LocaleService.Tr(isKill ? "紧急停止" : "解除紧急停止");
        Width = 426;
        SizeToContent = SizeToContent.Height;
        CanResize = false;
        WindowStartupLocation = WindowStartupLocation.CenterOwner;
        SystemDecorations = SystemDecorations.None;
        Background = Brushes.Transparent;
        var stack = new StackPanel { Spacing = UiScale.Inset };
        var shell = new Border
        {
            Padding = new Thickness(22, 20), CornerRadius = UiScale.Dialog, BorderThickness = new Thickness(1),
            [!Border.BackgroundProperty] = UiFactory.DynRes("SurfacePopupGlassBrush"),
            [!Border.BorderBrushProperty] = UiFactory.DynRes("BorderSubtleBrush"), Child = stack,
        };
        var title = new TextBlock { Text = Title, FontSize = UiScale.Heading, FontWeight = FontWeight.SemiBold, VerticalAlignment = VerticalAlignment.Center };
        var close = new Button { Content = UiFactory.MakeIcon("IconClose", 12), Classes = { "icon-btn" }, Width = 28, Height = UiScale.DenseRow };
        close.Click += (_, _) => Close(false);
        var header = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), Children = { title, close } };
        Grid.SetColumn(close, 1);
        title.PointerPressed += (_, e) => { if (e.GetCurrentPoint(this).Properties.IsLeftButtonPressed) BeginMoveDrag(e); };
        stack.Children.Add(header);
        stack.Children.Add(new TextBlock
        {
            Text = isKill
                ? "将启用全局急停、封存金库，并尝试关闭量化及预测实盘。已有持仓不会自动平仓，请到各交易渠道核对挂单。"
                : "解除后，已配置的任务可能继续运行。请先核对挂单、持仓和执行模式。此操作不会重新授予实盘权限。",
            FontSize = UiScale.Body, TextWrapping = TextWrapping.Wrap, LineHeight = 21,
        });
        if (!isKill)
        {
            _authMethodCombo = UiFactory.MakeCombo([("金库主密码", "password"), ("恢复密钥", "recovery_key")], 152, 0);
            _totpBox = UiFactory.MakeInput("六位动态码", isPassword: true, mono: true);
            _totpBox.MaxLength = 6;
            _factorBox = UiFactory.MakeInput("输入金库主密码", isPassword: true);
            _authMethodCombo.SelectionChanged += (_, _) =>
            {
                ClearSecrets();
                _factorBox.Watermark = UiFactory.GetComboTag(_authMethodCombo, "password") == "recovery_key" ? "输入恢复密钥" : "输入金库主密码";
            };
            var input = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*"), ColumnSpacing = UiScale.Gap,
                Children = { _authMethodCombo, _factorBox } };
            Grid.SetColumn(_factorBox, 1);
            _mfaPanel = new StackPanel { Spacing = UiScale.Gap, IsVisible = false, Children = { input, _totpBox } };
            stack.Children.Add(_mfaPanel);
            _retry.Click += async (_, _) => await LoadVaultMfaStatusAsync();
        }
        stack.Children.Add(_errTxt);
        stack.Children.Add(_retry);
        if (isKill) _errTxt.Text = LocaleService.T("向右滑到底确认急停，途中松开取消。键盘按右方向键四次，再按回车。", "Slide to the end to stop. Release early to cancel. Keyboard: Right four times, then Enter.");
        _slideConfirm = isKill
            ? new SkiaSlideToConfirmControl(LocaleService.T("向右滑动确认急停", "Slide to stop"), "正在请求急停…", "#DD454F")
            : new SkiaSlideToConfirmControl("向右滑动解除急停", "正在核对…", "#397BE6") { IsEnabled = false };
        _slideConfirm.Confirmed += () => _ = ExecuteAsync();
        stack.Children.Add(_slideConfirm);
        Content = shell;
        NativeWindowChrome.ApplyWin11Acrylic(this);
        Opened += (_, _) =>
        {
            LocaleService.ApplyToTree(this);
            MotionEngine.PlayDialogIn(shell);
            if (!_isKill) _ = LoadVaultMfaStatusAsync();
        };
        Deactivated += (_, _) => { _slideConfirm?.Reset(); };
        Closing += (_, e) => { if (_isSubmitting && !Succeeded && Current) e.Cancel = true; };
        Closed += (_, _) => { _closed = true; ClearSecrets(); };
        KeyDown += (_, e) => { if (e.Key == Key.Escape) Close(false); };
    }

    private void ClearSecrets()
    {
        if (_totpBox != null) _totpBox.Text = "";
        if (_factorBox != null) _factorBox.Text = "";
    }

    private async Task LoadVaultMfaStatusAsync()
    {
        if (!Current || _isKill || _isSubmitting) return;
        _retry.IsVisible = _mfaPanel!.IsVisible = _mfaStatusLoaded = _slideConfirm!.IsEnabled = false;
        ClearSecrets();
        _errTxt.Text = "正在核对金库状态…";
        var res = await _api.GetAsync("/api/security/status", suppressAuthEvent: true, timeoutSec: 10);
        if (!Current) return;
        if (!res.Ok || res.FromCache || !MarketChannel.Confirmed(res.Data, "ok") ||
            !res.Data.GetObj("vault").TryProp("enrolled", out var flag) || flag.ValueKind is not (JsonValueKind.True or JsonValueKind.False))
        {
            _errTxt.Text = "无法确认金库状态，解除操作已停用。";
            _retry.IsVisible = true;
            return;
        }
        _vaultEnrolled = _mfaPanel.IsVisible = flag.GetBoolean();
        _mfaStatusLoaded = _slideConfirm.IsEnabled = true;
        _errTxt.Text = _vaultEnrolled ? "验证通过后也会解锁金库。请在安全环境下操作。" : "金库未启用。请确认风险已排除。";
    }

    private async Task ExecuteAsync()
    {
        if (_isSubmitting || !Current || !_isKill && !_mfaStatusLoaded) return;
        _isSubmitting = true;
        if (_slideConfirm != null) _slideConfirm.IsEnabled = false;
        if (_mfaPanel != null) _mfaPanel.IsEnabled = false;
        try
        {
            object payload = new { };
            if (!_isKill && _vaultEnrolled)
            {
                string otp = _totpBox!.Text?.Trim() ?? "";
                string factor = _factorBox!.Text ?? "";
                if (otp.Length != 6 || !otp.All(char.IsAsciiDigit) || string.IsNullOrWhiteSpace(factor))
                {
                    _errTxt.Text = "请填写六位动态码和所选验证信息。";
                    return;
                }
                payload = UiFactory.GetComboTag(_authMethodCombo!, "password") == "recovery_key"
                    ? new { totp_code = otp, auth_method = "recovery_key", recovery_key = factor.Trim() }
                    : new { totp_code = otp, auth_method = "password", master_password = factor };
                ClearSecrets();
            }
            _errTxt.Text = "等待服务端确认…";
            var res = await _api.PostAsync(_isKill ? "/api/kill" : "/api/resume", payload, timeoutSec: 20);
            if (!Current) return;
            var d = res.Data;
            bool stopped = MarketChannel.Confirmed(d, "kill_switch");
            bool resumed = d.TryProp("kill_switch", out var flag) && flag.ValueKind == JsonValueKind.False;
            bool acknowledged = res.Ok && MarketChannel.Confirmed(d, "ok");
            bool partial = _isKill && stopped && d.GetStr("code") == "DOWNGRADE_TO_PAPER_FAILED";
            if (!partial && !(acknowledged && (_isKill ? stopped : resumed)))
            {
                _errTxt.Text = d.GetStr("code") == "MFA_RESUME_REQUIRED" ? "验证未通过，请核对信息。多次失败会触发锁定。" :
                    "未核实操作结果。请先关闭窗口并刷新风控状态。";
                return;
            }
            var vault = d.GetObj("vault");
            string mode = !partial && d.GetStr("execution_mode") == "paper" ? "已切回模拟" : "降级未确认，请立即核对实盘权限";
            string seal = MarketChannel.Confirmed(vault, "sealed") ? "金库已封存" : "金库状态待核实";
            ResultMessage = _isKill ? $"急停已生效，{mode}。{seal}，请核对各渠道挂单。"
                : "急停标记已解除。请核对执行模式与引擎状态。";
            Succeeded = true;
            Close(true);
        }
        finally
        {
            _isSubmitting = false;
            if (Current)
            {
                if (_mfaPanel != null) _mfaPanel.IsEnabled = true;
                if (_slideConfirm != null) { _slideConfirm.Reset(); _slideConfirm.IsEnabled = _isKill || _mfaStatusLoaded; }
            }
        }
    }
}
