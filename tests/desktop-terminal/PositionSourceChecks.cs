using Avalonia.Controls;
using PrismQuantDesktop.Controls;
using PrismQuantDesktop.Services;
using PrismQuantDesktop.Views;

internal static partial class TerminalCheck
{
    private static void CheckPositionSources(TradeView trade, WorkstationHost host, Offline offline)
    {
        var selector = Get<ComboBox>(trade, "_positionSource");
        var grid = Get<SkiaMarketGrid>(trade, "_gridBlotter");
        var actions = Get<StackPanel>(trade, "_paperActions");
        var status = """
            {"system":{"venue":"schwab","execution_mode":"paper","active_domain":"tradfi"},
             "status":{"mode":"paper","positions":{"AAPL":3,"META":{"qty":2,"avg_price":521,"last_price":530}}},
             "risk_radar":{"venue":"schwab","market_track":"us_equity","read_only":true,
              "account":{"liquidation_value_usd":1234},
              "positions":[{"symbol":"SPY","quantity":2,"avg_price":505,"market_value_usd":1020,"open_pnl_usd":10},
                           {"symbol":"QQQ","quantity":3},{"symbol":"MSFT","quantity":1}]}}
            """;
        int writes = offline.OtherWrites + offline.Orders.Count;
        var previous = offline.ChannelResponse;
        var pending = new TaskCompletionSource<string>();
        Task<string>? waiting = null;
        offline.ChannelResponse = uri => uri.AbsolutePath == "/api/status"
            ? waiting ?? Task.FromResult(status) : Task.FromResult(offline.Book);
        void Select(string tag)
        {
            UiFactory.SelectComboTag(selector, tag);
            Pump(90);
        }
        try
        {
            Check(grid.RowCount == 1 && UiFactory.GetComboTag(selector) == "manual", "手动模拟持仓源不正确");
            Select("quant");
            Check(grid.RowCount == 2 && Cells(grid, 0)[0] == "AAPL" && !actions.IsVisible, "量化持仓未分离");
            Select("live");
            Check(grid.RowCount == 3 && Cells(grid, 0)[0] == "SPY" && !actions.IsVisible && !Get<Button>(trade, "_btnBOrd").IsVisible
                && Get<string>(trade, "_mode") == "paper", "只读实盘持仓串入模拟操作或改变委托模式");
            Check(Avalonia.Automation.AutomationProperties.GetName(grid)?.EndsWith("3") == true, "持仓表缺少可访问行数");
            Finish((Task)Call(trade, "FlattenCurrentAsync")!);
            Finish((Task)Call(trade, "ResetPaperAsync")!);
            host.TogglePrivacyMask();
            Check(grid.RowCount == 0, "隐匿时实盘持仓仍可见");
            Check(Avalonia.Automation.AutomationProperties.GetName(grid) == "账户信息已隐匿", "隐匿时仍暴露持仓数");
            host.TogglePrivacyMask();
            Pump(90);
            Check(grid.RowCount == 3, "解除隐匿后未重取实盘持仓");
            status = """{"system":{"venue":"schwab","execution_mode":"paper"},"status":{"positions":{}}}""";
            Select("quant");
            Check(grid.RowCount == 0 && grid.EmptyText == "当前无持仓", "真实空仓状态错误");
            Select("live");
            Check(grid.RowCount == 0 && grid.EmptyText == "快照不可用", "实盘快照缺失被误报为空仓");
            status = """{"system":{"venue":"schwab","execution_mode":"paper"},"risk_radar":{"venue":"schwab","read_only":true,"account":{"liquidation_value_usd":100},"market_track":"us_equity","positions":[]}}""";
            Select("quant");
            Select("live");
            Check(grid.RowCount == 0 && grid.EmptyText == "当前无持仓", "空实盘快照与未接入混淆");
            status = """{"system":{"venue":"ibkr","execution_mode":"paper"},"status":{"positions":{"SPY":1}}}""";
            Select("quant");
            Check(grid.RowCount == 0 && grid.EmptyText == "快照不可用", "持仓使用了其他券商的数据");
            waiting = pending.Task;
            Select("live");
            Check(grid.RowCount == 0 && grid.EmptyText == "读取中", "未区分读取中与空仓");
            Select("manual");
            pending.TrySetResult(status);
            Pump(90);
            Check(grid.RowCount == 1 && actions.IsVisible, "迟到的实盘响应覆盖了手动模拟");
            using var crypto = new TradeView(host);
            offline.ChannelResponse = uri => Task.FromResult(uri.AbsolutePath switch
            {
                "/api/status" when uri.Query.Contains("venue=binance") => """
                    {"system":{"venue":"binance","active_domain":"crypto","execution_mode":"paper"},
                     "risk_radar":{"venue":"binance","market_track":"crypto_spot","read_only":true,
                       "account":{"liquidation_value_usd":1000},"positions":[{"symbol":"ETH","quantity":0.1}]}}
                    """,
                "/api/crypto/omni" when uri.Query.Contains("venue=binance") => """
                    {"venue":"binance","config":{"venue":"binance","execution_mode":"paper"},
                     "alpha_x":{"venue":"binance","execution_mode":"paper","equity_usd":1000,
                       "positions":[{"symbol":"BTCUSDT","quantity":0.02,"side":"SHORT","entry_price":100000}]}}
                    """,
                _ => "{}"
            });
            crypto.SelectMarketAndSymbol("crypto", "BTCUSDT");
            var source = Get<ComboBox>(crypto, "_positionSource");
            var holdings = Get<SkiaMarketGrid>(crypto, "_gridBlotter");
            UiFactory.SelectComboTag(source, "quant");
            Pump(90);
            Check(holdings.RowCount == 1 && Cells(holdings, 0)[0] == "BTCUSDT" && Cells(holdings, 0)[1] == "-0.02",
                "永续模拟未按空头方向读取");
            UiFactory.SelectComboTag(source, "live");
            Pump(90);
            Check(holdings.RowCount == 1 && Cells(holdings, 0)[0] == "ETH", "现货实盘与永续模拟混淆");
            Check(writes == offline.OtherWrites + offline.Orders.Count, "切换持仓来源时发生写入");
        }
        finally
        {
            pending.TrySetResult(status);
            offline.ChannelResponse = previous;
            Select("manual");
        }
    }
}
