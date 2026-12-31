//! Binance REST 冷启与 tokio-tungstenite 异步 WebSocket 订阅中心。
//! - 现货优先使用币安公开行情站获取历史，实时推送使用公开行情流。
//! - 合约走 `fapi.binance.com` / `fstream.binance.com`
//! - 桌面端只连接指定代理，支持断线退避重连与动态按需订阅。

use crate::log;
use crate::proxy::connect_via_proxy;
use crate::state::{Candle, EngineState, Trade, Venue, MAX_CANDLES, MAX_DEPTH_LEVELS, MAX_TRADES};
use crate::util::{normalize_interval, now_ms, num, truthy};
use dashmap::DashMap;
use futures_util::{SinkExt, StreamExt};
use serde_json::{json, Value};
use std::collections::HashSet;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::Arc;
use std::time::Duration;
use tokio::net::TcpStream;
use tokio::sync::{mpsc, Mutex};
use tokio_tungstenite::tungstenite::Message;
use tokio_tungstenite::{MaybeTlsStream, WebSocketStream};
use url::Url;

pub const DEFAULT_MTM_SYMBOLS: [&str; 6] = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "DOGEUSDT"];
pub const BOOK_STALE_MS: i64 = 4_000;
pub const KLINE_STALE_MS: i64 = 30_000;
pub const QUOTE_STALE_MS: i64 = 20_000;

const SPOT_REST_BASES: [&str; 2] = ["https://api.binance.com", "https://data-api.binance.vision"];
const FUTURES_REST_BASES: [&str; 1] = ["https://fapi.binance.com"];
const SPOT_WS_URLS: [&str; 3] = [
    "wss://stream.binance.com/stream",
    "wss://data-stream.binance.vision/stream",
    "wss://stream.binance.com:9443/stream",
];
const FUTURES_WS_URLS: [&str; 1] = ["wss://fstream.binance.com/stream"];

/// 仅在默认首图没有可用快照时分四段请求，缩短大响应的传输等待。
async fn fetch_first_chart(client: &reqwest::Client, now: i64) -> reqwest::Result<Vec<Candle>> {
    const HOUR: i64 = 3_600_000;
    let boundary = now / HOUR * HOUR;
    let part = |offset: i64| async move {
        let mut url = format!("{}/api/v3/klines?symbol=BTCUSDT&interval=1h&limit=200", SPOT_REST_BASES[0]);
        if offset > 0 {
            url.push_str(&format!("&endTime={}", boundary - (offset - 1) * HOUR - 1));
        }
        let response = client.get(url).timeout(Duration::from_secs(2)).send().await?;
        response.error_for_status()?.json::<Vec<Value>>().await
    };
    let (a, b, c, d) = tokio::try_join!(part(600), part(400), part(200), part(0))?;
    let parts = [a, b, c, d];
    if parts.iter().any(|rows| rows.len() != 200) { return Ok(Vec::new()); }
    Ok(parts.iter().flatten().filter_map(parse_rest_candle).collect())
}

fn history_is_newer(latest: &Trade, pushed: &Trade) -> bool {
    latest.t_ms > pushed.t_ms || (latest.t_ms == pushed.t_ms &&
        matches!((latest.aggregate_id, pushed.aggregate_id), (Some(a), Some(b)) if a > b))
}

fn book_ready(book: &crate::state::Book, now: i64) -> bool {
    !book.bids.is_empty() && !book.asks.is_empty()
        && (now - book.rest_ms < 2_500 || (now - book.ws_ms < BOOK_STALE_MS && !book.trades.is_empty()))
}

/// 复用当前行情代理对应的连接池。
pub struct BinanceRest {
    client: std::sync::Mutex<Option<(String, reqwest::Client)>>,
    /// 单飞/冷却时间戳，避免并发重复冷启打爆 REST。
    book_inflight: DashMap<(Venue, String), Arc<Mutex<()>>>,
    kline_inflight: DashMap<(Venue, String, &'static str), Arc<Mutex<()>>>,
    first_retry_ms: AtomicU64,
    quote_lock: Mutex<i64>,
}

impl BinanceRest {
    pub fn new() -> Self {
        Self {
            client: std::sync::Mutex::new(None),
            book_inflight: DashMap::new(),
            kline_inflight: DashMap::new(),
            first_retry_ms: AtomicU64::new(0),
            quote_lock: Mutex::new(0),
        }
    }

    fn client_for(&self, pin: &str) -> Result<reqwest::Client, String> {
        let mut slot = self.client.lock().map_err(|_| "行情连接池不可用")?;
        if let Some((previous, client)) = slot.as_ref() {
            if previous == pin {
                return Ok(client.clone());
            }
        }
        let builder = reqwest::Client::builder()
            .timeout(Duration::from_secs(5))
            .connect_timeout(Duration::from_secs(4))
            .pool_max_idle_per_host(6)
            .redirect(reqwest::redirect::Policy::none())
            .no_proxy()
            .proxy(reqwest::Proxy::all(pin).map_err(|_| "行情代理无效")?);
        let client = builder.build().map_err(|_| "行情连接池初始化失败")?;
        *slot = Some((pin.to_owned(), client.clone()));
        Ok(client)
    }

    async fn get_json(&self, venue: Venue, path_and_query: &str) -> Result<Value, String> {
        let bases = match venue {
            Venue::Spot => &SPOT_REST_BASES[..],
            Venue::Futures => &FUTURES_REST_BASES[..],
        };
        let mut last_err = String::new();
        for base in bases {
            let url = format!("{base}{path_and_query}");
            let pin = market_pin()?;
            match self.client_for(&pin)?.get(&url).send().await {
                Ok(resp) if resp.status().is_success() => match resp.json::<Value>().await {
                    Ok(v) if market_pin()? == pin => return Ok(v),
                    Ok(_) => return Err("行情代理已切换".into()),
                    Err(e) => last_err = format!("{base}: json parse failed: {e}"),
                },
                Ok(resp) => last_err = format!("{base}: http {}", resp.status()),
                Err(e) => last_err = format!("{base}: {e}"),
            }
        }
        Err(last_err)
    }

    /// 冷启订单簿 + 最近成交（WS 新鲜则直接返回）。
    pub async fn ensure_book(&self, state: &EngineState, venue: Venue, sym: &str) {
        let key = (venue, sym.to_string());
        let ready = |now| state.books.get(&key).is_some_and(|b| book_ready(&b, now));
        if ready(now_ms()) {
            return;
        }
        let lock = self.book_inflight.entry(key.clone()).or_insert_with(|| Arc::new(Mutex::new(()))).clone();
        let _guard = lock.lock().await;
        // 双检
        let now = now_ms();
        if ready(now) {
            return;
        }

        let (depth_path, trades_path) = match venue {
            Venue::Spot => (
                format!("/api/v3/depth?symbol={sym}&limit={MAX_DEPTH_LEVELS}"),
                format!("/api/v3/aggTrades?symbol={sym}&limit={MAX_TRADES}"),
            ),
            Venue::Futures => (
                format!("/fapi/v1/depth?symbol={sym}&limit={MAX_DEPTH_LEVELS}"),
                format!("/fapi/v1/aggTrades?symbol={sym}&limit={MAX_TRADES}"),
            ),
        };
        // 深度到达即发布，已有实时成交的读者不必等待历史成交返回。
        let depth = async {
            let depth_res = self.get_json(venue, &depth_path).await;
            if let Ok(d) = depth_res {
                let bids = parse_levels(d.get("bids"));
                let asks = parse_levels(d.get("asks"));
                if !bids.is_empty() && !asks.is_empty() {
                    let ts = now_ms();
                    if let Some(mut b) = state.books.get_mut(&key) {
                        let sequence = d.get("lastUpdateId").and_then(Value::as_u64).unwrap_or(0);
                        if b.ws_ms < now && sequence >= b.depth_sequence {
                            b.depth_sequence = sequence;
                            b.set_depth(bids, asks, ts);
                            b.rest_ms = ts;
                        }
                    }
                }
            } else if let Err(e) = depth_res {
                log!("REST depth {venue:?} {sym} failed: {e}");
            }
        };
        let (_, trades_res) = tokio::join!(depth, self.get_json(venue, &trades_path));
        if let Ok(Value::Array(arr)) = trades_res {
            let trades: Vec<Trade> = arr.iter().filter_map(parse_rest_trade).collect();
            if !trades.is_empty() {
                if let Some(mut b) = state.books.get_mut(&key) {
                    // 深度推送可能慢于首笔成交，补历史时不得覆盖较新的推送。
                    if b.trades.is_empty() || (now_ms() - b.ws_ms >= BOOK_STALE_MS
                        && trades.last().zip(b.trades.front()).is_some_and(|(last, front)| history_is_newer(last, front))) {
                        b.replace_trades(trades);
                    } else {
                        b.backfill_trades(trades);
                    }
                }
            }
        }
    }

    /// 正常退出时保留末次真实采样时间，避免将关机时间当作行情更新时间。
    pub fn save_first_chart(&self, state: &EngineState) {
        let Some(series) = state.klines.get(&(Venue::Spot, "BTCUSDT".to_owned(), "1h")) else { return };
        if series.depth < 800 || series.from_snapshot { return; }
        let stamp = series.rest_ms.max(series.ws_ms);
        let rows = series.candles.range(series.candles.len().saturating_sub(800)..).copied().collect::<Vec<_>>();
        drop(series);
        let _ = crate::first_chart::save(stamp, &rows);
    }

    /// 冷启 K 线序列。
    pub async fn ensure_klines(&self, state: &EngineState, venue: Venue, sym: &str, interval: &'static str, limit: usize) {
        let want = limit.clamp(10, MAX_CANDLES);
        let key = (venue, sym.to_string(), interval);
        let now = now_ms();
        let fresh = state
            .klines
            .get(&key)
            .map(|s| s.depth >= want && !s.candles.is_empty() && (now - s.ws_ms < KLINE_STALE_MS || now - s.rest_ms < 10_000))
            .unwrap_or(false);
        if fresh {
            return;
        }
        let lock = self.kline_inflight.entry(key.clone()).or_insert_with(|| Arc::new(Mutex::new(()))).clone();
        let _guard = lock.lock().await;
        let now = now_ms();
        let still_stale = state
            .klines
            .get(&key)
            .map(|s| s.depth < want || s.candles.is_empty() || (now - s.ws_ms >= KLINE_STALE_MS && now - s.rest_ms >= 10_000))
            .unwrap_or(true);
        if !still_stale {
            return;
        }
        let fetch_n = want.max(200).min(MAX_CANDLES);
        let initial = venue == Venue::Spot && sym == "BTCUSDT" && interval == "1h" && fetch_n == 800
            && std::env::var("PRISMQUANT_RS_WARM_SPOT").as_deref() == Ok("1")
            && state.klines.get(&key).is_some_and(|s| s.depth == 0 && s.candles.is_empty());
        let deadline = tokio::time::Instant::now() + Duration::from_secs(5);
        let mut result = None;
        if initial {
            let Ok(pin) = market_pin() else { return };
            if let Some((stamp, rows)) = crate::first_chart::load(now) {
                // 复用与内存相同的十秒有效期。跨整点时即使未过期，也必须先读取新一根。
                if now - stamp < 10_000 && now / 3_600_000 == stamp / 3_600_000 {
                    if let Some(mut s) = state.klines.get_mut(&key) {
                        if s.candles.is_empty() {
                            s.replace_all(rows, fetch_n, stamp);
                            s.from_snapshot = true;
                            return;
                        }
                    }
                } else {
                    let count = (now / 3_600_000 - stamp / 3_600_000 + 2) as usize;
                    if let Some(tail) = self.fetch_candles(venue, sym, interval, count).await {
                        result = crate::first_chart::join(rows, tail, now_ms());
                    }
                }
            } else {
                let Ok(client) = self.client_for(&pin) else { return };
                if (now as u64) < self.first_retry_ms.load(Ordering::Relaxed) { return; }
                match fetch_first_chart(&client, now).await {
                    Ok(rows) if crate::first_chart::valid(&rows, now_ms()) => result = Some(rows),
                    Err(e) if e.status().is_some_and(|s| matches!(s.as_u16(), 418 | 429)) => {
                        self.first_retry_ms.store(now_ms() as u64 + 60_000, Ordering::Relaxed);
                        return;
                    }
                    _ => {} // 读取失败、缺段或跨整点时，回退至单次全量读取。
                }
                if market_pin().as_ref() != Ok(&pin) { return; }
            }
        }
        let candles = match result {
            Some(rows) => rows,
            None => {
                let request = self.fetch_candles(venue, sym, interval, fetch_n);
                let rows = if initial {
                    // 桌面首图在 5.5 秒回退，为本机序列化和传输保留余量。
                    tokio::time::timeout_at(deadline, request).await.ok().flatten()
                } else {
                    request.await
                };
                let Some(rows) = rows else { return };
                rows
            }
        };
        let stamp = now_ms();
        if initial {
            // 单次回退也必须满足与分段请求相同的完整性要求。
            if !crate::first_chart::valid(&candles, stamp) { return; }
            let _ = crate::first_chart::save(stamp, &candles);
        }
        if let Some(mut s) = state.klines.get_mut(&key) {
            let newest = s.candles.back().copied().filter(|_| s.ws_ms >= now);
            s.replace_all(candles, fetch_n, stamp);
            if let Some(c) = newest { s.upsert(c); }
        }
    }

    async fn fetch_candles(&self, venue: Venue, sym: &str, interval: &str, count: usize) -> Option<Vec<Candle>> {
        let path = match venue {
            Venue::Spot => format!("/api/v3/klines?symbol={sym}&interval={interval}&limit={count}"),
            Venue::Futures => format!("/fapi/v1/klines?symbol={sym}&interval={interval}&limit={count}"),
        };
        match self.get_json(venue, &path).await {
            Ok(Value::Array(arr)) => {
                let rows: Vec<Candle> = arr.iter().filter_map(parse_rest_candle).collect();
                (!rows.is_empty()).then_some(rows)
            }
            Ok(_) => None,
            Err(e) => {
                log!("REST klines {venue:?} {sym} {interval} failed: {e}");
                None
            }
        }
    }

    /// 批量冷启 24h 行情（MTM 报价）。
    pub async fn ensure_quotes(&self, state: &EngineState, venue: Venue, symbols: &[String]) {
        let now = now_ms();
        let need_any = symbols.iter().any(|sym| {
            state
                .quotes
                .get(&(venue, sym.clone()))
                .map(|q| q.price <= 0.0 || now - q.updated_ms >= QUOTE_STALE_MS)
                .unwrap_or(true)
        });
        if !need_any {
            return;
        }
        let mut last_fetch = self.quote_lock.lock().await;
        if now_ms() - *last_fetch < 2_500 {
            return;
        }
        *last_fetch = now_ms();

        let path = match venue {
            Venue::Spot => {
                let list = json!(symbols).to_string();
                let encoded: String = url::form_urlencoded::byte_serialize(list.as_bytes()).collect();
                format!("/api/v3/ticker/24hr?symbols={encoded}")
            }
            Venue::Futures => "/fapi/v1/ticker/24hr".to_string(),
        };
        let want: HashSet<&str> = symbols.iter().map(|s| s.as_str()).collect();
        match self.get_json(venue, &path).await {
            Ok(Value::Array(arr)) => {
                for item in arr {
                    let Some(sym) = item.get("symbol").and_then(|v| v.as_str()) else { continue };
                    if !want.contains(sym) {
                        continue;
                    }
                    let px = item.get("lastPrice").and_then(num).unwrap_or(0.0);
                    let open = item.get("openPrice").and_then(num).unwrap_or(0.0);
                    let pct = item.get("priceChangePercent").and_then(num);
                    if px > 0.0 {
                        state.apply_quote(venue, sym, px, open, pct);
                    }
                }
            }
            Ok(_) => {}
            Err(e) => log!("REST ticker/24hr {venue:?} failed: {e}"),
        }
    }

    pub fn prune_inflight(&self, state: &EngineState) {
        self.book_inflight.retain(|k, _| state.books.contains_key(k));
        self.kline_inflight.retain(|k, _| state.klines.contains_key(k));
    }
}

impl Default for BinanceRest {
    fn default() -> Self {
        Self::new()
    }
}

enum SubCmd {
    Add(String),
    Remove(String),
}

struct VenueFeed {
    tx: mpsc::UnboundedSender<SubCmd>,
    subscribed: DashMap<String, ()>,
    started: AtomicBool,
}

/// 按 Venue（Spot / Futures）按需维护单条多路复用 Binance WebSocket 连接。
pub struct WsHub {
    spot: VenueFeed,
    futures: VenueFeed,
    state: Arc<EngineState>,
    disabled: bool,
}

impl WsHub {
    pub fn new(state: Arc<EngineState>, force_disable: bool) -> Self {
        let env_disable = std::env::var("PRISMQUANT_RS_NO_WS").map(|v| truthy(&v)).unwrap_or(false);
        let disabled = force_disable || env_disable;
        let (stx, srx) = mpsc::unbounded_channel();
        let (ftx, frx) = mpsc::unbounded_channel();
        let hub = Self {
            spot: VenueFeed { tx: stx, subscribed: DashMap::new(), started: AtomicBool::new(false) },
            futures: VenueFeed { tx: ftx, subscribed: DashMap::new(), started: AtomicBool::new(false) },
            state,
            disabled,
        };
        if !disabled {
            hub.spawn_runner(Venue::Spot, srx);
            hub.spawn_runner(Venue::Futures, frx);
        }
        hub
    }

    fn feed(&self, venue: Venue) -> &VenueFeed {
        match venue {
            Venue::Spot => &self.spot,
            Venue::Futures => &self.futures,
        }
    }

    fn spawn_runner(&self, venue: Venue, rx: mpsc::UnboundedReceiver<SubCmd>) {
        // 延后到真正有订阅时再连 WS，空闲冷启零网络连接、零 CPU。
        let feed = match venue {
            Venue::Spot => &self.spot,
            Venue::Futures => &self.futures,
        };
        if feed.started.swap(true, Ordering::SeqCst) {
            return;
        }
        let state = self.state.clone();
        tokio::spawn(run_venue_ws(venue, state, rx));
    }

    pub fn subscribe(&self, venue: Venue, stream: String) {
        if self.disabled {
            return;
        }
        let feed = self.feed(venue);
        if feed.subscribed.insert(stream.clone(), ()).is_none() {
            let _ = feed.tx.send(SubCmd::Add(stream));
        }
    }

    pub fn unsubscribe(&self, venue: Venue, stream: String) {
        if self.disabled {
            return;
        }
        let feed = self.feed(venue);
        if feed.subscribed.remove(&stream).is_some() {
            let _ = feed.tx.send(SubCmd::Remove(stream));
        }
    }

    pub fn subscribe_book(&self, venue: Venue, sym: &str) {
        let lower = sym.to_ascii_lowercase();
        self.subscribe(venue, format!("{lower}@depth20@100ms"));
        self.subscribe(venue, format!("{lower}@aggTrade"));
    }

    pub fn unsubscribe_book(&self, venue: Venue, sym: &str) {
        let lower = sym.to_ascii_lowercase();
        self.unsubscribe(venue, format!("{lower}@depth20@100ms"));
        self.unsubscribe(venue, format!("{lower}@aggTrade"));
    }

    pub fn subscribe_kline(&self, venue: Venue, sym: &str, interval: &str) {
        let lower = sym.to_ascii_lowercase();
        self.subscribe(venue, format!("{lower}@kline_{interval}"));
    }

    pub fn unsubscribe_kline(&self, venue: Venue, sym: &str, interval: &str) {
        let lower = sym.to_ascii_lowercase();
        self.unsubscribe(venue, format!("{lower}@kline_{interval}"));
    }

    pub fn subscribe_quote(&self, venue: Venue, sym: &str) {
        let lower = sym.to_ascii_lowercase();
        self.subscribe(venue, format!("{lower}@ticker"));
    }

    pub fn unsubscribe_quote(&self, venue: Venue, sym: &str) {
        let lower = sym.to_ascii_lowercase();
        self.unsubscribe(venue, format!("{lower}@ticker"));
    }
}

async fn run_venue_ws(venue: Venue, state: Arc<EngineState>, mut rx: mpsc::UnboundedReceiver<SubCmd>) {
    let mut active_streams: HashSet<String> = HashSet::new();
    let req_id = AtomicU64::new(1);
    let urls = match venue {
        Venue::Spot => &SPOT_WS_URLS[..],
        Venue::Futures => &FUTURES_WS_URLS[..],
    };
    let mut backoff_sec = 1u64;
    let mut url_idx = 0usize;

    loop {
        // 没有订阅时静默阻塞等待，零 CPU、零无效重连。
        if active_streams.is_empty() {
            match rx.recv().await {
                Some(SubCmd::Add(s)) => {
                    active_streams.insert(s);
                }
                Some(SubCmd::Remove(s)) => {
                    active_streams.remove(&s);
                    continue;
                }
                None => return,
            }
            // 合并同批瞬间到达的订阅命令，减少 SUBSCRIBE 往返。
            while let Ok(cmd) = rx.try_recv() {
                match cmd {
                    SubCmd::Add(s) => {
                        active_streams.insert(s);
                    }
                    SubCmd::Remove(s) => {
                        active_streams.remove(&s);
                    }
                }
            }
            if active_streams.is_empty() {
                continue;
            }
        }

        let ws_url = urls[url_idx % urls.len()];
        url_idx = url_idx.wrapping_add(1);
        let route = market_pin();
        // 小批量现货订阅随握手发送，首次盘口无需再等一个订阅往返。
        let initial = if venue == Venue::Spot && active_streams.len() <= 32 {
            let streams = active_streams.iter().map(String::as_str).collect::<Vec<_>>().join("/");
            Some(format!("{ws_url}?streams={streams}"))
        } else {
            None
        };
        match connect_ws(initial.as_deref().unwrap_or(ws_url), &route).await {
            Ok(ws) => {
                backoff_sec = 1;
                state.active_ws.fetch_add(1, Ordering::Relaxed);
                log!("WS connected: {ws_url} ({} streams)", active_streams.len());
                let (mut write, mut read) = ws.split();

                if initial.is_none() {
                    let init_list: Vec<String> = active_streams.iter().cloned().collect();
                    let msg = json!({
                        "method": "SUBSCRIBE",
                        "params": init_list,
                        "id": req_id.fetch_add(1, Ordering::Relaxed),
                    })
                    .to_string();
                    if let Err(e) = write.send(Message::Text(msg.into())).await {
                        log!("WS initial SUBSCRIBE failed: {e}");
                        state.active_ws.fetch_sub(1, Ordering::Relaxed);
                        tokio::time::sleep(Duration::from_secs(backoff_sec)).await;
                        continue;
                    }
                }

                let mut route_check = tokio::time::interval(Duration::from_millis(500));
                let mut idle_ping = tokio::time::interval(Duration::from_secs(20));
                idle_ping.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Delay);

                loop {
                    tokio::select! {
                        _ = route_check.tick() => {
                            if market_pin() != route { break; }
                        }
                        cmd = rx.recv() => {
                            match cmd {
                                Some(SubCmd::Add(s)) => {
                                    if active_streams.insert(s.clone()) {
                                        let m = json!({"method":"SUBSCRIBE","params":[s],"id":req_id.fetch_add(1, Ordering::Relaxed)}).to_string();
                                        if write.send(Message::Text(m.into())).await.is_err() {
                                            break;
                                        }
                                    }
                                }
                                Some(SubCmd::Remove(s)) => {
                                    if active_streams.remove(&s) {
                                        let m = json!({"method":"UNSUBSCRIBE","params":[s],"id":req_id.fetch_add(1, Ordering::Relaxed)}).to_string();
                                        if write.send(Message::Text(m.into())).await.is_err() {
                                            break;
                                        }
                                    }
                                    if active_streams.is_empty() {
                                        let _ = write.send(Message::Close(None)).await;
                                        break;
                                    }
                                }
                                None => {
                                    state.active_ws.fetch_sub(1, Ordering::Relaxed);
                                    return;
                                }
                            }
                        }
                        msg = read.next() => {
                            match msg {
                                Some(Ok(Message::Text(text))) => {
                                    handle_ws_payload(&state, venue, &text);
                                }
                                Some(Ok(Message::Ping(p))) => {
                                    if write.send(Message::Pong(p)).await.is_err() {
                                        break;
                                    }
                                }
                                Some(Ok(Message::Close(_))) | None => break,
                                Some(Err(e)) => {
                                    log!("WS read error ({ws_url}): {e}");
                                    break;
                                }
                                _ => {}
                            }
                        }
                        _ = idle_ping.tick() => {
                            if write.send(Message::Ping(Vec::new().into())).await.is_err() {
                                break;
                            }
                        }
                    }
                }
                state.active_ws.fetch_sub(1, Ordering::Relaxed);
                if active_streams.is_empty() {
                    continue;
                }
            }
            Err(e) => {
                log!("WS connect failed ({ws_url}): {e}; retry in {backoff_sec}s");
            }
        }

        // 指数退避等待期间仍响应订阅变更（不丢事件）。
        let sleep = tokio::time::sleep(Duration::from_secs(backoff_sec));
        tokio::pin!(sleep);
        loop {
            tokio::select! {
                _ = &mut sleep => break,
                cmd = rx.recv() => match cmd {
                    Some(SubCmd::Add(s)) => { active_streams.insert(s); }
                    Some(SubCmd::Remove(s)) => { active_streams.remove(&s); }
                    None => return,
                }
            }
        }
        backoff_sec = (backoff_sec * 2).min(30);
    }
}

pub(crate) fn pin_path() -> Result<std::path::PathBuf, String> {
    Ok(match std::env::var_os("PRISMQUANT_MARKET_PROXY_FILE") {
        Some(p) => std::path::PathBuf::from(p),
        None if cfg!(windows) => std::path::PathBuf::from(std::env::var_os("LOCALAPPDATA").ok_or("行情代理未配置")?)
            .join("PrismQuant").join("market-proxy.pin"),
        None => return Err("未指定行情代理".into()),
    })
}

pub(crate) fn proxy_config() -> Result<String, String> {
    let data = std::fs::read_to_string(pin_path()?).map_err(|_| "行情代理不可读")?;
    Ok(data.trim().to_owned())
}

fn market_pin() -> Result<String, String> {
    let data = proxy_config()?;
    #[cfg(windows)]
    if let Some((_, port)) = crate::tunnel::settings(&data) {
        if !crate::tunnel::listening(port) {
            return Err("虚拟网卡行情通道未就绪".into());
        }
        return Ok(format!("http://127.0.0.1:{port}"));
    }
    validated_pin(&data)
}

fn validated_pin(raw: &str) -> Result<String, String> {
    let port = raw.strip_prefix("http://127.0.0.1:").and_then(|s| s.parse::<u16>().ok()).unwrap_or(0);
    if port == 0 || raw != format!("http://127.0.0.1:{port}") {
        return Err("行情代理入口无效".into());
    }
    Ok(raw.to_owned())
}

async fn connect_ws(ws_url: &str, route: &Result<String, String>) -> Result<WebSocketStream<MaybeTlsStream<TcpStream>>, String> {
    let pin = route.as_ref().map_err(Clone::clone)?;
    let proxy = crate::proxy::parse_proxy_url(pin).ok_or("行情代理无效")?;
    let u = Url::parse(ws_url).map_err(|e| e.to_string())?;
    let host = u.host_str().ok_or("ws url missing host")?;
    let port = u.port_or_known_default().unwrap_or(if u.scheme() == "wss" { 443 } else { 80 });
    let tcp = connect_via_proxy(&proxy, host, port).await?;
    let (ws, _) = tokio_tungstenite::client_async_tls(ws_url, tcp)
        .await
        .map_err(|e| format!("ws tls handshake via proxy failed: {e}"))?;
    Ok(ws)
}

/// 解析 combined stream 消息并无锁写入 DashMap。
pub fn handle_ws_payload(state: &EngineState, venue: Venue, text: &str) {
    let Ok(val) = serde_json::from_str::<Value>(text) else { return };
    // combined stream: {"stream":"btcusdt@depth20@100ms","data":{...}}
    let (stream, data) = match (val.get("stream").and_then(|v| v.as_str()), val.get("data")) {
        (Some(s), Some(d)) => (s, d),
        _ => return,
    };
    let Some((sym_lower, kind)) = stream.split_once('@') else { return };
    let sym = sym_lower.to_ascii_uppercase();

    if kind.starts_with("depth") {
        // Spot 发送 bids/asks；Futures 发送 b/a
        let bids = parse_levels(data.get("bids").or_else(|| data.get("b")));
        let asks = parse_levels(data.get("asks").or_else(|| data.get("a")));
        if !bids.is_empty() && !asks.is_empty() {
            let sequence = data.get("lastUpdateId").or_else(|| data.get("u")).and_then(Value::as_u64).unwrap_or(0);
            state.apply_depth_sequence(venue, &sym, bids, asks, sequence);
        }
    } else if kind == "aggTrade" {
        if let Some(tr) = parse_rest_trade(data) {
            state.apply_trade(venue, &sym, tr);
        }
    } else if let Some(iv_raw) = kind.strip_prefix("kline_") {
        if let (Some(iv), Some(k)) = (normalize_interval(iv_raw), data.get("k")) {
            if let Some(c) = parse_ws_kline(k) {
                state.apply_kline(venue, &sym, iv, c);
            }
        }
    } else if kind == "ticker" {
        let px = data.get("c").and_then(num).unwrap_or(0.0);
        let open = data.get("o").and_then(num).unwrap_or(0.0);
        let pct = data.get("P").and_then(num);
        if px > 0.0 {
            state.apply_quote(venue, &sym, px, open, pct);
        }
    }
}

pub fn parse_levels(val: Option<&Value>) -> Vec<(f64, f64)> {
    let Some(Value::Array(arr)) = val else { return Vec::new() };
    arr.iter()
        .filter_map(|row| {
            let pair = row.as_array()?;
            let px = pair.first().and_then(num)?;
            let qty = pair.get(1).and_then(num)?;
            if px > 0.0 && qty > 0.0 {
                Some((px, qty))
            } else {
                None
            }
        })
        .collect()
}

pub fn parse_rest_trade(v: &Value) -> Option<Trade> {
    let price = v.get("p").and_then(num)?;
    let qty = v.get("q").and_then(num)?;
    let t_ms = v.get("T").and_then(|x| x.as_i64()).unwrap_or_else(now_ms);
    let buyer_is_maker = v.get("m").and_then(|x| x.as_bool()).unwrap_or(false);
    // m=true 表示买方挂单，主动吃单方为卖方
    Some(Trade { aggregate_id: v.get("a").and_then(Value::as_u64), price, qty, buy: !buyer_is_maker, t_ms })
}

pub fn parse_rest_candle(v: &Value) -> Option<Candle> {
    let arr = v.as_array()?;
    let t_ms = arr.first()?.as_i64()?;
    Some(Candle {
        t: t_ms / 1000,
        o: arr.get(1).and_then(num)?,
        h: arr.get(2).and_then(num)?,
        l: arr.get(3).and_then(num)?,
        c: arr.get(4).and_then(num)?,
        v: arr.get(5).and_then(num).unwrap_or(0.0),
    })
}

pub fn parse_ws_kline(k: &Value) -> Option<Candle> {
    let t_ms = k.get("t")?.as_i64()?;
    Some(Candle {
        t: t_ms / 1000,
        o: k.get("o").and_then(num)?,
        h: k.get("h").and_then(num)?,
        l: k.get("l").and_then(num)?,
        c: k.get("c").and_then(num)?,
        v: k.get("v").and_then(num).unwrap_or(0.0),
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn older_history_in_same_millisecond_never_replaces_push() {
        let pushed = Trade { aggregate_id: Some(2), t_ms: 100, price: 1., qty: 1., buy: true };
        for id in [None, Some(1), Some(2)] {
            assert!(!history_is_newer(&Trade { aggregate_id: id, ..pushed }, &pushed));
        }
        assert!(history_is_newer(&Trade { aggregate_id: Some(3), ..pushed }, &pushed));
    }

    #[test]
    fn depth_push_before_first_trade_needs_history() {
        let mut book = crate::state::Book::new(10_000);
        book.set_depth(vec![(1., 2.)], vec![(2., 1.)], 10_000);
        book.ws_ms = 10_000;
        assert!(!book_ready(&book, 10_001));
        book.push_trade(Trade { aggregate_id: None, t_ms: 10_002, price: 1., qty: 1., buy: true });
        assert!(book_ready(&book, 10_003));
        assert!(!book_ready(&book, 15_000));
    }

    #[test]
    fn only_accept_pinned_loopback_proxy() {
        assert!(validated_pin("http://127.0.0.1:1080").is_ok());
        for invalid in ["", "direct", "http://127.0.0.1:0", "http://127.0.0.1:65536", "http://example.org:80"] {
            assert!(validated_pin(invalid).is_err());
        }
    }

    #[test]
    fn parses_ws_depth_trade_kline_ticker() {
        let st = EngineState::new();
        st.touch_book(&(Venue::Spot, "BTCUSDT".into()));
        st.touch_kline(&(Venue::Spot, "BTCUSDT".into(), "1h"));
        st.touch_quote(&(Venue::Spot, "BTCUSDT".into()));

        handle_ws_payload(
            &st,
            Venue::Spot,
            r#"{"stream":"btcusdt@depth20@100ms","data":{"bids":[["100.0","1.5"]],"asks":[["100.5","2.0"]]}}"#,
        );
        handle_ws_payload(
            &st,
            Venue::Spot,
            r#"{"stream":"btcusdt@aggTrade","data":{"p":"100.25","q":"0.1","T":1700000000123,"m":true}}"#,
        );
        handle_ws_payload(
            &st,
            Venue::Spot,
            r#"{"stream":"btcusdt@kline_1h","data":{"k":{"t":1700000000000,"o":"99","h":"101","l":"98","c":"100.25","v":"12.3"}}}"#,
        );
        handle_ws_payload(
            &st,
            Venue::Spot,
            r#"{"stream":"btcusdt@ticker","data":{"c":"100.25","o":"95.00","P":"5.526"}}"#,
        );

        let b = st.books.get(&(Venue::Spot, "BTCUSDT".into())).unwrap();
        assert_eq!(b.best_bid(), Some((100.0, 1.5)));
        assert_eq!(b.best_ask(), Some((100.5, 2.0)));
        assert_eq!(b.trades.front().unwrap().buy, false);
        assert_eq!(b.trades.front().unwrap().t_ms, 1700000000123);

        let k = st.klines.get(&(Venue::Spot, "BTCUSDT".into(), "1h")).unwrap();
        assert_eq!(k.candles.back().unwrap().t, 1_700_000_000);
        assert_eq!(k.candles.back().unwrap().c, 100.25);

        let q = st.quotes.get(&(Venue::Spot, "BTCUSDT".into())).unwrap();
        assert_eq!(q.price, 100.25);
        assert_eq!(q.change_pct, 5.53);
    }
}
