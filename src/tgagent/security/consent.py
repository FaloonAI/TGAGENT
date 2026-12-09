"""Scoped consent contracts and in-memory store for policy authorization.

Consent is explicit, purpose-bound, time-bounded, and revocable. Unknown,
expired, revoked, cross-chat, or wrong-purpose requests fail closed.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol, runtime_checkable


def _normalise_scope_value(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = str(value).strip()
    if not cleaned:
        return None
    if cleaned.startswith("@"):
        cleaned = cleaned[1:]
    return cleaned.casefold()


@dataclass(slots=True, frozen=True)
class Scope:
    """Explicit authorization scope for an operation or consent record."""

    profile_id: str = "default"
    account_id: str = "default"
    chat_id: str | None = None
    actor_id: str | None = None
    purpose: str = "general"


@dataclass(slots=True, frozen=True)
class ConsentRecord:
    """A bounded, revocable consent grant for a specific scope and purposes."""

    consent_id: str
    scope: Scope
    subject: str
    purposes: frozenset[str]
    granted_at: datetime
    expires_at: datetime | None = None
    revoked_at: datetime | None = None
    proof_ref: str = ""

    def is_active(self, *, now: datetime | None = None) -> bool:
        """Return ``True`` when the consent has not been revoked or expired."""
        current = now or datetime.now(UTC)
        if self.revoked_at is not None and current >= self.revoked_at:
            return False
        return not (self.expires_at is not None and current >= self.expires_at)

    def permits(
        self,
        *,
        actor_id: str | None,
        chat_id: str | None,
        purpose: str | None,
        profile_id: str = "default",
        account_id: str = "default",
        now: datetime | None = None,
    ) -> tuple[bool, str]:
        """Deterministically validate consent against actor, chat, purpose, and time."""
        current = now or datetime.now(UTC)
        if self.revoked_at is not None and current >= self.revoked_at:
            return False, "Consent has been revoked."
        if self.expires_at is not None and current >= self.expires_at:
            return False, "Consent has expired."
        if self.scope.profile_id != profile_id or self.scope.account_id != account_id:
            return False, "Consent scope does not match profile or account."

        expected_actor = _normalise_scope_value(self.scope.actor_id or self.subject)
        actual_actor = _normalise_scope_value(actor_id)
        if expected_actor is not None and actual_actor != expected_actor:
            return False, "Consent does not cover this actor."

        expected_chat = _normalise_scope_value(self.scope.chat_id)
        actual_chat = _normalise_scope_value(chat_id)
        if expected_chat is not None and actual_chat != expected_chat:
            return False, "Cross-chat access denied by consent scope."

        requested_purpose = (purpose or self.scope.purpose or "").strip().casefold()
        permitted_purposes = {p.strip().casefold() for p in self.purposes if p.strip()}
        if not requested_purpose or requested_purpose not in permitted_purposes:
            return False, f"Consent does not permit purpose {requested_purpose!r}."

        return True, "Active consent verified."


@runtime_checkable
class ConsentStore(Protocol):
    """Lookup and revocation interface for consent records."""

    def get(self, consent_id: str) -> ConsentRecord | None: ...

    def find_active(self, scope: Scope, *, now: datetime | None = None) -> ConsentRecord | None: ...

    def grant(self, record: ConsentRecord) -> None: ...

    def revoke(self, consent_id: str, *, revoked_at: datetime | None = None) -> bool: ...


class InMemoryConsentStore:
    """Thread-safe / single-process in-memory consent registry."""

    def __init__(self) -> None:
        self._records: dict[str, ConsentRecord] = {}

    def get(self, consent_id: str) -> ConsentRecord | None:
        return self._records.get(consent_id)

    def grant(self, record: ConsentRecord) -> None:
        self._records[record.consent_id] = record

    def revoke(self, consent_id: str, *, revoked_at: datetime | None = None) -> bool:
        existing = self._records.get(consent_id)
        if existing is None:
            return False
        ts = revoked_at or datetime.now(UTC)
        self._records[consent_id] = ConsentRecord(
            consent_id=existing.consent_id,
            scope=existing.scope,
            subject=existing.subject,
            purposes=existing.purposes,
            granted_at=existing.granted_at,
            expires_at=existing.expires_at,
            revoked_at=ts,
            proof_ref=existing.proof_ref,
        )
        return True

    def find_active(self, scope: Scope, *, now: datetime | None = None) -> ConsentRecord | None:
        current = now or datetime.now(UTC)
        for record in reversed(list(self._records.values())):
            ok, _ = record.permits(
                actor_id=scope.actor_id,
                chat_id=scope.chat_id,
                purpose=scope.purpose,
                profile_id=scope.profile_id,
                account_id=scope.account_id,
                now=current,
            )
            if ok:
                return record
        return None

    def list_all(self) -> list[ConsentRecord]:
        """Return all stored consent records in insertion order."""
        return list(self._records.values())
