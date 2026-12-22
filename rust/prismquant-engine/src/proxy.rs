//! 代理环境变量解析与 HTTP CONNECT 隧道（用于 WS 经 HTTP_PROXY / HTTPS_PROXY 出站）。

use crate::util::base64;
use std::env;
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::TcpStream;
use url::Url;

#[derive(Clone, Debug)]
pub struct HttpProxy {
    pub host: String,
    pub port: u16,
    pub auth_header: Option<String>,
}

/// 按标准优先级读取代理环境变量（忽略 NO_PROXY 中的目标）。
pub fn resolve_proxy(target_url: &str) -> Option<HttpProxy> {
    let target = Url::parse(target_url).ok()?;
    let target_host = target.host_str()?;
    if is_no_proxy(target_host) {
        return None;
    }
    let vars: &[&str] = match target.scheme() {
        "wss" | "https" => &["HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy", "HTTP_PROXY", "http_proxy"],
        _ => &["HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"],
    };
    for k in vars {
        if let Ok(v) = env::var(k) {
            if let Some(p) = parse_proxy_url(&v) {
                return Some(p);
            }
        }
    }
    None
}

pub fn parse_proxy_url(raw: &str) -> Option<HttpProxy> {
    let trimmed = raw.trim();
    if trimmed.is_empty() {
        return None;
    }
    let normalized = if trimmed.contains("://") { trimmed.to_string() } else { format!("http://{trimmed}") };
    let u = Url::parse(&normalized).ok()?;
    if !matches!(u.scheme(), "http" | "https") {
        return None;
    }
    let host = u.host_str()?.to_string();
    let port = u.port_or_known_default().unwrap_or(8080);
    let auth_header = if !u.username().is_empty() || u.password().is_some() {
        let cred = format!("{}:{}", u.username(), u.password().unwrap_or(""));
        Some(format!("Basic {}", base64(cred.as_bytes())))
    } else {
        None
    };
    Some(HttpProxy { host, port, auth_header })
}

pub fn is_no_proxy(host: &str) -> bool {
    let list = env::var("NO_PROXY").or_else(|_| env::var("no_proxy")).unwrap_or_default();
    let h = host.trim().to_ascii_lowercase();
    for entry in list.split(',') {
        let e = entry.trim().to_ascii_lowercase();
        if e.is_empty() {
            continue;
        }
        if e == "*" || e == h {
            return true;
        }
        let suffix = e.trim_start_matches('.').trim_start_matches("*.");
        if !suffix.is_empty() && (h == suffix || h.ends_with(&format!(".{suffix}"))) {
            return true;
        }
    }
    false
}

/// 通过 HTTP 代理建立到 `dest_host:dest_port` 的原始 TCP 隧道。
pub async fn connect_via_proxy(proxy: &HttpProxy, dest_host: &str, dest_port: u16) -> Result<TcpStream, String> {
    let mut stream = TcpStream::connect((proxy.host.as_str(), proxy.port))
        .await
        .map_err(|e| format!("proxy tcp connect {}:{} failed: {e}", proxy.host, proxy.port))?;
    let mut req = format!("CONNECT {dest_host}:{dest_port} HTTP/1.1\r\nHost: {dest_host}:{dest_port}\r\n");
    if let Some(auth) = &proxy.auth_header {
        req.push_str(&format!("Proxy-Authorization: {auth}\r\n"));
    }
    req.push_str("\r\n");
    stream
        .write_all(req.as_bytes())
        .await
        .map_err(|e| format!("proxy CONNECT write failed: {e}"))?;

    let mut buf = Vec::with_capacity(512);
    let mut tmp = [0u8; 512];
    loop {
        let n = stream.read(&mut tmp).await.map_err(|e| format!("proxy CONNECT read failed: {e}"))?;
        if n == 0 {
            return Err("proxy closed connection during CONNECT".into());
        }
        buf.extend_from_slice(&tmp[..n]);
        if buf.windows(4).any(|w| w == b"\r\n\r\n") {
            break;
        }
        if buf.len() > 8192 {
            return Err("proxy CONNECT response header too large".into());
        }
    }
    let head = String::from_utf8_lossy(&buf);
    let status_line = head.lines().next().unwrap_or("");
    if !status_line.contains(" 200") {
        return Err(format!("proxy CONNECT rejected: {status_line}"));
    }
    Ok(stream)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parse_proxy_variants() {
        let p = parse_proxy_url("http://127.0.0.1:7892").unwrap();
        assert_eq!(p.host, "127.0.0.1");
        assert_eq!(p.port, 7892);
        assert!(p.auth_header.is_none());

        let p2 = parse_proxy_url("alice:secret@proxy.local:8080").unwrap();
        assert_eq!(p2.host, "proxy.local");
        assert_eq!(p2.port, 8080);
        assert_eq!(p2.auth_header.as_deref(), Some("Basic YWxpY2U6c2VjcmV0"));

        assert!(parse_proxy_url("socks5://127.0.0.1:1080").is_none());
        assert!(parse_proxy_url("  ").is_none());
    }
}
