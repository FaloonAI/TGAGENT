"""Opt-in, bounded, consent-gated voice (STT/TTS), OCR, and video pipeline.

Design guarantees:
- All capabilities (STT, TTS, OCR, video extraction) are opt-in via
  :class:`tgagent.config.settings.MediaSettings`.
- External inference requires an active scoped :class:`ConsentRecord` when
  ``require_external_media_consent`` is enabled. Local adapters may run
  offline when enabled without external consent.
- STT transcripts and OCR text are always treated as untrusted data: scanned
  for prompt-injection indicators and wrapped in per-process untrusted fences.
- TTS results are always marked as AI-generated; voice cloning is disabled by
  default and requires explicit ``voice_cloning`` consent.
- Payloads are validated by MIME type, magic bytes, codec allow-list, size,
  duration, and frame count, bounded by concurrency and timeout, and staged
  temporary files are cleaned up in ``finally`` on completion, timeout, or
  cancellation.
"""

from __future__ import annotations

import asyncio
import tempfile
import uuid
from collections.abc import Coroutine
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol, TypeVar, runtime_checkable

_T = TypeVar("_T")

from tgagent.config.settings import MediaSettings
from tgagent.errors import (
    MediaError,
    MediaTooLarge,
    MediaTypeRejected,
    PermissionDenied,
    UnsupportedCapabilityError,
)
from tgagent.security.consent import ConsentStore, Scope
from tgagent.security.injection import ScanResult, scan
from tgagent.security.trust import UntrustedContent, wrap_untrusted

DEFAULT_AI_DISCLOSURE = "AI-generated audio (synthetic speech; not a real human recording)"

SUPPORTED_AUDIO_CODECS: frozenset[str] = frozenset({"pcm", "opus", "mp3", "aac", "flac"})
SUPPORTED_VIDEO_CODECS: frozenset[str] = frozenset({"h264", "vp8", "vp9", "av1"})

_AUDIO_MIME_SIGNATURES: dict[str, tuple[bytes, ...]] = {
    "audio/wav": (b"RIFF",),
    "audio/x-wav": (b"RIFF",),
    "audio/ogg": (b"OggS",),
    "audio/mpeg": (b"ID3", b"\xff\xfb", b"\xff\xf3", b"\xff\xf2"),
    "audio/mp4": (b"ftyp",),
}

_VIDEO_MIME_SIGNATURES: dict[str, tuple[bytes, ...]] = {
    "video/mp4": (b"ftyp",),
    "video/webm": (b"\x1a\x45\xdf\xa3",),
}

_OCR_MIME_SIGNATURES: dict[str, tuple[bytes, ...]] = {
    "image/png": (b"\x89PNG\r\n\x1a\n",),
    "image/jpeg": (b"\xff\xd8\xff",),
    "image/webp": (b"RIFF",),
}


class MediaProcessingTimeout(MediaError):
    """Media processing exceeded the configured wall-clock timeout."""

    user_message = "Media processing timed out."


@dataclass(slots=True, frozen=True)
class TranscriptResult:
    """Result of STT transcription wrapped as untrusted content."""

    raw_text: str
    fenced_text: str
    scan: ScanResult
    mime_type: str
    duration_seconds: float
    is_external: bool


@dataclass(slots=True, frozen=True)
class OCRResult:
    """Result of OCR text extraction wrapped as untrusted content."""

    raw_text: str
    fenced_text: str
    scan: ScanResult
    mime_type: str
    is_external: bool


@dataclass(slots=True, frozen=True)
class TTSResult:
    """Result of TTS synthesis, always explicitly marked as AI-generated."""

    audio_bytes: bytes
    mime_type: str
    duration_seconds: float
    is_ai_generated: bool = True
    ai_disclosure: str = DEFAULT_AI_DISCLOSURE
    voice_id: str = "default-ai"
    is_external: bool = False


@dataclass(slots=True, frozen=True)
class VideoExtractionResult:
    """Result of bounded video inspection (frame summaries / optional audio track)."""

    frame_summaries: tuple[str, ...]
    fenced_summary: str
    scan: ScanResult
    mime_type: str
    duration_seconds: float
    frame_count: int
    is_external: bool


@runtime_checkable
class STTProvider(Protocol):
    """Speech-to-text backend contract."""

    is_external: bool

    async def transcribe(
        self,
        staged_path: Path,
        *,
        mime_type: str,
        duration_seconds: float,
        codec: str | None = None,
    ) -> str: ...


@runtime_checkable
class TTSProvider(Protocol):
    """Text-to-speech backend contract."""

    is_external: bool

    async def synthesize(
        self,
        text: str,
        *,
        voice_id: str = "default-ai",
        voice_clone_ref: str | None = None,
    ) -> tuple[bytes, str, float]: ...


@runtime_checkable
class OCRProvider(Protocol):
    """Image/document OCR backend contract."""

    is_external: bool

    async def extract_text(self, staged_path: Path, *, mime_type: str) -> str: ...


@runtime_checkable
class VideoProcessor(Protocol):
    """Bounded video frame/metadata extraction backend contract."""

    is_external: bool

    async def extract_frames(
        self,
        staged_path: Path,
        *,
        mime_type: str,
        duration_seconds: float,
        max_frames: int,
        codec: str | None = None,
    ) -> list[str]: ...


@dataclass(slots=True)
class FakeSTTProvider:
    """Deterministic offline STT adapter for synthetic tests."""

    transcript: str = "synthetic transcript"
    is_external: bool = False
    call_count: int = field(default=0, init=False)

    async def transcribe(
        self,
        staged_path: Path,
        *,
        mime_type: str,
        duration_seconds: float,
        codec: str | None = None,
    ) -> str:
        self.call_count += 1
        return self.transcript


@dataclass(slots=True)
class FakeTTSProvider:
    """Deterministic offline TTS adapter returning a synthetic WAV header."""

    is_external: bool = False
    call_count: int = field(default=0, init=False)

    async def synthesize(
        self,
        text: str,
        *,
        voice_id: str = "default-ai",
        voice_clone_ref: str | None = None,
    ) -> tuple[bytes, str, float]:
        self.call_count += 1
        wav = b"RIFF\x24\x00\x00\x00WAVEfmt " + text.encode("utf-8")[:16]
        duration = max(0.5, min(30.0, len(text) / 15.0))
        return wav, "audio/wav", duration


@dataclass(slots=True)
class FakeOCRProvider:
    """Deterministic offline OCR adapter for synthetic tests."""

    text: str = "synthetic ocr text"
    is_external: bool = False
    call_count: int = field(default=0, init=False)

    async def extract_text(self, staged_path: Path, *, mime_type: str) -> str:
        self.call_count += 1
        return self.text


@dataclass(slots=True)
class FakeVideoProcessor:
    """Deterministic offline bounded video processor for synthetic tests."""

    frames: tuple[str, ...] = ("frame-0", "frame-1")
    is_external: bool = False
    call_count: int = field(default=0, init=False)

    async def extract_frames(
        self,
        staged_path: Path,
        *,
        mime_type: str,
        duration_seconds: float,
        max_frames: int,
        codec: str | None = None,
    ) -> list[str]:
        self.call_count += 1
        return list(self.frames[:max_frames])


def _validate_magic(data: bytes, *, mime_type: str, signatures: tuple[bytes, ...]) -> None:
    if mime_type in {"audio/mp4", "video/mp4"}:
        if len(data) < 8 or data[4:8] != b"ftyp":
            raise MediaTypeRejected(f"Payload content does not match declared MIME {mime_type!r}.")
        return
    if not any(data.startswith(sig) for sig in signatures):
        raise MediaTypeRejected(f"Payload content does not match declared MIME {mime_type!r}.")
    if mime_type in {"audio/wav", "audio/x-wav"} and (len(data) < 12 or data[8:12] != b"WAVE"):
        raise MediaTypeRejected(f"Payload is not a valid WAVE container for {mime_type!r}.")
    if mime_type == "image/webp" and (len(data) < 12 or data[8:12] != b"WEBP"):
        raise MediaTypeRejected(f"Payload is not a valid WebP container for {mime_type!r}.")


def _fence_untrusted(text: str, *, source: str) -> tuple[str, ScanResult]:
    result = scan(text)
    fenced = wrap_untrusted(
        UntrustedContent(
            text=text,
            source=source,
            suspicion=result.score,
            notes=result.matches,
        )
    )
    return fenced, result


class MediaPipeline:
    """Consent-aware, bounded media pipeline for STT, TTS, OCR, and video."""

    def __init__(
        self,
        *,
        settings: MediaSettings | None = None,
        consent_store: ConsentStore | None = None,
        stt_provider: STTProvider | None = None,
        tts_provider: TTSProvider | None = None,
        ocr_provider: OCRProvider | None = None,
        video_processor: VideoProcessor | None = None,
    ) -> None:
        self._settings = settings or MediaSettings()
        self._consent_store = consent_store
        self._stt = stt_provider
        self._tts = tts_provider
        self._ocr = ocr_provider
        self._video = video_processor
        self._semaphore = asyncio.Semaphore(self._settings.media_max_concurrency)

    def _require_consent(
        self, scope: Scope, *, purpose: str, reason: str, method: str
    ) -> None:
        if self._consent_store is None:
            raise PermissionDenied(
                f"{reason}: consent store is not configured.",
                method=method,
                risk="externally_visible",
            )
        target_scope = Scope(
            profile_id=scope.profile_id,
            account_id=scope.account_id,
            chat_id=scope.chat_id,
            actor_id=scope.actor_id,
            purpose=purpose,
        )
        record = self._consent_store.find_active(target_scope)
        if record is None:
            raise PermissionDenied(
                f"{reason}: missing or inactive consent for {purpose!r}.",
                method=method,
                risk="externally_visible",
            )

    def _stage_file(self, data: bytes, *, suffix: str) -> tuple[Path, Path | None]:
        if self._settings.download_dir is not None:
            stage_dir = self._settings.download_dir / ".pipeline_tmp"
            stage_dir.mkdir(parents=True, exist_ok=True)
            path = stage_dir / f"{uuid.uuid4().hex}{suffix}"
            path.write_bytes(data)
            return path, None
        temp_dir = Path(tempfile.mkdtemp(prefix="tgagent-media-"))
        path = temp_dir / f"payload{suffix}"
        path.write_bytes(data)
        return path, temp_dir

    @staticmethod
    def _cleanup_staged(path: Path, temp_dir: Path | None) -> None:
        try:
            if path.exists():
                path.unlink()
        except OSError:
            pass
        if temp_dir is not None:
            try:
                temp_dir.rmdir()
            except OSError:
                pass
        elif path.parent.name == ".pipeline_tmp":
            try:
                if not any(path.parent.iterdir()):
                    path.parent.rmdir()
            except OSError:
                pass

    async def _run_bounded(self, coro: Coroutine[Any, Any, _T]) -> _T:
        async with self._semaphore:
            try:
                return await asyncio.wait_for(
                    coro,
                    timeout=self._settings.media_processing_timeout_seconds,
                )
            except TimeoutError as exc:
                raise MediaProcessingTimeout(
                    f"Media processing timed out after "
                    f"{self._settings.media_processing_timeout_seconds}s."
                ) from exc

    async def transcribe_audio(
        self,
        data: bytes,
        *,
        mime_type: str,
        duration_seconds: float,
        scope: Scope,
        codec: str | None = None,
    ) -> TranscriptResult:
        """Transcribe audio when opt-in, bounds, MIME/codec, and consent checks pass."""
        if not self._settings.stt_enabled:
            raise UnsupportedCapabilityError("STT is disabled; enable media.stt_enabled.")
        if self._stt is None:
            raise UnsupportedCapabilityError("No STT provider is configured.")

        norm_mime = mime_type.strip().lower()
        signatures = _AUDIO_MIME_SIGNATURES.get(norm_mime)
        if signatures is None:
            raise MediaTypeRejected(f"Unsupported audio MIME type: {mime_type!r}.")
        if codec is not None and codec.strip().lower() not in SUPPORTED_AUDIO_CODECS:
            raise UnsupportedCapabilityError(
                f"Unsupported audio codec {codec!r}; supported: {sorted(SUPPORTED_AUDIO_CODECS)}."
            )
        if len(data) > self._settings.max_audio_bytes:
            raise MediaTooLarge(
                f"Audio payload is {len(data):,} bytes, over {self._settings.max_audio_bytes:,}."
            )
        if duration_seconds < 0 or duration_seconds > self._settings.max_audio_duration_seconds:
            raise MediaError(
                f"Audio duration {duration_seconds:.1f}s exceeds limit "
                f"{self._settings.max_audio_duration_seconds:.1f}s."
            )
        _validate_magic(data, mime_type=norm_mime, signatures=signatures)

        if self._stt.is_external and self._settings.require_external_media_consent:
            self._require_consent(
                scope,
                purpose="media_stt",
                reason="External STT requires active consent",
                method="media.stt",
            )

        staged_path, temp_dir = self._stage_file(data, suffix=".audio")
        try:
            raw_text = await self._run_bounded(
                self._stt.transcribe(
                    staged_path,
                    mime_type=norm_mime,
                    duration_seconds=duration_seconds,
                    codec=codec,
                )
            )
        finally:
            self._cleanup_staged(staged_path, temp_dir)

        text = str(raw_text)
        fenced, scan_res = _fence_untrusted(
            text, source=f"media:stt:{scope.chat_id or 'unknown'}"
        )
        return TranscriptResult(
            raw_text=text,
            fenced_text=fenced,
            scan=scan_res,
            mime_type=norm_mime,
            duration_seconds=duration_seconds,
            is_external=self._stt.is_external,
        )

    async def synthesize_speech(
        self,
        text: str,
        *,
        scope: Scope,
        voice_id: str = "default-ai",
        voice_clone_ref: str | None = None,
    ) -> TTSResult:
        """Synthesize AI-marked speech; voice cloning is blocked without explicit consent."""
        if not self._settings.tts_enabled:
            raise UnsupportedCapabilityError("TTS is disabled; enable media.tts_enabled.")
        if self._tts is None:
            raise UnsupportedCapabilityError("No TTS provider is configured.")
        if not text.strip():
            raise MediaError("TTS input text cannot be empty.")
        if len(text) > self._settings.max_tts_chars:
            raise MediaTooLarge(
                f"TTS text length {len(text)} exceeds limit {self._settings.max_tts_chars}."
            )

        if voice_clone_ref:
            if not self._settings.allow_voice_cloning:
                raise PermissionDenied(
                    "Voice cloning is disabled by policy.",
                    method="media.tts.voice_cloning",
                    risk="externally_visible",
                )
            self._require_consent(
                scope,
                purpose="voice_cloning",
                reason="Voice cloning requires explicit consent",
                method="media.tts.voice_cloning",
            )

        if self._tts.is_external and self._settings.require_external_media_consent:
            self._require_consent(
                scope,
                purpose="media_tts",
                reason="External TTS requires active consent",
                method="media.tts",
            )

        audio_bytes, mime_type, duration = await self._run_bounded(
            self._tts.synthesize(
                text,
                voice_id=voice_id,
                voice_clone_ref=voice_clone_ref,
            )
        )
        return TTSResult(
            audio_bytes=audio_bytes,
            mime_type=mime_type,
            duration_seconds=duration,
            is_ai_generated=True,
            ai_disclosure=DEFAULT_AI_DISCLOSURE,
            voice_id=voice_id,
            is_external=self._tts.is_external,
        )

    async def extract_ocr_text(
        self,
        data: bytes,
        *,
        mime_type: str,
        scope: Scope,
    ) -> OCRResult:
        """Extract text from an image via OCR as fenced untrusted content."""
        if not self._settings.ocr_enabled:
            raise UnsupportedCapabilityError("OCR is disabled; enable media.ocr_enabled.")
        if self._ocr is None:
            raise UnsupportedCapabilityError("No OCR provider is configured.")

        norm_mime = mime_type.strip().lower()
        signatures = _OCR_MIME_SIGNATURES.get(norm_mime)
        if signatures is None:
            raise MediaTypeRejected(f"Unsupported OCR image MIME type: {mime_type!r}.")
        if len(data) > self._settings.max_image_bytes:
            raise MediaTooLarge(
                f"OCR image is {len(data):,} bytes, over {self._settings.max_image_bytes:,}."
            )
        _validate_magic(data, mime_type=norm_mime, signatures=signatures)

        if self._ocr.is_external and self._settings.require_external_media_consent:
            self._require_consent(
                scope,
                purpose="media_ocr",
                reason="External OCR requires active consent",
                method="media.ocr",
            )

        staged_path, temp_dir = self._stage_file(data, suffix=".img")
        try:
            raw_text = await self._run_bounded(
                self._ocr.extract_text(staged_path, mime_type=norm_mime)
            )
        finally:
            self._cleanup_staged(staged_path, temp_dir)

        text = str(raw_text)[: self._settings.max_extracted_chars]
        fenced, scan_res = _fence_untrusted(
            text, source=f"media:ocr:{scope.chat_id or 'unknown'}"
        )
        return OCRResult(
            raw_text=text,
            fenced_text=fenced,
            scan=scan_res,
            mime_type=norm_mime,
            is_external=self._ocr.is_external,
        )

    async def extract_bounded_video(
        self,
        data: bytes,
        *,
        mime_type: str,
        duration_seconds: float,
        scope: Scope,
        requested_frames: int | None = None,
        codec: str | None = None,
    ) -> VideoExtractionResult:
        """Inspect bounded video frames when opt-in, limits, and consent checks pass."""
        if not self._settings.video_processing_enabled:
            raise UnsupportedCapabilityError(
                "Bounded video processing is disabled; enable media.video_processing_enabled."
            )
        if self._video is None:
            raise UnsupportedCapabilityError("No video processor is configured.")

        norm_mime = mime_type.strip().lower()
        signatures = _VIDEO_MIME_SIGNATURES.get(norm_mime)
        if signatures is None:
            raise MediaTypeRejected(f"Unsupported video MIME type: {mime_type!r}.")
        if codec is not None and codec.strip().lower() not in SUPPORTED_VIDEO_CODECS:
            raise UnsupportedCapabilityError(
                f"Unsupported video codec {codec!r}; supported: {sorted(SUPPORTED_VIDEO_CODECS)}."
            )
        if len(data) > self._settings.max_video_bytes:
            raise MediaTooLarge(
                f"Video payload is {len(data):,} bytes, over {self._settings.max_video_bytes:,}."
            )
        if duration_seconds < 0 or duration_seconds > self._settings.max_video_duration_seconds:
            raise MediaError(
                f"Video duration {duration_seconds:.1f}s exceeds limit "
                f"{self._settings.max_video_duration_seconds:.1f}s."
            )
        frames_limit = (
            self._settings.max_video_frames if requested_frames is None else requested_frames
        )
        if frames_limit < 1 or frames_limit > self._settings.max_video_frames:
            raise MediaError(
                f"Requested video frames ({frames_limit}) exceeds limit "
                f"{self._settings.max_video_frames}."
            )
        _validate_magic(data, mime_type=norm_mime, signatures=signatures)

        if self._video.is_external and self._settings.require_external_media_consent:
            self._require_consent(
                scope,
                purpose="media_video",
                reason="External video processing requires consent",
                method="media.video",
            )

        staged_path, temp_dir = self._stage_file(data, suffix=".video")
        try:
            frames = await self._run_bounded(
                self._video.extract_frames(
                    staged_path,
                    mime_type=norm_mime,
                    duration_seconds=duration_seconds,
                    max_frames=frames_limit,
                    codec=codec,
                )
            )
        finally:
            self._cleanup_staged(staged_path, temp_dir)

        frame_list = tuple(str(f) for f in frames[: self._settings.max_video_frames])
        joined = "\n".join(frame_list)
        fenced, scan_res = _fence_untrusted(
            joined, source=f"media:video:{scope.chat_id or 'unknown'}"
        )
        return VideoExtractionResult(
            frame_summaries=frame_list,
            fenced_summary=fenced,
            scan=scan_res,
            mime_type=norm_mime,
            duration_seconds=duration_seconds,
            frame_count=len(frame_list),
            is_external=self._video.is_external,
        )
