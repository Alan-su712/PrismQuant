using System.Text.Json;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Input;
using Avalonia.Layout;
using Avalonia.Media;
using Avalonia.VisualTree;
using Microsoft.Win32;
using PrismQuantDesktop.Controls;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Dialogs;

public sealed class LoginWindow : Window
{
    private const string DesktopPrefRegPath = @"Software\PrismQuant\Desktop";
    private const string ConfigFileName = "desktop_prefs.json";
    private readonly PrismApiClient _api;
    private readonly BackendHostService? _backend;
    private readonly string _endpoint;
    private readonly TextBox _userBox = UiFactory.MakeInput("输入用户名");
    private readonly TextBox _passBox = UiFactory.MakeInput("输入密码", isPassword: true);
    private readonly Grid _factors = new() { ColumnDefinitions = new("Auto,*"), ColumnSpacing = UiScale.Inset };
    private readonly TextBox _code = UiFactory.MakeInput("六位动态码", isPassword: true);
    private readonly TextBox _confirm = UiFactory.MakeInput("确认新密码", isPassword: true);
    private readonly TextBlock _passwordLabel = new() { Text = "密码", FontWeight = FontWeight.Medium };
    private readonly Button _forgot = new()
    {
        Content = LocaleService.Tr("忘记密码"), [!ForegroundProperty] = UiFactory.DynRes("AccentBlueTextBrush"), Classes = { "ghost" }, HorizontalAlignment = HorizontalAlignment.Right,
        VerticalAlignment = VerticalAlignment.Center, IsVisible = false,
    };
    private bool _reset;
    private readonly CheckBox _rememberChk = new() { Content = "记住用户名", FontSize = UiScale.Body };
    private readonly Button _submitBtn = new()
    {
        Content = "登录", Classes = { "login-primary" }, Height = UiScale.Toolbar,
        FontSize = UiScale.Label, FontWeight = FontWeight.SemiBold, HorizontalAlignment = HorizontalAlignment.Stretch,
    };
    private readonly TextBlock _errTxt = new()
    {
        FontSize = UiScale.Caption, TextWrapping = TextWrapping.Wrap, IsVisible = false, MaxLines = 2,
        TextTrimming = TextTrimming.CharacterEllipsis, [!TextBlock.ForegroundProperty] = UiFactory.DynRes("LossBrush"),
    };
    private readonly TextBlock _title = new() { Text = "管理员登录", FontSize = UiScale.Title, FontWeight = FontWeight.SemiBold };
    private readonly TextBlock _statusTxt = new()
    {
        FontSize = UiScale.Body, TextWrapping = TextWrapping.Wrap, Classes = { "muted" },
    };
    private readonly StackPanel _fields = new() { Spacing = UiScale.Gap };
    private readonly ActivityIndicator _progress = new(onAccent: true)
    {
        IsVisible = false, HorizontalAlignment = HorizontalAlignment.Left, Margin = UiScale.FieldPadding,
    };
    private bool _loadingPrefs, _busy, _continueLocal, _closed;
    public bool Authenticated { get; private set; }

    private bool CanDrag(Visual? source)
    {
        for (var current = source; current != null; current = current.GetVisualParent())
        {
            if (current is Button or TextBox or Avalonia.Controls.Primitives.ScrollBar) return false;
            if (current == Content) return true;
        }
        return false;
    }

    public LoginWindow(PrismApiClient api, bool backendOnline, BackendHostService? backend = null, bool manualLock = false)
    {
        _api = api;
        _backend = backend;
        _endpoint = api.BaseUrl;
        Title = manualLock ? "PrismQuant · 窗口已锁定" : "PrismQuant · 登录";
        Width = 768;
        Height = 480;
        MinWidth = 320;
        MinHeight = 360;
        CanResize = true;
        WindowStartupLocation = WindowStartupLocation.CenterScreen;
        SystemDecorations = SystemDecorations.BorderOnly;
        ExtendClientAreaToDecorationsHint = true;
        ExtendClientAreaChromeHints = Avalonia.Platform.ExtendClientAreaChromeHints.NoChrome;
        // 锁屏始终遮住后面的工作区，普通登录沿用桌面材质。
        if (!manualLock)
            Opened += (_, _) => NativeWindowChrome.ApplyWin11Chrome(this, NativeWindowChrome.IsCurrentThemeDark, WorkstationTheme.Backdrop);

        var layout = new Grid
        {
            Background = UiFactory.ResBrush(manualLock ? "SurfaceDialogBrush" : "SurfaceBaseBrush"),
            ColumnDefinitions = new ColumnDefinitions("11*,13*"),
            RowDefinitions = new RowDefinitions("*,Auto"),
        };
        layout.AddHandler(PointerPressedEvent, (_, e) =>
        {
            if (e.Pointer.Type != PointerType.Mouse || !e.GetCurrentPoint(this).Properties.IsLeftButtonPressed ||
                !CanDrag(e.Source as Visual)) return;
            e.Handled = true;
            BeginMoveDrag(e);
        }, Avalonia.Interactivity.RoutingStrategies.Tunnel);
        var artwork = BrandPanel();
        Grid.SetRowSpan(artwork, 2);
        layout.Children.Add(artwork);
        var close = new Button
        {
            Content = UiFactory.MakeIcon("IconClose", UiScale.Inset), Classes = { "win-cap", "win-close" },
            Width = UiScale.Toolbar, Height = UiScale.Tab, VerticalAlignment = VerticalAlignment.Top,
            HorizontalAlignment = HorizontalAlignment.Right,
        };
        ToolTip.SetTip(close, "退出");
        close.Click += (_, _) => Close(false);

        var form = new StackPanel
        {
            MaxWidth = 320, Margin = new Thickness(UiScale.Group, UiScale.Large, UiScale.Group, UiScale.Gap),
            VerticalAlignment = VerticalAlignment.Center,
        };
        var compactBrand = new StackPanel
        {
            Orientation = Orientation.Horizontal, Spacing = UiScale.Gap, IsVisible = false,
            Margin = new Thickness(0, 0, 0, UiScale.Gap), IsHitTestVisible = false,
        };
        compactBrand.Children.Add(UiFactory.MakePrismLogo(UiScale.Large));
        compactBrand.Children.Add(BrandName(compact: true));
        form.Children.Add(compactBrand);
        form.Children.Add(_title);
        string name = BackendEndpointService.IsLocalManaged ? "本地引擎" : "远程引擎";
        var node = new TextBlock
        {
            Text = $"{name}    {BackendEndpointService.Host}:{BackendEndpointService.Port}", Classes = { "muted" },
            FontSize = UiScale.Body,
            TextTrimming = TextTrimming.CharacterEllipsis,
        };
        ToolTip.SetTip(node, node.Text);
        form.Children.Add(node);

        foreach (var field in new[] { _userBox, _passBox })
        {
            field.Height = UiScale.Toolbar;
            field.FontSize = UiScale.Label;
            field.CornerRadius = UiScale.Dialog;
            field.Padding = UiScale.FieldPadding;
            field.Classes.Add("login-field");
        }
        _passBox.Padding = new Thickness(UiScale.Inset, 0, UiScale.Toolbar, 0);
        _fields.Children.Add(new TextBlock { Text = "用户名", FontWeight = FontWeight.Medium });
        _fields.Children.Add(_userBox);
        _passwordLabel.Margin = new Thickness(0, UiScale.Gap, 0, 0);
        _fields.Children.Add(_passwordLabel);
        var secret = new Grid();
        secret.Children.Add(_passBox);
        var eye = new Button
        {
            Classes = { "icon-btn" },
            Width = UiScale.Tab, Height = UiScale.Tab, Padding = default, HorizontalAlignment = HorizontalAlignment.Right,
            VerticalAlignment = VerticalAlignment.Center, Margin = new Thickness(0, 0, UiScale.Unit, 0),
        };
        var closedEye = UiFactory.MakeIcon("IconEyeClosed", 18);
        var openEye = UiFactory.MakeIcon("IconEye", 18);
        void SetPasswordVisible(bool visible)
        {
            _passBox.PasswordChar = visible ? '\0' : '●';
            eye.Content = visible ? openEye : closedEye;
            var action = LocaleService.Tr(visible ? "隐藏密码" : "显示密码");
            ToolTip.SetTip(eye, action);
            Avalonia.Automation.AutomationProperties.SetName(eye, action);
        }
        SetPasswordVisible(false);
        eye.Click += (_, _) => SetPasswordVisible(_passBox.PasswordChar != '\0');
        Deactivated += (_, _) => SetPasswordVisible(false);
        secret.Children.Add(eye);
        _fields.Children.Add(secret);
        _rememberChk.Margin = new Thickness(0, UiScale.Unit, 0, UiScale.Gap);
        _code.MaxLength = 6;
        _code.IsVisible = false;
        _code.Height = UiScale.Tab;
        _code.VerticalAlignment = VerticalAlignment.Center;
        _code.Watermark = LocaleService.Tr("安全金库动态码");
        Avalonia.Automation.AutomationProperties.SetName(_code, LocaleService.Tr("安全金库动态码"));
        _confirm.MaxLength = 128;
        _confirm.IsVisible = false;
        _confirm.Watermark = LocaleService.Tr("确认新密码");
        Avalonia.Automation.AutomationProperties.SetName(_confirm, _confirm.Watermark);
        Grid.SetColumn(_forgot, 1);
        _factors.Children.Add(_rememberChk);
        _factors.Children.Add(_forgot);
        _forgot.Click += (_, _) =>
        {
            if (_busy) return;
            _reset = !_reset;
            _code.Text = _confirm.Text = _passBox.Text = "";
            SetPasswordVisible(false);
            _errTxt.IsVisible = false;
            _statusTxt.Text = "";
            _rememberChk.IsVisible = !_reset;
            _code.IsVisible = _confirm.IsVisible = _reset;
            if (_reset)
            {
                _fields.Children.Insert(_fields.Children.Count - 1, _confirm);
                _fields.Children.Insert(_fields.Children.Count - 1, _code);
            }
            else
            {
                _fields.Children.Remove(_confirm);
                _fields.Children.Remove(_code);
            }
            _title.Text = LocaleService.Tr(_reset ? "重置密码" : "管理员登录");
            _forgot.Content = LocaleService.Tr(_reset ? "返回登录" : "忘记密码");
            _passwordLabel.Text = LocaleService.Tr(_reset ? "新密码" : "密码");
            _passBox.Watermark = LocaleService.Tr(_reset ? "新密码" : "输入密码");
            node.Text = _reset ? LocaleService.Tr("重置后其他会话将退出") : $"{name}    {BackendEndpointService.Host}:{BackendEndpointService.Port}";
            compactBrand.IsVisible = !_reset && ClientSize.Width < UiScale.Compact;
            node.Margin = new Thickness(0, UiScale.Gap, 0, _reset || compactBrand.IsVisible ? UiScale.Gap : UiScale.Group);
            _passBox.Height = _userBox.Height = _reset ? UiScale.Tab : UiScale.Toolbar;
            _confirm.Height = UiScale.Tab;
            _fields.Spacing = _reset ? UiScale.Unit : UiScale.Gap;
            SetBusy(false);
            if (string.IsNullOrWhiteSpace(_userBox.Text)) _userBox.Focus();
            else _passBox.Focus();
        };
        _fields.Children.Add(_factors);
        form.Children.Add(_fields);
        var action = new Grid { Margin = new Thickness(0, UiScale.Inset, 0, UiScale.Gap) };
        action.Children.Add(_submitBtn);
        action.Children.Add(_progress);
        _statusTxt.Text = backendOnline ? "正在核实登录状态…" : "正在连接引擎…";
        var feedback = new Grid { MinHeight = UiScale.Tab };
        feedback.Children.Add(_statusTxt);
        feedback.Children.Add(_errTxt);
        form.Children.Add(action);
        form.Children.Add(feedback);

        var viewport = new ScrollViewer { Content = form, VerticalScrollBarVisibility = Avalonia.Controls.Primitives.ScrollBarVisibility.Auto };
        Grid.SetColumn(viewport, 1);
        Grid.SetColumn(close, 1);
        layout.Children.Add(viewport);
        layout.Children.Add(close);
        var copyright = new TextBlock
        {
            Text = $"© {DateTime.Now.Year} PRISM Studio 版权所有", FontSize = UiScale.Caption,
            Foreground = UiFactory.ResBrush("TextMutedBrush"), HorizontalAlignment = HorizontalAlignment.Center,
            Margin = new Thickness(0, 0, 0, UiScale.Section),
        };
        Grid.SetColumn(copyright, 1);
        Grid.SetRow(copyright, 1);
        layout.Children.Add(copyright);
        Content = layout;
        SizeChanged += (_, e) =>
        {
            bool compact = e.NewSize.Width < UiScale.Compact;
            compactBrand.IsVisible = compact && !_reset;
            node.Margin = new Thickness(0, UiScale.Gap, 0, compact || _reset ? UiScale.Gap : UiScale.Group);
            form.Margin = compact
                ? new Thickness(UiScale.Group, UiScale.Section, UiScale.Group, UiScale.Unit)
                : new Thickness(UiScale.Group, UiScale.Large, UiScale.Group, UiScale.Gap);
            artwork.IsVisible = !compact;
            layout.ColumnDefinitions[0].Width = compact ? new GridLength(0) : new GridLength(11, GridUnitType.Star);
        };
        LoadSavedUsername();
        _rememberChk.IsCheckedChanged += (_, _) =>
        {
            if (!_loadingPrefs && _rememberChk.IsChecked == false) SaveUsernamePref("");
        };
        _submitBtn.Click += async (_, _) => await SubmitLoginAsync();
        KeyDown += async (_, e) =>
        {
            if (e.Key == Key.Enter && e.Source is TextBox) { e.Handled = true; await SubmitLoginAsync(); }
            else if (e.Key == Key.Escape) Close(false);
        };
        Closed += (_, _) => { _closed = true; _confirm.Text = _code.Text = _passBox.Text = ""; };
        Opened += async (_, _) =>
        {
            MotionEngine.PlayDialogIn(form);
            MotionEngine.PlayDialogIn(artwork.Children[1]);
            var wave = new TranslateTransform();
            artwork.Children[0].RenderTransform = wave;
            _ = MotionEngine.Transition(artwork.Children[0], 780, p => wave.Y = 52 * (1 - p));
            if (string.IsNullOrWhiteSpace(_userBox.Text)) _userBox.Focus();
            else _passBox.Focus();
            SetBusy(true);
            try { await InspectConnectionAsync(manualLock); }
            finally { SetBusy(false); }
        };
    }

    private static StackPanel BrandName(bool compact)
    {
        var align = compact ? HorizontalAlignment.Left : HorizontalAlignment.Center;
        var brand = new StackPanel { Spacing = compact ? UiScale.Fine : UiScale.Unit };
        brand.Children.Add(new TextBlock
        {
            Text = "PrismQuant", FontSize = compact ? UiScale.Value : UiScale.Brand,
            FontWeight = FontWeight.SemiBold, HorizontalAlignment = align, Tag = "keep_locale",
            Foreground = compact ? UiFactory.ResBrush("TextPrimaryBrush") : Brushes.White,
        });
        brand.Children.Add(new TextBlock
        {
            Text = UiFactory.ProductLine, FontSize = compact ? UiScale.Caption : UiScale.Body,
            Foreground = compact ? UiFactory.ResBrush("TextSecondaryBrush") : new SolidColorBrush(Color.Parse("#BDD4EF")),
            HorizontalAlignment = align, Tag = "keep_locale",
        });
        return brand;
    }

    internal static Grid BrandArtwork()
    {
        var panel = new Grid
        {
            Background = new LinearGradientBrush
            {
                StartPoint = RelativePoint.TopLeft, EndPoint = RelativePoint.BottomRight,
                GradientStops =
                {
                    new GradientStop(Color.Parse("#081327"), 0),
                    new GradientStop(Color.Parse("#102750"), 0.64),
                    new GradientStop(Color.Parse("#153E87"), 1),
                },
            },
            ClipToBounds = true, IsHitTestVisible = false,
        };

        // 两组相交的等高线跟着画面缩放，贝塞尔曲线仅在创建窗口时构造。
        var lines = new Canvas { Width = 352, Height = 480 };
        for (int i = 0; i < 44; i++)
        {
            double t = i / 43.0;
            var wave = new StreamGeometry();
            using (var path = wave.Open())
            {
                path.BeginFigure(new Point(-4, 306 + 170 * t), false);
                path.CubicBezierTo(new Point(108, 244 + 224 * t), new Point(198, 535 - 224 * t),
                    new Point(356, 282 + 136 * t));
                path.EndFigure(false);
                path.BeginFigure(new Point(-4, 440 + 104 * t), false);
                path.CubicBezierTo(new Point(124, 422 - 185 * t), new Point(206, 222 + 300 * t),
                    new Point(356, 330 + 190 * t));
                path.EndFigure(false);
            }
            lines.Children.Add(new Avalonia.Controls.Shapes.Path
            {
                Data = wave, StrokeThickness = 0.8,
                Stroke = new SolidColorBrush(Color.FromArgb((byte)(142 - 98 * t), 86, 181, 255)),
            });
        }
        panel.Children.Add(new Viewbox { Child = lines, Stretch = Stretch.Fill });
        return panel;
    }

    private static Grid BrandPanel()
    {
        var panel = BrandArtwork();
        var brand = new StackPanel
        {
            VerticalAlignment = VerticalAlignment.Center, HorizontalAlignment = HorizontalAlignment.Center,
            Spacing = UiScale.Inset, Margin = new Thickness(0, 0, 0, UiScale.BrandIcon + UiScale.Section),
        };
        brand.Children.Add(UiFactory.MakePrismLogo(UiScale.BrandIcon));
        brand.Children.Add(BrandName(compact: false));
        panel.Children.Add(brand);
        return panel;
    }

    private void SetBusy(bool busy)
    {
        _busy = busy;
        _submitBtn.IsEnabled = !busy;
        _progress.IsVisible = busy;
        _submitBtn.Content = busy ? "正在连接…" : _continueLocal ? "继续进入" : _reset ? LocaleService.Tr("重置并登录") : "登录";
    }

    private bool SameNode => !_closed && _api.BaseUrl == _endpoint;

    private async Task<bool?> InspectConnectionAsync(bool manualLock)
    {
        if (!SameNode) return null;
        if (_backend != null)
        {
            var check = await _backend.EnsureReadyAsync();
            if (!SameNode) return null;
            if (!check.Ready) { _statusTxt.Text = "引擎尚未就绪，请稍后重试"; return null; }
        }
        var response = await _api.GetAsync("/api/auth/status", suppressAuthEvent: true, timeoutSec: 6);
        if (!SameNode) return null;
        if (!response.Ok || !MarketChannel.Confirmed(response.Data, "ok"))
        {
            _statusTxt.Text = "没有收到有效的登录状态，请重试";
            return null;
        }
        bool ready = MainWindow.SessionAllowed(response.Data);
        _continueLocal = manualLock && ready && !response.Data.GetBool("enabled");
        if (ready && !manualLock)
        {
            Complete();
            return null;
        }
        _fields.IsVisible = !_continueLocal;
        bool canReset = MarketChannel.Confirmed(response.Data, "enabled") && MarketChannel.Confirmed(response.Data, "totp_enrolled");
        _forgot.IsVisible = canReset || _reset;
        if (!_reset && MarketChannel.Confirmed(response.Data, "login_mfa_required"))
        {
            _statusTxt.Text = LocaleService.Tr("请先更新本地引擎");
            return null;
        }
        if (_reset && !canReset)
        {
            _code.Text = "";
            ShowError(LocaleService.Tr("动态码无效或已使用"));
            return null;
        }
        if (!_reset) _title.Text = _continueLocal ? "窗口已锁定" : "管理员登录";
        _statusTxt.Text = _continueLocal ? "此节点未设置登录密码，任何人都能继续进入。" : "";
        if (_continueLocal) _submitBtn.Focus();
        return _continueLocal ? false : MarketChannel.Confirmed(response.Data, "enabled") ? true : null;
    }

    private void Complete()
    {
        if (!SameNode) return;
        _api.AuthRequired = false;
        Authenticated = true;
        Close(true);
    }

    private async Task SubmitLoginAsync()
    {
        if (_busy || _closed) return;
        if (!SameNode) { ShowError("节点已切换，请关闭窗口并重新登录"); return; }
        string user = (_userBox.Text ?? "").Trim();
        if (!_continueLocal && (user.Length == 0 || string.IsNullOrEmpty(_passBox.Text)))
        {
            ShowError("请填写用户名和密码");
            return;
        }
        if (_reset && (_passBox.Text?.Length is < 6 or > 128 || _passBox.Text != _confirm.Text))
        {
            ShowError(LocaleService.Tr("新密码须为 6–128 位且两次一致"));
            return;
        }
        SetBusy(true);
        _submitBtn.Content = "正在验证…";
        _fields.IsEnabled = false;
        _errTxt.IsVisible = false;
        _statusTxt.IsVisible = true;
        try
        {
            bool curtain = _continueLocal;
            long version = DesktopCacheService.SessionVersion;
            bool? required = await InspectConnectionAsync(true);
            if (!SameNode || version != DesktopCacheService.SessionVersion) return;
            if (curtain)
            {
                if (required == false) Complete();
                return;
            }
            if (required != true) return;
            string code = _code.Text ?? "";
            if (_reset && (code.Length != 6 || !code.All(char.IsAsciiDigit)))
            {
                ShowError(LocaleService.Tr("请输入六位动态码"));
                return;
            }
            _code.Text = "";
            var result = _reset
                ? await _api.PostAsync("/api/auth/reset-totp", new { username = user, new_password = _passBox.Text, totp_code = code }, suppressAuthEvent: true, timeoutSec: 12)
                : await _api.PostAsync("/api/auth/login", new { username = user, password = _passBox.Text }, suppressAuthEvent: true, timeoutSec: 12);
            if (!SameNode) return;
            if (result.Ok && MarketChannel.Confirmed(result.Data, "ok") && MarketChannel.Confirmed(result.Data, "authenticated"))
            {
                SaveUsernamePref(user);
                Complete();
                return;
            }
            _passBox.Text = _confirm.Text = "";
            ShowError(result.StatusCode switch
            {
                403 when _reset => LocaleService.Tr("动态码无效或已使用"),
                400 when _reset => "登录未通过，请检查账户信息",
                429 => "尝试次数过多，请稍后再试",
                401 or 403 => "登录未通过，请检查账户信息",
                _ => "未取得登录确认，请检查引擎连接",
            });
        }
        catch (Exception)
        {
            if (!_closed) ShowError("连接登录服务失败，请重试");
        }
        finally
        {
            SetBusy(false);
            _fields.IsEnabled = true;
        }
    }

    private void ShowError(string msg)
    {
        _statusTxt.IsVisible = false;
        _errTxt.Text = LocaleService.TranslateError(msg);
        _errTxt.IsVisible = true;
        MotionEngine.PlayTabCrossFade(_errTxt);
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

}
