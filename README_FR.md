<div align="center">

<p>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/banner_dark.svg" />
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/banner_light.svg" />
    <img src="docs/assets/banner_light.svg" width="100%" alt="PrismQuant · Lumen OS 2.0" />
  </picture>
</p>

# PrismQuant · Lumen OS 2.0

### Système d'exploitation Open Source local-first de recherche quantitative et d'exécution

**Un projet [PRISM Studio](https://github.com/prismquant-studio) · Propulsé par Lumen OS 2.0 (`v0.40.0`) · Infrastructure de recherche et d'exécution de niveau institutionnel conçue pour les traders indépendants**

[English](README.md) · [简体中文](README_ZH_CN.md) · [繁體中文](README_ZH_TW.md) · [日本語](README_JA.md) · [한국어](README_KO.md) · [Deutsch](README_DE.md) · **Français** · [Español](README_ES.md)

[![License: Apache-2.0](https://img.shields.io/badge/License-Apache--2.0-2563EB.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg?logo=python&logoColor=white)](pyproject.toml)
[![Windows 11 Desktop: v0.40.0 Preview](https://img.shields.io/badge/Windows%2011%20Desktop-v0.40.0%20Preview%20(.exe)-0078D4.svg?logo=windows11&logoColor=white)](https://github.com/Alan-su712/PrismQuant/releases/tag/v0.40.0)
[![Lumen OS 2.0: Pure-Math CTA × Alpha-X v3](https://img.shields.io/badge/Lumen%20OS%202.0-Pure--Math%20CTA%20%C3%97%20Alpha--X%20v3-0A9EDC.svg)](ARCHITECTURE.md)
[![i18n: 8 Languages Web & CLI](https://img.shields.io/badge/i18n-8%20Languages%20(Web%20%26%20CLI)-6366F1.svg)](docs/BEGINNER_TUTORIAL_EN.md)
[![LLM Agents: MCP + 13 Clients](https://img.shields.io/badge/LLM%20Agents-MCP%20%C2%B7%2013%20Clients-7C3AED.svg)](ARCHITECTURE.md)
[![Local-First: PrismVault](https://img.shields.io/badge/Local--First-PrismVault-10B981.svg)](SECURITY.md)
[![Markets: US Equities · Crypto · Prediction](https://img.shields.io/badge/Markets-US%20Equities%20%C2%B7%20Crypto%20%C2%B7%20Prediction-F59E0B.svg)](ARCHITECTURE.md)

[Présentation](#présentation-de-prismquant) · [Architecture](#architecture-système) · [Fonctionnalités clés](#fonctionnalités-clés) · [Démarrage rapide](#démarrage-rapide) · [Construire votre propre Alpha](#construire-votre-propre-alpha--deux-voies-dans-le-chantier-naval) · [Philosophie et lignes rouges](#philosophie-technique-et-lignes-rouges-open-source) · [Maturité du projet](#transparence-sur-la-maturité-du-projet) · [Documentation](#documentation)


<p>
  <a href="docs/CLAIMS.md">
    <img src="docs/assets/evidence_falsification_card.svg" width="100%" alt="PrismQuant — Registre de preuves et falsification 0/35" />
  </a>
</p>
</div>

> [!IMPORTANT]
> **Nouveautés v0.40.0 · Lumen OS 2.0 (PyPI `prismquant-os`)** : Lancement de la **Preview publique Windows 11 Native Desktop** (`.NET 10 + Avalonia 11 + Skia 120fps`, installateur standard Inno Setup autonome [`PrismQuant-Setup-v0.40.0-Preview-win-x64.exe`](https://github.com/Alan-su712/PrismQuant/releases/tag/v0.40.0) sans prérequis .NET + archive portable ZIP), **6 API mid-office institutionnelles (`routes_institutional.py`)** avec approbation humaine Shadow-to-Live, **12 courtiers/places (dont Moomoo)**, **Marchés prédictifs Phase 9**, **EDFS + garde-fou air-gap 2025+ + sandbox OS**, et **230 modules Python gouvernés (25 sous-paquets, 771 arêtes, 0 violation), 9 modules JS Web zero-build (`1,502,011 o` LF), 42 sous-commandes CLI, 13 clients MCP locaux & 1,282 tests automatisés (188 fichiers)** (voir [CHANGELOG.md](CHANGELOG.md) & [desktop-win/README.md](desktop-win/README.md)).

| Windows 11 Desktop Preview · Overview & 12-Sector Heatmap | Windows 11 Desktop Preview · Skia K-Line & Order Ticket |
| :---: | :---: |
| <img src="docs/assets/preview_v040_desktop_overview.png" alt="PrismQuant v0.40.0 Preview Windows 11 Desktop Overview" width="100%" /> | <img src="docs/assets/preview_v040_desktop_trade.png" alt="PrismQuant v0.40.0 Preview Windows 11 Trading Terminal" width="100%" /> |
| **Lumen Mission Wall · Tri-Market Resonance** | **Research OS · DuckDB Cross-Section & Rolling IC** |
| <img src="docs/assets/preview_v040_desktop_mission.png" alt="PrismQuant v0.40.0 Preview Windows 11 Mission Wall" width="100%" /> | <img src="docs/assets/preview_v040_desktop_research.png" alt="PrismQuant v0.40.0 Preview Windows 11 Research OS" width="100%" /> |

---

## Présentation de PrismQuant

**PrismQuant** est un **système d'exploitation Open Source local-first et auto-hébergé dédié à la recherche quantitative et à l'exécution systématique**, fonctionnant intégralement sur votre propre machine.

Il réunit les cinq piliers du trading systématique au sein d'une pile d'ingénierie locale cohérente : un **entrepôt de données enrichies DuckDB L2/L3**, l'**atelier de recherche en 5 modules Lumen OS**, un **moteur d'exécution convexe Pure-Math Multi-Asset CTA × Alpha-X**, un **terminal de trading indépendant multi-places**, ainsi que le **coffre-fort de secrets Zero-Trust PrismVault accompagné d'une interface MCP native pour agents de codage IA**. Vos données, votre code de stratégie, vos clés API et votre état d'exécution ne quittent jamais votre poste — aucune conservation dans le cloud, aucun paywall VIP et aucun théâtre de « bot de trading IA » boîte noire.

| Pilier | Ce que fournit PrismQuant |
| :--- | :--- |
| **Marchés** | Actions & ETF US platform-first (Schwab / IBKR / Alpaca / Tradier ; Yahoo en secours uniquement), perpétuels crypto 24/7 (Binance / Bybit / OKX / Bitget / Gate.io / KuCoin / Hyperliquid ; bascule auto Binance HTTP 451 vers OKX), marchés de prédiction on-chain (Polymarket Route A) |
| **Décision × Exécution** | **Pure-Math CTA × Alpha-X v3** (tendance souple multi-horizons `1h/4h/1d` + momentum transversal + rééquilibrage dynamique fermé **Gârleanu & Pedersen (2013)** + courbe en cloche **Man AHL (2015)** + Funding/OI réels Bybit/OKX + QP Ledoit-Wolf + ciblage de volatilité) × **`ConvexityExecutionFSM`** (entrée Maker 0.02% + stops ATR côté serveur + pyramidage à `+1.80R` après breakeven + verrouillage suiveur) + **5 stratégies cœur** & plugins `.py` en sandbox AST à 6 portes (9 références académiques repliées) |
| **OS de recherche** | **Lumen OS 1.5** : entrepôt local DuckDB L2/L3, **EDFS** + **recherche LLM autonome Dual-Loop** + garde-fou air-gap à l'échelle du processus, garde-fou Point-in-Time anti-lookahead, laboratoire de facteurs AST sécurisé, Footprint au tick, HMM à 4 états strictement causal, partition 80/20 OOS verrouillée et Walk-Forward multi-plis |
| **UI & CLI en 8 langues** | **9 modules JS zero-build (1 712 375 o)** avec bascule instantanée sans rechargement entre **8 langues (1 124 clés DOM i18n)** sur Web & **42 sous-commandes CLI**, thèmes Material You / Aurora Glass, assistant initial en 5 étapes et isolation stricte des places par onglet |
| **Sécurité & Opérations** | **PrismVault** (scrypt + AES-256-GCM + TOTP + chaîne HMAC), verrouillage admin local optionnel (protège aussi `/evidence`), sandbox plugins en sous-processus M2 (`plugin_sandbox.py`, audit hooks coopératifs) + **sandbox d'évaluateur EDFS niveau OS (`edfs/sandbox.py` : Windows AppContainer/Job Object & POSIX, zéro `pickle`, JSON IPC strict)**, `KILL_SWITCH` global (7 places perp crypto annulent les entrées ouvertes en préservant les stops `reduceOnly`), plafond strict `<= 30x` (`40x`/`125x` bloqués même en sandbox ; TradFi `<= 10x`/hors séance `<= 3x`), `LiveBroker` US avec fsync write-ahead & moniteur `<= 1s`, superviseur M1 et passerelle M3 |
| **Copilotage IA** | **Serveur MCP STDIO** natif (configuration en une commande pour **13 clients IA locaux** : `antigravity`, `claude-code`, `cursor`, `codex`, `opencode`, `openclaw`, `hermes`, `pi`, `deepseek-harness`, `zcode`, `workbuddy`, `qoder`, `kimi-code`) + répartiteur EDFS ; **les LLM disposent de zéro accès au routage d'ordres réels** |

---

## Architecture système

PrismQuant impose une isolation stricte entre les couches d'ingestion de données, de recherche, d'exécution mathématique déterministe, de sécurité Zero-Trust et d'outillage IA en lecture seule :

```mermaid
flowchart TB
    subgraph L1["1. Ingestion Platform-First & Entrepôt DuckDB (Verrouillé PIT)"]
        direction LR
        D1["Actions US (Platform-First)<br/>Schwab · IBKR · Alpaca · Tradier<br/>Yahoo en secours uniquement"]:::data
        D2["Crypto Spot & Perps (Platform-First)<br/>Binance · Bybit · OKX<br/>HTTP 451 -> OKX · Vision secours"]:::data
        D3["Prédiction & Volatilité<br/>Polymarket L2 CLOB<br/>Surface d'options Deribit"]:::data
        W[("Entrepôt local DuckDB L2/L3<br/>pit_guard.py · corporate_actions")]:::store
        D1 --> W
        D2 --> W
        D3 --> W
    end

    subgraph L2["2. Atelier Lumen OS 1.5 & Sandbox Air-Gap EDFS (80/20 OOS)"]
        direction LR
        R1["Transversal & Footprint<br/>Course 6 facteurs · Tick Footprint"]:::research
        R2["Factor Lab 4D & HMM Causal<br/>Sandbox AST · Filtre 4 états"]:::research
        R3["Noyaux académiques<br/>GP-2013 · Man AHL · Stage A/B"]:::research
        R4["Sandbox OS EDFS (Évaluateurs)<br/>permanent_ctx · AppContainer/POSIX<br/>Zéro Pickle JSON · DSR & HAC"]:::guard
    end

    subgraph L3["3. Cœur déterministe tri-domaine & Exécution réelle"]
        direction LR
        CTA["TradFi Pure-Math CTA<br/>5 stratégies clés + .py 6 portes AST<br/>LiveBroker fsync WAL · _mutation_seq"]:::exec
        FSM["Crypto Alpha-X FSM (7 Perps)<br/>VPIN/Hawkes · CID déterministe<br/>ISOLATED · Plafond dur <=30x"]:::crypto
        PRED["Marchés prédictifs Route A<br/>Arb combinatoire · Calibration<br/>Garde CLOB 5 couches"]:::pred
    end

    subgraph L4["4. Sécurité Zero-Trust, Centre de Risque 6 Couches & Ops"]
        direction LR
        VAULT["PrismVault & Auth Admin<br/>DPAPI/AES-256-GCM · TOTP<br/>Protection /evidence 401"]:::guard
        SANDBOX["Sandbox Plugins M2 & Risque<br/>Audit Hooks coopératifs + plugin.json<br/>Centre de risque 3x2 dédié"]:::guard
        OPS["M1 Supervisor · M3 Go-Live<br/>KILL_SWITCH global (<=1s)<br/>Annule entrées · préserve reduceOnly/SELL"]:::guard
    end

    subgraph L5["5. Interfaces interactives & Copilotage IA en lecture seule"]
        direction LR
        WEB["Console Web :8770 & 42 CLI<br/>8 langues · M3 / Aurora<br/>K-Line verre & sélecteur date"]:::ctrl
        TERM["Terminal de trading dédié<br/>Schwab 23H · Carnet L2/L1<br/>Garde 4 couches -> LiveBroker"]:::ctrl
        MCP["STDIO MCP + Répartiteur EDFS<br/>13 clients IA locaux<br/>Zéro privilège d'ordres"]:::ctrl
    end

    W --> R1
    W --> R2
    W --> R3
    R1 & R2 & R3 --> R4
    R4 -->|"Recettes auditées 80/20"| CTA
    R4 -->|"Recettes auditées 80/20"| FSM
    L4 -.->|"Verrous Fail-Closed"| L3
    WEB & TERM <--> L3
    MCP -.->|"Audit / Recherche / Ops lecture seule"| L2

    classDef ctrl fill:#1e3a5f,stroke:#60a5fa,stroke-width:1.5px,color:#f8fafc
    classDef data fill:#134e4a,stroke:#2dd4bf,stroke-width:1.5px,color:#f8fafc
    classDef research fill:#1e3a4c,stroke:#38bdf8,stroke-width:1.5px,color:#f8fafc
    classDef exec fill:#3b2f63,stroke:#a78bfa,stroke-width:1.5px,color:#f8fafc
    classDef crypto fill:#432818,stroke:#fb923c,stroke-width:1.5px,color:#f8fafc
    classDef pred fill:#1f3b2c,stroke:#4ade80,stroke-width:1.5px,color:#f8fafc
    classDef guard fill:#5c1d24,stroke:#f87171,stroke-width:1.5px,color:#f8fafc
    classDef store fill:#1f2937,stroke:#94a3b8,stroke-width:1.5px,color:#f8fafc
```

**Quatre frontières de séparation non négociables :**
- **Les mathématiques décident de l'exposition** : `Pure-Math CTA` calcule les pondérations multi-actifs via le rétrécissement de covariance de Ledoit-Wolf et le ciblage de volatilité — déterministe, sans hallucination, reproductible à 100 %.
- **Les machines à états garantissent la survie** : `ConvexityExecutionFSM` applique stops fermes, marges de distance de liquidation, verrouillages au breakeven et pyramidage sans risque des positions gagnantes en quelques millisecondes — jamais par prose de LLM.
- **L'IA accélère la recherche en lecture seule** : les LLM et clients MCP auditent la dégradation OOS, analysent les dépôts réglementaires et exécutent des diagnostics — physiquement cloisonnés de l'exécution d'ordres en réel.
- **L'humain conserve l'arrêt d'urgence** : `PrismVault` + `KILL_SWITCH` global + confirmation d'ordre réel à 4 niveaux garantissent qu'une seule commande scelle les clés et arrête tout immédiatement.

---

## Fonctionnalités clés

### 1. Lumen OS : cinq laboratoires de recherche au-delà du « simple OHLCV »
- **Overview — Course transversale et momentum** : évalue 6 facteurs fondamentaux (`CSMOM`, `TSMOM`, `OFI-Mom`, `OI-FR`, `Resid-Mom`, `Micro-Pulse`) sur une partition verrouillée **80 % In-Sample / 20 % Out-of-Sample**, avec courbes d'équité par quintiles et RankIC glissant.
- **Features — Footprint au tick en temps réel & filtrage sans fuite** : agrège le flux taker réel et la durée de séjour des prix pour mesurer la migration de zone de valeur `VAL / POC / VAH` et l'absorption de balayages de stops ; impose `TimeSeriesSplit + Embargo + Fold-Only Standardization` pour l'importance par permutation OOS et les PDP.
- **Factor Lab — Sandbox de formules AST sécurisée** : évaluateur AST sans `eval` produisant une **boussole de résultats 0–100**, 8 métriques clés (dont `Neff t-stat` corrigé de l'autocorrélation), une matrice de colinéarité multi-facteurs (`|r| ≥ 0.70`) et des `Saved Runs` persistants.
- **Regime — HMM à 4 états strictement causal** : calibre les paramètres uniquement dans la fenêtre d'entraînement et exécute un filtrage avant pur $P(S_t \mid X_{1:t})$ sur **Trend Up / Trend Down / Range / High Vol** avec matrices de transition et attribution PnL conditionnelle au régime.
- **Strategy — Pont de risque à 3 niveaux & répartiteur autonome 24/7** : décompose la performance de `Tier 1 Signal brut → Tier 2 Pont de risque Ledoit-Wolf + QP + HMM → Tier 3 PnL net après frais, slippage d'impact de marché et portage de funding directionnel`, avec Walk-Forward multi-plis et promotion en un clic vers une piste isolée **Forward Shadow Paper Track**.

### 2. Moteurs multi-marchés & Terminal de trading indépendant
- **Terminal Web multi-onglets isolé (`http://127.0.0.1:8770/`)** : bascule instantanée sans rechargement en **8 langues** sur l'interface Web et le CLI (简体中文 / 繁體中文 / English / 日本語 / 한국어 / Deutsch / Français / Español), double thème blanc nacré et aurore sombre à flux lumineux dynamique bicouche, centre de notifications en verre dépoli authentique, panneau optique vitrine « About System », et isolation stricte par onglet selon la place (`?venue=schwab` côte à côte avec `?venue=binance`).
- **Actions américaines (TradFi · Platform-First & durcissement LiveBroker)** : données officielles platform-first sur 4 courtiers US (Schwab / IBKR / Alpaca / Tradier ; Yahoo en secours uniquement), **garde-fous horaires étendus 5×23**, durcissement v0.35.0 de `LiveBroker` (intentions fsync write-ahead, protection de génération concurrente, règlement sur exécution confirmée, exemption des `SELL` protecteurs, moniteur d'arrêt indépendant `<= 1s`, plafond TradFi `<= 10×`/hors séance `<= 3×`), plus **5 stratégies cœur** (`pure_math_cta`, `broad_quant_50`, `intraday_pulse`, `alpha_stock_swing`, etc.) et plugins `.py` personnalisés en sandbox AST à 6 portes (9 références académiques repliées).
- **Dérivés crypto 24/7 (Crypto Omni · durcissement live v0.35.0)** : ingestion officielle platform-first (Binance / Bybit V5 / OKX V5 en priorité avec **bascule automatique Binance HTTP 451 vers OKX**, `binance.vision` en secours uniquement) ; rééquilibrage dynamique fermé **Gârleanu & Pedersen (2013)** + courbe en cloche **Man AHL (2015)** ; graphiques TradingView Lightweight Charts ; durcissement live v0.35.0 sur 7 plateformes perp crypto (`KILL_SWITCH` annulant les entrées ouvertes tout en préservant les stops `reduceOnly`, `client_order_id` déterministe write-ahead + réconciliation des timeouts, plafond mondial strict `<= 30×` bloquant `40×`/`125×` même en sandbox), propulsé par le noyau WAL HLC `PrismChronos` à enregistrements fixes 64B.
- **Terminal de trading indépendant** : graphiques interactifs multi-unités de temps (SMA/EMA/BOLL/VWAP/MACD/RSI), recherche instantanée de symboles, flux WebSocket public Binance L2 `depth10` + `aggTrade`, cotations proxy L1 actions US avec `feed_source` explicite, et garde-fou réel à 4 niveaux (`KILL_SWITCH` + `PrismVault` + plafond par ordre + confirmation exacte du ticker).
- **Marchés de prédiction (Route A)** : reconstruit après avoir falsifié empiriquement l'arbitrage 5 minutes Binance-vs-Polymarket sur 659 marchés réels ; centré sur le pricing par surface d'options Deribit, la tenue de marché LP sans frais sur événements lents et l'arbitrage multi-jambes vérifié.

### 3. Sécurité Zero-Trust, Sandbox par sous-processus & Copilotage par agents IA
- **PrismVault & verrouillage admin local optionnel** : chiffrement local scrypt + AES-256-GCM des secrets, 2FA TOTP, chaîne d'audit HMAC inviolable, scellement automatique temporisé ou déverrouillage local permanent, et mise à zéro instantanée des clés en RAM ; lorsque l'authentification admin locale est activée, `/evidence` est également protégé.
- **Sandbox de plugins en sous-processus isolé (M2 · `plugin_sandbox.py`)** : isolation par sous-processus + hooks coopératifs CPython `sys.addaudithook` sous manifestes `plugin.json` à moindre privilège (explicitement pas une sandbox de niveau OS ; voir [`docs/SANDBOX.md`](docs/SANDBOX.md)).
- **Sandbox d'évaluateur EDFS de niveau OS (`quant_system/research_os/edfs/sandbox.py`)** : isolation Windows AppContainer / Job Object et groupes de processus POSIX multiplateforme (zéro `pickle`, JSON IPC strict) pour isoler les évaluateurs de recherche EDFS non fiables.
- **Serveur MCP STDIO natif + 13 clients IA locaux** : `pquant agent init --client all` configure les **13 clients IA** (`antigravity`, `claude-code`, `cursor`, `codex`, `opencode`, `openclaw`, `hermes`, `pi`, `deepseek-harness`, `zcode`, `workbuddy`, `qoder`, `kimi-code`) en une seule commande (mode Tier-0 lecture seule par défaut).

---

## Démarrage rapide

> 📋 **Aide-mémoire CLI texte brut prêt à copier-coller (trilingue)** :  
> [English (`COMMANDS_EN.txt`)](docs/commands/COMMANDS_EN.txt) · [简体中文 (`COMMANDS_ZH_CN.txt`)](docs/commands/COMMANDS_ZH_CN.txt) · [繁體中文 (`COMMANDS_ZH_TW.txt`)](docs/commands/COMMANDS_ZH_TW.txt)

### ⚡ Démo en 5 secondes sans clé API

Aucun compte courtier ni clé API requis. Vérifiez les opérateurs mathématiques, le garde-fou PIT anti-lookahead et le simulateur de file d'attente en 2 secondes (ou ouvrez [`examples/PrismQuant_Math_and_PIT_Quickstart.ipynb`](examples/PrismQuant_Math_and_PIT_Quickstart.ipynb)) :

```bash
git clone https://github.com/Alan-su712/PrismQuant.git
cd PrismQuant
python examples/quickstart_demo.py
```

### 🚀 Installation locale en 5 minutes (Python ≥ 3.11)

```bash
# Installer depuis PyPI (ou depuis les sources : git clone https://github.com/Alan-su712/PrismQuant.git && pip install -e .)
pip install prismquant-os

# 1. Alimenter l'entrepôt DuckDB local (démo hors ligne ou vraies barres 1h + Funding & OI Bybit/OKX)
pquant data init --demo --market all
# pquant data sync --market crypto --interval 1h --limit 2000
pquant data status

# 2. Lancer le Dashboard Web (8770) + moteurs paper bi-marchés sous supervision M1
pquant up --all-markets --port 8770

# 3. Ouvrir côte à côte des espaces isolés par place
#    Actions US : http://127.0.0.1:8770/?venue=schwab
#    Binance :    http://127.0.0.1:8770/?venue=binance
```

### Commandes quotidiennes d'exploitation, de backtest et de validation

```bash
pquant service status                          # Inspecter le dashboard + daemons paper bi-marchés
pquant service logs --name dashboard --tail 80 # Suivre les journaux du service
pquant service stop                            # Arrêter proprement la pile supervisée
pquant backtest --mode cta --market crypto --interval 1h --limit 2000  # Backtest CTA rapide en CLI
pquant reset-paper                             # Archiver les journaux & réinitialiser le paper à $10,000
pquant console --lang fr                       # CLI développeur interactif en 8 langues (zh-CN/zh-TW/en/ja/ko/de/fr/es)
pquant soak status && pquant go-live check     # Preuve de rodage 30 jours & contrôle de passage en réel
pquant mcp                                     # Démarrer le serveur MCP STDIO natif
pquant health                                  # Bilan de santé système 100 % lecture seule
```

<details>
<summary><strong>⚡ Déplier : Démarrage auto Windows · Makefile · Docker · Vault / Sandbox / Proxy par domaine</strong></summary>

#### Démarrage automatique Windows (modèle PowerShell)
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

#### Vault, agents, sandbox de plugins & diagnostic des canaux
```bash
pquant vault --action status         # Vérifier le scellement PrismVault & la chaîne d'audit HMAC
pquant vault --action seal           # Sceller le coffre, effacer les clés en RAM & forcer le mode paper
pquant kill && pquant resume         # Activer / relâcher le KILL_SWITCH global
pquant agent init --client all       # Exporter les configs MCP & SKILL.md pour les 13 clients IA locaux
pquant plugin audit                  # Auditer les manifestes de permissions des plugins
pquant plugin sandbox --path plugins/example_volatility_guard --method health
pquant channel-doctor                # Sonde de connectivité directe/proxy par canal (--json)
pquant release-audit                 # Audit pré-publication des données privées, poids & clés
```

#### Routage proxy par domaine (Optionnel)
```powershell
$env:PRISMQUANT_PROXY_RULES = "api.schwabapi.com=direct;*.binance.com=proxy;*.yahoo.com=proxy"
# Ou écrire dans .runtime/proxy_rules.json : {"rules": ["api.schwabapi.com=direct", "*.binance.com=proxy"]}
```

</details>

---

## Construire votre propre Alpha : deux voies dans le chantier naval

PrismQuant ouvre le **chantier naval** en Open Source, et non un fichier de paramètres magiques condamné à la saturation en une semaine. Que vous souhaitiez itérer rapidement avec votre agent de codage IA local ou concevoir des moteurs déterministes sur mesure depuis les premiers principes, suivez l'une des deux voies ci-dessous — **les plugins privés placés sous `.prismquant/plugins/` sont ignorés par Git par défaut, ce qui vous permet de suivre les mises à jour amont sans friction tout en gardant 100 % de vos empreintes de stratégies propriétaires strictement privées.**

### Voie A · Traders indépendants & prototypage rapide (copilotage par agent IA local en 5 étapes)

Au lieu de laisser un LLM halluciner des ordres `BUY/SELL` en réel, PrismQuant inverse le flux de travail : **votre agent de codage IA local écrit des plugins mathématiques déterministes, tandis que les verrous PIT, la sandbox par sous-processus et les portes de rodage paper de PrismQuant soumettent les idées sur-ajustées à des tests impitoyables et les rejettent.**

1. **Connecter votre agent de codage IA local (zéro privilège d'ordre réel)** :
   ```bash
   # Exporter la config MCP STDIO native + SKILL.md pour les 13 clients IA locaux (Claude Code, Cursor, Codex, Antigravity, OpenCode, OpenClaw, Hermes, Pi, DeepSeek Harness, ZCode, WorkBuddy, Qoder & Kimi Code)
   pquant agent init --client all
   ```
2. **Générer le squelette d'un plugin de stratégie ou de risque sans intrusion** (ne jamais forker ni modifier les fichiers du moteur central) :
   ```bash
   # Partager publiquement sous plugins/ ou conserver en privé sous .prismquant/plugins/ (ignoré par Git)
   pquant plugin scaffold my_cta_alpha --kind strategy_operator
   ```
3. **Copier-coller ce prompt de copilotage dans votre agent IA local** :
   > *« Lis `docs/PLUGIN_SDK.md`, `quant_system/research_os/cta_engine.py` et `plugins/example_volatility_guard/`. Dans `.prismquant/plugins/my_cta_alpha/`, implémente un opérateur CTA multi-horizons momentum + funding-rate strictement causal et sans lookahead, ajoute des tests unitaires pytest, exécute `pquant backtest` et `pquant plugin sandbox`, puis rapporte le Sharpe hors-échantillon (OOS), le drawdown maximal, le coût de rotation (turnover drag) et les diagnostics de sur-apprentissage. »*
   - Astuce : vous pouvez aussi filtrer vos idées brutes en quelques secondes dans **Lumen OS 1.5 → Factor Lab** via des formules AST sans `eval` (boussole 0–100 + matrice de colinéarité) avant d'encapsuler les meilleures dans un plugin.
4. **Exécuter les trois portes qualité du chantier naval** :
   ```bash
   pquant backtest --mode cta --market crypto --interval 1h --limit 2000   # OOS aveugle 80/20 + frictions réalistes
   pquant plugin audit                                                    # Vérification du manifeste à privilège minimal
   pquant plugin sandbox --path plugins/my_cta_alpha --method health      # Vérification d'isolation par sous-processus
   ```
5. **Shadow Paper Track → Rodage paper 30–90 jours → Porte Go-Live** :
   Promouvez les recettes gagnantes vers le **Forward Shadow Paper Track** dans Lumen OS pour mesurer le slippage réel face au backtest (Reality Gap), laissez tourner en rodage pendant 30 à 90 jours, puis validez `pquant soak status && pquant go-live check` avant d'exposer du capital réel.

### Voie B · Chercheurs quantitatifs & ingénieurs systèmes (extension du noyau au niveau code)

Conçue pour les ingénieurs qui développent des moteurs d'alpha déterministes, des couches de risque sur mesure, des simulateurs de microstructure et des paquets de plugins autonomes (spécification complète du protocole dans [`docs/PLUGIN_SDK.md`](docs/PLUGIN_SDK.md)) :

1. **Implémenter `PrismPlugin` sur 6 points d'extension micro-noyau (rechargement à chaud & points d'entrée `pip`)**
   - Six protocoles `PluginKind` : `strategy_operator` (alpha/pondération), `risk_hook` (durcissement monotone uniquement — `size_scale ∈ [0.0, 1.0]`, physiquement incapable de contourner `KILL_SWITCH`), `agent_channel` (outils MCP personnalisés en lecture seule), `data_feed`, `venue_adapter` et `compute_backend`.
   ```python
   # plugins/my_cta_alpha/plugin.py (ou en privé .prismquant/plugins/my_cta_alpha/plugin.py)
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
           # Strictement causal : opérer uniquement sur les barres historiques clôturées dans `context`
           return {"ok": True, "plugin_id": self.manifest.plugin_id, "signals": {...}}

       def evaluate_risk(self, intent: dict) -> RiskHookDecision:
           # RISK_HOOK impose size_scale dans [0.0, 1.0] (durcir ou rejeter uniquement)
           return RiskHookDecision(action="TIGHTEN", reason="VOL_SPIKE", size_scale=0.6)

   def register_plugins(registry) -> None:
       registry.register(MyCtaOperator())
   ```
   - Distribuez vos extensions propriétaires ou communautaires sous forme de paquets Python indépendants via `[project.entry-points."prismquant.plugins"]` dans votre propre `pyproject.toml`.
2. **Étendre les registres centraux, les couches de risque en lecture seule & la simulation de microstructure de file**
   - **Actions américaines** : enregistrez des stratégies purement causales `target_fn(bars, held) -> dict[str, float]` dans [`quant_system/strategy/registry.py`](quant_system/strategy/registry.py) (`StrategySpec`), ou composez des valves de risque mathématiques en lecture seule sur le modèle de [`quant_system/strategy/lab_risk_overlay.py`](quant_system/strategy/lab_risk_overlay.py) (RMT Fisher-Rao / Variété 10D / OPRA GEX & SEC 8-K / Chronos Cascade Guard) ;
   - **Recherche Crypto & MFT** : branchez-vous directement sur [`cta_engine.py`](quant_system/research_os/cta_engine.py) × [`ConvexityExecutionFSM`](quant_system/prism_core/alpha_x/execution_fsm.py), et soumettez à stress-test la sensibilité à la latence ainsi que les exécutions en file Maker via [`queue_sim.py`](quant_system/prism_core/alpha_x/queue_sim.py) (priorité stricte Prix-Temps) + [`two_stage_sim.py`](quant_system/research_os/two_stage_sim.py).
3. **Pipeline CI d'ingénierie et de validation statistique obligatoire**
   ```bash
   python scripts/check_module_contracts.py                               # Contrat de couches AST sur 216 modules (25 sous-paquets, 725 arêtes, 0 violation)
   ruff check --select F,E9 quant_system prismquant tests examples        # Zéro défaut statique critique
   pytest -q -m "not slow" tests/quant_system/                            # 942 tests automatisés (142 fichiers de test)
   pquant plugin audit && pquant release-audit                            # Contrôle privilège minimal + anti-fuite
   ```

---

## Philosophie technique et lignes rouges Open Source

### 1. Pourquoi les quants indépendants doivent choisir Pure-Math CTA + LLM en lecture seule (et non des « bots de trading IA »)

GitHub regorge de tableaux de bord « Autonomous AI Quant » qui envoient des bougies journalières gratuites à un LLM, font débattre quatre « agents analystes » en prose et votent `BUY` ou `SELL`. Quiconque a déjà affronté le vrai slippage sait pourquoi ce ne sont que des jouets :

- **Les LLM prédisent des tokens, pas des distributions de rendements non stationnaires** : modifiez une graine aléatoire ou deux lignes de prompt, et les mêmes bougies basculent de long à short — tout backtest honnête devient impossible.
- **Le débat multi-agents amplifie un bruit corrélé à `r ≈ 0.95`** : brûler des tokens API et 15 secondes de latence ne crée aucun avantage statistique indépendant.
- **Le contrôle du risque en prose échoue lors des flash crashes** : lorsqu'un marché chute de 8 % en 15 secondes, des machines à états déterministes et des stops côté serveur doivent s'exécuter en quelques millisecondes — pas attendre un paragraphe en streaming.
- **Les backtests sans friction masquent la réalité** : ignorer les spreads, la priorité dans le carnet, l'impact de marché et le portage de funding transforme des idées perdantes en courbes d'équité trompeuses à 45 degrés.

Un particulier ne peut pas rivaliser financièrement avec les firmes HFT sur des FPGA en colocation ou des flux satellites à plusieurs millions. L'architecture durable pour un quant indépendant repose sur **Pure-Math Multi-Asset CTA pour l'exposition, des machines à états déterministes pour la survie, et des LLM en lecture seule comme levier de recherche**.

### 2. Notre cimetière public : 35 stratégies falsifiées au grand jour

La plupart des dépôts quantitatifs suppriment les expériences ratées et ne gardent qu'une courbe flatteuse pour récolter des étoiles. Nous publions ouvertement notre archive de falsification :

- [`quant_system/data/pit_guard.py`](quant_system/data/pit_guard.py) verrouille physiquement le chargeur DuckDB à `<= 2024-12-31` ; toute tentative d'accès aux données de validation scellées `2025+` lève immédiatement une erreur.
- [`docs/research/STRATEGY_LIBRARY.md`](docs/research/STRATEGY_LIBRARY.md) et [`falsification_ledger.json`](docs/research/falsification_ledger.json) conservent 7,974 lignes d'expériences pré-enregistrées couvrant le momentum, les fondamentaux SEC PIT, 9 campagnes de ML causal strictement purgé, 1.76M de déclarations Form 4 et 6 stratégies d'options. Après 6 filtres statistiques et les pénalités de Deflated Sharpe Ratio (DSR), seules **0/35** (zéro sur 35) ont survécu.
- Sur 24 MB de carnets L2 Polymarket enregistrés et 659 règlements réels, nous avons démontré que le viral « arbitrage 5 minutes Binance spot vs marché de prédiction » présente une espérance négative (le règlement Chainlink TWAP 60s engendre déjà un taux d'erreur de prix ponctuel de `8.74%` avant frais dynamiques et sélection adverse), et nous avons recentré le module sur la tenue de marché d'événements lents et le pricing par surface d'options.

### 3. Ligne rouge Open Source : nous ouvrons le chantier naval, jamais les empreintes

Le trading systématique indépendant est un artisanat de long terme. PrismQuant trace une frontière définitive :

- **Open Source** : la pile d'ingénierie local-first complète, l'atelier de recherche Lumen OS, le framework d'entrepôt DuckDB, le squelette mathématique générique de Pure-Math CTA × Alpha-X, le terminal de trading indépendant, PrismVault, la sandbox de plugins, le serveur MCP et les garde-fous anti-lookahead.
- **Définitivement privé (jamais publié)** : **les empreintes de modèles privés, les journaux d'entraînement personnels et checkpoints de poids, ainsi que les empreintes de stratégies et paramètres exploités en réel.**

Un dépôt GitHub public exposant des paramètres live prêts à l'emploi ne peut survivre — l'effet de foule et la sélection adverse détruiraient son avantage en quelques jours. Nous mettons le chantier naval en Open Source afin que vous puissiez construire, falsifier et faire évoluer votre propre Alpha privé.

**Le trading quantitatif indépendant est un marathon pluriannuel, jamais un sprint d'un week-end.** « Entraîner » une véritable stratégie Pure-Math CTA personnelle ne consiste pas à ajuster des poids sur GPU pendant trois heures puis à engager du capital le soir même : une CTA personnelle robuste exige généralement **6 à 18 mois (souvent 1 à 2 ans)** d'itérations rigoureuses hors échantillon à travers plusieurs régimes de marché :

| Étape | Horizon réaliste | Ce qui se joue réellement (et pourquoi rien ne se précipite) |
| :--- | :--- | :--- |
| **Phase 1 · Infrastructure & données PIT propres** | **2–4 semaines** *(ramené à ~1 jour grâce à PrismQuant)* | Entrepôt sans lookahead, comptabilité réelle des frais/slippage/funding, coffre-fort et coupe-circuit d'urgence |
| **Phase 2 · Falsification d'hypothèses & OOS aveugle** | **1–3 mois** | Épreuve sur découpage 80/20 verrouillé et Walk-Forward — plus de 90 % des beaux backtests échouent ici |
| **Phase 3 · Rodage Paper prospectif (Paper Soak)** | **3–6 mois** | Exécution 24/7 en paper et shadow à travers tendances, marchés hachés et krachs pour mesurer l'écart réel de slippage (Reality Gap) |
| **Phase 4 · Post-entraînement réel en micro-capital** | **6–12+ mois** | Capital réel minimal (`$100–$1,000`) face aux files d'exécution réelles, aux dérives de funding et aux transitions de régime avant toute montée en taille |

PrismQuant vous épargne des mois de plomberie technique et de bugs d'exécution critiques, mais **aucun code ne peut raccourcir le temps réel et la discipline nécessaires pour prouver un véritable Alpha hors échantillon.**

### 4. Pourquoi nous ne prendrons jamais en charge les actions chinoises (A-Shares) ni la Bourse de Hong Kong

**PrismQuant ne prend pas en charge les actions A chinoises ni les actions de Hong Kong, ne prévoit aucune adaptation et déconseille fortement aux utilisateurs de connecter eux-mêmes des canaux A-Shares.** Sept obstacles structurels désavantagent systématiquement les quants indépendants sur poste local :

| Obstacle structurel | Impact sur le trading systématique indépendant |
| :--- | :--- |
| **Verrouillage de règlement `T+1`** | Impossible de couper une entrée intraday défaillante avant la séance suivante, imposant un risque de gap nocturne à l'aveugle |
| **Trous noirs des limites de variation journalières** | Les files d'attente en baisse limite font chuter la probabilité d'exécution des stop-loss à `0%`, invalidant les modèles continus de VaR et de drawdown |
| **Vente à découvert asymétrique** | Le prêt de titres pour particuliers est rare, coûteux et soumis à des gels réglementaires brutaux, brisant les architectures long-short neutres au marché |
| **Facteurs de momentum très difficiles à capter & durée de vie infime** | Dominées par la spéculation sur hausses limites, les annonces politiques brutales et des rotations sectorielles violentes, les actions A rendent le momentum extrêmement bruité et de demi-vie minuscule |
| **Piège pour capitaux modestes (< 2 M RMB / ~280 K $)** | Sans capital institutionnel (≥ 2 millions de RMB), les barrières de terminaux, les frictions, l'absence de couverture et les fonds quantitatifs colocalisés transforment le quant particulier sur actions A en don pur aux contreparties |
| **Terminaux fermés & course à la colocation** | Terminaux Windows propriétaires à seuils élevés (QMT/Ptrade) avec plafonds d'annulation face aux files FPGA institutionnelles colocalisées en bourse |
| **Droit de timbre de Hong Kong & mid-caps peu liquides** | Le droit de timbre bilatéral, les taxes et les quotités minimales rendent négative l'espérance de la plupart des stratégies retail moyenne/haute fréquence avant même le slippage |

PrismQuant concentre 100 % de son effort d'ingénierie sur des marchés mondiaux à API ouvertes, règlement `T+0` et accès bidirectionnel où les ingénieurs indépendants disposent d'un terrain équitable : **actions américaines, dérivés crypto 24/7 et marchés de prédiction on-chain**.

---

## Transparence sur la maturité du projet

- **Prêt pour la recherche et le paper trading** : chargeur PIT anti-lookahead + garde-fou air-gap à l'échelle du processus, registre de falsification H1–H35 (`0/35` retenues), atelier **Lumen OS 1.5** (**EDFS** + recherche LLM autonome Dual-Loop, noyaux Gârleanu & Pedersen 2013 + Man AHL 2015) + entrepôt DuckDB L2/L3 (données officielles platform-first sur 4 courtiers US et places crypto principales ; bascule auto Binance HTTP 451 vers OKX), moteurs paper bi-marchés **Pure-Math CTA × Alpha-X v3** + **5 stratégies cœur** + plugins `.py` personnalisés en sandbox AST à 6 portes (9 références académiques repliées), **9 modules JS zero-build (1 712 375 o)** avec **8 langues (1 124 clés DOM i18n)** sur Web et **42 sous-commandes CLI**, coffre Zero-Trust PrismVault, sandbox de plugins M2 (`plugin_sandbox.py`) + sandbox d'évaluateur EDFS niveau OS (`edfs/sandbox.py` : Windows AppContainer/Job Object & POSIX, zéro `pickle`, JSON IPC strict), serveur MCP natif + **13 clients IA locaux**, superviseur M1 / passerelle M3, **216 modules Python gouvernés (25 sous-paquets, 725 arêtes, 0 violation)** et **1,099 tests automatisés (161 fichiers)**.
- **Chemins d'exécution en réel (Expérimentaux, désactivés par défaut)** : tout routage d'ordres réels reste désactivé par défaut derrière le durcissement de sécurité v0.35.0 (`KILL_SWITCH` réel sur 7 places perp crypto annulant les entrées ouvertes tout en préservant les stops `reduceOnly` ; `client_order_id` déterministe write-ahead + réconciliation des timeouts ; plafond mondial strict `<= 30x` bloquant `40x`/`125x` même en sandbox ; TradFi `<= 10x`/hors séance `<= 3x` ; `LiveBroker` US avec intentions fsync write-ahead, protection de génération concurrente, règlement sur exécution confirmée, exemption des `SELL` protecteurs et moniteur d'arrêt indépendant `<= 1s`). Exécutez des tests prospectifs en paper trading en continu pendant **30–90 jours** (`pquant soak status`), examinez le slippage réalisé et les drawdowns, puis validez `pquant go-live check` avant d'engager du capital réel.
- **Limites connues et niveaux honnêtes de vérification des places (v0.35.0)** : (1) **Niveau 1 (Vérifié en réel par le mainteneur)** : **Charles Schwab**, **Binance** et **Bybit** ont été vérifiés directement par le mainteneur sur des comptes réels. **Niveau 2 (Expérimental · Testé uniquement en Mock/Paper)** : **OKX**, **IBKR** et le **routage live Polymarket CLOB** implémentent les protocoles officiels et réussissent les tests unitaires adversaires, mais **n'ont pas encore été vérifiés par le mainteneur avec des fonds réels** — validez d'abord en paper ou avec de très faibles montants et signalez tout écart de champ/précision via GitHub Issues. **Niveau 3 (Verrouillé dans le code en Paper/Lecture seule)** : le déverrouillage live de Bitget reste bloqué faute de vérification distante des droits de retrait ; les entrées réelles Gate.io / KuCoin restent désactivées en l'absence de stops côté bourse ; Hyperliquid est en lecture seule ; Alpaca / Tradier restent par défaut en Paper/Sandbox au niveau client. (2) Le flux WS privé Binance user-data en lecture seule et la réconciliation périodique des positions bourse vs local sont implémentés et désactivés par défaut (ne passent jamais d'ordres). (3) `deploy/cloud-executor/` fournit uniquement des modèles de déploiement et l'échafaudage du plan de contrôle signé ; aucun daemon cloud n'est livré. (4) Sans données réelles dans l'entrepôt DuckDB, Lumen OS bascule sur des données synthétiques de démonstration où la promotion de champions et les propositions live sont désactivées. (5) Les plugins d'espace de travail dans `.prismquant/plugins/` ne s'exécutent jamais automatiquement tant que `PRISMQUANT_TRUST_USER_PLUGINS=1` n'est pas explicitement défini ; les stratégies `.py` personnalisées dans `runtime/user_strategies/` doivent passer l'audit AST obligatoire à 6 portes + anti-lookahead et démarrent en `paper_only` ; lorsque l'authentification admin locale est activée, `/evidence` est également protégé.

---

## Documentation

- **Guides essentiels (v0.35.0 · EN / ZH)** : [Asset Inventory (`docs/ASSET_INVENTORY.md`)](docs/ASSET_INVENTORY.md) · [Quick Start (`docs/QUICK_START.md`)](docs/QUICK_START.md) · [Data Specification (`docs/DATA_SPECIFICATION.md`)](docs/DATA_SPECIFICATION.md) · [Agent Integration (`docs/AGENT_INTEGRATION.md`)](docs/AGENT_INTEGRATION.md) · [Disclaimer (`docs/DISCLAIMER.md`)](docs/DISCLAIMER.md) · [Data Sources (`docs/DATA_SOURCES.md`)](docs/DATA_SOURCES.md)

- [Livre blanc d'architecture (`ARCHITECTURE.md`)](ARCHITECTURE.md) · [Plan directeur quantitatif industriel (`docs/INDUSTRIAL_QUANT_BLUEPRINT.md`)](docs/INDUSTRIAL_QUANT_BLUEPRINT.md)
- [Sécurité & PrismVault (`SECURITY.md`)](SECURITY.md) · [SDK de plugins (`docs/PLUGIN_SDK.md`)](docs/PLUGIN_SDK.md) · [Sandbox de plugins (`docs/SANDBOX.md`)](docs/SANDBOX.md) · [Permissions des plugins (`docs/PLUGIN_SECURITY.md`)](docs/PLUGIN_SECURITY.md) · [Contrats de couches modulaires (`docs/MODULE_CONTRACTS.md`)](docs/MODULE_CONTRACTS.md)
- [Affirmations & preuves (`docs/CLAIMS.md`)](docs/CLAIMS.md) · [Réalisme d'exécution (`docs/EXECUTION_REALISM.md`)](docs/EXECUTION_REALISM.md) · [Signature des releases (`docs/RELEASE_SIGNING.md`)](docs/RELEASE_SIGNING.md) · [Runbook Go-Live (`docs/GO_LIVE_RUNBOOK.md`)](docs/GO_LIVE_RUNBOOK.md)
- [Guide du débutant (`docs/BEGINNER_TUTORIAL_EN.md`)](docs/BEGINNER_TUTORIAL_EN.md) · [Manuel de trading en réel (`docs/LIVE_TRADING_MANUAL_EN.md`)](docs/LIVE_TRADING_MANUAL_EN.md) · [Aide-mémoire CLI (`docs/commands/COMMANDS_EN.txt`)](docs/commands/COMMANDS_EN.txt) · [Manuel utilisateur (`docs/USER_MANUAL.md`)](docs/USER_MANUAL.md)
- [Archive de falsification H1–H35 (`docs/research/STRATEGY_LIBRARY.md`)](docs/research/STRATEGY_LIBRARY.md) · [Registre machine (`falsification_ledger.json`)](docs/research/falsification_ledger.json)
- [Contribuer (`CONTRIBUTING.md`)](CONTRIBUTING.md) · [Licence Apache-2.0 (`LICENSE`)](LICENSE)

---

> **Avertissement** : PrismQuant est conçu exclusivement pour la recherche en finance quantitative, l'enseignement de l'ingénierie logicielle et la simulation en paper trading. Rien dans ce dépôt ne constitue un conseil en investissement ni une garantie de profit. Les marchés financiers comportent un risque substantiel de perte en capital ; tout déploiement en réel relève entièrement de la responsabilité de l'opérateur.
