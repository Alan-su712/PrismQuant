using System.Text.Json;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Layout;
using Avalonia.Media;
using PrismQuantDesktop.Dialogs;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Controls;

internal sealed class VaultPane : Border, IDisposable
{
    private readonly WorkstationHost _host;
    private readonly long _session = DesktopCacheService.SessionVersion;
    private readonly TextBlock _title = new() { FontSize = UiScale.Label, FontWeight = FontWeight.SemiBold, VerticalAlignment = VerticalAlignment.Center };
    private readonly TextBlock _detail = new() { Classes = { "muted" }, FontSize = UiScale.Caption, TextWrapping = TextWrapping.Wrap };
    private readonly TextBox _password = UiFactory.MakeInput("金库主密码", isPassword: true);
    private readonly TextBox _otp = UiFactory.MakeInput("六位动态码", width: 113, isPassword: true);
    private readonly Button _unlock = new() { Content = "解锁", Classes = { "primary" } };
    private readonly Button _lock = new() { Content = "锁定并转模拟", Classes = { "danger" } };
    private readonly Grid _form = new() { ColumnDefinitions = new("*,Auto,Auto"), ColumnSpacing = UiScale.Unit };
    private int _version;
    private bool _busy, _disposed;
    private string _state = "--";
    internal string State => _state;
    internal string Description => _detail.Text ?? "";
    internal event Action<JsonElement>? Updated;

    public VaultPane(WorkstationHost host)
    {
        _host = host;
        Classes.Add("bento-pane");
        Padding = UiScale.PanelPadding;
        var badge = new Border
        {
            CornerRadius = UiScale.Pill, Width = UiScale.Field, Height = UiScale.Field,
            Background = ThemeInk.SurfaceSelectedBrush,
            Child = UiFactory.MakeIcon("IconKey", UiScale.ItemIcon, ThemeInk.AccentBlueTextBrush)
        };
        var info = new StackPanel { Spacing = UiScale.Unit, VerticalAlignment = VerticalAlignment.Center,
            Children = { _title, _detail } };
        var header = new Grid { ColumnDefinitions = new("Auto,*,Auto"), ColumnSpacing = UiScale.Inset,
            Children = { badge, info, _lock } };
        Grid.SetColumn(info, 1);
        Grid.SetColumn(_lock, 2);
        _lock.VerticalAlignment = VerticalAlignment.Center;
        _form.Children.Add(_password);
        _form.Children.Add(_otp);
        _form.Children.Add(_unlock);
        Grid.SetColumn(_otp, 1);
        Grid.SetColumn(_unlock, 2);
        Child = new StackPanel { Spacing = UiScale.Gap, Children = { header, _form } };
        _unlock.Click += async (_, _) => await ChangeAsync(false);
        _lock.Click += async (_, _) => await ChangeAsync(true);
        DetachedFromVisualTree += (_, _) => ResetInput();
        Apply(default);
    }

    private bool Current(int version) => !_disposed && version == _version && _session == DesktopCacheService.SessionVersion;
    private void Clear() => _password.Text = _otp.Text = "";
    internal void ResetInput()
    {
        _version++;
        Clear();
        UpdateButtons();
    }

    private void UpdateButtons()
    {
        bool active = !_host.PrivacyMasked && !_busy && Current(_version);
        _lock.IsVisible = _state == "已解锁" && !_host.PrivacyMasked;
        _lock.IsEnabled = active && _state == "已解锁";
        _form.IsVisible = _state == "已锁定" && !_host.PrivacyMasked;
        _unlock.IsEnabled = _form.IsEnabled = active && _form.IsVisible;
    }

    internal static string ReadState(JsonElement data)
    {
        if (!MarketChannel.Confirmed(data, "ok")) return "--";
        var vault = data.GetObj("vault");
        if (!vault.TryProp("enrolled", out var enrolled)) return "--";
        if (enrolled.ValueKind == JsonValueKind.False) return "未启用";
        if (enrolled.ValueKind != JsonValueKind.True || !vault.TryProp("sealed", out var flag) ||
            flag.ValueKind is not (JsonValueKind.True or JsonValueKind.False)) return "--";
        if (MarketChannel.Confirmed(vault, "emergency_locked")) return "紧急锁定";
        if (vault.GetDouble("lockout_until") > DateTimeOffset.UtcNow.ToUnixTimeSeconds()) return "暂时锁定";
        return flag.GetBoolean() ? "已锁定" : "已解锁";
    }

    internal void Apply(JsonElement data)
    {
        if (_busy || _disposed) return;
        _state = ReadState(data);
        _title.Text = $"密钥金库  ·  {_state}";
        _detail.Text = _state switch
        {
            "已解锁" => "锁定后切回模拟盘，关闭量化和预测市场实盘。已有委托和持仓仍需自行管理。",
            "已锁定" => "使用主密码和动态码解锁。有效期 24 小时，使用期间可自动续期。",
            "紧急锁定" => "请先核实急停原因，通过解除急停流程恢复。",
            "暂时锁定" => "验证暂时受限，请稍后刷新。",
            "未启用" => "尚未启用独立金库。",
            _ => "暂未核实金库状态。",
        };
        if (_state != "已锁定") Clear();
        UpdateButtons();
    }

    public async Task RefreshAsync()
    {
        if (_busy || !Current(_version)) return;
        int version = ++_version;
        var res = await _host.Api.GetAsync("/api/security/status");
        if (Current(version)) Apply(res.Ok ? res.Data : default);
    }

    private async Task ChangeAsync(bool seal)
    {
        if (_busy || !Current(_version) || _host.PrivacyMasked || !(seal ? _lock : _unlock).IsEnabled) return;
        if (!seal && (string.IsNullOrEmpty(_password.Text) || _otp.Text?.Trim() is not { Length: 6 } code || !code.All(char.IsAsciiDigit)))
        {
            _host.Notify("请输入金库主密码和六位动态码", true);
            return;
        }
        int version = ++_version;
        _busy = true;
        UpdateButtons();
        bool sent = false;
        JsonElement fresh = default;
        try
        {
            if (seal && !await PrismDialog.ShowConfirmAsync("锁定金库并切回模拟盘",
                "同时关闭量化实盘授权和预测市场实盘。此操作不会撤销已提交的委托，也不会平仓。", PrismDialogTone.Warning, "锁定并转模拟")) return;
            if (!Current(version)) return;
            var request = seal ? _host.Api.PostAsync("/api/security/seal")
                : _host.Api.PostAsync("/api/security/unseal", new
                {
                    master_password = _password.Text, totp_code = _otp.Text!.Trim(),
                    auth_method = "password", ttl_seconds = 86400,
                });
            Clear();
            sent = true;
            var result = await request;
            if (!Current(version)) return;
            var read = await _host.Api.GetAsync("/api/security/status");
            if (!Current(version)) return;
            fresh = read.Ok ? read.Data : default;
            var (message, verified) = Receipt(seal, result, fresh);
            _host.Notify(message, !verified);
        }
        finally
        {
            _busy = false;
            if (sent && !_disposed)
            {
                if (!Current(version)) fresh = default;
                Apply(fresh);
                Updated?.Invoke(fresh);
            }
            else UpdateButtons();
        }
    }

    internal static (string Message, bool Verified) Receipt(bool seal, ApiResult response, JsonElement status)
    {
        var data = response.Data;
        bool accepted = response.Ok && MarketChannel.Confirmed(data, "ok");
        if (seal)
        {
            bool locked = MarketChannel.Confirmed(data, "sealed");
            if (locked && data.GetStr("code") == "DOWNGRADE_TO_PAPER_FAILED")
                return ("金库已锁定，切回模拟盘失败。请立即核实实盘权限和已有委托。", false);
            if (locked && accepted && data.GetStr("execution_mode") == "paper" && ReadState(status) == "已锁定")
                return ("金库已锁定，已切回模拟盘", true);
            return ("未能确认锁定和降级结果，请核实金库与实盘权限。", false);
        }
        return accepted && ReadState(data) == "已解锁" && ReadState(status) == "已解锁"
            ? ("金库已解锁", true) : ("未能确认解锁，请检查金库状态与验证信息。", false);
    }

    internal static (string Message, bool Verified) Audit(ApiResult result)
    {
        if (!result.Ok || !MarketChannel.Confirmed(result.Data, "ok")) return ("审计校验未完成", false);
        var check = result.Data.GetObj("audit_chain").GetObj("verify");
        if (!MarketChannel.Confirmed(check, "valid")) return ("审计链未通过校验", false);
        if (check.GetDouble("entries_checked") is not double count || count <= 0 || count != Math.Truncate(count))
            return ("没有可核验的记录", false);
        return ($"审计链校验通过，共 {count:0} 条", true);
    }

    public void Dispose()
    {
        _disposed = true;
        ResetInput();
    }
}
