//! 本地低内存 HTTP + SSE 热网关（Axum）。
//! 端点契约：
//! - GET /rs/health
//! - GET /rs/terminal/book-trades?market=crypto&symbol=BTCUSDT&venue=binance
//! - GET /rs/terminal/klines?market=crypto&symbol=BTCUSDT&interval=1h&limit=200&venue=binance
//! - GET /rs/realtime/mtm?domain=crypto
//! - GET /rs/events  (text/event-stream)

use crate::binance::{BinanceRest, WsHub, DEFAULT_MTM_SYMBOLS};
use crate::state::{Candle, EngineState, Venue, MAX_CANDLES};
use crate::util::{display_pair, fmt_hhmmss, normalize_interval, normalize_symbol, now_ms, price_decimals, qty_decimals, round_to};
use crate::win;
use axum::extract::{Query, State};
use axum::http::StatusCode;
use axum::response::sse::{Event, KeepAlive, Sse};
use axum::response::{IntoResponse, Json};
use axum::routing::get;
use axum::Router;
use serde_json::{json, Map, Value};
use std::collections::HashMap;
use std::convert::Infallible;
use std::sync::atomic::Ordering;
use std::sync::Arc;
use std::time::Duration;
use tokio_stream::wrappers::BroadcastStream;
use tokio_stream::{Stream, StreamExt};

pub struct AppCtx {
    pub state: Arc<EngineState>,
    pub rest: Arc<BinanceRest>,
    pub ws: Arc<WsHub>,
    pub tz_offset_min: i32,
}

pub fn build_router(ctx: Arc<AppCtx>) -> Router {
    Router::new()
        .route("/rs/health", get(health))
        .route("/rs/terminal/book-trades", get(book_trades))
        .route("/rs/terminal/klines", get(klines))
        .route("/rs/realtime/mtm", get(realtime_mtm))
        .route("/rs/events", get(sse_events))
        .with_state(ctx)
}

fn is_crypto_market(raw: Option<&str>) -> bool {
    matches!(raw.unwrap_or("crypto").trim().to_ascii_lowercase().as_str(), "" | "crypto" | "spot" | "futures" | "perp")
}

fn err_json(status: StatusCode, msg: &str) -> (StatusCode, Json<Value>) {
    (status, Json(json!({"ok": false, "source": "rust_engine", "error": msg})))
}

async fn health(State(ctx): State<Arc<AppCtx>>) -> Json<Value> {
    Json(json!({
        "ok": true,
        "engine": "prismquant-engine-rs",
        "version": env!("CARGO_PKG_VERSION"),
        "pid": std::process::id(),
        "uptime_sec": ctx.state.started.elapsed().as_secs(),
        "active_ws": ctx.state.active_ws.load(Ordering::Relaxed),
        "cached_books": ctx.state.books.len(),
        "cached_klines": ctx.state.klines.len(),
        "cached_quotes": ctx.state.quotes.len(),
        "rss_mb": win::rss_mb(),
    }))
}

async fn book_trades(State(ctx): State<Arc<AppCtx>>, Query(q): Query<HashMap<String, String>>) -> impl IntoResponse {
    if !is_crypto_market(q.get("market").map(|s| s.as_str())) {
        return err_json(StatusCode::BAD_REQUEST, "only crypto market is served by rust engine").into_response();
    }
    let Some(venue) = Venue::parse(q.get("venue").map(|s| s.as_str())) else {
        return err_json(StatusCode::BAD_REQUEST, "unsupported venue").into_response();
    };
    let Some(symbol) = normalize_symbol(q.get("symbol").map(|s| s.as_str()).unwrap_or("BTCUSDT")) else {
        return err_json(StatusCode::BAD_REQUEST, "invalid symbol").into_response();
    };

    let key = (venue, symbol.clone());
    let (created, evicted) = ctx.state.touch_book(&key);
    for (ev_v, ev_s) in evicted {
        ctx.ws.unsubscribe_book(ev_v, &ev_s);
    }
    if created {
        ctx.ws.subscribe_book(venue, &symbol);
    }
    ctx.rest.ensure_book(&ctx.state, venue, &symbol).await;

    let Some(book) = ctx.state.books.get(&key).map(|b| b.clone()) else {
        return err_json(StatusCode::SERVICE_UNAVAILABLE, "book unavailable").into_response();
    };
    if book.bids.is_empty() || book.asks.is_empty() ||
        now_ms() - book.ws_ms.max(book.rest_ms) >= crate::binance::BOOK_STALE_MS {
        return err_json(StatusCode::SERVICE_UNAVAILABLE, "upstream depth empty").into_response();
    }

    let bid = book.best_bid().map(|x| x.0).unwrap_or(0.0);
    let ask = book.best_ask().map(|x| x.0).unwrap_or(0.0);
    let bid_sz = book.best_bid().map(|x| x.1).unwrap_or(0.0);
    let ask_sz = book.best_ask().map(|x| x.1).unwrap_or(0.0);
    let mid = book.mid();
    let p_dec = price_decimals(mid);
    let q_dec = qty_decimals(mid);
    let bids: Vec<[f64; 2]> = book.bids.iter().map(|&(p, q)| [p, q]).collect();
    let asks: Vec<[f64; 2]> = book.asks.iter().map(|&(p, q)| [p, q]).collect();
    let recent_trades: Vec<Value> = book
        .trades
        .iter()
        .map(|tr| {
            json!({
                "price": tr.price,
                "qty": tr.qty,
                "amount": tr.qty,
                "side": if tr.buy { "buy" } else { "sell" },
                "is_buyer_maker": !tr.buy,
                "t": tr.t_ms,
                "ts_ms": tr.t_ms,
                "time": fmt_hhmmss(tr.t_ms, ctx.tz_offset_min),
            })
        })
        .collect();

    Json(json!({
        "ok": true,
        "source": "rust_engine",
        "book": {
            "symbol": symbol,
            "display_symbol": display_pair(&symbol),
            "market": "crypto",
            "venue": venue.as_str(),
            "depth_mode": "l2_orderbook",
            "feed_source": if venue == Venue::Spot { "binance_spot_l2" } else { "binance_perpetual_l2" },
            "product_type": if venue == Venue::Spot { "spot" } else { "perpetual" },
            "size_unit": "base",
            "base_currency": symbol.trim_end_matches("USDT"),
            "tape_mode": "tick_live",
            "healthy": true,
            "bid": bid,
            "ask": ask,
            "bid_size": bid_sz,
            "ask_size": ask_sz,
            "mid_price": round_to(mid, p_dec),
            "last_price": book.last_price(),
            "spread_bps": book.spread_bps(),
            "price_decimals": p_dec,
            "qty_decimals": q_dec,
            "bids": bids,
            "asks": asks,
            "recent_trades": recent_trades,
            "updated_ms": if book.updated_ms > 0 { book.updated_ms } else { now_ms() },
            "quote_time_ms": book.trades.front().map(|t| t.t_ms).unwrap_or(book.updated_ms),
        }
    }))
    .into_response()
}

#[derive(serde::Serialize)]
struct Chart {
    symbol: String,
    interval: &'static str,
    market: &'static str,
    product_type: &'static str,
    feed_source: &'static str,
    venue: &'static str,
    candles: Vec<Candle>,
    from_snapshot: bool,
    updated_ms: i64,
}

#[derive(serde::Serialize)]
struct ChartResponse {
    ok: bool,
    source: &'static str,
    klines: Chart,
}

async fn klines(State(ctx): State<Arc<AppCtx>>, Query(q): Query<HashMap<String, String>>) -> impl IntoResponse {
    if !is_crypto_market(q.get("market").map(|s| s.as_str())) {
        return err_json(StatusCode::BAD_REQUEST, "only crypto market is served by rust engine").into_response();
    }
    let Some(venue) = Venue::parse(q.get("venue").map(|s| s.as_str())) else {
        return err_json(StatusCode::BAD_REQUEST, "unsupported venue").into_response();
    };
    let Some(symbol) = normalize_symbol(q.get("symbol").map(|s| s.as_str()).unwrap_or("BTCUSDT")) else {
        return err_json(StatusCode::BAD_REQUEST, "invalid symbol").into_response();
    };
    let Some(interval) = normalize_interval(q.get("interval").map(|s| s.as_str()).unwrap_or("1h")) else {
        return err_json(StatusCode::BAD_REQUEST, "unsupported interval").into_response();
    };
    let limit = q
        .get("limit")
        .and_then(|s| s.parse::<usize>().ok())
        .unwrap_or(200)
        .clamp(1, MAX_CANDLES);

    let key = (venue, symbol.clone(), interval);
    let (created, evicted) = ctx.state.touch_kline(&key);
    for (ev_v, ev_s, ev_iv) in evicted {
        ctx.ws.unsubscribe_kline(ev_v, &ev_s, ev_iv);
    }
    if created {
        ctx.ws.subscribe_kline(venue, &symbol, interval);
    }
    ctx.rest.ensure_klines(&ctx.state, venue, &symbol, interval, limit).await;

    let (candles, from_snapshot, updated_ms) = match ctx.state.klines.get(&key) {
        Some(series) => {
            if series.depth == 0 || now_ms() - series.ws_ms.max(series.rest_ms) >= crate::binance::KLINE_STALE_MS {
                return err_json(StatusCode::SERVICE_UNAVAILABLE, "行情正在重新同步").into_response();
            }
            let skip = series.candles.len().saturating_sub(limit);
            // 只在锁内复制紧凑的柱数据，离开锁后直接序列化，避免逐柱构建键值树。
            (series.candles.range(skip..).copied().collect(), series.from_snapshot, series.ws_ms.max(series.rest_ms))
        }
        None => (Vec::new(), false, 0),
    };
    if candles.is_empty() {
        return err_json(StatusCode::SERVICE_UNAVAILABLE, "kline upstream empty").into_response();
    }

    Json(ChartResponse {
        ok: true,
        source: "rust_engine",
        klines: Chart {
            symbol,
            interval,
            market: "crypto",
            product_type: if venue == Venue::Spot { "spot" } else { "perpetual" },
            feed_source: if venue == Venue::Spot { "binance_spot_klines" } else { "binance_perpetual_klines" },
            venue: venue.as_str(),
            candles,
            from_snapshot,
            updated_ms,
        },
    }).into_response()
}

async fn realtime_mtm(State(ctx): State<Arc<AppCtx>>, Query(q): Query<HashMap<String, String>>) -> impl IntoResponse {
    let domain = q.get("domain").map(|s| s.trim().to_ascii_lowercase()).unwrap_or_else(|| "crypto".into());
    if !domain.is_empty() && domain != "crypto" {
        return err_json(StatusCode::BAD_REQUEST, "only crypto domain is served by rust engine").into_response();
    }
    let Some(venue) = Venue::parse(q.get("venue").map(|s| s.as_str())) else {
        return err_json(StatusCode::BAD_REQUEST, "unsupported venue").into_response();
    };
    let symbols: Vec<String> = match q.get("symbols") {
        Some(raw) if !raw.trim().is_empty() => raw
            .split(',')
            .filter_map(normalize_symbol)
            .take(32)
            .collect(),
        _ => DEFAULT_MTM_SYMBOLS.iter().map(|s| (*s).to_string()).collect(),
    };
    if symbols.is_empty() {
        return err_json(StatusCode::BAD_REQUEST, "empty symbol list").into_response();
    }

    for sym in &symbols {
        let key = (venue, sym.clone());
        let (created, evicted) = ctx.state.touch_quote(&key);
        for (ev_v, ev_s) in evicted {
            ctx.ws.unsubscribe_quote(ev_v, &ev_s);
        }
        if created {
            ctx.ws.subscribe_quote(venue, sym);
        }
    }
    ctx.rest.ensure_quotes(&ctx.state, venue, &symbols).await;

    let mut quotes = Map::new();
    for sym in &symbols {
        if let Some(qt) = ctx.state.quotes.get(&(venue, sym.clone())) {
            if qt.price > 0.0 {
                quotes.insert(
                    sym.clone(),
                    json!({
                        "price": qt.price,
                        "change_pct": qt.change_pct,
                        "updated_ms": qt.updated_ms,
                    }),
                );
            }
        }
    }
    if quotes.is_empty() {
        return err_json(StatusCode::SERVICE_UNAVAILABLE, "mtm quotes unavailable").into_response();
    }

    Json(json!({
        "ok": true,
        "source": "rust_engine",
        "mtm": {
            "domain": "crypto",
            "venue": venue.as_str(),
            "quotes": quotes,
            "updated_ms": now_ms(),
        }
    }))
    .into_response()
}

async fn sse_events(State(ctx): State<Arc<AppCtx>>) -> Sse<impl Stream<Item = Result<Event, Infallible>>> {
    let rx = ctx.state.events.subscribe();
    let stream = BroadcastStream::new(rx).filter_map(|res| match res {
        Ok(msg) => Some(Ok(Event::default().event(msg.0).data(msg.1.as_str()))),
        // 慢消费者直接跳过积压帧，绝不阻塞行情主路径
        Err(_) => None,
    });
    Sse::new(stream).keep_alive(KeepAlive::new().interval(Duration::from_secs(15)).text("hb"))
}
