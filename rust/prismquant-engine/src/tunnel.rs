//! 仅在选择虚拟网卡时启用。各行情客户端共用本机入口，安全连接仍由客户端校验证书。
use crate::{binance::proxy_config, tun};
use std::os::windows::io::{FromRawHandle, OwnedHandle};
use std::sync::atomic::{AtomicU16, Ordering};
use std::{io, net::Ipv4Addr, sync::Arc, time::Duration};
use windows_sys::Win32::System::Threading::CreateEventW;
use tokio::{
    io::{AsyncReadExt, AsyncWriteExt},
    net::{TcpListener, TcpStream},
    sync::Semaphore,
    time::{sleep, timeout},
};

pub(crate) fn settings(raw: &str) -> Option<(&str, u16)> {
    let port: u16 = raw.strip_prefix("tun://Meta:")?.parse().ok()?;
    (port >= 1024 && raw == format!("tun://Meta:{port}")).then_some(("Meta", port))
}

static LISTENING: AtomicU16 = AtomicU16::new(0);

pub(crate) fn listening(port: u16) -> bool {
    LISTENING.load(Ordering::Acquire) == port
}

// 只有绑定成功的行情进程持有该事件。监听结束或进程退出时，系统释放句柄。
fn publish_listener(port: u16) -> io::Result<OwnedHandle> {
    let name: Vec<u16> = format!("Local\\PrismQuant.Meta.{port}\0").encode_utf16().collect();
    let event = unsafe { CreateEventW(std::ptr::null(), 1, 1, name.as_ptr()) };
    if event.is_null() {
        return Err(io::Error::last_os_error());
    }
    Ok(unsafe { OwnedHandle::from_raw_handle(event) })
}

fn destination(line: &str) -> Option<(&str, u16)> {
    let mut parts = line.split_ascii_whitespace();
    if parts.next()? != "CONNECT" { return None; }
    let (host, port) = parts.next()?.rsplit_once(':')?;
    if !matches!(parts.next()?, "HTTP/1.0" | "HTTP/1.1") || parts.next().is_some() { return None; }
    let port = port.parse().ok()?;
    if !matches!(port, 443 | 8443 | 9443) || host.len() > 253 || !host.contains('.') ||
        host.parse::<Ipv4Addr>().is_ok() || host.split('.').any(|s| s.is_empty() || s.len() > 63 ||
            !s.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'-')) {
        return None;
    }
    Some((host, port))
}

async fn establish(client: &mut TcpStream, alias: &str, config: &str) -> io::Result<TcpStream> {
    let bad = || io::Error::from(io::ErrorKind::InvalidInput);
    let mut buf = [0u8; 8192];
    let mut n = 0;
    loop {
        let read = client.read(&mut buf[n..]).await?;
        if read == 0 { return Err(bad()); }
        n += read;
        if buf[..n].ends_with(b"\r\n\r\n") { break; }
    }
    let first = std::str::from_utf8(&buf[..n]).map_err(|_| bad())?.lines().next().ok_or_else(bad)?;
    let (host, port) = destination(first).ok_or_else(bad)?;
    if proxy_config().as_deref().ok() != Some(config) {
        return Err(io::ErrorKind::PermissionDenied.into());
    }
    let upstream = tun::connect(alias, host, port).await?;
    upstream.set_nodelay(true)?;
    Ok(upstream)
}

async fn relay(mut client: TcpStream, config: &str) -> io::Result<()> {
    let (alias, _) = settings(config).ok_or(io::ErrorKind::InvalidInput)?;
    client.set_nodelay(true)?;
    let Ok(Ok(mut upstream)) = timeout(Duration::from_secs(4), establish(&mut client, alias, config)).await else {
        return client.write_all(b"HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\n\r\n").await;
    };
    let local = upstream.local_addr()?.ip();
    if proxy_config().as_deref().ok() != Some(config) || !tun::active(alias, local) { return Ok(()); }
    client.write_all(b"HTTP/1.1 200 Connection Established\r\n\r\n").await?;
    let changed = async {
        loop {
            sleep(Duration::from_millis(500)).await;
            if proxy_config().as_deref().ok() != Some(config) || !tun::active(alias, local) { break; }
        }
    };
    tokio::select! {
        _ = changed => Ok(()),
        result = tokio::io::copy_bidirectional(&mut client, &mut upstream) => result.map(|_| ()),
    }
}

pub async fn start() -> io::Result<()> {
    let Ok(config) = proxy_config() else { return Ok(()); };
    let Some((_, port)) = settings(&config) else { return Ok(()); };
    let listener = TcpListener::bind((Ipv4Addr::LOCALHOST, port)).await?;
    let event = publish_listener(port)?;
    LISTENING.store(port, Ordering::Release);
    let slots = Arc::new(Semaphore::new(256));
    tokio::spawn(async move {
        while let Ok((client, _)) = listener.accept().await {
            let Ok(slot) = slots.clone().try_acquire_owned() else { continue; };
            let config = config.clone();
            tokio::spawn(async move {
                let _slot = slot;
                let _ = relay(client, &config).await;
            });
        }
        LISTENING.store(0, Ordering::Release);
        drop(event);
    });
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn pinned_tunnel_only() {
        assert_eq!(settings("tun://Meta:8772"), Some(("Meta", 8772)));
        for raw in ["tun://WLAN:8772", "tun://Meta:08772", "tun://Meta:99999", "tun://Meta:80", "direct"] {
            assert!(settings(raw).is_none());
        }
    }
    #[test]
    fn only_public_tls_destinations() {
        assert_eq!(destination("CONNECT api.binance.com:443 HTTP/1.1"), Some(("api.binance.com", 443)));
        for line in ["GET / HTTP/1.1", "CONNECT 127.0.0.1:443 HTTP/1.1", "CONNECT one.test:80 HTTP/1.1",
                     "CONNECT localhost:443 HTTP/1.1", "CONNECT x@localhost.example:443 HTTP/1.1"] {
            assert!(destination(line).is_none());
        }
    }
}
