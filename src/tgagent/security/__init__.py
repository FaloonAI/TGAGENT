"""Security: risk classification, permissions, confirmations, trust boundaries."""

from tgagent.risk import PolicyDecision, RiskTier, TrustLevel
from tgagent.security.backup import (
    BackupManifest,
    create_encrypted_backup,
    restore_encrypted_backup,
)
from tgagent.security.confirm import (
    ApprovalBinding,
    AutoApproveConfirmation,
    AutoDenyConfirmation,
    CallbackConfirmation,
    ConfirmationOutcome,
    ConfirmationProvider,
    ConfirmationRequest,
)
from tgagent.security.consent import (
    ConsentRecord,
    ConsentStore,
    InMemoryConsentStore,
    Scope,
)
from tgagent.security.crypto import KeyDomain, decrypt_bytes, encrypt_bytes
from tgagent.security.injection import ScanResult, scan, scan_many
from tgagent.security.keystore import (
    MasterKeyStore,
    RotationResult,
    recover_master_key,
    rotate_master_key,
)
from tgagent.security.permissions import (
    AuthorizationResult,
    OperationRequest,
    PermissionEngine,
    classify,
    normalise_method,
)
from tgagent.security.session_vault import (
    SessionMigrationResult,
    export_encrypted_session_env,
    import_encrypted_session_env,
    migrate_session_to_encrypted,
    rollback_session_migration,
)
from tgagent.security.trust import (
    UntrustedContent,
    sentinel_tag,
    trust_of,
    wrap_text,
    wrap_untrusted,
)

__all__ = [
    "ApprovalBinding",
    "AuthorizationResult",
    "AutoApproveConfirmation",
    "AutoDenyConfirmation",
    "BackupManifest",
    "CallbackConfirmation",
    "ConfirmationOutcome",
    "ConfirmationProvider",
    "ConfirmationRequest",
    "ConsentRecord",
    "ConsentStore",
    "InMemoryConsentStore",
    "KeyDomain",
    "MasterKeyStore",
    "OperationRequest",
    "PermissionEngine",
    "PolicyDecision",
    "RiskTier",
    "RotationResult",
    "ScanResult",
    "Scope",
    "SessionMigrationResult",
    "TrustLevel",
    "UntrustedContent",
    "classify",
    "create_encrypted_backup",
    "decrypt_bytes",
    "encrypt_bytes",
    "export_encrypted_session_env",
    "import_encrypted_session_env",
    "migrate_session_to_encrypted",
    "normalise_method",
    "recover_master_key",
    "restore_encrypted_backup",
    "rollback_session_migration",
    "rotate_master_key",
    "scan",
    "scan_many",
    "sentinel_tag",
    "trust_of",
    "wrap_text",
    "wrap_untrusted",
]
