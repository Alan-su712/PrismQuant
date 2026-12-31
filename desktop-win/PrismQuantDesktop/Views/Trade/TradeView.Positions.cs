using System.Text.Json;
using Avalonia.Controls;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Views;

public sealed partial class TradeView
{
    private readonly ComboBox _positionSource = UiFactory.MakeCombo(
        [("手动模拟", "manual"), ("量化模拟", "quant"), ("实盘只读", "live")], double.NaN);
    private string PositionSource => UiFactory.GetComboTag(_positionSource, "manual");
    private bool CanManagePaper => AccountRoute && _mode == "paper" && PositionSource == "manual";
    private JsonElement _paperAccount, _remotePositions;
    private JsonElement PaperAccount => AccountRoute && _mode == "paper" ? _paperAccount : default;
    private int _positionsVersion;
    private bool _positionsLoading, _paperLoading;
    private long _positionsNext;

    // 行情和账户独立校验，不能因一笔报价缺失就把已有持仓刷成空仓。
    private void UpdatePaperAccount(JsonElement data)
    {
        if (!data.TryProp("account", out var account) && !data.TryProp("account_source", out _)) return;
        _paperAccount = AccountRoute && _mode == "paper" && SameAccount(data, "paper")
            && data.GetStr("account_source") is "" or "paper" && SameAccount(account, "paper")
            ? account : default;
    }

    private bool SameAccount(JsonElement row, string mode) =>
        row.GetStrOr("mode", mode) == mode && row.GetStrOr("execution_mode", mode) == mode &&
        row.GetStrOr("market", _market) == _market &&
        MarketChannel.Normalize(row.GetStrOr("venue", Channel.Venue)) == Channel.Venue;

    private void ClearPositionSource()
    {
        _positionsVersion++;
        _remotePositions = default;
        _positionsNext = 0;
        _positionsLoading = false;
    }

    private void PositionSourceChanged()
    {
        _orderContextVersion++;
        ClearPositionSource();
        SetBlotterTab("pos");
        RenderBlotter();
        _ = RefreshPositionsAsync();
    }

    private async Task RefreshPositionsAsync()
    {
        if (!AccountRoute || PositionSource == "manual" || _host.PrivacyMasked
            || _positionsLoading || Environment.TickCount64 < _positionsNext) return;
        int version = _positionsVersion;
        long session = DesktopCacheService.SessionVersion;
        _positionsLoading = true;
        if (_remotePositions.ValueKind != JsonValueKind.Object) RenderBlotter();
        var data = await ReadPositionsAsync(_host.Accounts, _market == "crypto", PositionSource == "live");
        if (version != _positionsVersion) return;
        _positionsLoading = false;
        _positionsNext = Environment.TickCount64 + 6000;
        _remotePositions = session == DesktopCacheService.SessionVersion && !_host.PrivacyMasked ? data : default;
        RenderBlotter();
    }

    private async Task<JsonElement> ReadPositionsAsync(AccountScope accounts, bool crypto, bool live)
    {
        string venue = crypto ? accounts.Crypto : accounts.Stock;
        if (venue != Channel.Venue) return default;
        async Task<JsonElement> Read(string url)
        {
            var res = await _host.Api.GetAsync(url, suppressAuthEvent: true, timeoutSec: 10);
            return res.Ok && (!res.Data.TryProp("ok", out _) || MarketChannel.Confirmed(res.Data, "ok"))
                ? res.Data : default;
        }
        var omni = crypto && !live ? Read(accounts.CryptoUrl) : null;
        var data = await Read(accounts.StatusUrl(crypto));
        var system = data.GetObj("system");
        if (MarketChannel.Normalize(system.GetStrOr("venue", venue)) != venue) return default;
        if (live)
        {
            var radar = crypto || system.GetStr("venue").Length == 0 ? data.GetObj("risk_radar") : _host.ReadStock(data);
            if (crypto && data.ValueKind == JsonValueKind.Object && radar.ValueKind != JsonValueKind.Object)
                radar = _host.SpotSnapshot;
            if (AccountScope.MatchesRadar(radar, venue, crypto) && radar.GetObj("account").ValueKind == JsonValueKind.Object)
                return radar;
            if (data.TryProp("risk_radar", out _) || !crypto && AccountScope.StockIssue(data) != null) return default;
            var ledger = data.GetObj("live_ledger");
            return accounts.MatchesStatus(data, crypto) && AccountScope.StockMode(data) == "live"
                && SameAccount(ledger, "live") ? ledger : default;
        }
        if (AccountScope.StockMode(data) != "paper") return default;
        if (omni != null)
        {
            var result = await omni;
            var perps = result.GetObj("alpha_x");
            bool Paper(JsonElement item) => MarketChannel.Normalize(item.GetStr("venue")) == venue
                && item.GetStr("execution_mode") == "paper";
            return (accounts.MatchesStatus(data, true) || data.GetStr("account_source") == "unavailable" && Paper(system))
                && accounts.MatchesCrypto(result) && Paper(result.GetObj("config")) && Paper(perps)
                && perps.GetDouble("equity_usd").HasValue ? perps : default;
        }
        var status = data.GetObj("status");
        var paper = status.TryProp("positions", out _) ? status : data.GetObj("paper_ledger");
        return accounts.MatchesStatus(data) && SameAccount(paper, "paper") ? paper : default;
    }

    private void ReadPositionRows(JsonElement account, List<BlotterRow> rows)
    {
        bool live = PositionSource == "live", manual = PositionSource == "manual";
        bool perps = _market == "crypto" && !manual && !live;
        string Money(double? value) => manual && _market == "crypto" && value.HasValue ? $"{value:N2} USDT" : JsonExt.FmtUsd(value);
        void Add(string key, JsonElement item)
        {
            string symbol = item.GetStrOr("symbol", key);
            double? size = item.ValueKind == JsonValueKind.Number && item.TryGetDouble(out var n)
                ? n : item.GetDouble("quantity", "qty", "shares");
            if (!SameAccount(item, live ? "live" : "paper") || symbol.Length == 0 ||
                !perps && !symbol.Equals(key, StringComparison.OrdinalIgnoreCase) ||
                _market == "tradfi" && symbol.EndsWith("USDT", StringComparison.OrdinalIgnoreCase) ||
                size is not double qty || !double.IsFinite(qty))
            {
                _gridBlotter.EmptyText = "暂无持仓数据";
                return;
            }
            if (qty == 0) return;
            if (perps && item.GetStr("side", "direction").ToUpperInvariant() is "SHORT" or "SELL") qty = -Math.Abs(qty);
            var avg = item.GetDouble("avg_price", "entry_price");
            var price = item.GetDouble("mark_price", "last_price", "market_price", "price");
            var value = item.GetDouble("market_value_usd", "market_value", "notional_usd") ?? qty * price;
            var pnl = item.GetDouble("open_pnl_usd", "unrealized_pnl_usd", "unrealized_pnl", "pnl") ?? (live ? null : (price - avg) * qty);
            rows.Add(new(symbol, qty.ToString("0.########"), JsonExt.FmtPx(avg), Money(value), Money(pnl)));
        }
        account.TryProp("positions", out var positions);
        if (positions.ValueKind == JsonValueKind.Array)
            foreach (var row in positions.EnumerateArray()) Add(row.GetStr("symbol", "ticker"), row);
        else if (positions.ValueKind == JsonValueKind.Object)
            foreach (var row in positions.EnumerateObject()) Add(row.Name, row.Value);
        else if (manual && account.GetDouble("position_qty") is double qty)
        {
            var avg = account.GetDouble("position_avg_price");
            var value = account.GetDouble("position_value");
            if (qty != 0) rows.Add(new(_symbol, qty.ToString("0.########"), JsonExt.FmtPx(avg), Money(value), Money(value - qty * avg)));
        }
        else _gridBlotter.EmptyText = "暂无持仓数据";
    }
}
