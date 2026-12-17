# 数据源接入指南（Market Data Sources & Venue Feeds）

> [English](DATA_SOURCES.md) | **简体中文** | [返回中文主页](../README_ZH_CN.md)
>
> **适用版本**：PrismQuant `v0.34.0`（核心实现位于 `runtime_config.py`、`dashboard/kline_service.py`、`prism_core/realtime/mtm_service.py`、`broker/schwab_oauth.py`、`research_os/data_warehouse.py`、`venues/factory.py`）

---

## 1. 数据层架构概览：三市场统一、零密钥起步、免 451 容灾

PrismQuant 的数据接入层遵循**“零密钥即刻研究、按需渐进接入券商/商业源”**原则——无需付费订阅即可启动 Lumen OS 五大实验室、多周期 K 线看板与双市场模拟盘，随后可平滑升级至券商 OAuth2、交易所直连 WebSocket 或商业级 K 线接口，而无需改动策略代码。

所有数据源共享三条工程铁律：

1. **平台官方源优先与混源自动清理（v0.34.0）**：具备官方券商或主交易所通道时优先拉取官方原生数据——美股 4 大券商（`Schwab` / `IBKR` / `Alpaca` / `Tradier`）的日内与日线均优先采用官方源（Yahoo 仅作兜底，并在写入官方数据时自动清理旧 `yahoo_*` 记录）；加密市场优先采用主交易所官方接口（`Binance fapi` / `Bybit V5` / `OKX V5`），回填官方源时自动清理旧 `binance_vision_rich` 记录，杜绝混源污染。
2. **严格因果对齐（零未来函数）**：衍生品字段（资金费率、持仓量 OI）、宏观因子（`^VIX`、`^TNX`）与 SEC 公告均严格按时间戳 `<= bar_t` 前向填充，绝不拿未来数据覆盖历史 K 线。
3. **只读盯市隔离与多级容灾降级**：1 秒级实时盯市引擎（`CryptoRealtimeFeed` 与 `TradFiRealtimeFeed`）仅在内存中执行只读估值叠加，绝不抢写交易引擎账本锁；遇到地域 HTTP `451` 拦截或未配置券商密钥时，K 线、`omni_scanner`（Binance HTTP `451` 自动经 TLS 加固通道无缝回退至 OKX）与富数据仓同步自动按已验证的只读链路容灾切换（受 `kline_fallback_enabled = True` 控制）。

---

## 2. 美股传统金融数据源（US Equities & Options）

### 2.1 Charles Schwab（嘉信理财 · 美股首选主通道）

- **官方 OAuth2 回调地址**：`https://127.0.0.1`（定义于 `quant_system/broker/schwab_oauth.py` 的 `CALLBACK_URL`）。
- **一键授权接入**：
  - **命令行**：执行 `pquant connect` 打开浏览器完成登录授权；随后可运行 `pquant smoke` 执行一次只读 `SPY` 报价自检。
  - **网页看板**：进入 **「设置 → 交易渠道 / 嘉信 OAuth」**，填入 `SCHWAB_CLIENT_ID`（App Key）与 `SCHWAB_CLIENT_SECRET`（App Secret），发起 10 分钟内存态授权会话（`begin_web_oauth_session`），粘贴浏览器跳转后的完整 `https://127.0.0.1/?code=...` 回调链接（`complete_web_oauth_session`），系统将自动加密落盘并执行 `SPY` 日线只读连通校验。
  - 凭据与令牌在本地加密保存（Windows DPAPI `schwab-oauth.dpapi`，启用金库后由 `SovereignVault` 统一托管）。
- **7 天 Refresh Token 生命周期健康监控**：
  - `get_token_health()` 纯本机（零外网请求）计算嘉信 7 天 Refresh Token 剩余寿命。
  - 当剩余时间 **`< 24 小时`**（`status = "expiring_soon"`，`needs_reauth = true`）或已过期（`status = "expired"`）时，看板顶栏与 **Risk Center L1 硬门禁层** 自动触发重授权预警。
- **L1 NBBO 约 1 秒级实时盯市（`TradFiRealtimeFeed`）**：
  - 后台独立以约 `1.5s` 周期调用嘉信毫秒级单次批量报价接口 `quotes()`，实时采集当前持仓与核心关注池的 `last`、`bid`、`ask`、`prev_close`、`net_change` 与 `change_pct`。
- **5×23 扩展时段支持**：
  - 通过 `runtime_config.us_session_mode` 切换：`"23h"`（默认，覆盖盘前/常规盘中/盘后/夜盘）、`"extended"` 或 `"regular"`。
- **内置三大美股核心指数与 12 行业板块 ETF 热力图（`mtm_service.py`）**：
  - **三大核心指数**：
    - 纳斯达克综合指数：`$COMPX`（Yahoo 映射 `^IXIC`，ETF 代理 `QQQ`）
    - 标普 500 指数：`$SPX`（Yahoo 映射 `^GSPC`，ETF 代理 `SPY`）
    - 道琼斯工业指数：`$DJI`（Yahoo 映射 `^DJI`，ETF 代理 `DIA`）
  - **12 大行业板块 ETF**：`XLK`（科技）、`SMH`（半导体）、`XLF`（金融）、`XLV`（医疗保健）、`XLY`（可选消费）、`XLC`（通信服务）、`XLI`（工业）、`XLE`（能源）、`XLP`（必选消费）、`XLU`（公用事业）、`XLB`（原材料）、`XLRE`（房地产）。
- **OPRA / 嘉信期权链、隐含波动率与本地 GEX 缓存**：
  - 通过 `pquant collect-options --symbols SPY QQQ NVDA --strikes 24` 只读采集实时期权链快照，通过 `pquant scan-leaps` 扫描深度实值 LEAPS 替代合约；
  - `quant_system/options/pricing.py` 与 `quant_system/research_os/tradfi_alt_factors.py` 提供基于 Black-Scholes 隐含波动率、概率锥与本机 OPRA GEX / SEC 缓存叠加的只读风险微结构特征。

### 2.2 IBKR / Alpaca / Tradier 接入定位与当前限制

| 渠道 ID | 默认端点 | 鉴权与环境变量 | 定位与当前限制（v0.34.0） |
| :--- | :--- | :--- | :--- |
| `ibkr` | `https://127.0.0.1:5000/v1/api` | 本地 Client Portal Gateway + 可选 `IBKR_ACCOUNT_ID`（默认 `ibkr_verify_ssl=False` 适配本机自签证书） | 盈透证券本地网关接入，适合已有 IBKR 账户的开发者；依赖本机保持 Gateway 登录态，不支持免密钥公共行情。 |
| `alpaca` | `https://paper-api.alpaca.markets` | `ALPACA_API_KEY`、`ALPACA_API_SECRET` | 美股零佣金 REST API 券商适配器；当前版本为**客户端级接入**（适用于模拟与行情读取，尚未完成无人值守实盘加固）。 |
| `tradier` | `https://sandbox.tradier.com` | `TRADIER_ACCESS_TOKEN`、可选 `TRADIER_ACCOUNT_ID` | 美股与期权原生 REST API 券商适配器；当前版本为**客户端级接入**。 |

### 2.3 免密钥兜底源：Yahoo Finance 与研究台 BVC/CLV 近似

当尚未授权美股券商（或显式选择 `tradfi_kline_source = "yahoo"`）时，系统自动无缝回退至 Yahoo Finance 公开接口；一旦配置 `Schwab` / `IBKR` / `Alpaca` / `Tradier` 官方源，日内与日线均优先采用官方券商数据并自动清理同切片旧 `yahoo_*` 记录：

- **双主机容错轮询**：在 `query1.finance.yahoo.com` 与 `query2.finance.yahoo.com` 的 `/v8/finance/chart/{symbol}` 间自动轮询重试。
- **盘前/盘后估算与全周期 K 线（含 `30m` 与 `4h` 重采样）**：在非 `regular` 模式下自动附带 `includePrePost=true`，支持 `1m`/`5m`/`15m`/`30m`/`1h`/`1d`/`1w`/`1mo` 历史 K 线，并基于 Yahoo `60m` 确定性重采样生成美股 **`4h`** K 线；`TradFiRealtimeFeed` 采用 16 标的滚动分片并发拉取（`public_us_live`），确保 48–200 只大关注池不会饥饿。
- **Lumen OS 富数据仓 BVC/CLV 微结构近似（`data_warehouse.py`）**：因免费美股 OHLCV 不包含逐笔主动买卖方向，研究台对高频子柱自动应用严格因果的 **López de Prado Bulk Volume Classification（BVC）** 算法（基于过去 20 根子柱的因果滚动波动尺度 + 正态分布 CDF 拆分为主动买/卖量 `tbv`/`tbqv`/`taker_ls_ratio`，缺省辅以 CLV 近似），并因果前向对齐 `^VIX` 与 `^TNX` 宏观指标。

### 2.4 可选第三方高配 K 线源（`tradfi_kline_source`）

`UserRuntimeConfig.tradfi_kline_source` 支持以下取值：

`auto` | `schwab` | `ibkr` | `alpaca` | `tradier` | `yahoo` | `twelvedata` | `polygon` | `custom`

- 支持的美股 K 线周期：`1m`、`5m`、`15m`、**`30m`**、`1h`、**`4h`**（含 Yahoo `60m -> 4h` 重采样）、`1d`、`1w`、`1mo`。
- 接入 `twelvedata`、`polygon` 或需鉴权的 `custom` 端点时，在加密凭据库保存 `kline_tradfi_api_key` 或设置环境变量 `PRISMQUANT_TRADFI_KLINE_KEY`。

### 2.5 另类公开数据：SEC EDGAR（免密钥、严格遵守 Fair Access Policy）

- `quant_system/altdata/sec_8k_reader.py` 免密钥直连 `www.sec.gov` 与 `data.sec.gov`，采集法定 Form 8-K 重大公告（聚焦 Item `2.02` 业绩披露、`7.01` 重大信息、`8.01` 重大事项、`1.01` 重大协议、`5.02` 高管变动、`2.06` 资产减值、`4.02` 财报重述）与财报 PIT 历史数据。
- CLI 命令：`pquant scan-8k --symbols SPY NVDA GOOGL`（可选 `--deepseek` 生成结构化风险灯摘要）与 `pquant h19-watchlist --source live`。
- **User-Agent 与限频规范**：
  - 强烈建议通过环境变量 `SEC_USER_AGENT="YourName your.email@domain.com"` 或在仓库根目录创建 `.sec-user-agent` 文件配置合法联系人标识；
  - 代码内置进程级节流阀（`throttle_sec_request()`），强制单次请求间隔 `>= 120ms`（`<= 8.3 req/s`），严格遵守 SEC `<= 10 req/s` 公平访问政策。

---

## 3. 加密货币现货与永续数据源（7×24 Crypto）

### 3.1 主交易所官方优先与免 451 容灾（`Binance fapi` / `Bybit V5` / `OKX V5` / `data-api.binance.vision`）

- **主交易所官方优先（v0.34.0）**：DuckDB 富数据仓同步在可达时优先采用主交易所官方接口（`Binance fapi` / `Bybit V5` / `OKX V5`），切换回官方源时自动清理旧 `binance_vision_rich` 混源记录。
- **免 451 自动容灾**：遇到地域 HTTP `451` 拦截 `fapi.binance.com` / `api.binance.com` 时，`omni_scanner` 自动通过 TLS 加固通道无缝回退至 **OKX**，公共看板与只读回退亦可切至币安官方全球只读镜像（`https://data-api.binance.vision/api/v3/klines` 与 `/api/v3/aggTrades`）。
- 直接提供 **12 字段完整订单流 K 线**（包含成交额 `qv`、成交笔数 `n`、主动买量 `tbv` 与主动买额 `tbqv`）及带真实主动买卖标志（`is_buyer_maker`）的逐笔 `aggTrades`，驱动 Lumen OS 订单流足迹（Footprint）与价值区偏移分析。
- **使用边界**：`data-api.binance.vision` 仅作只读公共行情与容灾回退，**绝不承载交易下单或私有账户流**。

### 3.2 实时 WebSocket 直连流（`ws_stream.py` 与 `dual_ws_feed.py`）

PrismQuant 内置纯标准库 TLS WebSocket 客户端，支持 Full-Jitter 指数退避断线重连（`compute_reconnect_backoff`）与时钟偏移校准延迟统计：

| 核心模块 | 交易所与端点 | 实际订阅频道 | 用途 |
| :--- | :--- | :--- | :--- |
| `prism_core/realtime/ws_stream.py` | **Binance Futures**（`wss://fstream.binance.com/stream`） | `@markPrice@1s`、`@depth5@500ms`、`@miniTicker` | 1 秒级逐仓永续实时盯市、盘口 5 档价差监控与实时 K 线融合 |
| `prism_core/realtime/ws_stream.py` | **Bybit Linear**（`wss://stream.bybit.com/v5/public/linear`，备用 `stream.bytick.com`） | `tickers.{SYM}`、`publicTrade.{SYM}` | 7×24 USDT 永续实时标记价与公开逐笔成交流 |
| `prism_core/realtime/ws_stream.py` | **OKX Swap**（`wss://ws.okx.com:8443/ws/v5/public`，备用 `wsmy.okx.com`） | `mark-price`、`tickers`、`trades` | 7×24 USDT-SWAP 标记价、盘口与成交流 |
| `prediction/dual_ws_feed.py` | **Binance Combined Stream** | `@bookTicker`、`@aggTrade` | 250ms 瞬时价格脉冲与主动买卖失衡（OFI），与 Polymarket CLOB WS 并行联动 |
| `prism_core/realtime/binance_user_stream.py` | **Binance 私有用户数据流** | ListenKey 仓位/委托推送（默认关闭，可按需开启） | **只读**交易所-本地仓位对账，绝不发送任何委托 |

### 3.3 Bybit / OKX 真实资金费率（Funding Rate）与持仓量（OI）高可靠补源

`quant_system/research_os/data_warehouse.py` 中的 `_enrich_crypto_derivatives_fields()` 实现了三级免 451 容灾链：

`Binance fapi`（可达时优先） `->` `Bybit V5 公开永续` `->` `OKX V5 公开永续`

所有历史 8 小时资金费率与周期持仓量均按 `funding_ts <= bar_t`、`oi_ts <= bar_t` 严格因果前向填充，即便本地网络无法直连 `fapi.binance.com`，仍可为 DuckDB 富数据仓写入真实历史 Funding 与 OI。

### 3.4 加密 K 线源配置（`crypto_kline_source`）

`UserRuntimeConfig.crypto_kline_source` 支持以下取值：

`auto` | `binance_futures` | `binance_vision` | `bybit` | `okx` | `bitget` | `gateio` | `kucoin` | `hyperliquid` | `custom`

- 支持的加密 K 线周期：`1m`、`5m`、`15m`、**`30m`**、`1h`、`4h`、`1d`、`1w`、`1mo`。
- 在 `auto` 模式下，原所永续接口失败时自动回退至 `data-api.binance.vision`（`omni_scanner` 遇 Binance HTTP `451` 自动经 TLS 加固通道回退至 OKX）；针对传统资产映射永续合约（如 `XAUUSDT` -> `GC=F`、`XAGUSDT` -> `SI=F` 等），还会进一步映射至 Yahoo Finance 对应标的（`tradfi_perp_mirror`）。
- 自定义加密 K 线密钥存储键为 `kline_crypto_api_key`，对应环境变量 `PRISMQUANT_CRYPTO_KLINE_KEY`。

---

## 4. 11 家交易渠道汇总与实盘就绪等级表

下表完整汇总 `VENUE_PRESETS`（`quant_system/runtime_config.py` 与 `quant_system/venues/factory.py`）内置的 **11 家渠道**（4 家美股 + 7 家加密）及 `v0.34.0` 实盘成熟度评级：

| 序号 | 渠道 ID | 市场赛道 | 默认基础端点 | 免密钥公共行情 | 所需凭据 / 环境变量 | 实盘就绪等级（`v0.34.0`） |
| :---: | :--- | :--- | :--- | :---: | :--- | :--- |
| 1 | `schwab` | 美股 / 期权 | *(OAuth2 `api.schwabapi.com`)* | 否（自动回退 Yahoo） | `SCHWAB_CLIENT_ID`、`SCHWAB_CLIENT_SECRET` + OAuth2 | **A 级 — 美股首选可实盘通道**（官方 OAuth2 + 7 天健康监控 + 实盘门禁） |
| 2 | `ibkr` | 美股 | `https://127.0.0.1:5000/v1/api` | 否（自动回退 Yahoo） | 本机 Client Portal Gateway + 可选 `IBKR_ACCOUNT_ID` | **B 级 — 本地网关通道**（需本机保持 IBKR Gateway 登录态） |
| 3 | `alpaca` | 美股 | `https://paper-api.alpaca.markets` | 否 | `ALPACA_API_KEY`、`ALPACA_API_SECRET` | **C 级 — 客户端级接入**（支持模拟与 REST 行情，未做实盘对抗加固） |
| 4 | `tradier` | 美股 / 期权 | `https://sandbox.tradier.com` | 否 | `TRADIER_ACCESS_TOKEN`、可选 `TRADIER_ACCOUNT_ID` | **C 级 — 客户端级接入**（沙盒/REST 适配，未做实盘对抗加固） |
| 5 | `binance` | 加密现货 / U 本位永续 | `https://api.binance.com`（`fapi` / `data-api.binance.vision`） | 是 | `BINANCE_API_KEY`、`BINANCE_API_SECRET` | **A 级 — 实盘对抗已验证**（支持远端 API 提现权限红灯审计 + 服务端止损） |
| 6 | `bybit` | 加密现货 / 线性永续 | `https://api.bybit.com` | 是 | `BYBIT_API_KEY`、`BYBIT_API_SECRET`（或 OAuth） | **A 级 — 实盘对抗已验证**（支持远端 API 提现权限红灯审计 + 服务端止损） |
| 7 | `okx` | 加密现货 / USDT 永续 | `https://www.okx.com` | 是 | `OKX_API_KEY`、`OKX_API_SECRET`、`OKX_API_PASSPHRASE` | **A 级 — 实盘对抗已验证**（支持远端 API 提现权限红灯审计 + 服务端止损） |
| 8 | `bitget` | 加密现货 / U 本位永续 | `https://api.bitget.com` | 是 | `BITGET_API_KEY`、`BITGET_API_SECRET`、`BITGET_API_PASSPHRASE` | **C 级 — 仅行情与模拟（默认锁实盘）**（v0.34.0 已补齐原生 `client_order_id`、`reduce_position()` 与逐仓隔离，但暂不支持远端校验提现权限故默认锁实盘解锁） |
| 9 | `gateio` | 加密现货 / USDT 永续 | `https://api.gateio.ws` | 是 | `GATEIO_API_KEY`、`GATEIO_API_SECRET`（v4） | **C 级 — 仅行情与模拟（默认禁实盘）**（v0.34.0 已补齐原生 `client_order_id` 与挂单/急停撤单，尚未实现交易所端止损单） |
| 10 | `kucoin` | 加密现货 / 合约 | `https://api.kucoin.com` | 是 | `KUCOIN_API_KEY`、`KUCOIN_API_SECRET`、`KUCOIN_API_PASSPHRASE` | **C 级 — 仅行情与模拟（默认禁实盘）**（v0.34.0 已补齐原生 `client_order_id` 与挂单/急停撤单，尚未实现交易所端止损单） |
| 11 | `hyperliquid` | 链上永续 DEX | `https://api.hyperliquid.xyz` | 是 | 可选 `HYPERLIQUID_WALLET_ADDRESS`、`HYPERLIQUID_PRIVATE_KEY` | **D 级 — 只读与模拟**（零地域封锁 DEX 行情与查账，未开启实盘路由） |

> **安全提示**：所有渠道实盘委托默认全部关闭（`execution_mode = "paper"`）。可随时运行 `pquant health` 或在看板 **「设置 → 测试连接」** 执行 `$0` 零下单连通体检。

---

## 5. 预测市场与期权波动率曲面数据源

### 5.1 Polymarket Gamma + CLOB L2 实时深度盘口

核心实现位于 `quant_system/prediction/polymarket_client.py`：

- **Gamma API（`https://gamma-api.polymarket.com`）**：免密钥扫描活跃预测事件（`fetch_active_markets`、`fetch_crypto_updown_markets`），内置最低流动性（`$2,000`）、最低成交量（`$5,000`）与到期时间过滤，并对 5m/15m 短窗场次元数据实施进程级窗口缓存以防触发限流。
- **CLOB API（`https://clob.polymarket.com`）**：实时拉取 L2 订单簿深度（`fetch_clob_book` / 多线程并发 `fetch_clob_books_batch`）、中间价与动态吃单费率（`fetch_clob_fee_rate_bps`），通过 `simulate_clob_fill()` 按真实深度逐档模拟吃单 VWAP 滑点。
- **实盘护栏**：单笔实盘挂单硬上限 `PREDICTION_LIVE_SINGLE_ORDER_CAP_USD = $50.0`，链上签名需额外安装可选依赖 `pip install -e ".[polymarket]"`（`eth-account`）。

### 5.2 Deribit 实时期权波动率曲面（Breeden-Litzenberger 概率校准）

核心实现位于 `quant_system/prediction/deribit_options_pricer.py`：

- **免密钥公共期权链**：直连 `https://www.deribit.com/api/v2/public/get_book_summary_by_currency` 拉取 `BTC` / `ETH` 全链期权数据（60 秒内存缓存），按到期日与行权价构建无套利总方差曲面 $\sigma^2(K, T) \cdot T$。
- **按合约结构精确定价**：
  - **欧式门槛盘**（`above / below $K on date`）：采用 **Breeden-Litzenberger 数字看涨价差法** $-\frac{C(K + dK) - C(K - dK)}{2\,dK}$，自动吸收波动率微笑斜率 $d\sigma/dK \cdot \text{Vega}$；
  - **美式单触及障碍盘**（`reach / hit / dip to $K by date`）：应用 GBM 反射原理闭式单触及概率公式。
- **因果 Q → P 方差风险溢价（VRP）校准**：利用决策时刻前严格闭合的币安 1h K 线计算近 7 日已实现波动率 $RV_{7d}$，以 `vrp_ratio = clamp(RV_7d / IV_ATM, 0.78, 1.02)` 消除机构看跌期权崩盘险溢价导致的 Q 测度虚高，再与 Polymarket 真实 L2 深度扣费比对净优势与 1/4 凯利仓位。

---

## 6. 网络代理、自定义源、测速与 DuckDB 富数据仓同步

### 6.1 网络代理与本机回环自动跳过

代理路由由 `quant_system/venues/base.py`（`_resolve_live_proxies`）与 `quant_system/broker/schwab_oauth.py`（`_sync_proxy_env_for_httpx`）统一管控：

1. **解析优先级**：`runtime_config.http_proxy_url` > Windows 实时系统代理注册表（关闭系统代理后立即生效，不被启动期冻结的环境变量绑架） > `HTTP_PROXY` / `HTTPS_PROXY` 环境变量。
2. **自动跳过本机回环**：`_is_local_host()` 对 `127.0.0.1`、`localhost`、`::1` 强制走直连，同时自动向 `NO_PROXY` 追加 `localhost,127.0.0.1,::1`，保障本机看板（`127.0.0.1:8770`）、IBKR Gateway（`127.0.0.1:5000`）与嘉信 OAuth 回调（`https://127.0.0.1`）绝不被代理劫持。
3. **死代理自愈与连接池刷新**：对已关闭的本机代理端口在 80ms 内自动探测剔除；代理开关或端口变更时自动销毁旧 Keep-Alive 连接池，防止 TUN/代理切换后出现半开 Socket 挂死。

### 6.2 自定义 HTTP JSON K 线端点接入

将 `tradfi_kline_source` 或 `crypto_kline_source` 设为 `"custom"`，配置目标 URL 模板（受 `validate_custom_kline_url` SSRF 安全护栏保护）：

- **模板占位符**：支持 `{symbol}`、`{interval}`、`{limit}`（大小写均可；若 URL 不含占位符，自动拼接 `?symbol=...&interval=...&limit=...`）。
- **自动识别载荷格式**（`*_kline_custom_format`）：`auto` | `ohlcv_json`（对象数组） | `binance_array`（数组列表） | `tv_udf`（TradingView UDF 并行数组 `{t, o, h, l, c, v}`）。
- **灵活鉴权头**（`*_kline_custom_auth_header`）：默认 `Authorization`（自动补全 `Bearer ` 前缀），也支持自定义请求头（如 `X-API-Key`）或 `query:apikey` 查询参数注入。

### 6.3 渠道连通性诊断与全球 5 市场低延迟测速

- **渠道连通性自检（`pquant channel-doctor`）**：逐域名对比直连与代理可达性（币安 / 嘉信 / Yahoo / Bybit / OKX），快速定位被墙、HTTP `451` 与死代理残留：
  ```bash
  pquant channel-doctor
  pquant channel-doctor --no-proxy --json
  pquant channel-doctor --proxy http://127.0.0.1:7890 --timeout 3.0
  ```
- **命令行交易所 WS 测速（`pquant net bench`）**：
  ```bash
  pquant net bench --venue all --samples 3
  pquant net bench --venue binance --samples 5 --json
  ```
- **全球 5 市场低延迟测速（看板「设置 → 低延迟与云端」，`POST /api/cloud/net-bench`）**：
  对 `ALL_BENCH_VENUES`（`quant_system/cloud/net_bench.py`）全部 5 大全球市场端点并发实测 TCP P50 RTT 与 TLS 握手耗时，并给出 AWS 同机房选址建议：

  | 目标市场 | 测速端点 | 同机房云部署参考建议 |
  | :--- | :--- | :--- |
  | `binance` | `fstream.binance.com:443` | AWS 东京（`ap-northeast-1`）— 典型 RTT 1–4 ms |
  | `bybit` | `stream.bybit.com:443` | AWS 新加坡（`ap-southeast-1`）/ 东京 — 典型 RTT 2–6 ms |
  | `okx` | `ws.okx.com:8443` | AWS 香港 / 东京 — 典型 RTT 2–6 ms |
  | `schwab` | `api.schwabapi.com:443` | AWS 美东弗吉尼亚（`us-east-1`）/ 纽约 — 典型 RTT 3–12 ms |
  | `polymarket` | `clob.polymarket.com:443` | AWS 美东（`us-east-1`）/ 欧西 — 典型 RTT 3–10 ms |

### 6.4 DuckDB 富数据仓一键同步（`pquant data`）

Lumen OS 研究台与 Pure-Math CTA 回测均基于本地 **DuckDB 富数据仓**（`quant_system/research_os/data_warehouse.py`）；`v0.34.0` 内置 `rich_bars`、`warehouse_sync_log` 与 **`corporate_actions`** 三张表及 **混源自动清理器（mixed-source purger）**（接入官方券商时自动清理旧 `yahoo_*`，接入主交易所永续时自动清理旧 `binance_vision_rich`，详见 [`DATA_SPECIFICATION_ZH.md`](DATA_SPECIFICATION_ZH.md)）：

```bash
# 一键同步真实公开行情（Crypto 优先主交易所 Binance fapi / Bybit V5 / OKX V5 + Funding & OI；TradFi 优先官方券商、Yahoo 兜底 + BVC + VIX/TNX）
pquant data sync --market crypto --interval 15m --limit 1000
pquant data sync --market tradfi --interval 15m --limit 1000
pquant data sync --market all --interval 15m --limit 1500

# 按需指定标的池或交易所渠道
pquant data sync --market crypto --symbols BTCUSDT,ETHUSDT,SOLUSDT --interval 1h --limit 2000 --venue bybit

# 零密钥演示数据初始化（写入确定性合成数据 offline_deterministic_benchmark；默认保护跳过已有真实数据，需 --force 显式覆盖）
pquant data init --demo --market all --interval 15m --bars 1200

# 查看本地富数据仓覆盖与丰富度状态
pquant data status --market all
```

在网页看板中，进入 **Lumen OS 研究台** 点击 **「同步富数据仓」** 即可一键触发相同的 DuckDB 同步流水线。

---

## 相关文档

- [系统架构白皮书 (`ARCHITECTURE_ZH.md`)](../ARCHITECTURE_ZH.md)
- [Agent 接入指南 (`docs/AGENT_INTEGRATION_ZH.md`)](AGENT_INTEGRATION_ZH.md)
- [安全架构与 PrismVault (`SECURITY.md`)](../SECURITY.md)
- [执行保真模型 (`docs/EXECUTION_REALISM.md`)](EXECUTION_REALISM.md)
- [免责声明与法律风险告知 (`docs/DISCLAIMER_ZH.md`)](DISCLAIMER_ZH.md)
