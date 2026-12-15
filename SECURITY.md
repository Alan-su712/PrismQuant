# Security Policy / 安全策略

PrismQuant is built on a **Local-First, Zero-Cloud Telemetry** security model. All market data processing, mathematical manifold calculations, paper/live execution ledgers, and credential encryption occur strictly on your local host. An **optional self-hosted cloud execution plane** (`deploy/cloud-executor/`) can be deployed by the user, but the cloud daemon is not shipped or enabled by default; no telemetry is ever uploaded to the maintainers.

---

## 1. Local-First Credential Encryption（本机凭据加密机制）

### Current Cross-Platform Implementation (`quant_system/secrets_store.py`)
- **Windows DPAPI Hardware-Bound Storage (`AQS1`)**:
  - Sensitive credentials (Schwab App Key/Secret, IBKR account ID, Binance/Bybit/OKX API keys, Polymarket private key, and LLM API keys) are encrypted using Windows `crypt32.dll` (`CryptProtectData` with `CRYPTPROTECT_UI_FORBIDDEN = 0x1`) and prefixed with magic header `AQS1`.
  - Encrypted blobs are stored outside the repository tree under `%LOCALAPPDATA%\AIQuant\` (or `%LOCALAPPDATA%\PrismQuant\` for fresh installs; customizable via `PRISMQUANT_SECRETS_DIR`) in `app-secrets.dpapi`, written atomically via `tempfile` + `os.fsync` + `os.replace` under a `FileLock`.
- **Linux / macOS / Docker Cross-Platform NIST `AES-256-GCM` Envelope (`PQS2`)**:
  - On POSIX hosts, `secrets_store.py` uses NIST-standard **`AES-256-GCM`** (`cryptography.hazmat.primitives.ciphers.aead.AESGCM`, 256-bit key, 96-bit random nonce) under envelope header `PQS2` (with read-only backward compatibility for legacy `PQS1` stores):
    - Key derivation via `hashlib.pbkdf2_hmac("sha256", master_key, salt_16B, 600_000, dklen=32)` meeting OWASP 2023+ recommendations (`[100_000, 10_000_000]` bounded header iterations).
    - **Physical Master Key Separation**: Master key resolution checks `PRISMQUANT_MASTER_KEY` first, then `PRISMQUANT_MASTER_KEY_FILE`, and otherwise generates a `0o600` key at `~/.config/prismquant/master.key` — **physically separated** from `.runtime/secrets` ciphertext mounts so volume snapshots never contain both lock and key together.
    - **Docker degradation note**: the shipped `docker-compose.yml` passes the master key via the `PRISMQUANT_MASTER_KEY` environment variable (container volumes usually cannot hold the host-side key file). This is a deliberate, documented degradation: container/process users that can read the environment can read the key. Prefer a mounted key file (`PRISMQUANT_MASTER_KEY_FILE` with a `0o600` secret volume) or an ephemeral passphrase for higher assurance.
- **Zero Plaintext Exposure & Priority Fallback**:
  - UI and CLI surfaces only consume `get_secret_masked()` / `mask_secret()` (rendering `****<last4>`).
  - `get_secret()` checks encrypted vault (`AQS1`/`PQS1`) first and falls back to explicit environment variables (`DEEPSEEK_API_KEY`, `BINANCE_API_KEY`, etc.) for containerized deployments.
  - Plaintext key files can be hash-verified and wiped via `migrate_plaintext_file()`. Never commit `.env`, `.dpapi`, `.prismquant_master.key`, `.deepseek-key`, or `.sec-user-agent`.

---

## 2. Dashboard HTTP Security Guardrails (`quant_system/dashboard/server.py`)

`DashboardServer` enforces strict local-only access and request verification:

1. **Loopback-Only Socket Binding (with Container Bridge Mode)**:
   - By default, `create_server()` restricts `host` to `{"127.0.0.1", "localhost"}` (default `127.0.0.1:8770`) and raises `ValueError` for any wildcard/external bind unless explicitly launched in container bridge mode (`pquant dashboard --host 0.0.0.0`, mapped exclusively to host `127.0.0.1:8770:8770` in `docker-compose.yml`, with optional `PRISMQUANT_DASHBOARD_TOKEN` bearer/session auth). Non-loopback modes are intended only behind container/network isolation: Host/Origin checks remain active but a same-network peer that can forge the Host header must be kept away by the port mapping; set `PRISMQUANT_DASHBOARD_TOKEN` whenever the port is reachable from anything beyond your own machine.
   - `allow_reuse_address` is explicitly disabled on Windows (`os.name != "nt"`) to prevent port-hijacking / socket race binding.
2. **DNS Rebinding & Strict Content-Security-Policy (`is_valid_host` + `CSP`)**:
   - Every `GET` and `POST` request validates the HTTP `Host` header against an exact allowlist: `127.0.0.1`, `localhost`, `127.0.0.1:<port>`, and `localhost:<port>`. Foreign `Host` headers receive `HTTP 403`.
   - Every response emits a strict `Content-Security-Policy` (`connect-src 'self'` plus explicit market-data WebSocket origins `wss://*.binance.com`, `wss://data-stream.binance.vision`, `wss://*.binance.vision`, `wss://*.bybit.com`, `wss://*.okx.com` used by the trading terminal; `frame-ancestors 'none'; base-uri 'self'`) blocking arbitrary outbound browser exfiltration. Note: the Trading Terminal connects direct-to-exchange public market streams from the browser; all private/authenticated traffic stays on the local backend.
3. **Origin, CSRF & Anti-Exfiltration Guards (`is_valid_origin` + Per-Session Token)**:
   - Every state-mutating `POST` request must originate from `http://127.0.0.1:<port>` or `http://localhost:<port>` (`is_valid_origin()`).
   - Each server process generates a fresh 24-byte URL-safe cryptographic token (`secrets.token_urlsafe(24)`), injected into `index.html` and verified in constant time via `secrets.compare_digest()` (`X-PrismQuant-Token` / `X-AIQ-Token`).
   - Changing `llm_base_url` or `venue_base_url` to a custom non-official hostname requires re-supplying the target credentials. In particular `POST /api/test-venue` for an unsaved custom gateway must carry the **complete temporary credentials in the request body** (api_key + api_secret, plus passphrase for OKX/Bitget/KuCoin, access_token + account_id for Tradier, wallet_address + private_key for Hyperliquid) and will **never** fall back to signing with vault-saved keys; missing fields are rejected with HTTP 400.
4. **Bounded Parsing & Endpoint Allowlist**:
   - `_read_json_body()` enforces a 1 MiB (`1,048,576` byte) default payload cap (research/board endpoints legitimately submit large JSON) and rejects malformed or non-object JSON.
   - Only explicitly enumerated `POST` paths (`allowed_post_paths`) are accepted; all API responses include `Cache-Control: no-store` and `X-Content-Type-Options: nosniff`.

---

## 3. Execution & Capital Protection（交易执行与资金安全防线）

- **No Replay / Non-Idempotent Blind Live Orders**: Live execution requires explicit multi-step unlocks and cannot be triggered from unauthenticated requests or non-interactive terminals.
- **TradFi Live Gate (`check_live_gate`)**:
  - Requires **90 calendar days & 60 trading days** of crash-free paper trading (`validate-paper` pass, ledger error `< $0.01`), `capital_usd <= $100.0` initial pilot cap, non-paper-only strategy status, `1.0x` zero-margin enforcement, and interactive confirmation (`我确认使用真实资金交易`).
- **Optional User-Controlled 4-Factor Vault (`SovereignVault`, 用户自主可选安全金库)**:
  - Enabling `SovereignVault` and TOTP MFA is an explicit user choice. When not enrolled, credentials remain encrypted at rest via Windows DPAPI (`AQS1`) or POSIX `AES-256-GCM` (`PQS2`), and `/api/resume` clears `KILL_SWITCH` directly without prompting for MFA.
  - Once enrolled, `quant_system/secrets_store.py` routes all reads, writes, and deletions (`get_secret`, `set_secret`, `delete_secret`) for `LIVE_TRADING_SECRET_KEYS` exclusively through `SovereignVault` (`sovereign-vault.pqv`), blocking legacy `.dpapi` file and environment-variable fallbacks (`get_secret()` returns `""` when sealed).
- **CLI / Web Dual-Surface Anti-Bypass（CLI/Web 双端统一防绕过）**:
  - Web endpoints (`/api/settings`, `/api/execution-mode`, `/api/resume`, `/api/security/*`) and CLI commands (`pquant vault --action status|seal|wipe`, `pquant kill`, `pquant live` via `check_live_gate`, `apply_settings_update`) share the exact same `SovereignVault` singleton state machine, `secrets_store.py` routing layer, and `TamperEvidentAuditChain`.
  - Both `POST /api/kill` and `pquant vault --action seal` force `execution_mode = "paper"`, set `live_auto_trade_enabled = false`, and zeroize the in-memory DEK. Even if `KILL_SWITCH` is cleared via `pquant resume` on CLI, `crypto_runner.py` and `get_secret()` still refuse live secret access and live execution while an enrolled vault remains `sealed` or `emergency_locked`.
- **Dashboard Dual-Confirmation & Optional MFA Gate (`/api/execution-mode`)**:
  - Switching `execution_mode` to `live` requires: `KILL_SWITCH` inactive, `acknowledge_risk: true`, exact confirmation phrase (`确认实盘` / `確認實盤` / `CONFIRM LIVE`), verified venue credentials, API permission scope audit (`safe_for_live: true`, `withdraw_enabled: false`), and hard capital ceiling clamping (`live_tradfi_capital_cap_usd` / `futures_live_capital_cap_usd`). When `SovereignVault` is enrolled, fresh 6-digit Authenticator TOTP verification is additionally required.
- **7-Lock Crypto Perpetual Guard & Hard `<= 30x` Leverage Ceiling (`FuturesRiskGuard`, `CryptoLiveGate`)**:
  - Enforces `KILL_SWITCH`, 5% daily drawdown circuit breaker, `ISOLATED` margin preference (with honest `UTA_ACCOUNT_MARGIN` reporting on Bybit UTA fallback), **hard global leverage ceiling `<= 30x`** across both `evaluate_entry` and `CryptoLiveGate.check` (recommended `3x`; TradFi perps capped at `<= 10x` and `<= 3x` off-hours; any leverage `> 30x` is permanently blocked even under `allow_high_leverage_sandbox=True`; fixed leverage `>= 5x` triggers a mandatory 8-language liquidation-risk confirmation modal), mandatory server-side `STOP_MARKET`, liquidation distance `>= 2.2x` stop distance (with auto-deleverage), funding bleed breaker (`±0.15% / 8h`), and fractional Kelly sizing.
- **Live Execution Safety Parity (`LiveBroker`, `TradingRunner`, `crypto_runner.py`, `venues/perps/*`)**:
  - **US Equities**: Persists `fsync` write-ahead order intents (`PREPARED`/`SUBMITTING`/`UNKNOWN`) with native `client_order_id` propagation across Alpaca, IBKR, Tradier, Bitget, GateIO, and KuCoin (local write-ahead + reconciliation for Schwab); protects `LiveBroker.sync()` with monotonic `_mutation_seq` and `_inflight_intent_ids` concurrency guards; settles strictly on `confirmed_filled` quantities; exempts protective `SELL` exits from `BUY`-induced symbol blocks; re-reads `KILL_SWITCH` at the final pre-submit layer; and runs an independent `<= 1s` kill-monitor thread with post-clean backoff.
  - **Crypto 7 Perp Venues**: Implements real open-order listing and retry-until-terminal cancellation of open entries upon `KILL_SWITCH` while strictly preserving `reduceOnly` protective stops across Binance, Bybit, OKX, Bitget, GateIO, KuCoin, and Hyperliquid; uses deterministic `client_order_id` write-ahead intents + order-status verification (`NOT_FOUND` is never treated as terminal proof), Binance pre-entry position baseline-delta rollback capping, and OKX `ct_val` conversion.
- **Confirmed `KILL_SWITCH` Fallback (Protective Exits Preserved), MFA Recovery & Non-Destructive Brute-Force Lockout**:
  - On the Web Dashboard, clicking `KILL` opens a vault-aware confirmation modal (`openKillConfirmModal()`) to prevent accidental trips before invoking `POST /api/kill`.
  - Triggering `pquant kill` or `POST /api/kill` creates `.runtime/quant_system/KILL_SWITCH`, blocks all new `BUY` position openings immediately across all venues **while preserving protective `SELL` / `reduceOnly` stop-loss exits for existing long/perp positions**, reverts `execution_mode` back to `paper`, and triggers `SovereignVault.seal_and_zeroize(emergency=True)` when enrolled.
  - When the vault is enrolled, `POST /api/resume` enforces `403 MFA_RESUME_REQUIRED` unless both a fresh 6-digit TOTP code and 1-of-3 recovery slots pass verification. Reaching `>= 6` failed attempts triggers a **non-destructive 3600s hard lockout (`VAULT_BRUTE_FORCE_LOCKED`)** requiring the offline 160-bit `.pqkey` recovery key + TOTP after cooldown.

---

## 4. Zero-Trust Live Security Architecture (`quant_system/security/`)

### 4.1 `SovereignVault` Three-Slot `AES-256-GCM` Key Wrapping & Zeroization (`sovereign_vault.py`)
- **Two-Layer Envelope (`PQV2`)**:
  - **Outer Host Lock**: Wraps the vault file using Windows DPAPI (`AQS1`) or POSIX `PBKDF2-HMAC` (600,000 iterations) + `AES-256-GCM` (`PQS2`) via `secrets_store.py`.
  - **Inner 3-Slot DEK Wrapping**: A 32-byte random Data Encryption Key (`_DEK_LEN = 32`) encrypts live trading API credentials for every supported venue (`binance_*`, `bybit_*`, `okx_*`, `bitget_*`, `gateio_*`, `kucoin_*`, `hyperliquid_wallet_address/private_key`, `alpaca_*`, `tradier_*`, `schwab_*`, `ibkr_*`, `polymarket_*`) with NIST **`AES-256-GCM`** (`AESGCM`, 96-bit random nonce, authenticated AAD).
  - **Three Independent Unseal Slots (`scrypt(N=16384, r=8, p=1)` + `AES-256-GCM`)**:
    1. **Master Password Slot**: `>= 10` characters containing both letters and digits.
    2. **Security Q&A Slot**: Two security questions with NFKC Unicode normalization and whitespace/case-insensitive answer canonicalization.
    3. **Offline Recovery Key Slot (`.pqkey`)**: High-entropy 160-bit `PQSK-XXXX-...` key (32 characters drawn from an ambiguity-free 32-character Base32 alphabet `ABCDEFGHJKLMNPQRSTUVWXYZ23456789`, excluding `I/O/0/1`) downloadable as `prismquant-recovery.pqkey`.
- **In-Memory Zeroization, Bounded Session TTL & Same-OS-User Boundary**:
  - The unsealed DEK is held in a mutable `bytearray` (`_dek_buf`) with a default `14,400s` (4-hour) TTL lease. **To defend against same-OS-user script scraping, choose `ttl <= 0` memory-only mode (zero `.session` disk file).** Persisted `.session` tickets (capped at `86,400s` / 24h, wrapped with host-keyed `AES-256-GCM` + OS protection) trade same-user disk residency for restart convenience.
  - `seal_and_zeroize()` overwrites every byte of `_dek_buf` to `0` in-place, shreds session tickets, and immediately causes `get_secret()` for live venue keys to return `""` (`vault_sealed`).
- **Non-Destructive Brute-Force Lockout & Authenticated Factory Wipe**:
  - Unseal failures persist across restarts with tiered cooldowns (`3 -> 15s`, `4 -> 60s`, `5 -> 900s` + `emergency_locked = True` + `KILL_SWITCH`; `>= 6 -> 3600s` `VAULT_BRUTE_FORCE_LOCKED` requiring `.pqkey` + TOTP).
  - Web `POST /api/security/factory-wipe` requires cryptographic proof of ownership (`.pqkey` 160-bit recovery key, or master password + TOTP when not emergency-locked; otherwise `403 VAULT_WIPE_AUTH_REQUIRED`) alongside `"WIPE VAULT"`, and **never** clears an active `KILL_SWITCH`.

### 4.2 Offline RFC 6238 TOTP & Pure-Python QR-SVG (`totp_qr.py`)
- Implements RFC 6238 HMAC-SHA1 6-digit TOTP (`period=30`, `window=±1`) with a persistent + in-memory replay cache preventing reuse of any TOTP code within the same 30-second window.
- Generates `otpauth://totp/...` QR codes using a zero-dependency pure-Python ISO/IEC 18004 Level-L Byte-Mode encoder rendered strictly as local inline `<svg>`, ensuring TOTP secrets never touch third-party QR services.

### 4.3 API Withdrawal Scope Red-Light Blocker & Velocity Breaker (`api_scope_auditor.py`)
- **Pre-Arm Exchange Scope Audit (`audit_exchange_api_permissions`)**: Before `POST /api/execution-mode` arms `live`, the server probes Binance (`/sapi/v1/account/apiRestrictions`), Bybit V5 (`/v5/user/query-api`), or OKX (`/api/v5/account/config`) read-only permission endpoints (`scope_verifiable: true`). Any key with `enableWithdrawals`, `enableInternalTransfer`, `permitsUniversalTransfer`, `Wallet` permissions, or `withdraw` scope is **hard-blocked with `403 API_SCOPE_BLOCKED`**. TradFi OAuth sessions (`schwab`, `ibkr`) explicitly report `scope_verifiable: false` (`verification_mode: "broker_oauth_session"`) and rely on broker-side transfer MFA plus PrismQuant's capital ceiling gates.
- **Order Velocity & Price Deviation Breaker (`OrderVelocityBreaker`)**: Enforces sliding-window order rate limits (`max_orders_per_minute = 8`) and fat-finger limit price deviation bounds (`max_deviation_pct = 3.0%`), tripping `KILL_SWITCH` on breach.

### 4.4 Watermarked `HMAC-SHA256` Audit Chain & Host Security Sentinel (`audit_chain.py`, `host_sentinel.py`)
- **Keyed HMAC + Anti-Truncation Watermark (`TamperEvidentAuditChain`)**: Appends redacted security events under `FileLock` to `security_audit_chain.jsonl`, computing both a chained SHA-256 `entry_hash` from `GENESIS_PREV_HASH` and a host-keyed **`HMAC-SHA256` (`entry_hmac`)** (`schema_version: 2`), alongside a signed `.watermark.json` anchor. Modifying an entry, deleting the tail line, truncating/clearing the file, or rewriting the chain as unsigned v1 entries is detected by `verify_chain()`.
- **Host Security Sentinel (`HostSecuritySentinel`)**: Runs `$0` local posture inspections (`POST /api/security/audit-verify`) covering workspace plaintext secret files, environment variable exposure, OpenSSL/TLS baseline (`>= TLSv1.2`), secret directory permissions, optional clock skew checks, and (when `check_tls: true` is passed) active `inspect_tls_endpoint` probes with X.509 validity windows and TOFU TLS certificate pinning (`tls_cert_pins.json`).

### 4.5 Zero-Bypass Local Admin Auth, Anti-Tamper Seal & `/evidence` Protection (`dashboard/auth.py`, `dashboard/server.py`)
- **Salted `scrypt` + `HttpOnly` Sessions + Lockout**: Optional local admin authentication hashes passwords with per-account random salt `scrypt`, issues `HttpOnly` `SameSite=Strict` cookies, and enforces a 5-attempt lockout window.
- **Anti-Tamper Seal (`AUTH_TAMPER_LOCKED`) & `/evidence` 401 Guard**: Enabling admin auth writes a secondary tamper seal (`.pq_admin_seal.json`). Manually deleting `dashboard_auth.json` on disk cannot restore passwordless access — the server immediately enters `AUTH_TAMPER_LOCKED` and blocks all sensitive APIs. When local admin auth is enabled, `/evidence` and `/evidence/` also enforce admin login and return `401 ADMIN_AUTH_REQUIRED` to unauthenticated requests.
- **Cryptographic Recovery Only**: Forgotten passwords can only be recovered via (1) **bound Authenticator 6-digit TOTP reset** (`POST /api/auth/reset-totp`, validated even while the vault is sealed with replay protection), or (2) irreversible **Factory Reset** (`POST /api/auth/factory-reset` with `RESET-PRISMQUANT`, triggering `KILL`, zeroizing vault memory, and wiping all broker/AI secrets, tokens, and configs). Users remain free to toggle MFA, while the UI and CLI explicitly recommend binding an Authenticator app immediately after setting the admin password.

### 4.6 Custom / Third-Party `.py` Strategy 6-Gate AST Sandbox (`strategy/custom_loader.py`)
- **Mandatory Pre-Import 6-Gate AST Audit (Fail-Closed)**: Every custom `.py` strategy uploaded or loaded from `runtime/user_strategies/` must pass six structured static gates (`size_syntax`, `import_whitelist`, `sandbox_escape`, `anti_lookahead`, `entry_contract`, `sandbox_load`) before execution. Imports are restricted to a pure math/quant allowlist (`math`, `statistics`, `datetime`, `collections`, `itertools`, `functools`, `typing`, `dataclasses`, `decimal`, `numpy`, `pandas`, `scipy`); dangerous builtins (`eval`, `exec`, `compile`, `open`, `__import__`, `getattr`/`setattr`/`delattr`), dunder escape attributes (`__subclasses__`, `__globals__`, `__builtins__`, `__code__`, etc.), and lookahead calls (`.shift(-k)`, `.bfill()`, `fillna(method='bfill')`) are hard-blocked with line-number diagnostics. Read-only source inspection (`GET /api/strategies/custom/source`) enforces path-traversal protection.
- **Runtime Containment**: Custom strategies execute with restricted builtins, fail-closed weight normalization (`[0, 1]`), default `paper_only` status, and full 6-layer hard risk gates.

### 4.7 EDFS Process-Wide Air-Gap & Cross-Platform OS Isolation Sandbox (`research_os/edfs/models.py`, `edfs/sandbox.py`)
- **Irreversible Process-Wide Air-Gap Guard (`permanent_ctx`)**: Protects `2025+` sealed holdout data during EDFS hypothesis evaluation with `ctx_lock`, irreversible process-level `permanent_ctx`, and `active_guard_ctxs`, preventing child threads spawned during evaluation from bypassing `_audit_hook` or `_guarded_duckdb_connect` and blocking raw DuckDB connections/cursors or unauthorized Parquet/glob reads.
- **Windows AppContainer + Job Object & POSIX Isolated Subprocess Sandbox (`edfs/sandbox.py`)**: Executes untrusted evaluators inside isolated worker subprocesses communicating strictly over a **zero-pickle JSON IPC protocol** (the parent process never imports or touches untrusted evaluators/parameters and rejects forged `passed` verdicts lacking valid DSR). On Windows, workers run under **AppContainer** low-privilege SID confinement attached to a Win32 **Job Object** (`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`) to guarantee grandchild termination and leak-free handle cleanup; on Linux/macOS, workers run in isolated process groups (`start_new_session` / `os.killpg`) over read-only snapshots. Any `HoldoutAirGapError` or `SandboxProtocolError` immediately trips `breakers.trip()` fail-closed (verified by **69** offline EDFS security & isolation tests).

---

## 5. Reporting a Vulnerability（漏洞报告规范）

If you discover a security vulnerability (credential leak, CSRF/Host bypass, risk gate bypass, or order-routing flaw):

1. **Do NOT open a public GitHub Issue** with exploit details or real API keys.
2. Submit a **Private Security Advisory** via GitHub Security tab (`Report a vulnerability`) or contact the repository maintainers directly.
3. Include:
   - Affected file path, symbol, and commit hash;
   - Minimal reproduction steps or proof-of-concept test;
   - Potential impact on credentials, local HTTP server, or order execution gates.
4. **Response SLA**: Maintainers aim to acknowledge reports within **48 hours** and provide remediation guidance or a patch release as quickly as possible.

### Supported Versions

| Version | Security Support |
| --- | --- |
| `0.31.x` (`master`) | Active |
| `0.30.x` | Maintenance (security fixes) |
| `< 0.30.0` | Unsupported |
