//! prismquant-engine 二进制入口：单例锁 + 可选 Job Object 托管 + HTTP/SSE 本地网关 + Binance WS。

use prismquant_engine::binance::{BinanceRest, WsHub};
use prismquant_engine::http::{build_router, AppCtx};
use prismquant_engine::log;
use prismquant_engine::state::{evict_idle, EngineState, IDLE_EVICT_MS};
use prismquant_engine::win;
use std::net::SocketAddr;
use std::sync::Arc;
use std::time::Duration;

struct Args {
    host: String,
    port: u16,
    supervise_py_cmd: Option<String>,
    no_ws: bool,
}

fn parse_args() -> Result<Args, String> {
    let mut host = "127.0.0.1".to_string();
    let mut port = std::env::var("PRISMQUANT_RS_PORT")
        .ok()
        .and_then(|s| s.trim().parse::<u16>().ok())
        .unwrap_or(8771);
    let mut supervise_py_cmd = None;
    let mut no_ws = false;

    let mut it = std::env::args().skip(1);
    while let Some(arg) = it.next() {
        match arg.as_str() {
            "--port" => {
                let v = it.next().ok_or("--port requires a value")?;
                port = v.parse::<u16>().map_err(|_| format!("invalid port: {v}"))?;
            }
            "--host" => {
                host = it.next().ok_or("--host requires a value")?;
            }
            "--supervise-py-cmd" => {
                supervise_py_cmd = Some(it.next().ok_or("--supervise-py-cmd requires a command string")?);
            }
            "--no-ws" => {
                no_ws = true;
            }
            "--help" | "-h" => {
                println!(
                    "prismquant-engine {}\nUsage: prismquant-engine [--host 127.0.0.1] [--port 8771] [--supervise-py-cmd \"...\"] [--no-ws]",
                    env!("CARGO_PKG_VERSION")
                );
                std::process::exit(0);
            }
            other if other.starts_with("--port=") => {
                let v = &other["--port=".len()..];
                port = v.parse::<u16>().map_err(|_| format!("invalid port: {v}"))?;
            }
            other if other.starts_with("--host=") => {
                host = other["--host=".len()..].to_string();
            }
            other if other.starts_with("--supervise-py-cmd=") => {
                supervise_py_cmd = Some(other["--supervise-py-cmd=".len()..].to_string());
            }
            other => return Err(format!("unknown argument: {other}")),
        }
    }
    Ok(Args { host, port, supervise_py_cmd, no_ws })
}

async fn shutdown_signal() {
    let _ = tokio::signal::ctrl_c().await;
    log!("shutdown signal received");
}

#[tokio::main]
async fn main() {
    // 显式安装 rustls ring 加密提供者（确保 reqwest + tokio-tungstenite 共存无 panic）。
    let _ = rustls::crypto::ring::default_provider().install_default();

    let args = match parse_args() {
        Ok(a) => a,
        Err(e) => {
            log!("arg error: {e}");
            std::process::exit(2);
        }
    };

    // Windows OS 级命名 Mutex 单实例锁，杜绝同端口重复拉起。
    let _singleton = match win::SingleInstance::acquire(args.port) {
        Ok(g) => g,
        Err(e) => {
            log!("singleton blocked: {e}");
            std::process::exit(0);
        }
    };

    // 可选：用 Job Object (JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE) 托管 Python 子进程树。
    let _supervised = match args.supervise_py_cmd.as_deref() {
        Some(cmd) if !cmd.trim().is_empty() => match win::spawn_supervised(cmd) {
            Ok((guard, child)) => Some((guard, child)),
            Err(e) => {
                log!("supervised child launch failed: {e}");
                std::process::exit(1);
            }
        },
        _ => None,
    };

    let state = Arc::new(EngineState::new());
    let rest = Arc::new(BinanceRest::new());
    let ws = Arc::new(WsHub::new(state.clone(), args.no_ws));
    let ctx = Arc::new(AppCtx {
        state: state.clone(),
        rest: rest.clone(),
        ws: ws.clone(),
        tz_offset_min: win::local_tz_offset_min(),
    });

    // 定期淘汰空闲缓存与对应 WS 订阅，保持稳态低内存。
    let sweep_state = state.clone();
    let sweep_rest = rest.clone();
    let sweep_ws = ws.clone();
    tokio::spawn(async move {
        let mut tick = tokio::time::interval(Duration::from_secs(60));
        tick.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Delay);
        loop {
            tick.tick().await;
            for (v, s) in evict_idle(&sweep_state.books, IDLE_EVICT_MS, |b| b.last_access_ms) {
                sweep_ws.unsubscribe_book(v, &s);
            }
            for (v, s, iv) in evict_idle(&sweep_state.klines, IDLE_EVICT_MS, |k| k.last_access_ms) {
                sweep_ws.unsubscribe_kline(v, &s, iv);
            }
            for (v, s) in evict_idle(&sweep_state.quotes, IDLE_EVICT_MS, |q| q.last_access_ms) {
                sweep_ws.unsubscribe_quote(v, &s);
            }
            sweep_rest.prune_inflight(&sweep_state);
        }
    });

    let addr: SocketAddr = format!("{}:{}", args.host, args.port)
        .parse()
        .unwrap_or_else(|_| SocketAddr::from(([127, 0, 0, 1], args.port)));
    let listener = match tokio::net::TcpListener::bind(addr).await {
        Ok(l) => l,
        Err(e) => {
            log!("failed to bind {addr}: {e}");
            std::process::exit(1);
        }
    };
    log!("listening on http://{addr} (pid={}, no_ws={})", std::process::id(), args.no_ws);

    let app = build_router(ctx);
    if let Err(e) = axum::serve(listener, app).with_graceful_shutdown(shutdown_signal()).await {
        log!("server error: {e}");
    }
    // _supervised Drop 关闭 Job Object，OS 自动清理子进程树
    drop(_supervised);
    log!("stopped cleanly");
}
