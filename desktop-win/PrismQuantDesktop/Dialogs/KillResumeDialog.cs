using System.Text.Json;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Input;
using Avalonia.Layout;
using Avalonia.Media;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Dialogs;

/// <summary>
/// 紧急停止 (/api/kill) 与解除急停 (/api/resume) 原生模态弹窗。
/// </summary>
public sealed class KillResumeDialog : Window
{
    private readonly PrismApiClient _api;
    private readonly bool _isKill;
    private readonly TextBox _noteBox;
    private readonly TextBox? _totpBox;
    private readonly TextBox? _factorBox;
    private readonly ComboBox? _authMethodCombo;
    private readonly StackPanel? _mfaPanel;
    private readonly PrismQuantDesktop.Controls.SkiaSlideToConfirmControl _slideConfirm;
    private readonly PrismQuantDesktop.Controls.SkiaHoldToConfirmButton _holdBtn;
    private readonly Button _actionBtn;
    private readonly TextBlock _errTxt;
    private bool _vaultEnrolled;
    private bool _mfaStatusLoaded;
    private bool _isSubmitting;
    public bool Succeeded { get; private set; }

    public KillResumeDialog(PrismApiClient api, bool isKill)
    {
        _api = api;
        _isKill = isKill;
        Title = isKill ? "确认立即紧急停止全部交易" : "确认解除紧急停止状态";
        Width = 440;
        SizeToContent = SizeToContent.Height;
        CanResize = false;
        WindowStartupLocation = WindowStartupLocation.CenterOwner;
        SystemDecorations = SystemDecorations.None;
        Background = Brushes.Transparent;

        string accentHex = isKill ? "#EF4444" : "#22C55E";
        var shell = new Border
        {
            CornerRadius = new CornerRadius(8),
            BorderThickness = new Thickness(0),
            Padding = new Thickness(22, 18),
        };
        shell.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfacePopupGlassBrush"));

        var stack = new StackPanel { Spacing = 14 };
        var hdr = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*,Auto") };
        var badge = new Border
        {
            Width = 32,
            Height = 32,
            CornerRadius = new CornerRadius(8),
            Background = new SolidColorBrush(Color.Parse(accentHex)) { Opacity = 0.16 },
            Child = UiFactory.MakeIcon(isKill ? "IconKill" : "IconShield", 17, new SolidColorBrush(Color.Parse(accentHex))),
            Margin = new Thickness(0, 0, 10, 0),
        };
        var titleTb = new TextBlock
        {
            Text = isKill ? "确认立即紧急停止全部交易？" : "确认解除紧急停止状态？",
            FontSize = 15,
            FontWeight = FontWeight.SemiBold,
            VerticalAlignment = VerticalAlignment.Center,
        };
        var closeBtn = new Button { Content = UiFactory.MakeIcon("IconClose", 12), Classes = { "icon-btn" }, Width = 28, Height = 28 };
        closeBtn.Click += (_, _) => Close(false);
        Grid.SetColumn(badge, 0);
        Grid.SetColumn(titleTb, 1);
        Grid.SetColumn(closeBtn, 2);
        hdr.Children.Add(badge);
        hdr.Children.Add(titleTb);
        hdr.Children.Add(closeBtn);
        hdr.PointerPressed += (_, e) => { if (e.GetCurrentPoint(this).Properties.IsLeftButtonPressed) BeginMoveDrag(e); };
        stack.Children.Add(hdr);

        var desc = new TextBlock
        {
            Text = isKill
                ? "触发后将立即撤消美股与加密全部未成交开仓挂单（保留保护性止损单），并冻结所有自动与手动新开仓。"
                : "解除紧急停止后，系统将恢复正常策略巡航与下单权限，请确认风险已排查完毕。",
            FontSize = 12.5,
            TextWrapping = TextWrapping.Wrap,
            LineHeight = 20,
        };
        desc.Bind(TextBlock.ForegroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("TextSecondaryBrush"));
        stack.Children.Add(desc);

        _noteBox = UiFactory.MakeInput(isKill ? "桌面端手动触发紧急停止" : "桌面端确认解除紧急停止");
        _noteBox.Text = isKill ? "桌面端手动触发紧急停止" : "桌面端确认解除紧急停止";
        stack.Children.Add(UiFactory.FieldGroup("操作备注（写入防篡改审计日志）", _noteBox, 0));

        if (!isKill)
        {
            _authMethodCombo = UiFactory.MakeCombo([("交易主密码 (password)", "password"), ("恢复密钥 .pqkey (recovery_key)", "recovery_key")], 260, 0);
            _totpBox = UiFactory.MakeInput("6 位 Authenticator 动态码", mono: true);
            _factorBox = UiFactory.MakeInput("输入金库主密码", isPassword: true);
            _authMethodCombo.SelectionChanged += (_, _) =>
            {
                string m = UiFactory.GetComboTag(_authMethodCombo, "password");
                _factorBox.Watermark = m == "recovery_key" ? "输入恢复密钥（.pqkey 内容）" : "输入金库主密码";
                _factorBox.PasswordChar = m == "recovery_key" ? '\0' : '•';
            };
            _mfaPanel = new StackPanel { Spacing = 10, IsVisible = false };
            _mfaPanel.Children.Add(UiFactory.FieldGroup("Authenticator 6 位动态码 (totp_code)", _totpBox, 0));
            _mfaPanel.Children.Add(UiFactory.FieldGroup("解封认证方式", _authMethodCombo, 0));
            _mfaPanel.Children.Add(UiFactory.FieldGroup("金库主密码 / 恢复密钥", _factorBox, 0));
            stack.Children.Add(_mfaPanel);
        }

        _errTxt = new TextBlock { FontSize = 11.5, Foreground = new SolidColorBrush(Color.Parse("#EF4444")), IsVisible = false, TextWrapping = TextWrapping.Wrap };
        stack.Children.Add(_errTxt);

        // LeiBox `liquid-glass-slide-to-confirm`：防误触液态玻璃滑动确认条（向右滑到底立即执行）
        _slideConfirm = new PrismQuantDesktop.Controls.SkiaSlideToConfirmControl(
            isKill ? "向右滑动滑块 → 立即触发紧急停止" : "向右滑动滑块 → 确认解除紧急停止",
            isKill ? "已触发紧急停止…" : "正在解除紧急停止…",
            accentHex);
        _slideConfirm.Confirmed += () => _ = ExecuteAsync();
        stack.Children.Add(_slideConfirm);

        var btns = new StackPanel { Orientation = Orientation.Horizontal, HorizontalAlignment = HorizontalAlignment.Right, Spacing = 8, VerticalAlignment = VerticalAlignment.Center };
        var cancelBtn = new Button { Content = "取消", Classes = { "ghost" }, MinWidth = 76 };
        cancelBtn.Click += (_, _) => Close(false);
        // DawnUI `07/hold-to-confirm`：按住按钮液态波浪上升蓄满确认（替代误触单击），提前松手弹性退潮
        _holdBtn = new PrismQuantDesktop.Controls.SkiaHoldToConfirmButton(
            isKill ? "长按 1 秒确认急停" : "长按 1 秒解除急停",
            isKill ? "液位蓄力中 · 请勿松手…" : "正在解锁 · 请勿松手…",
            isKill ? "✓ 已触发急停" : "✓ 已解除急停",
            accentHex);
        _holdBtn.Confirmed += () => _ = ExecuteAsync();
        _actionBtn = new Button { IsVisible = false };
        btns.Children.Add(cancelBtn);
        btns.Children.Add(_holdBtn);
        stack.Children.Add(btns);

        shell.Child = stack;
        Content = shell;

        Title = LocaleService.Tr(Title);
        LocaleService.ApplyToTree(this);
        Opened += (_, _) =>
        {
            NativeWindowChrome.ApplyWin11Acrylic(this);
            LocaleService.ApplyToTree(this);
            MotionEngine.PlayDialogIn(shell);
            if (!_isKill) _ = LoadVaultMfaStatusAsync();
        };
        KeyDown += (_, e) => { if (e.Key == Key.Escape) Close(false); };
    }

    private async Task LoadVaultMfaStatusAsync()
    {
        try
        {
            var res = await _api.GetAsync("/api/security/status", suppressAuthEvent: true, timeoutSec: 10);
            if (!res.Ok) return;
            var vault = res.Data.GetObj("vault");
            _vaultEnrolled = vault.ValueKind == JsonValueKind.Object
                ? vault.GetBool("enrolled")
                : res.Data.GetBool("enrolled");
            _mfaStatusLoaded = true;
            if (_mfaPanel != null) _mfaPanel.IsVisible = _vaultEnrolled;
        }
        catch (Exception ex)
        {
            _errTxt.Text = $"无法读取金库状态：{ex.Message}";
            _errTxt.IsVisible = true;
        }
    }

    private async Task ExecuteAsync()
    {
        if (_isSubmitting) return;
        _isSubmitting = true;
        _actionBtn.IsEnabled = false;
        _slideConfirm.IsEnabled = false;
        _holdBtn.IsEnabled = false;
        _errTxt.IsVisible = false;
        try
        {
            string route = _isKill ? "/api/kill" : "/api/resume";
            string note = (_noteBox.Text ?? "").Trim();
            object payload;
            if (_isKill)
            {
                payload = new { reason = note };
            }
            else
            {
                if (!_mfaStatusLoaded)
                    await LoadVaultMfaStatusAsync();
                if (_vaultEnrolled)
                {
                    string totpCode = (_totpBox?.Text ?? "").Trim();
                    string authMethod = UiFactory.GetComboTag(_authMethodCombo!, "password");
                    string factor = _factorBox?.Text ?? "";
                    if (string.IsNullOrEmpty(totpCode) || string.IsNullOrWhiteSpace(factor))
                    {
                        _errTxt.Text = "已启用安全金库：请输入 6 位 Authenticator 动态码以及主密码或恢复密钥。";
                        _errTxt.IsVisible = true;
                        return;
                    }
                    payload = authMethod == "recovery_key"
                        ? new { note, totp_code = totpCode, auth_method = "recovery_key", recovery_key = factor.Trim() }
                        : new { note, totp_code = totpCode, auth_method = "password", master_password = factor };
                }
                else
                {
                    payload = new { note, reason = note };
                }
            }
            var res = await _api.PostAsync(route, payload);
            if (res.Ok)
            {
                Succeeded = true;
                Close(true);
            }
            else
            {
                _errTxt.Text = string.IsNullOrWhiteSpace(res.Error) ? "操作失败" : res.Error;
                _errTxt.IsVisible = true;
            }
        }
        catch (Exception ex)
        {
            _errTxt.Text = ex.Message;
            _errTxt.IsVisible = true;
        }
        finally
        {
            _isSubmitting = false;
            _actionBtn.IsEnabled = true;
            _slideConfirm.IsEnabled = true;
            _holdBtn.IsEnabled = true;
        }
    }
}
