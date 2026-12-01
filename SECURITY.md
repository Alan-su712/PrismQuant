# Security Policy / 安全策略

PrismQuant is built on a **Local-First, Zero-Cloud Telemetry** security model. All market data processing, mathematical manifold calculations, paper/live execution ledgers, and credential encryption occur strictly on your local host.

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
- **Zero Plaintext Exposure & Priority Fallback**:
  - UI and CLI surfaces only consume `get_secret_masked()` / `mask_secret()` (rendering `****<last4>`).
  - `get_secret()` checks encrypted vault (`AQS1`/`PQS1`) first and falls back to explicit environment variables (`DEEPSEEK_API_KEY`, `BINANCE_API_KEY`, etc.) for containerized deployments.
  - Plaintext key files can be hash-verified and wiped via `migrate_plaintext_file()`. Never commit `.env`, `.dpapi`, `.prismquant_master.key`, `.deepseek-key`, or `.sec-user-agent`.

---

## 2. Dashboard HTTP Security Guardrails (`quant_system/dashboard/server.py`)

`DashboardServer` enforces strict local-only access and request verification:

1. **Loopback-Only Socket Binding (with Container Bridge Mode)**:
   - By default, `create_server()` restricts `host` to `{"127.0.0.1", "localhost"}` (default `127.0.0.1:8770`) and raises `ValueError` for any wildcard/external bind unless explicitly launched in container bridge mode (`pquant dashboard --host 0.0.0.0`, mapped exclusively to host `127.0.0.1:8770:8770` in `docker-compose.yml`, with optional `PRISMQUANT_DASHBOARD_TOKEN` bearer/session auth).
   - `allow_reuse_address` is explicitly disabled on Windows (`os.name != "nt"`) to prevent port-hijacking / socket race binding.
2. **DNS Rebinding & Strict Content-Security-Policy (`is_valid_host` + `CSP`)**:
   - Every `GET` and `POST` request validates the HTTP `Host` header against an exact allowlist: `127.0.0.1`, `localhost`, `127.0.0.1:<port>`, and `localhost:<port>`. Foreign `Host` headers receive `HTTP 403`.
   - Every response emits a strict `Content-Security-Policy` (`connect-src 'self'; frame-ancestors 'none'; base-uri 'self'`) blocking outbound browser exfiltration.
3. **Origin, CSRF & Anti-Exfiltration Guards (`is_valid_origin` + Per-Session Token)**:
   - Every state-mutating `POST` request must originate from `http://127.0.0.1:<port>` or `http://localhost:<port>` (`is_valid_origin()`).
   - Each server process generates a fresh 24-byte URL-safe cryptographic token (`secrets.token_urlsafe(24)`), injected into `index.html` and verified in constant time via `secrets.compare_digest()` (`X-PrismQuant-Token` / `X-AIQ-Token`).
   - Changing `llm_base_url` or `venue_base_url` to a custom non-official hostname requires re-supplying the target API key, preventing two-step credential exfiltration of saved official keys.
4. **Bounded Parsing & Endpoint Allowlist**:
   - `_read_json_body()` enforces a strict `32,768` byte (`32 KB`) payload cap and rejects malformed or non-object JSON.
   - Only explicitly enumerated `POST` paths (`allowed_post_paths`) are accepted; all API responses include `Cache-Control: no-store` and `X-Content-Type-Options: nosniff`.

---

## 3. Execution & Capital Protection（交易执行与资金安全防线）

- **No Replay / Non-Idempotent Blind Live Orders**: Live execution requires explicit multi-step unlocks and cannot be triggered from unauthenticated requests or non-interactive terminals.
- **TradFi Live Gate (`check_live_gate`)**:
  - Requires **90 calendar days & 60 trading days** of crash-free paper trading (`validate-paper` pass, ledger error `< $0.01`), `capital_usd <= $100.0` initial pilot cap, non-paper-only strategy status, `1.0x` zero-margin enforcement, and interactive confirmation (`我确认使用真实资金交易`).
- **Pre-Arm Venue API Vault Enrollment Gate（交易渠道 API 前置金库门禁）**:
  - Any live broker/exchange secret in `LIVE_TRADING_SECRET_KEYS` (`binance_*`, `bybit_*`, `okx_*`, `schwab_*`, `ibkr_account_id`) is hard-gated behind `SovereignVault` enrollment.
  - Before 4-factor vault initialization completes, `POST /api/settings` rejects saving any live venue credential with `HTTP 403 VAULT_NOT_ENROLLED` (and logs `VENUE_SECRET_BLOCKED_NO_VAULT`), while still permitting non-trading LLM keys and paper venue switching.
  - Once enrolled, `quant_system/secrets_store.py` routes all reads, writes, and deletions (`get_secret`, `set_secret`, `delete_secret`) for `LIVE_TRADING_SECRET_KEYS` exclusively through `SovereignVault` (`sovereign-vault.pqv`), blocking legacy `.dpapi` file and environment-variable fallbacks (`get_secret()` returns `""` when sealed).
- **CLI / Web Dual-Surface Anti-Bypass（CLI/Web 双端统一防绕过）**:
  - Web endpoints (`/api/settings`, `/api/execution-mode`, `/api/resume`, `/api/security/*`) and CLI commands (`pquant vault --action status|seal|wipe`, `pquant kill`, `pquant live` via `check_live_gate`, `apply_settings_update`) share the exact same `SovereignVault` singleton state machine, `secrets_store.py` routing layer, and `TamperEvidentAuditChain`.
  - Both `POST /api/kill` and `pquant vault --action seal` force `execution_mode = "paper"`, set `live_auto_trade_enabled = false`, and zeroize the in-memory DEK. Even if `KILL_SWITCH` is cleared via `pquant resume` on CLI, `crypto_runner.py` and `get_secret()` still refuse live secret access and live execution while the vault remains `sealed` or `emergency_locked`.
- **Dashboard Dual-Confirmation & MFA Gate (`/api/execution-mode`)**:
  - Switching `execution_mode` to `live` requires: `KILL_SWITCH` inactive, `acknowledge_risk: true`, exact confirmation phrase (`确认实盘` / `確認實盤` / `CONFIRM LIVE`), `SovereignVault` enrolled (otherwise `403 VAULT_NOT_ENROLLED`), fresh 6-digit Authenticator TOTP verification (`verify_step_up_mfa` or `unseal` with 1-of-3 factor), verified venue credentials, API permission scope audit (`safe_for_live: true`, `withdraw_enabled: false`), and hard capital ceiling clamping (`live_tradfi_capital_cap_usd` / `futures_live_capital_cap_usd`).
- **7-Lock Crypto Perpetual Guard (`FuturesRiskGuard`)**:
  - Enforces `KILL_SWITCH`, 5% daily drawdown circuit breaker, mandatory `ISOLATED` margin, `20x` absolute leverage cap (`3x` off-hours cap for TradFi perps), mandatory server-side `STOP_MARKET`, liquidation distance `>= 2.2x` stop distance (with auto-deleverage), funding bleed breaker (`±0.15% / 8h`), and fractional Kelly sizing.
- **Confirmed `KILL_SWITCH` Fallback (Protective Exits Preserved), MFA Recovery & Non-Destructive Brute-Force Lockout**:
  - On the Web Dashboard, clicking `KILL` opens a secondary confirmation modal (`openKillConfirmModal()`) to prevent accidental trips before invoking `POST /api/kill`.
  - Triggering `pquant kill` or `POST /api/kill` creates `.runtime/quant_system/KILL_SWITCH`, blocks all new `BUY` position openings immediately across all venues **while preserving protective `SELL` / `reduceOnly` stop-loss exits for existing long/perp positions**, reverts `execution_mode` back to `paper`, and triggers `SovereignVault.seal_and_zeroize(emergency=True)` to wipe in-memory DEK bytes and persist `emergency_locked: true`.
  - When the vault is enrolled, `POST /api/resume` enforces `403 MFA_RESUME_REQUIRED` unless both a fresh 6-digit TOTP code and 1-of-3 recovery slots pass verification. Reaching `>= 6` failed attempts triggers a **non-destructive 3600s hard lockout (`VAULT_BRUTE_FORCE_LOCKED`)** requiring the offline 256-bit `.pqkey` recovery key + TOTP after cooldown — preventing local DoS scripts from maliciously deleting hosted API keys.

---

## 4. Zero-Trust Live Security Architecture (`quant_system/security/`)

### 4.1 `SovereignVault` Three-Slot `AES-256-GCM` Key Wrapping & Zeroization (`sovereign_vault.py`)
- **Two-Layer Envelope (`PQV2`)**:
  - **Outer Host Lock**: Wraps the vault file using Windows DPAPI (`AQS1`) or POSIX `PBKDF2-HMAC` (600,000 iterations) + `AES-256-GCM` (`PQS2`) via `secrets_store.py`.
  - **Inner 3-Slot DEK Wrapping**: A 32-byte random Data Encryption Key (`_DEK_LEN = 32`) encrypts live trading API credentials (`binance_*`, `bybit_*`, `okx_*`, `schwab_*`, `ibkr_*`, `polymarket_*`) with NIST **`AES-256-GCM`** (`AESGCM`, 96-bit random nonce, authenticated AAD).
  - **Three Independent Unseal Slots (`scrypt(N=16384, r=8, p=1)` + `AES-256-GCM`)**:
    1. **Master Password Slot**: `>= 10` characters containing both letters and digits.
    2. **Security Q&A Slot**: Two security questions with NFKC Unicode normalization and whitespace/case-insensitive answer canonicalization.
    3. **Offline Recovery Key Slot (`.pqkey`)**: High-entropy 256-bit `PQSK-XXXX-...` key drawn from a 32-character ambiguity-free alphabet (`ABCDEFGHJKLMNPQRSTUVWXYZ23456789`, excluding `I/O/0/1`) downloadable as `prismquant-recovery.pqkey`.
- **In-Memory Zeroization & Bounded Session TTL**:
  - The unsealed DEK is held in a mutable `bytearray` (`_dek_buf`) with a default `14,400s` (4-hour) TTL lease (`ttl <= 0` enforces strictly memory-only residency with zero `.session` disk write; persisted `.session` tickets are capped at `86,400s` / 24h and wrapped with `AES-256-GCM` + OS protection).
  - `seal_and_zeroize()` overwrites every byte of `_dek_buf` to `0` in-place, shreds session tickets, and immediately causes `get_secret()` for live venue keys to return `""` (`vault_sealed`).
- **Non-Destructive Brute-Force Lockout & Authenticated Factory Wipe**:
  - Unseal failures persist across restarts with tiered cooldowns (`3 -> 15s`, `4 -> 60s`, `5 -> 900s` + `emergency_locked = True` + `KILL_SWITCH`; `>= 6 -> 3600s` `VAULT_BRUTE_FORCE_LOCKED` requiring `.pqkey` + TOTP).
  - Web `POST /api/security/factory-wipe` requires cryptographic proof of ownership (`.pqkey` 256-bit recovery key, or master password + TOTP when not emergency-locked; otherwise `403 VAULT_WIPE_AUTH_REQUIRED`) alongside `"WIPE VAULT"`, and **never** clears an active `KILL_SWITCH`.

### 4.2 Offline RFC 6238 TOTP & Pure-Python QR-SVG (`totp_qr.py`)
- Implements RFC 6238 HMAC-SHA1 6-digit TOTP (`period=30`, `window=±1`) with a persistent + in-memory replay cache preventing reuse of any TOTP code within the same 30-second window.
- Generates `otpauth://totp/...` QR codes using a zero-dependency pure-Python ISO/IEC 18004 Level-L Byte-Mode encoder rendered strictly as local inline `<svg>`, ensuring TOTP secrets never touch third-party QR services.

### 4.3 API Withdrawal Scope Red-Light Blocker & Velocity Breaker (`api_scope_auditor.py`)
- **Pre-Arm Exchange Scope Audit (`audit_exchange_api_permissions`)**: Before `POST /api/execution-mode` arms `live`, the server probes Binance (`/sapi/v1/account/apiRestrictions`), Bybit V5 (`/v5/user/query-api`), or OKX (`/api/v5/account/config`) read-only permission endpoints (`scope_verifiable: true`). Any key with `enableWithdrawals`, `enableInternalTransfer`, `permitsUniversalTransfer`, `Wallet` permissions, or `withdraw` scope is **hard-blocked with `403 API_SCOPE_BLOCKED`**. TradFi OAuth sessions (`schwab`, `ibkr`) explicitly report `scope_verifiable: false` (`verification_mode: "broker_oauth_session"`) and rely on broker-side transfer MFA plus PrismQuant's capital ceiling gates.
- **Order Velocity & Price Deviation Breaker (`OrderVelocityBreaker`)**: Enforces sliding-window order rate limits (`max_orders_per_minute = 8`) and fat-finger limit price deviation bounds (`max_deviation_pct = 3.0%`), tripping `KILL_SWITCH` on breach.

### 4.4 Keyed `HMAC-SHA256` Audit Chain & Host Security Sentinel (`audit_chain.py`, `host_sentinel.py`)
- **Keyed HMAC + SHA-256 Chained Black Box (`TamperEvidentAuditChain`)**: Appends redacted security events under `FileLock` to `security_audit_chain.jsonl`, computing both a chained SHA-256 `entry_hash` from `GENESIS_PREV_HASH` and a host-keyed **`HMAC-SHA256` (`entry_hmac`)** (`schema_version: 2`). Modifying an entry and recomputing unkeyed SHA-256 hashes or stripping `entry_hmac` is immediately detected by `verify_chain()`.
- **Host Security Sentinel (`HostSecuritySentinel`)**: Runs `$0` local posture inspections (`POST /api/security/audit-verify`) covering workspace plaintext secret files, environment variable exposure, OpenSSL/TLS baseline (`>= TLSv1.2`), X.509 validity windows (`notBefore`/`notAfter`), TOFU TLS certificate pinning (`tls_cert_pins.json`), secret directory permissions, and optional clock skew checks.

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
| `0.9.0-preview` (`master`) | Active |
| `< 0.9.0` | Unsupported |
