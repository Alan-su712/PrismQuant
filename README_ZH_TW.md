<div align="center">

<p>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/banner_dark.svg" />
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/banner_light.svg" />
    <img src="docs/assets/banner_light.svg" width="100%" alt="PrismQuant · Lumen OS 2.0" />
  </picture>
</p>

# PrismQuant · Lumen OS 2.0

### 本地優先的開源量化研究與交易作業系統

**A [PRISM Studio](https://github.com/prismquant-studio) project · 基於 Lumen OS 2.0 (`v0.40.0`) · 專為獨立量化交易者打造的機構級研究與執行底座**

[English](README.md) · [简体中文](README_ZH_CN.md) · **繁體中文** · [日本語](README_JA.md) · [한국어](README_KO.md) · [Deutsch](README_DE.md) · [Français](README_FR.md) · [Español](README_ES.md)

[![License: Apache-2.0](https://img.shields.io/badge/License-Apache--2.0-2563EB.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg?logo=python&logoColor=white)](pyproject.toml)
[![Windows 11 桌面端: v0.40.0 預覽版](https://img.shields.io/badge/Windows%2011%20Desktop-v0.40.0%20Preview%20(.exe)-0078D4.svg?logo=windows11&logoColor=white)](https://github.com/Alan-su712/PrismQuant/releases/tag/v0.40.0)
[![Lumen OS 2.0: Pure-Math CTA × Alpha-X v3](https://img.shields.io/badge/Lumen%20OS%202.0-Pure--Math%20CTA%20%C3%97%20Alpha--X%20v3-0A9EDC.svg)](ARCHITECTURE_ZH.md)
[![i18n: 8 Languages Web & CLI](https://img.shields.io/badge/i18n-8%20Languages%20(Web%20%26%20CLI)-6366F1.svg)](docs/BEGINNER_TUTORIAL.md)
[![LLM Agents: MCP + 13 Clients](https://img.shields.io/badge/LLM%20Agents-MCP%20%C2%B7%2013%20Clients-7C3AED.svg)](ARCHITECTURE_ZH.md)
[![Local-First: PrismVault](https://img.shields.io/badge/Local--First-PrismVault-10B981.svg)](SECURITY.md)
[![Markets: US Equities · Crypto · Prediction](https://img.shields.io/badge/Markets-US%20Equities%20%C2%B7%20Crypto%20%C2%B7%20Prediction-F59E0B.svg)](ARCHITECTURE_ZH.md)

[這是什麼](#prismquant-是什麼) · [系統架構](#系統架構) · [核心能力](#核心能力) · [快速開始](#快速開始) · [造船指南](#造船指南如何打造您的專屬策略) · [設計哲學與開源紅線](#設計哲學與開源紅線) · [成熟度揭露](#誠實成熟度揭露) · [文件索引](#文件索引)


<p>
  <a href="docs/CLAIMS.md">
    <img src="docs/assets/evidence_falsification_card.svg" width="100%" alt="PrismQuant 0/35 證偽帳本與證據總覽" />
  </a>
</p>
</div>

> [!IMPORTANT]
> **v0.40.0 · Lumen OS 2.0（PyPI `prismquant-os`）重點更新**：全新發布 **Windows 11 原生桌面端公開預覽版**（`.NET 10 + Avalonia 11 + Skia 120fps`，提供免裝運行時的標準 Inno Setup 安裝程式 [`PrismQuant-Setup-v0.40.0-Preview-win-x64.exe`](https://github.com/Alan-su712/PrismQuant/releases/tag/v0.40.0) 與可攜包 `PrismQuant-Windows-x64-Preview.zip`）、**6 條機構級中台 API（`routes_institutional.py`）** 與影子盤晉級人工審批閉環、**12 家官方券商與交易所（新增 Moomoo）**、**預測市場 Phase 9 全端防線**、**EDFS + 進程級 2025+ 物理氣隙守衛 + OS 級評估器沙盒**，以及 **230 個受控 Python 模組（25 子包、771 邊、0 違規）、9 個零建置 Web JS 模組（`1,502,011 B` LF）、42 個 CLI 子指令、13 端本地 MCP 與 1,282 項自動化測試（188 個測試檔）**（詳見 [CHANGELOG.md](CHANGELOG.md) 與 [desktop-win/README.md](desktop-win/README.md)）。

| Windows 11 桌面端預覽 · 總覽與 12 板塊熱力圖 | Windows 11 桌面端預覽 · 交易終端與 K 線盤口 |
| :---: | :---: |
| <img src="docs/assets/preview_v040_desktop_overview.png" alt="PrismQuant v0.40.0 Preview Windows 11 桌面端總覽" width="100%" /> | <img src="docs/assets/preview_v040_desktop_trade.png" alt="PrismQuant v0.40.0 Preview Windows 11 桌面端交易終端" width="100%" /> |
| **Lumen 作戰牆 · 三市場共振星圖** | **量化研究台 · DuckDB 截面與滾動 IC** |
| <img src="docs/assets/preview_v040_desktop_mission.png" alt="PrismQuant v0.40.0 Preview Windows 11 作戰牆" width="100%" /> | <img src="docs/assets/preview_v040_desktop_research.png" alt="PrismQuant v0.40.0 Preview Windows 11 量化研究台" width="100%" /> |

---

## PrismQuant 是什麼？

**PrismQuant** 是一套完全運行在您個人電腦上的 **開源、本地優先（Local-First）量化研究與執行作業系統**。

它將現代量化交易最核心的五個環節整合進一套單機工程底座：**DuckDB L2/L3 富資料倉**、**Lumen OS 五大研究實驗室**、**純數學多資產 CTA × Alpha-X 凸性執行引擎**、**多市場獨立下單終端**，以及 **PrismVault 零信任本地金庫 + 原生 MCP AI 協作介面**。資料、策略原始碼、券商金鑰與執行狀態全部留在本地，不託管金鑰、不收訂閱費，也沒有黑盒「AI 喊單」噱頭。

| 維度 | PrismQuant 提供的工程底座 |
| :--- | :--- |
| **覆蓋市場** | 平台優先美股現貨與 ETF（Schwab / IBKR / Alpaca / Tradier，Yahoo 僅兜底）、7×24 加密永續合約（Binance / Bybit / OKX / Bitget / Gate.io / KuCoin / Hyperliquid，Binance HTTP 451 自動降級 OKX）、鏈上預測市場（Polymarket Route A） |
| **決策與執行雙核** | **Pure-Math CTA × Alpha-X v3**（`1h/4h/1d` 柔和多週期合成 + 橫截面動量 + **Gârleanu & Pedersen (2013)** 精確閉式動態再平衡 + **Man AHL (2015)** 鐘形響應 + Bybit/OKX 真實資金費率/OI + Ledoit-Wolf QP + 目標波動率槓桿）× **`ConvexityExecutionFSM`**（Maker 0.02% 降費 + ATR 硬止損 + 保本後 `+1.80R` 贏家加碼 + 移動止盈）+ **5 套核心策略** & 自訂 `.py` 6 關 AST 沙盒外掛（9 個學術基線折疊） |
| **研究作業系統** | **Lumen OS 1.5**：DuckDB L2/L3 本地富資料倉、**EDFS** + **雙循環自主 LLM 研究** + 進程級氣隙守衛、防前視 Point-in-Time 硬鎖、AST 安全因子實驗室、真實逐筆 Footprint、4-State 因果 HMM、80/20 硬鎖盲測與多折 Walk-Forward |
| **多語言與互動終端** | **9 個零建置 JS 模組（1,728,820 B）**，Web 看板與 **42 個 CLI 子指令**全面支援 **8 語種（1,124 個 DOM i18n 鍵）零重新整理即時切換**（简中 / 繁中 / EN / 日本語 / 한국어 / Deutsch / Français / Español）、Material You / Aurora 雙風格與多分頁渠道隔離 |
| **安全與風控工程** | **PrismVault**（scrypt + AES-256-GCM + TOTP + HMAC 稽核鏈）、選用本地管理員登入鎖（啟用時保護 `/evidence`）、M2 協作式稽核鉤子外掛子進程沙盒（`plugin_sandbox.py`）與 **EDFS OS 級評估器沙盒（`edfs/sandbox.py`：Windows AppContainer/Job Object & POSIX、零 `pickle`、嚴格 JSON IPC）**、全域 `KILL_SWITCH`（7 加密永續渠道撤開倉保留 `reduceOnly` 止損）、硬性 `<= 30x` 全域槓桿封頂（`40x`/`125x` 沙盒亦永久封禁；TradFi `<= 10x`/盤外 `<= 3x`）、美股 `LiveBroker` fsync 預寫意圖與獨立 `<= 1s` 急停監視器、M1 監督器與 M3 上線門禁 |
| **AI 協作邊界** | 原生 **STDIO MCP Server**（一鍵對接 **13 大本地 AI 用戶端**：`antigravity` / `claude-code` / `cursor` / `codex` / `opencode` / `openclaw` / `hermes` / `pi` / `deepseek-harness` / `zcode` / `workbuddy` / `qoder` / `kimi-code`）+ EDFS 研究調度台；**LLM 嚴禁接觸實盤下單鍵** |

---

## 系統架構

PrismQuant 採用嚴格分層的本地優先架構，各層之間以確定性契約與安全邊界物理隔離：

```mermaid
flowchart TB
    subgraph L1["1. 平台優先資料接入與 DuckDB 富資料倉（PIT 硬鎖）"]
        direction LR
        D1["美股行情（平台優先）<br/>Schwab · IBKR · Alpaca · Tradier<br/>Yahoo 僅作兜底回退"]:::data
        D2["加密現貨與永續（平台優先）<br/>Binance · Bybit · OKX<br/>HTTP 451 -> OKX · Vision 兜底"]:::data
        D3["預測市場與波動率<br/>Polymarket L2 CLOB<br/>Deribit 選擇權曲面"]:::data
        W[("DuckDB L2/L3 本地富資料倉<br/>pit_guard.py · corporate_actions")]:::store
        D1 --> W
        D2 --> W
        D3 --> W
    end

    subgraph L2["2. Lumen OS 1.5 研究台與 EDFS 氣隙沙盒（80/20 硬鎖盲測）"]
        direction LR
        R1["橫截面與足跡實驗室<br/>6 因子賽馬 · 逐筆 Footprint"]:::research
        R2["四維因子與因果 HMM<br/>AST 公式沙盒 · 4-State 濾波"]:::research
        R3["頂刊數學與快速回測<br/>GP-2013 · Man AHL · Stage A/B"]:::research
        R4["EDFS OS 級評估器沙盒<br/>permanent_ctx · AppContainer/POSIX<br/>零 Pickle JSON · 跨頻率 DSR/HAC"]:::guard
    end

    subgraph L3["3. 三域確定性決策與實盤執行核心"]
        direction LR
        CTA["美股 Pure-Math CTA<br/>5 主力策略 + 自訂 .py 6 關 AST<br/>LiveBroker fsync WAL · _mutation_seq"]:::exec
        FSM["加密 Alpha-X FSM（7 家永續）<br/>VPIN/Hawkes · 確定性 CID<br/>ISOLATED · 全域硬頂 <=30x"]:::crypto
        PRED["預測市場 Route A<br/>組合邏輯套利 · 隱含機率對齊<br/>5 層 CLOB 實盤門禁"]:::pred
    end

    subgraph L4["4. 零信任安全、六層風控與維運監督層"]
        direction LR
        VAULT["PrismVault 與管理員鎖<br/>DPAPI/AES-256-GCM · TOTP<br/>/evidence 401 鑑權保護"]:::guard
        SANDBOX["M2 外掛沙盒與六層風控<br/>協作式稽核鉤子 + plugin.json<br/>獨立 3x2 六層風控中心"]:::guard
        OPS["M1 守護行程 · M3 Soak/上線門禁<br/>全域 KILL_SWITCH (<=1s)<br/>撤開倉單 · 嚴守 reduceOnly/SELL"]:::guard
    end

    subgraph L5["5. 互動終端與唯讀 AI 協作介面"]
        direction LR
        WEB["Web 看板 :8770 與 42 條 CLI<br/>8 語種零重新整理 · M3 / Aurora<br/>液態毛玻璃 K 線與日期選擇器"]:::ctrl
        TERM["獨立下單終端<br/>Schwab 23H · L2/L1 盤口<br/>四重硬門禁 -> LiveBroker 帳本"]:::ctrl
        MCP["原生 STDIO MCP + EDFS 調度台<br/>13 大本地 AI 用戶端<br/>嚴禁觸碰實盤下單權限"]:::ctrl
    end

    W --> R1
    W --> R2
    W --> R3
    R1 & R2 & R3 --> R4
    R4 -->|"80/20 審驗通過配方"| CTA
    R4 -->|"80/20 審驗通過配方"| FSM
    L4 -.->|"Fail-Closed 硬門禁守護"| L3
    WEB & TERM <--> L3
    MCP -.->|"唯讀審稿 / 巡檢 / 科研"| L2

    classDef ctrl fill:#1e3a5f,stroke:#60a5fa,stroke-width:1.5px,color:#f8fafc
    classDef data fill:#134e4a,stroke:#2dd4bf,stroke-width:1.5px,color:#f8fafc
    classDef research fill:#1e3a4c,stroke:#38bdf8,stroke-width:1.5px,color:#f8fafc
    classDef exec fill:#3b2f63,stroke:#a78bfa,stroke-width:1.5px,color:#f8fafc
    classDef crypto fill:#432818,stroke:#fb923c,stroke-width:1.5px,color:#f8fafc
    classDef pred fill:#1f3b2c,stroke:#4ade80,stroke-width:1.5px,color:#f8fafc
    classDef guard fill:#5c1d24,stroke:#f87171,stroke-width:1.5px,color:#f8fafc
    classDef store fill:#1f2937,stroke:#94a3b8,stroke-width:1.5px,color:#f8fafc
```

**四條不可越界的職責分工：**
- **數學管方向與部位**：`Pure-Math CTA` 以確定性協方差收縮與目標波動率模型求解曝險，零隨機幻覺，隨時可逐行重現。
- **狀態機管止損與生死**：`ConvexityExecutionFSM` 毫秒級守護硬止損、強平安全距、保本鎖利與贏家安全加碼，絕不把風控交給自然語言。
- **AI 管唯讀科研與維運**：LLM 與 MCP 用戶端專職審閱樣本外衰退、提煉公告與撰寫驗證程式碼，**物理隔絕實盤下單權限**。
- **人握最終急停鑰匙**：`PrismVault` + 全域 `KILL_SWITCH` + 四重實盤確認門禁，任何時刻一行指令即可封存金鑰並全線熔斷。

---

## 核心能力

### 1. Lumen OS：告別「裸 K 線」的五大研究實驗室
- **Overview · 橫截面與動量賽馬**：嚴格依 **80% 樣本內 / 20% 硬鎖樣本外（OOS）** 切分，對 6 大核心因子（`CSMOM`、`TSMOM`、`OFI-Mom`、`OI-FR`、`Resid-Mom`、`Micro-Pulse`）同屏輸出 5 檔分組淨值與滾動 RankIC。
- **Features · 真實逐筆 Footprint & 防洩漏篩選**：聚合真實主動買賣額與價格停留時長，量化前半/後半 `VAL / POC / VAH` 價值區偏移與掃單吸收區；強制 `TimeSeriesSplit + Embargo + 折內標準化` 計算樣本外置換重要度與 PDP。
- **Factor Lab · AST 安全公式實驗室**：無 `eval` 風險的 AST 沙盒公式求值，一鍵產出 **0–100 綜合羅盤**、8 項核心統計指標（含自相關修正 `Neff t-stat`）、多因子共線性去重矩陣（標記 `|r| ≥ 0.70` 冗餘對）與持久化 `Saved Runs`。
- **Regime · 4-State 嚴格因果 HMM**：僅在樣本內擬合參數、全段執行純前向濾波 $P(S_t \mid X_{1:t})$，輸出上升 / 下跌 / 震盪 / 高波四態色帶、馬可夫轉移矩陣與分體制損益拆帳。
- **Strategy · 三級風控橋與 7×24 自動科研調度**：逐層拆解「Tier 1 裸訊號 → Tier 2 Ledoit-Wolf + QP + HMM 風險橋 → Tier 3 扣除真實手續費/滑點/方向性資金費率」，支援多折 Walk-Forward 與一鍵推入獨立 **模擬盤前向影跑（Shadow Paper Track）** 監測實盤落差。

### 2. 多市場雙核引擎與獨立下單終端
- **Web 多分頁渠道隔離（`http://127.0.0.1:8770/`）**：Web 看板與 CLI 原生支援 **8 語種即時切換**（简体中文 / 繁體中文 / English / 日本語 / 한국어 / Deutsch / Français / Español）；內建清透珠光白 & 深邃極光雙主題與雙層動態流光背景、真毛玻璃通知中心、光學旗艦「關於系統」面板；可同時開啟 `?venue=schwab` 盯美股與 `?venue=binance` 跑加密，狀態徹底隔離。
- **美股傳統金融（TradFi · 平台優先與 LiveBroker 安全加固）**：平台優先對接 4 大美股券商官方行情（Schwab / IBKR / Alpaca / Tradier，Yahoo 僅兜底），具備 **5×23 全時段微結構風控護欄**與 v0.35.0 `LiveBroker` 安全加固（fsync 預寫意圖、並發代次保護、確認成交結算、保護性 `SELL` 豁免、獨立 `<= 1s` 急停監視器，TradFi `<= 10×`/盤外 `<= 3×`）；內建 **5 套核心策略**（`pure_math_cta`、`broad_quant_50`、`intraday_pulse`、`alpha_stock_swing` 等）+ 自訂 `.py` 6 關 AST 沙盒外掛（9 個學術基線折疊）。
- **7×24 加密衍生品（Crypto Omni · v0.35.0 實盤安全加固）**：平台優先對接主流交易所官方數據（Binance / Bybit V5 / OKX V5，**Binance HTTP 451 自動降級 OKX**，`binance.vision` 僅兜底）；融入 **Gârleanu & Pedersen (2013)** 精確閉式動態再平衡 + **Man AHL (2015)** 鐘形響應；升級 TradingView Lightweight Charts K 線；v0.35.0 涵蓋 7 大加密永續渠道實盤安全加固（真實 `KILL_SWITCH` 撤銷開倉掛單並保留 `reduceOnly` 止損、確定性 `client_order_id` 預寫與超時對帳、全域硬性 `<= 30×` 槓桿封頂且 `40×`/`125×` 即使在沙盒亦永久封禁），搭配 `PrismChronos` 64B 定長 HLC WAL 確定性核心。
- **獨立下單終端（Trading Terminal）**：互動式多週期 K 線（SMA/EMA/BOLL/VWAP/MACD/RSI）、全市場即時搜尋、加密直連公開 WS 盤口（L2 depth10 + aggTrade）、美股明示 `feed_source` 的 L1 代理報價；實盤下單由 `KILL_SWITCH` + `PrismVault` + 單筆限額 + 手輸標的二次確認四重門禁把守。
- **預測市場（Route A）**：基於 659 場 Polymarket 實盤盤口證偽重構，聚焦 Deribit 選擇權曲面定價、慢速事件盤 0 費率官方 LP 做市與全腿核驗組合套利。

### 3. 零信任安全、子進程外掛沙盒與 AI Agent 共駕
- **PrismVault 零信任本地金庫與選用本地管理員登入鎖**：scrypt + AES-256-GCM 加密憑證、TOTP 雙因素與防竄改 HMAC 稽核鏈，支援定時自動封存或本機永久解封，一行指令清零記憶體金鑰；啟用本地管理員認證時 `/evidence` 同步受保護。
- **獨立子進程外掛沙盒（M2 · `plugin_sandbox.py`）**：子進程隔離 + 協作式 CPython `sys.addaudithook` 能力門禁攔截越權檔案/網路/子進程呼叫，受 `plugin.json` 最小聲明清單約束（明確非 OS 級沙盒，詳見 [`docs/SANDBOX.md`](docs/SANDBOX.md)）。
- **EDFS OS 級評估器沙盒（`quant_system/research_os/edfs/sandbox.py`）**：Windows AppContainer / Job Object 與跨平台 POSIX 隔離進程組執行（零 `pickle`、嚴格 JSON IPC），用於隔離 EDFS 自主研究評估器。
- **原生 MCP Server + 13 大本地 AI 用戶端**：執行 `pquant agent init --client all` 一鍵匯出全部 **13 大用戶端**（`antigravity`, `claude-code`, `cursor`, `codex`, `opencode`, `openclaw`, `hermes`, `pi`, `deepseek-harness`, `zcode`, `workbuddy`, `qoder`, `kimi-code`）設定與技能包（預設 Tier-0 唯讀）。

---

## 快速開始

> 📋 **三語純文字命令列速查手冊（直接開啟複製即用）**：  
> [繁體中文 (`COMMANDS_ZH_TW.txt`)](docs/commands/COMMANDS_ZH_TW.txt) · [简体中文 (`COMMANDS_ZH_CN.txt`)](docs/commands/COMMANDS_ZH_CN.txt) · [English (`COMMANDS_EN.txt`)](docs/commands/COMMANDS_EN.txt)

### ⚡ 5 秒零金鑰體驗

無需券商帳號或 API Key，複製專案後 2 秒即可驗證數學算子、防前視守衛與佇列撮合核心（也可直接開啟互動式 Notebook [`examples/PrismQuant_Math_and_PIT_Quickstart.ipynb`](examples/PrismQuant_Math_and_PIT_Quickstart.ipynb)）：

```bash
git clone https://github.com/Alan-su712/PrismQuant.git
cd PrismQuant
python examples/quickstart_demo.py
```

### 🚀 5 分鐘本地完整啟動（Python ≥ 3.11）

```bash
# 從 PyPI 安裝（或自原始碼：git clone https://github.com/Alan-su712/PrismQuant.git && pip install -e .）
pip install prismquant-os

# 1. 初始化本地 DuckDB 富資料倉（零網路演示資料 或 線上同步真實 1h 行情 + Funding/OI）
pquant data init --demo --market all
# pquant data sync --market crypto --interval 1h --limit 2000
pquant data status

# 2. 一鍵拉起 Web 看板 (8770) + 美股/加密雙市場模擬盤（M1 多服務監督器託管）
pquant up --all-markets --port 8770

# 3. 瀏覽器多分頁獨立存取
#    美股工作區：http://127.0.0.1:8770/?venue=schwab
#    幣安工作區：http://127.0.0.1:8770/?venue=binance
```

### 常用維運、回測與門禁指令

```bash
pquant service status                          # 查看看板與雙市場模擬盤運行狀態
pquant service logs --name dashboard --tail 80 # 查看即時日誌
pquant service stop                            # 優雅停止全部託管服務
pquant backtest --mode cta --market crypto --interval 1h --limit 2000  # CLI 快速 CTA 回測
pquant reset-paper                             # 歸檔舊帳本，以 $10,000 乾淨重置模擬盤
pquant console --lang zh-TW                    # 8 語種互動式開發者操作台 (zh-CN/zh-TW/en/ja/ko/de/fr/es)
pquant soak status && pquant go-live check     # 查看 30 天浸泡證據與實盤上線門禁
pquant mcp                                     # 啟動原生 STDIO MCP Server
pquant health                                  # 100% 唯讀全系統體檢
```

<details>
<summary><strong>⚡ 展開查看：Windows 開機自啟 · Makefile · Docker · 金庫/沙盒/分網域代理</strong></summary>

#### Windows 開機自啟（PowerShell 範本）
```powershell
$action  = New-ScheduledTaskAction -Execute "powershell.exe" -Argument "-NoProfile -WindowStyle Hidden -File `"$PWD\scripts\autostart_up.ps1`""
$trigger = New-ScheduledTaskTrigger -AtLogOn
Register-ScheduledTask -TaskName "PrismQuant-AutoStart" -Action $action -Trigger $trigger -Description "PrismQuant dashboard + dual-market paper engines"
Start-ScheduledTask -TaskName "PrismQuant-AutoStart"
```

#### Linux / macOS (`Makefile`) & Docker Compose
```bash
make setup && make dashboard
make paper && make crypto
make bench && make test

docker compose up -d prismquant-dashboard
docker compose --profile paper up -d
```

#### 安全金庫、AI Agent、外掛沙盒與連通性診斷
```bash
pquant vault --action status         # 查看 PrismVault 封存狀態與 HMAC 稽核鏈
pquant vault --action seal           # 立即封存金庫、清零記憶體金鑰並降級模擬盤
pquant kill && pquant resume         # 啟用 / 解除全域 KILL_SWITCH
pquant agent init --client all       # 一鍵匯出 13 大 LLM大模型 Agent 用戶端 MCP 設定與 SKILL.md
pquant plugin audit                  # 稽核外掛權限聲明
pquant plugin sandbox --path plugins/example_volatility_guard --method health
pquant channel-doctor                # 逐渠道直連/代理連通性自檢（支援 --json）
pquant release-audit                 # 發布前敏感資料/權重/金鑰掃描
```

#### 分網域代理路由（選用）
```powershell
$env:PRISMQUANT_PROXY_RULES = "api.schwabapi.com=direct;*.binance.com=proxy;*.yahoo.com=proxy"
# 或寫入 .runtime/proxy_rules.json: {"rules": ["api.schwabapi.com=direct", "*.binance.com=proxy"]}
```

</details>

---

## 造船指南：如何打造您的專屬策略

PrismQuant 開源的是經得起實盤考驗的 **「造船廠」**，而不是掛在首頁、人人同質化擁擠收割的「萬能參數」。無論您是想借力本地 AI 快速驗證靈感，還是本身就是資深量化工程師，都可以沿著以下**雙軌路徑**將自己的私有 Alpha 接入系統——**私有外掛放入 `.prismquant/plugins/` 天然受 `.gitignore` 隔離，既能隨主倉庫平滑升級，又能 100% 守住您的私有策略指紋**。

### 軌道 A · 獨立交易者 & 快速原型（本地 AI Coding Agent 共駕 5 步閉環）

與其他「讓 LLM 直接發買賣單」的偽 AI 量化專案截然不同，PrismQuant 的正確用法是：**讓您的本地 AI Coding Agent 替您撰寫確定性純數學外掛，再用造船廠的防前視盲測、子進程沙盒與模擬浸泡門禁鐵面無私地拷打驗真。**

1. **一鍵接入您的本地 AI Agent（共駕就位，物理隔絕實盤下單權）**：
   ```bash
   # 為全部 13 大本地 AI 用戶端（Claude Code / Cursor / Codex / Antigravity / OpenCode / OpenClaw / Hermes / Pi / DeepSeek Harness / ZCode / WorkBuddy / 阿里 Qoder / Kimi Code）產生原生 MCP 設定與 SKILL.md
   pquant agent init --client all
   ```
   接入後，您的 AI Agent 自動擁有唯讀查詢資料倉、執行回測與體檢的能力，且**架構上物理隔絕實盤下單鍵**。
2. **產生零侵入策略 / 風控外掛腳手架**（無須修改核心原始碼）：
   ```bash
   # 公開分享放入 plugins/；機密私有策略放入 .prismquant/plugins/（預設被 Git 忽略，永不誤傳）
   pquant plugin scaffold my_cta_alpha --kind strategy_operator
   ```
3. **直接貼給您的本地 AI Agent 展開共駕開發**（可直接複製使用的黃金 Prompt 範本）：
   > *「請閱讀 `docs/PLUGIN_SDK.md`、`quant_system/research_os/cta_engine.py` 與示範外掛 `plugins/example_volatility_guard/`。在 `.prismquant/plugins/my_cta_alpha/` 為我實作一個嚴格因果、零未來函式的多週期動量與資金費率 CTA 算子，補齊 pytest 單元測試，並用 `pquant backtest` 與 `pquant plugin sandbox` 跑完樣本外驗證，輸出夏普比率、最大回撤、換手磨損與過度擬合風險診斷。」*
   - 您也可以先在網頁 **Lumen OS 1.5 → Factor Lab** 裡用無 `eval` 風險的 AST 公式 1 秒跑出 **0–100 因子體檢羅盤**與共線性去重矩陣，篩出有效因子後再交給 AI 封裝成外掛。
4. **通過三道造船廠「硬質檢台」**（把 99% 過度擬合偽 Alpha 提前淘汰）：
   ```bash
   pquant backtest --mode cta --market crypto --interval 1h --limit 2000   # 樣本外硬鎖 + 扣費滑點驗算
   pquant plugin audit                                                    # 稽核最小權限聲明
   pquant plugin sandbox --path plugins/my_cta_alpha --method health      # 獨立子進程沙盒驗身
   ```
5. **影子模擬 → 30–90 天模擬盤浸泡 → 上線門禁**：
   在 Lumen OS Strategy 一鍵推入 **Forward Shadow Paper Track** 監測實盤滑點落差（Reality Gap），連續掛機浸泡 30–90 天後執行 `pquant soak status && pquant go-live check`，全項綠燈後再考慮小額實盤。

### 軌道 B · 專業量化研究員 & 系統工程師（程式碼級核心擴充路徑）

面向習慣親手打造數學引擎、自訂微結構模擬與獨立分發策略套件的資深開發者（完整介面規格見 [`docs/PLUGIN_SDK.md`](docs/PLUGIN_SDK.md)）：

1. **實作 `PrismPlugin` 協定（6 大微核心擴充點，支援熱插拔與 `pip` 獨立分發）**
   - 六大 `PluginKind`：`strategy_operator`（自訂因子／權重引擎）、`risk_hook`（僅允許單向收緊的風控閥，物理禁止放大風險或繞過 `KILL_SWITCH`）、`agent_channel`（動態註冊新唯讀 MCP 工具）、`data_feed`（行情／另類資料源）、`venue_adapter`（新券商／交易所適配）、`compute_backend`（CPU／GPU 算力後端）。
   ```python
   # plugins/my_cta_alpha/plugin.py (或私有目錄 .prismquant/plugins/my_cta_alpha/plugin.py)
   from quant_system.harness.protocols import (
       PluginKind, PluginManifest, PrismPlugin, RiskHookDecision,
   )

   class MyCtaOperator(PrismPlugin):
       manifest = PluginManifest(
           plugin_id="custom.strategy.my_cta_alpha",
           name="My Causal CTA Operator",
           version="0.1.0",
           kind=PluginKind.STRATEGY_OPERATOR,
       )

       def compute_signal(self, context: dict) -> dict:
           # 嚴格因果：僅使用 context 中當前已收盤歷史序列，嚴禁偷看未來 bar
           return {"ok": True, "plugin_id": self.manifest.plugin_id, "signals": {...}}

       def evaluate_risk(self, intent: dict) -> RiskHookDecision:
           # RISK_HOOK 強制 size_scale ∈ [0.0, 1.0]，只可收緊／拒單
           return RiskHookDecision(action="TIGHTEN", reason="VOL_SPIKE", size_scale=0.6)

   def register_plugins(registry) -> None:
       registry.register(MyCtaOperator())
   ```
   - 如需作為獨立私有倉庫分發，在自有套件的 `pyproject.toml` 宣告 `[project.entry-points."prismquant.plugins"]`，執行 `pip install` 後主核心即可自動掛載。
2. **直連核心策略註冊表、風控疊加層與兩階段佇列模擬**
   - **美股策略擴充**：在 [`quant_system/strategy/registry.py`](quant_system/strategy/registry.py) 按 `StrategySpec` 契約註冊嚴格因果純函式 `target_fn(bars, held) -> dict[str, float]`；或參照 [`quant_system/strategy/lab_risk_overlay.py`](quant_system/strategy/lab_risk_overlay.py)（RMT Fisher-Rao / 十維流形 / OPRA GEX & SEC 8-K / Chronos 雪崩反擋車）接入唯讀風控閥門；
   - **加密微結構 & 中高頻研究**：直接對接 [`cta_engine.py`](quant_system/research_os/cta_engine.py) × [`ConvexityExecutionFSM`](quant_system/prism_core/alpha_x/execution_fsm.py)，並搭配 [`queue_sim.py`](quant_system/prism_core/alpha_x/queue_sim.py)（嚴格 Price-Time Priority 佇列撮合）與 [`two_stage_sim.py`](quant_system/research_os/two_stage_sim.py) 進行延遲注入與 Maker 排隊成交模擬。
3. **強制工程與統計回歸門禁（本地 & CI 一條龍）**
   ```bash
   python scripts/check_module_contracts.py                               # 216 個受控 Python 模組 AST 分層依賴（25 子包、725 邊、0 違規）
   ruff check --select F,E9 quant_system prismquant tests examples        # 零致命語法／未定義缺陷
   pytest -q -m "not slow" tests/quant_system/                            # 942 項自動化測試（142 個測試檔）全倉回歸守護
   pquant plugin audit && pquant release-audit                            # 權限最小化 + 防私有資料外洩
   ```

---

## 設計哲學與開源紅線

### 1. 為什麼個人量化只適合「純數學 CTA + 唯讀 LLM」，而不是偽 AI 喊單？

GitHub 上充斥著替大語言模型套上華麗前端、捏造數個「分析師 Agent」互相寫文章投票 `BUY/SELL` 的量化專案。只要用真金白銀跑過實盤，便會明白這類做法在工程與統計上皆無法成立：

- **LLM 是文字條件機率模型，不是金融時間序列定價器**：微調隨機種子或兩句 Prompt，同一段行情上午看多、下午看空，連可重現回測都做不到。
- **多 Agent 辯論只是將相關性 `0.95` 的同源雜訊放大四倍**：耗費高額 Token 與十多秒延遲，不會憑空產生樣本外 Alpha。
- **自然語言撐不住插針風控**：15 秒重挫 8% 時，確定性狀態機與伺服器端硬止損必須在毫秒內平倉，等不到「AI 風控官」串流輸出完風險提示。
- **忽略微結構與真實摩擦成本**：多數玩具腳本以免費日線裸 K 假設零滑點瞬時成交，掩蓋點差、衝擊滑點與資金費率的致命磨損。

對獨立交易者而言，既拼不過高頻機構的微秒 FPGA，也買不起百萬美元級另類資料，唯一經得起時間考驗的路徑就是：**確定性純數學 CTA 決定部位 + 凸性微結構狀態機守護生死 + 唯讀 LLM 加速科研與維運**。

### 2. 公開留存的「證偽墓碑」：當眾槍斃 35 個策略

多數開源量化倉庫只挑一條漂亮的 45 度曲線放首頁。PrismQuant 選擇把失敗檔案完整公開在倉庫中：

- [`quant_system/data/pit_guard.py`](quant_system/data/pit_guard.py) 在 DuckDB 讀取層物理鎖死樣本外紅線（`<= 2024-12-31`），任何企圖偷看 `2025+` 封存資料的腳本皆直接報錯熔斷。
- [`docs/research/STRATEGY_LIBRARY.md`](docs/research/STRATEGY_LIBRARY.md) 與機讀帳本 [`falsification_ledger.json`](docs/research/falsification_ledger.json) 保存了 7,974 行預註冊實驗（橫跨動量、SEC PIT 基本面、9 輪嚴格 Purged ML、176 萬筆 Form 4 內部人交易與 6 輪選擇權策略）；過完 6 道統計門檻與縮水夏普（DSR）懲罰後，**35 個假設全數證偽（0/35 通過）**。
- 在 Polymarket 實錄 24 MB 真實 L2 盤口並逐筆核對 659 場快盤結算後，我們證偽了網傳的「幣安現貨套利 5 分鐘預測盤」——底層以 Chainlink 60s TWAP 結算（單點誤判率 `8.74%`，計入動態費率與逆向選擇為負期望），隨即將系統全面重構為慢盤做市與選擇權曲面定價。

### 3. 開源邊界：只開源造船廠（骨架），絕不公開私有指紋

個人量化是一場以年為單位的馬拉松。PrismQuant 劃下一條永不動搖的紅線：

- **我們開源的**：完整的本地優先系統架構、Lumen OS 研究台、DuckDB 富資料倉框架、純數學 CTA × Alpha-X 通用數學骨架、獨立下單終端、PrismVault、子進程沙盒、MCP Server 與防前視驗證工程。
- **我們絕不公開的**：**私人實盤的模型指紋（Model Fingerprints）、歷史訓練紀錄與權重檢查點（Training Records & Checkpoints），以及線上實盤策略參數指紋（Live Strategy Fingerprints）。**

掛在公開倉庫裡人人皆可直接印鈔的「萬能參數」在金融博弈中不可能存在——一旦公開，擁擠交易與對手盤逆向收割會在數日內將其打回負期望。我們開源的是經得起實戰考驗的造船廠，屬於您自己的 Alpha 必須在嚴謹研究與長期前向驗證中逐步打磨。

**個人量化是一條漫長且孤獨的道路，從來沒有「部署當晚自動印鈔」的捷徑。** 純數學 CTA 的真正「訓練」，絕不是把資料丟進 GPU 跑 3 小時看 `loss` 下降就大功告成——一套能穿越牛熊的個人 CTA 策略，通常需要 **6–18 個月（甚至 1–2 年以上）** 的跨市場體制打磨與前向驗證：

| 階段 | 真實耗時 | 為什麼急不得（核心修煉內容） |
| :--- | :--- | :--- |
| **Phase 1 · 工程底座與防前視資料倉** | **2–4 週** *（PrismQuant 已幫您壓縮至 1 天）* | 搭通無未來函數 PIT 資料層、真實手續費/滑點/資金費率帳本、金庫與熔斷機制 |
| **Phase 2 · 因子證偽與樣本外盲測** | **1–3 個月** | 在硬鎖 80/20 與多折 Walk-Forward 下反覆證偽——90% 以上漂亮的回測曲線都會在這一關被槍斃 |
| **Phase 3 · 模擬盤前向浸泡（Paper Soak）** | **3–6 個月** | 7×24 掛機穿越趨勢、鋸齒橫盤與極端暴跌等多種體制，核驗實盤滑點落差（Reality Gap）與真實最大回撤 |
| **Phase 4 · 極小資金實盤後訓練與跨週期校準** | **6–12 個月+** | 用極小真實資金（如 `$100–$1,000`）經受真實成交排隊、資金費率漂移與情緒考驗，克制迭代直到穿越完整市場週期後再逐步放大 |

PrismQuant 能幫您省掉數月重複造輪子與踩工程深坑的彎路，但**驗證樣本外真 Alpha 所需的時間沉澱與風控紀律，沒有任何程式碼能替您跳過**。

### 4. 為什麼不支援中國 A 股與港股？

**PrismQuant 不支援 A 股，不支援港股，沒有適配計畫，也明確不建議用戶自行接入 A 股交易管道。** 這不是個人偏好，而是獨立量化會正面撞上的七道制度與微結構硬牆：

| 硬牆 | 對個人量化的實質破壞 |
| :--- | :--- |
| **`T+1` 鎖死止損權** | 買入後邏輯崩壞在物理上無法當日平倉，只能硬吃隔夜跳空，風控模型形同虛設 |
| **漲跌停板流動性黑洞** | 連續一字跌停時止損單成交機率為 `0%`，所有基於連續價格假設的 VaR 與回撤控制瞬間失效 |
| **缺乏對稱放空機制** | 個人難以取得穩定低成本融券，且放空機制易受政策窗口暫停，市場中性策略退化為純多頭賭大盤 |
| **動量因子極難採集且時效性極低** | A 股受游資打板、政策突發與劇烈類股輪動主導，純淨趨勢動量訊號極難採集提純，且因子半衰期極短、極易反轉失效 |
| **非大資金（< 200 萬人民幣）純屬送錢** | 在缺乏 200 萬人民幣以上大資金規模、低成本分散與對沖工具的前提下，疊加高門檻封閉櫃檯與頭部量化私募機房收割，個人中小資金進 A 股玩量化幾乎等同於直接送錢 |
| **封閉櫃檯與託管機房落差** | 依賴高門檻 Windows 封閉終端（QMT/Ptrade）與嚴苛撤單限制，家用 PC 難以與交易所託管 FPGA 逐筆佇列抗衡 |
| **港股剛性稅費與流動性斷層** | 雙邊印花稅與整手門檻疊加中小盤流動性荒漠，扣費後絕大多數波段與中高頻策略期望直接轉負 |

因此 PrismQuant 將全部工程資源投入對個人開發者開放標準 API、支援 `T+0` 雙向自由止損的全球市場：**美股、7×24 加密衍生品，以及鏈上預測市場**。

---

## 誠實成熟度揭露

- **可用於研究與模擬盤**：PIT 防前視載入器 + 進程級氣隙守衛、H1–H35 證偽帳本（`0/35` 通過）、**Lumen OS 1.5** 研究工作台（**EDFS** + 雙循環自主 LLM 研究、Gârleanu & Pedersen 2013 + Man AHL 2015 頂刊量化核心）+ DuckDB L2/L3 富資料倉（平台優先接入美股 4 券商與加密主流交易所，Binance HTTP 451 自動降級 OKX）、美股/加密雙市場 **Pure-Math CTA × Alpha-X v3** 模擬盤 + **5 套核心策略** + 自訂 `.py` 6 關 AST 沙盒外掛（9 個學術基線折疊）、**9 個零建置 JS 模組（1,728,820 B）**、**8 語種（1,124 個 DOM i18n 鍵）** Web 與 **42 個 CLI 子指令**、PrismVault 零信任金庫、M2 協作式稽核鉤子外掛子進程沙盒（`plugin_sandbox.py`）與 EDFS OS 級評估器沙盒（`edfs/sandbox.py`：Windows AppContainer/Job Object & POSIX、零 `pickle`、嚴格 JSON IPC）、原生 MCP Server + **13 端本地 AI 用戶端**、M1 監督器 / M3 浸泡門禁、**216 個受控 Python 模組（25 子包、725 邊、0 違規）**，以及 **942 項自動化測試（142 個測試檔）**。
- **實盤路由（實驗階段，預設關閉）**：所有實盤委託路徑預設鎖定為模擬盤，並受 v0.35.0 實盤安全加固保護（7 大加密永續渠道真實 `KILL_SWITCH` 撤開倉掛單並保留 `reduceOnly` 止損、確定性 `client_order_id` 預寫與超時對帳、全域硬性 `<= 30x` 槓桿封頂永久封禁 `40x`/`125x`、TradFi `<= 10x`/盤外 `<= 3x`、美股 `LiveBroker` fsync 預寫意圖、並發代次保護、確認成交結算、保護性 `SELL` 豁免與獨立 `<= 1s` 急停監視器）。投入真金白銀前請至少連續運行 **30–90 天**模擬盤前向浸泡（`pquant soak status`），核驗真實滑點與回撤，並通過 `pquant go-live check` 全項門禁。
- **v0.35.0 已知邊界與渠道實盤驗證分級（誠實揭露）**：(1) **Tier 1（作者真帳號實測驗證）**：**Charles Schwab（嘉信理財）**、**Binance（幣安）**、**Bybit** 已由作者真實帳號實機跑通驗證；**Tier 2（實驗級 · 僅過模擬盤與 Mock 對抗單測）**：**OKX**、**IBKR（盈透）** 與 **Polymarket CLOB 實盤路由** 已按官方協定實作並通過單元測試，但**尚未經作者真人實盤資金驗貨**，請務必先以模擬盤或極小額驗證並透過 GitHub Issues 回報任何欄位/精度差異；**Tier 3（程式碼預設硬鎖模擬/唯讀）**：Bitget 因無法遠端校驗提領權限維持硬禁實盤解鎖；Gate.io / KuCoin 未實作交易所端止損預設禁實盤新開倉；Hyperliquid 為唯讀；Alpaca / Tradier 預設僅指向 Paper/Sandbox 用戶端級接入。(2) Binance 私有使用者資料流（唯讀對帳，絕不發單）與定期交易所-本地部位對帳已實作且預設關閉。(3) `deploy/cloud-executor/` 僅提供部署腳手架與簽章控制面範本，未隨包發布雲端執行常駐程式。(4) 無本地 DuckDB 真實資料時 Lumen OS 降級為合成演示資料，該模式下嚴禁晉級冠軍配方或發出實盤提案。(5) 工作區 `.prismquant/plugins/` 下使用者外掛預設不自動執行，須顯式設定 `PRISMQUANT_TRUST_USER_PLUGINS=1`；`runtime/user_strategies/` 下自訂 `.py` 策略須通過強制 6 關 AST 安全與防未來函式安檢且預設 `paper_only`；啟用本地管理員認證時 `/evidence` 同步受保護。

---

## 文件索引

- **核心閱讀指南 (v0.35.0)**：[資產盤點 (`ASSET_INVENTORY_ZH.md`)](docs/ASSET_INVENTORY_ZH.md) · [快速開始 (`QUICK_START_ZH.md`)](docs/QUICK_START_ZH.md) · [數據說明 (`DATA_SPECIFICATION_ZH.md`)](docs/DATA_SPECIFICATION_ZH.md) · [Agent 接入 (`AGENT_INTEGRATION_ZH.md`)](docs/AGENT_INTEGRATION_ZH.md) · [免責聲明 (`DISCLAIMER_ZH.md`)](docs/DISCLAIMER_ZH.md) · [數據源接入 (`DATA_SOURCES_ZH.md`)](docs/DATA_SOURCES_ZH.md)

- [系統架構白皮書 (`ARCHITECTURE.md`)](ARCHITECTURE.md) · [工業級量化藍圖 (`docs/INDUSTRIAL_QUANT_BLUEPRINT.md`)](docs/INDUSTRIAL_QUANT_BLUEPRINT.md)
- [安全與 PrismVault (`SECURITY.md`)](SECURITY.md) · [外掛開發手冊 (`docs/PLUGIN_SDK.md`)](docs/PLUGIN_SDK.md) · [外掛沙盒 (`docs/SANDBOX.md`)](docs/SANDBOX.md) · [外掛權限模型 (`docs/PLUGIN_SECURITY.md`)](docs/PLUGIN_SECURITY.md) · [模組契約 (`docs/MODULE_CONTRACTS.md`)](docs/MODULE_CONTRACTS.md)
- [聲明與證據 (`docs/CLAIMS.md`)](docs/CLAIMS.md) · [執行保真模型 (`docs/EXECUTION_REALISM.md`)](docs/EXECUTION_REALISM.md) · [發布簽章 (`docs/RELEASE_SIGNING.md`)](docs/RELEASE_SIGNING.md) · [實盤上線手冊 (`docs/GO_LIVE_RUNBOOK.md`)](docs/GO_LIVE_RUNBOOK.md)
- [新手從零教學 (`docs/BEGINNER_TUTORIAL.md`)](docs/BEGINNER_TUTORIAL.md) · [實盤交易手冊 (`docs/LIVE_TRADING_MANUAL.md`)](docs/LIVE_TRADING_MANUAL.md) · [命令列速查 (`docs/commands/COMMANDS_ZH_TW.txt`)](docs/commands/COMMANDS_ZH_TW.txt) · [使用手冊 (`docs/USER_MANUAL.md`)](docs/USER_MANUAL.md)
- [H1–H35 證偽檔案 (`docs/research/STRATEGY_LIBRARY.md`)](docs/research/STRATEGY_LIBRARY.md) · [機讀帳本 (`falsification_ledger.json`)](docs/research/falsification_ledger.json)
- [參與貢獻 (`CONTRIBUTING.md`)](CONTRIBUTING.md) · [Apache-2.0 授權條款 (`LICENSE`)](LICENSE)

---

> **免責聲明**：本專案僅供定量金融研究、系統工程教育與紙盤模擬測試之用，不構成任何投資建議或收益承諾。金融市場存在顯著本金虧損風險，任何實盤部署均由使用者獨立評估並自行承擔全部責任。
