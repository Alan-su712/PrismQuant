using System.Text.Json;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Layout;
using Avalonia.Media;
using PrismQuantDesktop.Controls;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Views;

public sealed partial class TradeView
{
    private readonly Border _watchPane, _positionsPane, _profilePane;
    private readonly Grid _chartPane, _bookBody;
    private readonly GridSplitter _watchSplit, _bottomSplit;
    private readonly DepthProfile _profile = new();
    private readonly BookBalance _depthBalance = new() { Margin = new Thickness(10, 6, 10, 9) };
    private readonly StackPanel _sourceFacts = new() { Margin = new Thickness(12, 6), Spacing = UiScale.Gap };
    private readonly TextBlock _sourceName = Fact(), _sourceTime = Fact(), _sourceUnit = Fact(), _sourceTape = Fact();
    private readonly TextBlock _sourceHistory = Fact(), _sourceRights = Fact();
    private bool _canPlot;
    private string _depthUnit = "";

    private static TextBlock Fact() => new()
    {
        FontSize = UiScale.Caption, TextAlignment = TextAlignment.Right, TextWrapping = TextWrapping.Wrap,
    };

    private void BuildSourceFacts()
    {
        void Row(string label, TextBlock value)
        {
            var row = new Grid { ColumnDefinitions = new ColumnDefinitions("84,*") };
            row.Children.Add(new TextBlock { Text = label, FontSize = UiScale.Caption, Classes = { "muted" } });
            Grid.SetColumn(value, 1);
            row.Children.Add(value);
            _sourceFacts.Children.Add(row);
        }
        _sourceFacts.Children.Add(new TextBlock { Text = "数据范围", FontSize = UiScale.Body, FontWeight = FontWeight.SemiBold });
        Row("行情来源", _sourceName);
        Row("报价时间", _sourceTime);
        Row("计量单位", _sourceUnit);
        Row("成交明细", _sourceTape);
        Row("历史行情", _sourceHistory);
        Row("委托权限", _sourceRights);
        var facts = new ScrollViewer { Content = _sourceFacts };
        Grid.SetRow(facts, 1);
        _tapeArea.Children.Add(facts);
        _tapeArea.Children.Add(_depthBalance);
    }

    private void UpdateSourceFacts(JsonElement book, bool cached)
    {
        if (AccountRoute) return;
        _sourceName.Text = Channel.Label + (_depthAvailable ? " · 二级深度" : _showL1 ? " · 一级报价" : " · 暂无报价");
        _sourceTime.Text = (cached ? "缓存 · " : "") + QuoteDisplay.QuoteTime(book);
        _sourceUnit.Text = QuoteDisplay.ContractNote(book) ?? (_depthUnit.Length == 0 ? "—" : _depthUnit);
        _sourceTape.Text = book.ValueKind == JsonValueKind.Object ? QuoteDisplay.TapeTitle(book) : "—";
        _sourceRights.Text = "只读 · 不关联账户";
    }

    // 只读来源不占用持仓区。无同源历史时，主图改用当前可核对的双边挂单。
    private void SyncAnalysisLayout()
    {
        bool account = AccountRoute;
        bool show = !account && _canPlot;
        bool main = show && !_klineChart.HasCandles && !_quadMatrixMode && !_optionsMode;
        bool bottom = account || show && !main;
        _positionsPane.IsVisible = account;
        _profilePane.IsVisible = show;
        _bottomSplit.IsVisible = bottom;
        _centerSinglePane.IsVisible = !main && !_quadMatrixMode && !_optionsMode;
        Grid.SetRowSpan(_chartPane, bottom ? 1 : 3);
        Grid.SetRow(_profilePane, main ? 0 : 2);
        Grid.SetRowSpan(_profilePane, main ? 3 : 1);
        AlignWatchColumn();
        _sourceHistory.Text = _klineChart.HasCandles ? $"{_interval} · 可用" : "暂无同源数据";
    }

    private void AlignWatchColumn()
    {
        // 中列能容纳全部交易记录时，自选贯穿整列。小窗把下方宽度留给成交记录。
        bool independent = _chartPane.Bounds.Width >= UiScale.Compact;
        bool tall = independent || !_bottomSplit.IsVisible;
        Grid.SetRowSpan(_watchPane, tall ? 3 : 1);
        Grid.SetRowSpan(_watchSplit, tall ? 3 : 1);
        Place(_bottomSplit, independent);
        Place(_positionsPane, independent);
        Place(_profilePane, independent || Grid.GetRow(_profilePane) == 0);

        static void Place(Control part, bool center)
        {
            Grid.SetColumn(part, center ? 2 : 0);
            Grid.SetColumnSpan(part, center ? 1 : 3);
        }
    }

    private readonly BookBalance _visibleBalance = new() { Margin = UiScale.PanelPadding, IsVisible = false };

    private void SyncVisibleBalance()
    {
        _visibleBalance.IsVisible = AccountRoute && _gridBook.IsVisible && _depthAvailable && _gridBook.RowCount > 0 &&
            _bookBody.Bounds.Height - _gridBook.HeaderHeight - _gridBook.RowCount * _gridBook.FitRowHeight!.Value >= UiScale.Field + UiScale.Section;
    }

    private void SizeDepthRows()
    {
        bool split = !AccountRoute && _depthAvailable;
        if (Grid.GetRow(_gridBook) != (split ? 0 : 1)) Grid.SetRow(_gridBook, split ? 0 : 1);
        double height = split ? _gridBook.HeaderHeight + _gridBook.RowCount * _gridBook.FitRowHeight!.Value : double.NaN;
        if (!_gridBook.Height.Equals(height)) _gridBook.Height = height;
    }

    private void RenderDepth(QuoteDisplay.Depth levels)
    {
        var asks = levels.Asks;
        var bids = levels.Bids;
        double peak = 0;
        foreach (var level in asks) peak = Math.Max(peak, level.Size ?? 0);
        foreach (var level in bids) peak = Math.Max(peak, level.Size ?? 0);
        var rows = new List<BookRow>(asks.Count + bids.Count);
        void Add(string side, (double Price, double? Size) item, int direction) =>
            rows.Add(new(side, QuoteDisplay.Price(item.Price), QuoteDisplay.Quantity(item.Size), item.Price,
                peak > 0 ? (item.Size ?? 0) / peak * 100 : 0, direction));
        for (int i = asks.Count - 1; i >= 0; i--) Add($"卖{i + 1}", asks[i], -1);
        for (int i = 0; i < bids.Count; i++) Add($"买{i + 1}", bids[i], 1);
        _gridBook.SetRows(rows, r => [r.Side, r.Price, r.Size], r => (r.DepthPct, r.Dir));
        SizeDepthRows();
        SyncVisibleBalance();
        _visibleBalance.Update(bids.Sum(x => x.Size), asks.Sum(x => x.Size));
        _canPlot = !AccountRoute && asks.Count > 0 && bids.Count > 0 && asks[^1].Price > bids[^1].Price;
        if (!_canPlot) return;
        _depthBalance.Update(bids.Sum(x => x.Size), asks.Sum(x => x.Size));
        string title = _klineChart.HasCandles || _quadMatrixMode || _optionsMode ? "累计深度" : "累计深度 · 暂无同源历史行情";
        _profile.Update(levels, title);
    }
}
