<div align="center">

<p>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/banner_dark.svg" />
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/banner_light.svg" />
    <img src="docs/assets/banner_light.svg" width="100%" alt="PrismQuant · Lumen OS 2.0" />
  </picture>
</p>

# PrismQuant · Lumen OS 2.0

### ローカルファーストのオープンソース・クオンツ研究＆執行 OS

**A [PRISM Studio](https://github.com/prismquant-studio) project · Lumen OS 2.0 (`v0.40.0`) 搭載 · 独立系クオンツトレーダーのための機関投資家グレード研究・執行基盤**

[English](README.md) · [简体中文](README_ZH_CN.md) · [繁體中文](README_ZH_TW.md) · **日本語** · [한국어](README_KO.md) · [Deutsch](README_DE.md) · [Français](README_FR.md) · [Español](README_ES.md)

[![License: Apache-2.0](https://img.shields.io/badge/License-Apache--2.0-2563EB.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg?logo=python&logoColor=white)](pyproject.toml)
[![Windows 11 Desktop: v0.40.0 Preview](https://img.shields.io/badge/Windows%2011%20Desktop-v0.40.0%20Preview%20(.exe)-0078D4.svg?logo=windows11&logoColor=white)](https://github.com/Alan-su712/PrismQuant/releases/tag/v0.40.0)
[![Lumen OS 2.0: Pure-Math CTA × Alpha-X v3](https://img.shields.io/badge/Lumen%20OS%202.0-Pure--Math%20CTA%20%C3%97%20Alpha--X%20v3-0A9EDC.svg)](ARCHITECTURE.md)
[![i18n: 8 Languages Web & CLI](https://img.shields.io/badge/i18n-8%20Languages%20(Web%20%26%20CLI)-6366F1.svg)](docs/BEGINNER_TUTORIAL_EN.md)
[![LLM Agents: MCP + 13 Clients](https://img.shields.io/badge/LLM%20Agents-MCP%20%C2%B7%2013%20Clients-7C3AED.svg)](ARCHITECTURE.md)
[![Local-First: PrismVault](https://img.shields.io/badge/Local--First-PrismVault-10B981.svg)](SECURITY.md)
[![Markets: US Equities · Crypto · Prediction](https://img.shields.io/badge/Markets-US%20Equities%20%C2%B7%20Crypto%20%C2%B7%20Prediction-F59E0B.svg)](ARCHITECTURE.md)

[PrismQuant とは](#prismquant-とは) · [システムアーキテクチャ](#システムアーキテクチャ) · [コア機能](#コア機能) · [クイックスタート](#クイックスタート) · [造船ガイド](#造船ガイド独自アルファを構築する二つのトラック) · [設計思想とレッドライン](#設計思想とオープンソースのレッドライン) · [成熟度の開示](#成熟度の誠実な開示) · [ドキュメント](#ドキュメント一覧)


<p>
  <a href="docs/CLAIMS.md">
    <img src="docs/assets/evidence_falsification_card.svg" width="100%" alt="PrismQuant 0/35 反証台帳および証拠サマリー" />
  </a>
</p>
</div>

> [!IMPORTANT]
> **v0.40.0 · Lumen OS 2.0（PyPI `prismquant-os`）ハイライト**：**Windows 11 ネイティブデスクトップ・パブリックプレビュー**（`.NET 10 + Avalonia 11 + Skia 120fps`、ランタイム不要の Inno Setup 標準インストーラー [`PrismQuant-Setup-v0.40.0-Preview-win-x64.exe`](https://github.com/Alan-su712/PrismQuant/releases/tag/v0.40.0) ＆ポータブル ZIP）、**6 種の機関ミドルオフィス API（`routes_institutional.py`）** とシャドウ盤・人間承認ワークフロー、**12 ブローカー／取引所対応（Moomoo 追加）**、**予測市場 Phase 9 防衛ライン**、**EDFS＋2025+ エアギャップガード＋OS レベル評価サンドボックス**、および **230 統制 Python モジュール（25 サブパッケージ・771 エッジ・0 違反）、9 ゼロビルド Web JS モジュール（`1,502,011 B` LF）、42 CLI サブコマンド、13 ローカル MCP クライアント、1,282 自動テスト（188 ファイル）**（詳細は [CHANGELOG.md](CHANGELOG.md) および [desktop-win/README.md](desktop-win/README.md)）。

| Windows 11 Desktop Preview · Overview & 12-Sector Heatmap | Windows 11 Desktop Preview · Skia K-Line & Order Ticket |
| :---: | :---: |
| <img src="docs/assets/preview_v040_desktop_overview.png" alt="PrismQuant v0.40.0 Preview Windows 11 Desktop Overview" width="100%" /> | <img src="docs/assets/preview_v040_desktop_trade.png" alt="PrismQuant v0.40.0 Preview Windows 11 Trading Terminal" width="100%" /> |
| **Lumen Mission Wall · Tri-Market Resonance** | **Research OS · DuckDB Cross-Section & Rolling IC** |
| <img src="docs/assets/preview_v040_desktop_mission.png" alt="PrismQuant v0.40.0 Preview Windows 11 Mission Wall" width="100%" /> | <img src="docs/assets/preview_v040_desktop_research.png" alt="PrismQuant v0.40.0 Preview Windows 11 Research OS" width="100%" /> |

---

## PrismQuant とは？

**PrismQuant** は、完全に手元のマシン上で自己ホスト運用できる **ローカルファースト（Local-First）のオープンソース・クオンツ研究＆執行オペレーティングシステム** です。

システマティック・トレーディングを支える 5 つの柱を単一のローカル・エンジニアリングスタックに統合しました。**DuckDB L2/L3 リッチデータウェアハウス**、**Lumen OS の 5 モジュール研究ワークベンチ**、**純粋数学マルチアセット CTA × Alpha-X コンベクシティ執行エンジン**、**マルチ市場対応の独立系トレーディング端末**、そして **PrismVault ゼロトラスト認証情報保管庫＋AI コーディングエージェント向けネイティブ MCP インターフェース** です。データ、戦略コード、API キー、執行状態は一切外部へ出ず、クラウドカストディも VIP ペイウォールも、ブラックボックス型の「AI 自動売買ボット」演出も存在しません。

| 柱 | PrismQuant が提供するエンジニアリング基盤 |
| :--- | :--- |
| **対象市場** | プラットフォーム優先の米国株式・ETF（Schwab / IBKR / Alpaca / Tradier；Yahoo はフォールバックのみ）、24時間365日の暗号資産無期限先物（Binance / Bybit / OKX / Bitget / Gate.io / KuCoin / Hyperliquid；Binance HTTP 451 は OKX へ自動切替）、オンチェーン予測市場（Polymarket Route A） |
| **意思決定 × 執行** | **Pure-Math CTA × Alpha-X v3**（`1h/4h/1d` ソフト・マルチホライズン合成＋クロスセクション・モメンタム＋**Gârleanu & Pedersen (2013)** 閉形式動的リバランス＋**Man AHL (2015)** ベルカーブ応答＋Bybit/OKX 実資金調達率/OI＋Ledoit-Wolf QP＋ボラティリティ・ターゲティング）× **`ConvexityExecutionFSM`**（Maker 0.02% エントリー＋サーバー側 ATR ストップ＋建値保護後 `+1.80R` 勝者ピラミッディング＋トレーリング利確ロック）＋**5 コア戦略**＆カスタム `.py` 6 関門 AST サンドボックスプラグイン（9 学術ベースラインは折りたたみ） |
| **研究 OS** | **Lumen OS 1.5**：ローカル DuckDB L2/L3 ウェアハウス、**EDFS**＋**Dual-Loop 自律 LLM リサーチ**＋プロセス全体エアギャップガード、Point-in-Time ルックアヘッド防止ガード、安全な AST ファクターラボ、実ティック Footprint、厳格因果 4-State HMM、ハードロック 80/20 OOS、マルチフォールド Walk-Forward 検証 |
| **8言語 Web UI & CLI** | **9 ゼロビルド JS モジュール（1,728,820 B）** による Web と **42 CLI サブコマンド** の **8 言語（1,124 DOM i18n キー）リロード不要切替**、Material You / Aurora Glass デュアルテーマ、5 ステップ初期設定ウィザード、タブ単位の市場隔離に対応 |
| **セキュリティ＆運用** | **PrismVault**（scrypt + AES-256-GCM + TOTP + HMAC 監査チェーン）、任意ローカル管理者ログインロック（有効時は `/evidence` も保護）、M2 協調監査フック型プラグインサブプロセスサンドボックス（`plugin_sandbox.py`）＋**EDFS OS レベル評価サンドボックス（`edfs/sandbox.py`：Windows AppContainer/Job Object & POSIX、`pickle` ゼロ・厳格 JSON IPC）**、グローバル `KILL_SWITCH`（暗号資産 7 取引所で `reduceOnly` ストップを保持しつつ新規待機注文を取消）、ハード `<= 30x` 上限（`40x`/`125x` 永久禁止；TradFi `<= 10x`/時間外 `<= 3x`）、米国株 `LiveBroker` fsync Write-Ahead＆`<= 1s` 独立キルモニター、M1 監督＆M3 本番稼働ゲート |
| **AI 協調開発** | ネイティブ **STDIO MCP Server**（**13 ローカル AI クライアント**をワンクリック構成：`antigravity`, `claude-code`, `cursor`, `codex`, `opencode`, `openclaw`, `hermes`, `pi`, `deepseek-harness`, `zcode`, `workbuddy`, `qoder`, `kimi-code`）＋EDFS リサーチディスパッチャ；**LLM は実弾発注ルーティングへのアクセス権を一切持たない** |

---

## システムアーキテクチャ

PrismQuant は、データ層、研究層、決定論的な数理執行層、ゼロトラスト・セキュリティ層、読み取り専用 AI ツール層のあいだを厳格に分離しています。

```mermaid
flowchart TB
    subgraph L1["1. プラットフォーム優先データ取込 & DuckDB ウェアハウス (PIT ロック)"]
        direction LR
        D1["米国株式 (Platform-First)<br/>Schwab · IBKR · Alpaca · Tradier<br/>Yahoo フォールバック専用"]:::data
        D2["暗号資産 (Platform-First)<br/>Binance · Bybit · OKX<br/>HTTP 451 -> OKX · Vision 予備"]:::data
        D3["予測市場 & ボラティリティ<br/>Polymarket L2 CLOB<br/>Deribit オプション曲面"]:::data
        W[("DuckDB L2/L3 ローカル倉庫<br/>pit_guard.py · corporate_actions")]:::store
        D1 --> W
        D2 --> W
        D3 --> W
    end

    subgraph L2["2. Lumen OS 1.5 研究ワークベンチ & EDFS エアギャップ (80/20 OOS)"]
        direction LR
        R1["クロスセクション & Footprint<br/>6ファクター比較 · 実ティック"]:::research
        R2["4D ファクター & 因果 HMM<br/>AST サンドボックス · 4状態フィルタ"]:::research
        R3["トップ論文数理カーネル<br/>GP-2013 · Man AHL · Stage A/B"]:::research
        R4["EDFS OS 評価サンドボックス<br/>permanent_ctx · AppContainer/POSIX<br/>Pickle ゼロ JSON · DSR/HAC"]:::guard
    end

    subgraph L3["3. 3ドメイン決定論的意思決定 & 実弾執行コア"]
        direction LR
        CTA["米国株 Pure-Math CTA<br/>5主力戦略 + .py 6関門 AST<br/>LiveBroker fsync WAL · _mutation_seq"]:::exec
        FSM["暗号資産 Alpha-X FSM (7永続所)<br/>VPIN/Hawkes · 決定論的 CID<br/>ISOLATED · 上限 <=30x"]:::crypto
        PRED["予測市場 Route A<br/>組合せ裁定 · 確率較正<br/>5層 CLOB 実弾ゲート"]:::pred
    end

    subgraph L4["4. ゼロトラスト・セキュリティ、6層リスク管理 & 運用監督"]
        direction LR
        VAULT["PrismVault & 管理者ロック<br/>DPAPI/AES-256-GCM · TOTP<br/>/evidence 401 認証保護"]:::guard
        SANDBOX["M2 プラグイン & 6層リスク<br/>協調監査フック + plugin.json<br/>独立 3x2 6層リスクセンター"]:::guard
        OPS["M1 Supervisor · M3 Go-Live<br/>グローバル KILL_SWITCH (<=1s)<br/>新規取消 · reduceOnly/SELL 保持"]:::guard
    end

    subgraph L5["5. 対話型サーフェス & 読み取り専用 AI 協調"]
        direction LR
        WEB["Web コンソール :8770 & 42 CLI<br/>8言語切替 · M3 / Aurora<br/>グラス Kライン & 日付ピッカー"]:::ctrl
        TERM["独立トレーディング端末<br/>Schwab 23H · L2/L1 板情報<br/>4層ゲート -> LiveBroker 台帳"]:::ctrl
        MCP["STDIO MCP + EDFS 制御台<br/>13 ローカル AI クライアント<br/>実弾発注権限ゼロ"]:::ctrl
    end

    W --> R1
    W --> R2
    W --> R3
    R1 & R2 & R3 --> R4
    R4 -->|"80/20 審査済みレシピ"| CTA
    R4 -->|"80/20 審査済みレシピ"| FSM
    L4 -.->|"Fail-Closed ハードゲート"| L3
    WEB & TERM <--> L3
    MCP -.->|"読取専用 監査 / 研究 / 運用"| L2

    classDef ctrl fill:#1e3a5f,stroke:#60a5fa,stroke-width:1.5px,color:#f8fafc
    classDef data fill:#134e4a,stroke:#2dd4bf,stroke-width:1.5px,color:#f8fafc
    classDef research fill:#1e3a4c,stroke:#38bdf8,stroke-width:1.5px,color:#f8fafc
    classDef exec fill:#3b2f63,stroke:#a78bfa,stroke-width:1.5px,color:#f8fafc
    classDef crypto fill:#432818,stroke:#fb923c,stroke-width:1.5px,color:#f8fafc
    classDef pred fill:#1f3b2c,stroke:#4ade80,stroke-width:1.5px,color:#f8fafc
    classDef guard fill:#5c1d24,stroke:#f87171,stroke-width:1.5px,color:#f8fafc
    classDef store fill:#1f2937,stroke:#94a3b8,stroke-width:1.5px,color:#f8fafc
```

**決して譲らない 4 つの責務分離境界：**
- **エクスポージャーは数学が決める**：`Pure-Math CTA` は Ledoit-Wolf 共分散縮小とボラティリティ・ターゲティングによりクロスアセット配分を決定論的に解きます。ハルシネーションはゼロ、100% 再現可能です。
- **生存はステートマシンが守る**：`ConvexityExecutionFSM` はハードストップ、強制ロスカット安全距離、建値ロック、無リスクの含み益ピラミッディングをミリ秒単位で執行します。LLM の文章出力にリスク管理を委ねることは一切ありません。
- **AI は読み取り専用リサーチを加速する**：LLM と MCP クライアントは OOS 劣化の監査、開示書類の解析、診断チェックを担い、実弾注文執行からは物理的に遮断されています。
- **最終緊急停止キーは人間が握る**：`PrismVault`＋グローバル `KILL_SWITCH`＋4層実弾発注確認により、コマンド一発で鍵を封印し全系統を即時停止できます。

---

## コア機能

### 1. Lumen OS：「裸の OHLCV」を超える 5 つの研究ラボ
- **Overview — クロスセクション＆モメンタム比較**：ハードロックされた **80% インサンプル / 20% アウトオブサンプル（OOS）** 分割のもと、6 つのコアファクター（`CSMOM`、`TSMOM`、`OFI-Mom`、`OI-FR`、`Resid-Mom`、`Micro-Pulse`）を 5 分位エクイティカーブとローリング RankIC で横断評価します。
- **Features — 実ティック Footprint ＆ リーク防止特徴量選別**：実テイカーフローと価格滞留時間を集計し、前半/後半の `VAL / POC / VAH` バリューエリア推移とストップ狩り吸収ゾーンを定量化。`TimeSeriesSplit + Embargo + フォールド内標準化` を強制し、OOS 順列重要度と PDP を算出します。
- **Factor Lab — 安全な AST 数式サンドボックス**：`eval` を一切使わない AST 評価器により、**0–100 の総合コンパススコア**、8 つのコア統計指標（自己相関補正済み `Neff t-stat` を含む）、マルチファクター多重共線性行列（`|r| ≥ 0.70` の冗長ペアを検出）、永続化される `Saved Runs` をワンクリックで生成します。
- **Regime — 厳格な因果律に基づく 4-State HMM**：パラメータ推定を訓練期間内のみに限定し、全期間で純粋なフォワードフィルタリング $P(S_t \mid X_{1:t})$ を実行。**上昇トレンド / 下降トレンド / レンジ / 高ボラティリティ** の 4 状態を状態遷移行列とレジーム別 PnL 帰属付きで可視化します。
- **Strategy — 3 層リスクブリッジ＆24時間自律研究ディスパッチャ**：リターンを `Tier 1 生シグナル → Tier 2 Ledoit-Wolf + QP + HMM リスクブリッジ → Tier 3 手数料・市場衝撃スリッページ・方向性ファンディングキャリー控除後ネット PnL` へと段階分解。マルチフォールド Walk-Forward 検証と、独立した **フォワード・シャドウペーパートラック（Shadow Paper Track）** へのワンクリック昇格に対応します。

### 2. マルチ市場エンジン＆独立系トレーディング端末
- **マルチタブ分離 Web 端末（`http://127.0.0.1:8770/`）**：Web UI と CLI の双方でリロード不要の **8 言語リアルタイム切替**（简体中文 / 繁體中文 / English / 日本語 / 한국어 / Deutsch / Français / Español）に対応。パールホワイト＆ディープオーロラの二層ダイナミック流光テーマ、本格すりガラス通知センター、光学フラッグシップ「システムについて」パネルを搭載し、厳格なタブ単位の市場分離（`?venue=schwab` と `?venue=binance` を並列表示）を実現します。
- **米国株式（TradFi · プラットフォーム優先＆LiveBroker 安全強化）**：米 4 大ブローカー（Schwab / IBKR / Alpaca / Tradier；Yahoo はフォールバックのみ）の公式データを優先取得し、**5×23 時間外セッションガードレール**と v0.35.0 `LiveBroker` 強化（fsync Write-Ahead インテント、並行世代保護、約定確定決済、保護的 `SELL` 例外、`<= 1s` 独立キルモニター、TradFi `<= 10×`/時間外 `<= 3×` 上限）を実装。**5 コア戦略**（`pure_math_cta`、`broad_quant_50`、`intraday_pulse`、`alpha_stock_swing` 等）＋カスタム `.py` 6 関門 AST サンドボックスプラグイン（9 学術ベースラインは折りたたみ）を内蔵。
- **24時間365日 暗号資産デリバティブ（Crypto Omni · v0.35.0 ライブ安全強化）**：主要取引所公式データ優先（Binance / Bybit V5 / OKX V5、**Binance HTTP 451 時は OKX へ自動フォールバック**、`binance.vision` はフォールバックのみ）；**Gârleanu & Pedersen (2013)** 閉形式動的リバランス＋**Man AHL (2015)** ベルカーブ応答；TradingView Lightweight Charts 搭載；暗号資産無期限 7 取引所にわたる v0.35.0 ライブ強化（`reduceOnly` ストップを保持する実 `KILL_SWITCH` 新規待機注文取消、決定的 `client_order_id` Write-Ahead＋タイムアウト突合、グローバル上限 `<= 30×` かつ `40×`/`125×` はサンドボックス含め永久禁止）を備え、`PrismChronos` 64B 固定長レコード HLC WAL カーネルで稼働。
- **独立系トレーディング端末**：マルチタイムフレーム対話型チャート（SMA/EMA/BOLL/VWAP/MACD/RSI）、全銘柄即時検索、Binance 公開 WS L2 depth10 + aggTrade リアルタイムストリーム、`feed_source` 明示の米国株 L1 プロキシ気配、4 層実弾安全ゲート（`KILL_SWITCH`＋`PrismVault`＋単一注文上限＋ティッカー手入力による二重確認）を装備。
- **予測市場（Route A）**：659 の実稼働マーケットで「Binance 現物 vs 5 分足 Polymarket アービトラージ」を実証反証したうえで全面再構築。Deribit オプション曲面プライシング、手数料ゼロの低速イベント向け LP マーケットメイク、全レッグ検証済みマルチレッグ裁定に注力します。

### 3. ゼロトラストセキュリティ、サブプロセス・サンドボックス＆ AI エージェント協調
- **PrismVault ＆ 任意ローカル管理者ログインロック**：ローカル scrypt + AES-256-GCM による秘密情報暗号化、TOTP 二要素認証、改ざん検知 HMAC 監査チェーン、タイマー自動封印またはローカル常時解錠、メモリ上の鍵の即時ゼロ化に対応。ローカル管理者認証を有効化すると `/evidence` も保護されます。
- **独立サブプロセス・プラグインサンドボックス（M2 · `plugin_sandbox.py`）**：サブプロセス隔離＋最小権限 `plugin.json` マニフェスト下の協調的 CPython `sys.addaudithook` 権限ゲートで未宣言のファイル/ネットワーク/サブプロセス呼出を遮断（OS レベルのサンドボックスではない点を明示；[`docs/SANDBOX.md`](docs/SANDBOX.md) 参照）。
- **EDFS OS レベル評価サンドボックス（`quant_system/research_os/edfs/sandbox.py`）**：Windows AppContainer / Job Object およびクロスプラットフォーム POSIX 隔離プロセスグループ実行（`pickle` ゼロ・厳格 JSON IPC）で EDFS 自律研究評価器をホストプロセスから隔離。
- **ネイティブ STDIO MCP Server + 13 ローカル AI クライアント**：`pquant agent init --client all` の一発実行で **13 クライアントすべて**（`antigravity`, `claude-code`, `cursor`, `codex`, `opencode`, `openclaw`, `hermes`, `pi`, `deepseek-harness`, `zcode`, `workbuddy`, `qoder`, `kimi-code`）の設定とスキルパックを出力します（デフォルトは Tier-0 読み取り専用）。

---

## クイックスタート

> 📋 **コピー＆ペースト対応 3 言語プレーンテキスト CLI チートシート**：  
> [English (`COMMANDS_EN.txt`)](docs/commands/COMMANDS_EN.txt) · [简体中文 (`COMMANDS_ZH_CN.txt`)](docs/commands/COMMANDS_ZH_CN.txt) · [繁體中文 (`COMMANDS_ZH_TW.txt`)](docs/commands/COMMANDS_ZH_TW.txt)

### ⚡ 5 秒・API キー不要デモ

証券口座も API キーも不要です。クローン後わずか 2 秒で数学演算子、PIT ルックアヘッド防止ガード、キュー約定シミュレータを検証できます（対話型 Notebook [`examples/PrismQuant_Math_and_PIT_Quickstart.ipynb`](examples/PrismQuant_Math_and_PIT_Quickstart.ipynb) からも実行可能）：

```bash
git clone https://github.com/Alan-su712/PrismQuant.git
cd PrismQuant
python examples/quickstart_demo.py
```

### 🚀 5 分ローカル環境構築（Python ≥ 3.11）

```bash
# PyPI から導入（またはソースから：git clone https://github.com/Alan-su712/PrismQuant.git && pip install -e .）
pip install prismquant-os

# 1. ローカル DuckDB ウェアハウス初期化（オフラインデモ または 実 1h 足 + Bybit/OKX Funding & OI）
pquant data init --demo --market all
# pquant data sync --market crypto --interval 1h --limit 2000
pquant data status

# 2. Web ダッシュボード (8770) + 米国株/暗号資産ペーパーエンジンを M1 監督下で起動
pquant up --all-markets --port 8770

# 3. 市場分離されたマルチタブ・ワークスペースを並列オープン
#    米国株式: http://127.0.0.1:8770/?venue=schwab
#    Binance:  http://127.0.0.1:8770/?venue=binance
```

### 日常運用・バックテスト・ゲート検証コマンド

```bash
pquant service status                          # ダッシュボードと両市場ペーパーデーモンの稼働確認
pquant service logs --name dashboard --tail 80 # サービスログのリアルタイム閲覧
pquant service stop                            # 監督下の全スタックを安全に停止
pquant backtest --mode cta --market crypto --interval 1h --limit 2000  # 高速 CLI CTA バックテスト
pquant reset-paper                             # 旧台帳をアーカイブし $10,000 でペーパー口座を初期化
pquant console --lang ja                       # 8 言語対話型開発者コンソール (zh-CN/zh-TW/en/ja/ko/de/fr/es)
pquant soak status && pquant go-live check     # 30日間ソーク証跡と本番稼働準備ゲートを確認
pquant mcp                                     # ネイティブ STDIO MCP Server を起動
pquant health                                  # 100% 読み取り専用の全システムヘルスチェック
```

<details>
<summary><strong>⚡ 展開して表示：Windows 自動起動 · Makefile · Docker · Vault / サンドボックス / ドメイン別プロキシ</strong></summary>

#### Windows 自動起動（PowerShell テンプレート）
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

#### Vault、AI エージェント、プラグインサンドボックス＆接続診断
```bash
pquant vault --action status         # PrismVault の封印状態と HMAC 監査チェーンを確認
pquant vault --action seal           # Vault を即時封印しメモリ鍵をゼロ化、ペーパーモードへ強制移行
pquant kill && pquant resume         # グローバル KILL_SWITCH の発動 / 解除
pquant agent init --client all       # 13 のローカル AI クライアント向け MCP 設定と SKILL.md を一括出力
pquant plugin audit                  # プラグイン権限マニフェストを監査
pquant plugin sandbox --path plugins/example_volatility_guard --method health
pquant channel-doctor                # チャネル別の直結/プロキシ接続性を診断（--json 対応）
pquant release-audit                 # リリース前の機密データ・モデル重み・鍵の混入チェック
```

#### ドメイン別プロキシ・ルーティング（任意）
```powershell
$env:PRISMQUANT_PROXY_RULES = "api.schwabapi.com=direct;*.binance.com=proxy;*.yahoo.com=proxy"
# または .runtime/proxy_rules.json に記述: {"rules": ["api.schwabapi.com=direct", "*.binance.com=proxy"]}
```

</details>

---

## 造船ガイド：独自アルファを構築する二つのトラック

PrismQuant がオープンソースとして提供するのは、実戦の荒波に耐える **「造船所」** であり、1 週間でクラウディングに潰される「魔法の万能パラメータ」ではありません。ローカル AI と協調して素早く仮説検証を回したい独立トレーダーも、第一原理から数理エンジンを組み上げたいプロフェッショナルなクオンツ・システムエンジニアも、以下の**二つのトラック**から独自アルファを安全に組み込めます——**`.prismquant/plugins/` 配下に置いたプライベート・プラグインはデフォルトで `.gitignore` により隔離されるため、上流リポジトリの進化にスムーズに追従しつつ、固有の戦略指紋を 100% 秘匿できます。**

### トラック A · 独立トレーダー＆高速プロトタイピング（ローカル AI Coding Agent 協調 5 ステップ）

LLM に実弾の `BUY/SELL` 注文を丸投げする「偽 AI 売買ボット」とは真逆の発想です。PrismQuant の正しい使い方は、**ローカルの AI Coding Agent に決定論的な純数理プラグインを書かせ、造船所の PIT ルックアヘッド防止ロック、サブプロセス・サンドボックス、ペーパーソーク検証ゲートで容赦なく反証・選別すること**にあります。

1. **ローカル AI Coding Agent をワンクリック接続（実弾発注権限は物理的にゼロ）**：
   ```bash
   # 全 13 ローカル AI クライアント（Claude Code / Cursor / Codex / Antigravity / OpenCode / OpenClaw / Hermes / Pi / DeepSeek Harness / ZCode / WorkBuddy / Qoder / Kimi Code）向けにネイティブ MCP 設定と SKILL.md を生成
   pquant agent init --client all
   ```
   接続後、AI エージェントはローカルデータウェアハウスの読み取り専用クエリ、バックテスト実行、統計診断を自律的に行えますが、**アーキテクチャ上、実弾発注ボタンとは物理的に隔離されています**。
2. **コア非侵襲の戦略／リスク制御プラグイン雛形を生成**（本体ソースコードのフォークや改変は不要）：
   ```bash
   # 公開共有は plugins/ へ；秘匿プライベート戦略は .prismquant/plugins/ へ（Git 誤送信を防止）
   pquant plugin scaffold my_cta_alpha --kind strategy_operator
   ```
3. **ローカル AI エージェントへそのまま貼り付けて協調開発を開始**（コピー＆ペースト可能な黄金プロンプト）：
   > *「`docs/PLUGIN_SDK.md`、`quant_system/research_os/cta_engine.py`、およびサンプルプラグイン `plugins/example_volatility_guard/` を読み込んでください。`.prismquant/plugins/my_cta_alpha/` 配下に、厳密に因果的（ゼロ・ルックアヘッド）なマルチホライズン・モメンタム＋ファンディングレート CTA オペレーターを実装し、pytest 単体テストを追加したうえで、`pquant backtest` と `pquant plugin sandbox` でアウトオブサンプル検証を実行し、シャープレシオ・最大ドローダウン・ターンオーバー磨耗・過学習リスク診断を報告してください。」*
   - ヒント：プラグイン化する前に、Web 画面 **Lumen OS 1.5 → Factor Lab** で `eval` 不使用の AST 数式を回せば、わずか 1 秒で **0–100 ファクター総合コンパス**と多重共線性行列を取得して有望なアイデアを事前スクリーニングできます。
4. **造船所の 3 段階「厳格品質ゲート」を通過させる**（過学習した偽アルファの 99% を事前に淘汰）：
   ```bash
   pquant backtest --mode cta --market crypto --interval 1h --limit 2000   # ブラインド 80/20 OOS＋実摩擦コスト検証
   pquant plugin audit                                                    # 最小権限マニフェスト監査
   pquant plugin sandbox --path plugins/my_cta_alpha --method health      # 独立サブプロセス・サンドボックス検証
   ```
5. **シャドウ・ペーパー運用 → 30–90 日ペーパーソーク → 本番稼働ゲート**：
   Lumen OS の Strategy からワンクリックで **Forward Shadow Paper Track** へ昇格させてバックテストと実市場のスリッページ乖離（Reality Gap）を計測し、30–90 日間の連続ソーク後に `pquant soak status && pquant go-live check` をすべてクリアしてから初めて少額実弾を検討します。

### トラック B · クオンツ研究者＆システムエンジニア（コードレベル・カーネル拡張パス）

決定論的アルファエンジン、カスタムリスク制御オーバーレイ、マイクロストラクチャ・シミュレータ、独立配布パッケージを直接実装したい上級開発者向けの拡張パスです（完全なプロトコル仕様は [`docs/PLUGIN_SDK.md`](docs/PLUGIN_SDK.md) を参照）：

1. **`PrismPlugin` プロトコルを実装（6 つのマイクロカーネル拡張ポイント、ホットリロード＆`pip` 独立配布対応）**
   - 6 種類の `PluginKind`：`strategy_operator`（独自ファクター／ウェイト演算）、`risk_hook`（単調にリスクを絞る方向のみ許可—`size_scale ∈ [0.0, 1.0]`、`KILL_SWITCH` の回避は物理的に不可能）、`agent_channel`（読み取り専用カスタム MCP ツール登録）、`data_feed`（マーケット／オルタナティブデータ供給）、`venue_adapter`（新規証券会社／取引所アダプタ）、`compute_backend`（CPU／GPU 演算バックエンド）。
   ```python
   # plugins/my_cta_alpha/plugin.py (または非公開 .prismquant/plugins/my_cta_alpha/plugin.py)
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
           # 厳密な因果律：context 内の確定済み過去バーのみ参照し、未来データの参照を厳禁
           return {"ok": True, "plugin_id": self.manifest.plugin_id, "signals": {...}}

       def evaluate_risk(self, intent: dict) -> RiskHookDecision:
           # RISK_HOOK は size_scale ∈ [0.0, 1.0] を強制（縮小・拒否のみ許可）
           return RiskHookDecision(action="TIGHTEN", reason="VOL_SPIKE", size_scale=0.6)

   def register_plugins(registry) -> None:
       registry.register(MyCtaOperator())
   ```
   - 独自戦略やコミュニティ拡張を独立リポジトリとして配布したい場合、自社パッケージの `pyproject.toml` に `[project.entry-points."prismquant.plugins"]` を宣言すれば、`pip install` だけでカーネルに自動マウントされます。
2. **コア戦略レジストリ、読み取り専用リスクオーバーレイ＆2 段階キュー約定シミュレーションへ直結**
   - **米国株式の拡張**：[`quant_system/strategy/registry.py`](quant_system/strategy/registry.py) の `StrategySpec` 契約に従い厳密に因果的な純粋関数 `target_fn(bars, held) -> dict[str, float]` を登録するか、[`quant_system/strategy/lab_risk_overlay.py`](quant_system/strategy/lab_risk_overlay.py)（RMT Fisher-Rao / 10D 多様体 / OPRA GEX & SEC 8-K / Chronos カスケード防御）に倣って読み取り専用の数理リスクバルブを組み込めます；
   - **暗号資産マイクロストラクチャ＆中〜高頻度研究**：[`cta_engine.py`](quant_system/research_os/cta_engine.py) × [`ConvexityExecutionFSM`](quant_system/prism_core/alpha_x/execution_fsm.py) へ直接接続し、[`queue_sim.py`](quant_system/prism_core/alpha_x/queue_sim.py)（厳密な Price-Time Priority 板キュー約定）と [`two_stage_sim.py`](quant_system/research_os/two_stage_sim.py) でレイテンシ注入および Maker キュー約定のストレステストを実行できます。
3. **必須エンジニアリング＆統計回帰 CI パイプライン（ローカル＆CI 一貫検証）**
   ```bash
   python scripts/check_module_contracts.py                               # 216 モジュール AST 層契約検証（25 サブパッケージ・725 エッジ・違反 0 件）
   ruff check --select F,E9 quant_system prismquant tests examples        # 致命的な静的構文・未定義欠陥ゼロ
   pytest -q -m "not slow" tests/quant_system/                            # 1,099 件の自動テスト（161 テストファイル）
   pquant plugin audit && pquant release-audit                            # 最小権限監査＋機密データ漏洩チェック
   ```

---

## 設計思想とオープンソースのレッドライン

### 1. なぜ独立系クオンツは「AI 売買ボット」ではなく「Pure-Math CTA＋読み取り専用 LLM」を選ぶべきか

GitHub には、無料の日足ローソク足を LLM に渡し、4 人のロールプレイ「アナリストエージェント」に文章で討論させて `BUY` や `SELL` に投票させる「自律型 AI クオンツ」ダッシュボードが溢れています。実際のスリッページを経験したトレーダーなら、これらが玩具に過ぎない理由を即座に理解します。

- **LLM が予測するのはトークンであり、非定常なリターン分布ではない**：乱数シードやプロンプトを 2 行変えるだけで、同じチャートがロングからショートへ反転します。誠実なバックテスト自体が成立しません。
- **マルチエージェント討論は相関係数 `r ≈ 0.95` の同源ノイズを増幅するだけ**：API トークンと十数秒のレイテンシを消費しても、独立した統計的優位性（エッジ）は生まれません。
- **自然言語によるリスク管理はフラッシュクラッシュで機能不全に陥る**：15 秒で 8% 暴落する局面では、決定論的ステートマシンとサーバー側ストップがミリ秒単位で損切りを執行しなければなりません。ストリーミング生成される警告文を待っている余裕はないのです。
- **摩擦ゼロのバックテストは現実を隠蔽する**：スプレッド、板のキュー優先度、市場衝撃、ファンディングキャリーを無視すれば、負けるアイデアでも見栄えの良い右肩上がり 45 度の資産曲線に化けます。

個人がコロケーション FPGA や数百万ドル規模の衛星データで HFT 機関に競り勝つことはできません。独立系クオンツにとって持続可能なアーキテクチャは、**エクスポージャーを決める Pure-Math マルチアセット CTA、生存を守る決定論的ステートマシン、そしてリサーチ生産性を引き上げる読み取り専用 LLM** の三位一体です。

### 2. 公開「反証の墓場」：35 の戦略を白日のもとに葬る

大半のクオンツ系リポジトリは失敗実験を削除し、スター稼ぎのために都合の良い 1 本の曲線だけを掲載します。私たちは反証アーカイブを包み隠さず公開しています。

- [`quant_system/data/pit_guard.py`](quant_system/data/pit_guard.py) は DuckDB ローダー層で期間上限を `<= 2024-12-31` に物理ロックしており、`2025+` の封印ホールドアウトデータへ触れようとした瞬間にエラーで強制停止します。
- [`docs/research/STRATEGY_LIBRARY.md`](docs/research/STRATEGY_LIBRARY.md) と機械可読台帳 [`falsification_ledger.json`](docs/research/falsification_ledger.json) には、モメンタム、SEC PIT ファンダメンタルズ、厳格にパージされた因果 ML 9 ラウンド、176 万件の Form 4 インサイダー取引届出、6 つのオプション戦略にわたる 7,974 行の事前登録実験を保存しています。6 段階の統計ゲートとデフレーテッド・シャープレシオ（DSR）ペナルティを経た結果、**35 の仮説のうち生存したのは 0/35（全件反証）** でした。
- 実録した 24 MB の Polymarket L2 板情報と 659 件の実決済を突合した結果、話題になった「Binance 現物 vs 5 分予測市場アービトラージ」は期待値がマイナスであることを実証しました（Chainlink 60s TWAP 決済により動的フィーや逆選択を差し引く前でも単点誤判定率が `8.74%` 発生）。これを受け、低速イベント向けマーケットメイクとオプション曲面プライシングへ全面刷新しました。

### 3. オープンソースのレッドライン：造船所は公開するが、指紋は決して公開しない

独立系システマティック・トレーディングは年単位の職人技です。PrismQuant は不変の境界線を引いています。

- **オープンソースとして公開するもの**：ローカルファーストの全エンジニアリング基盤、Lumen OS 研究ワークベンチ、DuckDB ウェアハウス枠組み、Pure-Math CTA × Alpha-X の汎用数理骨格、独立系トレーディング端末、PrismVault、プラグインサンドボックス、MCP Server、ルックアヘッド防止ガード。
- **永久に非公開とするもの**：**個人用モデル指紋（Private Model Fingerprints）、個人の学習履歴と重みチェックポイント、そして実戦稼働中の戦略・パラメータ指紋。**

「そのまま儲かる実戦パラメータ指紋」を積んだ公開 GitHub リポジトリは市場で生き残れません。クラウディングと逆選択によって数日以内にエッジは消滅します。私たちが公開するのは、あなた自身のプライベート・アルファを構築・反証・進化させるための「造船所」そのものです。

**個人クオンツは年単位の長い道のりであり、「導入当夜から自動で稼げる」近道は存在しません。** 純数学 CTA の本質的な「訓練」は、GPU で 3 時間学習させて終わるものではなく、相場環境を跨いで実戦に耐える個人 CTA 戦略を仕上げるには通常 **6–18 か月（しばしば 1–2 年以上）** の厳格なアウトオブサンプル検証が必要です。

| フェーズ | 現実的な所要期間 | 急いではいけない理由（本質的なプロセス） |
| :--- | :--- | :--- |
| **Phase 1 · 基盤とクリーンな PIT データ倉** | **2–4 週間** *（PrismQuant で約 1 日に短縮）* | ルックアヘッド防止データ層、実手数料・スリッページ・資金調達率会計、金庫と緊急停止の整備 |
| **Phase 2 · 仮説反証とブラインド OOS 検証** | **1–3 か月** | 厳格な 80/20 ロックと Walk-Forward で反証を反復——見栄えの良いバックテストの 90% 以上がここで脱落 |
| **Phase 3 · ペーパー・フォワードソーク** | **3–6 か月** | 24/7 ペーパー＆シャドウ稼働でトレンド・往復ビンタ・急落レジームを通過し、実スリッページ乖離（Reality Gap）を監査 |
| **Phase 4 · 極小資金でのライブ事後訓練** | **6–12 か月以上** | 極小実資金（`$100–$1,000`）で実際のキュー約定・資金調達率変動・心理的負荷を経験し、完全な相場サイクルを耐え抜いてから段階的に増額 |

PrismQuant は数か月分のインフラ開発と致命的な実装バグを大幅に削減しますが、**本物のアウトオブサンプル・アルファを証明するために必要な時間と規律だけは、いかなるコードも肩代わりできません。**

### 4. なぜ中国 A 株および香港株をサポートしないのか

**PrismQuant は中国 A 株および香港株をサポートしておらず、対応予定もなく、ユーザーが独自に A 株チャネルを接続することも明確に非推奨としています。** 以下の 7 つの構造的障壁により、デスクトップ環境の個人クオンツが組織的不利を強いられるためです。

| 構造的障壁 | 独立系システマティック・トレーディングへの実質的影響 |
| :--- | :--- |
| **`T+1` 決済ロック** | 当日エントリーしたポジションの前提が崩れても同日中に損切りできず、無防備なオーバーナイト・ギャップリスクを強いられる |
| **値幅制限（ストップ安）の流動性ブラックホール** | 連続ストップ安の売り気配張り付きではストップ注文の約定確率が `0%` に落ち込み、連続価格を前提とする VaR やドローダウン制御が無効化される |
| **非対称な空売り規制** | 個人向け貸株は希少・高コストかつ政策判断で突然凍結されやすく、マーケットニュートラルなロング・ショート戦略が成立しない |
| **モメンタム因子の極めて高い抽出難度と超短寿命** | 投機的なストップ高追い・突発的な政策ヘッドライン・激しいセクター回転に支配されるため、純粋なモメンタム因子を採取しづらく、有効期間（半減期）も極端に短く即座に反転失効する |
| **大口資金（200 万人民元以上）未満では事実上の資金献上** | 200 万人民元（約 28 万ドル）以上の資金規模・低コスト分散・ヘッジ手段を欠いた状態で参入すると、閉鎖端末コストと機関コロケーションの刈り取りにより個人クオンツは市場へ資金を差し出す結果になる |
| **閉鎖的端末＆コロケーション軍拡競争** | 高額要件の独自 Windows 端末（QMT/Ptrade）と厳しいキャンセル制限のもとでは、取引所コロケーション FPGA キューを擁する機関に対抗できない |
| **香港株の印紙税と中小型株の流動性断層** | 往復印紙税・各種徴収金・単元株制約により、大半の中高頻度リテール戦略はスリッページ控除前の段階で期待値がマイナスに転落する |

PrismQuant はエンジニアリング資源の 100% を、標準 API が公開され `T+0` で双方向取引が可能な公平なグローバル市場——**米国株式、24時間365日の暗号資産デリバティブ、オンチェーン予測市場**——に集中投下しています。

---

## 成熟度の誠実な開示

- **研究・ペーパートレードに即利用可能**：PIT ルックアヘッド防止ローダー＋プロセス全体エアギャップガード、H1–H35 反証台帳（`0/35` 通過）、**Lumen OS 1.5** 研究基盤（**EDFS**＋Dual-Loop 自律 LLM リサーチ、Gârleanu & Pedersen 2013＋Man AHL 2015 カーネル）＋DuckDB L2/L3 ウェアハウス（米 4 大ブローカー＆主要暗号資産取引所の公式データ優先、Binance HTTP 451 は OKX へ自動フォールバック）、米国株/暗号資産デュアル市場 **Pure-Math CTA × Alpha-X v3** ペーパーエンジン＋**5 コア戦略**＋カスタム `.py` 6 関門 AST サンドボックスプラグイン（9 学術ベースラインは折りたたみ）、**9 ゼロビルド JS モジュール（1,728,820 B）**・**8 言語（1,124 DOM i18n キー）** Web ＆ **42 CLI サブコマンド**、PrismVault ゼロトラスト金庫、M2 協調監査フック型プラグインサンドボックス（`plugin_sandbox.py`）＋EDFS OS レベル評価サンドボックス（`edfs/sandbox.py`：Windows AppContainer/Job Object & POSIX、`pickle` ゼロ・厳格 JSON IPC）、ネイティブ MCP Server＋**13 ローカル AI クライアント**、M1 監督 / M3 ソーク＆本番ゲート、**216 統制 Python モジュール（25 サブパッケージ・725 エッジ・0 違反）**、および **1,099 件の自動テスト（161 テストファイル）**。
- **実弾発注パス（実験的機能・デフォルト無効）**：すべてのライブ注文ルーティングは初期状態で無効化されており、v0.35.0 の多層安全強化（暗号資産無期限 7 取引所での `reduceOnly` ストップ保持付き実 `KILL_SWITCH` 新規取消、決定的 `client_order_id` Write-Ahead＋タイムアウト突合、グローバル上限 `<= 30x` かつ `40x`/`125x` サンドボックス含め永久禁止、TradFi `<= 10x`/時間外 `<= 3x`、米国株 `LiveBroker` の fsync Write-Ahead インテント・並行世代保護・約定確定決済・保護的 `SELL` 例外・独立 `<= 1s` キルモニター）で保護されています。実資金を投入する前に、必ず **30–90 日間** 連続してペーパー・フォワード検証（`pquant soak status`）を稼働させ、実現スリッページとドローダウンを精査したうえで `pquant go-live check` を通過してください。
- **既知の制約・境界と取引所実弾検証ティア（v0.35.0 誠実開示）**：(1) **Tier 1（メンテナ実口座ライブ検証済み）**：**Charles Schwab**、**Binance**、**Bybit** はメンテナが実口座で直接検証済みです。**Tier 2（実験的 · Mock/Paper テストのみ）**：**OKX**、**IBKR**、および **Polymarket CLOB ライブ発注** は公式プロトコル実装と敵対的単体テストを通過していますが、**メンテナによる実資金ライブ検証はまだ未実施**です。必ずペーパーまたは極小額から検証し、仕様差異があれば GitHub Issues にてご報告ください。**Tier 3（コード上ペーパー/読み取り専用ロック）**：Bitget は出金権限のリモート検証ができないためライブ解除をブロック維持、Gate.io / KuCoin は取引所側ストップ未実装のためライブ新規発注を無効維持、Hyperliquid は読み取り専用、Alpaca / Tradier はクライアントレベルで Paper/Sandbox 既定に留まります。(2) Binance 読み取り専用プライベート・ユーザーデータ WS および定期的な取引所対ローカルのポジション突合は実装済みですがデフォルト無効です（発注は一切行いません）。(3) `deploy/cloud-executor/` はデプロイ用テンプレートと署名付きコントロールプレーンの足場のみを提供し、クラウド実行デーモン自体は同梱しません。(4) ローカル DuckDB に実データがない場合、Lumen OS は合成デモデータへフォールバックし、チャンピオン昇格および実弾提案は無効化されます。(5) ワークスペース内の `.prismquant/plugins/` 配下プラグインは `PRISMQUANT_TRUST_USER_PLUGINS=1` を明示設定しない限り自動実行されず、`runtime/user_strategies/` 配下のカスタム `.py` 戦略は 6 関門 AST セキュリティ＆ルックアヘッド検査が必須かつ既定 `paper_only` です。ローカル管理者認証を有効化した場合 `/evidence` も認証保護されます。

---

## ドキュメント一覧

- **コアガイド (v0.35.0 · EN / ZH)**：[Asset Inventory (`docs/ASSET_INVENTORY.md`)](docs/ASSET_INVENTORY.md) · [Quick Start (`docs/QUICK_START.md`)](docs/QUICK_START.md) · [Data Specification (`docs/DATA_SPECIFICATION.md`)](docs/DATA_SPECIFICATION.md) · [Agent Integration (`docs/AGENT_INTEGRATION.md`)](docs/AGENT_INTEGRATION.md) · [Disclaimer (`docs/DISCLAIMER.md`)](docs/DISCLAIMER.md) · [Data Sources (`docs/DATA_SOURCES.md`)](docs/DATA_SOURCES.md)

- [アーキテクチャ白書 (`ARCHITECTURE.md`)](ARCHITECTURE.md) · [産業グレード・クオンツ設計図 (`docs/INDUSTRIAL_QUANT_BLUEPRINT.md`)](docs/INDUSTRIAL_QUANT_BLUEPRINT.md)
- [セキュリティ & PrismVault (`SECURITY.md`)](SECURITY.md) · [プラグイン SDK (`docs/PLUGIN_SDK.md`)](docs/PLUGIN_SDK.md) · [プラグインサンドボックス (`docs/SANDBOX.md`)](docs/SANDBOX.md) · [プラグイン権限モデル (`docs/PLUGIN_SECURITY.md`)](docs/PLUGIN_SECURITY.md) · [モジュール層契約 (`docs/MODULE_CONTRACTS.md`)](docs/MODULE_CONTRACTS.md)
- [主張と根拠 (`docs/CLAIMS.md`)](docs/CLAIMS.md) · [執行リアリズムモデル (`docs/EXECUTION_REALISM.md`)](docs/EXECUTION_REALISM.md) · [リリース署名 (`docs/RELEASE_SIGNING.md`)](docs/RELEASE_SIGNING.md) · [本番稼働ランブック (`docs/GO_LIVE_RUNBOOK.md`)](docs/GO_LIVE_RUNBOOK.md)
- [初心者ガイド (`docs/BEGINNER_TUTORIAL_EN.md`)](docs/BEGINNER_TUTORIAL_EN.md) · [実戦トレードマニュアル (`docs/LIVE_TRADING_MANUAL_EN.md`)](docs/LIVE_TRADING_MANUAL_EN.md) · [CLI チートシート (`docs/commands/COMMANDS_EN.txt`)](docs/commands/COMMANDS_EN.txt) · [ユーザーマニュアル (`docs/USER_MANUAL.md`)](docs/USER_MANUAL.md)
- [H1–H35 反証アーカイブ (`docs/research/STRATEGY_LIBRARY.md`)](docs/research/STRATEGY_LIBRARY.md) · [機械可読台帳 (`falsification_ledger.json`)](docs/research/falsification_ledger.json)
- [コントリビューション指針 (`CONTRIBUTING.md`)](CONTRIBUTING.md) · [Apache-2.0 ライセンス (`LICENSE`)](LICENSE)

---

> **免責事項**：PrismQuant は定量金融研究、ソフトウェアエンジニアリング教育、およびペーパーシミュレーションのみを目的として構築されています。本リポジトリ内のいかなる内容も投資助言または利益保証を構成するものではありません。金融市場には元本損失を含む重大なリスクが伴い、実弾運用に関する判断と結果はすべて運用者ご自身の責任となります。
