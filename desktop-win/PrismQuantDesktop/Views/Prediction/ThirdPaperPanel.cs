using System.Globalization;
using System.IO;
using System.Text.Json;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Layout;
using Avalonia.Media;
using Avalonia.Threading;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Views;

public sealed partial class PredictionView
{
    private readonly ThirdPaperPanel _third;
    private readonly StackPanel _venueTools;

    private bool SelectThird(string key)
    {
        bool show = key == "third";
        if (show == _third.IsVisible) return show;
        _contextVersion++;
        _pairVersion++;
        ResetAccess();
        _third.IsVisible = show;
        _venueTools.IsVisible = !show;
        _normal.IsVisible = !show && !_usingBinance;
        _binance.IsVisible = !show && _usingBinance;
        _tabs.Select(show ? key : _activeTab);
        _contractTabs.Select(show ? key : _contractPage.Content == _history ? "ledger" : "events");
        if (show) MotionEngine.PlayTabCrossFade(_third);
        else if (_usingBinance && _openMarkets.Count == 0) _ = ReloadContracts();
        return show;
    }
}

// 独立模拟盘只读取本机汇总，不依赖交易渠道或会话账本。
internal sealed class ThirdPaperPanel : UserControl
{
    private string _path = Path.Combine(DesktopPaths.DataRoot, "prediction-paper", "status.json");
    private readonly WorkstationHost _host;
    private readonly DispatcherTimer _timer = new() { Interval = TimeSpan.FromSeconds(15) };
    private readonly long _session = DesktopCacheService.SessionVersion;
    private int _revision;

    private sealed record Snapshot(int Version, string Model, string Mode, string State, string StatusText,
        string Source, string FeeNote, string LastAction, string LastEventUtc,
        DateTimeOffset StartUtc, DateTimeOffset EndUtc, DateTimeOffset UpdatedUtc,
        decimal Initial, decimal Cash, decimal Locked, decimal Net, decimal Fees,
        int Decisions, int Fills, int Settled, int Skipped, int Pending, int Errors);

    private static readonly JsonSerializerOptions Options = new()
    {
        PropertyNamingPolicy = JsonNamingPolicy.SnakeCaseLower, AllowDuplicateProperties = false,
        RespectRequiredConstructorParameters = true, RespectNullableAnnotations = true,
    };

    private static Snapshot Read(string path)
    {
        using var file = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.Read | FileShare.Delete);
        if (file.Length > 64 * 1024) throw new InvalidDataException();
        var s = JsonSerializer.Deserialize<Snapshot>(file, Options);
        if (s is not { Version: 1, Model: "third", Mode: "paper", State: "running" or "waiting" or "degraded" or "ended",
                Initial: 1000, Cash: >= 0, Locked: >= 0, Fees: >= 0, Decisions: >= 0, Fills: >= 0,
                Settled: >= 0, Pending: >= 0, Skipped: >= 0, Errors: >= 0 } || s.EndUtc <= s.StartUtc)
            throw new InvalidDataException();
        return s;
    }

    private static TextBlock Line() => new() { FontSize = UiScale.Body, TextWrapping = TextWrapping.Wrap };
    private readonly TextBlock _status = Line(), _reason = Line();
    private readonly TextBlock _cash = Line(), _net = Line(), _locked = Line(), _fees = Line(), _initial = Line();
    private readonly TextBlock _decisions = Line(), _fills = Line(), _settled = Line(), _pending = Line(), _skipped = Line(), _errors = Line();
    private readonly TextBlock _range = Line(), _updated = Line(), _event = Line(), _action = Line(), _source = Line(), _feeNote = Line();
    private readonly StackPanel _readings = new() { Spacing = UiScale.Gap, IsVisible = false };

    internal ThirdPaperPanel(WorkstationHost host)
    {
        _host = host;
        static Border Amount(string label, TextBlock value)
        {
            value.Classes.Add("mono");
            value.FontSize = UiScale.Value;
            value.FontWeight = FontWeight.SemiBold;
            return UiFactory.KpiGlassCard(label, value);
        }
        static Control Details(string title, bool numbers, params (string Label, TextBlock Value)[] items)
        {
            var rows = new StackPanel { Spacing = UiScale.Section, Margin = UiScale.PanelPadding };
            foreach (var (label, value) in items)
            {
                var name = new TextBlock { Text = label, FontSize = UiScale.Body, Classes = { "caption" } };
                if (numbers) value.Classes.Add("mono");
                value.TextAlignment = TextAlignment.Right;
                Grid.SetColumn(value, 1);
                rows.Children.Add(new Grid { ColumnDefinitions = new("Auto,*"), ColumnSpacing = UiScale.Group,
                    Children = { name, value } });
            }
            return UiFactory.BentoPane(title, rows);
        }
        _status.FontWeight = FontWeight.SemiBold;
        var header = UiFactory.BentoPane("币安预测  ·  V3 原始模型  ·  5 分钟  ·  90 天独立模拟", _status,
            new Border { Padding = UiScale.PanelPadding, Child = _reason });
        var counts = Details("模拟执行", true, ("信号决策", _decisions), ("模拟成交", _fills), ("已结算", _settled),
            ("待结算", _pending), ("未成交或放弃", _skipped), ("未能决策", _errors));
        var notes = Details("运行记录", false, ("观察期", _range), ("最近更新", _updated), ("最近事件", _event),
            ("最近处理", _action), ("行情来源", _source), ("费用口径", _feeNote));
        Grid.SetColumn(notes, 1);
        _readings.Children.Add(UiFactory.KpiStrip(Amount("现金 · 美元", _cash), Amount("累计净额 · 美元", _net),
            Amount("未结占用成本 · 美元", _locked), Amount("已结费用 · 美元", _fees), Amount("初始本金 · 美元", _initial)));
        _readings.Children.Add(new Grid { ColumnDefinitions = new("2*,3*"), ColumnSpacing = UiScale.Gap, Children = { counts, notes } });
        Content = new ScrollViewer { Content = new StackPanel { Spacing = UiScale.Gap, Children = { header, _readings } } };
        _timer.Tick += async (_, _) => await RefreshAsync();
        AttachedToVisualTree += (_, _) => { if (IsVisible) _ = RefreshAsync(); };
        DetachedFromVisualTree += (_, _) => Stop();
        PropertyChanged += (_, e) =>
        {
            if (e.Property != IsVisibleProperty) return;
            if (IsVisible) _ = RefreshAsync();
            else Stop();
        };
    }

    internal void Stop()
    {
        _timer.Stop();
        _revision++;
        _readings.IsVisible = false;
        _status.Text = _reason.Text = "";
        foreach (var value in new[] { _cash, _net, _locked, _fees, _initial, _decisions, _fills, _settled, _pending,
                     _skipped, _errors, _range, _updated, _event, _action, _source, _feeNote }) value.Text = "";
    }

    internal async Task RefreshAsync()
    {
        if (!IsEffectivelyVisible || TopLevel.GetTopLevel(this) == null || _host.PrivacyMasked || _session != DesktopCacheService.SessionVersion)
        {
            Stop();
            _status.Text = "已隐匿";
            return;
        }
        _timer.Start();
        int revision = ++_revision;
        Snapshot? snapshot = null;
        string issue = "状态文件无效，请核对独立模拟盘。";
        try { snapshot = await Task.Run(() => Read(_path)); }
        catch (Exception ex) when (ex is FileNotFoundException or DirectoryNotFoundException)
        { issue = "等待独立模拟盘首次写入状态。"; }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
        { issue = "暂时无法读取独立模拟盘状态。"; }
        catch (Exception ex) when (ex is JsonException or InvalidDataException) { }
        if (revision != _revision || _host.PrivacyMasked || _session != DesktopCacheService.SessionVersion) return;
        if (snapshot is not { } s)
        {
            _readings.IsVisible = false;
            _status.Text = "暂无数据";
            _status.Foreground = UiFactory.ResBrush("WarnBrush");
            _reason.Text = issue;
            return;
        }
        double age = (DateTimeOffset.UtcNow - s.UpdatedUtc).TotalSeconds;
        bool stale = s.State != "ended" && age > 150;
        _status.Text = age < -5 ? "更新时间异常" : stale ? "状态已过期" : s.State switch
        {
            "running" => "运行中", "waiting" => "等待中", "degraded" => "运行异常", _ => "已结束",
        };
        _status.Foreground = UiFactory.ResBrush(stale || age < -5 || s.State == "degraded" ? "WarnBrush" : "AccentBlueTextBrush");
        _reason.Text = stale ? "超过 150 秒未更新，以下仅为上次记录。" : s.StatusText;
        _cash.Text = s.Cash.ToString("N2", CultureInfo.InvariantCulture);
        _net.Text = s.Net.ToString("+0.0000;-0.0000;0.0000", CultureInfo.InvariantCulture);
        _locked.Text = s.Locked.ToString("N4", CultureInfo.InvariantCulture);
        _fees.Text = s.Fees.ToString("N4", CultureInfo.InvariantCulture);
        _initial.Text = s.Initial.ToString("N2", CultureInfo.InvariantCulture);
        _decisions.Text = s.Decisions.ToString();
        _fills.Text = s.Fills.ToString();
        _settled.Text = s.Settled.ToString();
        _pending.Text = s.Pending.ToString();
        _skipped.Text = s.Skipped.ToString();
        _errors.Text = s.Errors.ToString();
        _range.Text = $"{s.StartUtc.AtDisplayZone():yyyy-MM-dd HH:mm} — {s.EndUtc.AtDisplayZone():yyyy-MM-dd HH:mm}";
        _updated.Text = $"{s.UpdatedUtc.AtDisplayZone():yyyy-MM-dd HH:mm:ss}  ·  {DisplayClock.Label}时间";
        _event.Text = DisplayClock.Parse(s.LastEventUtc) is { } time ? $"{time.AtDisplayZone():yyyy-MM-dd HH:mm:ss}" : "暂无";
        _action.Text = s.LastAction.Length > 0 ? s.LastAction : "暂无";
        _source.Text = s.Source;
        _feeNote.Text = s.FeeNote;
        _readings.IsVisible = true;
    }
}
