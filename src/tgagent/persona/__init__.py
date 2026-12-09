"""Persona engine: versioned personas, scoped overrides, authorized examples, and disclosure."""

from tgagent.persona.disclosure import DisclosureViolationError, OutboundDisclosureEnforcer
from tgagent.persona.models import (
    ExampleSource,
    PersonaAssignment,
    PersonaExample,
    PersonaPolicyError,
    PersonaProfile,
    PersonaStatus,
    ResolvedPersona,
    validate_persona_text,
)
from tgagent.persona.resolver import (
    PRECEDENCE_ORDER,
    PersonaResolver,
    build_scope_candidates,
)

__all__ = [
    "PRECEDENCE_ORDER",
    "DisclosureViolationError",
    "ExampleSource",
    "OutboundDisclosureEnforcer",
    "PersonaAssignment",
    "PersonaExample",
    "PersonaPolicyError",
    "PersonaProfile",
    "PersonaResolver",
    "PersonaStatus",
    "ResolvedPersona",
    "build_scope_candidates",
    "validate_persona_text",
]
