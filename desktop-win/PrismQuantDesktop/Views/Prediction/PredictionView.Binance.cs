using System.Globalization;
using System.Text.Json;
using Avalonia;
using Avalonia.Controls;
using PrismQuantDesktop.Controls;
using Avalonia.Layout;
using Avalonia.Media;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Views;

internal sealed record PredictionSources(bool Binance, bool Paper)
{
    private const string FileName = "prediction_sources.json";
    internal static PredictionSources Read() => DesktopPaths.ReadJson<PredictionSources>(FileName) ?? new(false, false);
    internal void Save() => DesktopPaths.WriteJsonAtomic(FileName, this);
}

public sealed partial class PredictionView
{
    private readonly MarketChannelPicker _venueButton;
    private bool? _venueOverride;
    private readonly Control _normal, _binance;
    private PredictionSources _sources = new(false, false);
    private bool _usingBinance, _binancePaper;
    private int _venueVersion, _listVersion;
    private readonly SkiaMarketGrid _contracts = new();
    private List<JsonElement> _openMarkets = [];
    private readonly TextBlock _readAt = Note();
    private readonly TextBlock[] _up = [Note(), Note(), Note(), Note(), Note()];
    private readonly TextBlock[] _down = [Note(), Note(), Note(), Note(), Note()];
    private readonly Button _positive = Action("上涨", "seg"), _negative = Action("下跌", "seg");
    private readonly ContentControl _contractPage = new();
    private Control _pricing = null!, _history = null!;
    private bool _isUp = true;
    private JsonElement _otherDepth;
    private readonly TextBlock _contractTitle = Note(), _quoteQuality = Note(), _sessionLots = Note();
    private readonly TextBlock _eventCount = Value(), _sessionCash = Value(), _heldCount = Value(), _quoteSpread = Value();
    private readonly TextBox _contractSearch = UiFactory.MakeSearch("事件、品种或编号", UiScale.Navigation);
    private readonly List<string> _receipts = [];
    private readonly Dictionary<string, string> _lotLabels = [];

    private readonly Button _switchBinance = Action("切换到币安模拟", "primary");
    private readonly Button _switchPoly = Action("切换到 Polymarket 模拟", "primary");
    private readonly TextBlock _spreadDetail = Note(), _filterDetail = Note();
    private readonly Dictionary<(string Language, string Title), string> _translated = [];
    private Func<string[], string, Task<string[]>> _translateEvents = ChartFeed.TranslateTitles;

    private void SwitchPaper(bool binance)
    {
        if (_busy || !Current || _usingBinance != binance || _host.PrivacyMasked) return;
        var next = PredictionSources.Read() with { Paper = binance };
        next.Save();
        if (PredictionSources.Read() != next) { _host.Notify("未能保存模拟来源"); return; }
        _sources = next;
        _binancePaper = binance;
        _contextVersion++;
        SyncPaper();
        UpdateActions();
    }

    private void SyncPaper()
    {
        _switchBinance.IsVisible = !_binancePaper;
        _switchPoly.IsVisible = _binancePaper;
        _ticket.IsVisible = _binancePaper && _contracts.IsVisible;
        SessionSummary();
        if (_depth.ValueKind == JsonValueKind.Object && ValidDepth(_depth)) ShowBalance();
        _venueButton.SyncPrediction(_sources.Binance, _binancePaper, _venueOverride, selection =>
        {
            if (_busy) return;
            _venueOverride = selection;
            SelectVenue(selection ?? _sources.Binance);
        });
    }

    private readonly TextBlock _languageStatus = Note("按界面时区显示");

    private static string LocalQuestion(string title, string lang)
    {
        int index = lang switch { "zh-CN" => 0, "zh-TW" => 1, "ja-JP" => 2, "ko-KR" => 3, "de-DE" => 4, "fr-FR" => 5, "es-ES" => 6, _ => -1 };
        if (index < 0) return title;
        string Team(string name) => index == 0 ? name switch
        {
            "Ipswich Town FC" => "伊普斯维奇队", "Chelsea FC" => "切尔西", "Manchester United FC" => "曼联",
            "Sunderland AFC" => "桑德兰", "Arsenal FC" => "阿森纳", "Fulham FC" => "富勒姆",
            "AFC Bournemouth" => "伯恩茅斯", "Crystal Palace FC" => "水晶宫", "Newcastle United FC" => "纽卡斯尔联",
            "Nottingham Forest FC" => "诺丁汉森林", "Aston Villa FC" => "阿斯顿维拉", "Liverpool FC" => "利物浦",
            _ => name
        } : name;
        string Format(string[] forms, params object[] values) => string.Format(CultureInfo.InvariantCulture, forms[index], values);
        var m = System.Text.RegularExpressions.Regex.Match(title, @"^Will (.+) win on (\d{4}-\d{2}-\d{2})\?$");
        if (m.Success) return Format(["{0}会在{1}获胜吗？", "{0}會在{1}獲勝嗎？", "{0}は{1}に勝ちますか？", "{0} 승리 여부 · {1}", "Gewinnt {0} am {1}?", "Victoire de {0} le {1} ?", "¿Ganará {0} el {1}?"], Team(m.Groups[1].Value), m.Groups[2].Value);
        m = System.Text.RegularExpressions.Regex.Match(title, @"^(?:Will )?(.+?) vs\. (.+?)(?: end in a draw\?|: Both Teams to Score\??)$");
        if (m.Success) return Format(title.EndsWith("draw?", StringComparison.Ordinal)
            ? ["{0}与{1}会打平吗？", "{0}與{1}會打和嗎？", "{0} 対 {1} は引き分け？", "{0} 대 {1} 무승부?", "{0} gegen {1} unentschieden?", "Match nul entre {0} et {1} ?", "¿Empatarán {0} y {1}?"]
            : ["{0}与{1}都会进球吗？", "{0}與{1}都會進球嗎？", "{0} 対 {1} で両チームが得点？", "{0} 대 {1} 양 팀 득점?", "Treffen {0} und {1} beide?", "{0} et {1} marqueront-ils tous deux ?", "¿Marcarán {0} y {1}?"], Team(m.Groups[1].Value), Team(m.Groups[2].Value));
        m = System.Text.RegularExpressions.Regex.Match(title, @"^Will Satoshi move any Bitcoin (by|in) (.+)\?$");
        if (m.Success)
        {
            string date = m.Groups[2].Value;
            if (DateTime.TryParseExact(date, "MMMM d, yyyy", CultureInfo.InvariantCulture, DateTimeStyles.None, out var day))
                date = day.ToString("yyyy-MM-dd", CultureInfo.InvariantCulture);
            return Format(m.Groups[1].Value == "by"
                ? ["截至{0}，中本聪会转移比特币吗？", "截至{0}，中本聰會轉移比特幣嗎？", "{0}までにサトシがビットコインを移動？", "{0}까지 사토시가 비트코인을 옮길까요?", "Bewegt Satoshi bis {0} Bitcoin?", "Satoshi déplacera-t-il des bitcoins au plus tard le {0} ?", "¿Moverá Satoshi bitcoins para el {0}?"]
                : ["中本聪会在{0}年转移比特币吗？", "中本聰會在{0}年轉移比特幣嗎？", "{0}年にサトシがビットコインを移動？", "{0}년에 사토시가 비트코인을 옮길까요?", "Bewegt Satoshi im Jahr {0} Bitcoin?", "Satoshi déplacera-t-il des bitcoins en {0} ?", "¿Moverá Satoshi bitcoins en {0}?"], date);
        }
        return title;
    }

    private async Task TranslateMarkets(int version)
    {
        string lang = LocaleService.CurrentLanguage;
        _languageStatus.Text = LocaleService.Tr("按界面时区显示");
        if (LocaleService.IsEnglish) return;
        var titles = _openMarkets.Where(r => !r.GetBool("directional") || r.GetStr("symbol").Length == 0)
            .Select(r => r.GetStr("title")).Where(t => t.Length > 0 && !_translated.ContainsKey((lang, t))).Distinct().ToArray();
        foreach (string title in titles)
        {
            string text = LocalQuestion(title, lang);
            if (text != title) _translated[(lang, title)] = text;
        }
        FilterContracts();
        bool Active() => version == _listVersion && ActiveDepth(_venueVersion) && lang == LocaleService.CurrentLanguage;
        foreach (var batch in titles.Where(t => !_translated.ContainsKey((lang, t))).Chunk(8))
        {
            if (!Active()) return;
            try
            {
                var lines = await _translateEvents(batch, lang);
                if (!Active() || lines.Length != batch.Length) return;
                for (int i = 0; i < lines.Length; i++) _translated[(lang, batch[i])] = lines[i];
                _languageStatus.Text = LocaleService.T("部分标题由 Google 翻译", "Google Translate");
                FilterContracts();
            }
            catch (Exception ex)
            {
                if (!Active()) return;
                _languageStatus.Text = LocaleService.T("部分标题保留原文", "Some original titles");
                if (ex is not System.IO.InvalidDataException) return;
            }
        }
    }

    private string EventName(JsonElement row)
    {
        string original = row.GetStr("title");
        if (LocaleService.IsEnglish) return original;
        if (!row.GetBool("directional") || row.GetStr("symbol").Length == 0)
            return _translated.GetValueOrDefault((LocaleService.CurrentLanguage, original), original);
        string symbol = row.GetStr("symbol");
        string name = !LocaleService.IsDefaultChinese ? symbol : symbol switch { "BTCUSDT" => "比特币", "ETHUSDT" => "以太坊", "NVDA" or "NVDAUSDT" => "英伟达", _ => symbol };
        string Time(string key) => row.GetNum(key) is > 0 and < 253402300799000
            ? DateTimeOffset.FromUnixTimeMilliseconds((long)row.GetNum(key)).AtDisplayZone().ToString("MM-dd HH:mm") : "—";
        return $"{name} {LocaleService.Tr("涨跌")}  ·  {Time("start")} – {Time("end")}";
    }

    private readonly WorkspaceTabs _contractTabs;
    private readonly WorkspaceTabs _contractFilters;
    private string _contractFilter = "all";

    private void SelectContractTab(string key)
    {
        if (SelectThird(key)) return;
        _contractTabs.Select(key);
        _contractPage.Content = key == "ledger" ? _history : _pricing;
        MotionEngine.PlayTabCrossFade((Control)_contractPage.Content);
    }

    private void SelectContractFilter(string key)
    {
        _contractFilters.Select(_contractFilter = key);
        FilterContracts();
    }

    private void FilterContracts()
    {
        if (_openMarkets.Count == 0) return;
        string query = _contractSearch.Text?.Trim() ?? "";
        var rows = _openMarkets.Where(row =>
        {
            bool match = _contractFilter switch
            {
                "direction" => row.GetBool("directional"),
                "binary" => !row.GetBool("directional"),
                "held" => _heldContracts.Values.Any(x => x.GetStr("market") == row.GetStr("market")),
                _ => true
            };
            return match && $"{EventName(row)} {row.GetStr("title")} {row.GetStr("symbol")} {row.GetStr("market")}"
                .Contains(query, StringComparison.OrdinalIgnoreCase);
        }).ToList();
        _eventCount.Text = $"{rows.Count} / {_openMarkets.Count}";
        _filterDetail.Text = $"{LocaleService.Tr("涨跌")} {rows.Count(r => r.GetBool("directional"))}  ·  {LocaleService.Tr("是非")} {rows.Count(r => !r.GetBool("directional"))}";
        _contracts.EmptyText = "没有符合筛选条件的开放合约";
        _contracts.SetRows(rows, row =>
        {
            var chance = row.GetDouble("chance");
            return [EventName(row), Prob(chance), Prob(1 - chance), row.GetBool("directional") ? "涨跌" : "是非"];
        });
        var current = _selectedContract == null ? rows.FirstOrDefault() :
            rows.FirstOrDefault(row => _selectedContract == (row.GetStr("topic"), row.GetStr("market")));
        if (current.ValueKind != JsonValueKind.Object && !_binancePaper &&
            _openMarkets.Any(r => _selectedContract == (r.GetStr("topic"), r.GetStr("market"))))
            current = rows.FirstOrDefault();
        if (current.ValueKind == JsonValueKind.Object)
        {
            _contracts.Highlight(current);
            if (_selectedContract != (current.GetStr("topic"), current.GetStr("market")))
                _ = ReadContract(++_venueVersion);
            else if (_contractTitle.Text?.Length > 0) _contractTitle.Text = EventName(current);
            else if (_depth.ValueKind != JsonValueKind.Object && _contractTitle.Text?.Length == 0)
                _ = ReadContract(++_venueVersion);
        }
        else
        {
            _contracts.Highlight(null);
            _venueVersion++;
            _contractTitle.Text = "";
            ResetDepth("请选择列表中的开放合约");
        }
    }

    internal (string Source, string Evidence, double? Chance)? SelectedEvidence()
    {
        string Book(double? bid, double? ask) => bid is > 0 && ask is < 1 && ask > bid
            ? $"买一 {Prob(bid)}，卖一 {Prob(ask)}，价差 {(ask-bid)*100:F2} 个百分点，按卖一买入再按买一卖出，每份价差成本 {ask-bid:F4}（未计费）"
            : "缺少有效双边报价，价差不可判断";
        if (_usingBinance)
        {
            if (_contracts.SelectedItem is not JsonElement row) return null;
            var chance = row.GetDouble("chance");
            var book = _depth.ValueKind == JsonValueKind.Object && ValidDepth(_depth)
                ? Book(_depth.GetDouble("bid"), _depth.GetDouble("ask")) + $"，买卖量 {_depth.GetNum("bid_size")} / {_depth.GetNum("ask_size")} 份"
                : Book(null, null);
            var side = (_isUp ? _positive : _negative).Content;
            return ("币安预测", $"{EventName(row)} · {row.GetStr("title")}\n列表正向概率 {Prob(chance)} · {side}盘口  {book}", chance);
        }
        if (_selected is not { } ev) return null;
        var yes = _yesPreview is { Fresh: true } b ? Book(b.Bid, b.Ask) + $"，卖额 {b.AskUsd:N2} 美元" : Book(null, null);
        return ("Polymarket", $"{Title(ev.Row)} · {ev.Row.GetStr("end_date")}\n是概率 {Prob(ev.Market)}，模型 {Prob(ev.Model)} · 是盘口  {yes}", ev.Market);
    }

    private void SessionSummary()
    {
        _heldCount.Text = _host.PrivacyMasked ? "•••" : _lots.Count(x => x.Value > 0).ToString();
        _sessionCash.Text = _host.PrivacyMasked ? "•••" : _binancePaper ? $"{_cash:N2}" : "仅看盘";
        _sessionLots.Text = _host.PrivacyMasked ? "" : string.Join("\n", _lots.Where(x => x.Value > 0)
            .Select(x => $"{EventName(_heldContracts[x.Key])}  ·  {_lotLabels[x.Key]}  {x.Value} 份")
            .Concat(_receipts.Take(6)));
        if (_sessionLots.Text.Length == 0 && !_host.PrivacyMasked)
            _sessionLots.Text = _binancePaper ? "当前会话暂无持仓和成交" : "模拟来源为 Polymarket，币安仅看盘";
    }
    private readonly Avalonia.Controls.Shapes.Ellipse _probeDot = new() { Width = UiScale.Inset, Height = UiScale.Inset };
    private readonly TextBlock _probeLabel = Note("交易所接口 —"), _eventState = Note();
    private readonly StackPanel _ticket = new() { Spacing = UiScale.Gap };
    private readonly TextBlock _depthState = Note(), _balance = Note();
    private readonly Button _buy = Action("模拟买入", "primary"), _sell = Action("模拟卖出");
    private readonly TextBox _units = new() { Text = "1", Width = UiScale.Navigation };
    private JsonElement _depth;
    private (string Topic, string Market)? _selectedContract;
    private readonly Dictionary<string, decimal> _lots = [];
    private readonly Dictionary<string, JsonElement> _heldContracts = [];
    private readonly Dictionary<string, double> _consumed = [];
    private decimal _cash = 1000m;

    private Control BinancePanel()
    {
        _switchBinance.Click += (_, _) => SwitchPaper(true);
        _switchPoly.Click += (_, _) => SwitchPaper(false);
        _contracts.SetColumns(new("预测事件", 0, 3.55f), new("上涨 / 是", 0, 1.08f, GridColKind.Numeric),
            new("下跌 / 否", 0, 1.08f, GridColKind.Numeric), new("类型", 0, .8f, GridColKind.Badge));
        _contracts.SelectionChanged += item => _ = ReadContract(++_venueVersion);
        _positive.Click += (_, _) => Choose(true);
        _negative.Click += (_, _) => Choose(false);
        void Choose(bool up)
        {
            if (up == _isUp || _contracts.SelectedItem == null) return;
            _isUp = up;
            _ = ReadContract(++_venueVersion);
        }
        _buy.Click += (_, _) => Fill(true);
        _sell.Click += (_, _) => Fill(false);
        _contractSearch.TextChanged += (_, _) => FilterContracts();
        _contractTitle.FontWeight = FontWeight.SemiBold;
        _contractTitle.FontSize = UiScale.Label;
        foreach (var text in new[] { _contractTitle, _depthState, _balance, _quoteQuality, _sessionLots }) text.TextWrapping = TextWrapping.Wrap;
        _eventState.TextWrapping = TextWrapping.Wrap;
        _eventState.Margin = UiScale.PanelPadding;
        _eventState.HorizontalAlignment = HorizontalAlignment.Center;
        _ticket.Children.Add(Row(Note("份数"), _units));
        _ticket.Children.Add(Row(_buy, _sell));
        var review = Action("智能复核");
        review.Click += (_, _) => (_host.OwnerWindow as MainWindow)?.OpenResearchAssistant();
        var left = Observation(Row(Run("刷新事件", ReloadContracts), review), _contractFilters, _contractSearch,
            new Grid { Children = { _contracts, _eventState } }, _readAt, _languageStatus);
        var details = new StackPanel { Margin = UiScale.PanelPadding, Spacing = UiScale.Inset,
            Children = { _contractTitle, BookTable(_up, _down) } };
        var sides = new Grid { ColumnDefinitions = new ColumnDefinitions("*,*"), ColumnSpacing = UiScale.Gap,
            Children = { _positive, _negative } };
        Grid.SetColumn(_negative, 1);
        foreach (var button in new[] { _positive, _negative })
        {
            button.HorizontalAlignment = HorizontalAlignment.Stretch;
            button.MinHeight = UiScale.Field;
            button.FontSize = UiScale.Label;
        }
        var order = new StackPanel { Margin = UiScale.PanelPadding, Spacing = UiScale.Gap,
            Children = { sides, _depthState, _balance, _switchBinance, _ticket } };
        var analyze = Action("复核当前事件");
        analyze.Click += (_, _) => (_host.OwnerWindow as MainWindow)?.OpenResearchAssistant();
        var source = new StackPanel { Margin = UiScale.PanelPadding, Spacing = UiScale.Inset,
            Children = { _quoteQuality, analyze } };
        _pricing = PricingLayout(left, new ScrollViewer(), Run("刷新盘口", RefreshDepth), details, Note("币安预测"), order, source);
        _history = UiFactory.BentoPane("模拟持仓与成交", Note("币安预测 · 本次会话"), new ScrollViewer { Content = _sessionLots, Padding = UiScale.PanelPadding });
        _sessionLots.VerticalAlignment = VerticalAlignment.Top;
        _contractPage.Content = _pricing;
        var filters = UiFactory.KpiGlassCard("事件筛选", _eventCount, _filterDetail);
        var clear = Action("清除筛选");
        clear.Click += (_, _) => { SelectContractTab("events"); _contractSearch.Text = ""; SelectContractFilter("all"); };
        ((StackPanel)filters.Child!).Children.Add(clear);
        var spread = UiFactory.KpiGlassCard("买卖价差", _quoteSpread, _spreadDetail);
        ((StackPanel)spread.Child!).Children.Add(Run("刷新盘口", RefreshDepth));
        return UiFactory.MonitorLayout(_contractPage, filters,
            spread, UiFactory.KpiGlassCard("模拟可用 · USDT", _sessionCash),
            UiFactory.KpiGlassCard("持有合约", _heldCount));
    }

    private void SelectVenue(bool binance)
    {
        _listVersion++;
        _venueVersion++;
        if (_usingBinance != binance)
        {
            _contextVersion++;
            ResetAccess();
        }
        _usingBinance = binance;
        HomeView.DisplayLatency(_probeDot, _probeLabel, -1, true);
        if ((_venueOverride ?? _sources.Binance) != binance) _venueOverride = binance;
        SyncPaper();
        _normal.IsVisible = !binance && !_third.IsVisible;
        _binance.IsVisible = binance && !_third.IsVisible;
        _btnAutoToggle.IsVisible = !binance;
        _badgeClob.IsVisible = !binance && Bounds.Width >= UiScale.Wide + UiScale.Navigation;
        _tabs.IsVisible = !binance;
        _contractTabs.IsVisible = binance;
        StartPair();
        UpdateActions();
        if (binance && !_third.IsVisible) _ = ReloadContracts();
    }

    private bool ActiveDepth(int version) => _binance.IsVisible && _usingBinance && version == _venueVersion && Current &&
        _host.PublicStreamsEnabled && !_host.PrivacyMasked && IsEffectivelyVisible;

    private Task RefreshDepth() => _contracts.SelectedItem == null ? ReloadContracts() : ReadContract(++_venueVersion);

    private void BookLatency(long ms = -1)
    {
        HomeView.DisplayLatency(_probeDot, _probeLabel, ms, true);
        _probeLabel.Text = ms > 0 ? $"盘口往返 {ms} ms" : "盘口往返 —";
    }

    private void EmptyEvents(string message)
    {
        _contracts.IsVisible = _ticket.IsVisible = false;
        _readAt.Text = "";
        _eventState.IsVisible = true;
        _eventState.Text = message;
        _eventCount.Text = "—";
        _filterDetail.Text = "";
        _contractTitle.Text = "";
        SessionSummary();
        if (_host.PrivacyMasked) _heldCount.Text = _sessionCash.Text = "—";
        ResetDepth("等待可用的预测事件");
    }

    private static string DepthError(ApiResult result) => result.StatusCode switch
    {
        404 => "当前节点缺少币安预测接口（404）\n更新并重启看板服务后，点击「刷新事件」。",
        401 => "节点登录已失效，请重新登录。",
        403 => "当前节点拒绝访问预测盘口。",
        _ => result.Data.GetStr("code") switch
        {
            "NO_CREDENTIALS" => "缺少币安预测只读行情权限，请检查预测设置。",
            "CLOSED" => "合约已关闭，请刷新事件。",
            "UNVERIFIED" => "盘口已过期或合约信息不匹配。",
            "NO_DEPTH" => "暂无有效双边报价。",
            _ => "币安预测暂时不可用，请检查网络或稍后重试。"
        }
    };

    private async Task ReloadContracts()
    {
        _openMarkets.Clear();
        if (_translated.Count > 600) _translated.Clear();
        _contracts.Clear();
        int listVersion = ++_listVersion;
        int version = ++_venueVersion;
        EmptyEvents("连接不可用或隐私保护已开启");
        if (!ActiveDepth(version)) return;
        _eventState.Text = "正在读取币安预测事件…";
        var res = await _host.Api.GetAsync("/api/prediction/binance/depth", suppressAuthEvent: true, timeoutSec: 10);
        if (listVersion != _listVersion || !ActiveDepth(_venueVersion)) return;
        if (!res.Ok || res.FromCache || !MarketChannel.Confirmed(res.Data, "ok"))
        {
            EmptyEvents(DepthError(res));
            return;
        }
        _openMarkets = res.Data.GetArr("markets").DistinctBy(r => (r.GetStr("topic"), r.GetStr("market"))).ToList();
        if (_openMarkets.Count == 0) { EmptyEvents("当前没有开放的币安预测合约"); return; }
        _readAt.Text = $"上次刷新  {DateTimeOffset.Now.AtDisplayZone():MM-dd HH:mm:ss}";
        _eventState.IsVisible = false;
        _contracts.IsVisible = true;
        _ticket.IsVisible = _binancePaper;
        FilterContracts();
        _ = TranslateMarkets(listVersion);
    }

    private void WriteDepth(bool positive, JsonElement quote)
    {
        var cells = positive ? _up : _down;
        bool valid = quote.ValueKind == JsonValueKind.Object && ValidDepth(quote);
        cells[2].Text = valid ? Prob(quote.GetDouble("bid")) : "—";
        cells[3].Text = valid ? Prob(quote.GetDouble("ask")) : "—";
        cells[4].Text = valid ? (quote.GetNum("ask") * quote.GetNum("ask_size")).ToString("N2") : "—";
    }

    private void ResetDepth(string message)
    {
        if (_usingBinance) BookLatency();
        _depth = _otherDepth = default;
        WriteDepth(true, default);
        WriteDepth(false, default);
        if (_contracts.SelectedItem == null)
        {
            _up[1].Text = _down[1].Text = "—";
            _positive.IsEnabled = _negative.IsEnabled = false;
        }
        _quoteSpread.Text = "—";
        _spreadDetail.Text = message;
        _spreadDetail.TextWrapping = TextWrapping.Wrap;
        _quoteQuality.Text = "";
        _depthState.Text = message;
        _balance.Text = "";
        _buy.IsEnabled = _sell.IsEnabled = false;
    }

    private async Task ReadContract(int version)
    {
        if (_contracts.SelectedItem is not JsonElement row)
        {
            _contractTitle.Text = "";
            ResetDepth("请选择预测事件");
            return;
        }
        ResetDepth("正在读取盘口…");
        string topic = row.GetStr("topic"), id = row.GetStr("market"), side = _isUp ? "YES" : "NO";
        _selectedContract = (topic, id);
        _contractTitle.Text = EventName(row);
        ToolTip.SetTip(_contractTitle, row.GetStr("title"));
        bool directional = row.GetBool("directional");
        _positive.IsEnabled = _negative.IsEnabled = true;
        _positive.Content = _up[0].Text = directional ? "上涨" : "是";
        _negative.Content = _down[0].Text = directional ? "下跌" : "否";
        UiFactory.SetExclusiveClass(_positive, "seg-active", "seg", _isUp);
        UiFactory.SetExclusiveClass(_negative, "seg-active", "seg", !_isUp);
        _up[1].Text = Prob(row.GetDouble("chance"));
        _down[1].Text = Prob(1 - row.GetDouble("chance"));
        Task<ApiResult> Read(string direction) => _host.Api.GetAsync($"/api/prediction/binance/depth?topic={Uri.EscapeDataString(topic)}&market={Uri.EscapeDataString(id)}&side={direction}",
            suppressAuthEvent: true, timeoutSec: 10);
        bool Matches(ApiResult result, string direction) => result.Ok && !result.FromCache && MarketChannel.Confirmed(result.Data, "ok") &&
            result.Data.GetStr("market") == id && result.Data.GetStr("topic") == topic && result.Data.GetStr("side") == direction && ValidDepth(result.Data);
        string opposite = _isUp ? "NO" : "YES";
        while (ActiveDepth(version))
        {
            var timer = System.Diagnostics.Stopwatch.StartNew();
            var other = Read(opposite);
            var res = await Read(side);
            if (!ActiveDepth(version)) return;
            var data = res.Data;
            long elapsed = Math.Max(1, timer.ElapsedMilliseconds);
            if (!Matches(res, side))
            {
                ResetDepth(MarketChannel.Confirmed(data, "ok") ? "同侧盘口不可用或已过期" : DepthError(res));
            }
            else
            {
                _depth = data;
                WriteDepth(_isUp, data);
                _depthState.Text = $"买一  {Prob(data.GetDouble("bid"))} × {data.GetNum("bid_size"):N2}    卖一  {Prob(data.GetDouble("ask"))} × {data.GetNum("ask_size"):N2}";
                _quoteSpread.Text = $"{(data.GetNum("ask") - data.GetNum("bid")) * 100:0.##} {LocaleService.T("个百分点", "pp")}";
                _spreadDetail.Text = $"{(_isUp ? _positive : _negative).Content}  {Prob(data.GetDouble("bid"))} → {Prob(data.GetDouble("ask"))}";
                _quoteQuality.Text = $"盘口时间  {DateTimeOffset.FromUnixTimeMilliseconds((long)data.GetNum("timestamp")).AtDisplayZone():HH:mm:ss}  ·  可见卖额 {data.GetNum("ask") * data.GetNum("ask_size"):N2} USDT\n" +
                    $"盘口中点  {Prob((data.GetNum("bid") + data.GetNum("ask")) / 2)}  ·  即时往返成本 {(data.GetNum("ask") - data.GetNum("bid")):F4} USDT / 份（未计费）";
                ShowBalance();
            }
            if (res.StatusCode > 0 && !res.FromCache) BookLatency(elapsed);
            var second = await other;
            if (!ActiveDepth(version)) return;
            _otherDepth = Matches(second, opposite) ? second.Data : default;
            WriteDepth(!_isUp, _otherDepth);
            await Task.Delay(_depth.ValueKind == JsonValueKind.Object ? 1600 : 5000);
        }
    }

    private static bool ValidDepth(JsonElement data) =>
        data.GetStr("token").Length > 0 && data.GetNum("bid") > 0 && data.GetNum("bid") < data.GetNum("ask") &&
        data.GetNum("ask") < 1 && data.GetNum("bid_size") > 0 && data.GetNum("ask_size") > 0 &&
        DateTimeOffset.UtcNow.ToUnixTimeMilliseconds() - data.GetNum("timestamp") is >= 0 and <= 5000;

    private string Lot => $"{_depth.GetStr("market")}:{_depth.GetStr("token")}";
    private void ShowBalance()
    {
        _buy.IsEnabled = _sell.IsEnabled = _binancePaper && _depth.GetNum("timestamp") > _consumed.GetValueOrDefault(Lot);
        _balance.Text = _binancePaper
            ? $"会话模拟 · 余额 {_cash:F2} USDT · 当前持有 {_lots.GetValueOrDefault(Lot)} 份\n仅按买卖一档模拟，不计费用，退出后清空"
            : "仅看盘 · 手动模拟使用 Polymarket";
    }

    private void Fill(bool buy)
    {
        if (!_binancePaper || !ActiveDepth(_venueVersion) || !ValidDepth(_depth) || !PredictionSources.Read().Paper) return;
        if (_depth.GetNum("timestamp") <= _consumed.GetValueOrDefault(Lot) ||
            _contracts.SelectedItem is not JsonElement row || _depth.GetStr("market") != row.GetStr("market") ||
            _depth.GetStr("topic") != row.GetStr("topic") || _depth.GetStr("side") != (_isUp ? "YES" : "NO")) return;
        decimal held = _lots.GetValueOrDefault(Lot);
        if (!decimal.TryParse(_units.Text, NumberStyles.AllowDecimalPoint, CultureInfo.InvariantCulture, out var units) ||
            units <= 0 || units > 1000000 || (double)units > _depth.GetNum(buy ? "ask_size" : "bid_size"))
        { _host.Notify("请检查模拟份数和可见深度"); return; }
        decimal cost = units * (decimal)_depth.GetNum(buy ? "ask" : "bid");
        if (buy ? cost > _cash : units > held) { _host.Notify("模拟余额或份额不足"); return; }
        _cash += buy ? -cost : cost;
        _lots[Lot] = held + (buy ? units : -units);
        _consumed[Lot] = _depth.GetNum("timestamp");
        if (_lots[Lot] > 0) _heldContracts[Lot] = row;
        else _heldContracts.Remove(Lot);
        string label = (_isUp ? _up : _down)[0].Text ?? "";
        _lotLabels[Lot] = label;
        _receipts.Insert(0, $"{DateTimeOffset.Now.AtDisplayZone():HH:mm:ss}  {(buy ? "买入" : "卖出")}{label} {units} 份 · {cost:F4} USDT  {EventName(row)}");
        if (_receipts.Count > 6) _receipts.RemoveAt(6);
        SessionSummary();
        FilterContracts();
        _host.Notify($"币安模拟{(buy ? "买入" : "卖出")} {units} 份 · {cost:F4} USDT");
        ResetDepth("等待更新盘口…");
    }
}
