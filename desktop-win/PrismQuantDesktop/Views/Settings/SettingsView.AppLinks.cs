using System.Diagnostics;
using System.IO;
using System.Text.RegularExpressions;
using Avalonia.Automation;
using Avalonia.Controls;
using Avalonia.Platform.Storage;
using PrismQuantDesktop.Dialogs;
using PrismQuantDesktop.Services;
using static PrismQuantDesktop.Services.LocaleService;

namespace PrismQuantDesktop.Views;

public sealed partial class SettingsView
{
    private readonly TextBox _appSymbol = UiFactory.MakeInput("BTCUSDT / QQQ", UiScale.Navigation);
    private readonly TextBlock _connection = new() { TextWrapping = Avalonia.Media.TextWrapping.Wrap };
    private string? _toolPath;
    private string _lastAutoSymbol = "";
    private bool CanShare => Current && !_host.PrivacyMasked && _currentKey == "apps" && IsEffectivelyVisible;

    private void RefreshAppSymbol()
    {
        if (_host.PrivacyMasked || string.IsNullOrWhiteSpace(_appSymbol.Text) || _appSymbol.Text == _lastAutoSymbol)
        {
            _lastAutoSymbol = _host.PrivacyMasked ? "" : (_host.OwnerWindow as MainWindow)?.LastTradeSymbol ?? "";
            _appSymbol.Text = _lastAutoSymbol;
        }
        _panes["apps"].IsEnabled = !_host.PrivacyMasked;
        _connection.Text = _host.PrivacyMasked ? "" : Path.GetFileName(_toolPath);
    }

    private void BuildAppLinks(StackPanel page)
    {
        string title = T("标的代码", "Symbol");
        AutomationProperties.SetName(_appSymbol, title);
        _appSymbol.MaxLength = 32;
        page.Children.Add(UiFactory.SettingsCard("IconMarket", title,
            T("取自交易页，也可以直接输入。仅点击时发送代码。", "From the trade page or typed here. Only sent on click."), _appSymbol));
        page.Children.Add(AboutGroup(
            AboutRow("TradingView", () => Share("TradingView"), "IconCandles", "tradingview.com", true),
            AboutRow(T("雅虎财经", "Yahoo Finance"), () => Share("Yahoo Finance"), "IconGlobe", "finance.yahoo.com", true)));
        page.Children.Add(AboutGroup(
            AboutRow(T("选择本机研究工具", "Choose a local tool"), PickTool, "IconApps",
                T("仅本次会话有效。工具需支持将代码作为首个命令行参数。", "This session only. The tool must accept a symbol as its first argument.")),
            AboutRow(T("在研究工具中打开", "Open in tool"), () => Share(null), "IconExternal"),
            AboutRow(T("断开本机工具", "Disconnect tool"), () => { _toolPath = null; _connection.Text = ""; }, "IconClose")));
        page.Children.Add(_connection);
    }

    private async void PickTool()
    {
        if (!CanShare || TopLevel.GetTopLevel(this) is not { } top) return;
        try
        {
            var files = await top.StorageProvider.OpenFilePickerAsync(new FilePickerOpenOptions
            {
                Title = T("选择本机研究工具", "Choose a local tool"),
                FileTypeFilter = [new FilePickerFileType("Windows") { Patterns = ["*.exe"] }]
            });
            if (files.Count != 1) return;
            using var file = files[0];
            if (!CanShare) return;
            string? path = file.TryGetLocalPath();
            if (path == null || !Path.IsPathFullyQualified(path) || path.StartsWith(@"\\") ||
                !path.EndsWith(".exe", StringComparison.OrdinalIgnoreCase) || !File.Exists(path)
                || new DriveInfo(Path.GetPathRoot(path)!).DriveType != DriveType.Fixed)
                throw new IOException();
            _toolPath = path;
            _connection.Text = Path.GetFileName(path);
        }
        catch (Exception) { _host.Notify(T("未能选择本机应用", "Cannot select local app"), true); }
    }

    private async void Share(string? site)
    {
        if (!CanShare) return;
        string symbol = (_appSymbol.Text ?? "").Trim().ToUpperInvariant();
        if (!Regex.IsMatch(symbol, @"\A[A-Z0-9][A-Z0-9._-]{0,31}\z"))
        {
            _host.Notify(T("请输入有效的标的代码", "Enter a valid symbol"), true);
            return;
        }
        if (site != null)
        {
            OpenUrl(site == "TradingView" ? $"https://www.tradingview.com/chart/?symbol={symbol}"
                : $"https://finance.yahoo.com/quote/{symbol}/");
            return;
        }
        if (_toolPath is not { } path) { _host.Notify(T("请先选择本机研究工具", "Select a tool first")); return; }
        if (!await PrismDialog.ShowConfirmAsync(T("启动本机应用", "Launch local app"), $"{path}\n\n{symbol}",
            PrismDialogTone.Warning, T("打开并传入代码", "Open with symbol")) || !CanShare || path != _toolPath) return;
        try
        {
            using var process = Process.Start(ToolStart(path, symbol));
        }
        catch (Exception) { _host.Notify(T("未能打开本机工具", "Cannot open tool"), true); }
    }

    internal static ProcessStartInfo ToolStart(string path, string symbol)
    {
        var start = new ProcessStartInfo(path)
        {
            WorkingDirectory = Path.GetDirectoryName(path)!,
            UseShellExecute = false, ArgumentList = { symbol }
        };
        start.Environment.Clear();
        foreach (string name in new[] { "SystemRoot", "WINDIR", "TEMP", "TMP", "USERPROFILE", "LOCALAPPDATA", "APPDATA" })
            if (Environment.GetEnvironmentVariable(name) is { } value) start.Environment[name] = value;
        return start;
    }
}
