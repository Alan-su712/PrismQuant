using Avalonia;
using Avalonia.Controls;
using Avalonia.Controls.Primitives;
using Avalonia.Layout;
using Avalonia.Media;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Controls;

internal sealed class MarketChannelPicker : Button
{
    private readonly WorkstationHost _host;
    private readonly TextBlock _label = new() { FontSize = UiScale.Caption, FontWeight = FontWeight.Medium, VerticalAlignment = VerticalAlignment.Center };
    private string? _market, _symbol;
    private Action<bool?>? _choosePrediction;
    private bool _configured, _paper;
    private bool? _override;

    public void SyncPrediction(bool configured, bool paper, bool? selection, Action<bool?> choose)
    {
        _configured = configured;
        _paper = paper;
        _override = selection;
        _choosePrediction = choose;
        _label.Text = (selection ?? configured) ? "币安预测" : "Polymarket";
        ToolTip.SetTip(this, "选择预测盘口来源，不改变模拟交易来源。");
    }

    public MarketChannelPicker(WorkstationHost host, string? market = null)
    {
        _host = host;
        Classes.Add("ghost");
        Padding = new Thickness(9, 5);
        VerticalAlignment = VerticalAlignment.Center;
        Content = new StackPanel
        {
            Orientation = Orientation.Horizontal, Spacing = UiScale.Gap,
            Children = { _label, UiFactory.MakeIcon("IconChevronDown", 12) },
        };
        Sync(market);
        Click += (_, _) => OpenMenu();
    }

    public void Sync(string? market = null, string? symbol = null)
    {
        _symbol = symbol;
        _market = market;
        if (market == "crypto" && symbol != null && _host.SymbolChannel(market, symbol) != _host.Channel(market))
        {
            _label.Text = LocaleService.T("币安永续 · 自动", "Binance Perps · Auto");
            ToolTip.SetTip(this, LocaleService.T("传统资产永续只读行情，可在设置的加密合约中关闭自动切换。", "Read-only perpetual quotes. Turn off automatic switching in crypto derivatives settings."));
            return;
        }
        _label.Text = market != null ? _host.Channel(market).Label :
            $"{_host.Channel("tradfi").Name}  /  {_host.Channel("crypto").Label}";
        ToolTip.SetTip(this, "选择行情源。仅影响行情显示，不改变已配置的账户或下单渠道。");
    }

    private void OpenMenu()
    {
        var body = new StackPanel { Spacing = UiScale.Gap };
        var popup = new Flyout { Content = body, Placement = PlacementMode.BottomEdgeAlignedLeft, VerticalOffset = UiScale.Unit };
        FlyoutBase.SetAttachedFlyout(this, popup);
        var columns = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Inset };
        body.Children.Add(columns);
        if (_choosePrediction != null) AddGroup("prediction", "预测市场", ["auto", "polymarket", "binance_prediction"]);
        else if (_market != "crypto") AddGroup("tradfi", "美股", ["auto", "schwab", "ibkr", "moomoo"]);
        if (_choosePrediction == null && _market != "tradfi") AddGroup("crypto", "加密资产", ["auto", "binance_spot", "binance_perpetual", "bybit", "okx", "bitget"]);
        body.Children.Add(new TextBlock { Text = _choosePrediction == null ? "指定来源只读，数据以渠道授权为准" : $"仅切换盘口，模拟来源为 {(_paper ? "币安预测" : "Polymarket")}", FontSize = UiScale.Caption, Classes = { "muted" } });
        popup.ShowAt(this);

        void AddGroup(string market, string title, string[] selections)
        {
            bool stocks = market == "tradfi";
            string configured = stocks ? _host.ActiveTradfiVenue : _host.ActiveCryptoVenue;
            var group = new StackPanel { Spacing = UiScale.Unit, Width = 228 };
            group.Children.Add(new TextBlock { Text = title, FontSize = UiScale.Caption, FontWeight = FontWeight.SemiBold, Margin = new Thickness(8, 4) });
            columns.Children.Add(group);
            foreach (var item in selections)
            {
                if (_choosePrediction != null)
                {
                    bool? selection = item == "auto" ? null : item == "binance_prediction";
                    bool binance = selection ?? _configured;
                    var brand = VenueBrandLogos.PredictionVenues.Single(v => v.Id == (binance ? "binance_prediction" : "polymarket"));
                    string label = binance ? "币安预测" : "Polymarket";
                    AddChoice(brand, selection == null ? $"跟随设置 · {label}" : label,
                        binance == _paper ? "模拟" : "只读", selection == _override, () => _choosePrediction(selection));
                    continue;
                }
                var feed = MarketChannel.Select(market, configured, item);
                bool selected = _host.Selection(market) == item;
                string hint = item == "auto" ? $"跟随设置 · {feed.Label}" : feed.Label;
                string detail = item == "auto" ? feed.AllowsOrders ? "账户" : "只读" : item switch
                {
                    "schwab" => "一级 / 期权", "ibkr" => "一级", "moomoo" => "按订阅", "okx" => "按张",
                    _ => "深度",
                };
                var spec = (stocks ? VenueBrandLogos.UsBrokers : VenueBrandLogos.CryptoExchanges).FirstOrDefault(v => v.Id == feed.Venue);
                AddChoice(spec, hint, detail, selected, () =>
                {
                    _host.SelectChannel(market, item);
                    Sync(_market, _symbol);
                });

                void AddChoice(VenueBrandLogos.VenueMeta? logo, string caption, string status, bool active, Action select)
                {
                    var row = new Grid { ColumnDefinitions = new ColumnDefinitions("20,*,Auto"), ColumnSpacing = UiScale.Gap };
                    if (logo != null) row.Children.Add(VenueBrandLogos.CreateBadge(logo, 17));
                    var name = new TextBlock { Text = caption, FontSize = UiScale.Caption, VerticalAlignment = VerticalAlignment.Center, TextTrimming = TextTrimming.CharacterEllipsis };
                    var note = new TextBlock { Text = active ? "已选" : status, FontSize = UiScale.Caption, VerticalAlignment = VerticalAlignment.Center };
                    note.Bind(TextBlock.ForegroundProperty, UiFactory.DynRes(active ? "AccentBlueTextBrush" : "TextSecondaryBrush"));
                    Grid.SetColumn(name, 1);
                    Grid.SetColumn(note, 2);
                    row.Children.Add(name);
                    row.Children.Add(note);
                    var choice = new Button
                    {
                        Content = row, Tag = item, Classes = { active ? "seg-active" : "ghost" },
                        Padding = new Thickness(8, 7), HorizontalAlignment = HorizontalAlignment.Stretch, HorizontalContentAlignment = HorizontalAlignment.Stretch,
                    };
                    choice.Click += (_, _) =>
                    {
                        popup.Hide();
                        select();
                    };
                    group.Children.Add(choice);
                }
            }
        }
    }
}
