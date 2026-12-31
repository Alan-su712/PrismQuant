using Avalonia;
using Avalonia.Controls;
using Avalonia.Input;
using Avalonia.Layout;
using Avalonia.Media;
using Avalonia.Threading;
using Avalonia.VisualTree;
using PrismQuantDesktop.Controls;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Dialogs;

public sealed record FirstRunSetupResult(
    bool Completed,
    string Persona,
    string DefaultWorkspace,
    bool ThemeDark,
    string Language,
    bool BackendReady,
    bool Authenticated,
    string? ConnectionSection = null,
    string? Backdrop = null);

// 引导内只预览，最后一步才提交登录保护与启动偏好。
public sealed partial class FirstRunSetupWindow : Window
{
    private readonly PrismApiClient? _api;
    private bool Preview => _api == null;
    private readonly BackendHostService? _backend;
    private readonly EmbeddedEngineInfo _engineInfo;

    private readonly GuideFrame _guide;
    private readonly GuideSky _sky;
    private readonly Border _stepHost = new();
    private readonly Button _btnPrev;
    private readonly Button _btnNext;
    private readonly Button _btnSkip;

    // 引擎实时自检状态条
    private readonly Avalonia.Controls.Shapes.Ellipse _engDot;
    private readonly ActivityIndicator _connecting = new();
    private readonly TextBlock _engStatusTxt;
    private readonly Button _btnRetryEngine;

    // 交互选择态
    private const int Review = 6, Welcome = 7;
    private int _step;
    private readonly string _originalLanguage = LocaleService.CurrentLanguage;
    private string _backdrop = "acrylic";
    private string _font = FontManagerService.CurrentFontPreset;
    private static readonly (string Label, string Tag)[] Materials =
        [("纯色", "solid"), ("云母", "mica"), ("亚克力", "acrylic"), ("Apple Liquid Glass", "liquid")];
    private string _strategy = "all";
    private string _market = "tradfi-broker";
    private bool _connect;
    private static readonly (string Key, string Title, string Icon)[] Markets =
    [
        ("tradfi-broker", "美股与期权", "IconBank"), ("crypto-exchange", "加密市场", "IconCrypto"),
        ("prediction", "预测市场", "IconPrediction"),
    ];
    private static readonly (string Key, string Title, string Icon)[] Sources =
    [
        ("all", "全部", "IconBook"), ("builtin", "内置", "IconEngine"),
        ("custom", "自定义", "IconCode"), ("arena", "影子", "IconResearch"),
    ];
    private string _persona = "novice";          // novice | trader | engineer
    private string _defaultWorkspace = "market"; // market | engine | research
    private string StartPage => _market == "prediction" && _defaultWorkspace == "market" ? "prediction" : _defaultWorkspace;
    private bool _themeDark;
    private string _language = LocaleService.CurrentLanguage;
    private bool _enableAdminPass;
    private string _adminUser = "admin";
    private string _adminPass = string.Empty;
    private string _adminPassConfirm = string.Empty;
    private bool _backendReady;
    private bool _busy;
    private CancellationTokenSource? _probeCts;
    private bool _authenticated;
    private readonly TextBlock _errBanner;

    public FirstRunSetupResult? Result { get; private set; }

    public FirstRunSetupWindow(PrismApiClient? api, BackendHostService? backend, EmbeddedEngineInfo engineInfo)
    {
        _api = api;
        _backend = backend;
        _engineInfo = engineInfo;

        Title = "PrismQuant · 首次启动向导";
        WindowStartupLocation = WindowStartupLocation.CenterScreen;
        _themeDark = Application.Current?.ActualThemeVariant != Avalonia.Styling.ThemeVariant.Light;
        _engDot = new Avalonia.Controls.Shapes.Ellipse
        {
            IsVisible = false, Width = UiScale.Gap,
            Height = UiScale.Gap,
            Fill = UiFactory.ResBrush("WarnBrush"),
            VerticalAlignment = VerticalAlignment.Center,
        };
        _engStatusTxt = new TextBlock
        {
            Text = "正在检查本地引擎…",
            FontSize = UiScale.Caption,
            Foreground = UiFactory.ResBrush("TextSecondaryBrush"),
            VerticalAlignment = VerticalAlignment.Center,
        };
        _btnRetryEngine = new Button
        {
            Content = "重试",
            FontSize = UiScale.Caption,
            Padding = new Thickness(UiScale.Gap, UiScale.Fine),
            CornerRadius = UiScale.Medium,
            Background = UiFactory.ResBrush("SurfaceElevatedBrush"),
            Foreground = UiFactory.ResBrush("AccentBlueTextBrush"),
            BorderThickness = new Thickness(0),
            IsVisible = false,
            Cursor = new Cursor(StandardCursorType.Hand),
        };
        _btnRetryEngine.Click += (_, _) => StartEngineBootstrapProbe();

        var connection = new StackPanel
        {
            Orientation = Orientation.Horizontal, VerticalAlignment = VerticalAlignment.Center,
            Spacing = UiScale.Gap, Children = { _connecting, _engDot, _engStatusTxt, _btnRetryEngine },
        };
        _guide = new GuideFrame(this, ["界面语言", "外观", "运行模式", "策略库", "市场与连接", "登录保护", "确认与声明", "欢迎"],
            i => { if (i <= Review) RenderStep(i); }, connection);
        _sky = new GuideSky(this);
        _guide.Children.Insert(0, _sky);
        PreviewTheme();
        Content = _guide;
        _errBanner = _guide.Status;
        _errBanner.Background = (IBrush)Resources["SurfaceDialogBrush"]!;
        _errBanner.HorizontalAlignment = HorizontalAlignment.Left;
        _errBanner.Padding = new Thickness(UiScale.Gap, UiScale.Unit);
        _btnSkip = _guide.Skip;
        _btnSkip.Content = Preview ? "观看欢迎动画" : "暂用默认设置";
        _btnSkip.Click += (_, _) =>
        {
            if (_enableAdminPass || _busy) return;
            if (Preview) { RenderStep(Welcome); return; }
            _persona = "novice";
            _defaultWorkspace = "market";
            _strategy = "all";
            _market = Markets[0].Key;
            _connect = false;
            RenderStep(Review);
        };
        _btnPrev = _guide.Back;
        _btnPrev.Click += (_, _) => RenderStep(_step - 1);
        _btnNext = _guide.Next;
        _btnNext.Click += async (_, _) =>
        {
            if (_busy) return;
            if (_step == Welcome && Preview) Close();
            else if (_step == Welcome) await FinishOobeAsync();
            else if (_step != Review || ValidateLogin()) RenderStep(_step + 1);
        };

        Closing += (_, e) => { if (_busy && _step == 3) e.Cancel = true; };
        KeyDown += (_, e) => { if (e.Key == Key.Escape && !_busy) Close(); };
        Opened += (_, _) =>
        {
            RenderStep(0);
            StartEngineBootstrapProbe();
        };
        Closed += (_, _) =>
        {
            _adminPass = _adminPassConfirm = string.Empty;
            if (!Preview && Result == null)
            {
                if (_language != _originalLanguage) LocaleService.SetLanguage(_originalLanguage, persist: false);
            }
            try { _probeCts?.Cancel(); _probeCts?.Dispose(); } catch { }
        };
    }

    private void StartEngineBootstrapProbe()
    {
        if (Preview || _backend == null)
        {
            _connecting.IsVisible = false;
            _engStatusTxt.Text = _engineInfo.Summary;
            return;
        }
        try { _probeCts?.Cancel(); _probeCts?.Dispose(); } catch { }
        _probeCts = new CancellationTokenSource();
        var ct = _probeCts.Token;

        _connecting.IsVisible = true;
        _engDot.IsVisible = false;
        _engStatusTxt.Text = "正在连接本地引擎…";
        _btnRetryEngine.IsVisible = false;

        _ = Task.Run(async () =>
        {
            bool ready = await BackendHostService.ProbeHealthAsync(900);
            if (!ready && !ct.IsCancellationRequested)
            {
                var st = await _backend.EnsureFullStackReadyAsync(preferFullStack: true);
                ready = st.Ready;
            }
            if (ct.IsCancellationRequested) return;
            Dispatcher.UIThread.Post(() =>
            {
                if (ct.IsCancellationRequested) return;
                _connecting.IsVisible = false;
                _engDot.IsVisible = true;
                _backendReady = ready;
                if (ready)
                {
                    _engDot.Fill = UiFactory.ResBrush("GainBrush");
                    _engStatusTxt.Text = "本地引擎已连接";
                    _btnRetryEngine.IsVisible = false;
                }
                else
                {
                    _engDot.Fill = UiFactory.ResBrush("LossBrush");
                    _engStatusTxt.Text = "本地引擎尚未连接";
                    _btnRetryEngine.IsVisible = true;
                }
            });
        }, ct);
    }

    private void RenderStep(int idx)
    {
        if (_busy) return;
        if (Preview) LocaleService.RenderPreview(_language, () => ShowPage(idx));
        else ShowPage(idx);
    }

    private void ShowPage(int idx)
    {
        var origin = (_step == Welcome) != (idx == Welcome) ? _btnNext.TranslatePoint(default, _guide) : null;
        _step = Math.Clamp(idx, 0, Welcome);
        _btnNext.Content = _step switch
        {
            Review => "继续", Welcome when Preview => "开始使用", Welcome when _connect => "保存并打开连接设置", Welcome => "保存并开始使用", _ => "下一步",
        };
        _btnSkip.IsVisible = !_enableAdminPass && _step < Review;
        (string title, string intro, Control body, string? sample) = _step switch
        {
            0 => ("欢迎使用 PrismQuant", "选择语言", Languages(), null),
            1 => ("外观", "", Appearance(), null),
            2 => ("运行模式", "选择启动页面。交易权限保持不变。", Modes(), _persona),
            3 => ("策略库", "选择量化引擎默认显示的策略来源。仅筛选，不启用策略。", Strategies(), "engineer"),
            4 => ("市场与连接", "选择市场，查看可用的券商或交易平台。", MarketsPage(), null),
            5 => ("登录保护", "多人共用时，建议启用管理员密码。", Login(), null),
            Review => ("确认与声明", "", Summary(), null),
            _ => ("", "", new WelcomeInk(_themeDark), null),
        };
        _stepHost.Child = body;
        _guide.ShowStep(_step, title, intro, _stepHost, sample);
        _guide.UpdateLayout();
        LocaleService.ApplyToTree(_guide);
        if (origin is { } start && MotionEngine.Enabled)
        {
            _guide.UpdateLayout();
            var slide = new TranslateTransform();
            _btnNext.RenderTransform = slide;
            if (_btnNext.TranslatePoint(default, _guide) is { } end)
                _ = MotionEngine.Transition(_btnNext, 270, p =>
                {
                    slide.X = (start.X - end.X) * (1 - p);
                    slide.Y = (_step == Welcome ? UiScale.Inset : -UiScale.Inset) * (1 - p);
                });
        }
        ApplyPreviewBrushes();
    }

    // 复用窗口自己的调色板，替换引导中直接引用的共享画笔。再次切换只更新本窗口的画笔颜色。
    private void ApplyPreviewBrushes()
    {
        var local = new Dictionary<IBrush, IBrush>(ReferenceEqualityComparer.Instance);
        foreach (var key in Resources.Keys)
            if (Resources[key] is IBrush brush && Application.Current!.Resources[key] is IBrush shared)
                local[shared] = brush;
        foreach (var item in _guide.GetVisualDescendants().Prepend(_guide))
        {
            if (item is TextBlock text && text.Foreground is { } ink && local.TryGetValue(ink, out var color)) text.Foreground = color;
            if (item is Avalonia.Controls.Shapes.Shape shape && shape.Fill is { } fill && local.TryGetValue(fill, out var tint)) shape.Fill = tint;
            if (item is Panel panel && panel.Background is { } surface && local.TryGetValue(surface, out var bg)) panel.Background = bg;
            if (item is Border border && border.Name != "PART_Bg")
            {
                if (border.Background is { } b && local.TryGetValue(b, out var face)) border.Background = face;
                if (border.BorderBrush is { } edge && local.TryGetValue(edge, out var line)) border.BorderBrush = line;
            }
            if (item is Button button)
            {
                if (button.Foreground is { } f && local.TryGetValue(f, out var label)) button.Foreground = label;
                if (button.Background is { } b && local.TryGetValue(b, out var face)) button.Background = face;
                if (button.BorderBrush is { } edge && local.TryGetValue(edge, out var line)) button.BorderBrush = line;
            }
        }
    }

    private Control Languages()
    {
        var languages = new Grid { ColumnDefinitions = new ColumnDefinitions("*,*,*,*"), RowDefinitions = new RowDefinitions("*,*"),
            RowSpacing = UiScale.Inset, ColumnSpacing = UiScale.Inset, MaxWidth = UiScale.Compact };
        foreach (var language in LocaleService.SupportedLanguages)
        {
            var button = Choice(language.Code, language.NativeLabel, _language, () =>
            {
                _language = language.Code;
                if (!Preview) LocaleService.SetLanguage(_language, persist: false);
            }, mark: new TextBlock
            {
                Tag = "keep_locale", Text = language.ShortTag, TextAlignment = TextAlignment.Center, FontSize = UiScale.Title, FontWeight = FontWeight.SemiBold,
                Foreground = language.Code == _language ? ThemeInk.AccentBlueTextBrush : ThemeInk.TextSecondaryBrush,
            });
            Grid.SetColumn(button, languages.Children.Count % 4);
            Grid.SetRow(button, languages.Children.Count / 4);
            languages.Children.Add(button);
        }
        return languages;
    }

    private void PreviewTheme()
    {
        var material = NativeWindowChrome.ParseBackdrop(_backdrop);
        RequestedThemeVariant = _themeDark ? Avalonia.Styling.ThemeVariant.Dark : Avalonia.Styling.ThemeVariant.Light;
        WorkstationTheme.Fill(Resources, _themeDark, material);
        _sky.Apply(_themeDark, _backdrop == "liquid" ? WindowBackdropKind.Solid : material);
        // 渐变上的说明与字段名需要比纯色面板上的次要文字更高的对比度。
        foreach (var key in new[] { "TextSecondaryBrush", "TextMutedBrush" })
            if (Resources[key] is SolidColorBrush brush)
                brush.Color = Color.Parse(_themeDark ? WorkstationTheme.Text.Night : WorkstationTheme.Text.Day);
        if (material == WindowBackdropKind.Solid && Resources["SurfaceGroupBrush"] is SolidColorBrush group)
        {
            var c = group.Color;
            group.Color = Color.FromArgb(196, c.R, c.G, c.B);
        }
        NativeWindowChrome.ApplyWin11Chrome(this, _themeDark, material);
    }

    private Control Appearance()
    {
        var options = new Grid { ColumnDefinitions = new ColumnDefinitions("*,*"), ColumnSpacing = UiScale.Inset };
        foreach (bool dark in new[] { true, false })
        {
            IBrush Swatch(WorkstationTheme.Tone tone) => new SolidColorBrush(Color.Parse(dark ? tone.Night : tone.Day));
            var sample = new Border
            {
                Background = Swatch(WorkstationTheme.Card), Height = UiScale.Control, CornerRadius = UiScale.Small,
                Child = UiFactory.MakeIcon("IconCandles", UiScale.CompactControl, Swatch(WorkstationTheme.Accent)),
            };
            var button = Choice(dark ? "dark" : "light", dark ? "深色" : "浅色", _themeDark ? "dark" : "light",
                () => { _themeDark = dark; PreviewTheme(); }, mark: sample);
            Grid.SetColumn(button, options.Children.Count);
            options.Children.Add(button);
        }
        var materials = new Grid { ColumnDefinitions = new ColumnDefinitions("*,*,*,1.6*"), ColumnSpacing = UiScale.Inset };
        foreach (var (label, key) in Materials)
        {
            var button = Choice(key, label, _backdrop, () => { _backdrop = key; PreviewTheme(); });
            Grid.SetColumn(button, materials.Children.Count);
            materials.Children.Add(button);
        }
        var fonts = new Grid { ColumnDefinitions = new ColumnDefinitions("*,*,*,*,*"), ColumnSpacing = UiScale.Gap };
        foreach (var (label, key) in FontManagerService.Presets)
        {
            var family = FontManagerService.ResolveAvaloniaFontFamily(key);
            var button = Choice(key, label, _font, () =>
            {
                _font = key;
                FontFamily = family;
                Resources["FontUi"] = Resources["ContentControlThemeFontFamily"] = family;
            }, labelSize: UiScale.Caption, mark: new TextBlock
            {
                Text = "Aa", Tag = "keep_locale", FontFamily = family, FontSize = UiScale.Title, TextAlignment = TextAlignment.Center,
            });
            button.Padding = new Thickness(UiScale.Gap);
            Grid.SetColumn(button, fonts.Children.Count);
            fonts.Children.Add(button);
        }
        return new StackPanel
        {
            MaxWidth = UiScale.Compact, Spacing = UiScale.Inset,
            Children = { options, Field("窗口材质", materials), Field("界面字体", fonts),
                new TextBlock { Text = FontManagerService.Credits(_font), Tag = "keep_locale", FontSize = UiScale.Caption,
                    TextWrapping = TextWrapping.Wrap, TextAlignment = TextAlignment.Center } },
        };
    }

    private Control Modes()
    {
        Button Mode(string id, string workspace, string label, string detail) =>
            Choice(id, label, _persona, () => { _persona = id; _defaultWorkspace = workspace; }, detail);
        return new StackPanel
        {
            Spacing = UiScale.Gap,
            Children =
            {
                Mode("novice", "market", "入门引导", "用引导熟悉行情和模拟操作。"),
                Mode("trader", "market", "市场终端", "查看自选列表、走势和盘口。"),
                Mode("engineer", "engine", "量化引擎", "跟踪策略、委托与运行日志。"),
            },
        };
    }

    private Control Strategies()
    {
        var grid = new Grid { ColumnDefinitions = new ColumnDefinitions("*,*"), RowDefinitions = new RowDefinitions("*,*"),
            ColumnSpacing = UiScale.Gap, RowSpacing = UiScale.Gap };
        foreach (var (key, label, icon) in Sources)
        {
            var button = Choice(key, label, _strategy, () => _strategy = key, mark: UiFactory.MakeIcon(icon, UiScale.Group));
            Grid.SetColumn(button, grid.Children.Count % 2);
            Grid.SetRow(button, grid.Children.Count / 2);
            grid.Children.Add(button);
        }
        if (_strategy != "custom") return grid;
        return new StackPanel { Spacing = UiScale.Inset, Children = { grid, StrategyFile() } };
    }

    private Control MarketsPage()
    {
        var options = new Grid { ColumnDefinitions = new ColumnDefinitions("*,*,*"), ColumnSpacing = UiScale.Inset };
        foreach (var (key, title, icon) in Markets)
        {
            var button = Choice(key, title, _market, () => _market = key, mark: UiFactory.MakeIcon(icon, UiScale.Group));
            Grid.SetColumn(button, options.Children.Count);
            options.Children.Add(button);
        }
        var venues = _market switch
        {
            "tradfi-broker" => VenueBrandLogos.UsBrokers,
            "crypto-exchange" => VenueBrandLogos.CryptoExchanges,
            _ => VenueBrandLogos.PredictionVenues,
        };
        var list = new WrapPanel { ItemSpacing = UiScale.Section, LineSpacing = UiScale.Inset, HorizontalAlignment = HorizontalAlignment.Center };
        foreach (var venue in venues)
            list.Children.Add(new StackPanel
            {
                Orientation = Orientation.Horizontal, Spacing = UiScale.Gap,
                Children = { VenueBrandLogos.CreateBadge(venue, UiScale.Group), new TextBlock
                    { Tag = "keep_locale", Text = _language == "zh-CN" ? venue.NameCn : _language == "zh-TW" ? LocaleService.Tr(venue.NameCn) : venue.NameEn, VerticalAlignment = VerticalAlignment.Center } },
            });
        var connect = new ToggleSwitch { IsChecked = _connect, OnContent = "", OffContent = "" };
        Avalonia.Automation.AutomationProperties.SetName(connect, LocaleService.Tr("完成后打开连接设置"));
        connect.IsCheckedChanged += (_, _) => _connect = connect.IsChecked == true;
        return new StackPanel
        {
            Spacing = UiScale.Group, Children = { options, list, UiFactory.SettingsCard("IconKey", "完成后打开连接设置",
                "登录工作台后再配置账户。这里不会连接账户或授予交易权限。", connect) },
        };
    }

    private Control Login()
    {
        if (Preview) return UiFactory.SettingsCard("IconLock", "只读预览", "预览不会读取或更改登录设置。", new Border());
        var form = new StackPanel { Spacing = UiScale.Section, MaxWidth = UiScale.Compact };
        var chk = new CheckBox { IsChecked = _enableAdminPass, Content = "启用管理员密码" };
        chk.IsCheckedChanged += (_, _) =>
        {
            _enableAdminPass = chk.IsChecked == true;
            if (!_enableAdminPass) _adminPass = _adminPassConfirm = string.Empty;
            RenderStep(_step);
            if (_stepHost.Child is StackPanel panel) panel.Children.OfType<CheckBox>().First().Focus();
        };
        form.Children.Add(chk);
        if (_enableAdminPass)
        {
            var uBox = new TextBox { Text = _adminUser, Height = UiScale.Tab };
            uBox.TextChanged += (_, _) => _adminUser = uBox.Text ?? "admin";
            var pBox = new TextBox { Text = _adminPass, PasswordChar = '●', Watermark = "设置密码（至少 8 位）", Height = UiScale.Tab };
            pBox.TextChanged += (_, _) => _adminPass = pBox.Text ?? string.Empty;
            var p2Box = new TextBox { Text = _adminPassConfirm, PasswordChar = '●', Watermark = "确认密码", Height = UiScale.Tab };
            p2Box.TextChanged += (_, _) => _adminPassConfirm = p2Box.Text ?? string.Empty;
            form.Children.Add(Field("管理员用户名", uBox));
            var passwords = new Grid { ColumnDefinitions = new ColumnDefinitions("*,*"), ColumnSpacing = UiScale.Section };
            passwords.Children.Add(Field("密码", pBox));
            var confirm = Field("再次输入", p2Box);
            Grid.SetColumn(confirm, 1);
            passwords.Children.Add(confirm);
            form.Children.Add(passwords);
        }
        else form.Children.Add(new TextBlock
        {
            Text = "本次不设置管理员密码。登录要求由连接的引擎决定。",
            Classes = { "muted" }, TextWrapping = TextWrapping.Wrap,
        });
        return form;
    }

    private Control Summary()
    {
        var rows = new StackPanel { Spacing = UiScale.Unit };
        string page = StartPage switch { "prediction" => "预测市场", "engine" => "量化引擎", _ => "市场终端" };
        if (_persona == "novice") page = LocaleService.Tr(page) + " · " + LocaleService.Tr("入门引导");
        rows.Children.Add(MakeSummaryRow("运行引擎", _engineInfo.IsBundled ? $"{LocaleService.Tr("内置引擎")} · Python {_engineInfo.PythonVersion}" : LocaleService.Tr("本地引擎")));
        rows.Children.Add(MakeSummaryRow("外观与语言", $"{LocaleService.Tr(_themeDark ? "深色" : "浅色")} · {LocaleService.Tr(Materials.Single(x => x.Tag == _backdrop).Label)} · {LocaleService.GetLanguageNativeLabel(_language)}"));
        rows.Children.Add(MakeSummaryRow("界面字体", FontManagerService.Presets.Single(x => x.Tag == _font).Label));
        rows.Children.Add(MakeSummaryRow("启动页面", page));
        rows.Children.Add(MakeSummaryRow("策略库", Sources.Single(x => x.Key == _strategy).Title));
        rows.Children.Add(MakeSummaryRow("市场与连接", LocaleService.Tr(Markets.Single(x => x.Key == _market).Title) + " · " +
            LocaleService.Tr(_connect ? "完成后打开连接设置" : "暂不连接")));
        rows.Children.Add(MakeSummaryRow("管理员密码", _enableAdminPass ? "保存时启用" : "本次不设置"));
        var text = new StackPanel
        {
            Margin = new Thickness(0, 0, UiScale.Inset, 0), Spacing = UiScale.Inset, Children =
            {
                Description("项目声明", "PrismQuant 是本机运行的量化研究与交易工具。行情和账户服务由所选平台提供。"),
                Description("免责声明", "示例、回测和模拟结果不构成投资建议，也不保证未来收益。实盘可能损失全部本金，请独立评估风险。"),
            },
        };
        Grid.SetColumn(text, 1);
        return new Grid { ColumnDefinitions = new ColumnDefinitions("*,*"), ColumnSpacing = UiScale.Large, Children = { rows, text } };
    }

    // 两个向导都要等登录状态回读成功，才能进入下一步。
    internal static async Task<bool> EnableLoginAsync(PrismApiClient api, string name, string password, Func<bool> current)
    {
        string node = api.BaseUrl;
        long session = DesktopCacheService.SessionVersion;
        if (!current()) return false;
        await api.EnsureCsrfTokenAsync(forceRefresh: true);
        if (!current() || node != api.BaseUrl || session != DesktopCacheService.SessionVersion) return false;
        var result = await api.PostAsync("/api/auth/setup", new { enabled = true, username = name, display_name = name, password },
            suppressAuthEvent: true);
        bool Confirmed(ApiResult response) => node == api.BaseUrl && DesktopCacheService.SessionVersion == session + 1 &&
            response.Ok && !response.FromCache && ExecutionAuthorization.Flag(response.Data, "ok") == true &&
            ExecutionAuthorization.Flag(response.Data, "enabled") == true &&
            ExecutionAuthorization.Flag(response.Data, "authenticated") == true && response.Data.GetStr("username") == name;
        return Confirmed(result) && Confirmed(await api.GetAsync("/api/auth/status", suppressAuthEvent: true));
    }

    private bool ValidateLogin()
    {
        _errBanner.IsVisible = false;
        if (_enableAdminPass)
        {
            if (!_backendReady)
            {
                _errBanner.Text = "未能设置密码，请在上方重试连接引擎。";
                _errBanner.IsVisible = true;
                return false;
            }
            if (_adminPass.Length is < 8 or > 128)
            {
                _errBanner.Text = "管理员密码需要 8 至 128 位。";
                _errBanner.IsVisible = true;
                return false;
            }
            if (!string.Equals(_adminPass, _adminPassConfirm, StringComparison.Ordinal))
            {
                _errBanner.Text = "两次输入的管理员密码不一致，请核对。";
                _errBanner.IsVisible = true;
                return false;
            }
        }

        return true;
    }

    private async Task FinishOobeAsync()
    {
        if (_api == null || _busy || !ValidateLogin() || !IsVisible || _step != Welcome) return;
        _busy = true;
        _guide.SetBusy(true);

        try
        {
            if (_enableAdminPass)
            {
                string name = string.IsNullOrWhiteSpace(_adminUser) ? "admin" : _adminUser.Trim();
                if (!await EnableLoginAsync(_api, name, _adminPass, () => IsVisible) || !IsVisible)
                {
                    _errBanner.Text = "密码设置未获确认，请检查连接和账户状态。";
                    _errBanner.IsVisible = true;
                    return;
                }
                _authenticated = true;
            }

            if (_backendReady)
            {
                await _api.PostAsync("/api/onboarding/complete", new { completed = true }, suppressAuthEvent: true);
                if (!IsVisible) return;
            }

            // 只写入本地显示偏好，不把市场和策略筛选作为执行参数。
            LocaleService.SetLanguage(_language);
            if (_font != FontManagerService.CurrentFontPreset) FontManagerService.Apply(_font);
            var prefs = new OobePreferences
            {
                Completed = true,
                Persona = _persona,
                DefaultWorkspace = StartPage,
                StrategyFilter = _strategy,
                Market = _market,
                ThemeDark = _themeDark,
                Language = _language,
                CompletedAtUtc = DateTime.UtcNow.ToString("O"),
            };
            FirstRunDetector.SaveCompleted(prefs);

            Result = new FirstRunSetupResult(
                Completed: true,
                Persona: prefs.Persona,
                DefaultWorkspace: prefs.DefaultWorkspace,
                ThemeDark: prefs.ThemeDark,
                Language: prefs.Language,
                BackendReady: _backendReady,
                Authenticated: _authenticated,
                ConnectionSection: _connect ? _market : null,
                Backdrop: _backdrop);
            Close();
        }
        finally
        {
            _busy = false;
            _guide.SetBusy(false);
        }
    }

    private static StackPanel Field(string caption, Control input)
    {
        Avalonia.Automation.AutomationProperties.SetName(input, caption);
        return new StackPanel
        {
            Spacing = UiScale.Gap, Children = { new TextBlock { Text = caption, FontSize = UiScale.Caption }, input },
        };
    }

    private static StackPanel Description(string title, string text) => new()
    {
        Spacing = UiScale.Gap,
        Children =
        {
            new TextBlock { Text = title, FontSize = UiScale.Label, FontWeight = FontWeight.SemiBold },
            new TextBlock { Text = text, FontSize = UiScale.Body, TextWrapping = TextWrapping.Wrap, Classes = { "muted" } },
        },
    };

    private Button Choice(string id, string title, string selected, Action select, string? description = null, Control? mark = null, double labelSize = UiScale.Label)
    {
        var body = new StackPanel { Spacing = UiScale.Gap };
        if (mark != null) body.Children.Add(mark);
        if (description != null) body.Children.Add(Description(title, description));
        else body.Children.Add(new TextBlock { Text = title, TextAlignment = TextAlignment.Center, TextWrapping = TextWrapping.Wrap,
            FontWeight = FontWeight.Medium, FontSize = labelSize });
        var grid = new Grid { Children = { body } };
        if (id == selected)
            grid.Children.Add(new TextBlock { Text = "✓", Foreground = ThemeInk.AccentBlueTextBrush, FontWeight = FontWeight.SemiBold,
                HorizontalAlignment = HorizontalAlignment.Right, VerticalAlignment = mark is Border ? VerticalAlignment.Bottom : VerticalAlignment.Top, FontSize = UiScale.Label });
        var button = new Button
        {
            Content = grid, HorizontalAlignment = HorizontalAlignment.Stretch, VerticalAlignment = VerticalAlignment.Stretch,
            HorizontalContentAlignment = HorizontalAlignment.Stretch, Padding = UiScale.PanelPadding,
            BorderThickness = new Thickness(1), CornerRadius = UiScale.Medium,
            Tag = id, Background = UiFactory.ResBrush(id == selected ? "SurfaceSelectedBrush" : "SurfaceGroupBrush"),
            BorderBrush = Brushes.Transparent, FocusAdorner = null,
        };
        button.Classes.Add("guide-choice");
        if (id == selected) button.Classes.Add("selected");
        Avalonia.Automation.AutomationProperties.SetName(button, LocaleService.Tr(title) + (id == selected ? " · " + LocaleService.Tr("已选中") : ""));
        button.Click += (_, _) =>
        {
            if (id == selected || _busy) return;
            var navigation = button.Classes.Contains(":focus-visible") ? NavigationMethod.Tab : NavigationMethod.Pointer;
            select();
            RenderStep(_step);
            _stepHost.GetVisualDescendants().OfType<Button>().FirstOrDefault(b => b.Tag as string == id)?.Focus(navigation);
        };
        return button;
    }

    private static Grid MakeSummaryRow(string k, string v)
    {
        var g = new Grid { ColumnDefinitions = new ColumnDefinitions("*,1.5*"), ColumnSpacing = UiScale.Inset };
        g.Children.Add(new TextBlock { Text = k, TextWrapping = TextWrapping.Wrap, FontSize = UiScale.Body, Foreground = UiFactory.ResBrush("TextMutedBrush"), VerticalAlignment = VerticalAlignment.Top });
        var val = new TextBlock { Tag = k == "外观与语言" ? "keep_locale" : null, Text = v, FontSize = UiScale.Body, Foreground = UiFactory.ResBrush("TextPrimaryBrush"), TextWrapping = TextWrapping.Wrap };
        Grid.SetColumn(val, 1);
        g.Children.Add(val);
        return g;
    }
}
