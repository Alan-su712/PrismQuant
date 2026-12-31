//! 仅缓存启动时固定预热的币安现货公开序列。快照与所选入口文件同目录，独立运行实例互不污染。
use crate::state::Candle;
use std::path::PathBuf;
use std::{fs, io};

const STEP: i64 = 3600;
const LENGTH: usize = 800;

fn path() -> Option<PathBuf> {
    let mut name = crate::binance::pin_path().ok()?.into_os_string();
    name.push(".binance-spot-BTCUSDT-1h.json");
    Some(name.into())
}

pub(crate) fn valid(rows: &[Candle], ms: i64) -> bool {
    rows.len() == LENGTH && ms > 0 && rows.last().unwrap().t == ms / 1000 / STEP * STEP
        && rows.iter().all(|r| r.t > 0 && r.l > 0.0 && r.l <= r.o.min(r.c) && r.h >= r.o.max(r.c) && r.v >= 0.0)
        && rows.windows(2).all(|w| w[1].t - w[0].t == STEP)
}

pub(crate) fn load(now: i64) -> Option<(i64, Vec<Candle>)> {
    let file = fs::File::open(path()?).ok()?;
    if file.metadata().ok()?.len() > 256 * 1024 { return None; }
    let (ms, rows): (i64, Vec<Candle>) = serde_json::from_reader(io::BufReader::new(file)).ok()?;
    (ms > 0 && ms <= now && now - ms < 24 * STEP * 1000 && valid(&rows, ms)).then_some((ms, rows))
}

pub(crate) fn save(ms: i64, rows: &[Candle]) -> io::Result<()> {
    let Some(file) = path() else { return Ok(()) };
    if !valid(rows, ms) { return Ok(()); }
    let tmp = file.with_extension(format!("{}.tmp", std::process::id()));
    fs::write(&tmp, serde_json::to_vec(&(ms, rows))?)?;
    fs::rename(tmp, file)
}

// 仅复用已收盘前缀。重取缓存末根及其前一根，校对重叠收盘柱，异常时完全重新获取。
pub(crate) fn join(mut rows: Vec<Candle>, tail: Vec<Candle>, now: i64) -> Option<Vec<Candle>> {
    let first = tail.first()?;
    let overlap = rows.iter().position(|r| r.t == first.t)?;
    if overlap >= LENGTH - 1 || rows[overlap] != tail[0] { return None; }
    rows.truncate(overlap);
    rows.extend(tail);
    let offset = rows.len().checked_sub(LENGTH)?;
    rows.drain(..offset);
    valid(&rows, now).then_some(rows)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn bar(i: i64) -> Candle {
        Candle { t: i * STEP, o: 10., h: 12., c: 11., l: 8., v: 1. }
    }

    #[test]
    fn overlap_replaces_incomplete_bar_and_preserves_depth() {
        let history = (1..=800).map(bar).collect();
        let mut tail: Vec<_> = (799..=802).map(bar).collect();
        tail[1].c = 12.;
        let rows = join(history, tail, 802 * STEP * 1000).unwrap();
        assert_eq!(rows.len(), LENGTH);
        assert_eq!(rows[0], bar(3));
        assert_eq!(rows[797].c, 12.);
        assert_eq!(rows[799], bar(802));
    }

    #[test]
    fn first_chart_rejects_hour_rollover_and_bad_boundaries() {
        let mut rows: Vec<_> = (1..=800).map(bar).collect();
        let now = 800 * STEP * 1000;
        assert!(!valid(&rows[..799], now));
        assert!(valid(&rows, now + STEP * 1000 - 1));
        assert!(!valid(&rows, now + STEP * 1000));
        for index in [200, 400, 600] {
            rows[index] = rows[index - 1];
            assert!(!valid(&rows, now));
            rows[index] = bar(index as i64 + 1);
        }
    }

    #[test]
    fn invalid_history_or_overlap_is_rejected() {
        let mut history: Vec<_> = (1..=800).map(bar).collect();
        let stamp = 800 * STEP * 1000;
        assert!(valid(&history, stamp));
        assert!(!valid(&history, stamp - 1));
        assert!(join(history.clone(), vec![], stamp).is_none());
        assert!(join(history.clone(), vec![bar(799), bar(801)], stamp + STEP * 1000).is_none());
        let mut wrong = bar(799);
        wrong.v = 2.;
        assert!(join(history.clone(), vec![wrong, bar(800)], stamp).is_none());
        history[0].t = i64::MIN;
        assert!(!valid(&history, stamp));
        history[0] = bar(1);
        history[0].l = 11.;
        assert!(!valid(&history, stamp));
    }
}
