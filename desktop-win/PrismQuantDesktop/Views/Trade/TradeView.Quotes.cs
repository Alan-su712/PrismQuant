using System.Text.Json;
using PrismQuantDesktop.Controls;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Views;

public sealed partial class TradeView
{
    // 买卖档位和最新成交有各自的源时间。只有盘口校验可以改变下单权限。
    private JsonElement _lastBook;
    private (double Px, long Ms, string Source, string Session) _lastPrint;
    private double _cryptoBasis;
    private long _basisMs;

    private static long BookTime(JsonElement book)
    {
        long ms = (long)book.GetNum("quote_time_ms");
        return ms is > 0 and < 10_000_000_000L ? ms * 1000 : ms;
    }

    private void ApplyBookQuote(JsonElement book, JsonElement root, bool cached)
    {
        long ms = BookTime(book);
        long now = QuoteDisplay.LatestDisplayMs;
        double? price = QuoteDisplay.LastTrade(book);
        if (ms > now || QuoteDisplay.IsOffline(book)
            || !(price > 0 || book.GetDouble("bid", "ask") > 0 || book.GetArr("bids").Count > 0 || book.GetArr("asks").Count > 0))
        {
            if (!cached) ClearSourceQuote();
            return;
        }
        if (!cached && !Channel.IsEquity && !SpotSeconds && book.GetStr("tape_mode") == "tick_live")
            CollectSeconds(book);
        string source = book.GetStr("feed_source");
        long trade = QuoteDisplay.TradeTime(book);
        bool older = ms < BookTime(_lastBook) || cached && _lastBook.ValueKind == JsonValueKind.Object && ms == BookTime(_lastBook);
        if (!cached) _host.Resident?.RememberBook(Channel, _symbol, book);
        if (!cached && Seconds && Channel.IsEquity) SyncEquitySamples();
        if (!older)
        {
            _lastBook = book;
            RenderBookAndTicks(book, root, cached);
        }
        else if (!cached && _liveQuoteMs != 0 && Channel.LiveQuoteTime(book, _symbol) == 0)
            ClearSourceQuote();

        if (price > 0 && trade <= now && (trade > _lastPrint.Ms || trade == _lastPrint.Ms && (!older && !cached || _lastPrint.Px == 0)))
            ShowMarketPrice(price.Value, trade, QuoteDisplay.BookChange(book), source, book.GetStr("display_trade_session", "market_session"));
        if (_showL1) _l1LastPx.Text = QuoteDisplay.Price(_lastPrint.Px);
    }

    private void ApplyHistory(List<CandleBar> bars, JsonElement history, string? ageBadge = null)
    {
        _canExtendEquity = history.GetStr("feed_source", "source") == "schwab_broker_live";
        if (_interval == "1m" && history.GetStr("feed_source", "source") == "schwab_broker_live" &&
            _host.Resident is { } resident)
            bars = resident.WithExtendedTrades(Channel, _symbol, bars);
        if (_klineChart.HasCandles) _klineChart.MergeSyncedCandles(bars);
        else _klineChart.SetCandles(bars, resetViewport: true);
        ReplayLatestTrade();
        string source = _klineChart.HasSupplement
            ? LocaleService.T("嘉信 + Robinhood", "Schwab + Robinhood") : Channel.HistoryLabel(history);
        string count = LocaleService.T($"{_klineChart.BarCount} 根", $"{_klineChart.BarCount} bars");
        _txtKlineSrc.Text = $"{source} · {count}" + (string.IsNullOrEmpty(ageBadge) ? "" : $" · {ageBadge}");
    }

    private void ReplayLatestTrade()
    {
        if (_lastPrint.Ms > 0 && _lastPrint.Source != "yahoo_l1_proxy")
            ApplyLivePriceToChart(_lastPrint.Px, _lastPrint.Ms / 1000, _lastPrint.Source, _lastPrint.Session);
    }

    private void ApplyWatchQuote(double px, double? pct, long ms)
    {
        if (Channel.IsEquity)
        {
            // 批量盯市可能是估值或备用源，不能覆盖同标的真实成交。
            if (_lastPrint.Px <= 0) SetWatchPrice(_symbol, px, pct);
            return;
        }
        if (pct is > -100 && ms >= _basisMs)
        {
            _basisMs = ms;
            _cryptoBasis = px / (1 + pct.Value / 100);
        }
        if (_lastPrint.Ms > 0)
            ShowMarketPrice(_lastPrint.Px, _lastPrint.Ms, null, _lastPrint.Source, _lastPrint.Session);
        else if (ms >= _basisMs)
            ShowMarketPrice(px, 0, pct, Channel.Venue, "open");
    }

    private void ShowMarketPrice(double px, long ms, double? pct, string source, string session)
    {
        if (!Channel.IsEquity && pct == null && _cryptoBasis > 0) pct = (px / _cryptoBasis - 1) * 100;
        _lastPrint = (px, ms, source, session);
        _lastOrderRefPx = px;
        _txtLastPx.Text = QuoteDisplay.Price(px);
        ShowChange(pct);
        SetWatchPrice(_symbol, px, pct);
        ReplayLatestTrade();
    }

    private void SetWatchPrice(string symbol, double px, double? pct)
    {
        double prev = _watchQuotes.GetValueOrDefault(symbol).Px;
        _watchQuotes[symbol] = (px, pct);
        if (_watchQuoteBoxes.TryGetValue(symbol, out var box))
            FillWatchQuoteBox(box, symbol, prev);
    }
}
