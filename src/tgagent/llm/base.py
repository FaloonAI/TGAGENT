"""Provider-neutral LLM types and the :class:`LLMProvider` protocol.

Nothing above this module knows which vendor is in use. Adapters translate
between these types and their SDK; the agent runtime only ever sees these.

The shape is deliberately the *intersection* of what modern tool-calling APIs
offer — a message list, content blocks, tool specs, tool calls, tool results, a
stop reason and a usage record. Vendor-specific extras ride along in
``Completion.raw`` and ``GenerationParams.extra`` rather than leaking into the
common types.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Protocol, runtime_checkable

from tgagent.errors import UnsupportedCapabilityError

_REMOTE_URL_PREFIXES = ("http://", "https://", "ftp://", "file://", "//")
DEFAULT_SUPPORTED_IMAGE_MIMES: frozenset[str] = frozenset(
    {"image/jpeg", "image/png", "image/webp", "image/gif"}
)
DEFAULT_SUPPORTED_AUDIO_MIMES: frozenset[str] = frozenset(
    {"audio/wav", "audio/x-wav", "audio/ogg", "audio/mpeg", "audio/mp4"}
)


def _reject_remote_uri(value: str | None, *, field_name: str) -> None:
    if not value:
        return
    lowered = value.strip().lower()
    if lowered.startswith(_REMOTE_URL_PREFIXES) or (
        lowered.startswith("data:") and ";base64," not in lowered
    ):
        raise ValueError(
            f"Remote URL or unapproved URI is not allowed in {field_name}; "
            "use validated inline base64 media instead."
        )


class Role(StrEnum):
    SYSTEM = "system"
    USER = "user"
    ASSISTANT = "assistant"
    TOOL = "tool"


# ------------------------------------------------------------ content parts --
@dataclass(slots=True, frozen=True)
class TextPart:
    """Plain text within a message."""

    text: str
    type: str = "text"


@dataclass(slots=True, frozen=True)
class ToolCallPart:
    """The assistant asking for a tool to be run."""

    id: str
    name: str
    arguments: dict[str, Any]
    type: str = "tool_call"


@dataclass(slots=True, frozen=True)
class ToolResultPart:
    """The outcome of a tool call, fed back to the model.

    ``is_error`` matters: providers use it to tell the model the call failed
    rather than returning an error string it might mistake for data.
    """

    tool_call_id: str
    content: str
    is_error: bool = False
    type: str = "tool_result"


@dataclass(slots=True, frozen=True)
class ImagePart:
    """Validated inline image content within a message (no remote URL fetching)."""

    data_base64: str
    mime_type: str
    size_bytes: int
    fallback_text: str = ""
    source_ref: str = ""
    type: str = "image"

    def __post_init__(self) -> None:
        _reject_remote_uri(self.data_base64, field_name="data_base64")
        _reject_remote_uri(self.source_ref, field_name="source_ref")
        if not self.mime_type.lower().startswith("image/"):
            raise ValueError(f"Invalid image MIME type: {self.mime_type!r}")
        if self.size_bytes < 0:
            raise ValueError("size_bytes must be non-negative")


@dataclass(slots=True, frozen=True)
class DocumentPart:
    """Inert extracted text representation of a document."""

    file_name: str
    mime_type: str
    text: str
    size_bytes: int
    truncated: bool = False
    source_ref: str = ""
    type: str = "document"

    def __post_init__(self) -> None:
        _reject_remote_uri(self.source_ref, field_name="source_ref")
        if self.size_bytes < 0:
            raise ValueError("size_bytes must be non-negative")

    def as_prompt_text(self) -> str:
        note = " (truncated)" if self.truncated else ""
        return f"[Document: {self.file_name} | {self.mime_type}{note}]\n{self.text}"


@dataclass(slots=True, frozen=True)
class AudioPart:
    """Validated inline audio content within a message (no remote URL fetching)."""

    data_base64: str
    mime_type: str
    size_bytes: int
    duration_seconds: float = 0.0
    fallback_text: str = ""
    source_ref: str = ""
    type: str = "audio"

    def __post_init__(self) -> None:
        _reject_remote_uri(self.data_base64, field_name="data_base64")
        _reject_remote_uri(self.source_ref, field_name="source_ref")
        if not self.mime_type.lower().startswith("audio/"):
            raise ValueError(f"Invalid audio MIME type: {self.mime_type!r}")
        if self.size_bytes < 0:
            raise ValueError("size_bytes must be non-negative")
        if self.duration_seconds < 0:
            raise ValueError("duration_seconds must be non-negative")


ContentPart = TextPart | ImagePart | DocumentPart | AudioPart | ToolCallPart | ToolResultPart


@dataclass(slots=True)
class Message:
    """One turn in the conversation sent to the provider."""

    role: Role
    content: list[ContentPart] = field(default_factory=list)

    @classmethod
    def user(cls, text: str) -> Message:
        return cls(role=Role.USER, content=[TextPart(text)])

    @classmethod
    def assistant(cls, text: str) -> Message:
        return cls(role=Role.ASSISTANT, content=[TextPart(text)])

    @classmethod
    def tool_results(cls, results: Sequence[ToolResultPart]) -> Message:
        """Tool results always travel as a *user* turn — that is how the wire
        format works on every provider we target."""
        return cls(role=Role.USER, content=list(results))

    @property
    def text(self) -> str:
        """Concatenated text parts, ignoring tool traffic."""
        return "".join(p.text for p in self.content if isinstance(p, TextPart))

    @property
    def tool_calls(self) -> list[ToolCallPart]:
        return [p for p in self.content if isinstance(p, ToolCallPart)]

    def to_dict(self) -> dict[str, Any]:
        """Serialise for persistence. Round-trips through :meth:`from_dict`."""
        parts: list[dict[str, Any]] = []
        for part in self.content:
            if isinstance(part, TextPart):
                parts.append({"type": "text", "text": part.text})
            elif isinstance(part, ImagePart):
                parts.append(
                    {
                        "type": "image",
                        "data_base64": part.data_base64,
                        "mime_type": part.mime_type,
                        "size_bytes": part.size_bytes,
                        "fallback_text": part.fallback_text,
                        "source_ref": part.source_ref,
                    }
                )
            elif isinstance(part, DocumentPart):
                parts.append(
                    {
                        "type": "document",
                        "file_name": part.file_name,
                        "mime_type": part.mime_type,
                        "text": part.text,
                        "size_bytes": part.size_bytes,
                        "truncated": part.truncated,
                        "source_ref": part.source_ref,
                    }
                )
            elif isinstance(part, AudioPart):
                parts.append(
                    {
                        "type": "audio",
                        "data_base64": part.data_base64,
                        "mime_type": part.mime_type,
                        "size_bytes": part.size_bytes,
                        "duration_seconds": part.duration_seconds,
                        "fallback_text": part.fallback_text,
                        "source_ref": part.source_ref,
                    }
                )
            elif isinstance(part, ToolCallPart):
                parts.append(
                    {
                        "type": "tool_call",
                        "id": part.id,
                        "name": part.name,
                        "arguments": part.arguments,
                    }
                )
            else:
                parts.append(
                    {
                        "type": "tool_result",
                        "tool_call_id": part.tool_call_id,
                        "content": part.content,
                        "is_error": part.is_error,
                    }
                )
        return {"role": self.role.value, "content": parts}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Message:
        parts: list[ContentPart] = []
        for raw in data.get("content", []):
            kind = raw.get("type")
            if kind == "text":
                parts.append(TextPart(raw.get("text", "")))
            elif kind == "image":
                parts.append(
                    ImagePart(
                        data_base64=str(raw.get("data_base64", "")),
                        mime_type=str(raw.get("mime_type", "image/jpeg")),
                        size_bytes=int(raw.get("size_bytes", 0)),
                        fallback_text=str(raw.get("fallback_text", "")),
                        source_ref=str(raw.get("source_ref", "")),
                    )
                )
            elif kind == "document":
                parts.append(
                    DocumentPart(
                        file_name=str(raw.get("file_name", "document.txt")),
                        mime_type=str(raw.get("mime_type", "text/plain")),
                        text=str(raw.get("text", "")),
                        size_bytes=int(raw.get("size_bytes", 0)),
                        truncated=bool(raw.get("truncated", False)),
                        source_ref=str(raw.get("source_ref", "")),
                    )
                )
            elif kind == "audio":
                parts.append(
                    AudioPart(
                        data_base64=str(raw.get("data_base64", "")),
                        mime_type=str(raw.get("mime_type", "audio/wav")),
                        size_bytes=int(raw.get("size_bytes", 0)),
                        duration_seconds=float(raw.get("duration_seconds", 0.0)),
                        fallback_text=str(raw.get("fallback_text", "")),
                        source_ref=str(raw.get("source_ref", "")),
                    )
                )
            elif kind == "tool_call":
                parts.append(
                    ToolCallPart(
                        id=raw.get("id", ""),
                        name=raw.get("name", ""),
                        arguments=raw.get("arguments", {}),
                    )
                )
            elif kind == "tool_result":
                parts.append(
                    ToolResultPart(
                        tool_call_id=raw.get("tool_call_id", ""),
                        content=raw.get("content", ""),
                        is_error=bool(raw.get("is_error", False)),
                    )
                )
        return cls(role=Role(data.get("role", "user")), content=parts)


# -------------------------------------------------------------------- tools --
@dataclass(slots=True, frozen=True)
class ToolSpec:
    """A tool as advertised to the model."""

    name: str
    description: str
    #: JSON Schema for the arguments object.
    parameters: dict[str, Any]


# --------------------------------------------------------------- completion --
class StopReason(StrEnum):
    END_TURN = "end_turn"
    TOOL_USE = "tool_use"
    MAX_TOKENS = "max_tokens"
    STOP_SEQUENCE = "stop_sequence"
    REFUSAL = "refusal"
    OTHER = "other"


@dataclass(slots=True, frozen=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0

    @property
    def total(self) -> int:
        return self.input_tokens + self.output_tokens

    def __add__(self, other: Usage) -> Usage:
        return Usage(
            input_tokens=self.input_tokens + other.input_tokens,
            output_tokens=self.output_tokens + other.output_tokens,
            cache_read_tokens=self.cache_read_tokens + other.cache_read_tokens,
            cache_write_tokens=self.cache_write_tokens + other.cache_write_tokens,
        )


@dataclass(slots=True)
class Completion:
    """What a provider returned for one request."""

    message: Message
    stop_reason: StopReason = StopReason.END_TURN
    usage: Usage = field(default_factory=Usage)
    model: str = ""
    #: The untouched provider payload, for debugging and provider-specific needs.
    raw: Any = None

    @property
    def text(self) -> str:
        return self.message.text

    @property
    def tool_calls(self) -> list[ToolCallPart]:
        return self.message.tool_calls


# ------------------------------------------------------------------ streaming --
@dataclass(slots=True, frozen=True)
class StreamEvent:
    """An incremental update while a response is being generated.

    ``kind`` is one of ``text``, ``thinking``, ``tool_call``, or ``done``.
    Interfaces render ``text``; everything else is optional to display.
    """

    kind: str
    text: str = ""
    tool_call: ToolCallPart | None = None
    completion: Completion | None = None


# ----------------------------------------------------------------- request --
@dataclass(slots=True)
class GenerationParams:
    """Per-request generation settings.

    Every field is optional so an adapter can omit parameters its provider or
    model rejects — several current models 400 on ``temperature``, so sending it
    unconditionally would be a bug.
    """

    max_output_tokens: int = 4096
    temperature: float | None = None
    top_p: float | None = None
    effort: str | None = None
    thinking: bool = False
    stop_sequences: list[str] = field(default_factory=list)
    #: Passed through to the SDK call untouched.
    extra: dict[str, Any] = field(default_factory=dict)


#: A system prompt as the providers accept it: one string, or an ordered sequence
#: of blocks with the *stable* ones first. The split exists so a provider can mark
#: the unchanging prefix cacheable and leave the per-run tail outside it; one with
#: no such notion joins them and loses nothing.
SystemPrompt = str | Sequence[str]


def system_blocks(system: SystemPrompt) -> list[str]:
    """Normalise a system prompt to a list of non-empty blocks."""
    if isinstance(system, str):
        return [system] if system else []
    return [block for block in system if block]


def system_text(system: SystemPrompt) -> str:
    """Flatten a system prompt for a provider that takes a single string."""
    return "\n\n".join(system_blocks(system))


@dataclass(slots=True, frozen=True)
class ProviderCapabilities:
    """Declared capabilities and input limits of an LLM provider/model."""

    vision: bool = False
    documents: bool = True
    supports_audio: bool = False
    supports_tts: bool = False
    supports_video: bool = False
    tool_use: bool = True
    streaming: bool = True
    max_image_bytes: int = 5 * 1024 * 1024
    supported_image_mimes: frozenset[str] = DEFAULT_SUPPORTED_IMAGE_MIMES
    max_audio_bytes: int = 20 * 1024 * 1024
    supported_audio_mimes: frozenset[str] = DEFAULT_SUPPORTED_AUDIO_MIMES
    max_images_per_request: int = 8
    max_document_chars: int = 24_000


def _image_fallback_part(part: ImagePart) -> TextPart:
    if part.fallback_text:
        return TextPart(f"[Image omitted ({part.mime_type}): {part.fallback_text}]")
    return TextPart(f"[Image omitted ({part.mime_type}, {part.size_bytes} bytes)]")


def _audio_fallback_part(part: AudioPart) -> TextPart:
    if part.fallback_text:
        return TextPart(f"[Audio omitted ({part.mime_type}): {part.fallback_text}]")
    return TextPart(
        f"[Audio omitted ({part.mime_type}, {part.duration_seconds:.1f}s, {part.size_bytes} bytes)]"
    )


def _document_fallback_part(part: DocumentPart, max_chars: int) -> TextPart:
    text = part.text[:max_chars] if max_chars > 0 else ""
    truncated = part.truncated or len(part.text) > len(text)
    doc = DocumentPart(
        file_name=part.file_name,
        mime_type=part.mime_type,
        text=text,
        size_bytes=part.size_bytes,
        truncated=truncated,
        source_ref=part.source_ref,
    )
    return TextPart(doc.as_prompt_text())


def negotiate_messages(
    messages: Sequence[Message],
    capabilities: ProviderCapabilities,
    *,
    allow_text_fallback: bool = False,
) -> list[Message]:
    """Validate *messages* against *capabilities* or apply approved text fallback.

    Never switches providers silently; raises :class:`UnsupportedCapabilityError`
    when a required capability is missing and ``allow_text_fallback`` is false.
    """
    image_count = sum(1 for msg in messages for part in msg.content if isinstance(part, ImagePart))
    if image_count > 0:
        if not capabilities.vision:
            if not allow_text_fallback:
                raise UnsupportedCapabilityError(
                    "Model does not support 'vision' capability for image parts."
                )
        elif image_count > capabilities.max_images_per_request and not allow_text_fallback:
            raise UnsupportedCapabilityError(
                f"Request contains {image_count} images, exceeding limit "
                f"{capabilities.max_images_per_request}."
            )

    out: list[Message] = []
    for msg in messages:
        new_parts: list[ContentPart] = []
        for part in msg.content:
            if isinstance(part, ImagePart):
                mime_ok = part.mime_type.lower() in {
                    m.lower() for m in capabilities.supported_image_mimes
                }
                size_ok = part.size_bytes <= capabilities.max_image_bytes
                count_ok = image_count <= capabilities.max_images_per_request
                if capabilities.vision and mime_ok and size_ok and count_ok:
                    new_parts.append(part)
                elif allow_text_fallback:
                    new_parts.append(_image_fallback_part(part))
                else:
                    raise UnsupportedCapabilityError(
                        f"Model capability check failed for image {part.mime_type!r} "
                        f"({part.size_bytes} bytes)."
                    )
            elif isinstance(part, DocumentPart):
                if capabilities.documents and len(part.text) <= capabilities.max_document_chars:
                    new_parts.append(part)
                elif allow_text_fallback or capabilities.documents:
                    new_parts.append(_document_fallback_part(part, capabilities.max_document_chars))
                else:
                    raise UnsupportedCapabilityError(
                        "Model does not support 'documents' capability."
                    )
            elif isinstance(part, AudioPart):
                audio_mime_ok = part.mime_type.lower() in {
                    m.lower() for m in capabilities.supported_audio_mimes
                }
                audio_size_ok = part.size_bytes <= capabilities.max_audio_bytes
                if capabilities.supports_audio and audio_mime_ok and audio_size_ok:
                    new_parts.append(part)
                elif allow_text_fallback:
                    new_parts.append(_audio_fallback_part(part))
                else:
                    raise UnsupportedCapabilityError(
                        f"Model does not support 'audio' capability for {part.mime_type!r} "
                        f"({part.size_bytes} bytes)."
                    )
            else:
                new_parts.append(part)
        out.append(Message(role=msg.role, content=new_parts))
    return out


@runtime_checkable
class LLMProvider(Protocol):
    """What the agent runtime needs from a model provider."""

    #: Registry key, e.g. ``"anthropic"``.
    name: str
    #: The model id in use.
    model: str
    #: Total context window in tokens, used for budgeting and compaction.
    context_window: int

    async def complete(
        self,
        *,
        system: SystemPrompt,
        messages: Sequence[Message],
        tools: Sequence[ToolSpec] = (),
        params: GenerationParams | None = None,
    ) -> Completion:
        """Produce one assistant turn, possibly containing tool calls."""
        ...

    def stream(
        self,
        *,
        system: SystemPrompt,
        messages: Sequence[Message],
        tools: Sequence[ToolSpec] = (),
        params: GenerationParams | None = None,
    ) -> AsyncIterator[StreamEvent]:
        """Stream the same thing. The final event has ``kind == "done"`` and
        carries the assembled :class:`Completion`."""
        ...

    def estimate_tokens(self, text: str) -> int:
        """Approximate token count. Used for budgeting, never for billing."""
        ...

    async def aclose(self) -> None:
        """Release the underlying HTTP client."""
        ...
