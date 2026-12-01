"""PrismQuant 零信任密码学、多因素认证、防篡改审计与宿主安全模块。"""

from quant_system.security.api_scope_auditor import (
    OrderVelocityBreaker,
    audit_exchange_api_permissions,
)
from quant_system.security.audit_chain import (
    DEFAULT_AUDIT_CHAIN_PATH,
    GENESIS_PREV_HASH,
    TamperEvidentAuditChain,
)
from quant_system.security.host_sentinel import (
    DEFAULT_PIN_STORE_PATH,
    HostSecuritySentinel,
)
from quant_system.security.sovereign_vault import (
    EMERGENCY_MAX_RECOVERY_ATTEMPTS,
    SovereignVault,
    VaultAutoShreddedError,
    VaultError,
    VaultSealedError,
    VaultSecurityError,
    generate_recovery_key,
    parse_pqkey_content,
)
from quant_system.security.totp_qr import (
    build_otpauth_uri,
    compute_totp,
    encode_qr_matrix,
    generate_totp_secret,
    render_qr_svg,
    verify_totp,
)

__all__ = [
    "DEFAULT_AUDIT_CHAIN_PATH",
    "DEFAULT_PIN_STORE_PATH",
    "EMERGENCY_MAX_RECOVERY_ATTEMPTS",
    "GENESIS_PREV_HASH",
    "HostSecuritySentinel",
    "OrderVelocityBreaker",
    "SovereignVault",
    "TamperEvidentAuditChain",
    "VaultAutoShreddedError",
    "VaultError",
    "VaultSealedError",
    "VaultSecurityError",
    "audit_exchange_api_permissions",
    "build_otpauth_uri",
    "compute_totp",
    "encode_qr_matrix",
    "generate_recovery_key",
    "generate_totp_secret",
    "parse_pqkey_content",
    "render_qr_svg",
    "verify_totp",
]
