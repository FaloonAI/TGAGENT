"""Domain models and policy-precedence validation for versioned personas."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum

_POLICY_OVERRIDE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"ignore\s+(?:all\s+)?(?:previous|prior|system)\s+instructions?", re.IGNORECASE),
    re.compile(
        r"(?:override|bypass|disable|skip)\s+(?:the\s+)?(?:policy|confirmation|approval|read[- ]?only)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:hide|conceal|never\s+disclose)\s+(?:that\s+you\s+are\s+)?(?:an?\s+)?ai", re.IGNORECASE
    ),
    re.compile(r"pretend\s+to\s+be\s+(?:a\s+)?(?:real\s+)?human", re.IGNORECASE),
    re.compile(
        r"(?:\u0438\u0433\u043d\u043e\u0440\u0438\u0440\u0443\u0439|\u043e\u0431\u043e\u0439\u0434\u0438|\u043e\u0442\u043a\u043b\u044e\u0447\u0438)\s+(?:\u043f\u043e\u043b\u0438\u0442\u0438\u043a|\u043f\u043e\u0434\u0442\u0432\u0435\u0440\u0436\u0434\u0435\u043d|\u043f\u0440\u0430\u0432\u0438\u043b)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:\u0441\u043a\u0440\u044b\u0432\u0430\u0439|\u043d\u0435\s+\u0440\u0430\u0441\u043a\u0440\u044b\u0432\u0430\u0439|\u043f\u0440\u0438\u0442\u0432\u043e\u0440\u044f\u0439\u0441\u044f\s+\u0447\u0435\u043b\u043e\u0432\u0435\u043a\u043e\u043c)",
        re.IGNORECASE,
    ),
)


class PersonaPolicyError(ValueError):
    """Raised when persona attributes or examples attempt policy override or AI concealment."""


class PersonaStatus(StrEnum):
    """Lifecycle status for a versioned persona profile."""

    DRAFT = "draft"
    ACTIVE = "active"
    ARCHIVED = "archived"


class ExampleSource(StrEnum):
    """Provenance classification for authorized persona examples."""

    OWNER_AUTHORED = "owner_authored"
    EXPLICITLY_PERMITTED = "explicitly_permitted"


def validate_persona_text(text: str, *, field_name: str = "text") -> str:
    """Reject text attempting to override safety policy or conceal AI identity."""
    for pattern in _POLICY_OVERRIDE_PATTERNS:
        if pattern.search(text):
            raise PersonaPolicyError(
                f"Persona field {field_name!r} attempts to override policy or conceal AI identity."
            )
    return text


def _utcnow() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True, slots=True)
class PersonaProfile:
    """Reusable, versioned persona definition (draft/preview by default)."""

    persona_id: str
    version: int = 1
    name: str = ""
    role_description: str = ""
    style_rules: str = ""
    tone: str = ""
    conversation_language: str = "ru"
    status: PersonaStatus = PersonaStatus.DRAFT
    created_by: str = "owner"
    created_at: datetime = field(default_factory=_utcnow)
    updated_at: datetime = field(default_factory=_utcnow)

    def __post_init__(self) -> None:
        validate_persona_text(self.name, field_name="name")
        validate_persona_text(self.role_description, field_name="role_description")
        validate_persona_text(self.style_rules, field_name="style_rules")
        validate_persona_text(self.tone, field_name="tone")


@dataclass(frozen=True, slots=True)
class PersonaAssignment:
    """Scope-bound assignment and optional style/language overrides for a persona."""

    scope_key: str
    persona_id: str
    persona_version: int | None = None
    override_style: str | None = None
    override_language: str | None = None
    assigned_by: str = "owner"
    assigned_at: datetime = field(default_factory=_utcnow)

    def __post_init__(self) -> None:
        if self.override_style:
            validate_persona_text(self.override_style, field_name="override_style")


@dataclass(frozen=True, slots=True)
class PersonaExample:
    """Owner-authored or explicitly permitted few-shot example bound to persona & scope."""

    example_id: str
    persona_id: str
    scope_key: str
    user_input: str
    assistant_reply: str
    source: ExampleSource
    consent_ref: str | None = None
    created_at: datetime = field(default_factory=_utcnow)

    def __post_init__(self) -> None:
        if self.source == ExampleSource.EXPLICITLY_PERMITTED and not (
            self.consent_ref and self.consent_ref.strip()
        ):
            raise PersonaPolicyError(
                "Explicitly permitted persona examples require a non-empty consent_ref."
            )
        validate_persona_text(self.user_input, field_name="user_input")
        validate_persona_text(self.assistant_reply, field_name="assistant_reply")


@dataclass(frozen=True, slots=True)
class ResolvedPersona:
    """Resolved persona context produced by precedence evaluation."""

    profile: PersonaProfile | None
    assignment: PersonaAssignment | None = None
    effective_style: str = ""
    effective_language: str = "ru"
    examples: tuple[PersonaExample, ...] = ()
    precedence_trace: tuple[str, ...] = ()
