using System.Text.Json;

namespace PrismQuantDesktop.Services;

// 每个渠道和模式独立建立基线。缺失的快照不能当成空仓。
internal sealed class AccountNotices
{
    private DateTimeOffset _lastSnapshot;
    private Dictionary<string, double>? _positions;
    private readonly Dictionary<string, bool> _flags = [];
    private readonly Dictionary<string, HashSet<string>> _seen = [];

    internal void Read(string source, string mode, JsonElement status, JsonElement ledger, JsonElement envelope, bool alertsOnly)
    {
        if (mode is not ("live" or "paper")) return;
        if (status.TryProp("generated_utc", out _))
        {
            if (!DateTimeOffset.TryParse(status.GetStr("generated_utc"), out var stamp) || stamp < _lastSnapshot) return;
            _lastSnapshot = stamp;
        }
        string title = source + (mode == "live" ? "实盘" : "模拟盘");
        void Send(string action, string summary, bool risk = false) =>
            NotificationCenterService.Push($"{title} · {action}", summary, risk ? "risk" : "trade", risk ? "warn" : "info", dedupSeconds: 0, sessionOnly: true);

        if (!status.TryProp("positions", out var positions)) ledger.TryProp("positions", out positions);
        if (!alertsOnly && ReadPositions(positions) is { } now)
        {
            var before = _positions;
            _positions = now;
            if (before != null)
                foreach (string symbol in before.Keys.Union(now.Keys))
                {
                    double old = before.GetValueOrDefault(symbol), next = now.GetValueOrDefault(symbol);
                    if (old == next) continue;
                    if (old * next <= 0)
                    {
                        if (old != 0) Send("平仓", $"{symbol} · 平{(old > 0 ? "多" : "空")} {Math.Abs(old):0.########}");
                        if (next != 0) Send("开仓", $"{symbol} · 开{(next > 0 ? "多" : "空")} {Math.Abs(next):0.########}");
                    }
                    else Send(Math.Abs(next) > Math.Abs(old) ? "加仓" : "减仓", $"{symbol} · {old:0.########} → {next:0.########}");
                }
        }
        foreach (var key in new[] { "dd_circuit_latched", "circuit_breaker_triggered", "safe_paused" })
        {
            if (!ledger.TryProp(key, out var flag)) status.TryProp(key, out flag);
            if (flag.ValueKind is not (JsonValueKind.True or JsonValueKind.False)) continue;
            bool on = flag.GetBoolean();
            if (_flags.TryGetValue(key, out bool last) && on != last)
                Send("风控", key == "safe_paused" ? (on ? "已安全暂停" : "安全暂停已解除")
                    : (on ? "回撤熔断已触发" : "回撤熔断已解除"), true);
            _flags[key] = on;
        }

        var radar = status;
        if (radar.TryProp("alerts", out var alerts) && alerts.ValueKind == JsonValueKind.Array)
        {
            var current = new HashSet<string>();
            foreach (var alert in alerts.EnumerateArray())
            {
                string level = alert.GetStr("level");
                string id = level + alert.GetStr("code");
                if (level is not ("red" or "yellow") || !current.Add(id)) continue;
                if (_seen.TryGetValue("alerts", out var old) && !old.Contains(id))
                    Send("风控", level == "red" ? "新增高风险警报，请查看组合风控" : "新增风险提示，请查看组合风控", true);
            }
            _seen["alerts"] = current;
        }
        var reported = new HashSet<string>();
        void Records(JsonElement parent, string key)
        {
            if (!parent.TryProp(key, out var array) || array.ValueKind != JsonValueKind.Array) return;
            bool ready = _seen.TryGetValue(key, out var seen);
            var current = new HashSet<string>();
            foreach (var record in array.EnumerateArray().TakeLast(100))
            {
                var data = key == "events" ? record.GetObj("data") : record;
                string kind = key switch
                {
                    "events" => record.GetStr("event", "type"),
                    "closed_trades" => "close_fill", "fills" => "fill", _ => "order"
                };
                if (data.GetStrOr("mode", mode) != mode) continue;
                string action = kind switch
                {
                    "order" => "委托", "order_cancel" => "撤单", "fill" => "成交", "close_fill" => "平仓成交",
                    "risk_reject" or "risk_block" => "风控拦截", "stop_loss" => "止损",
                    "drawdown" or "circuit_breaker" => "风控熔断", "liquidation" => "强平", _ => ""
                };
                if (action.Length == 0) continue;
                string symbol = data.GetStr("symbol");
                if (symbol.Length > 40 || symbol.Any(char.IsControl)) continue;
                string id = string.Join("|", record.GetStr("time", "ts", "exit_time", "created_at"), kind,
                    data.GetStr("fill_id", "order_id", "id", "client_intent_id"), symbol, data.GetStr("side"),
                    data.GetStr("qty", "quantity", "size"), data.GetStr("price", "limit_price", "exit_price"), data.GetStr("status"));
                if (!current.Add(id) || !ready || seen!.Contains(id)) continue;
                string order = data.GetStr("order_id");
                if (kind == "order" && order.Length > 0 && !reported.Add(kind + "|" + order) && key != "events") continue;
                if (key == "open_orders" && data.GetStr("status") is { Length: > 0 } state) action += " · " + state;
                bool risk = kind is not ("order" or "order_cancel" or "fill" or "close_fill");
                string side = data.GetStr("side").ToUpperInvariant() switch
                {
                    "BUY" => "买入", "SELL" => "卖出", "LONG" => "多头", "SHORT" => "空头", _ => ""
                };
                var quantity = data.GetDouble("qty", "quantity", "size");
                var price = data.GetDouble("price", "limit_price", "exit_price");
                string text = $"{symbol} {side} {quantity:0.########}".Trim();
                if (price > 0) text += $" @ {price:0.########}";
                if (risk) text += " 请在风控中心核对原因";
                if (text.Length > 0) Send(action, text.Trim(), risk);
            }
            if (ready && seen!.Count + current.Count <= 300) current.UnionWith(seen);
            _seen[key] = current;
        }
        Records(envelope, "events");
        if (!envelope.TryProp("events", out var events) || events.ValueKind != JsonValueKind.Array || events.GetArrayLength() == 0)
            Records(ledger, "fills");
        Records(status.TryProp("open_orders", out _) ? status : ledger, "open_orders");
        Records(ledger, "closed_trades");
    }

    private static Dictionary<string, double>? ReadPositions(JsonElement list)
    {
        if (list.ValueKind is not (JsonValueKind.Object or JsonValueKind.Array)) return null;
        var map = new Dictionary<string, double>();
        var rows = list.ValueKind == JsonValueKind.Object
            ? list.EnumerateObject().Select(p => (p.Name, p.Value))
            : list.EnumerateArray().Select(p => (p.GetStr("symbol"), p));
        foreach (var (name, row) in rows)
        {
            string symbol = row.GetStrOr("symbol", name).ToUpperInvariant();
            var qty = row.ValueKind == JsonValueKind.Number && row.TryGetDouble(out var value)
                ? value : row.GetDouble("qty", "quantity", "shares", "size");
            if (row.TryProp("short_quantity", out _)) qty -= row.GetDouble("short_quantity");
            if (symbol.Length == 0 || symbol.Length > 40 || symbol.Any(char.IsControl) || qty is not double n || !double.IsFinite(n) || map.ContainsKey(symbol)) return null;
            map[symbol] = row.GetStr("side", "direction").ToUpperInvariant() is "SHORT" or "SELL" ? -Math.Abs(n) : n;
        }
        return map;
    }
}
