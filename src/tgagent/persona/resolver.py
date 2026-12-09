"""Scope-first persona resolver with documented deterministic precedence."""

from __future__ import annotations

from typing import TYPE_CHECKING

from tgagent.config.settings import PersonaSettings
from tgagent.persona.models import PersonaProfile, PersonaStatus, ResolvedPersona

if TYPE_CHECKING:
    from tgagent.storage.base import PersonaRepository

#: Precedence order from highest specificity to fallback:
#: 1. chat+actor scope (`chat:<id>:actor:<id>`)
#: 2. chat scope (`chat:<id>`)
#: 3. account scope (`account:<id>`)
#: 4. global scope (`global`)
#: 5. default (no persona override; core system prompt only)
PRECEDENCE_ORDER: tuple[str, ...] = (
    "chat_actor",
    "chat",
    "account",
    "global",
    "default",
)


def build_scope_candidates(
    *,
    account_id: str | None = None,
    chat_id: str | None = None,
    actor_id: str | None = None,
) -> list[str]:
    """Return candidate scope keys ordered from highest to lowest precedence."""
    candidates: list[str] = []
    if chat_id and actor_id:
        candidates.append(f"chat:{chat_id}:actor:{actor_id}")
    if chat_id:
        candidates.append(f"chat:{chat_id}")
    if account_id:
        candidates.append(f"account:{account_id}")
    candidates.append("global")
    return candidates


class PersonaResolver:
    """Resolve the active (or preview) persona and scoped examples for a context."""

    def __init__(self, repository: PersonaRepository, settings: PersonaSettings) -> None:
        self._repo = repository
        self._settings = settings

    async def resolve(
        self,
        *,
        account_id: str | None = None,
        chat_id: str | None = None,
        actor_id: str | None = None,
        include_drafts: bool = False,
    ) -> ResolvedPersona:
        """Resolve the highest-precedence eligible persona for the given scope."""
        candidates = build_scope_candidates(
            account_id=account_id,
            chat_id=chat_id,
            actor_id=actor_id,
        )
        trace: list[str] = []

        for scope_key in candidates:
            assignment = await self._repo.get_assignment(scope_key)
            if assignment is None:
                trace.append(f"{scope_key}:none")
                continue

            profile = await self._select_profile(
                assignment.persona_id,
                version=assignment.persona_version,
                include_drafts=include_drafts,
            )
            if profile is None:
                trace.append(f"{scope_key}:{assignment.persona_id}:ineligible")
                continue

            examples = await self._repo.list_examples(
                profile.persona_id,
                scope_key=scope_key,
                limit=self._settings.max_examples_in_prompt,
            )
            effective_style = assignment.override_style or profile.style_rules
            effective_language = assignment.override_language or profile.conversation_language
            trace.append(f"{scope_key}:{profile.persona_id}@v{profile.version}({profile.status})")
            return ResolvedPersona(
                profile=profile,
                assignment=assignment,
                effective_style=effective_style,
                effective_language=effective_language,
                examples=tuple(examples),
                precedence_trace=tuple(trace),
            )

        trace.append("default:none")
        return ResolvedPersona(profile=None, precedence_trace=tuple(trace))

    async def _select_profile(
        self,
        persona_id: str,
        *,
        version: int | None,
        include_drafts: bool,
    ) -> PersonaProfile | None:
        if version is not None:
            profile = await self._repo.get_profile(persona_id, version=version)
        else:
            profile = await self._repo.get_latest_profile(
                persona_id,
                active_only=not include_drafts,
            )
        if profile is None:
            return None
        if profile.status == PersonaStatus.ARCHIVED:
            return None
        if profile.status == PersonaStatus.DRAFT and not include_drafts:
            return None
        return profile
