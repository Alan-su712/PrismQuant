<div align="center">

<p>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/banner_dark.svg" />
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/banner_light.svg" />
    <img src="docs/assets/banner_light.svg" width="100%" alt="PrismQuant · Lumen OS 2.0" />
  </picture>
</p>

# PrismQuant · Lumen OS 2.0

### Sistema operativo de código abierto local-first para investigación cuantitativa y ejecución

**Un proyecto de [PRISM Studio](https://github.com/prismquant-studio) · Impulsado por Lumen OS 2.0 (`v0.40.0`) · Maquinaria de investigación y ejecución de grado institucional creada para traders independientes**

[English](README.md) · [简体中文](README_ZH_CN.md) · [繁體中文](README_ZH_TW.md) · [日本語](README_JA.md) · [한국어](README_KO.md) · [Deutsch](README_DE.md) · [Français](README_FR.md) · **Español**

[![License: Apache-2.0](https://img.shields.io/badge/License-Apache--2.0-2563EB.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg?logo=python&logoColor=white)](pyproject.toml)
[![Windows 11 Desktop: v0.40.0 Preview](https://img.shields.io/badge/Windows%2011%20Desktop-v0.40.0%20Preview%20(.exe)-0078D4.svg?logo=windows11&logoColor=white)](https://github.com/Alan-su712/PrismQuant/releases/tag/v0.40.0)
[![Lumen OS 2.0: Pure-Math CTA × Alpha-X v3](https://img.shields.io/badge/Lumen%20OS%202.0-Pure--Math%20CTA%20%C3%97%20Alpha--X%20v3-0A9EDC.svg)](ARCHITECTURE.md)
[![i18n: 8 Languages Web & CLI](https://img.shields.io/badge/i18n-8%20Languages%20(Web%20%26%20CLI)-6366F1.svg)](docs/BEGINNER_TUTORIAL_EN.md)
[![LLM Agents: MCP + 13 Clients](https://img.shields.io/badge/LLM%20Agents-MCP%20%C2%B7%2013%20Clients-7C3AED.svg)](ARCHITECTURE.md)
[![Local-First: PrismVault](https://img.shields.io/badge/Local--First-PrismVault-10B981.svg)](SECURITY.md)
[![Markets: US Equities · Crypto · Prediction](https://img.shields.io/badge/Markets-US%20Equities%20%C2%B7%20Crypto%20%C2%B7%20Prediction-F59E0B.svg)](ARCHITECTURE.md)

[¿Qué es PrismQuant?](#qué-es-prismquant) · [Arquitectura](#arquitectura-del-sistema) · [Capacidades principales](#capacidades-principales) · [Inicio rápido](#inicio-rápido) · [Construye tu propio Alpha](#construye-tu-propio-alpha-dos-vías-dentro-del-astillero) · [Filosofía y líneas rojas](#filosofía-de-ingeniería-y-líneas-rojas-de-código-abierto) · [Madurez del proyecto](#declaración-honesta-de-madurez) · [Documentación](#documentación)


<p>
  <a href="docs/CLAIMS.md">
    <img src="docs/assets/evidence_falsification_card.svg" width="100%" alt="PrismQuant — Registro de evidencia y falsación 0/35" />
  </a>
</p>
</div>

> [!IMPORTANT]
> **Novedades de v0.40.0 · Lumen OS 2.0 (PyPI `prismquant-os`)**: Estreno de la **Vista Previa Pública de Windows 11 Native Desktop** (`.NET 10 + Avalonia 11 + Skia 120fps`, instalador estándar Inno Setup autocontenido [`PrismQuant-Setup-v0.40.0-Preview-win-x64.exe`](https://github.com/Alan-su712/PrismQuant/releases/tag/v0.40.0) sin requisitos de .NET + archivo portable ZIP), **6 APIs institucionales de mid-office (`routes_institutional.py`)** con aprobación humana Shadow-to-Live, **12 brókeres/exchanges (nuevo: Moomoo)**, **Mercados de predicción Phase 9**, **EDFS + guarda air-gap 2025+ + sandbox OS**, y **230 módulos Python gobernados (25 subpaquetes, 771 aristas, 0 violaciones), 9 módulos Web JS zero-build (`1,502,011 B` LF), 42 subcomandos CLI, 13 clientes MCP locales y 1,282 pruebas automatizadas (188 archivos)** (ver [CHANGELOG.md](CHANGELOG.md) y [desktop-win/README.md](desktop-win/README.md)).

| Windows 11 Desktop Preview · Overview & 12-Sector Heatmap | Windows 11 Desktop Preview · Skia K-Line & Order Ticket |
| :---: | :---: |
| <img src="docs/assets/preview_v040_desktop_overview.png" alt="PrismQuant v0.40.0 Preview Windows 11 Desktop Overview" width="100%" /> | <img src="docs/assets/preview_v040_desktop_trade.png" alt="PrismQuant v0.40.0 Preview Windows 11 Trading Terminal" width="100%" /> |
| **Lumen Mission Wall · Tri-Market Resonance** | **Research OS · DuckDB Cross-Section & Rolling IC** |
| <img src="docs/assets/preview_v040_desktop_mission.png" alt="PrismQuant v0.40.0 Preview Windows 11 Mission Wall" width="100%" /> | <img src="docs/assets/preview_v040_desktop_research.png" alt="PrismQuant v0.40.0 Preview Windows 11 Research OS" width="100%" /> |

---

## ¿Qué es PrismQuant?

**PrismQuant** es un **sistema operativo de código abierto, autoalojado y local-first para investigación cuantitativa y ejecución sistemática**, que se ejecuta íntegramente en tu propia máquina.

Unifica los cinco pilares del trading sistemático dentro de una sola pila de ingeniería local coherente: un **almacén de datos enriquecidos DuckDB L2/L3**, el **entorno de investigación de 5 módulos Lumen OS**, un **motor de ejecución convexa Pure-Math Multi-Asset CTA × Alpha-X**, un **terminal de trading independiente multi-mercado**, y la **bóveda de credenciales Zero-Trust PrismVault junto con una interfaz MCP nativa para agentes de programación con IA**. Tus datos, código de estrategias, claves API y estado de ejecución nunca salen de tu equipo: sin custodia en la nube, sin muros de pago VIP y sin teatro de «bots de trading con IA» de caja negra.

| Pilar | Qué ofrece PrismQuant |
| :--- | :--- |
| **Mercados** | Acciones y ETFs de EE. UU. platform-first (Schwab / IBKR / Alpaca / Tradier; Yahoo solo respaldo), perpetuos cripto 24/7 (Binance / Bybit / OKX / Bitget / Gate.io / KuCoin / Hyperliquid; respaldo automático Binance HTTP 451 a OKX), mercados de predicción on-chain (Polymarket Route A) |
| **Decisión × Ejecución** | **Pure-Math CTA × Alpha-X v3** (tendencia suave multi-horizonte `1h/4h/1d` + momentum de corte transversal + rebalanceo dinámico cerrado de **Gârleanu & Pedersen (2013)** + curva de respuesta **Man AHL (2015)** + Funding/OI reales Bybit/OKX + QP Ledoit-Wolf + objetivo de volatilidad) × **`ConvexityExecutionFSM`** (entrada Maker 0.02% + stops ATR en servidor + piramidación a `+1.80R` tras breakeven + bloqueo dinámico de beneficios) + **5 estrategias núcleo** y plugins `.py` con sandbox AST de 6 puertas (9 líneas base académicas plegadas) |
| **SO de investigación** | **Lumen OS 1.5**: almacén local DuckDB L2/L3, **EDFS** + **investigación LLM autónoma Dual-Loop** + guarda air-gap a nivel de proceso, guarda Point-in-Time anti-lookahead, laboratorio seguro de factores AST, Footprint por tick, HMM de 4 estados estrictamente causal, partición 80/20 OOS bloqueada y Walk-Forward multi-pliegue |
| **UI y CLI en 8 idiomas** | **9 módulos JS zero-build (1.712.375 B)** con cambio instantáneo sin recarga entre **8 idiomas (1.124 claves DOM i18n)** en Web y **42 subcomandos CLI**, temas duales Material You / Aurora Glass, asistente inicial de 5 pasos y aislamiento de mercados por pestaña |
| **Seguridad y Operaciones** | **PrismVault** (scrypt + AES-256-GCM + TOTP + cadena HMAC), bloqueo opcional de administrador local (protege también `/evidence`), sandbox de plugins en subproceso M2 (`plugin_sandbox.py`, audit hooks cooperativos) + **sandbox de evaluador EDFS a nivel de SO (`edfs/sandbox.py`: Windows AppContainer/Job Object y POSIX, cero `pickle`, JSON IPC estricto)**, `KILL_SWITCH` global (7 exchanges cripto cancelan aperturas preservando stops `reduceOnly`), tope global `<= 30x` (`40x`/`125x` bloqueados incluso en sandbox; TradFi `<= 10x`/fuera de horario `<= 3x`), `LiveBroker` EE. UU. con fsync write-ahead y monitor `<= 1s`, supervisor M1 y compuerta M3 |
| **Copilotaje con IA** | **Servidor MCP STDIO** nativo (configuración en un clic para **13 clientes IA locales**: `antigravity`, `claude-code`, `cursor`, `codex`, `opencode`, `openclaw`, `hermes`, `pi`, `deepseek-harness`, `zcode`, `workbuddy`, `qoder`, `kimi-code`) + despachador EDFS; **los LLM tienen acceso cero al enrutamiento de órdenes reales** |

---

## Arquitectura del sistema

PrismQuant impone un aislamiento estricto entre capas para la ingesta de datos, la investigación, la ejecución matemática determinista, la seguridad Zero-Trust y las herramientas de IA de solo lectura:

```mermaid
flowchart TB
    subgraph L1["1. Ingesta Platform-First & Almacén DuckDB (Bloqueo PIT)"]
        direction LR
        D1["Acciones EE. UU. (Platform-First)<br/>Schwab · IBKR · Alpaca · Tradier<br/>Yahoo solo respaldo"]:::data
        D2["Cripto Spot & Perps (Platform-First)<br/>Binance · Bybit · OKX<br/>HTTP 451 -> OKX · Vision respaldo"]:::data
        D3["Predicción & Volatilidad<br/>Polymarket L2 CLOB<br/>Superficie Deribit"]:::data
        W[("Almacén local DuckDB L2/L3<br/>pit_guard.py · corporate_actions")]:::store
        D1 --> W
        D2 --> W
        D3 --> W
    end

    subgraph L2["2. Entorno Lumen OS 1.5 & Sandbox Air-Gap EDFS (80/20 OOS)"]
        direction LR
        R1["Transversal & Footprint<br/>Carrera 6 factores · Tick Footprint"]:::research
        R2["Factor Lab 4D & HMM Causal<br/>Sandbox AST · Filtro 4 estados"]:::research
        R3["Núcleos matemáticos top<br/>GP-2013 · Man AHL · Stage A/B"]:::research
        R4["Sandbox OS EDFS (Evaluadores)<br/>permanent_ctx · AppContainer/POSIX<br/>Cero Pickle JSON · DSR & HAC"]:::guard
    end

    subgraph L3["3. Núcleo determinista tri-dominio & Ejecución real"]
        direction LR
        CTA["TradFi Pure-Math CTA<br/>5 estrategias base + .py 6 puertas AST<br/>LiveBroker fsync WAL · _mutation_seq"]:::exec
        FSM["Cripto Alpha-X FSM (7 Perps)<br/>VPIN/Hawkes · CID determinista<br/>ISOLATED · Límite global <=30x"]:::crypto
        PRED["Predicción Route A<br/>Arb combinatorio · Calibración<br/>Compuerta CLOB 5 capas"]:::pred
    end

    subgraph L4["4. Seguridad Zero-Trust, Centro de Riesgo 6 Capas & Ops"]
        direction LR
        VAULT["PrismVault & Auth Admin<br/>DPAPI/AES-256-GCM · TOTP<br/>Protección /evidence 401"]:::guard
        SANDBOX["Sandbox Plugins M2 & Riesgo<br/>Audit Hooks cooperativos + plugin.json<br/>Centro de riesgo 3x2 dedicado"]:::guard
        OPS["M1 Supervisor · M3 Go-Live<br/>KILL_SWITCH global (<=1s)<br/>Cancela entradas · preserva reduceOnly/SELL"]:::guard
    end

    subgraph L5["5. Superficies interactivas & Copilotaje IA de solo lectura"]
        direction LR
        WEB["Consola Web :8770 & 42 CLI<br/>8 idiomas · M3 / Aurora<br/>Velas cristal & selector fecha"]:::ctrl
        TERM["Terminal de trading dedicada<br/>Schwab 23H · Libro L2/L1<br/>Compuerta 4 capas -> LiveBroker"]:::ctrl
        MCP["STDIO MCP + Despachador EDFS<br/>13 clientes IA locales<br/>Cero privilegios de órdenes"]:::ctrl
    end

    W --> R1
    W --> R2
    W --> R3
    R1 & R2 & R3 --> R4
    R4 -->|"Recetas auditadas 80/20"| CTA
    R4 -->|"Recetas auditadas 80/20"| FSM
    L4 -.->|"Compuertas Fail-Closed"| L3
    WEB & TERM <--> L3
    MCP -.->|"Auditoría / Investigación / Ops solo lectura"| L2

    classDef ctrl fill:#1e3a5f,stroke:#60a5fa,stroke-width:1.5px,color:#f8fafc
    classDef data fill:#134e4a,stroke:#2dd4bf,stroke-width:1.5px,color:#f8fafc
    classDef research fill:#1e3a4c,stroke:#38bdf8,stroke-width:1.5px,color:#f8fafc
    classDef exec fill:#3b2f63,stroke:#a78bfa,stroke-width:1.5px,color:#f8fafc
    classDef crypto fill:#432818,stroke:#fb923c,stroke-width:1.5px,color:#f8fafc
    classDef pred fill:#1f3b2c,stroke:#4ade80,stroke-width:1.5px,color:#f8fafc
    classDef guard fill:#5c1d24,stroke:#f87171,stroke-width:1.5px,color:#f8fafc
    classDef store fill:#1f2937,stroke:#94a3b8,stroke-width:1.5px,color:#f8fafc
```

**Cuatro fronteras de separación innegociables:**
- **Las matemáticas deciden la exposición**: `Pure-Math CTA` resuelve los pesos multiactivo mediante contracción de covarianza de Ledoit-Wolf y objetivo de volatilidad: determinista, sin alucinaciones y 100 % reproducible.
- **Las máquinas de estados protegen la supervivencia**: `ConvexityExecutionFSM` aplica stops duros, márgenes de distancia de liquidación, bloqueos en breakeven y piramidación sin riesgo de posiciones ganadoras en milisegundos — nunca mediante texto generado por LLM.
- **La IA acelera la investigación de solo lectura**: los LLM y clientes MCP auditan el deterioro OOS, analizan reportes regulatorios y ejecutan diagnósticos, físicamente aislados de la ejecución de órdenes reales.
- **El humano controla el interruptor de emergencia**: `PrismVault` + `KILL_SWITCH` global + confirmación real en 4 capas garantizan que un solo comando selle las claves y detenga todo de inmediato.

---

## Capacidades principales

### 1. Lumen OS: cinco laboratorios de investigación más allá del «OHLCV desnudo»
- **Overview — Carrera transversal y de momentum**: evalúa 6 factores principales (`CSMOM`, `TSMOM`, `OFI-Mom`, `OI-FR`, `Resid-Mom`, `Micro-Pulse`) sobre una partición estrictamente bloqueada **80 % In-Sample / 20 % Out-of-Sample**, con curvas de capital por quintiles y RankIC móvil.
- **Features — Footprint por tick en vivo y cribado sin fugas**: agrega flujo taker real y permanencia del precio para medir la migración de la zona de valor `VAL / POC / VAH` y la absorción de barridos de stops; impone `TimeSeriesSplit + Embargo + Fold-Only Standardization` para la importancia por permutación OOS y los PDP.
- **Factor Lab — Sandbox segura de fórmulas AST**: evaluador AST libre de `eval` que genera una **brújula de resultados 0–100**, 8 métricas clave (incluida `Neff t-stat` ajustada por autocorrelación), matriz de colinealidad multifactorial (`|r| ≥ 0.70`) y `Saved Runs` persistentes.
- **Regime — HMM de 4 estados estrictamente causal**: estima parámetros únicamente dentro de la ventana de entrenamiento y ejecuta filtrado puro hacia adelante $P(S_t \mid X_{1:t})$ en **Trend Up / Trend Down / Range / High Vol** con matrices de transición y atribución de PnL condicional al régimen.
- **Strategy — Puente de riesgo de 3 niveles y despachador autónomo 24/7**: descompone el rendimiento desde `Tier 1 Señal bruta → Tier 2 Puente de riesgo Ledoit-Wolf + QP + HMM → Tier 3 PnL neto tras comisiones, slippage por impacto de mercado y carry direccional de funding`, completo con Walk-Forward multi-pliegue y promoción en un clic hacia una pista aislada **Forward Shadow Paper Track**.

### 2. Motores multimercado y Terminal de trading independiente
- **Terminal Web multipestaña aislado (`http://127.0.0.1:8770/`)**: cambio instantáneo sin recarga entre **8 idiomas** en interfaz Web y CLI (简体中文 / 繁體中文 / English / 日本語 / 한국어 / Deutsch / Français / Español), temas duales blanco nacarado y aurora profunda con flujo luminoso animado bicapa, Centro de Notificaciones en cristal esmerilado real, vista óptica insignia «About System» y aislamiento estricto por pestaña según mercado (`?venue=schwab` en paralelo con `?venue=binance`).
- **Acciones de EE. UU. (TradFi · Platform-First y endurecimiento de LiveBroker)**: datos oficiales platform-first en 4 brókeres de EE. UU. (Schwab / IBKR / Alpaca / Tradier; Yahoo solo respaldo), **barandillas de sesión extendida 5×23**, endurecimiento v0.35.0 de `LiveBroker` (intenciones write-ahead con fsync, protección de generación de concurrencia, liquidación tras ejecución confirmada, exención de `SELL` protectora, monitor independiente de corte `<= 1s`, tope TradFi `<= 10×`/fuera de horario `<= 3×`), más **5 estrategias núcleo** (`pure_math_cta`, `broad_quant_50`, `intraday_pulse`, `alpha_stock_swing`, etc.) y plugins `.py` personalizados en sandbox AST de 6 puertas (9 líneas base académicas plegadas).
- **Derivados cripto 24/7 (Crypto Omni · endurecimiento real v0.35.0)**: ingesta oficial platform-first (Binance / Bybit V5 / OKX V5 primarios con **respaldo automático Binance HTTP 451 a OKX**, `binance.vision` solo respaldo); rebalanceo dinámico cerrado **Gârleanu & Pedersen (2013)** + curva campana **Man AHL (2015)**; gráficos TradingView Lightweight Charts; endurecimiento real v0.35.0 en 7 plataformas cripto (`KILL_SWITCH` cancela órdenes de apertura preservando stops `reduceOnly`, `client_order_id` determinista con write-ahead + reconciliación de timeouts, tope global estricto `<= 30×` bloqueando `40×`/`125×` incluso en sandbox), respaldado por el núcleo WAL HLC `PrismChronos` de registros fijos 64B.
- **Terminal de trading independiente**: gráficos interactivos multi-temporalidad (SMA/EMA/BOLL/VWAP/MACD/RSI), búsqueda instantánea de símbolos, flujo WebSocket público Binance L2 `depth10` + `aggTrade`, cotizaciones proxy L1 de acciones de EE. UU. con `feed_source` explícito, y compuerta de seguridad real de 4 capas (`KILL_SWITCH` + `PrismVault` + tope por orden + confirmación exacta del ticker).
- **Mercados de predicción (Route A)**: rediseñado tras falsar empíricamente el arbitraje de 5 minutos Binance-vs-Polymarket en 659 mercados reales; centrado en valoración por superficie de opciones Deribit, creación de mercado LP sin comisiones en eventos lentos y arbitraje multipata verificado.

### 3. Seguridad Zero-Trust, Sandbox en subproceso y Copilotaje con agentes IA
- **PrismVault y bloqueo local opcional de administrador**: cifrado local con scrypt + AES-256-GCM para credenciales, 2FA TOTP, cadena de auditoría HMAC a prueba de manipulación, sellado automático temporizado o desbloqueo local permanente, y borrado inmediato a cero de claves en RAM; cuando se habilita la autenticación local de administrador, `/evidence` también queda protegido.
- **Sandbox de plugins en subproceso aislado (M2 · `plugin_sandbox.py`)**: aislamiento en subproceso + hooks cooperativos `sys.addaudithook` de CPython bajo manifiestos `plugin.json` de mínimo privilegio (explícitamente no es un sandbox a nivel de SO; ver [`docs/SANDBOX.md`](docs/SANDBOX.md)).
- **Sandbox de evaluador EDFS a nivel de SO (`quant_system/research_os/edfs/sandbox.py`)**: ejecución aislada en Windows AppContainer / Job Object y grupos de procesos POSIX multiplataforma (cero `pickle`, JSON IPC estricto) para aislar evaluadores de investigación EDFS no confiables.
- **Servidor MCP STDIO nativo + 13 clientes IA locales**: `pquant agent init --client all` configura los **13 clientes IA** (`antigravity`, `claude-code`, `cursor`, `codex`, `opencode`, `openclaw`, `hermes`, `pi`, `deepseek-harness`, `zcode`, `workbuddy`, `qoder`, `kimi-code`) con un solo comando (Tier-0 solo lectura por defecto).

---

## Inicio rápido

> 📋 **Hojas de referencia CLI en texto plano listas para copiar y pegar (trilingües)**:  
> [English (`COMMANDS_EN.txt`)](docs/commands/COMMANDS_EN.txt) · [简体中文 (`COMMANDS_ZH_CN.txt`)](docs/commands/COMMANDS_ZH_CN.txt) · [繁體中文 (`COMMANDS_ZH_TW.txt`)](docs/commands/COMMANDS_ZH_TW.txt)

### ⚡ Demo en 5 segundos sin claves API

No requiere cuenta de bróker ni claves API. Verifica los operadores matemáticos, la guarda PIT anti-lookahead y el simulador de colas en 2 segundos (o abre [`examples/PrismQuant_Math_and_PIT_Quickstart.ipynb`](examples/PrismQuant_Math_and_PIT_Quickstart.ipynb)):

```bash
git clone https://github.com/Alan-su712/PrismQuant.git
cd PrismQuant
python examples/quickstart_demo.py
```

### 🚀 Instalación local en 5 minutos (Python ≥ 3.11)

```bash
# Instalar desde PyPI (o desde fuente: git clone https://github.com/Alan-su712/PrismQuant.git && pip install -e .)
pip install prismquant-os

# 1. Inicializar almacén local DuckDB (demo sin conexión o velas reales 1h + Funding & OI Bybit/OKX)
pquant data init --demo --market all
# pquant data sync --market crypto --interval 1h --limit 2000
pquant data status

# 2. Lanzar Panel Web (8770) + motores paper de doble mercado bajo supervisión M1
pquant up --all-markets --port 8770

# 3. Abrir espacios multipestaña aislados en paralelo
#    Acciones EE. UU.: http://127.0.0.1:8770/?venue=schwab
#    Binance:          http://127.0.0.1:8770/?venue=binance
```

### Comandos diarios de operación, backtest y compuertas

```bash
pquant service status                          # Inspeccionar panel + demonios paper de doble mercado
pquant service logs --name dashboard --tail 80 # Seguir registros del servicio
pquant service stop                            # Detener limpiamente la pila supervisada
pquant backtest --mode cta --market crypto --interval 1h --limit 2000  # Backtest CTA rápido en CLI
pquant reset-paper                             # Archivar libros & reiniciar paper limpiamente a $10,000
pquant console --lang es                       # CLI interactivo para desarrolladores en 8 idiomas (zh-CN/zh-TW/en/ja/ko/de/fr/es)
pquant soak status && pquant go-live check     # Evidencia de rodaje de 30 días y compuerta de salida a real
pquant mcp                                     # Iniciar servidor MCP STDIO nativo
pquant health                                  # Comprobación de salud del sistema 100 % solo lectura
```

<details>
<summary><strong>⚡ Desplegar: Arranque automático Windows · Makefile · Docker · Vault / Sandbox / Proxy por dominio</strong></summary>

#### Arranque automático en Windows (Plantilla PowerShell)
```powershell
$action  = New-ScheduledTaskAction -Execute "powershell.exe" -Argument "-NoProfile -WindowStyle Hidden -File `"$PWD\scripts\autostart_up.ps1`""
$trigger = New-ScheduledTaskTrigger -AtLogOn
Register-ScheduledTask -TaskName "PrismQuant-AutoStart" -Action $action -Trigger $trigger -Description "PrismQuant dashboard + dual-market paper engines"
Start-ScheduledTask -TaskName "PrismQuant-AutoStart"
```

#### Linux / macOS (`Makefile`) y Docker Compose
```bash
make setup && make dashboard
make paper && make crypto
make bench && make test

docker compose up -d prismquant-dashboard
docker compose --profile paper up -d
```

#### Vault, agentes, sandbox de plugins y diagnóstico de canales
```bash
pquant vault --action status         # Inspeccionar estado de sellado PrismVault y cadena HMAC
pquant vault --action seal           # Sellar bóveda, borrar claves en RAM y forzar modo paper
pquant kill && pquant resume         # Activar / liberar el KILL_SWITCH global
pquant agent init --client all       # Exportar configuraciones MCP y SKILL.md para los 13 clientes IA locales
pquant plugin audit                  # Auditar manifiestos de permisos de plugins
pquant plugin sandbox --path plugins/example_volatility_guard --method health
pquant channel-doctor                # Sonda de conectividad directa/proxy por canal (--json)
pquant release-audit                 # Auditoría previa a publicación de datos privados, pesos y claves
```

#### Enrutamiento proxy por dominio (Opcional)
```powershell
$env:PRISMQUANT_PROXY_RULES = "api.schwabapi.com=direct;*.binance.com=proxy;*.yahoo.com=proxy"
# O escribir en .runtime/proxy_rules.json: {"rules": ["api.schwabapi.com=direct", "*.binance.com=proxy"]}
```

</details>

---

## Construye tu propio Alpha: dos vías dentro del astillero

PrismQuant libera el **astillero** como código abierto, no un archivo mágico de parámetros que queda saturado en una semana. Tanto si quieres iterar rápidamente con tu agente local de programación con IA como si prefieres diseñar motores deterministas propios desde primeros principios, sigue cualquiera de las dos vías a continuación: **los plugins privados ubicados en `.prismquant/plugins/` quedan ignorados por Git de forma predeterminada, para que puedas actualizarte sin fricción con el repositorio principal manteniendo el 100 % de tus huellas de estrategia propietarias en privado.**

### Vía A · Traders independientes y prototipado rápido (copilotaje con agente IA local en 5 pasos)

En lugar de dejar que un LLM alucine órdenes `BUY/SELL` en real, PrismQuant invierte el flujo de trabajo: **tu agente local de programación con IA escribe plugins matemáticos deterministas, mientras que los candados PIT, el sandbox en subproceso y las compuertas de rodaje en papel de PrismQuant someten a prueba de estrés y descartan sin piedad las ideas sobreajustadas.**

1. **Conecta tu agente local de programación con IA (cero privilegios de órdenes reales)**:
   ```bash
   # Exporta la configuración MCP STDIO nativa + SKILL.md para los 13 clientes IA locales (Claude Code, Cursor, Codex, Antigravity, OpenCode, OpenClaw, Hermes, Pi, DeepSeek Harness, ZCode, WorkBuddy, Qoder y Kimi Code)
   pquant agent init --client all
   ```
2. **Genera la plantilla de un plugin de estrategia o riesgo sin invasión** (sin hacer fork ni parchear los archivos del motor central):
   ```bash
   # Comparte públicamente en plugins/ o mantén en privado en .prismquant/plugins/ (ignorado por Git)
   pquant plugin scaffold my_cta_alpha --kind strategy_operator
   ```
3. **Copia y pega este prompt de copilotaje en tu agente IA local**:
   > *«Lee `docs/PLUGIN_SDK.md`, `quant_system/research_os/cta_engine.py` y `plugins/example_volatility_guard/`. En `.prismquant/plugins/my_cta_alpha/`, implementa un operador CTA multihorizonte de momentum + funding-rate estrictamente causal y sin lookahead, añade pruebas unitarias con pytest, ejecuta `pquant backtest` y `pquant plugin sandbox`, e informa el Sharpe fuera de muestra (OOS), drawdown máximo, coste por rotación (turnover drag) y diagnósticos de sobreajuste.»*
   - Consejo: también puedes cribar ideas en bruto en segundos dentro de **Lumen OS 1.5 → Factor Lab** mediante fórmulas AST sin `eval` (brújula 0–100 + matriz de colinealidad) antes de encapsular las ganadoras en un plugin.
4. **Supera las tres compuertas de calidad del astillero**:
   ```bash
   pquant backtest --mode cta --market crypto --interval 1h --limit 2000   # OOS ciego 80/20 + fricción realista
   pquant plugin audit                                                    # Verificación de manifiesto de mínimo privilegio
   pquant plugin sandbox --path plugins/my_cta_alpha --method health      # Verificación de aislamiento en subproceso
   ```
5. **Shadow Paper Track → Rodaje en papel de 30–90 días → Compuerta Go-Live**:
   Promueve las recetas ganadoras al **Forward Shadow Paper Track** en Lumen OS para medir el slippage en vivo frente al backtest (Reality Gap), mantenlas en rodaje de 30 a 90 días y supera `pquant soak status && pquant go-live check` antes de arriesgar capital real.

### Vía B · Investigadores cuantitativos e ingenieros de sistemas (extensión del núcleo a nivel de código)

Diseñada para ingenieros que desarrollan motores de alfa deterministas, capas de riesgo personalizadas, simuladores de microestructura y paquetes de plugins independientes (especificación completa del protocolo en [`docs/PLUGIN_SDK.md`](docs/PLUGIN_SDK.md)):

1. **Implementa `PrismPlugin` en 6 puntos de extensión del micronúcleo (recarga en caliente y entry-points de `pip`)**
   - Seis protocolos `PluginKind`: `strategy_operator` (alfa/ponderación), `risk_hook` (solo endurecimiento monótono: `size_scale ∈ [0.0, 1.0]`, físicamente incapaz de eludir `KILL_SWITCH`), `agent_channel` (herramientas MCP personalizadas de solo lectura), `data_feed`, `venue_adapter` y `compute_backend`.
   ```python
   # plugins/my_cta_alpha/plugin.py (o en privado .prismquant/plugins/my_cta_alpha/plugin.py)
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
           # Estrictamente causal: operar solo sobre barras históricas cerradas en `context`
           return {"ok": True, "plugin_id": self.manifest.plugin_id, "signals": {...}}

       def evaluate_risk(self, intent: dict) -> RiskHookDecision:
           # RISK_HOOK exige size_scale en [0.0, 1.0] (solo endurecer o rechazar)
           return RiskHookDecision(action="TIGHTEN", reason="VOL_SPIKE", size_scale=0.6)

   def register_plugins(registry) -> None:
       registry.register(MyCtaOperator())
   ```
   - Distribuye extensiones propietarias o comunitarias como paquetes Python independientes mediante `[project.entry-points."prismquant.plugins"]` en tu propio `pyproject.toml`.
2. **Extiende los registros centrales, las capas de riesgo de solo lectura y la simulación de microestructura de cola**
   - **Acciones de EE. UU.**: registra estrategias puramente causales `target_fn(bars, held) -> dict[str, float]` dentro de [`quant_system/strategy/registry.py`](quant_system/strategy/registry.py) (`StrategySpec`), o compone válvulas matemáticas de riesgo de solo lectura siguiendo [`quant_system/strategy/lab_risk_overlay.py`](quant_system/strategy/lab_risk_overlay.py) (RMT Fisher-Rao / Variedad 10D / OPRA GEX y SEC 8-K / Chronos Cascade Guard);
   - **Investigación Crypto y MFT**: conéctate directamente a [`cta_engine.py`](quant_system/research_os/cta_engine.py) × [`ConvexityExecutionFSM`](quant_system/prism_core/alpha_x/execution_fsm.py), y somete a prueba de estrés la sensibilidad a la latencia y las ejecuciones en cola Maker mediante [`queue_sim.py`](quant_system/prism_core/alpha_x/queue_sim.py) (estricta prioridad Precio-Tiempo) + [`two_stage_sim.py`](quant_system/research_os/two_stage_sim.py).
3. **Pipeline CI obligatorio de ingeniería y validación estadística**
   ```bash
   python scripts/check_module_contracts.py                               # Contrato de capas AST de 216 módulos (25 subpaquetes, 725 aristas, 0 violaciones)
   ruff check --select F,E9 quant_system prismquant tests examples        # Cero defectos estáticos críticos
   pytest -q -m "not slow" tests/quant_system/                            # 942 pruebas automatizadas (142 archivos de prueba)
   pquant plugin audit && pquant release-audit                            # Verificación de mínimo privilegio + antifugas
   ```

---

## Filosofía de ingeniería y líneas rojas de código abierto

### 1. Por qué los quants independientes deben elegir Pure-Math CTA + LLM de solo lectura (y no «bots de trading con IA»)

GitHub está saturado de paneles de «Autonomous AI Quant» que alimentan velas diarias gratuitas a un LLM, inventan cuatro «agentes analistas» que debaten en prosa y votan `BUY` o `SELL`. Cualquiera que haya operado con slippage real sabe por qué son juguetes:

- **Los LLM predicen tokens, no distribuciones de retornos no estacionarias**: cambia una semilla o dos líneas del prompt y las mismas velas giran de largo a corto; resulta imposible realizar un backtest honesto.
- **El debate multiagente amplifica ruido correlacionado (`r ≈ 0.95`)**: quemar tokens de API y 15 segundos de latencia no crea ventaja estadística independiente.
- **El control de riesgo en prosa muere en los flash crashes**: cuando un mercado cae un 8 % en 15 segundos, las máquinas de estados deterministas y los stops en servidor deben ejecutarse en milisegundos, no esperar un párrafo en streaming.
- **Los backtests sin fricción ocultan la realidad**: ignorar spreads, prioridad de cola, impacto de mercado y carry de funding convierte ideas perdedoras en engañosas curvas de capital a 45 grados.

Un operador individual no puede competir en presupuesto con firmas HFT en FPGAs en colocation ni feeds satelitales millonarios. La arquitectura sostenible para quants independientes es **Pure-Math Multi-Asset CTA para la exposición, máquinas de estados deterministas para la supervivencia y LLM de solo lectura como palanca de investigación**.

### 2. Nuestro cementerio público: 35 estrategias descartadas a plena luz del día

La mayoría de los repositorios cuantitativos borran experimentos fallidos y seleccionan una sola curva para conseguir estrellas. Nosotros publicamos abiertamente nuestro archivo de falsación:

- [`quant_system/data/pit_guard.py`](quant_system/data/pit_guard.py) bloquea físicamente el cargador DuckDB en `<= 2024-12-31`; cualquier intento de tocar los datos reservados `2025+` lanza un error de inmediato.
- [`docs/research/STRATEGY_LIBRARY.md`](docs/research/STRATEGY_LIBRARY.md) y [`falsification_ledger.json`](docs/research/falsification_ledger.json) conservan 7,974 líneas de experimentos prerregistrados en momentum, fundamentales SEC PIT, 9 rondas de ML causal estrictamente purgado, 1.76M de reportes Form 4 y 6 estrategias con opciones. Tras 6 filtros estadísticos y las penalizaciones del Deflated Sharpe Ratio (DSR), solo sobrevivieron **0/35** (cero de 35).
- Sobre 24 MB de libros L2 registrados de Polymarket y 659 liquidaciones reales, demostramos que el viral «arbitraje de 5 minutos entre Binance spot y mercados de predicción» tiene esperanza negativa (la liquidación Chainlink TWAP de 60s ya produce una tasa de desajuste puntual del `8.74%` antes de comisiones dinámicas y selección adversa), y reconstruimos el módulo en torno a creación de mercado en eventos lentos y valoración por superficie de opciones.

### 3. Línea roja de código abierto: abrimos el astillero, nunca las huellas digitales

El trading sistemático independiente es un oficio de varios años. PrismQuant traza una frontera permanente:

- **Código abierto**: toda la pila de ingeniería local-first, el entorno de investigación Lumen OS, el framework de almacén DuckDB, el esqueleto matemático genérico de Pure-Math CTA × Alpha-X, el terminal de trading independiente, PrismVault, la sandbox de plugins, el servidor MCP y las guardas anti-lookahead.
- **Permanentemente privado (nunca publicado)**: **huellas digitales de modelos privados, registros personales de entrenamiento y checkpoints de pesos, así como huellas digitales de estrategias y parámetros en producción real.**

Un repositorio público en GitHub que contenga parámetros listos para operar en real no puede sobrevivir: el crowding y la selección adversa destruirían su ventaja en días. Liberamos el astillero como código abierto para que puedas construir, falsar y evolucionar tu propio Alpha privado.

**La cuantitativa independiente es una maratón de varios años, nunca una carrera de un fin de semana.** «Entrenar» una estrategia personal real de Pure-Math CTA no consiste en ajustar pesos en GPU durante tres horas y lanzar dinero real esa misma noche: una CTA personal probada en batalla suele requerir **6–18 meses (a menudo 1–2 años)** de iteración disciplinada fuera de muestra a través de regímenes de mercado reales:

| Etapa | Horizonte realista | Qué ocurre realmente (por qué no se puede acelerar) |
| :--- | :--- | :--- |
| **Fase 1 · Infraestructura y datos PIT limpios** | **2–4 semanas** *(reducido a ~1 día con PrismQuant)* | Levantar almacenes sin lookahead, contabilidad real de comisiones/slippage/funding, bóveda y corte de emergencia |
| **Fase 2 · Falsación de hipótesis y OOS ciego** | **1–3 meses** | Someter señales a divisiones 80/20 bloqueadas y Walk-Forward: más del 90 % de los backtests vistosos mueren aquí |
| **Fase 3 · Rodaje prospectivo en paper (Paper Soak)** | **3–6 meses** | Operar 24/7 en paper y shadow a través de tendencias, rangos erráticos y desplomes para auditar la brecha de slippage real (Reality Gap) |
| **Fase 4 · Post-entrenamiento en real con microcapital** | **6–12+ meses** | Arriesgar capital mínimo (`$100–$1,000`) ante colas de ejecución reales, cambios de funding y transiciones de régimen antes de escalar tamaño |

PrismQuant te ahorra meses de ingeniería base y errores ocultos de ejecución, pero **ningún código puede saltarse el tiempo real y la disciplina necesarios para demostrar un Alpha genuino fuera de muestra.**

### 4. Por qué nunca soportamos acciones chinas A-Shares ni la Bolsa de Hong Kong

**PrismQuant no soporta acciones chinas A-Shares ni acciones de Hong Kong, no tiene planes de adaptarlas y desaconseja expresamente a los usuarios conectar canales de A-Shares por su cuenta.** Siete barreras estructurales ponen sistemáticamente en desventaja al quant minorista de escritorio:

| Barrera estructural | Impacto en el trading sistemático independiente |
| :--- | :--- |
| **Bloqueo de liquidación `T+1`** | No puedes cerrar una entrada intradía fallida hasta la siguiente sesión, forzando riesgo ciego de gap nocturno |
| **Agujeros negros de límites diarios de precio** | Las colas en límite bajista colapsan la probabilidad de ejecución del stop-loss al `0%`, invalidando los modelos continuos de VaR y drawdown |
| **Venta en corto asimétrica** | El inventario de préstamos para cortos minoristas es escaso, costoso y sujeto a congelaciones regulatorias abruptas, rompiendo diseños long-short neutrales al mercado |
| **Factores de momentum muy difíciles de capturar y vida útil mínima** | Dominado por la caza especulativa de límites alcistas, titulares regulatorios súbitos y rotaciones sectoriales bruscas, el momentum en A-Shares es extremadamente ruidoso y decae en plazos ínfimos |
| **Trampa para capital pequeño (< 2 M RMB / ~280 K USD)** | Sin gran capital (≥ 2 millones de RMB), las barreras de terminales, la fricción, la falta de cobertura y los fondos privados colocalizados convierten al quant minorista en A-Shares prácticamente en regalar dinero a las contrapartes |
| **Terminales cerrados y carrera de colocation** | Terminales Windows propietarios con altos mínimos (QMT/Ptrade) y límites de cancelación frente a colas institucionales FPGA en colocation |
| **Impuesto de timbre de Hong Kong y mid-caps ilíquidas** | El impuesto de timbre bilateral, las tasas y los lotes mínimos empujan la esperanza de la mayoría de estrategias minoristas de media/alta frecuencia a terreno negativo antes del slippage |

PrismQuant concentra el 100 % de su esfuerzo de ingeniería en mercados globales con API abierta, liquidación `T+0` y operativa bidireccional donde los ingenieros independientes compiten en igualdad de condiciones: **acciones de EE. UU., derivados cripto 24/7 y mercados de predicción on-chain**.

---

## Declaración honesta de madurez

- **Listo para investigación y paper trading**: cargador PIT anti-lookahead + guarda air-gap a nivel de proceso, registro de falsación H1–H35 (`0/35` superaron las puertas), entorno **Lumen OS 1.5** (**EDFS** + investigación LLM autónoma Dual-Loop, núcleos Gârleanu & Pedersen 2013 + Man AHL 2015) + almacén DuckDB L2/L3 (datos oficiales platform-first en 4 brókeres EE. UU. y exchanges cripto principales; Binance HTTP 451 con respaldo automático a OKX), motores paper de doble mercado **Pure-Math CTA × Alpha-X v3** + **5 estrategias núcleo** + plugins `.py` personalizados con sandbox AST de 6 puertas (9 líneas base académicas plegadas), **9 módulos JS zero-build (1.712.375 B)** con **8 idiomas (1.124 claves DOM i18n)** en Web y **42 subcomandos CLI**, bóveda Zero-Trust PrismVault, sandbox de plugins en subproceso M2 (`plugin_sandbox.py`) + sandbox de evaluador EDFS a nivel de SO (`edfs/sandbox.py`: Windows AppContainer/Job Object y POSIX, cero `pickle`, JSON IPC estricto), servidor MCP nativo + **13 clientes IA locales**, supervisor M1 / compuerta M3, **216 módulos Python gobernados (25 subpaquetes, 725 aristas, 0 violaciones)** y **942 pruebas automatizadas (142 archivos)**.
- **Rutas de ejecución en real (Experimentales, desactivadas por defecto)**: todo enrutamiento de órdenes reales permanece deshabilitado por defecto tras el endurecimiento de seguridad v0.35.0 (`KILL_SWITCH` real en 7 plataformas cripto cancelando aperturas y preservando stops `reduceOnly`; `client_order_id` determinista con write-ahead + reconciliación de timeouts; tope global estricto `<= 30x` bloqueando `40x`/`125x` incluso en sandbox; TradFi `<= 10x`/fuera de horario `<= 3x`; `LiveBroker` EE. UU. con intenciones fsync write-ahead, protección de generación de concurrencia, liquidación tras ejecución confirmada, exención de `SELL` protectora y monitor independiente de corte `<= 1s`). Ejecuta pruebas prospectivas en paper trading de forma continua durante **30–90 días** (`pquant soak status`), revisa el slippage realizado y los drawdowns, y supera `pquant go-live check` antes de arriesgar capital real.
- **Límites conocidos y niveles honestos de verificación por plataforma (v0.35.0)**: (1) **Nivel 1 (Verificado en real por el mantenedor)**: **Charles Schwab**, **Binance** y **Bybit** han sido verificados directamente por el mantenedor en cuentas reales. **Nivel 2 (Experimental · Solo probado en Mock/Paper)**: **OKX**, **IBKR** y el **enrutamiento real de Polymarket CLOB** implementan los protocolos oficiales y superan pruebas unitarias adversarias, pero **aún no han sido verificados por el mantenedor con fondos reales**; valida primero en paper o con importe mínimo y reporta cualquier diferencia de campos o precisión mediante GitHub Issues. **Nivel 3 (Bloqueado en código a Paper/Solo lectura)**: el desbloqueo real de Bitget sigue bloqueado al no poderse verificar remotamente los permisos de retiro; las entradas reales en Gate.io / KuCoin siguen deshabilitadas sin stops en el exchange; Hyperliquid es solo lectura; Alpaca / Tradier quedan por defecto en modo Paper/Sandbox a nivel de cliente. (2) El flujo WS privado de Binance user-data en solo lectura y la reconciliación periódica de posiciones exchange-vs-local están implementados y desactivados por defecto (nunca envían órdenes). (3) `deploy/cloud-executor/` incluye únicamente plantillas de despliegue y andamiaje firmado del plano de control; no se distribuye ningún demonio en la nube. (4) Sin datos reales en el almacén DuckDB, Lumen OS recurre a datos sintéticos de demostración donde la promoción de campeones y las propuestas en real permanecen deshabilitadas. (5) Los plugins del espacio de trabajo en `.prismquant/plugins/` nunca se ejecutan automáticamente salvo que `PRISMQUANT_TRUST_USER_PLUGINS=1` se configure explícitamente; las estrategias `.py` personalizadas en `runtime/user_strategies/` deben pasar la auditoría obligatoria AST de 6 puertas y anti-lookahead y arrancan en `paper_only`; con autenticación local de administrador habilitada, `/evidence` también queda protegido.

---

## Documentación

- **Guías esenciales (v0.35.0 · EN / ZH)**: [Asset Inventory (`docs/ASSET_INVENTORY.md`)](docs/ASSET_INVENTORY.md) · [Quick Start (`docs/QUICK_START.md`)](docs/QUICK_START.md) · [Data Specification (`docs/DATA_SPECIFICATION.md`)](docs/DATA_SPECIFICATION.md) · [Agent Integration (`docs/AGENT_INTEGRATION.md`)](docs/AGENT_INTEGRATION.md) · [Disclaimer (`docs/DISCLAIMER.md`)](docs/DISCLAIMER.md) · [Data Sources (`docs/DATA_SOURCES.md`)](docs/DATA_SOURCES.md)

- [Libro blanco de arquitectura (`ARCHITECTURE.md`)](ARCHITECTURE.md) · [Plano cuantitativo industrial (`docs/INDUSTRIAL_QUANT_BLUEPRINT.md`)](docs/INDUSTRIAL_QUANT_BLUEPRINT.md)
- [Seguridad y PrismVault (`SECURITY.md`)](SECURITY.md) · [SDK de plugins (`docs/PLUGIN_SDK.md`)](docs/PLUGIN_SDK.md) · [Sandbox de plugins (`docs/SANDBOX.md`)](docs/SANDBOX.md) · [Permisos de plugins (`docs/PLUGIN_SECURITY.md`)](docs/PLUGIN_SECURITY.md) · [Contratos de capas modulares (`docs/MODULE_CONTRACTS.md`)](docs/MODULE_CONTRACTS.md)
- [Afirmaciones y evidencias (`docs/CLAIMS.md`)](docs/CLAIMS.md) · [Realismo de ejecución (`docs/EXECUTION_REALISM.md`)](docs/EXECUTION_REALISM.md) · [Firma de versiones (`docs/RELEASE_SIGNING.md`)](docs/RELEASE_SIGNING.md) · [Manual operativo Go-Live (`docs/GO_LIVE_RUNBOOK.md`)](docs/GO_LIVE_RUNBOOK.md)
- [Guía para principiantes (`docs/BEGINNER_TUTORIAL_EN.md`)](docs/BEGINNER_TUTORIAL_EN.md) · [Manual de trading en real (`docs/LIVE_TRADING_MANUAL_EN.md`)](docs/LIVE_TRADING_MANUAL_EN.md) · [Hojas de referencia CLI (`docs/commands/COMMANDS_EN.txt`)](docs/commands/COMMANDS_EN.txt) · [Manual de usuario (`docs/USER_MANUAL.md`)](docs/USER_MANUAL.md)
- [Archivo de falsación H1–H35 (`docs/research/STRATEGY_LIBRARY.md`)](docs/research/STRATEGY_LIBRARY.md) · [Registro legible por máquina (`falsification_ledger.json`)](docs/research/falsification_ledger.json)
- [Contribuir (`CONTRIBUTING.md`)](CONTRIBUTING.md) · [Licencia Apache-2.0 (`LICENSE`)](LICENSE)

---

> **Descargo de responsabilidad**: PrismQuant está diseñado exclusivamente para investigación en finanzas cuantitativas, formación en ingeniería de software y simulación en papel. Nada en este repositorio constituye asesoramiento de inversión ni garantía de beneficios. Los mercados financieros conllevan un riesgo sustancial de pérdida de capital; cualquier despliegue en real es responsabilidad exclusiva del operador.
