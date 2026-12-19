using System.IO;
using System.Text.Json;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Input;
using Avalonia.Layout;
using Avalonia.Media;
using Avalonia.Styling;
using Microsoft.Win32;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Dialogs;

/// <summary>
/// 独立双栏登录窗口（Skia 4K 原生渲染 · 三重持久化记住用户名 + 后端账号智能预填 · 本地管理员 / 安全金库 MFA）。
/// </summary>
public sealed class LoginWindow : Window
{
    private const string DesktopPrefRegPath = @"Software\PrismQuant\Desktop";
    private const string ConfigFileName = "desktop_prefs.json";

    private readonly PrismApiClient _api;
    private readonly BackendHostService? _backend;
    private readonly TextBox _userBox;
    private readonly TextBox _passBox;
    private readonly TextBox _totpBox;
    private readonly StackPanel _totpGroup;
    private readonly CheckBox _rememberChk;
    private readonly Button _submitBtn;
    private readonly TextBlock _errTxt;
    private readonly Button _tabLocal;
    private readonly Button _tabMfa;
    private readonly Border _tabLineLocal;
    private readonly Border _tabLineMfa;
    private readonly Avalonia.Controls.Shapes.Ellipse _statusDot;
    private readonly TextBlock _statusTxt;

    private bool _mfaMode;
    private bool _showPassword;
    private bool _loadingPrefs;
    private bool _busy;
    public bool Authenticated { get; private set; }

    public LoginWindow(PrismApiClient api, string backendStatus, bool backendOnline, BackendHostService? backend = null)
    {
        _api = api;
        _backend = backend;
        Title = LocaleService.T("PrismQuant 登录", "PrismQuant Sign In");
        Width = 720;
        Height = 460;
        CanResize = false;
        WindowStartupLocation = WindowStartupLocation.CenterScreen;
        SystemDecorations = SystemDecorations.BorderOnly;
        ExtendClientAreaToDecorationsHint = true;
        ExtendClientAreaChromeHints = Avalonia.Platform.ExtendClientAreaChromeHints.NoChrome;
        RequestedThemeVariant = ThemeVariant.Light;
        Background = Brushes.Transparent;

        var rootGrid = new Grid { ColumnDefinitions = new ColumnDefinitions("324,396") };

        // ─── 左栏：深邃极光三棱镜品牌区 ──────────────────────────────
        var leftBg = new LinearGradientBrush
        {
            StartPoint = new RelativePoint(0.2, 0.0, RelativeUnit.Relative),
            EndPoint = new RelativePoint(0.8, 1.0, RelativeUnit.Relative),
            GradientStops =
            {
                new GradientStop(Color.Parse("#080D18"), 0),
                new GradientStop(Color.Parse("#0E1A2E"), 0.52),
                new GradientStop(Color.Parse("#070B14"), 1),
            },
        };
        var leftPanel = new Grid { Background = leftBg };
        leftPanel.PointerPressed += (_, e) => { if (e.GetCurrentPoint(this).Properties.IsLeftButtonPressed) BeginMoveDrag(e); };

        var closeBtn = new Button
        {
            Content = UiFactory.MakeIcon("IconClose", 12, new SolidColorBrush(Color.Parse("#94A3B8"))),
            Background = Brushes.Transparent,
            BorderThickness = new Thickness(0),
            Width = 30,
            Height = 30,
            HorizontalAlignment = HorizontalAlignment.Left,
            VerticalAlignment = VerticalAlignment.Top,
            Margin = new Thickness(10, 10, 0, 0),
            Cursor = new Cursor(StandardCursorType.Hand),
        };
        closeBtn.Click += (_, _) => Close(false);

        var brandCenter = new StackPanel
        {
            HorizontalAlignment = HorizontalAlignment.Center,
            VerticalAlignment = VerticalAlignment.Center,
            Spacing = 10,
        };
        brandCenter.Children.Add(UiFactory.MakePrismLogo(68));
        brandCenter.Children.Add(new TextBlock
        {
            Text = "PrismQuant",
            FontSize = 25,
            FontWeight = FontWeight.Bold,
            Foreground = Brushes.White,
            HorizontalAlignment = HorizontalAlignment.Center,
        });
        brandCenter.Children.Add(new TextBlock
        {
            Text = "v0.40.0 Preview · Lumen OS 2.0",
            FontSize = 12,
            Foreground = new SolidColorBrush(Color.Parse("#64748B")),
            HorizontalAlignment = HorizontalAlignment.Center,
            Margin = new Thickness(0, -5, 0, 0),
        });

        var copyTxt = new TextBlock
        {
            Text = "© 2025-2026 Prism Studio · Alan Su (@Alan-su712)",
            FontSize = 10.5,
            Foreground = new SolidColorBrush(Color.Parse("#475569")),
            HorizontalAlignment = HorizontalAlignment.Center,
            VerticalAlignment = VerticalAlignment.Bottom,
            Margin = new Thickness(0, 0, 0, 18),
        };

        leftPanel.Children.Add(closeBtn);
        leftPanel.Children.Add(brandCenter);
        leftPanel.Children.Add(copyTxt);
        Grid.SetColumn(leftPanel, 0);

        // ─── 右栏：纯净白底登录区 ────────────────────────────────────
        var rightPanel = new Grid
        {
            Background = Brushes.White,
            RowDefinitions = new RowDefinitions("*,Auto"),
        };
        rightPanel.PointerPressed += (_, e) =>
        {
            if (e.Source == rightPanel && e.GetCurrentPoint(this).Properties.IsLeftButtonPressed)
                BeginMoveDrag(e);
        };

        var form = new StackPanel
        {
            Width = 296,
            HorizontalAlignment = HorizontalAlignment.Center,
            VerticalAlignment = VerticalAlignment.Center,
            Spacing = 11,
            Margin = new Thickness(0, 12, 0, 6),
        };

        form.Children.Add(new TextBlock
        {
            Text = LocaleService.T("登录", "Sign In"),
            FontSize = 21,
            FontWeight = FontWeight.Bold,
            Foreground = new SolidColorBrush(Color.Parse("#111827")),
            Margin = new Thickness(0, 0, 0, 2),
        });

        var tabRow = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 20, Margin = new Thickness(0, 0, 0, 2) };
        _tabLineLocal = new Border { Height = 2.5, CornerRadius = new CornerRadius(1.5), Background = new SolidColorBrush(Color.Parse("#111827")), Margin = new Thickness(6, 5, 6, 0) };
        _tabLineMfa = new Border { Height = 2.5, CornerRadius = new CornerRadius(1.5), Background = Brushes.Transparent, Margin = new Thickness(6, 5, 6, 0) };

        _tabLocal = MakeTabBtn(LocaleService.T("本地管理员", "Local Admin"), true, _tabLineLocal);
        _tabMfa = MakeTabBtn(LocaleService.T("安全金库 MFA", "Vault MFA"), false, _tabLineMfa);
        _tabLocal.Click += (_, _) => SetMfaMode(false);
        _tabMfa.Click += (_, _) => SetMfaMode(true);
        tabRow.Children.Add(_tabLocal);
        tabRow.Children.Add(_tabMfa);
        form.Children.Add(tabRow);

        _userBox = new TextBox
        {
            Watermark = LocaleService.T("管理员用户名", "Admin username"),
            Height = 38,
            FontSize = 13,
            Background = new SolidColorBrush(Color.Parse("#FFFFFF")),
            Foreground = new SolidColorBrush(Color.Parse("#111827")),
            BorderBrush = new SolidColorBrush(Color.Parse("#D1D5DB")),
            CornerRadius = new CornerRadius(8),
        };
        form.Children.Add(_userBox);

        var passGrid = new Grid();
        _passBox = new TextBox
        {
            Watermark = LocaleService.T("输入管理员密码", "Admin password"),
            PasswordChar = '●',
            Height = 38,
            FontSize = 13,
            Padding = new Thickness(11, 7, 38, 7),
            Background = new SolidColorBrush(Color.Parse("#FFFFFF")),
            Foreground = new SolidColorBrush(Color.Parse("#111827")),
            BorderBrush = new SolidColorBrush(Color.Parse("#D1D5DB")),
            CornerRadius = new CornerRadius(8),
        };
        var eyeBtn = new Button
        {
            Content = UiFactory.MakeIcon("IconEye", 15, new SolidColorBrush(Color.Parse("#6B7280"))),
            Background = Brushes.Transparent,
            BorderThickness = new Thickness(0),
            HorizontalAlignment = HorizontalAlignment.Right,
            VerticalAlignment = VerticalAlignment.Center,
            Margin = new Thickness(0, 0, 6, 0),
            Cursor = new Cursor(StandardCursorType.Hand),
        };
        eyeBtn.Click += (_, _) =>
        {
            _showPassword = !_showPassword;
            _passBox.PasswordChar = _showPassword ? '\0' : '●';
        };
        passGrid.Children.Add(_passBox);
        passGrid.Children.Add(eyeBtn);
        form.Children.Add(passGrid);

        _totpBox = new TextBox
        {
            Watermark = LocaleService.T("6 位动态验证码（TOTP）", "6-digit TOTP code"),
            Height = 36,
            FontSize = 13,
            Background = Brushes.White,
            Foreground = new SolidColorBrush(Color.Parse("#111827")),
            BorderBrush = new SolidColorBrush(Color.Parse("#D1D5DB")),
            CornerRadius = new CornerRadius(8),
        };
        _totpGroup = new StackPanel { IsVisible = false };
        _totpGroup.Children.Add(_totpBox);
        form.Children.Add(_totpGroup);

        var optRow = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
        _rememberChk = new CheckBox
        {
            Content = new TextBlock { Text = LocaleService.T("记住用户名", "Remember user"), FontSize = 12, Foreground = new SolidColorBrush(Color.Parse("#374151")) },
            IsChecked = true,
            VerticalAlignment = VerticalAlignment.Center,
        };
        _rememberChk.IsCheckedChanged += (_, _) =>
        {
            if (!_loadingPrefs) SaveUsernamePref((_userBox.Text ?? "").Trim());
        };
        var hintTxt = new TextBlock
        {
            Text = LocaleService.T("仅记住账号，不保存密码", "Username only"),
            FontSize = 11,
            Foreground = new SolidColorBrush(Color.Parse("#9CA3AF")),
            VerticalAlignment = VerticalAlignment.Center,
        };
        Grid.SetColumn(_rememberChk, 0);
        Grid.SetColumn(hintTxt, 1);
        optRow.Children.Add(_rememberChk);
        optRow.Children.Add(hintTxt);
        form.Children.Add(optRow);

        _errTxt = new TextBlock
        {
            FontSize = 11.5,
            Foreground = new SolidColorBrush(Color.Parse("#DC2626")),
            TextWrapping = TextWrapping.Wrap,
            IsVisible = false,
        };
        form.Children.Add(_errTxt);

        _submitBtn = new Button
        {
            Content = LocaleService.T("登  录", "Sign In"),
            Height = 38,
            FontSize = 13.5,
            FontWeight = FontWeight.SemiBold,
            Background = new SolidColorBrush(Color.Parse("#1677FF")),
            Foreground = Brushes.White,
            BorderThickness = new Thickness(0),
            CornerRadius = new CornerRadius(8),
            HorizontalAlignment = HorizontalAlignment.Stretch,
            HorizontalContentAlignment = HorizontalAlignment.Center,
            VerticalContentAlignment = VerticalAlignment.Center,
            Cursor = new Cursor(StandardCursorType.Hand),
        };
        _submitBtn.Click += async (_, _) => await SubmitLoginAsync();
        form.Children.Add(_submitBtn);

        var statusRow = new StackPanel
        {
            Orientation = Orientation.Horizontal,
            HorizontalAlignment = HorizontalAlignment.Center,
            VerticalAlignment = VerticalAlignment.Center,
            Spacing = 6,
            Margin = new Thickness(0, 4, 0, 14),
        };
        _statusDot = new Avalonia.Controls.Shapes.Ellipse
        {
            Width = 7,
            Height = 7,
            Fill = new SolidColorBrush(Color.Parse(backendOnline ? "#10B981" : "#F59E0B")),
            VerticalAlignment = VerticalAlignment.Center,
        };
        _statusTxt = new TextBlock
        {
            Text = backendStatus,
            FontSize = 11,
            Foreground = new SolidColorBrush(Color.Parse("#6B7280")),
            VerticalAlignment = VerticalAlignment.Center,
        };
        statusRow.Children.Add(_statusDot);
        statusRow.Children.Add(_statusTxt);

        Grid.SetRow(form, 0);
        Grid.SetRow(statusRow, 1);
        rightPanel.Children.Add(form);
        rightPanel.Children.Add(statusRow);
        Grid.SetColumn(rightPanel, 1);

        rootGrid.Children.Add(leftPanel);
        rootGrid.Children.Add(rightPanel);
        Content = rootGrid;

        LoadSavedUsername();
        KeyDown += async (_, e) =>
        {
            if (e.Key == Key.Enter) { e.Handled = true; await SubmitLoginAsync(); }
            else if (e.Key == Key.Escape) Close(false);
        };
        Opened += async (_, _) =>
        {
            if (string.IsNullOrWhiteSpace(_userBox.Text)) _userBox.Focus();
            else _passBox.Focus();

            // 若传入了托管引擎句柄，在登录窗打开的同时异步拉起并探活，避免主窗闪屏
            if (_backend != null)
            {
                var stBackend = await _backend.EnsureReadyAsync();
                _statusDot.Fill = new SolidColorBrush(Color.Parse(stBackend.Ready ? "#10B981" : "#EF4444"));
                _statusTxt.Text = stBackend.Ready
                    ? LocaleService.T($"引擎在线 · {stBackend.LaunchSource} ({stBackend.BaseUrl})", $"Engine Online · {stBackend.LaunchSource} ({stBackend.BaseUrl})")
                    : LocaleService.T($"未能连接引擎 ({stBackend.BaseUrl})，请检查环境或端点设置", $"Unable to reach engine ({stBackend.BaseUrl})");
                if (!stBackend.Ready) return;
            }

            try
            {
                var st = await _api.GetAsync("/api/auth/status", suppressAuthEvent: true);
                if (st.Ok)
                {
                    // 若后端处于免密模式，直接自动放行
                    if (!st.Data.GetBool("enabled") || st.Data.GetBool("authenticated"))
                    {
                        Authenticated = true;
                        Close(true);
                        return;
                    }
                    string srvUser = st.Data.GetStr("username");
                    if (_rememberChk.IsChecked == true && !string.IsNullOrWhiteSpace(srvUser) && string.IsNullOrWhiteSpace(_userBox.Text))
                    {
                        _userBox.Text = srvUser.Trim();
                        SaveUsernamePref(srvUser.Trim());
                        _passBox.Focus();
                    }
                }
            }
            catch { }
        };
    }

    private static Button MakeTabBtn(string text, bool active, Border underline)
    {
        var sp = new StackPanel();
        sp.Children.Add(new TextBlock
        {
            Text = text,
            FontSize = 13.5,
            FontWeight = active ? FontWeight.SemiBold : FontWeight.Normal,
            Foreground = new SolidColorBrush(Color.Parse(active ? "#111827" : "#6B7280")),
        });
        sp.Children.Add(underline);
        return new Button
        {
            Content = sp,
            Background = Brushes.Transparent,
            BorderThickness = new Thickness(0),
            Padding = new Thickness(0),
            Cursor = new Cursor(StandardCursorType.Hand),
        };
    }

    private void SetMfaMode(bool mfa)
    {
        _mfaMode = mfa;
        _totpGroup.IsVisible = mfa;
        _tabLineLocal.Background = mfa ? Brushes.Transparent : new SolidColorBrush(Color.Parse("#111827"));
        _tabLineMfa.Background = mfa ? new SolidColorBrush(Color.Parse("#111827")) : Brushes.Transparent;
        if (_tabLocal.Content is StackPanel spL && spL.Children[0] is TextBlock tbL)
        {
            tbL.FontWeight = mfa ? FontWeight.Normal : FontWeight.SemiBold;
            tbL.Foreground = new SolidColorBrush(Color.Parse(mfa ? "#6B7280" : "#111827"));
        }
        if (_tabMfa.Content is StackPanel spM && spM.Children[0] is TextBlock tbM)
        {
            tbM.FontWeight = mfa ? FontWeight.SemiBold : FontWeight.Normal;
            tbM.Foreground = new SolidColorBrush(Color.Parse(mfa ? "#111827" : "#6B7280"));
        }
    }

    private void LoadSavedUsername()
    {
        _loadingPrefs = true;
        try
        {
            string? rawJson = DesktopPaths.TryReadConfigText(ConfigFileName);
            if (!string.IsNullOrWhiteSpace(rawJson))
            {
                try
                {
                    using var doc = JsonDocument.Parse(rawJson);
                    var root = doc.RootElement;
                    bool rem = !root.TryGetProperty("remember_username", out var rp) || rp.ValueKind != JsonValueKind.False;
                    _rememberChk.IsChecked = rem;
                    if (rem && root.TryGetProperty("last_username", out var up) && up.ValueKind == JsonValueKind.String)
                    {
                        string u = (up.GetString() ?? "").Trim();
                        if (!string.IsNullOrEmpty(u))
                        {
                            _userBox.Text = u;
                            return;
                        }
                    }
                    if (!rem) return;
                }
                catch { }
            }

            try
            {
                using var key = Registry.CurrentUser.OpenSubKey(DesktopPrefRegPath, writable: false);
                if (key != null)
                {
                    bool rem = Convert.ToInt32(key.GetValue("RememberUsername") ?? 1) != 0;
                    _rememberChk.IsChecked = rem;
                    string saved = (key.GetValue("LastUsername") ?? key.GetValue("SavedUsername"))?.ToString()?.Trim() ?? "";
                    if (rem && !string.IsNullOrEmpty(saved))
                    {
                        _userBox.Text = saved;
                        return;
                    }
                    if (!rem) return;
                }
            }
            catch { }
        }
        finally
        {
            _loadingPrefs = false;
        }
    }

    private void SaveUsernamePref(string user)
    {
        bool rem = _rememberChk.IsChecked == true;
        string toSave = rem ? user.Trim() : "";
        DesktopPaths.WriteJsonAtomic(ConfigFileName, new { remember_username = rem, last_username = toSave }, indented: true);

        try
        {
            using var key = Registry.CurrentUser.CreateSubKey(DesktopPrefRegPath, writable: true);
            key?.SetValue("RememberUsername", rem ? 1 : 0, RegistryValueKind.DWord);
            key?.SetValue("LastUsername", toSave, RegistryValueKind.String);
            key?.SetValue("SavedUsername", toSave, RegistryValueKind.String);
        }
        catch { }
    }

    private async Task SubmitLoginAsync()
    {
        if (_busy) return;
        string user = (_userBox.Text ?? "").Trim();
        string pass = _passBox.Text ?? "";
        string totp = (_totpBox.Text ?? "").Trim();

        if (string.IsNullOrEmpty(user) || string.IsNullOrEmpty(pass))
        {
            ShowError(LocaleService.T("请输入管理员用户名与密码", "Please enter admin username and password"));
            return;
        }

        // 点击登录瞬间立刻持久化用户名，绝不丢失
        SaveUsernamePref(user);

        _busy = true;
        _submitBtn.IsEnabled = false;
        _submitBtn.Content = LocaleService.T("验证中…", "Signing in...");
        _errTxt.IsVisible = false;
        try
        {
            // 若点击登录时本地引擎尚未就绪，先用宽容超时探活，再互斥拉起，绝不误判已在线引擎
            if (!await BackendHostService.ProbeHealthAsync(2000))
            {
                if (_backend != null)
                {
                    _statusDot.Fill = new SolidColorBrush(Color.Parse("#F59E0B"));
                    _statusTxt.Text = LocaleService.T($"正在连接引擎 {BackendEndpointService.CurrentBaseUrl}…", $"Connecting engine {BackendEndpointService.CurrentBaseUrl}...");
                    var stBackend = await _backend.EnsureReadyAsync();
                    _statusDot.Fill = new SolidColorBrush(Color.Parse(stBackend.Ready ? "#10B981" : "#EF4444"));
                    _statusTxt.Text = stBackend.Ready
                        ? LocaleService.T($"引擎在线 · {stBackend.LaunchSource} ({stBackend.BaseUrl})", $"Engine Online · {LocaleService.Tr(stBackend.LaunchSource)} ({stBackend.BaseUrl})")
                        : LocaleService.T($"未能连接引擎 ({stBackend.BaseUrl})", $"Unable to reach engine ({stBackend.BaseUrl})");
                    if (!stBackend.Ready)
                    {
                        ShowError(string.IsNullOrWhiteSpace(stBackend.Message)
                            ? LocaleService.T($"量化引擎不可用 ({stBackend.BaseUrl})，请确认环境或远程节点状态", $"Engine unavailable ({stBackend.BaseUrl}). Please check local environment or remote endpoint.")
                            : stBackend.Message);
                        return;
                    }
                }
            }
            else
            {
                _statusDot.Fill = new SolidColorBrush(Color.Parse("#10B981"));
                _statusTxt.Text = LocaleService.T($"引擎在线 ({BackendEndpointService.CurrentBaseUrl})", $"Engine Online ({BackendEndpointService.CurrentBaseUrl})");
            }

            await _api.EnsureCsrfTokenAsync(forceRefresh: true);
            var res = await _api.PostAsync("/api/auth/login", new
            {
                username = user,
                password = pass,
                totp_code = _mfaMode ? totp : "",
            }, suppressAuthEvent: true);

            if (res.Ok && res.Data.GetBool(true, "ok", "authenticated"))
            {
                SaveUsernamePref(user);
                _api.AuthRequired = false;
                Authenticated = true;
                Close(true);
            }
            else
            {
                string msg = string.IsNullOrWhiteSpace(res.Error)
                    ? LocaleService.T($"用户名或密码错误 (HTTP {res.StatusCode})", $"Invalid username or password (HTTP {res.StatusCode})")
                    : LocaleService.TranslateError(res.Error);
                if (msg.Contains("totp", StringComparison.OrdinalIgnoreCase) || msg.Contains("动态码"))
                    SetMfaMode(true);
                ShowError(msg);
            }
        }
        catch (Exception ex)
        {
            ShowError(LocaleService.T("连接登录服务失败：", "Sign-in request failed: ") + LocaleService.TranslateError(ex.Message));
        }
        finally
        {
            _busy = false;
            _submitBtn.IsEnabled = true;
            _submitBtn.Content = LocaleService.T("登  录", "Sign In");
        }
    }

    private void ShowError(string msg)
    {
        _errTxt.Text = LocaleService.TranslateError(msg);
        _errTxt.IsVisible = true;
    }
}
