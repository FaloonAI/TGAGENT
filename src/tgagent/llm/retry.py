"""Retry with exponential backoff and full jitter.

Used by every provider adapter for transient failures (rate limits, overload,
connection resets). Full jitter — a uniform draw over ``[0, delay]`` rather than
``delay ± noise`` — is what actually breaks up thundering herds when several
runs retry at once.

A ``Retry-After`` value from the provider always wins over the computed delay:
the server knows better than the client when it will be ready.
"""

from __future__ import annotations

import asyncio
import random
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any, TypeVar

from tgagent.errors import LLMTransientError
from tgagent.observability.logging import get_logger

log = get_logger(__name__)

T = TypeVar("T")


def compute_delay(
    attempt: int, *, base: float, cap: float, retry_after: float | None = None
) -> float:
    """Delay before *attempt* (1-based), honouring an explicit ``Retry-After``."""
    if retry_after is not None and retry_after >= 0:
        return min(retry_after, cap)
    exponential = min(cap, base * (2 ** (attempt - 1)))
    return random.uniform(0, exponential)  # noqa: S311 - jitter, not cryptography


async def retry_async(
    operation: Callable[[], Awaitable[T]],
    *,
    max_retries: int,
    base_delay: float = 1.0,
    max_delay: float = 30.0,
    description: str = "operation",
    uncertain_external_write: bool = False,
) -> T:
    """Run *operation*, retrying :class:`LLMTransientError` up to *max_retries* times.

    Non-transient errors propagate immediately — retrying a 400 is pointless and
    just multiplies the latency of a failure the caller needs to see. When
    ``uncertain_external_write=True``, timeouts also propagate immediately
    without retrying because the external side effect may have succeeded.
    """
    last: LLMTransientError | None = None
    for attempt in range(1, max_retries + 2):
        try:
            return await operation()
        except TimeoutError:
            if uncertain_external_write:
                log.warning(
                    "llm.retry_blocked_uncertain_timeout",
                    description=description,
                    attempt=attempt,
                )
            raise
        except LLMTransientError as exc:
            last = exc
            if attempt > max_retries:
                break
            delay = compute_delay(
                attempt, base=base_delay, cap=max_delay, retry_after=exc.retry_after
            )
            log.warning(
                "llm.retry",
                description=description,
                attempt=attempt,
                max_retries=max_retries,
                delay_seconds=round(delay, 2),
                reason=str(exc),
            )
            await asyncio.sleep(delay)

    assert last is not None  # loop only exits via return or a captured error
    raise LLMTransientError(
        f"{description} failed after {max_retries + 1} attempts: {last.user_message}",
        retry_after=last.retry_after,
    ) from last


_TRANSIENT_STATUS_CODES = frozenset({429, 500, 502, 503, 504, 529})
_TRANSIENT_MARKERS = (
    "overloaded",
    "overloaded_error",
    "service_unavailable",
    "service temporarily unavailable",
    "temporarily unavailable",
    "rate_limit",
    "too many requests",
    "bad gateway",
    "gateway timeout",
)


def extract_retry_after(exc: Any) -> float | None:
    """Extract a numeric ``Retry-After`` header from an SDK exception, if any."""
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", None)
    if not headers:
        return None
    try:
        return float(headers.get("retry-after"))
    except (TypeError, ValueError):
        return None


def is_transient_api_error(exc: Any) -> bool:
    """Return True when an SDK ``APIError`` (including SSE mid-stream payloads) is transient."""
    status = getattr(exc, "status_code", None)
    if isinstance(status, int) and status in _TRANSIENT_STATUS_CODES:
        return True

    candidates: list[str] = [str(exc)]
    for attr in ("code", "type", "message"):
        val = getattr(exc, attr, None)
        if val is not None:
            candidates.append(str(val))

    body = getattr(exc, "body", None)
    if isinstance(body, dict):
        candidates.extend(
            str(body[key])
            for key in ("code", "type", "message", "status")
            if body.get(key) is not None
        )
        nested = body.get("error")
        if isinstance(nested, dict):
            candidates.extend(
                str(nested[key])
                for key in ("code", "type", "message", "status")
                if nested.get(key) is not None
            )
        elif nested is not None:
            candidates.append(str(nested))
    elif body is not None:
        candidates.append(str(body))

    for item in candidates:
        stripped = item.strip()
        if stripped.isdigit() and int(stripped) in _TRANSIENT_STATUS_CODES:
            return True
        lowered = stripped.lower()
        if any(marker in lowered for marker in _TRANSIENT_MARKERS):
            return True
    return False


async def retry_stream_async(
    open_stream: Callable[[], AsyncIterator[T]],
    *,
    is_content: Callable[[T], bool],
    max_retries: int,
    base_delay: float = 1.0,
    max_delay: float = 30.0,
    description: str = "stream",
    uncertain_external_write: bool = False,
) -> AsyncIterator[T]:
    """Iterate *open_stream()*, retrying :class:`LLMTransientError` only before first content.

    Once *is_content(item)* returns True for any yielded item, retries are disabled
    for the remainder of the stream so callers never receive duplicated output.
    """
    last: LLMTransientError | None = None
    for attempt in range(1, max_retries + 2):
        emitted_content = False
        try:
            async for item in open_stream():
                if is_content(item):
                    emitted_content = True
                yield item
            return
        except TimeoutError:
            if uncertain_external_write:
                log.warning(
                    "llm.retry_blocked_uncertain_timeout",
                    description=description,
                    attempt=attempt,
                )
            raise
        except LLMTransientError as exc:
            if emitted_content:
                raise
            last = exc
            if attempt > max_retries:
                break
            delay = compute_delay(
                attempt, base=base_delay, cap=max_delay, retry_after=exc.retry_after
            )
            log.warning(
                "llm.retry",
                description=description,
                attempt=attempt,
                max_retries=max_retries,
                delay_seconds=round(delay, 2),
                reason=str(exc),
            )
            await asyncio.sleep(delay)

    assert last is not None
    raise LLMTransientError(
        f"{description} failed after {max_retries + 1} attempts: {last.user_message}",
        retry_after=last.retry_after,
    ) from last
