"""Deterministic outbound LLM provider gate and payload sanitisation.

Every call to an LLM provider passes through :class:`OutboundProviderGate` so
purpose limits, local-only policy, active consent requirements (when enabled),
and secret redaction are enforced in code rather than by prompt advice.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from urllib.parse import urlparse

from tgagent.config.settings import PermissionSettings
from tgagent.errors import PermissionDenied
from tgagent.llm.base import (
    AudioPart,
    ContentPart,
    DocumentPart,
    ImagePart,
    Message,
    SystemPrompt,
    TextPart,
    ToolResultPart,
)
from tgagent.observability.redaction import SecretRegistry, redact_text
from tgagent.security.consent import ConsentStore

_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


@dataclass(slots=True, frozen=True)
class EgressContext:
    """Scope and purpose metadata for an outbound LLM provider call."""

    purpose: str = "general"
    chat_id: str | None = None
    actor_id: str | None = None
    profile_id: str = "default"
    account_id: str = "default"


def is_local_provider(provider: str, base_url: str | None) -> bool:
    """Return ``True`` if the configured provider does not leave the host."""
    normalised = provider.strip().casefold()
    if normalised == "fake":
        return True
    if base_url:
        parsed = urlparse(base_url)
        host = (parsed.hostname or "").strip().casefold()
        if host in _LOOPBACK_HOSTS:
            return True
    return False


class OutboundProviderGate:
    """Deterministic gate and secret redactor for outbound LLM calls."""

    def __init__(
        self,
        settings: PermissionSettings,
        *,
        consent_store: ConsentStore | None = None,
        secret_registry: SecretRegistry | None = None,
    ) -> None:
        self._settings = settings
        self._consent_store = consent_store
        self._secret_registry = secret_registry

    def authorize(
        self,
        *,
        provider: str,
        base_url: str | None,
        context: EgressContext | None = None,
    ) -> None:
        """Fail closed unless purpose, locality, and consent requirements are met."""
        ctx = context or EgressContext()
        purpose = ctx.purpose.strip().casefold()
        allowed = {
            p.strip().casefold() for p in self._settings.allowed_egress_purposes if p.strip()
        }
        if not purpose or purpose not in allowed:
            raise PermissionDenied(
                f"Outbound provider call denied for unpermitted purpose {ctx.purpose!r}.",
                method="llm.outbound",
                risk="externally_visible",
            )

        local = is_local_provider(provider, base_url)
        if self._settings.local_only_provider and not local:
            raise PermissionDenied(
                f"Outbound provider {provider!r} is blocked by local_only_provider policy.",
                method="llm.outbound",
                risk="externally_visible",
            )

        if self._settings.require_consent and not local:
            if self._consent_store is None:
                raise PermissionDenied(
                    "Outbound provider call requires active consent, but no consent store is configured.",
                    method="llm.outbound",
                    risk="externally_visible",
                )
            from tgagent.security.consent import Scope

            scope = Scope(
                profile_id=ctx.profile_id,
                account_id=ctx.account_id,
                chat_id=ctx.chat_id,
                actor_id=ctx.actor_id,
                purpose=purpose,
            )
            if self._consent_store.find_active(scope) is None:
                raise PermissionDenied(
                    f"No active consent covers outbound provider call for purpose {purpose!r}.",
                    method="llm.outbound",
                    risk="externally_visible",
                )

    def sanitise_system(self, system: SystemPrompt) -> SystemPrompt:
        """Redact registered secrets and credential patterns from system blocks."""
        if isinstance(system, str):
            return redact_text(system, registry=self._secret_registry)
        return [redact_text(block, registry=self._secret_registry) for block in system]

    def sanitise_messages(self, messages: Sequence[Message]) -> list[Message]:
        """Redact registered secrets and credential patterns from outbound messages."""
        sanitised: list[Message] = []
        for msg in messages:
            parts: list[ContentPart] = []
            for part in msg.content:
                if isinstance(part, TextPart):
                    parts.append(TextPart(redact_text(part.text, registry=self._secret_registry)))
                elif isinstance(part, ImagePart):
                    parts.append(
                        ImagePart(
                            data_base64=part.data_base64,
                            mime_type=part.mime_type,
                            size_bytes=part.size_bytes,
                            fallback_text=redact_text(
                                part.fallback_text, registry=self._secret_registry
                            ),
                            source_ref=part.source_ref,
                        )
                    )
                elif isinstance(part, DocumentPart):
                    parts.append(
                        DocumentPart(
                            file_name=part.file_name,
                            mime_type=part.mime_type,
                            text=redact_text(part.text, registry=self._secret_registry),
                            size_bytes=part.size_bytes,
                            truncated=part.truncated,
                            source_ref=part.source_ref,
                        )
                    )
                elif isinstance(part, AudioPart):
                    parts.append(
                        AudioPart(
                            data_base64=part.data_base64,
                            mime_type=part.mime_type,
                            size_bytes=part.size_bytes,
                            duration_seconds=part.duration_seconds,
                            fallback_text=redact_text(
                                part.fallback_text, registry=self._secret_registry
                            ),
                            source_ref=part.source_ref,
                        )
                    )
                elif isinstance(part, ToolResultPart):
                    parts.append(
                        ToolResultPart(
                            tool_call_id=part.tool_call_id,
                            content=redact_text(part.content, registry=self._secret_registry),
                            is_error=part.is_error,
                        )
                    )
                else:
                    parts.append(part)
            sanitised.append(Message(role=msg.role, content=parts))
        return sanitised
