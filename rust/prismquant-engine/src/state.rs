//! 无锁内存行情状态：DashMap 分片 L2 订单簿、最近成交、多周期 K 线与 MTM 报价。
//! 所有缓存均为有界 LRU + 空闲淘汰，防止内存无限增长。

use crate::util::{interval_secs, now_ms, round_to};
use dashmap::mapref::entry::Entry;
use dashmap::DashMap;
use serde_json::json;
use std::collections::VecDeque;
use std::hash::Hash;
use std::sync::atomic::AtomicUsize;
use std::sync::Arc;
use std::time::Instant;
use tokio::sync::broadcast;

pub const MAX_TRADES: usize = 60;
pub const MAX_DEPTH_LEVELS: usize = 20;
pub const MAX_BOOKS: usize = 48;
pub const MAX_KLINE_SERIES: usize = 64;
pub const MAX_CANDLES: usize = 1000;
pub const MAX_QUOTES: usize = 64;
pub const IDLE_EVICT_MS: i64 = 15 * 60 * 1000;
pub const BOOK_EVENT_THROTTLE_MS: i64 = 500;

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum Venue {
    Spot,
    Futures,
}

impl Venue {
    /// 仅支持 Binance 现货 / U 本位合约；其他交易所返回 None 以便前端回落 Python。
    pub fn parse(raw: Option<&str>) -> Option<Venue> {
        let s = raw.unwrap_or("binance").trim().to_ascii_lowercase();
        match s.as_str() {
            "" | "binance" | "binance_spot" | "spot" | "binance-spot" => Some(Venue::Spot),
            "binance_futures" | "binance-futures" | "binanceusdm" | "binance_usdm" | "binance_perp"
            | "futures" | "usdm" | "perp" | "fapi" => Some(Venue::Futures),
            _ => None,
        }
    }

    pub fn as_str(&self) -> &'static str {
        match self {
            Venue::Spot => "binance",
            Venue::Futures => "binance_futures",
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Trade {
    pub price: f64,
    pub qty: f64,
    pub buy: bool,
    pub t_ms: i64,
}

#[derive(Clone, Debug, Default)]
pub struct Book {
    pub bids: Vec<(f64, f64)>,
    pub asks: Vec<(f64, f64)>,
    pub trades: VecDeque<Trade>,
    pub updated_ms: i64,
    pub ws_ms: i64,
    pub rest_ms: i64,
    pub last_access_ms: i64,
    pub last_event_ms: i64,
}

impl Book {
    pub fn new(now: i64) -> Self {
        Book { last_access_ms: now, trades: VecDeque::with_capacity(MAX_TRADES), ..Default::default() }
    }

    pub fn set_depth(&mut self, mut bids: Vec<(f64, f64)>, mut asks: Vec<(f64, f64)>, now: i64) {
        bids.retain(|l| l.0 > 0.0 && l.1 > 0.0);
        asks.retain(|l| l.0 > 0.0 && l.1 > 0.0);
        bids.sort_by(|a, b| b.0.total_cmp(&a.0));
        asks.sort_by(|a, b| a.0.total_cmp(&b.0));
        bids.truncate(MAX_DEPTH_LEVELS);
        asks.truncate(MAX_DEPTH_LEVELS);
        self.bids = bids;
        self.asks = asks;
        self.updated_ms = now;
    }

    /// 最新成交插入队首，队列上限 60 笔。
    pub fn push_trade(&mut self, tr: Trade) {
        self.trades.push_front(tr);
        self.trades.truncate(MAX_TRADES);
        if tr.t_ms > self.updated_ms {
            self.updated_ms = tr.t_ms;
        }
    }

    pub fn replace_trades(&mut self, oldest_first: Vec<Trade>) {
        self.trades.clear();
        for tr in oldest_first {
            self.push_trade(tr);
        }
    }

    pub fn best_bid(&self) -> Option<(f64, f64)> {
        self.bids.first().copied()
    }

    pub fn best_ask(&self) -> Option<(f64, f64)> {
        self.asks.first().copied()
    }

    pub fn mid(&self) -> f64 {
        match (self.best_bid(), self.best_ask()) {
            (Some(b), Some(a)) => (a.0 + b.0) / 2.0,
            (Some(b), None) => b.0,
            (None, Some(a)) => a.0,
            _ => self.trades.front().map(|t| t.price).unwrap_or(0.0),
        }
    }

    pub fn spread_bps(&self) -> f64 {
        match (self.best_bid(), self.best_ask()) {
            (Some(b), Some(a)) if a.0 + b.0 > 0.0 => round_to((a.0 - b.0) / ((a.0 + b.0) / 2.0) * 10_000.0, 2),
            _ => 0.0,
        }
    }

    pub fn last_price(&self) -> f64 {
        self.trades.front().map(|t| t.price).unwrap_or_else(|| self.mid())
    }
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Candle {
    pub t: i64,
    pub o: f64,
    pub h: f64,
    pub l: f64,
    pub c: f64,
    pub v: f64,
}

#[derive(Clone, Debug)]
pub struct KlineSeries {
    pub candles: VecDeque<Candle>,
    pub step: i64,
    pub depth: usize,
    pub rest_ms: i64,
    pub ws_ms: i64,
    pub last_access_ms: i64,
}

impl KlineSeries {
    pub fn new(interval: &str, now: i64) -> Self {
        KlineSeries {
            candles: VecDeque::new(),
            step: interval_secs(interval),
            depth: 0,
            rest_ms: 0,
            ws_ms: 0,
            last_access_ms: now,
        }
    }

    pub fn replace_all(&mut self, mut candles: Vec<Candle>, depth: usize, now: i64) {
        candles.sort_by_key(|c| c.t);
        candles.dedup_by_key(|c| c.t);
        if candles.len() > MAX_CANDLES {
            candles.drain(..candles.len() - MAX_CANDLES);
        }
        self.candles = candles.into();
        self.depth = depth.min(MAX_CANDLES);
        self.rest_ms = now;
    }

    /// WS 增量合并：同一根则覆盖，新一根则追加（滑动窗口上限 MAX_CANDLES）；
    /// 若检测到缺口（断线期间漏根），清零新鲜度以强制下一次请求 REST 重建。
    pub fn upsert(&mut self, c: Candle) {
        match self.candles.back().copied() {
            None => self.candles.push_back(c),
            Some(last) if last.t == c.t => *self.candles.back_mut().unwrap() = c,
            Some(last) if c.t > last.t => {
                if self.step > 0 && c.t - last.t > self.step && self.step < 2_000_000 {
                    self.rest_ms = 0;
                    self.ws_ms = 0;
                    self.depth = 0;
                }
                self.candles.push_back(c);
                while self.candles.len() > MAX_CANDLES {
                    self.candles.pop_front();
                }
            }
            Some(_) => {
                if let Ok(i) = self.candles.binary_search_by_key(&c.t, |x| x.t) {
                    self.candles[i] = c;
                }
            }
        }
    }
}

#[derive(Clone, Copy, Debug, Default, PartialEq)]
pub struct Quote {
    pub price: f64,
    pub open: f64,
    pub change_pct: f64,
    pub updated_ms: i64,
    pub last_access_ms: i64,
}

pub type BookKey = (Venue, String);
pub type KlineKey = (Venue, String, &'static str);
pub type SseMsg = Arc<(&'static str, String)>;

pub struct EngineState {
    pub started: Instant,
    pub books: DashMap<BookKey, Book>,
    pub klines: DashMap<KlineKey, KlineSeries>,
    pub quotes: DashMap<BookKey, Quote>,
    pub active_ws: AtomicUsize,
    pub events: broadcast::Sender<SseMsg>,
}

impl Default for EngineState {
    fn default() -> Self {
        Self::new()
    }
}

impl EngineState {
    pub fn new() -> Self {
        let (tx, _rx) = broadcast::channel(256);
        EngineState {
            started: Instant::now(),
            books: DashMap::with_capacity(16),
            klines: DashMap::with_capacity(16),
            quotes: DashMap::with_capacity(16),
            active_ws: AtomicUsize::new(0),
            events: tx,
        }
    }

    pub fn sse_clients(&self) -> usize {
        self.events.receiver_count()
    }

    pub fn publish(&self, name: &'static str, data: String) {
        let _ = self.events.send(Arc::new((name, data)));
    }

    /// 访问/创建订单簿；返回 (是否新建, 被 LRU 淘汰的 key)。
    pub fn touch_book(&self, key: &BookKey) -> (bool, Vec<BookKey>) {
        let now = now_ms();
        let created = match self.books.entry(key.clone()) {
            Entry::Occupied(mut o) => {
                o.get_mut().last_access_ms = now;
                false
            }
            Entry::Vacant(v) => {
                v.insert(Book::new(now));
                true
            }
        };
        let evicted = if created { evict_lru(&self.books, MAX_BOOKS, |b| b.last_access_ms, key) } else { vec![] };
        (created, evicted)
    }

    pub fn touch_kline(&self, key: &KlineKey) -> (bool, Vec<KlineKey>) {
        let now = now_ms();
        let created = match self.klines.entry(key.clone()) {
            Entry::Occupied(mut o) => {
                o.get_mut().last_access_ms = now;
                false
            }
            Entry::Vacant(v) => {
                v.insert(KlineSeries::new(key.2, now));
                true
            }
        };
        let evicted =
            if created { evict_lru(&self.klines, MAX_KLINE_SERIES, |s| s.last_access_ms, key) } else { vec![] };
        (created, evicted)
    }

    pub fn touch_quote(&self, key: &BookKey) -> (bool, Vec<BookKey>) {
        let now = now_ms();
        let created = match self.quotes.entry(key.clone()) {
            Entry::Occupied(mut o) => {
                o.get_mut().last_access_ms = now;
                false
            }
            Entry::Vacant(v) => {
                v.insert(Quote { last_access_ms: now, ..Default::default() });
                true
            }
        };
        let evicted = if created { evict_lru(&self.quotes, MAX_QUOTES, |q| q.last_access_ms, key) } else { vec![] };
        (created, evicted)
    }

    // ---------------- WS 增量应用 ----------------

    pub fn apply_depth(&self, venue: Venue, sym: &str, bids: Vec<(f64, f64)>, asks: Vec<(f64, f64)>) {
        let now = now_ms();
        let want_event = self.sse_clients() > 0;
        let mut ev = None;
        if let Some(mut b) = self.books.get_mut(&(venue, sym.to_string())) {
            b.set_depth(bids, asks, now);
            b.ws_ms = now;
            if want_event && now - b.last_event_ms >= BOOK_EVENT_THROTTLE_MS {
                b.last_event_ms = now;
                ev = Some(
                    json!({
                        "venue": venue.as_str(),
                        "symbol": sym,
                        "bid": b.best_bid().map(|x| x.0).unwrap_or(0.0),
                        "ask": b.best_ask().map(|x| x.0).unwrap_or(0.0),
                        "spread_bps": b.spread_bps(),
                        "last_price": b.last_price(),
                        "t": now,
                    })
                    .to_string(),
                );
            }
        }
        if let Some(e) = ev {
            self.publish("book", e);
        }
    }

    pub fn apply_trade(&self, venue: Venue, sym: &str, tr: Trade) {
        if let Some(mut b) = self.books.get_mut(&(venue, sym.to_string())) {
            b.push_trade(tr);
        }
    }

    pub fn apply_kline(&self, venue: Venue, sym: &str, interval: &'static str, c: Candle) {
        if let Some(mut s) = self.klines.get_mut(&(venue, sym.to_string(), interval)) {
            s.upsert(c);
            if s.depth > 0 {
                s.ws_ms = now_ms();
            }
        }
    }

    pub fn apply_quote(&self, venue: Venue, sym: &str, price: f64, open: f64, change_pct: Option<f64>) {
        if price <= 0.0 {
            return;
        }
        let now = now_ms();
        let chg = change_pct.unwrap_or(if open > 0.0 { (price - open) / open * 100.0 } else { 0.0 });
        let mut hit = false;
        if let Some(mut q) = self.quotes.get_mut(&(venue, sym.to_string())) {
            q.price = price;
            q.open = open;
            q.change_pct = round_to(chg, 2);
            q.updated_ms = now;
            hit = true;
        }
        if hit && self.sse_clients() > 0 {
            self.publish(
                "quote",
                json!({"venue": venue.as_str(), "symbol": sym, "price": price, "change_pct": round_to(chg, 2), "t": now})
                    .to_string(),
            );
        }
    }
}

/// 超出容量时按最近访问时间淘汰（保护当前 key）。n ≤ 64，O(n) 扫描足够快。
pub fn evict_lru<K: Eq + Hash + Clone, V>(map: &DashMap<K, V>, cap: usize, access: impl Fn(&V) -> i64, protect: &K) -> Vec<K> {
    let mut out = Vec::new();
    while map.len() > cap {
        let victim = map
            .iter()
            .filter(|e| e.key() != protect)
            .min_by_key(|e| access(e.value()))
            .map(|e| e.key().clone());
        match victim {
            Some(k) => {
                map.remove(&k);
                out.push(k);
            }
            None => break,
        }
    }
    out
}

/// 淘汰空闲超时的条目。
pub fn evict_idle<K: Eq + Hash + Clone, V>(map: &DashMap<K, V>, idle_ms: i64, access: impl Fn(&V) -> i64) -> Vec<K> {
    let now = now_ms();
    let victims: Vec<K> = map.iter().filter(|e| now - access(e.value()) > idle_ms).map(|e| e.key().clone()).collect();
    for k in &victims {
        map.remove(k);
    }
    victims
}

#[cfg(test)]
mod tests {
    use super::*;

    fn c(t: i64, close: f64) -> Candle {
        Candle { t, o: close, h: close, l: close, c: close, v: 1.0 }
    }

    #[test]
    fn book_sorting_and_trades_bounded() {
        let mut b = Book::new(0);
        b.set_depth(vec![(99.0, 1.0), (100.0, 2.0), (98.0, 0.0)], vec![(102.0, 1.0), (101.0, 3.0)], 5);
        assert_eq!(b.best_bid(), Some((100.0, 2.0)));
        assert_eq!(b.best_ask(), Some((101.0, 3.0)));
        assert_eq!(b.bids.len(), 2);
        assert!((b.spread_bps() - 99.5).abs() < 0.1);
        for i in 0..200 {
            b.push_trade(Trade { price: i as f64, qty: 1.0, buy: true, t_ms: i });
        }
        assert_eq!(b.trades.len(), MAX_TRADES);
        assert_eq!(b.trades.front().unwrap().price, 199.0);
        assert_eq!(b.last_price(), 199.0);
    }

    #[test]
    fn kline_upsert_window_and_gap() {
        let mut s = KlineSeries::new("1m", 0);
        s.replace_all(vec![c(120, 2.0), c(60, 1.0), c(60, 1.0)], 200, 1);
        assert_eq!(s.candles.len(), 2);
        s.upsert(c(120, 2.5));
        assert_eq!(s.candles.back().unwrap().c, 2.5);
        s.upsert(c(180, 3.0));
        assert_eq!(s.candles.len(), 3);
        assert_eq!(s.depth, 200);
        s.upsert(c(600, 4.0)); // gap → 强制失效
        assert_eq!(s.depth, 0);
        assert_eq!(s.rest_ms, 0);
        for i in 0..(MAX_CANDLES as i64 + 50) {
            s.upsert(c(1000 + i * 60, 1.0));
        }
        assert_eq!(s.candles.len(), MAX_CANDLES);
    }

    #[test]
    fn lru_eviction_bounds_maps() {
        let st = EngineState::new();
        for i in 0..(MAX_BOOKS + 10) {
            let (created, _) = st.touch_book(&(Venue::Spot, format!("S{i}USDT")));
            assert!(created);
        }
        assert_eq!(st.books.len(), MAX_BOOKS);
        let (created, _) = st.touch_book(&(Venue::Spot, format!("S{}USDT", MAX_BOOKS + 9)));
        assert!(!created);
        assert_eq!(evict_idle(&st.books, -1, |b| b.last_access_ms).len(), MAX_BOOKS);
        assert!(st.books.is_empty());
    }

    #[test]
    fn venue_parse() {
        assert_eq!(Venue::parse(None), Some(Venue::Spot));
        assert_eq!(Venue::parse(Some("Binance")), Some(Venue::Spot));
        assert_eq!(Venue::parse(Some("binance_futures")), Some(Venue::Futures));
        assert_eq!(Venue::parse(Some("okx")), None);
    }
}
