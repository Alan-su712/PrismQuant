using System.Text.Json;
using Avalonia.Controls;
using Avalonia.Layout;
using Avalonia.Media;
using PrismQuantDesktop.Controls;
using PrismQuantDesktop.Dialogs;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop;

public sealed partial class MainWindow
{
    private bool _sessionPending;
    private bool WorkspaceBlocked => _isLocked || _sessionPending || Api.AuthRequired ||
        _host.PublicStreamsEnabled && _activeSession != DesktopCacheService.SessionVersion;
    private bool _checkingSession;
    private int _sessionAttempt;
    private long _activeSession;
    private TextBlock _connectionState = new() { Text = "正在核实连接" };
    private ActivityIndicator _connectionPulse = new();

    internal static bool SessionAllowed(JsonElement data) =>
        MarketChannel.Confirmed(data, "ok") && MarketChannel.Confirmed(data, "authenticated") &&
        data.TryProp("enabled", out var enabled) && enabled.ValueKind is JsonValueKind.True or JsonValueKind.False;

    private void ShowConnectionPage()
    {
        _sessionPending = true;
        _engineDrawer!.IsEnabled = false;
        _topSearchBox.IsEnabled = false;
        var panel = new StackPanel { Spacing = UiScale.Inset, HorizontalAlignment = HorizontalAlignment.Center, VerticalAlignment = VerticalAlignment.Center };
        _connectionPulse = new ActivityIndicator { Width = 72, Height = UiScale.Tab, HorizontalAlignment = HorizontalAlignment.Center };
        panel.Children.Add(_connectionPulse);
        var caption = new TextBlock { Text = BackendEndpointService.IsLocalManaged ? "本地引擎" : "远程引擎", Classes = { "muted" } };
        panel.Children.Add(caption);
        _connectionState = new TextBlock { Text = _connectionState.Text, FontSize = UiScale.Heading, FontWeight = FontWeight.SemiBold };
        panel.Children.Add(_connectionState);
        var actions = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Gap };
        var reconnect = new Button { Content = "重新连接", Classes = { "primary" } };
        reconnect.Click += async (_, _) => await VerifySessionAsync();
        actions.Children.Add(reconnect);
        var other = new Button { Content = "切换节点", Classes = { "ghost" } };
        other.Click += (_, _) =>
        {
            var items = BackendEndpointService.GetProfiles().Select(profile =>
                new ActionMenuItem(profile.Name, () => BackendEndpointService.SelectProfile(profile.Id))).ToList();
            UiFactory.ShowActionFlyout(other, items);
        };
        actions.Children.Add(other);
        panel.Children.Add(actions);
        _viewHost.Content = panel;
    }

    private void SuspendWorkspace()
    {
        _sessionAttempt++;
        _sessionPending = true;
        _pageVisit++;
        _pageWaiting = false;
        UpdateActivity();
        _checkingSession = false;
        _host.PublicStreamsEnabled = false;
        _sse.Stop();
        _warmup.Stop();
        _miniTicker?.Hide();
        _spotlight?.Close();
        _spotlight = null;
        _copilotWin?.EndSession();
        _copilotWin = null;
        foreach (var window in _tearOffWindows.Values.ToArray()) window.Close();
        foreach (var dialog in OwnedWindows.ToArray()) dialog.Close();
        CloseSearchDrop();
        _topSearchBox.Text = "";
        if (_notifOpen) CloseNotificationCenter();
        if (_navExpanded) SetNavDrawerOpen(false);
        _engineDrawer?.SetExpanded(false);
        _engineDrawer?.ClearDisplay();
        _toastTimer.Stop();
        _toastBorder.IsVisible = false;
        _toastText.Text = "";
        _viewHost.Content = null;
        foreach (var view in _views.Values.OfType<IDisposable>()) view.Dispose();
        _views.Clear();
        _viewLru.Clear();
        ClearTicker();
        ClearMarketQuotes();
        _host.ResetSources();
        DisplayClock.Select("");
    }

    internal string? StartupConnectionSection { get; set; }

    private async Task VerifySessionAsync()
    {
        if (_checkingSession || _isLocked || _forceExit) return;
        int attempt = ++_sessionAttempt;
        long version = DesktopCacheService.SessionVersion;
        bool Current() => attempt == _sessionAttempt && version == DesktopCacheService.SessionVersion && !_isLocked && !_forceExit;
        _checkingSession = true;
        _connectionPulse.IsVisible = true;
        try
        {
            var auth = await Api.GetAsync("/api/auth/status", suppressAuthEvent: true, timeoutSec: 6);
            if (!Current()) return;
            if (!auth.Ok || !SessionAllowed(auth.Data))
            {
                if (auth.StatusCode == 401 || auth.Ok && MarketChannel.Confirmed(auth.Data, "enabled"))
                {
                    await LockAndShowLoginWindowAsync(callLogout: false);
                    return;
                }
                _connectionState.Text = "暂时无法核实当前节点";
                return;
            }
            Api.AuthRequired = false;
            await SyncInitialVenueConfigAsync();
            if (!Current() || Api.AuthRequired) return;

            _activeSession = version;
            _sessionPending = false;
            _engineDrawer!.IsEnabled = true;
            _topSearchBox.IsEnabled = true;
            _host.PublicStreamsEnabled = true;
            _viewHost.Content = null;
            UpdateBackendBadge(true);
            RefreshNotificationCenterUi();
            Guardian.Start();
            _sse.Start();
            _warmup.StartOnce();
            var page = GetOrCreateView(_activeKey);
            _viewHost.Content = page;
            if (page is Control control) MotionEngine.PlayPageEntrance(control);
            if (StartupConnectionSection is "tradfi-broker" or "crypto-exchange" or "prediction")
            {
                var section = StartupConnectionSection;
                StartupConnectionSection = null;
                NavigateToSettingsSection(section);
            }
            if (TrayHostService.AutoShowMiniTicker) ToggleMiniTicker(true);
            await Task.WhenAll(RefreshAccountTickerAsync(), RefreshOnEntryAsync(), _engineDrawer.RefreshAsync(silent: true));
            if (!Current()) return;
            MemoryRazorService.MarkMilestone("HomeLiveSynced", flushToDisk: true);
            if (FirstRunDetector.LoadPreferences().Completed) _onboardingChecked = true;
            if (!_onboardingChecked && auth.Data.GetBool("should_show_onboarding"))
            {
                _onboardingChecked = true;
                _ = ShowOnboardingWizardAsync(0);
            }
        }
        finally
        {
            if (attempt == _sessionAttempt)
            {
                _checkingSession = false;
                _connectionPulse.IsVisible = false;
            }
        }
    }

    // 登录保护更新后旧视图仍绑定上一会话，核实新身份后再创建当前页面。
    internal async Task<bool> RefreshAfterSetupAsync(long previous, string endpoint)
    {
        bool SameSession() => !_isLocked && !_forceExit && !Api.AuthRequired && Api.BaseUrl == endpoint
            && DesktopCacheService.SessionVersion == previous + 1;
        if (!SameSession() || _activeSession != previous || _sessionPending) return false;
        await OnNodeChangedAsync();
        return SameSession() && !WorkspaceBlocked && _activeSession == previous + 1;
    }

    private async Task OnNodeChangedAsync()
    {
        if (_forceExit || _isLocked) return;
        SuspendWorkspace();
        _connectionState.Text = "正在核实当前会话";
        ShowConnectionPage();
        await VerifySessionAsync();
    }

    private async Task LockAndShowLoginWindowAsync(bool callLogout)
    {
        if (_isLocked || _forceExit) return;
        _isLocked = true;
        _setupPreview?.Close();
        Hide();
        SuspendWorkspace();
        if (callLogout)
            await Api.PostAsync("/api/auth/logout", suppressAuthEvent: true, timeoutSec: 8);
        else if (!Api.AuthRequired && _activeSession == DesktopCacheService.SessionVersion)
            DesktopCacheService.ClearSession();
        if (_forceExit) return;
        var portal = new LoginWindow(Api, _backendOnline, manualLock: callLogout);
        var done = new TaskCompletionSource<bool>(TaskCreationOptions.RunContinuationsAsynchronously);
        portal.Closed += (_, _) => done.TrySetResult(portal.Authenticated);
        portal.Show();
        if (!await done.Task)
        {
            ExitCompletely();
            return;
        }
        if (_forceExit) return;
        _isLocked = false;
        _bossStealthHidden = false;
        _connectionState.Text = "正在确认账户渠道";
        ShowConnectionPage();
        RestoreFromTray();
        await VerifySessionAsync();
    }
}
