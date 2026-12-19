<div align="center">

<p>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/banner_dark.svg" />
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/banner_light.svg" />
    <img src="docs/assets/banner_light.svg" width="100%" alt="PrismQuant · Lumen OS 2.0" />
  </picture>
</p>

# PrismQuant · Lumen OS 2.0

### Local-First Open-Source-Betriebssystem für quantitatives Research & Execution

**Ein [PRISM Studio](https://github.com/prismquant-studio)-Projekt · Powered by Lumen OS 2.0 (`v0.40.0`) · Institutionelle Forschungs- und Ausführungsinfrastruktur für unabhängige Trader**

[English](README.md) · [简体中文](README_ZH_CN.md) · [繁體中文](README_ZH_TW.md) · [日本語](README_JA.md) · [한국어](README_KO.md) · **Deutsch** · [Français](README_FR.md) · [Español](README_ES.md)

[![License: Apache-2.0](https://img.shields.io/badge/License-Apache--2.0-2563EB.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg?logo=python&logoColor=white)](pyproject.toml)
[![Windows 11 Desktop: v0.40.0 Preview](https://img.shields.io/badge/Windows%2011%20Desktop-v0.40.0%20Preview%20(.exe)-0078D4.svg?logo=windows11&logoColor=white)](https://github.com/Alan-su712/PrismQuant/releases/tag/v0.40.0)
[![Lumen OS 2.0: Pure-Math CTA × Alpha-X v3](https://img.shields.io/badge/Lumen%20OS%202.0-Pure--Math%20CTA%20%C3%97%20Alpha--X%20v3-0A9EDC.svg)](ARCHITECTURE.md)
[![i18n: 8 Languages Web & CLI](https://img.shields.io/badge/i18n-8%20Languages%20(Web%20%26%20CLI)-6366F1.svg)](docs/BEGINNER_TUTORIAL_EN.md)
[![LLM Agents: MCP + 13 Clients](https://img.shields.io/badge/LLM%20Agents-MCP%20%C2%B7%2013%20Clients-7C3AED.svg)](ARCHITECTURE.md)
[![Local-First: PrismVault](https://img.shields.io/badge/Local--First-PrismVault-10B981.svg)](SECURITY.md)
[![Markets: US Equities · Crypto · Prediction](https://img.shields.io/badge/Markets-US%20Equities%20%C2%B7%20Crypto%20%C2%B7%20Prediction-F59E0B.svg)](ARCHITECTURE.md)

[Was ist PrismQuant?](#was-ist-prismquant) · [Systemarchitektur](#systemarchitektur) · [Kernfunktionen](#kernfunktionen) · [Schnellstart](#schnellstart) · [Eigenes Alpha entwickeln](#eigenes-alpha-entwickeln-zwei-tracks-in-der-werft) · [Philosophie & Open-Source-Grenzen](#engineering-philosophie--open-source-grenzen) · [Reifegrad-Offenlegung](#ehrliche-reifegrad-offenlegung) · [Dokumentation](#dokumentation)


<p>
  <a href="docs/CLAIMS.md">
    <img src="docs/assets/evidence_falsification_card.svg" width="100%" alt="PrismQuant 0/35 Evidenz- und Falsifikations-Ledger" />
  </a>
</p>
</div>

> [!IMPORTANT]
> **v0.40.0 · Lumen OS 2.0 (PyPI `prismquant-os`) Highlights**: Neue **Windows 11 Native Desktop Public Preview** (`.NET 10 + Avalonia 11 + Skia 120fps`, eigenständiger Inno-Setup-Installer [`PrismQuant-Setup-v0.40.0-Preview-win-x64.exe`](https://github.com/Alan-su712/PrismQuant/releases/tag/v0.40.0) ohne .NET-Vorinstallation + portables ZIP), **6 institutionelle Mid-Office-APIs (`routes_institutional.py`)** inkl. menschlicher Shadow-to-Live-Freigabe, **12 Broker/Börsen (neu: Moomoo)**, **Prediction Markets Phase 9**, **EDFS + 2025+-Air-Gap-Guard + OS-Evaluator-Sandbox**, sowie **230 verwaltete Python-Module (25 Subpakete, 771 Kanten, 0 Verstöße), 9 Zero-Build-Web-JS-Module (`1,502,011 B` LF), 42 CLI-Unterbefehle, 13 lokale MCP-Clients & 1,282 automatisierte Tests (188 Testdateien)** (Details in [CHANGELOG.md](CHANGELOG.md) & [desktop-win/README.md](desktop-win/README.md)).

| Windows 11 Desktop Preview · Overview & 12-Sector Heatmap | Windows 11 Desktop Preview · Skia K-Line & Order Ticket |
| :---: | :---: |
| <img src="docs/assets/preview_v040_desktop_overview.png" alt="PrismQuant v0.40.0 Preview Windows 11 Desktop Overview" width="100%" /> | <img src="docs/assets/preview_v040_desktop_trade.png" alt="PrismQuant v0.40.0 Preview Windows 11 Trading Terminal" width="100%" /> |
| **Lumen Mission Wall · Tri-Market Resonance** | **Research OS · DuckDB Cross-Section & Rolling IC** |
| <img src="docs/assets/preview_v040_desktop_mission.png" alt="PrismQuant v0.40.0 Preview Windows 11 Mission Wall" width="100%" /> | <img src="docs/assets/preview_v040_desktop_research.png" alt="PrismQuant v0.40.0 Preview Windows 11 Research OS" width="100%" /> |

---

## Was ist PrismQuant?

**PrismQuant** ist ein selbstgehostetes, **Local-First Open-Source-Betriebssystem für quantitatives Research und deterministische Orderausführung**, das vollständig auf Ihrer eigenen Hardware läuft.

Es vereint die fünf Säulen des systematischen Handels in einem durchgängigen lokalen Engineering-Stack: ein **DuckDB L2/L3-Rich-Data-Warehouse**, die **5-modulige Forschungs-Workbench Lumen OS**, eine **Pure-Math Multi-Asset CTA × Alpha-X Konvexitäts-Execution-Engine**, ein **unabhängiges Multi-Venue-Trading-Terminal** sowie den **Zero-Trust-Schlüsseltresor PrismVault samt nativer MCP-Schnittstelle für KI-Coding-Agenten**. Ihre Daten, Ihr Strategiecode, Ihre API-Schlüssel und Ihr Ausführungsstatus verlassen niemals Ihren Rechner – keine Cloud-Verwahrung, keine VIP-Paywalls und kein Black-Box-„KI-Trading-Bot“-Theater.

| Säule | Lieferumfang von PrismQuant |
| :--- | :--- |
| **Märkte** | Plattformorientierte US-Aktien & ETFs (Schwab / IBKR / Alpaca / Tradier; Yahoo nur Fallback), 24/7 Krypto-Perpetuals (Binance / Bybit / OKX / Bitget / Gate.io / KuCoin / Hyperliquid; Binance HTTP 451 Auto-Fallback auf OKX), On-Chain-Prognosemärkte (Polymarket Route A) |
| **Entscheidung × Ausführung** | **Pure-Math CTA × Alpha-X v3** (weicher Multi-Horizon-Trend `1h/4h/1d` + Querschnitts-Momentum + **Gârleanu & Pedersen (2013)** geschlossenes dynamisches Rebalancing + **Man AHL (2015)** Bell-Curve-Response + reale Bybit/OKX Funding/OI + Ledoit-Wolf-QP + Volatilitäts-Targeting) × **`ConvexityExecutionFSM`** (Maker-0.02%-Einstieg + serverseitige ATR-Stops + Gewinner-Pyramiding ab `+1.80R` nach Breakeven + Trailing-Gewinnsicherung) + **5 Kernstrategien** & Custom `.py` 6-Gate-AST-Sandbox-Plugins (9 akademische Baselines eingeklappt) |
| **Research-OS** | **Lumen OS 1.5**: lokales DuckDB L2/L3-Warehouse, **EDFS** + **Dual-Loop-Autonomes LLM-Research** + prozessweiter Air-Gap-Guard, Point-in-Time-Anti-Lookahead-Sperre, sicheres AST-Faktorlabor, Tick-Footprint, strikt kausales 4-State-HMM, hart verriegelter 80/20-OOS-Split und mehrstufige Walk-Forward-Validierung |
| **8-Sprachen-UI & CLI** | **9 Zero-Build-JS-Module (1.712.375 B)** mit neuladefreiem Wechsel zwischen **8 Sprachen (1.124 DOM-i18n-Schlüssel)** in Web & **42 CLI-Unterbefehlen**, Material You / Aurora-Glas-Dual-Themes, 5-Schritt-Onboarding und tab-basierte Börsenisolation |
| **Sicherheit & Betrieb** | **PrismVault** (scrypt + AES-256-GCM + TOTP + HMAC-Audit-Kette), optionaler lokaler Admin-Login-Schutz (schützt auch `/evidence`), M2-Subprozess-Plugin-Sandbox (`plugin_sandbox.py`, kooperative Audit-Hooks) + **EDFS-OS-Evaluator-Sandbox (`edfs/sandbox.py`: Windows AppContainer/Job-Object & POSIX, Null `pickle`, striktes JSON-IPC)**, globaler `KILL_SWITCH` (7 Krypto-Perp-Börsen stornieren offene Einstiege unter Erhalt von `reduceOnly`-Stops), hartes `<= 30x`-Hebellimit (`40x`/`125x` dauerhaft blockiert; TradFi `<= 10x`/außerhalb RTH `<= 3x`), US-`LiveBroker` mit fsync-Write-Ahead & `<= 1s`-Kill-Monitor, M1-Supervisor & M3-Soak-/Go-Live-Gate |
| **KI-Co-Piloting** | Nativer **STDIO-MCP-Server** (Ein-Klick-Setup für **13 lokale KI-Clients**: `antigravity`, `claude-code`, `cursor`, `codex`, `opencode`, `openclaw`, `hermes`, `pi`, `deepseek-harness`, `zcode`, `workbuddy`, `qoder`, `kimi-code`) + EDFS-Research-Dispatcher; **LLMs besitzen keinerlei Zugriff auf Live-Order-Routing** |

---

## Systemarchitektur

PrismQuant erzwingt eine strikte Schichttrennung zwischen Datenaufnahme, Forschung, deterministischer Mathematik-Ausführung, Zero-Trust-Sicherheit und schreibgeschützten KI-Werkzeugen:

```mermaid
flowchart TB
    subgraph L1["1. Plattformorientierte Datenaufnahme & DuckDB-Warehouse (PIT-gesperrt)"]
        direction LR
        D1["US-Aktien (Platform-First)<br/>Schwab · IBKR · Alpaca · Tradier<br/>Yahoo nur als Fallback"]:::data
        D2["Krypto-Spot & Perps (Platform-First)<br/>Binance · Bybit · OKX<br/>HTTP 451 -> OKX · Vision Fallback"]:::data
        D3["Prognosemärkte & Volatilität<br/>Polymarket L2 CLOB<br/>Deribit Optionsfläche"]:::data
        W[("DuckDB L2/L3 Lokales Warehouse<br/>pit_guard.py · corporate_actions")]:::store
        D1 --> W
        D2 --> W
        D3 --> W
    end

    subgraph L2["2. Lumen OS 1.5 Research Workbench & EDFS Air-Gap (80/20 Blind-OOS)"]
        direction LR
        R1["Querschnitt & Footprint<br/>6-Faktor-Rennen · Tick-Footprint"]:::research
        R2["4D Factor Lab & Kausales HMM<br/>AST-Sandbox · 4-State-Filter"]:::research
        R3["Top-Journal-Mathematik<br/>GP-2013 · Man AHL · Stage A/B"]:::research
        R4["EDFS OS-Evaluator-Sandbox<br/>permanent_ctx · AppContainer/POSIX<br/>Null-Pickle JSON · DSR & HAC"]:::guard
    end

    subgraph L3["3. Drei-Domänen Deterministische Entscheidung & Live-Ausführung"]
        direction LR
        CTA["TradFi Pure-Math CTA<br/>5 Kernstrategien + .py 6-Gate AST<br/>LiveBroker fsync WAL · _mutation_seq"]:::exec
        FSM["Krypto Alpha-X FSM (7 Perp-Börsen)<br/>VPIN/Hawkes · Deterministische CID<br/>ISOLATED · Globales Limit <=30x"]:::crypto
        PRED["Prognosemärkte Route A<br/>Kombinatorik-Arb · Kalibrierung<br/>5-Stufen CLOB Live-Gate"]:::pred
    end

    subgraph L4["4. Zero-Trust-Sicherheit, 6-Layer-Risikozentrum & Betrieb"]
        direction LR
        VAULT["PrismVault & Admin-Sperre<br/>DPAPI/AES-256-GCM · TOTP<br/>/evidence 401 Authentifizierung"]:::guard
        SANDBOX["M2 Plugin-Sandbox & Risikozentrum<br/>Kooperative Audit-Hooks + plugin.json<br/>Eigenständiges 3x2 Risikozentrum"]:::guard
        OPS["M1 Supervisor · M3 Go-Live<br/>Globaler KILL_SWITCH (<=1s)<br/>Entries stornieren · reduceOnly/SELL erhalten"]:::guard
    end

    subgraph L5["5. Interaktive Oberflächen & schreibgeschütztes KI-Co-Piloting"]
        direction LR
        WEB["Web-Konsole :8770 & 42 CLI<br/>8 Sprachen · M3 / Aurora<br/>Liquid-Glass K-Line & Datumsauswahl"]:::ctrl
        TERM["Unabhängiges Trading-Terminal<br/>Schwab 23H · L2/L1-Orderbuch<br/>4-Stufen-Gate -> LiveBroker"]:::ctrl
        MCP["STDIO MCP + EDFS Dispatcher<br/>13 lokale KI-Clients<br/>Null Order-Routing-Rechte"]:::ctrl
    end

    W --> R1
    W --> R2
    W --> R3
    R1 & R2 & R3 --> R4
    R4 -->|"80/20 Auditierte Rezepte"| CTA
    R4 -->|"80/20 Auditierte Rezepte"| FSM
    L4 -.->|"Fail-Closed Sicherheits-Gates"| L3
    WEB & TERM <--> L3
    MCP -.->|"Read-Only Audit / Research / Ops"| L2

    classDef ctrl fill:#1e3a5f,stroke:#60a5fa,stroke-width:1.5px,color:#f8fafc
    classDef data fill:#134e4a,stroke:#2dd4bf,stroke-width:1.5px,color:#f8fafc
    classDef research fill:#1e3a4c,stroke:#38bdf8,stroke-width:1.5px,color:#f8fafc
    classDef exec fill:#3b2f63,stroke:#a78bfa,stroke-width:1.5px,color:#f8fafc
    classDef crypto fill:#432818,stroke:#fb923c,stroke-width:1.5px,color:#f8fafc
    classDef pred fill:#1f3b2c,stroke:#4ade80,stroke-width:1.5px,color:#f8fafc
    classDef guard fill:#5c1d24,stroke:#f87171,stroke-width:1.5px,color:#f8fafc
    classDef store fill:#1f2937,stroke:#94a3b8,stroke-width:1.5px,color:#f8fafc
```

**Vier unverhandelbare Trennungsgrenzen:**
- **Mathematik bestimmt das Exposure**: `Pure-Math CTA` löst anlageklassenübergreifende Gewichte mittels Ledoit-Wolf-Kovarianz-Shrinkage und Volatilitäts-Targeting – deterministisch, frei von Halluzinationen, zu 100 % reproduzierbar.
- **Zustandsmaschinen sichern das Überleben**: `ConvexityExecutionFSM` setzt harte Stopps, Liquidationsabstände, Breakeven-Absicherungen und risikofreies Gewinner-Pyramiding im Millisekundenbereich durch – niemals über LLM-Freitext.
- **KI beschleunigt schreibgeschütztes Research**: LLMs und MCP-Clients prüfen OOS-Zerfall, parsen Pflichtmitteilungen und führen Systemdiagnosen durch – physisch abgekoppelt von der Live-Orderausführung.
- **Der Mensch hält den Not-Aus-Schalter**: `PrismVault` + globaler `KILL_SWITCH` + 4-stufige Live-Orderbestätigung bedeuten, dass ein einziger Befehl alle Schlüssel versiegelt und den gesamten Betrieb sofort stoppt.

---

## Kernfunktionen

### 1. Lumen OS: Fünf Forschungslabore jenseits von „nacktem OHLCV“
- **Overview — Querschnitts- & Momentum-Wettbewerb**: Bewertet 6 Kernfaktoren (`CSMOM`, `TSMOM`, `OFI-Mom`, `OI-FR`, `Resid-Mom`, `Micro-Pulse`) über einen hart verriegelten **80 % In-Sample / 20 % Out-of-Sample**-Split mit 5-Quintil-Kapitalkurven und rollierendem RankIC.
- **Features — Live-Tick-Footprint & leckfreies Screening**: Aggregiert realen Taker-Flow und Preisverweildauer zur Messung der `VAL / POC / VAH`-Value-Area-Migration sowie Stop-Sweep-Absorption; erzwingt `TimeSeriesSplit + Embargo + Fold-Only Standardization` für OOS-Permutationswichtigkeit und PDPs.
- **Factor Lab — Sichere AST-Formel-Sandbox**: Vollständig `eval`-freier AST-Evaluator mit **0–100 Ergebnis-Kompass**, 8 Kernmetriken (einschließlich autokorrelationsbereinigter `Neff t-stat`), Multi-Faktor-Kollinearitätsmatrix (`|r| ≥ 0.70`) und persistenten `Saved Runs`.
- **Regime — Strikt kausales 4-State-HMM**: Schätzt Parameter ausschließlich im Trainingsfenster und berechnet reine Vorwärtsfilterung $P(S_t \mid X_{1:t})$ über **Trend Up / Trend Down / Range / High Vol** inklusive Übergangsmatrizen und regimebedingter PnL-Attribution.
- **Strategy — 3-Stufen-Risikobrücke & 24/7-Autonomer Dispatcher**: Zerlegt Renditen entlang `Tier 1 Rohsignal → Tier 2 Ledoit-Wolf + QP + HMM-Risikobrücke → Tier 3 Netto-PnL nach Gebühren, Market-Impact-Slippage und direktionalem Funding-Carry`, komplett mit mehrstufigem Walk-Forward und Ein-Klick-Überführung in einen isolierten **Forward Shadow Paper Track**.

### 2. Multi-Markt-Engines & Unabhängiges Trading-Terminal
- **Isoliertes Multi-Tab-Web-Terminal (`http://127.0.0.1:8770/`)**: Sofortiger, neuladefreier **8-Sprachen-Wechsel** in Web-UI und CLI (简体中文 / 繁體中文 / English / 日本語 / 한국어 / Deutsch / Français / Español), Perlweiß- & Tief-Aurora-Dual-Themes mit zweischichtigem animiertem Lichtfluss, echtes Milchglas-Benachrichtigungszentrum, optische Flaggschiff-Ansicht „About System“ sowie strikte tab-basierte Börsentrennung (`?venue=schwab` parallel neben `?venue=binance`).
- **US-Aktien (TradFi · Plattform-First & LiveBroker-Härtung)**: Plattformorientierte offizielle Daten über 4 US-Broker (Schwab / IBKR / Alpaca / Tradier; Yahoo nur Fallback), **5×23-Extended-Hours-Schutzregeln**, v0.35.0-`LiveBroker`-Härtung (fsync-Write-Ahead-Intents, Concurrency-Generation-Schutz, Confirmed-Fill-Settlement, schützende `SELL`-Ausnahme, unabhängiger `<= 1s`-Kill-Monitor, TradFi-Hebel `<= 10×`/außerhalb RTH `<= 3×`), plus **5 Kernstrategien** (`pure_math_cta`, `broad_quant_50`, `intraday_pulse`, `alpha_stock_swing` u. a.) und Custom `.py` 6-Gate-AST-Sandbox-Plugins (9 akademische Baselines eingeklappt).
- **24/7 Krypto-Derivate (Crypto Omni · v0.35.0 Live-Härtung)**: Plattformorientierte Börsendaten (Binance / Bybit V5 / OKX V5 primär, **Binance HTTP 451 Auto-Fallback auf OKX**, `binance.vision` nur Fallback); **Gârleanu & Pedersen (2013)** geschlossenes dynamisches Rebalancing + **Man AHL (2015)** Bell-Curve-Response; TradingView Lightweight Charts; v0.35.0-Ausführungshärtung über 7 Krypto-Perp-Börsen (echter `KILL_SWITCH` storniert offene Einstiege unter Erhalt von `reduceOnly`-Stops, deterministische `client_order_id` Write-Ahead + Timeout-Abgleich, hartes globales Hebellimit `<= 30×` mit dauerhafter Sperre von `40×`/`125×` selbst in der Sandbox), gestützt durch den `PrismChronos` 64B Fixed-Record HLC-WAL-Kernel.
- **Unabhängiges Trading-Terminal**: Interaktive Multi-Timeframe-Charts (SMA/EMA/BOLL/VWAP/MACD/RSI), Sofort-Symbolsuche, öffentlicher Live-Binance-WS-Stream für L2-`depth10` + `aggTrade`, explizite `feed_source`-L1-Proxy-Kurse für US-Aktien sowie ein 4-stufiges Live-Sicherheitsgate (`KILL_SWITCH` + `PrismVault` + Einzelorder-Limit + exakte Ticker-Bestätigung).
- **Prognosemärkte (Route A)**: Nach empirischer Falsifikation der 5-Minuten-Binance-vs.-Polymarket-Arbitrage über 659 reale Märkte neu aufgebaut; fokussiert auf Deribit-Options-Volatilitätsflächen, gebührenfreies Slow-Event-LP-Market-Making und verifizierte Multi-Leg-Arbitrage.

### 3. Zero-Trust-Sicherheit, Subprozess-Sandbox & KI-Agenten-Co-Piloting
- **PrismVault & optionaler lokaler Admin-Login**: Lokale Verschlüsselung mit scrypt + AES-256-GCM, TOTP-2FA, manipulationssichere HMAC-Audit-Kette, zeitgesteuertes Auto-Seal oder dauerhaftes lokales Entsiegeln sowie sofortiges Ausnullen der Schlüssel im RAM; bei aktivierter lokaler Admin-Authentifizierung ist auch `/evidence` geschützt.
- **Isolierte Subprozess-Plugin-Sandbox (M2 · `plugin_sandbox.py`)**: Subprozess-Isolation + kooperative CPython-`sys.addaudithook`-Berechtigungsgates gegen nicht deklarierte Dateisystem-, Netzwerk- oder Subprozesszugriffe anhand von Least-Privilege-`plugin.json`-Manifesten (ausdrücklich keine OS-Level-Sandbox; siehe [`docs/SANDBOX.md`](docs/SANDBOX.md)).
- **EDFS-OS-Evaluator-Sandbox (`quant_system/research_os/edfs/sandbox.py`)**: OS-gehärtete Windows AppContainer / Job-Object & plattformübergreifende POSIX-Prozessgruppen-Isolation (Null `pickle`, striktes JSON-IPC) zur Trennung nicht vertrauenswürdiger EDFS-Forschungs-Evaluatoren.
- **Nativer STDIO-MCP-Server + 13 lokale KI-Clients**: `pquant agent init --client all` konfiguriert alle **13 KI-Clients** (`antigravity`, `claude-code`, `cursor`, `codex`, `opencode`, `openclaw`, `hermes`, `pi`, `deepseek-harness`, `zcode`, `workbuddy`, `qoder`, `kimi-code`) mit einem einzigen Befehl (standardmäßig Tier-0 schreibgeschützt).

---

## Schnellstart

> 📋 **Copy-Paste-CLI-Spickzettel im Klartext (dreisprachig)**:  
> [English (`COMMANDS_EN.txt`)](docs/commands/COMMANDS_EN.txt) · [简体中文 (`COMMANDS_ZH_CN.txt`)](docs/commands/COMMANDS_ZH_CN.txt) · [繁體中文 (`COMMANDS_ZH_TW.txt`)](docs/commands/COMMANDS_ZH_TW.txt)

### ⚡ 5-Sekunden-Demo ohne API-Schlüssel

Kein Broker-Konto und keine API-Keys erforderlich. Verifizieren Sie die Mathematik-Operatoren, die PIT-Anti-Lookahead-Sperre und den Queue-Simulator in 2 Sekunden (oder öffnen Sie [`examples/PrismQuant_Math_and_PIT_Quickstart.ipynb`](examples/PrismQuant_Math_and_PIT_Quickstart.ipynb)):

```bash
git clone https://github.com/Alan-su712/PrismQuant.git
cd PrismQuant
python examples/quickstart_demo.py
```

### 🚀 Lokales 5-Minuten-Setup (Python ≥ 3.11)

```bash
# Per PyPI installieren (oder aus dem Quellcode: git clone https://github.com/Alan-su712/PrismQuant.git && pip install -e .)
pip install prismquant-os

# 1. Lokales DuckDB-Warehouse initialisieren (Offline-Demo oder echte 1h-Bars + Bybit/OKX Funding & OI)
pquant data init --demo --market all
# pquant data sync --market crypto --interval 1h --limit 2000
pquant data status

# 2. Web-Dashboard (8770) + Dual-Markt-Paper-Engines unter M1-Supervision starten
pquant up --all-markets --port 8770

# 3. Isolierte Multi-Tab-Workspaces nebeneinander öffnen
#    US-Aktien: http://127.0.0.1:8770/?venue=schwab
#    Binance:   http://127.0.0.1:8770/?venue=binance
```

### Alltagsbetrieb, Backtest & Freigabe-Befehle

```bash
pquant service status                          # Dashboard + Dual-Markt-Paper-Daemons prüfen
pquant service logs --name dashboard --tail 80 # Service-Logs fortlaufend anzeigen
pquant service stop                            # Überwachten Stack sauber herunterfahren
pquant backtest --mode cta --market crypto --interval 1h --limit 2000  # Schneller CLI-CTA-Backtest
pquant reset-paper                             # Ledger archivieren & Paper-Konto sauber auf $10,000 zurücksetzen
pquant console --lang de                       # Interaktives 8-Sprachen-Entwickler-CLI (zh-CN/zh-TW/en/ja/ko/de/fr/es)
pquant soak status && pquant go-live check     # 30-Tage-Soak-Nachweis & Live-Readiness-Gate
pquant mcp                                     # Nativen STDIO-MCP-Server starten
pquant health                                  # 100 % schreibgeschützter System-Health-Check
```

<details>
<summary><strong>⚡ Aufklappen: Windows-Autostart · Makefile · Docker · Vault / Sandbox / Domain-Proxy</strong></summary>

#### Windows-Autostart (PowerShell-Vorlage)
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

#### Vault, Agenten, Plugin-Sandbox & Kanal-Diagnose
```bash
pquant vault --action status         # PrismVault-Siegelstatus & HMAC-Audit-Kette prüfen
pquant vault --action seal           # Vault versiegeln, RAM-Schlüssel nullen & Paper-Modus erzwingen
pquant kill && pquant resume         # Globalen KILL_SWITCH aktivieren / freigeben
pquant agent init --client all       # MCP-Konfigurationen & SKILL.md für alle 13 lokalen KI-Clients exportieren
pquant plugin audit                  # Plugin-Berechtigungsmanifeste auditieren
pquant plugin sandbox --path plugins/example_volatility_guard --method health
pquant channel-doctor                # Kanalweise Direkt-/Proxy-Konnektivitätsprüfung (--json)
pquant release-audit                 # Pre-Release-Prüfung auf private Daten, Gewichte & Schlüssel
```

#### Domain-basiertes Proxy-Routing (Optional)
```powershell
$env:PRISMQUANT_PROXY_RULES = "api.schwabapi.com=direct;*.binance.com=proxy;*.yahoo.com=proxy"
# Oder in .runtime/proxy_rules.json schreiben: {"rules": ["api.schwabapi.com=direct", "*.binance.com=proxy"]}
```

</details>

---

## Eigenes Alpha entwickeln: Zwei Tracks in der Werft

PrismQuant veröffentlicht die **Werft** als Open Source – keine magische Parameterdatei, die binnen einer Woche überfüllt und wertlos wird. Ob Sie mit Ihrem lokalen KI-Coding-Agenten schnell iterieren oder deterministische Engines von Grund auf selbst entwickeln möchten, folgen Sie einfach einem der beiden Tracks unten – **private Plugins unter `.prismquant/plugins/` werden standardmäßig per `.gitignore` ausgeschlossen, sodass Sie nahtlos mit Upstream-Updates mitgehen und zugleich 100 % Ihrer proprietären Strategiefingerabdrücke privat halten.**

### Track A · Unabhängige Trader & Rapid Prototyping (5-stufiges lokales KI-Agenten-Co-Piloting)

Anstatt ein LLM Live-`BUY/SELL`-Orders halluzinieren zu lassen, dreht PrismQuant den Workflow um: **Ihr lokaler KI-Coding-Agent schreibt deterministische Mathematik-Plugins, während die PIT-Sperren, die Subprozess-Sandbox und die Paper-Soak-Gates von PrismQuant überangepasste Ideen gnadenlos stresstesten und aussortieren.**

1. **Lokalen KI-Coding-Agenten anbinden (Null Live-Order-Berechtigung)**:
   ```bash
   # Native STDIO-MCP-Konfiguration + SKILL.md für alle 13 lokalen KI-Clients (Claude Code, Cursor, Codex, Antigravity, OpenCode, OpenClaw, Hermes, Pi, DeepSeek Harness, ZCode, WorkBuddy, Qoder & Kimi Code) exportieren
   pquant agent init --client all
   ```
2. **Invasionsfreies Strategie- oder Risiko-Plugin generieren** (niemals Core-Engine-Dateien forken oder patchen):
   ```bash
   # Öffentlich unter plugins/ teilen oder privat unter .prismquant/plugins/ ablegen (git-ignored)
   pquant plugin scaffold my_cta_alpha --kind strategy_operator
   ```
3. **Diesen Co-Piloting-Prompt direkt in Ihren lokalen KI-Agenten kopieren**:
   > *„Lies `docs/PLUGIN_SDK.md`, `quant_system/research_os/cta_engine.py` und `plugins/example_volatility_guard/`. Implementiere unter `.prismquant/plugins/my_cta_alpha/` einen strikt kausalen Multi-Horizon-Momentum- + Funding-Rate-CTA-Operator ohne Lookahead, füge `pytest`-Unit-Tests hinzu, führe `pquant backtest` und `pquant plugin sandbox` aus und berichte Out-of-Sample-Sharpe, Max Drawdown, Turnover-Drag sowie Overfitting-Diagnostik.“*
   - Tipp: Sie können Rohideen auch in Sekunden in **Lumen OS 1.5 → Factor Lab** mithilfe `eval`-freier AST-Formeln (0–100-Kompass + Kollinearitätsmatrix) vorsondieren, bevor Sie Gewinner in ein Plugin kapseln.
4. **Die drei Qualitäts-Gates der Werft durchlaufen**:
   ```bash
   pquant backtest --mode cta --market crypto --interval 1h --limit 2000   # Blinder 80/20-OOS-Split + realistische Friktion
   pquant plugin audit                                                    # Least-Privilege-Manifest-Prüfung
   pquant plugin sandbox --path plugins/my_cta_alpha --method health      # Subprozess-Isolationsprüfung
   ```
5. **Shadow Paper Track → 30–90 Tage Paper Soak → Go-Live-Gate**:
   Überführen Sie überzeugende Rezepte in den **Forward Shadow Paper Track** in Lumen OS, um Live-Slippage gegen den Backtest (Reality Gap) zu messen, absolvieren Sie 30–90 Tage Paper Soak und bestehen Sie `pquant soak status && pquant go-live check`, bevor Sie echtes Kapital riskieren.

### Track B · Quantitative Researcher & Systems Engineers (Kernel-Erweiterung auf Code-Ebene)

Entwickelt für Ingenieure, die deterministische Alpha-Engines, eigene Risiko-Overlays, Mikrostruktur-Simulatoren und eigenständige Plugin-Pakete schreiben (vollständige Protokollspezifikation in [`docs/PLUGIN_SDK.md`](docs/PLUGIN_SDK.md)):

1. **`PrismPlugin` über 6 Mikrokernel-Erweiterungspunkte implementieren (Hot-Reload & `pip`-Entry-Points)**
   - Sechs `PluginKind`-Protokolle: `strategy_operator` (Alpha/Gewichtung), `risk_hook` (ausschließlich monotone Verschärfung – `size_scale ∈ [0.0, 1.0]`, physisch unfähig, `KILL_SWITCH` zu umgehen), `agent_channel` (eigene schreibgeschützte MCP-Tools), `data_feed`, `venue_adapter` und `compute_backend`.
   ```python
   # plugins/my_cta_alpha/plugin.py (oder privat .prismquant/plugins/my_cta_alpha/plugin.py)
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
           # Strikt kausal: ausschließlich auf abgeschlossenen historischen Bars in `context` operieren
           return {"ok": True, "plugin_id": self.manifest.plugin_id, "signals": {...}}

       def evaluate_risk(self, intent: dict) -> RiskHookDecision:
           # RISK_HOOK erzwingt size_scale in [0.0, 1.0] (nur verschärfen oder ablehnen)
           return RiskHookDecision(action="TIGHTEN", reason="VOL_SPIKE", size_scale=0.6)

   def register_plugins(registry) -> None:
       registry.register(MyCtaOperator())
   ```
   - Verteilen Sie proprietäre oder Community-Erweiterungen als eigenständige Python-Pakete über `[project.entry-points."prismquant.plugins"]` in Ihrer eigenen `pyproject.toml`.
2. **Core-Registries, Read-Only-Risiko-Overlays & Queue-Mikrostruktur-Simulation erweitern**
   - **US-Aktien**: Registrieren Sie rein kausale `target_fn(bars, held) -> dict[str, float]`-Strategien in [`quant_system/strategy/registry.py`](quant_system/strategy/registry.py) (`StrategySpec`) oder komponieren Sie schreibgeschützte mathematische Risikoventile nach dem Vorbild von [`quant_system/strategy/lab_risk_overlay.py`](quant_system/strategy/lab_risk_overlay.py) (RMT Fisher-Rao / 10D-Mannigfaltigkeit / OPRA GEX & SEC 8-K / Chronos Cascade Guard);
   - **Krypto- & MFT-Research**: Binden Sie direkt an [`cta_engine.py`](quant_system/research_os/cta_engine.py) × [`ConvexityExecutionFSM`](quant_system/prism_core/alpha_x/execution_fsm.py) an und stresstesten Sie Latenzsensitivität sowie Maker-Queue-Fills über [`queue_sim.py`](quant_system/prism_core/alpha_x/queue_sim.py) (strikte Price-Time-Priority) + [`two_stage_sim.py`](quant_system/research_os/two_stage_sim.py).
3. **Verbindliche Engineering- & Statistik-CI-Pipeline**
   ```bash
   python scripts/check_module_contracts.py                               # 216-Module-AST-Schichtvertrag (25 Subpakete, 725 Kanten, 0 Verstöße)
   ruff check --select F,E9 quant_system prismquant tests examples        # Null fatale statische Defekte
   pytest -q -m "not slow" tests/quant_system/                            # 1,099 automatisierte Tests (161 Testdateien)
   pquant plugin audit && pquant release-audit                            # Least-Privilege- + Anti-Leak-Prüfung
   ```

---

## Engineering-Philosophie & Open-Source-Grenzen

### 1. Warum unabhängige Quants auf Pure-Math CTA + Read-Only-LLM setzen sollten (nicht auf „KI-Trading-Bots“)

GitHub ist voller „Autonomous AI Quant“-Dashboards, die kostenlose Tageskerzen an ein LLM verfüttern, vier rollenspielende „Analysten-Agenten“ in Prosa debattieren lassen und am Ende `BUY` oder `SELL` abstimmen. Jeder, der jemals echte Slippage gehandelt hat, weiß, warum das Spielzeug ist:

- **LLMs sagen Tokens voraus, keine nicht-stationären Renditeverteilungen**: Ändern Sie einen Seed oder zwei Prompt-Zeilen, und dieselben Kerzen kippen von Long auf Short – ein seriöses Backtesting ist unmöglich.
- **Multi-Agenten-Debatten verstärken korreliertes Rauschen (`r ≈ 0.95`)**: Das Verbrennen von API-Tokens und 15 Sekunden Latenz erzeugt keinen unabhängigen statistischen Vorteil.
- **Risikokontrolle per Freitext scheitert im Flash-Crash**: Wenn ein Markt in 15 Sekunden um 8 % fällt, müssen deterministische Zustandsmaschinen und serverseitige Stops in Millisekunden auslösen – und nicht auf einen streamenden Absatz warten.
- **Reibungsfreie Backtests verschleiern die Realität**: Wer Spreads, Queue-Priorität, Market Impact und Funding-Carry ignoriert, verwandelt Verlustideen in trügerische 45-Grad-Kapitalkurven.

Einzelpersonen können HFT-Firmen bei Co-Location-FPGAs oder millionenteuren Satellitendaten nicht überbieten. Die tragfähige Architektur für unabhängige Quants lautet: **Pure-Math Multi-Asset CTA für das Exposure, deterministische Zustandsmaschinen für das Überleben und schreibgeschützte LLMs als Hebel für das Research**.

### 2. Unser öffentlicher Strategiefriedhof: 35 Strategien bei Tageslicht verworfen

Die meisten Quant-Repositories löschen gescheiterte Experimente und polieren eine einzelne Kurve für GitHub-Sterne. Wir veröffentlichen unser Falsifikationsarchiv ungeschminkt:

- [`quant_system/data/pit_guard.py`](quant_system/data/pit_guard.py) verriegelt den DuckDB-Loader physisch auf `<= 2024-12-31`; jeder Zugriffsversuch auf versiegelte Holdout-Daten ab `2025+` wirft sofort einen Fehler.
- [`docs/research/STRATEGY_LIBRARY.md`](docs/research/STRATEGY_LIBRARY.md) und [`falsification_ledger.json`](docs/research/falsification_ledger.json) dokumentieren 7,974 Zeilen vorregistrierter Experimente über Momentum, SEC-PIT-Fundamentaldaten, 9 Runden strikt bereinigten kausalen ML, 1.76M Form-4-Meldungen und 6 Optionsstrategien. Nach 6 statistischen Prüfgates und Deflated-Sharpe-Ratio-(DSR)-Strafen überlebten **0/35 Strategien** (0 von 35).
- Über 24 MB aufgezeichneter Polymarket-L2-Orderbücher und 659 reale Abrechnungen haben wir nachgewiesen, dass die virale „Binance-Spot-vs.-5-Minuten-Prognosemarkt-Arbitrage“ eine negative Gewinnerwartung hat (die 60s-Chainlink-TWAP-Abrechnung erzeugt bereits vor dynamischen Gebühren und Adverse Selection eine Einzelpunkt-Fehlbepreisungsrate von `8.74%`), und die Strategie auf Slow-Event-Market-Making sowie Options-Volatilitätsflächen umgestellt.

### 3. Open-Source-Grenze: Wir veröffentlichen die Werft, niemals die Fingerabdrücke

Unabhängiger systematischer Handel ist jahrelanges Handwerk. PrismQuant zieht eine dauerhafte Trennlinie:

- **Open Source**: Der vollständige Local-First-Engineering-Stack, die Lumen OS Research Workbench, das DuckDB-Warehouse-Framework, das generische mathematische Gerüst von Pure-Math CTA × Alpha-X, das unabhängige Trading-Terminal, PrismVault, die Plugin-Sandbox, der MCP-Server sowie alle Anti-Lookahead-Sperren.
- **Dauerhaft privat (niemals veröffentlicht)**: **Private Modell-Fingerabdrücke, persönliche Trainingsprotokolle und Gewichtungs-Checkpoints sowie produktive Live-Strategie- und Parameter-Fingerabdrücke.**

Ein öffentliches GitHub-Repo mit schlüsselfertigen Live-Parameter-Fingerabdrücken kann nicht überleben – Crowding und Adverse Selection würden jeden Edge binnen Tagen zerstören. Wir stellen die Werft als Open Source bereit, damit Sie Ihr eigenes privates Alpha bauen, falsifizieren und weiterentwickeln können.

**Unabhängiges Quant-Trading ist ein mehrjähriger Marathon, kein Wochenendsprint.** Das „Training“ einer belastbaren persönlichen Pure-Math-CTA-Strategie bedeutet niemals drei Stunden GPU-Fitting gefolgt von sofortigem Live-Handel – eine krisenfeste persönliche CTA benötigt typischerweise **6–18 Monate (oft 1–2 Jahre)** disziplinierter Out-of-Sample-Iteration über echte Marktregime hinweg:

| Phase | Realistischer Zeitbedarf | Was wirklich passiert (und warum Abkürzungen scheitern) |
| :--- | :--- | :--- |
| **Phase 1 · Infrastruktur & saubere PIT-Daten** | **2–4 Wochen** *(durch PrismQuant auf ~1 Tag verkürzt)* | Aufbau leckagefreier Datenlager, realistischer Gebühren-/Slippage-/Funding-Buchhaltung, Tresore und Kill-Switches |
| **Phase 2 · Hypothesen-Falsifikation & Blind-OOS** | **1–3 Monate** | Stresstests über gesperrte 80/20-Splits und Walk-Forward-Folds – über 90 % schöner Backtests scheitern hier |
| **Phase 3 · Forward-Paper-Soak & Reality Gap** | **3–6 Monate** | 24/7-Paper- & Shadow-Betrieb über Trend-, Seitwärts- und Crash-Regime zum Abgleich realer Slippage gegen Simulation |
| **Phase 4 · Mikro-Kapital-Live-Nachtraining** | **6–12+ Monate** | Minimaler Echtgeldeinsatz (`$100–$1,000`) unter realer Order-Queue, Funding-Shifts und Regimewechseln – behutsam kalibrieren, bevor skaliert wird |

PrismQuant spart Ihnen Monate an Infrastruktur-Boilerplate und versteckten Ausführungsfehlern – doch **die reale Zeit und Disziplin zum Beweis echten Out-of-Sample-Alphas kann kein Code für Sie überspringen.**

### 4. Warum wir niemals chinesische A-Aktien oder Hongkong-Aktien unterstützen

**PrismQuant unterstützt weder chinesische A-Aktien noch Hongkong-Aktien, plant keinerlei Anpassung und rät Nutzern ausdrücklich davon ab, selbstständig A-Aktien-Broker-Adapter einzubinden.** Sieben strukturelle Hürden benachteiligen unabhängige Desktop-Quants dort systematisch:

| Strukturelle Hürde | Auswirkung auf unabhängigen systematischen Handel |
| :--- | :--- |
| **`T+1`-Abwicklungssperre** | Ein fehlgeschlagener Intraday-Einstieg lässt sich erst am nächsten Handelstag glattstellen und erzwingt blindes Overnight-Gap-Risiko |
| **Tägliche Kurslimit-Schwarze-Löcher** | Limit-Down-Warteschlangen drücken die Stop-Loss-Ausführungswahrscheinlichkeit auf `0%` und entkräften kontinuierliche VaR- und Drawdown-Modelle |
| **Asymmetrische Leerverkäufe** | Wertpapierleihe für Privatanleger ist knapp, teuer und unterliegt plötzlichen Regulierungsstopps – marktneutrale Long/Short-Konstruktionen brechen zusammen |
| **Extrem schwer fassbares & kurzlebiges Momentum** | A-Aktien-Momentum-Faktoren sind durch spekulatives Limit-Up-Chasing, plötzliche Politikmeldungen und abrupte Sektorrotation extrem verrauscht, kaum sauber zu extrahieren und verfallen nach kürzester Halbwertszeit |
| **Kapitalfalle für Kleinanleger (< 2 Mio. RMB / ~280 Tsd. USD)** | Ohne Großkapital (≥ 2 Mio. RMB) führen Terminal-Hürden, Transaktionskosten, fehlende Absicherung und Co-Location-Hedgefonds dazu, dass Retail-Quant in A-Aktien praktisch Kapital an Gegenparteien verschenkt |
| **Geschlossene Terminals & Co-Location-Wettrüsten** | Proprietäre Windows-Terminals mit hohen Mindestanforderungen (QMT/Ptrade) und Storno-Limits gegen börsennahe institutionelle FPGA-Queues |
| **Hongkonger Stempelsteuer & dünne Mid-Caps** | Beidseitige Stempelsteuer, Abgaben und Board-Lots drücken die meisten mittel- bis hochfrequenten Retail-Erwartungswerte schon vor Slippage ins Minus |

PrismQuant konzentriert 100 % seiner Entwicklungsarbeit auf globale Märkte mit offenen APIs, `T+0`-Abwicklung und zweiseitiger Handelbarkeit, in denen unabhängige Entwickler faire Wettbewerbsbedingungen vorfinden: **US-Aktien, 24/7 Krypto-Derivate und On-Chain-Prognosemärkte**.

---

## Ehrliche Reifegrad-Offenlegung

- **Einsatzbereit für Research & Paper-Trading**: PIT-Anti-Lookahead-Loader + prozessweiter Air-Gap-Guard, H1–H35-Falsifikationsregister (`0/35` bestanden), **Lumen OS 1.5**-Workbench (**EDFS** + Dual-Loop-Autonomes LLM-Research, Gârleanu & Pedersen 2013 + Man AHL 2015 Quant-Kerne) + DuckDB L2/L3-Warehouse (plattformorientierte offizielle Daten über 4 US-Broker & primäre Krypto-Börsen; Binance HTTP 451 Auto-Fallback auf OKX), Dual-Markt-Paper-Engines (**Pure-Math CTA × Alpha-X v3**) + **5 Kernstrategien** + Custom `.py` 6-Gate-AST-Sandbox-Plugins (9 akademische Baselines eingeklappt), **9 Zero-Build-JS-Module (1.712.375 B)** mit **8 Sprachen (1.124 DOM-i18n-Schlüssel)** in Web & **42 CLI-Unterbefehlen**, PrismVault Zero-Trust-Tresor, M2-Subprozess-Plugin-Sandbox (`plugin_sandbox.py`) + EDFS-OS-Evaluator-Sandbox (`edfs/sandbox.py`: Windows AppContainer/Job-Object & POSIX, Null `pickle`, striktes JSON-IPC), nativer MCP-Server + **13 lokale KI-Clients**, M1-Supervisor / M3-Soak- & Go-Live-Gate, **216 verwaltete Python-Module (25 Subpakete, 725 Kanten, 0 Verstöße)** sowie **1,099 automatisierte Tests (161 Testdateien)**.
- **Live-Ausführungspfade (Experimentell, standardmäßig deaktiviert)**: Sämtliches Live-Order-Routing bleibt standardmäßig abgeschaltet hinter der v0.35.0-Sicherheitshärtung (echter `KILL_SWITCH` über 7 Krypto-Perp-Börsen storniert offene Einstiege unter Erhalt von `reduceOnly`-Stops; deterministische `client_order_id` Write-Ahead + Timeout-Abgleich; hartes globales Hebellimit `<= 30x` mit dauerhafter Sperre von `40x`/`125x` selbst in der Sandbox; TradFi `<= 10x`/außerhalb RTH `<= 3x`; US-`LiveBroker` mit fsync-Write-Ahead-Intents, Concurrency-Generation-Schutz, Confirmed-Fill-Settlement, schützender `SELL`-Ausnahme & unabhängigem `<= 1s`-Kill-Monitor). Betreiben Sie Paper-Forward-Tests kontinuierlich über **30–90 Tage** (`pquant soak status`), prüfen Sie realisierte Slippage sowie Drawdowns und bestehen Sie `pquant go-live check`, bevor Sie echtes Kapital riskieren.
- **Bekannte Grenzen & ehrliche Börsen-Verifizierungsstufen (v0.35.0)**: (1) **Tier 1 (Maintainer Live-Verifiziert)**: **Charles Schwab**, **Binance** und **Bybit** wurden vom Maintainer direkt auf echten Konten live verifiziert. **Tier 2 (Experimentell · Nur Mock-/Paper-getestet)**: **OKX**, **IBKR** und **Polymarket CLOB Live-Routing** implementieren die offiziellen Protokolle und bestehen gegnerische Unit-Tests, wurden aber **noch nicht vom Maintainer mit echtem Live-Kapital verifiziert** – bitte zuerst im Paper-Modus oder mit Kleinstbeträgen testen und Abweichungen über GitHub Issues melden. **Tier 3 (Code-gesperrt auf Paper/Read-Only)**: Bitget bleibt für Live-Freischaltung gesperrt, da Auszahlungsberechtigungen nicht remote verifizierbar sind; Gate.io / KuCoin-Live-Einstiege bleiben ohne börsenseitige Stops deaktiviert; Hyperliquid ist schreibgeschützt; Alpaca / Tradier sind standardmäßig nur auf Paper/Sandbox-Client-Ebene angebunden. (2) Der schreibgeschützte private Binance-User-Data-WS sowie der periodische Abgleich zwischen Börsen- und Lokalpositionen sind implementiert und standardmäßig deaktiviert (platzieren niemals Orders). (3) `deploy/cloud-executor/` liefert ausschließlich Deployment-Vorlagen und signiertes Control-Plane-Scaffolding; ein Cloud-Daemon ist nicht enthalten. (4) Ohne echte DuckDB-Warehouse-Daten fällt Lumen OS auf synthetische Demodaten zurück, wobei Champion-Promotion und Live-Vorschläge gesperrt sind. (5) Workspace-Plugins unter `.prismquant/plugins/` werden niemals automatisch ausgeführt, solange `PRISMQUANT_TRUST_USER_PLUGINS=1` nicht explizit gesetzt ist; Custom `.py`-Strategien unter `runtime/user_strategies/` müssen die 6-stufige AST-Sicherheits- & Anti-Lookahead-Prüfung bestehen und starten standardmäßig als `paper_only`; bei aktiviertem lokalem Admin-Login ist auch `/evidence` geschützt.

---

## Dokumentation

- **Kernhandbücher (v0.35.0 · EN / ZH)**: [Asset Inventory (`docs/ASSET_INVENTORY.md`)](docs/ASSET_INVENTORY.md) · [Quick Start (`docs/QUICK_START.md`)](docs/QUICK_START.md) · [Data Specification (`docs/DATA_SPECIFICATION.md`)](docs/DATA_SPECIFICATION.md) · [Agent Integration (`docs/AGENT_INTEGRATION.md`)](docs/AGENT_INTEGRATION.md) · [Disclaimer (`docs/DISCLAIMER.md`)](docs/DISCLAIMER.md) · [Data Sources (`docs/DATA_SOURCES.md`)](docs/DATA_SOURCES.md)

- [Architektur-Whitepaper (`ARCHITECTURE.md`)](ARCHITECTURE.md) · [Industrial Quant Blueprint (`docs/INDUSTRIAL_QUANT_BLUEPRINT.md`)](docs/INDUSTRIAL_QUANT_BLUEPRINT.md)
- [Sicherheit & PrismVault (`SECURITY.md`)](SECURITY.md) · [Plugin-SDK (`docs/PLUGIN_SDK.md`)](docs/PLUGIN_SDK.md) · [Plugin-Sandbox (`docs/SANDBOX.md`)](docs/SANDBOX.md) · [Plugin-Berechtigungen (`docs/PLUGIN_SECURITY.md`)](docs/PLUGIN_SECURITY.md) · [Modul-Schichtverträge (`docs/MODULE_CONTRACTS.md`)](docs/MODULE_CONTRACTS.md)
- [Aussagen & Nachweise (`docs/CLAIMS.md`)](docs/CLAIMS.md) · [Ausführungsrealismus (`docs/EXECUTION_REALISM.md`)](docs/EXECUTION_REALISM.md) · [Release-Signierung (`docs/RELEASE_SIGNING.md`)](docs/RELEASE_SIGNING.md) · [Go-Live-Runbook (`docs/GO_LIVE_RUNBOOK.md`)](docs/GO_LIVE_RUNBOOK.md)
- [Einsteiger-Tutorial (`docs/BEGINNER_TUTORIAL_EN.md`)](docs/BEGINNER_TUTORIAL_EN.md) · [Live-Trading-Handbuch (`docs/LIVE_TRADING_MANUAL_EN.md`)](docs/LIVE_TRADING_MANUAL_EN.md) · [CLI-Spickzettel (`docs/commands/COMMANDS_EN.txt`)](docs/commands/COMMANDS_EN.txt) · [Benutzerhandbuch (`docs/USER_MANUAL.md`)](docs/USER_MANUAL.md)
- [H1–H35-Falsifikationsarchiv (`docs/research/STRATEGY_LIBRARY.md`)](docs/research/STRATEGY_LIBRARY.md) · [Maschinenlesbares Register (`falsification_ledger.json`)](docs/research/falsification_ledger.json)
- [Mitwirken (`CONTRIBUTING.md`)](CONTRIBUTING.md) · [Apache-2.0-Lizenz (`LICENSE`)](LICENSE)

---

> **Haftungsausschluss**: PrismQuant dient ausschließlich der quantitativen Finanzforschung, der Software-Engineering-Ausbildung und der Paper-Simulation. Nichts in diesem Repository stellt eine Anlageberatung oder Gewinngarantie dar. Finanzmärkte bergen erhebliche Kapitalverlustrisiken; jeder Live-Einsatz erfolgt vollständig auf eigenes Risiko des Betreibers.
