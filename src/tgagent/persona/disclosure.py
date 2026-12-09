"""Deterministic outbound AI disclosure enforcement and anti-impersonation guard."""

from __future__ import annotations

import re

from tgagent.errors import PermissionDenied
from tgagent.risk import RiskTier

_IMPERSONATION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bi\s+am\s+(?:a\s+)?real\s+human\b", re.IGNORECASE),
    re.compile(r"\bi\s+am\s+not\s+(?:an?\s+)?(?:ai|bot|assistant)\b", re.IGNORECASE),
    re.compile(r"\bnot\s+an?\s+ai\b", re.IGNORECASE),
    re.compile(
        r"\b\u044f\s+(?:\u0440\u0435\u0430\u043b\u044c\u043d\u044b\u0439|\u0436\u0438\u0432\u043e\u0439)\s+\u0447\u0435\u043b\u043e\u0432\u0435\u043a\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b\u044f\s+\u043d\u0435\s+(?:\u0438\u0438|\u0431\u043e\u0442|\u0430\u0441\u0441\u0438\u0441\u0442\u0435\u043d\u0442)\b",
        re.IGNORECASE,
    ),
)

_EXISTING_DISCLOSURE_TOKENS: tuple[str, ...] = (
    "[ai]",
    "[\u0438\u0438]",
    "(ai)",
    "(\u0438\u0438)",
)


class DisclosureViolationError(PermissionDenied):
    """Raised when outbound text attempts covert human impersonation or hides AI nature."""


class OutboundDisclosureEnforcer:
    """Enforce AI identity disclosure outside the LLM prompt on outbound messages."""

    def enforce(
        self,
        text: str,
        *,
        marker: str = "[AI]",
        require_disclosure: bool = True,
    ) -> str:
        """Validate against covert impersonation and ensure AI disclosure marker is present."""
        for pattern in _IMPERSONATION_PATTERNS:
            if pattern.search(text):
                raise DisclosureViolationError(
                    "Outbound message rejected: covert human impersonation or AI denial is forbidden.",
                    method="send_message",
                    risk=RiskTier.EXTERNALLY_VISIBLE,
                )

        if not require_disclosure:
            return text

        lowered = text.lower()
        clean_marker = marker.strip() or "[AI]"
        if clean_marker.lower() in lowered or any(
            token in lowered for token in _EXISTING_DISCLOSURE_TOKENS
        ):
            return text
        return f"{clean_marker} {text}"
