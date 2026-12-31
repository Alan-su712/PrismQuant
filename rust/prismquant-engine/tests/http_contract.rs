//! HTTP + SSE 端点契约集成测试（离线预灌 DashMap + 本地真实 TCP 监听，零外网依赖）。

use prismquant_engine::binance::{BinanceRest, WsHub};
use prismquant_engine::http::{build_router, AppCtx};
use prismquant_engine::state::{Candle, EngineState, Trade, Venue};
use prismquant_engine::util::now_ms;
use serde_json::Value;
use std::sync::Arc;
use tokio::net::TcpListener;

async fn spawn_test_server() -> (String, Arc<EngineState>) {
    let state = Arc::new(EngineState::new());
    let now = now_ms();

    // 预灌 BTCUSDT 新鲜数据，避免触发外网 REST。
    state.touch_book(&(Venue::Spot, "BTCUSDT".into()));
    if let Some(mut b) = state.books.get_mut(&(Venue::Spot, "BTCUSDT".into())) {
        b.set_depth(vec![(87000.0, 1.5), (86999.0, 2.0)], vec![(87001.0, 1.2), (87002.0, 3.0)], now);
        b.push_trade(Trade { aggregate_id: None, price: 87000.5, qty: 0.25, buy: false, t_ms: now - 100 });
        b.push_trade(Trade { aggregate_id: None, price: 87001.0, qty: 0.10, buy: true, t_ms: now });
        b.ws_ms = now;
    }

    state.touch_kline(&(Venue::Spot, "BTCUSDT".into(), "1h"));
    if let Some(mut k) = state.klines.get_mut(&(Venue::Spot, "BTCUSDT".into(), "1h")) {
        k.replace_all(
            vec![
                Candle { t: 1_700_000_000, o: 86000.0, h: 87200.0, l: 85900.0, c: 87000.0, v: 120.5 },
                Candle { t: 1_700_003_600, o: 87000.0, h: 87500.0, l: 86800.0, c: 87300.0, v: 98.2 },
            ],
            200,
            now,
        );
        k.ws_ms = now;
    }

    for sym in ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "DOGEUSDT"] {
        state.touch_quote(&(Venue::Spot, sym.into()));
        state.apply_quote(Venue::Spot, sym, 100.0, 95.0, Some(5.26));
    }

    let ctx = Arc::new(AppCtx {
        state: state.clone(),
        rest: Arc::new(BinanceRest::new()),
        ws: Arc::new(WsHub::new(state.clone(), true)),
        tz_offset_min: 480,
    });
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = listener.local_addr().unwrap();
    tokio::spawn(async move {
        let _ = axum::serve(listener, build_router(ctx)).await;
    });
    (format!("http://{addr}"), state)
}

#[tokio::test]
async fn all_endpoints_match_contract() {
    let (base, state) = spawn_test_server().await;
    let client = reqwest::Client::builder().no_proxy().build().unwrap();

    // 1. /rs/health
    let h: Value = client.get(format!("{base}/rs/health")).send().await.unwrap().json().await.unwrap();
    assert_eq!(h["ok"], true);
    assert_eq!(h["engine"], "prismquant-engine-rs");
    assert_eq!(h["version"], "0.1.0");
    assert!(h["pid"].as_u64().unwrap() > 0);
    assert!(h["uptime_sec"].is_u64());
    assert!(h["active_ws"].is_u64());
    assert_eq!(h["cached_books"], 1);
    assert_eq!(h["cached_klines"], 1);

    // 2. /rs/terminal/book-trades
    let bt: Value = client
        .get(format!("{base}/rs/terminal/book-trades?market=crypto&symbol=BTCUSDT&venue=binance"))
        .send()
        .await
        .unwrap()
        .json()
        .await
        .unwrap();
    assert_eq!(bt["ok"], true);
    assert_eq!(bt["source"], "rust_engine");
    let book = &bt["book"];
    assert_eq!(book["symbol"], "BTCUSDT");
    assert_eq!(book["venue"], "binance");
    assert_eq!(book["depth_mode"], "l2_orderbook");
    assert_eq!(book["bid"], 87000.0);
    assert_eq!(book["ask"], 87001.0);
    assert!(book["spread_bps"].as_f64().unwrap() > 0.0);
    assert_eq!(book["bids"][0][0], 87000.0);
    assert_eq!(book["bids"][0][1], 1.5);
    assert_eq!(book["asks"][0][0], 87001.0);
    assert_eq!(book["asks"][0][1], 1.2);
    let tr0 = &book["recent_trades"][0];
    let tr1 = &book["recent_trades"][1];
    assert_eq!(tr0["side"], "buy");
    assert_eq!(tr0["is_buyer_maker"], false);
    assert_eq!(tr1["side"], "sell");
    assert_eq!(tr1["is_buyer_maker"], true);
    assert!(tr0["price"].as_f64().unwrap() > 0.0);
    assert!(tr0["qty"].as_f64().unwrap() > 0.0);
    assert!(tr0["t"].as_i64().unwrap() > 0);
    assert!(book["updated_ms"].as_i64().unwrap() > 0);

    // 3. /rs/terminal/klines（t 必须是秒级整数）
    let kl: Value = client
        .get(format!("{base}/rs/terminal/klines?market=crypto&symbol=BTCUSDT&interval=1h&limit=200&venue=binance"))
        .send()
        .await
        .unwrap()
        .json()
        .await
        .unwrap();
    assert_eq!(kl["ok"], true);
    assert_eq!(kl["source"], "rust_engine");
    assert_eq!(kl["klines"]["symbol"], "BTCUSDT");
    assert_eq!(kl["klines"]["interval"], "1h");
    let c0 = &kl["klines"]["candles"][0];
    assert_eq!(c0["t"].as_i64(), Some(1_700_000_000));
    assert!(c0["t"].as_i64().unwrap() < 10_000_000_000);
    assert_eq!(c0["o"], 86000.0);
    assert_eq!(c0["h"], 87200.0);
    assert_eq!(c0["l"], 85900.0);
    assert_eq!(c0["c"], 87000.0);
    assert_eq!(c0["v"], 120.5);

    // 4. /rs/realtime/mtm
    let mtm: Value = client
        .get(format!("{base}/rs/realtime/mtm?domain=crypto"))
        .send()
        .await
        .unwrap()
        .json()
        .await
        .unwrap();
    assert_eq!(mtm["ok"], true);
    assert_eq!(mtm["source"], "rust_engine");
    assert_eq!(mtm["mtm"]["quotes"]["BTCUSDT"]["price"], 100.0);
    assert_eq!(mtm["mtm"]["quotes"]["BTCUSDT"]["change_pct"], 5.26);

    // 5. 非 crypto / 不支持的 venue 应返回 400（供桌面端回落 Python）
    let bad_mkt = client
        .get(format!("{base}/rs/terminal/book-trades?market=tradfi&symbol=NVDA"))
        .send()
        .await
        .unwrap();
    assert_eq!(bad_mkt.status(), 400);
    let bad_venue = client
        .get(format!("{base}/rs/terminal/book-trades?market=crypto&symbol=BTCUSDT&venue=okx"))
        .send()
        .await
        .unwrap();
    assert_eq!(bad_venue.status(), 400);

    // 6. /rs/events SSE
    let mut sse_resp = client.get(format!("{base}/rs/events")).send().await.unwrap();
    assert_eq!(sse_resp.status(), 200);
    let ct = sse_resp.headers().get("content-type").unwrap().to_str().unwrap().to_string();
    assert!(ct.contains("text/event-stream"), "unexpected content-type: {ct}");
    // 推送一条事件并确认客户端收到
    state.publish("quote", r#"{"symbol":"BTCUSDT","price":87001.0}"#.into());
    let chunk = tokio::time::timeout(std::time::Duration::from_secs(2), sse_resp.chunk())
        .await
        .unwrap()
        .unwrap()
        .unwrap();
    let text = String::from_utf8_lossy(&chunk);
    assert!(text.contains("event: quote") && text.contains("BTCUSDT"), "unexpected SSE frame: {text}");
}
