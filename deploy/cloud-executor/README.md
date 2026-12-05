# PrismQuant Cloud Co-Region Executor (`< 5ms` RTT Guide)

This directory isolates the **Cloud Execution Plane** from your **Local Development & Control Plane** (Windows/macOS workstation running IDE, Web Dashboard, Ollama, and AI Agents).

> **Status / 状态**: this is a **deployment template**, not a shipped daemon. The repository provides the Compose/Dockerfile scaffolding and the local control-side `SignedControlChannel` (HMAC-SHA256 + 30s anti-replay, disabled by default); a cloud-side executor service is **not** bundled yet, so treat `<5ms` as the co-location target of the recommended topology, not a measured product feature.

## 1. Recommended Cloud Region & Cost (~$10–$18/mo)

| Exchange Venue | Matching Engine Region | Recommended Cloud Instance | Typical WS RTT |
|---|---|---|---|
| **Binance Futures (`fstream.binance.com`)** | **AWS Tokyo (`ap-northeast-1`)** | AWS Lightsail / EC2 `t4g.small` (2 vCPU, 2 GB RAM, ARM64) | **1–4 ms** |
| **Bybit V5 (`stream.bybit.com`)** | **AWS Singapore (`ap-southeast-1`)** | AWS `t4g.small` or Tokyo cross-AZ | **2–6 ms** |
| **OKX V5 (`ws.okx.com:8443`)** | **AWS Hong Kong / Tokyo** | AWS `ap-northeast-1` / `ap-east-1` | **2–6 ms** |

Verify latency from any host before deploying:

```bash
pquant net bench --venue binance --samples 5
```

## 2. Security Topology (Zero Public Ports)

1. **Dedicated Sub-Account API Key**: Create an exchange sub-account API key with **Withdrawals DISABLED**, **IP Whitelist locked strictly to the cloud instance Elastic IP**, and capped sub-account margin.
2. **Private Control Tunnel Only**: Never open port `8770` to `0.0.0.0`. Tunnel between your local workstation and cloud node via WireGuard, Tailscale, or SSH:
   ```bash
   ssh -N -L 18770:127.0.0.1:8770 ubuntu@<cloud-executor-ip>
   ```
3. **Signed Control Envelopes**: Remote config pushes and `KILL` signals are signed with `SignedControlChannel` (`HMAC-SHA256` + 30s anti-replay window).

## 3. Launch Headless Executor

```bash
cd deploy/cloud-executor
mkdir -p runtime
docker compose up -d --build
docker compose logs -f prismquant-executor
```
