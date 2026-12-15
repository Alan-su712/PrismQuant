<div align="center">

<p>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/banner_dark.svg" />
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/banner_light.svg" />
    <img src="docs/assets/banner_light.svg" width="100%" alt="PrismQuant · Lumen OS 1.5" />
  </picture>
</p>

# PrismQuant · Lumen OS 1.5

### 로컬 퍼스트 오픈소스 퀀트 리서치·체결 OS

**A [PRISM Studio](https://github.com/prismquant-studio) project · Lumen OS 1.5 기반 · 독립 퀀트 트레이더를 위해 설계된 기관급 리서치 및 체결 인프라**

[English](README.md) · [简体中文](README_ZH_CN.md) · [繁體中文](README_ZH_TW.md) · [日本語](README_JA.md) · **한국어** · [Deutsch](README_DE.md) · [Français](README_FR.md) · [Español](README_ES.md)

[![License: Apache-2.0](https://img.shields.io/badge/License-Apache--2.0-2563EB.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg?logo=python&logoColor=white)](pyproject.toml)
[![Lumen OS 1.5: Pure-Math CTA × Alpha-X v3](https://img.shields.io/badge/Lumen%20OS%201.0-Pure--Math%20CTA%20%C3%97%20Alpha--X%20v3-0A9EDC.svg)](ARCHITECTURE.md)
[![i18n: 8 Languages Web & CLI](https://img.shields.io/badge/i18n-8%20Languages%20(Web%20%26%20CLI)-6366F1.svg)](docs/BEGINNER_TUTORIAL_EN.md)
[![LLM Agents: MCP + 13 Clients](https://img.shields.io/badge/LLM%20Agents-MCP%20%C2%B7%2013%20Clients-7C3AED.svg)](ARCHITECTURE.md)
[![Local-First: PrismVault](https://img.shields.io/badge/Local--First-PrismVault-10B981.svg)](SECURITY.md)
[![Markets: US Equities · Crypto · Prediction](https://img.shields.io/badge/Markets-US%20Equities%20%C2%B7%20Crypto%20%C2%B7%20Prediction-F59E0B.svg)](ARCHITECTURE.md)

[PrismQuant란](#prismquant란-무엇인가) · [시스템 아키텍처](#시스템-아키텍처) · [핵심 기능](#핵심-기능) · [빠른 시작](#빠른-시작) · [조선소 가이드](#조선소-가이드-나만의-알파를-구축하는-두-가지-트랙) · [철학 및 레드라인](#엔지니어링-철학과-오픈소스-레드라인) · [성숙도 공개](#성숙도-투명-공개) · [문서](#문서-안내)


<p>
  <a href="docs/CLAIMS.md">
    <img src="docs/assets/evidence_falsification_card.svg" width="100%" alt="PrismQuant 0/35 반증 원장 및 증거 요약" />
  </a>
</p>
</div>

> [!IMPORTANT]
> **v0.31.5 · Lumen OS 1.5 (Razor) 주요 업데이트**: **LLM 불규칙·동적·불공정 스케줄링 메커니즘(EDFS: 이벤트 기반 상태 머신 + 4단계 역경사 조기 중단 퍼널 + 2025+ 에어갭 잠금)**, Crypto Alpha-X Phase 0–2(상장폐지 PIT 아카이브 / 드리프트 감사 / 40× 제거 및 >=5× 리스크 모달), 예측시장 3대 기둥, **Project Razor(홈페이지 핫패스 16.6× 가속)**, TradingView K-라인 및 **13개 로컬 MCP·CLI 완전 동기화**([CHANGELOG.md](CHANGELOG.md) 참조).

---

## PrismQuant란 무엇인가?

**PrismQuant**는 사용자 본인의 머신에서 완전히 자체 호스팅되는 **로컬 퍼스트(Local-First) 오픈소스 퀀트 리서치 및 체결 운영체제**입니다.

시스템 트레이딩의 5대 핵심 축을 단일 로컬 엔지니어링 스택에 통합했습니다. **DuckDB L2/L3 리치 데이터 웨어하우스**, **Lumen OS 5개 모듈 리서치 워크벤치**, **순수 수학 멀티에셋 CTA × Alpha-X 컨벡시티 체결 엔진**, **멀티 마켓 독립 트레이딩 터미널**, 그리고 **PrismVault 제로 트러스트 자격증명 금고 + AI 코딩 에이전트용 네이티브 MCP 인터페이스**로 구성됩니다. 데이터, 전략 코드, API 키, 체결 상태는 단 한 번도 로컬 머신 밖으로 나가지 않으며, 클라우드 수탁이나 VIP 유료 장벽, 블랙박스형 'AI 매매 봇' 과장 광고도 존재하지 않습니다.

| 핵심 축 | PrismQuant 제공 엔지니어링 스택 |
| :--- | :--- |
| **지원 시장** | 미국 주식 및 ETF(Schwab / IBKR / Alpaca / Tradier), 24/7 암호화폐 무기한 선물(Binance / Bybit / OKX 등), 온체인 예측 시장(Polymarket Route A) |
| **의사결정 × 체결** | **Pure-Math CTA × Alpha-X v3**(`1h/4h/1d` 소프트 다중 시계열 합성 + 횡단면 모멘텀 + Bybit/OKX 실제 펀딩비/OI + Ledoit-Wolf QP + 변동성 타게팅) × **`ConvexityExecutionFSM`**(메이커 0.02% 진입 + 서버 측 ATR 스톱 + 본절 확보 후 `+1.80R` 수익 포지션 피라미딩 + 트레일링 수익 잠금) |
| **리서치 OS** | **Lumen OS 1.5**: 로컬 DuckDB L2/L3 웨어하우스, Point-in-Time 미래참조 방지 가드, 안전한 AST 팩터 랩, 실시간 틱 Footprint, 엄격한 인과 4-State HMM, 하드락 80/20 OOS 및 다중 폴드 Walk-Forward 검증 |
| **8개 국어 Web UI & CLI** | Web 대시보드와 CLI 모두에서 **8개 국어 새로고침 없는 실시간 전환**(简中 / 繁中 / EN / 日本語 / 한국어 / Deutsch / Français / Español), 이중 레이어 다이내믹 오로라 펄 화이트/딥 오로라 테마, 트루 프로스티드 글라스 알림 센터 및 탭별 거래소 격리 지원 |
| **보안 및 운영** | **PrismVault**(scrypt + AES-256-GCM + TOTP + HMAC 감사 체인), 격리된 서브프로세스 플러그인 샌드박스, 전역 `KILL_SWITCH`, M1 멀티 서비스 슈퍼바이저, M3 30일 페이퍼 소크 테스트 및 실거래 전환 게이트 |
| **AI 협업** | 네이티브 **STDIO MCP Server**(Claude Code, Cursor, Codex 포함 7개 AI 클라이언트 원클릭 연동) + 읽기 전용 AI 리서치 리뷰어; **LLM은 실거래 주문 라우팅에 어떠한 접근 권한도 갖지 않음** |

---

## 시스템 아키텍처

PrismQuant는 데이터, 리서치, 결정론적 수학 체결, 제로 트러스트 보안, 읽기 전용 AI 도구 계층 사이에 엄격한 계층 격리를 강제합니다.

```mermaid
flowchart TB
    subgraph L1["1. 마켓 데이터 수집 & DuckDB L2/L3 리치 웨어하우스 (PIT 하드락)"]
        D1["미국 주식<br/>Schwab / Yahoo BVC / VIX / OPRA GEX"]
        D2["암호화폐 현물·무기한 선물<br/>Binance Vision (451 우회) · Bybit/OKX 실제 Funding & OI"]
        D3["온체인 & 변동성<br/>Polymarket L2 호가창 · Deribit 옵션 곡면"]
        W[("DuckDB L2/L3 로컬 웨어하우스<br/>+ research/data_layer/guard.py PIT 하드락")]
        D1 & D2 & D3 --> W
    end

    subgraph L2["2. Lumen OS 퀀트 리서치 워크벤치 (80/20 블라인드 OOS)"]
        R1["Overview · 6팩터 횡단면 모멘텀 비교"]
        R2["Features · 실시간 틱 Footprint & 누수 방지 트리 선별"]
        R3["Factor Lab · 안전한 AST 수식 랩 & 다중공선성 행렬"]
        R4["Regime · 엄격 인과 4-State HMM 필터"]
        R5["Strategy · 3단계 리스크 브리지 귀속 분석 & Walk-Forward"]
        W --> R1 & R2 & R3 & R4 & R5
    end

    subgraph L3["3. 결정론적 의사결정 & 컨벡시티 체결 코어"]
        CTA["Pure-Math CTA 브레인<br/>1h/4h/1d 다중 시계열 · Ledoit-Wolf QP · 변동성 타게팅"]
        FSM["Alpha-X ConvexityExecutionFSM<br/>Maker Post-Only · ATR 하드 스톱 · 본절 보호 · 수익 피라미딩"]
        CHRONOS["PrismChronos 64B 고정 레코드 HLC WAL 커널"]
        R5 -->|검증 완료 레시피| CTA --> FSM --> CHRONOS
    end

    subgraph L4["4. 제로 트러스트 보안, 샌드박스 및 운영 감독"]
        VAULT["PrismVault 제로 트러스트 금고<br/>scrypt + AES-256-GCM + TOTP"]
        SANDBOX["격리된 서브프로세스 플러그인 샌드박스<br/>감사 훅 + 최소 권한 매니페스트"]
        OPS["M1 InitSupervisor · M3 소크/실거래 게이트 · 전역 KILL_SWITCH"]
        VAULT & SANDBOX & OPS -. 하드 안전 게이트 .-> FSM
    end

    subgraph L5["5. 인터랙티브 인터페이스 & 읽기 전용 AI 협업"]
        WEB["Web 대시보드 :8770 · Lumen OS 1.5<br/>멀티탭 거래소 격리 · 8개 국어 실시간 전환 · 오로라 글라스"]
        TERM["독립 트레이딩 터미널<br/>종목 혼선 방지 인터랙티브 차트 · L2/L1 호가창 · 4중 실거래 안전 게이트"]
        MCP["네이티브 STDIO MCP Server + 읽기 전용 AI 리뷰어<br/>7개 AI 클라이언트 · 주문 라우팅 권한 제로"]
        WEB & TERM <--> FSM
        MCP -. 읽기 전용 감사 / 리서치 / 운영 .-> L2
    end
```

**결코 타협하지 않는 4가지 역할 분리 경계:**
- **익스포저는 수학이 결정합니다**: `Pure-Math CTA`는 Ledoit-Wolf 공분산 축소와 변동성 타게팅으로 자산 간 비중을 계산합니다. 결정론적이고 환각이 없으며 100% 재현 가능합니다.
- **생존은 상태 머신이 지킵니다**: `ConvexityExecutionFSM`은 하드 스톱, 강제청산 안전거리, 본절 잠금, 무위험 수익 피라미딩을 밀리초 단위로 집행합니다. 리스크 관리를 LLM의 텍스트 응답에 맡기지 않습니다.
- **AI는 읽기 전용 리서치를 가속합니다**: LLM과 MCP 클라이언트는 OOS 성과 저하 감사, 공시 분석, 시스템 진단을 수행하며 실거래 주문 집행과는 물리적으로 완전히 차단됩니다.
- **최종 비상 정지 권한은 인간이 쥡니다**: `PrismVault` + 전역 `KILL_SWITCH` + 4중 실거래 주문 확인을 통해 명령어 한 줄로 키를 봉인하고 모든 실행을 즉시 중단할 수 있습니다.

---

## 핵심 기능

### 1. Lumen OS: '단순 OHLCV'를 넘어선 5대 리서치 랩
- **Overview — 횡단면 및 모멘텀 비교**: 하드락된 **80% 표본 내(IS) / 20% 표본 외(OOS)** 분할 기준에서 6대 핵심 팩터(`CSMOM`, `TSMOM`, `OFI-Mom`, `OI-FR`, `Resid-Mom`, `Micro-Pulse`)를 5분위 수익률 곡선과 롤링 RankIC로 동시 평가합니다.
- **Features — 실시간 틱 Footprint 및 누수 방지 피처 선별**: 실제 테이커 체결 흐름과 가격 체류 시간을 집계해 `VAL / POC / VAH` 가치 영역 이동과 스톱 스윕 흡수 구간을 정량화하며, `TimeSeriesSplit + Embargo + 폴드 내 표준화`를 강제해 OOS 순열 중요도와 PDP를 산출합니다.
- **Factor Lab — 안전한 AST 수식 샌드박스**: `eval` 없는 AST 평가기로 **0–100 결과 컴퍼스**, 8개 핵심 통계 지표(자기상관 보정 `Neff t-stat` 포함), 다중 팩터 공선성 행렬(`|r| ≥ 0.70` 중복 쌍 식별), 영구 저장되는 `Saved Runs`를 즉시 생성합니다.
- **Regime — 엄격한 인과 4-State HMM**: 학습 구간 내에서만 파라미터를 추정하고 전 구간에 순수 전방 필터링 $P(S_t \mid X_{1:t})$을 적용해 **상승 추세 / 하락 추세 / 횡보 / 고변동성** 4개 국면을 전이 행렬 및 국면별 PnL 귀속 분석과 함께 제공합니다.
- **Strategy — 3단계 리스크 브리지 및 24/7 자율 리서치 디스패처**: 수익률을 `Tier 1 원시 시그널 → Tier 2 Ledoit-Wolf + QP + HMM 리스크 브리지 → Tier 3 수수료·시장충격 슬리피지·방향성 펀딩 캐리 차감 후 순 PnL`로 분해하며, 다중 폴드 Walk-Forward와 독립된 **포워드 섀도우 페이퍼 트랙(Shadow Paper Track)** 원클릭 승격을 지원합니다.

### 2. 멀티 마켓 엔진 및 독립 트레이딩 터미널
- **멀티탭 격리 웹 터미널(`http://127.0.0.1:8770/`)**: Web UI와 CLI 모두에서 새로고침 없는 **8개 국어 실시간 전환**(简体中文 / 繁體中文 / English / 日本語 / 한국어 / Deutsch / Français / Español)을 지원합니다. 맑은 펄 화이트·딥 오로라 이중 레이어 다이내믹 오로라 테마, 트루 프로스티드 글라스 알림 센터, 옵티컬 플래그십 '시스템 정보' 패널을 탑재했으며, 엄격한 탭별 거래소 격리(`?venue=schwab`와 `?venue=binance` 동시 병렬 운용)를 제공합니다.
- **미국 주식(TradFi)**: Schwab / IBKR / Alpaca / Tradier 연동 및 기본 전략 `pure_math_cta` 탑재(로컬 LLM 하드 의존성 제로, 방어 레그 `SHY`는 단일 종목 2% 상한 면제). 이 밖에도 `broad_quant_50`, `intraday_pulse` 및 `alpha_stock_swing`(엄격 인과 순수 수학 베이스라인)을 제공합니다.
- **24/7 암호화폐 파생상품(Crypto Omni)**: 지역 차단(451)에 강한 `binance.vision` 현물/오더플로우 수집 + Bybit V5 / OKX V5 실제 펀딩비·미결제약정(OI) 자동 페일오버를 지원합니다. 기본으로 **`low_friction_mtf_1h_v3_derivs`**를 실행하며(소프트 `1h/4h/1d` 다중 시계열 CTA, 12시간 저마찰 리밸런싱 제어, 횡보장 진입 차단, Maker `0.02%` 지정가 진입, 본절 확보 후 `+1.80R` 무위험 수익 피라미딩), 종목 전환 시 혼선을 방지하는 고정 툴바 인터랙티브 캔들 차트와 하부 엔진 `PrismChronos` 64B 고정 레코드 HLC WAL 커널을 탑재했습니다(개발 머신 실측 쓰기 ~3.8M eps / 검증 ~12.7M eps, `pquant chronos-bench`로 재현 가능).
- **독립 트레이딩 터미널**: 다중 타임프레임 인터랙티브 차트(SMA/EMA/BOLL/VWAP/MACD/RSI), 전 종목 즉시 검색, Binance 공개 WS L2 depth10 + aggTrade 실시간 스트림, `feed_source`를 명시한 미국 주식 L1 프록시 호가, 4중 실거래 안전 게이트(`KILL_SWITCH` + `PrismVault` + 단일 주문 한도 + 정확한 티커 재입력 확인)를 제공합니다.
- **예측 시장(Route A)**: 659개 실거래 마켓에서 'Binance 현물 vs 5분 Polymarket 차익거래'를 실증 반증한 뒤 전면 재설계했습니다. Deribit 옵션 곡면 프라이싱, 무수수료 저속 이벤트 LP 마켓메이킹, 전 레그 검증 기반 멀티레그 차익거래에 집중합니다.

### 3. 제로 트러스트 보안, 서브프로세스 샌드박스 및 AI 에이전트 협업
- **PrismVault**: 로컬 scrypt + AES-256-GCM 암호화 저장소, TOTP 2FA, 위변조 탐지 HMAC 감사 체인, 시간제 자동 봉인 또는 영구 로컬 해제, 메모리 키 즉시 영점화(Zeroization)를 지원합니다.
- **격리된 서브프로세스 플러그인 샌드박스(M2)**: 최소 권한 `plugin.json` 매니페스트 하에서 CPython 감사 훅이 미선언 파일시스템/네트워크/서브프로세스 호출(`os.open` 쓰기 플래그 및 심볼릭 링크 탈출 포함)을 차단합니다.
- **네이티브 STDIO MCP Server + 7개 AI 클라이언트**: `pquant agent init --client all` 명령 하나로 Claude Code, Cursor, Codex, Antigravity, OpenCode, Pi, DeepSeek Harness 설정과 스킬 팩을 일괄 구성합니다(기본값은 Tier-0 읽기 전용).

---

## 빠른 시작

> 📋 **복사해 바로 쓰는 3개 국어 플레인텍스트 CLI 치트시트**:  
> [English (`COMMANDS_EN.txt`)](docs/commands/COMMANDS_EN.txt) · [简体中文 (`COMMANDS_ZH_CN.txt`)](docs/commands/COMMANDS_ZH_CN.txt) · [繁體中文 (`COMMANDS_ZH_TW.txt`)](docs/commands/COMMANDS_ZH_TW.txt)

### ⚡ 5초 무키(Zero-Key) 체험 데모

증권사 계좌나 API 키가 전혀 필요 없습니다. 클론 후 2초 만에 수학 연산자, PIT 미래참조 방지 가드, 호가 큐 시뮬레이터를 검증할 수 있습니다(인터랙티브 노트북 [`examples/PrismQuant_Math_and_PIT_Quickstart.ipynb`](examples/PrismQuant_Math_and_PIT_Quickstart.ipynb)에서도 실행 가능):

```bash
git clone https://github.com/Alan-su712/PrismQuant.git
cd PrismQuant
python examples/quickstart_demo.py
```

### 🚀 5분 로컬 환경 구축 (Python ≥ 3.11)

```bash
git clone https://github.com/Alan-su712/PrismQuant.git
cd PrismQuant

python -m venv .venv
# Windows PowerShell: .\.venv\Scripts\Activate.ps1
# Linux / macOS:      source .venv/bin/activate
pip install --upgrade pip && pip install -e .
# 선택 사항: CPU 가속 (Numba HMM 커널; 3k 봉 백테스트 9.7s → 1.6s)
# pip install -e ".[accel-cpu]"

# 1. 로컬 DuckDB 웨어하우스 초기화 (오프라인 데모 또는 실제 1h 봉 + Bybit/OKX Funding & OI)
pquant data init --demo --market all
# pquant data sync --market crypto --interval 1h --limit 2000
pquant data status

# 2. M1 감독 하에 Web 대시보드 (8770) + 미주/암호화폐 듀얼 모의투자 엔진 실행
pquant up --all-markets --port 8770

# 3. 격리된 멀티탭 워크스페이스 동시 접속
#    미국 주식: http://127.0.0.1:8770/?venue=schwab
#    Binance:   http://127.0.0.1:8770/?venue=binance
```

### 일상 운영, 백테스트 및 게이트 검증 명령어

```bash
pquant service status                          # 대시보드 및 듀얼 마켓 모의투자 데몬 상태 확인
pquant service logs --name dashboard --tail 80 # 서비스 실시간 로그 조회
pquant service stop                            # 감독 중인 전체 스택 안전 종료
pquant backtest --mode cta --market crypto --interval 1h --limit 2000  # 고속 CLI CTA 백테스트
pquant reset-paper                             # 기존 원장 아카이브 후 $10,000로 모의계좌 초기화
pquant console --lang ko                       # 8개 국어 인터랙티브 개발자 콘솔 (zh-CN/zh-TW/en/ja/ko/de/fr/es)
pquant soak status && pquant go-live check     # 30일 소크 테스트 증빙 및 실거래 준비 게이트 점검
pquant mcp                                     # 네이티브 STDIO MCP Server 시작
pquant health                                  # 100% 읽기 전용 전체 시스템 상태 점검
```

<details>
<summary><strong>⚡ 펼쳐보기: Windows 자동 시작 · Makefile · Docker · Vault / 샌드박스 / 도메인별 프록시</strong></summary>

#### Windows 자동 시작 (PowerShell 템플릿)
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

#### Vault, AI 에이전트, 플러그인 샌드박스 및 채널 연결 진단
```bash
pquant vault --action status         # PrismVault 봉인 상태 및 HMAC 감사 체인 조회
pquant vault --action seal           # Vault 즉시 봉인, 메모리 키 영점화 및 모의투자 강제 전환
pquant kill && pquant resume         # 전역 KILL_SWITCH 발동 / 해제
pquant agent init --client all       # 7개 AI 클라이언트용 MCP 설정 및 SKILL.md 일괄 생성
pquant plugin audit                  # 플러그인 권한 매니페스트 감사
pquant plugin sandbox --path plugins/example_volatility_guard --method health
pquant channel-doctor                # 채널별 직결/프록시 연결성 진단 (--json 지원)
pquant release-audit                 # 릴리스 전 민감 데이터·가중치·키 유출 점검
```

#### 도메인별 프록시 라우팅 (선택 사항)
```powershell
$env:PRISMQUANT_PROXY_RULES = "api.schwabapi.com=direct;*.binance.com=proxy;*.yahoo.com=proxy"
# 또는 .runtime/proxy_rules.json 작성: {"rules": ["api.schwabapi.com=direct", "*.binance.com=proxy"]}
```

</details>

---

## 조선소 가이드: 나만의 알파를 구축하는 두 가지 트랙

PrismQuant가 오픈소스로 공개하는 것은 실전 파도를 견뎌내는 **'조선소'**이지, 일주일 만에 크라우딩으로 소멸하는 '만능 수익 파라미터'가 아닙니다. 로컬 AI와 협업해 빠르게 아이디어를 검증하려는 독립 트레이더든, 제1원리부터 결정론적 엔진을 직접 설계하는 전문 퀀트·시스템 엔지니어든 아래의 **두 가지 트랙**을 따라 나만의 프라이빗 알파를 안전하게 통합할 수 있습니다. **`.prismquant/plugins/` 아래에 둔 비공개 플러그인은 기본적으로 `.gitignore`에 의해 격리되므로, 업스트림 업데이트를 매끄럽게 따라가면서도 고유한 전략 지문을 100% 비공개로 지킬 수 있습니다.**

### 트랙 A · 독립 트레이더 및 빠른 프로토타이핑 (로컬 AI Coding Agent 협업 5단계 루프)

LLM에게 실거래 `BUY/SELL` 주문을 맡기는 '가짜 AI 매매 봇'과는 정반대입니다. PrismQuant의 올바른 활용법은 **로컬 AI Coding Agent가 결정론적 순수 수학 플러그인을 작성하게 하고, 조선소의 PIT 미래참조 방지 잠금, 서브프로세스 샌드박스, 모의 소크 테스트 게이트로 과최적화 아이디어를 가차 없이 걸러내는 것**입니다.

1. **로컬 AI Coding Agent 원클릭 연동 (실거래 주문 권한 물리적 제로)**:
   ```bash
   # Claude Code / Cursor / Codex / Antigravity / OpenCode / Pi / DeepSeek Harness용 네이티브 MCP 설정 및 SKILL.md 생성
   pquant agent init --client all
   ```
   연동이 끝나면 AI 에이전트는 로컬 데이터 웨어하우스 읽기 전용 조회, 백테스트 실행 및 진단을 자동으로 수행할 수 있으며, **아키텍처 수준에서 실거래 발주 키와 물리적으로 격리됩니다**.
2. **비침습형 전략 / 리스크 플러그인 스캐폴드 생성** (코어 소스 코드 수정 불필요):
   ```bash
   # 공개 공유용은 plugins/, 비공개 핵심 전략은 .prismquant/plugins/에 배치 (Git 오업로드 원천 차단)
   pquant plugin scaffold my_cta_alpha --kind strategy_operator
   ```
3. **로컬 AI 에이전트에 그대로 붙여넣어 협업 개발 시작** (복사해 바로 쓰는 골든 프롬프트):
   > *"먼저 `docs/PLUGIN_SDK.md`, `quant_system/research_os/cta_engine.py`, 그리고 예제 플러그인 `plugins/example_volatility_guard/`를 읽어줘. `.prismquant/plugins/my_cta_alpha/` 경로에 엄격한 인과성(미래참조 제로)을 지키는 다중 기간 모멘텀 + 펀딩비 CTA 연산자를 구현하고, pytest 단위 테스트를 추가한 뒤 `pquant backtest`와 `pquant plugin sandbox`로 아웃오브샘플 검증을 돌려서 샤프 비율, 최대낙폭(MDD), 회전율 마찰 비용, 과최적화 리스크 진단을 보고해 줘."*
   - 팁: 플러그인으로 패키징하기 전에 웹 **Lumen OS 1.5 → Factor Lab**에서 `eval` 없는 안전한 AST 수식으로 **0–100 팩터 컴퍼스**와 다중공선성 행렬을 1초 만에 뽑아 유효한 아이디어를 먼저 선별할 수도 있습니다.
4. **조선소 3단계 '하드 품질 게이트' 통과** (과최적화된 가짜 알파의 99%를 사전 폐기):
   ```bash
   pquant backtest --mode cta --market crypto --interval 1h --limit 2000   # 블라인드 80/20 OOS + 현실 마찰 비용 검증
   pquant plugin audit                                                    # 최소 권한 매니페스트 감사
   pquant plugin sandbox --path plugins/my_cta_alpha --method health      # 격리된 서브프로세스 샌드박스 검증
   ```
5. **섀도우 모의 운용 → 30–90일 페이퍼 소크 테스트 → 실거래 전환 게이트**:
   Lumen OS Strategy에서 원클릭으로 **Forward Shadow Paper Track**에 승격해 백테스트 대비 실시장 슬리피지 격차(Reality Gap)를 추적하고, 30–90일 연속 소크 테스트를 거친 뒤 `pquant soak status && pquant go-live check`의 모든 항목을 통과한 후 소액 실거래를 검토합니다.

### 트랙 B · 전문 퀀트 리서처 및 시스템 엔지니어 (코드 레벨 커널 확장 경로)

결정론적 알파 엔진, 커스텀 리스크 오버레이, 미시구조 시뮬레이터, 독립 배포 전략 패키지를 직접 구현하는 숙련된 개발자를 위한 확장 경로입니다(전체 프로토콜 명세는 [`docs/PLUGIN_SDK.md`](docs/PLUGIN_SDK.md) 참고):

1. **`PrismPlugin` 프로토콜 구현 (6대 마이크로커널 확장 포인트, 핫 리로드 및 `pip` 독립 배포 지원)**
   - 6가지 `PluginKind`: `strategy_operator`(커스텀 팩터/가중치 엔진), `risk_hook`(단방향 리스크 축소만 허용—`size_scale ∈ [0.0, 1.0]`, `KILL_SWITCH` 우회 물리적 불가), `agent_channel`(커스텀 읽기 전용 MCP 도구 등록), `data_feed`(시세/대체 데이터 피드), `venue_adapter`(신규 증권사/거래소 어댑터), `compute_backend`(CPU/GPU 연산 백엔드).
   ```python
   # plugins/my_cta_alpha/plugin.py (또는 비공개 .prismquant/plugins/my_cta_alpha/plugin.py)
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
           # 엄격한 인과성: context 내 확정된 과거 봉 데이터만 사용하며 미래 봉 참조 절대 금지
           return {"ok": True, "plugin_id": self.manifest.plugin_id, "signals": {...}}

       def evaluate_risk(self, intent: dict) -> RiskHookDecision:
           # RISK_HOOK은 size_scale ∈ [0.0, 1.0]을 강제 (축소 또는 거부만 허용)
           return RiskHookDecision(action="TIGHTEN", reason="VOL_SPIKE", size_scale=0.6)

   def register_plugins(registry) -> None:
       registry.register(MyCtaOperator())
   ```
   - 비공개 또는 커뮤니티 확장을 독립 Python 패키지로 배포하려면 자체 `pyproject.toml`에 `[project.entry-points."prismquant.plugins"]`를 선언하십시오. `pip install`만으로 메인 커널에 자동 마운트됩니다.
2. **코어 전략 레지스트리, 읽기 전용 리스크 오버레이 및 2단계 큐 시뮬레이션 직결**
   - **미국 주식 전략 확장**: [`quant_system/strategy/registry.py`](quant_system/strategy/registry.py)의 `StrategySpec` 계약에 따라 엄격한 인과 순수 함수 `target_fn(bars, held) -> dict[str, float]`를 등록하거나, [`quant_system/strategy/lab_risk_overlay.py`](quant_system/strategy/lab_risk_overlay.py)(RMT Fisher-Rao / 10D 다양체 / OPRA GEX & SEC 8-K / Chronos 연쇄 급락 방어)를 참고해 읽기 전용 수학적 리스크 밸브를 결합할 수 있습니다.
   - **암호화폐 미시구조 및 중·고빈도 리서치**: [`cta_engine.py`](quant_system/research_os/cta_engine.py) × [`ConvexityExecutionFSM`](quant_system/prism_core/alpha_x/execution_fsm.py)에 직접 연결하고, [`queue_sim.py`](quant_system/prism_core/alpha_x/queue_sim.py)(엄격한 Price-Time Priority 호가 큐 매칭)와 [`two_stage_sim.py`](quant_system/research_os/two_stage_sim.py)로 지연 시간 주입 및 Maker 대기열 체결 스트레스 테스트를 수행할 수 있습니다.
3. **필수 엔지니어링 및 통계 회귀 CI 파이프라인 (로컬 & CI 원스톱 검증)**
   ```bash
   python scripts/check_module_contracts.py                               # 254개 모듈 AST 계층 계약 위반 0건 검증
   ruff check --select F,E9 quant_system prismquant tests examples        # 치명적 문법·미정의 결함 제로
   pytest -q -m "not slow" tests/quant_system/                            # 910+ 전체 저장소 회귀 테스트
   pquant plugin audit && pquant release-audit                            # 최소 권한 감사 + 비공개 데이터 유출 차단
   ```

---

## 엔지니어링 철학과 오픈소스 레드라인

### 1. 왜 독립 퀀트는 'AI 매매 봇'이 아닌 'Pure-Math CTA + 읽기 전용 LLM'을 선택해야 하는가

GitHub에는 무료 일봉 데이터를 LLM에 넣고 역할극을 하는 '애널리스트 에이전트' 네 명에게 줄글로 토론시킨 뒤 `BUY` 또는 `SELL`에 투표하게 만드는 '자율 AI 퀀트' 대시보드가 넘쳐납니다. 실제 슬리피지를 겪어본 트레이더라면 이런 구조가 장난감에 불과한 이유를 금방 알 수 있습니다.

- **LLM은 토큰을 예측할 뿐, 비정상(non-stationary) 수익률 분포를 예측하지 못합니다**: 난수 시드나 프롬프트 두 줄만 바꿔도 같은 차트가 롱에서 숏으로 뒤집히며, 정직한 백테스트 자체가 불가능합니다.
- **멀티 에이전트 토론은 상관계수 `r ≈ 0.95`의 동종 노이즈를 증폭할 뿐입니다**: API 토큰과 십수 초의 지연 시간을 태워도 독립적인 통계적 우위(엣지)는 생기지 않습니다.
- **자연어 리스크 제어는 플래시 크래시에서 무너집니다**: 15초 만에 8% 급락하는 순간에는 결정론적 상태 머신과 서버 측 스톱이 밀리초 단위로 포지션을 정리해야 합니다. 스트리밍 텍스트 경고가 끝날 때까지 기다릴 여유는 없습니다.
- **무마찰 백테스트는 현실을 가립니다**: 스프레드, 호가 큐 우선순위, 시장 충격, 펀딩 캐리를 무시하면 손실 전략도 그럴듯한 45도 우상향 수익 곡선으로 둔갑합니다.

개인은 코로케이션 FPGA나 수백만 달러짜리 대체 데이터로 HFT 기관과 경쟁할 수 없습니다. 독립 퀀트를 위한 지속 가능한 아키텍처는 **익스포저를 결정하는 Pure-Math 멀티에셋 CTA, 생존을 지키는 결정론적 상태 머신, 리서치 레버리지를 높이는 읽기 전용 LLM**입니다.

### 2. 공개 '반증의 무덤': 35개 전략을 대낮에 폐기하다

대부분의 퀀트 저장소는 실패한 실험을 지우고 보기 좋은 수익 곡선 하나만 골라 스타를 모읍니다. 우리는 반증 아카이브를 투명하게 공개합니다.

- [`quant_system/data/pit_guard.py`](quant_system/data/pit_guard.py)는 DuckDB 로더 계층에서 조회 상한을 `<= 2024-12-31`로 물리 잠금하며, `2025+` 봉인 홀드아웃 데이터에 접근하려는 시도가 감지되는 즉시 오류를 발생시킵니다.
- [`docs/research/STRATEGY_LIBRARY.md`](docs/research/STRATEGY_LIBRARY.md)와 기계 판독 원장 [`falsification_ledger.json`](docs/research/falsification_ledger.json)은 모멘텀, SEC PIT 펀더멘털, 엄격히 퍼징(Purged)된 인과 ML 9라운드, 176만 건의 Form 4 내부자 거래 공시, 6개 옵션 전략에 걸친 7,974줄의 사전 등록 실험을 보존합니다. 6단계 통계 게이트와 디플레이티드 샤프 비율(DSR) 페널티를 거친 결과, **35개 가설 중 0/35만이 생존(전부 반증)**했습니다.
- 직접 녹화한 24 MB의 Polymarket L2 호가창과 659건의 실제 정산을 대조한 결과, 유행하던 'Binance 현물 vs 5분 예측 시장 차익거래'는 음(-)의 기대값을 가짐을 입증했습니다(Chainlink 60s TWAP 정산으로 인해 동적 수수료와 역선택을 차감하기 전에도 단일 시점 오판율이 `8.74%`에 달함). 이를 근거로 저속 이벤트 마켓메이킹과 옵션 곡면 프라이싱 중심으로 전면 재구축했습니다.

### 3. 오픈소스 레드라인: 조선소는 공개하되, 개인 지문은 절대 공개하지 않는다

독립 시스템 트레이딩은 수년에 걸친 장인정신의 영역입니다. PrismQuant는 변치 않는 경계선을 긋습니다.

- **오픈소스로 공개하는 것**: 로컬 퍼스트 전체 엔지니어링 스택, Lumen OS 리서치 워크벤치, DuckDB 웨어하우스 프레임워크, Pure-Math CTA × Alpha-X의 범용 수학 골격, 독립 트레이딩 터미널, PrismVault, 플러그인 샌드박스, MCP Server, 미래참조 방지 가드.
- **영구 비공개(절대 미공개)**: **개인 모델 지문(Private Model Fingerprints), 개인 학습 기록 및 가중치 체크포인트, 실거래 운용 전략·파라미터 지문.**

누구나 바로 수익을 낼 수 있는 실전 파라미터 지문이 공개 GitHub 저장소에 올라오면 결코 살아남을 수 없습니다. 크라우딩과 역선택이 며칠 만에 그 엣지를 소멸시키기 때문입니다. 우리는 당신만의 고유한 프라이빗 알파를 구축·반증·진화시킬 수 있도록 '조선소'를 오픈소스로 제공합니다.

**개인 퀀트는 수년 단위의 긴 마라톤이며 '설치 첫날부터 자동 수익' 같은 지름길은 존재하지 않습니다.** 순수 수학 CTA의 진정한 '훈련'은 GPU로 3시간 학습시키고 끝나는 과정이 아닙니다. 실제 상승·하락·횡보장을 버텨내는 개인 CTA 전략을 완성하려면 통상 **6–18개월(종종 1–2년 이상)**의 엄격한 표본외 전방 검증이 필요합니다.

| 단계 | 현실적 소요 기간 | 서둘러서는 안 되는 이유 (핵심 검증 과정) |
| :--- | :--- | :--- |
| **Phase 1 · 인프라 및 클린 PIT 데이터 웨어하우스** | **2–4주** *(PrismQuant로 약 1일로 단축)* | 미래참조 차단 데이터 계층, 실제 수수료·슬리피지·펀딩비 회계, 금고 및 긴급 정지 체계 구축 |
| **Phase 2 · 가설 반증 및 블라인드 OOS** | **1–3개월** | 잠긴 80/20 분할과 Walk-Forward 반복 반증 — 그럴듯한 백테스트의 90% 이상이 이 단계에서 탈락 |
| **Phase 3 · 모의투자 전방 소크(Paper Soak)** | **3–6개월** | 24/7 모의·섀도우 실행으로 추세·톱니 횡보·급락 국면을 통과하며 실제 슬리피지 괴리(Reality Gap)와 최대낙폭 점검 |
| **Phase 4 · 극소액 실전 사후 훈련 및 교정** | **6–12개월+** | 극소액 실자금(`$100–$1,000`)으로 실제 체결 대기열·펀딩비 변화·심리 압박을 견디며 완전한 시장 사이클을 통과한 뒤 점진적 증액 |

PrismQuant는 수개월의 인프라 삽질과 숨은 실행 버그를 줄여주지만, **진짜 표본외 알파를 증명하는 데 필요한 시간과 리스크 규율은 어떤 코드도 대신 건너뛰어 줄 수 없습니다.**

### 4. 왜 중국 A주와 홍콩 주식을 지원하지 않는가

**PrismQuant는 중국 A주와 홍콩 주식을 지원하지 않으며 향후 지원 계획도 없고, 사용자가 직접 A주 브로커 채널을 연동하는 것 역시 강력히 권장하지 않습니다.** 아래 7가지 구조적 장벽 때문에 데스크톱 기반 개인 퀀트가 구조적으로 불리한 환경에 놓이기 때문입니다.

| 구조적 장벽 | 독립 시스템 트레이딩에 미치는 실질적 타격 |
| :--- | :--- |
| **`T+1` 결제 잠금** | 장중 진입 논리가 무너져도 당일 청산할 수 없어 무방비 오버나이트 갭 리스크를 떠안게 됨 |
| **가격제한폭(하한가) 유동성 블랙홀** | 연속 하한가 잔량 적체 시 손절 주문 체결 확률이 `0%`로 추락해 연속 가격 가정 기반의 VaR 및 낙폭 모델이 무력화됨 |
| **비대칭 공매도 규제** | 개인 대주 물량은 희소하고 비용이 높으며 정책 판단으로 돌연 중단될 수 있어 마켓 뉴트럴 롱숏 설계가 붕괴됨 |
| **모멘텀 팩터 추출 극난도 및 초단기 수명** | 투기성 상한가 추격·돌발 정책·격렬한 섹터 순환이 지배해 순수 모멘텀 팩터를 정제하기가 매우 어렵고, 팩터 유효 기간(반감기)도 극도로 짧아 즉시 반전·무력화됨 |
| **대형 자금(200만 위안 이상) 미만의 자금 헌납 구조** | 200만 위안(약 28만 달러) 이상의 자금 규모·저비용 분산·헤지 수단 없이 진입하면 폐쇄형 단말 장벽과 코로케이션 사모펀드 수확에 밀려 사실상 시장에 돈을 바치는 구조가 됨 |
| **폐쇄형 단말과 코로케이션 군비 경쟁** | 높은 문턱의 전용 Windows 단말(QMT/Ptrade)과 엄격한 취소 제한으로는 거래소 코로케이션 기관 FPGA 큐와 경쟁 불가 |
| **홍콩 주식 인지세 및 중소형주 유동성 단층** | 양방향 인지세·각종 수수료·매매 단위(Board Lot) 제약으로 대다수 중·고빈도 개인 전략은 슬리피지 반영 전부터 기대값이 음수로 전환 |

PrismQuant는 모든 엔지니어링 역량을 표준 API가 개방되고 `T+0` 양방향 자유 손절이 가능한 공정한 글로벌 시장 — **미국 주식, 24/7 암호화폐 파생상품, 온체인 예측 시장** — 에 100% 집중합니다.

---

## 성숙도 투명 공개

- **리서치 및 모의투자 즉시 사용 가능**: PIT 미래참조 방지 로더, H1–H35 반증 원장, **Lumen OS 1.5** 5개 모듈 워크벤치 + DuckDB L2/L3 웨어하우스(지역 차단 내성 Bybit/OKX Funding & OI 포함), 미주/암호화폐 듀얼 마켓 **Pure-Math CTA × Alpha-X v3** 모의투자 엔진, **8개 국어** Web/CLI 터미널 및 독립 트레이딩 터미널, PrismVault 제로 트러스트 금고, 서브프로세스 플러그인 샌드박스, 네이티브 MCP Server + 7개 클라이언트 스킬 팩, M1 슈퍼바이저 / M3 소크 테스트 및 실거래 게이트, 그리고 910+개의 Pytest 회귀 테스트.
- **실거래 주문 경로(실험 단계, 기본 비활성화)**: 모든 실거래 주문 라우팅은 기본값으로 잠겨 있습니다. 실제 자금을 투입하기 전에 최소 **30–90일** 연속으로 모의 포워드 검증(`pquant soak status`)을 수행해 실제 슬리피지와 최대낙폭을 점검하고 `pquant go-live check`를 통과하십시오.
- **알려진 경계 및 제약(v0.11.0)**: (1) 암호화폐 거래소 중 실전 적대적 검증을 마친 곳은 Binance / Bybit / OKX뿐입니다. Bitget은 원격 출금 권한 검증이 불가해 실거래 해제를 차단 유지하며, Gate.io / KuCoin은 거래소 측 스톱 미구현으로 실거래 진입을 비활성화했고, Hyperliquid는 읽기 전용, Alpaca / Tradier는 클라이언트 수준 연동만 지원합니다. (2) Binance 읽기 전용 프라이빗 사용자 데이터 WS 및 주기적 거래소-로컬 포지션 대사는 구현되어 있으나 기본 비활성화 상태입니다(주문을 발주하지 않음). (3) `deploy/cloud-executor/`는 배포 템플릿과 서명된 컨트롤 플레인 스캐폴딩만 제공하며 클라우드 실행 데몬은 포함하지 않습니다. (4) 로컬 DuckDB 실제 데이터가 없을 경우 Lumen OS는 합성 데모 데이터로 폴백하며, 이 모드에서는 챔피언 승격과 실거래 제안이 비활성화됩니다. (5) 워크스페이스 `.prismquant/plugins/` 하위 사용자 플러그인은 `PRISMQUANT_TRUST_USER_PLUGINS=1`을 명시적으로 설정하지 않는 한 자동 실행되지 않습니다.

---

## 문서 안내

- **핵심 가이드 (v0.31.5 · EN / ZH)**: [Asset Inventory (`docs/ASSET_INVENTORY.md`)](docs/ASSET_INVENTORY.md) · [Quick Start (`docs/QUICK_START.md`)](docs/QUICK_START.md) · [Data Specification (`docs/DATA_SPECIFICATION.md`)](docs/DATA_SPECIFICATION.md) · [Agent Integration (`docs/AGENT_INTEGRATION.md`)](docs/AGENT_INTEGRATION.md) · [Disclaimer (`docs/DISCLAIMER.md`)](docs/DISCLAIMER.md) · [Data Sources (`docs/DATA_SOURCES.md`)](docs/DATA_SOURCES.md)

- [아키텍처 백서 (`ARCHITECTURE.md`)](ARCHITECTURE.md) · [산업급 퀀트 청사진 (`docs/INDUSTRIAL_QUANT_BLUEPRINT.md`)](docs/INDUSTRIAL_QUANT_BLUEPRINT.md)
- [보안 및 PrismVault (`SECURITY.md`)](SECURITY.md) · [플러그인 SDK (`docs/PLUGIN_SDK.md`)](docs/PLUGIN_SDK.md) · [플러그인 샌드박스 (`docs/SANDBOX.md`)](docs/SANDBOX.md) · [플러그인 권한 모델 (`docs/PLUGIN_SECURITY.md`)](docs/PLUGIN_SECURITY.md) · [모듈 계층 계약 (`docs/MODULE_CONTRACTS.md`)](docs/MODULE_CONTRACTS.md)
- [주장과 근거 (`docs/CLAIMS.md`)](docs/CLAIMS.md) · [체결 현실성 모델 (`docs/EXECUTION_REALISM.md`)](docs/EXECUTION_REALISM.md) · [릴리스 서명 (`docs/RELEASE_SIGNING.md`)](docs/RELEASE_SIGNING.md) · [실거래 전환 런북 (`docs/GO_LIVE_RUNBOOK.md`)](docs/GO_LIVE_RUNBOOK.md)
- [입문자 가이드 (`docs/BEGINNER_TUTORIAL_EN.md`)](docs/BEGINNER_TUTORIAL_EN.md) · [실거래 매뉴얼 (`docs/LIVE_TRADING_MANUAL_EN.md`)](docs/LIVE_TRADING_MANUAL_EN.md) · [CLI 치트시트 (`docs/commands/COMMANDS_EN.txt`)](docs/commands/COMMANDS_EN.txt) · [사용자 매뉴얼 (`docs/USER_MANUAL.md`)](docs/USER_MANUAL.md)
- [H1–H35 반증 아카이브 (`docs/research/STRATEGY_LIBRARY.md`)](docs/research/STRATEGY_LIBRARY.md) · [기계 판독 원장 (`falsification_ledger.json`)](docs/research/falsification_ledger.json)
- [기여 가이드 (`CONTRIBUTING.md`)](CONTRIBUTING.md) · [Apache-2.0 라이선스 (`LICENSE`)](LICENSE)

---

> **면책 고지**: PrismQuant는 정량 금융 리서치, 소프트웨어 엔지니어링 교육 및 모의투자 시뮬레이션만을 목적으로 제작되었습니다. 본 저장소의 어떠한 내용도 투자 자문이나 수익 보장을 구성하지 않습니다. 금융 시장에는 상당한 원금 손실 위험이 따르며, 모든 실거래 운용에 대한 판단과 책임은 전적으로 사용자 본인에게 있습니다.
