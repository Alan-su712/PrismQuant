//! 纯函数工具：时间、标的/周期归一化、数值解析与格式化。

use serde_json::Value;
use std::time::{SystemTime, UNIX_EPOCH};

pub fn now_ms() -> i64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_millis() as i64)
        .unwrap_or(0)
}

const QUOTES: [&str; 9] = ["FDUSD", "USDT", "USDC", "BUSD", "TUSD", "EUR", "BTC", "ETH", "BNB"];

/// 归一化加密标的：`btc/usdt`、`BTC-USDT-SWAP`、`BTC` → `BTCUSDT`。
pub fn normalize_symbol(raw: &str) -> Option<String> {
    let mut s: String = raw
        .trim()
        .chars()
        .filter(|c| c.is_ascii_alphanumeric())
        .collect::<String>()
        .to_ascii_uppercase();
    for suffix in ["PERP", "SWAP"] {
        if s.len() > suffix.len() + 2 && s.ends_with(suffix) {
            s.truncate(s.len() - suffix.len());
        }
    }
    if s.is_empty() || s.len() > 20 {
        return None;
    }
    if QUOTES.iter().any(|q| s.len() > q.len() && s.ends_with(q)) {
        return Some(s);
    }
    if s.len() > 3 && s.ends_with("USD") {
        return Some(format!("{s}T"));
    }
    Some(format!("{s}USDT"))
}

/// `BTCUSDT` → `BTC/USDT`
pub fn display_pair(sym: &str) -> String {
    for q in QUOTES {
        if sym.len() > q.len() && sym.ends_with(q) {
            return format!("{}/{}", &sym[..sym.len() - q.len()], q);
        }
    }
    sym.to_string()
}

/// 归一化 K 线周期为 Binance 合法周期。
pub fn normalize_interval(raw: &str) -> Option<&'static str> {
    let s = raw.trim();
    if s == "1M" {
        return Some("1M");
    }
    let lower = s.to_ascii_lowercase();
    Some(match lower.as_str() {
        "1m" | "1min" => "1m",
        "3m" | "3min" => "3m",
        "5m" | "5min" => "5m",
        "15m" | "15min" => "15m",
        "30m" | "30min" => "30m",
        "1h" | "60m" | "60" | "1hr" | "60min" => "1h",
        "2h" | "120m" => "2h",
        "4h" | "240m" => "4h",
        "6h" => "6h",
        "8h" => "8h",
        "12h" => "12h",
        "1d" | "d" | "1day" | "day" | "24h" => "1d",
        "3d" => "3d",
        "1w" | "w" | "1wk" | "week" => "1w",
        "1mo" | "1mon" | "month" => "1M",
        _ => return None,
    })
}

pub fn interval_secs(iv: &str) -> i64 {
    match iv {
        "1m" => 60,
        "3m" => 180,
        "5m" => 300,
        "15m" => 900,
        "30m" => 1800,
        "1h" => 3600,
        "2h" => 7200,
        "4h" => 14400,
        "6h" => 21600,
        "8h" => 28800,
        "12h" => 43200,
        "1d" => 86400,
        "3d" => 259200,
        "1w" => 604800,
        "1M" => 2_678_400,
        _ => 60,
    }
}

/// 解析 JSON 数字或数字字符串。
pub fn num(v: &Value) -> Option<f64> {
    match v {
        Value::Number(n) => n.as_f64(),
        Value::String(s) => s.trim().parse::<f64>().ok(),
        _ => None,
    }
    .filter(|x| x.is_finite())
}

pub fn round_to(x: f64, decimals: u32) -> f64 {
    if !x.is_finite() {
        return 0.0;
    }
    let p = 10f64.powi(decimals as i32);
    (x * p).round() / p
}

pub fn price_decimals(px: f64) -> u32 {
    let a = px.abs();
    if a >= 1000.0 {
        2
    } else if a >= 1.0 {
        4
    } else if a >= 0.01 {
        6
    } else {
        8
    }
}

pub fn qty_decimals(px: f64) -> u32 {
    let a = px.abs();
    if a >= 10_000.0 {
        5
    } else if a >= 100.0 {
        4
    } else if a >= 1.0 {
        2
    } else {
        0
    }
}

/// 毫秒时间戳 → 本地 `HH:MM:SS`（offset_min 为本地相对 UTC 的分钟偏移）。
pub fn fmt_hhmmss(ts_ms: i64, offset_min: i32) -> String {
    let secs = ts_ms.div_euclid(1000) + offset_min as i64 * 60;
    let sod = secs.rem_euclid(86_400);
    format!("{:02}:{:02}:{:02}", sod / 3600, (sod % 3600) / 60, sod % 60)
}

/// 公历日期 → 自 1970-01-01 起的天数（Howard Hinnant 算法）。
pub fn days_from_civil(y: i64, m: i64, d: i64) -> i64 {
    let y = if m <= 2 { y - 1 } else { y };
    let era = if y >= 0 { y } else { y - 399 } / 400;
    let yoe = y - era * 400;
    let mp = (m + 9) % 12;
    let doy = (153 * mp + 2) / 5 + d - 1;
    let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
    era * 146_097 + doe - 719_468
}

pub fn truthy(s: &str) -> bool {
    matches!(s.trim().to_ascii_lowercase().as_str(), "1" | "true" | "yes" | "on")
}

/// 极简 Base64（仅用于代理 Basic 认证）。
pub fn base64(input: &[u8]) -> String {
    const T: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let mut out = String::with_capacity((input.len() + 2) / 3 * 4);
    for chunk in input.chunks(3) {
        let b = [chunk[0], *chunk.get(1).unwrap_or(&0), *chunk.get(2).unwrap_or(&0)];
        let n = ((b[0] as u32) << 16) | ((b[1] as u32) << 8) | b[2] as u32;
        out.push(T[(n >> 18) as usize & 63] as char);
        out.push(T[(n >> 12) as usize & 63] as char);
        out.push(if chunk.len() > 1 { T[(n >> 6) as usize & 63] as char } else { '=' });
        out.push(if chunk.len() > 2 { T[n as usize & 63] as char } else { '=' });
    }
    out
}

#[macro_export]
macro_rules! log {
    ($($arg:tt)*) => {
        eprintln!("[prismquant-engine] {}", format_args!($($arg)*))
    };
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn symbols_normalize() {
        assert_eq!(normalize_symbol("btcusdt").as_deref(), Some("BTCUSDT"));
        assert_eq!(normalize_symbol("BTC/USDT").as_deref(), Some("BTCUSDT"));
        assert_eq!(normalize_symbol("BTC-USDT-SWAP").as_deref(), Some("BTCUSDT"));
        assert_eq!(normalize_symbol("eth").as_deref(), Some("ETHUSDT"));
        assert_eq!(normalize_symbol("SOL/USD").as_deref(), Some("SOLUSDT"));
        assert_eq!(normalize_symbol("ETHBTC").as_deref(), Some("ETHBTC"));
        assert_eq!(normalize_symbol("  "), None);
        assert_eq!(display_pair("BTCUSDT"), "BTC/USDT");
    }

    #[test]
    fn intervals_normalize() {
        assert_eq!(normalize_interval("1h"), Some("1h"));
        assert_eq!(normalize_interval("60m"), Some("1h"));
        assert_eq!(normalize_interval("1D"), Some("1d"));
        assert_eq!(normalize_interval("1M"), Some("1M"));
        assert_eq!(normalize_interval("1m"), Some("1m"));
        assert_eq!(normalize_interval("7x"), None);
        assert_eq!(interval_secs("4h"), 14_400);
    }

    #[test]
    fn numbers_and_format() {
        assert_eq!(num(&Value::String("87000.12000000".into())), Some(87000.12));
        assert_eq!(num(&serde_json::json!(1.5)), Some(1.5));
        assert_eq!(num(&Value::Null), None);
        assert_eq!(round_to(1.23456, 2), 1.23);
        assert_eq!(fmt_hhmmss(3_661_000, 0), "01:01:01");
        assert_eq!(fmt_hhmmss(0, 480), "08:00:00");
        assert_eq!(days_from_civil(1970, 1, 1), 0);
        assert_eq!(days_from_civil(2000, 3, 1), 11_017);
        assert_eq!(base64(b"user:pass"), "dXNlcjpwYXNz");
        assert_eq!(base64(b"a"), "YQ==");
    }
}
