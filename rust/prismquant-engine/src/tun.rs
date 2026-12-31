//! 只允许经指定虚拟网卡访问行情，域名解析不走系统默认解析器。
use std::hash::{BuildHasher, RandomState};
use std::io::{self, ErrorKind};
use std::net::{IpAddr, Ipv4Addr};
use std::os::windows::io::AsRawSocket;
use std::time::Duration;
use tokio::net::{TcpSocket, TcpStream, UdpSocket};
use tokio::time::timeout;
use windows_sys::Win32::Foundation::ERROR_BUFFER_OVERFLOW;
use windows_sys::Win32::NetworkManagement::{
    IpHelper::*,
    Ndis::{IfOperStatusUp, NET_IF_ADMIN_STATUS_UP},
};
use windows_sys::Win32::Networking::WinSock::{
    setsockopt, IpDadStatePreferred, WSAGetLastError, AF_INET, IPPROTO_IP, IP_UNICAST_IF, SOCKADDR_IN,
    SOCKET_ADDRESS,
};

#[derive(Clone, Copy, PartialEq, Eq)]
struct Tunnel {
    luid: u64,
    index: u32,
    source: Ipv4Addr,
    dns: Ipv4Addr,
}

fn unavailable() -> io::Error {
    io::Error::new(ErrorKind::AddrNotAvailable, "指定隧道或其域名服务器不可用")
}

// 地址来自系统返回的适配器缓冲区，只在缓冲区存活期间调用。
unsafe fn ipv4(addr: SOCKET_ADDRESS) -> Option<Ipv4Addr> {
    if addr.lpSockaddr.is_null() || addr.iSockaddrLength < size_of::<SOCKADDR_IN>() as i32 {
        return None;
    }
    let sin = addr.lpSockaddr.cast::<SOCKADDR_IN>().read_unaligned();
    (sin.sin_family == AF_INET).then(|| Ipv4Addr::from(sin.sin_addr.S_un.S_addr.to_ne_bytes()))
}

fn tunnel(alias: &str) -> io::Result<Tunnel> {
    if alias.trim().is_empty() || alias.contains('\0') {
        return Err(unavailable());
    }
    let name: Vec<_> = alias.encode_utf16().chain([0]).collect();
    unsafe {
        let mut row: MIB_IF_ROW2 = std::mem::zeroed();
        if ConvertInterfaceAliasToLuid(name.as_ptr(), &mut row.InterfaceLuid) != 0
            || GetIfEntry2(&mut row) != 0
            || row.InterfaceIndex == 0
            || row.OperStatus != IfOperStatusUp
            || row.AdminStatus != NET_IF_ADMIN_STATUS_UP
            || row.InterfaceAndOperStatusFlags._bitfield & 1 != 0 // 硬件接口
            || !matches!(row.Type, IF_TYPE_PROP_VIRTUAL | IF_TYPE_TUNNEL | IF_TYPE_ETHERNET_CSMACD)
        {
            return Err(unavailable());
        }
        // 用八字节对齐的缓冲区接收系统链表，网卡变化时按实际大小重试。
        let mut size = 15 * 1024u32;
        let buf = loop {
            let mut buf = vec![0u64; size.div_ceil(8) as usize];
            let ptr = buf.as_mut_ptr().cast::<IP_ADAPTER_ADDRESSES_LH>();
            let flags = GAA_FLAG_SKIP_ANYCAST | GAA_FLAG_SKIP_MULTICAST | GAA_FLAG_SKIP_FRIENDLY_NAME;
            match GetAdaptersAddresses(AF_INET as u32, flags, std::ptr::null(), ptr, &mut size) {
                ERROR_BUFFER_OVERFLOW if size as usize > buf.len() * 8 => continue,
                0 => break buf,
                err => return Err(io::Error::from_raw_os_error(err as i32)),
            }
        };
        // 三条链表的指针只在系统填好的同一缓冲区内使用。
        let first = buf.as_ptr().cast::<IP_ADAPTER_ADDRESSES_LH>().as_ref();
        let a = std::iter::successors(first, |a| a.Next.as_ref())
            .find(|a| {
                a.Luid.Value == row.InterfaceLuid.Value
                    && a.Anonymous1.Anonymous.IfIndex == row.InterfaceIndex
                    && a.OperStatus == IfOperStatusUp
            })
            .ok_or_else(unavailable)?;
        for ip in std::iter::successors(a.FirstUnicastAddress.as_ref(), |ip| ip.Next.as_ref()) {
            if ip.DadState != IpDadStatePreferred || ip.OnLinkPrefixLength != 30 {
                continue;
            }
            let Some(source) = ipv4(ip.Address) else { continue };
            let dns = std::iter::successors(a.FirstDnsServerAddress.as_ref(), |d| d.Next.as_ref())
                .filter_map(|d| ipv4(d.Address))
                .find(|dns| peer(source, *dns));
            if let Some(dns) = dns {
                return Ok(Tunnel {
                    luid: a.Luid.Value,
                    index: row.InterfaceIndex,
                    source,
                    dns,
                });
            }
        }
        Err(unavailable())
    }
}

fn peer(source: Ipv4Addr, dns: Ipv4Addr) -> bool {
    // /30 只有两个可用主机，另一端必须是此接口配置的域名服务器。
    matches!(source.to_bits() & 3, 1 | 2)
        && source.to_bits() ^ dns.to_bits() == 3
        && !source.is_loopback()
        && !source.is_link_local()
        && (1..224).contains(&source.octets()[0])
}

fn pin(socket: &impl AsRawSocket, index: u32) -> io::Result<()> {
    let value = index.to_be_bytes();
    unsafe {
        if setsockopt(
            socket.as_raw_socket() as _,
            IPPROTO_IP,
            IP_UNICAST_IF,
            value.as_ptr(),
            4,
        ) != 0
        {
            return Err(io::Error::from_raw_os_error(WSAGetLastError()));
        }
    }
    Ok(())
}

fn allowed(ip: Ipv4Addr, tun: Tunnel) -> bool {
    // 保留隧道使用的 198.18.0.0/15 映射，排除隧道自身的直连子网。
    !ip.is_private()
        && !ip.is_loopback()
        && !ip.is_link_local()
        && !ip.is_documentation()
        && !matches!(
            ip.octets(),
            [0 | 224..=255, ..] | [100, 64..=127, ..] | [192, 0, 0, _]
        )
        && ip.to_bits() >> 2 != tun.source.to_bits() >> 2
}

fn question(host: &str) -> io::Result<Vec<u8>> {
    let id = RandomState::new().hash_one(host) as u16;
    let mut q = vec![0, 0, 1, 0, 0, 1, 0, 0, 0, 0, 0, 0];
    q[..2].copy_from_slice(&id.to_be_bytes());
    for label in host.split('.') {
        if !(1..=63).contains(&label.len())
            || host.len() > 253
            || !label.bytes().all(|c| c.is_ascii_alphanumeric() || c == b'-')
        {
            return Err(ErrorKind::InvalidInput.into());
        }
        q.push(label.len() as u8);
        q.extend_from_slice(label.as_bytes());
    }
    q.extend_from_slice(&[0, 0, 1, 0, 1]);
    Ok(q)
}

// 仅展开当前报文内的压缩名称，限制跳转次数和名称长度。
fn name(msg: &[u8], cursor: &mut usize) -> Option<Vec<u8>> {
    let mut pos = *cursor;
    let mut out = Vec::new();
    let mut jumped = false;
    for _ in 0..128 {
        let n = *msg.get(pos)? as usize;
        pos += 1;
        if n >= 192 {
            if !jumped {
                *cursor = pos + 1;
            }
            jumped = true;
            pos = ((n & 63) << 8) | *msg.get(pos)? as usize;
        } else if n == 0 {
            if !jumped {
                *cursor = pos;
            }
            return Some(out);
        } else {
            if n > 63 || out.len() + n + 1 > 254 {
                return None;
            }
            out.push(n as u8);
            out.extend_from_slice(msg.get(pos..pos + n)?);
            pos += n;
        }
    }
    None
}

fn answer(q: &[u8], msg: &[u8], tun: Tunnel) -> Option<Ipv4Addr> {
    if msg.len() < q.len()
        || msg[..2] != q[..2]
        || msg[2] & 0xfa != 0x80
        || msg[3] & 15 != 0
        || msg[4..6] != [0, 1]
        || !msg[12..q.len()].eq_ignore_ascii_case(&q[12..])
    {
        return None;
    }
    let mut owner = q[12..q.len() - 5].to_vec();
    let mut pos = q.len();
    for _ in 0..u16::from_be_bytes([msg[6], msg[7]]) {
        let record = name(msg, &mut pos)?;
        let h = msg.get(pos..pos + 10)?;
        pos += 10;
        let end = pos + u16::from_be_bytes([h[8], h[9]]) as usize;
        let data = msg.get(pos..end)?;
        if record.eq_ignore_ascii_case(&owner) && h[2..4] == [0, 1] {
            if h[..2] == [0, 1] {
                let ip = Ipv4Addr::from(<[u8; 4]>::try_from(data).ok()?);
                if allowed(ip, tun) {
                    return Some(ip);
                }
            } else if h[..2] == [0, 5] {
                owner = name(msg, &mut pos)?;
                if pos != end {
                    return None;
                }
            }
        }
        pos = end;
    }
    None
}

async fn resolve(tun: Tunnel, host: &str) -> io::Result<Ipv4Addr> {
    if let Ok(ip) = host.parse::<Ipv4Addr>() {
        return allowed(ip, tun).then_some(ip).ok_or_else(unavailable);
    }
    let q = question(host)?;
    let socket = UdpSocket::bind((tun.source, 0)).await?;
    pin(&socket, tun.index)?;
    socket.connect((tun.dns, 53)).await?;
    socket.send(&q).await?;
    let mut buf = [0; 4096];
    let len = socket.recv(&mut buf).await?;
    answer(&q, &buf[..len], tun).ok_or_else(unavailable)
}

pub async fn connect(alias: &str, host: &str, port: u16) -> io::Result<TcpStream> {
    let tun = tunnel(alias)?;
    let ip = timeout(Duration::from_secs(3), resolve(tun, host)).await??;
    let socket = TcpSocket::new_v4()?;
    pin(&socket, tun.index)?;
    socket.bind((tun.source, 0).into())?;
    if tunnel(alias)? != tun {
        return Err(unavailable());
    }
    let stream = timeout(Duration::from_secs(8), socket.connect((ip, port).into())).await??;
    if stream.local_addr()?.ip() != tun.source || tunnel(alias)? != tun {
        return Err(unavailable());
    }
    Ok(stream)
}

pub fn active(alias: &str, local: IpAddr) -> bool {
    tunnel(alias).is_ok_and(|tun| local == tun.source)
}

#[cfg(test)]
mod tests {
    use super::*;

    const TUN: Tunnel = Tunnel {
        luid: 1,
        index: 77,
        source: Ipv4Addr::new(198, 18, 0, 1),
        dns: Ipv4Addr::new(198, 18, 0, 2),
    };

    #[test]
    fn only_tunnel_peer_and_external_targets() {
        assert!(peer(TUN.source, TUN.dns));
        assert!(!peer(TUN.source, TUN.source));
        assert!(!peer(TUN.source, Ipv4Addr::new(198, 18, 0, 6)));
        for raw in [
            "0.0.0.0",
            "10.2.3.4",
            "100.64.1.1",
            "127.1.2.3",
            "169.254.0.1",
            "172.22.1.1",
            "192.168.1.2",
            "198.18.0.2",
            "224.0.0.1",
            "255.255.255.255",
        ] {
            assert!(!allowed(raw.parse().unwrap(), TUN));
        }
        assert!(allowed(Ipv4Addr::new(198, 19, 0, 1), TUN));
        assert!(!active("", TUN.source.into()));
        assert!(!active("Meta\0无效", TUN.source.into()));
    }

    #[test]
    fn dns_only_accepts_matching_answers() {
        let q = question("market.invalid").unwrap();
        let mut msg = q.clone();
        msg[2] = 0x81;
        msg[7] = 1;
        msg.extend_from_slice(&[192, 12, 0, 1, 0, 1, 0, 0, 0, 30, 0, 4, 198, 18, 0, 9]);
        assert_eq!(answer(&q, &msg, TUN), Some(Ipv4Addr::new(198, 18, 0, 9)));
        for n in 0..msg.len() {
            assert!(answer(&q, &msg[..n], TUN).is_none());
        }
        for (index, value) in [
            (0, msg[0] ^ 1),
            (2, 0x83),
            (3, 3),
            (13, b'x'),
            (q.len() + 1, q.len() as u8),
            (msg.len() - 4, 127),
        ] {
            let mut bad = msg.clone();
            bad[index] = value;
            assert!(answer(&q, &bad, TUN).is_none());
        }
        // 别名和地址都使用报文内压缩指针，只接受原问题的解析链。
        let mut alias = msg[..q.len()].to_vec();
        alias[7] = 2;
        alias.extend_from_slice(&[192, 12, 0, 5, 0, 1, 0, 0, 0, 30, 0, 4, 1, b'a', 192, 12]);
        alias.extend_from_slice(&[192, (q.len() + 12) as u8]);
        alias.extend_from_slice(&msg[q.len() + 2..]);
        assert_eq!(answer(&q, &alias, TUN), Some(Ipv4Addr::new(198, 18, 0, 9)));
        alias[q.len() + 17] = 12;
        assert!(answer(&q, &alias, TUN).is_none());
        for host in ["", "a..b", "::1", "bad/name", &"a".repeat(64)] {
            assert!(question(host).is_err());
        }
    }
}
