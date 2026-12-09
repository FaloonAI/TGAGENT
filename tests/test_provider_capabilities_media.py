"""Tests for B11: provider capabilities, typed media parts, and inert document extraction."""

from __future__ import annotations

import base64
from pathlib import Path
from typing import Any

import pytest

from tgagent.config.settings import MediaSettings
from tgagent.errors import MediaError, MediaTooLarge, MediaTypeRejected, UnsupportedCapabilityError
from tgagent.llm.base import (
    DocumentPart,
    ImagePart,
    Message,
    ProviderCapabilities,
    Role,
    TextPart,
    ToolCallPart,
    ToolResultPart,
    negotiate_messages,
)
from tgagent.llm.providers.anthropic_provider import AnthropicProvider
from tgagent.llm.providers.fake import FakeProvider
from tgagent.llm.providers.openai_provider import OpenAICompatibleProvider
from tgagent.llm.registry import negotiate_provider_route
from tgagent.telegram.media import MediaManager

# 1x1 valid PNG header + body bytes (sufficient for signature/MIME verification).
_PNG_BYTES = (
    b"\x89PNG\r\n\x1a\n"
    b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
)


class _DummyGateway:
    async def call(self, *_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("No live gateway call expected in media preparation tests")


def test_typed_media_parts_round_trip_and_reject_remote_urls() -> None:
    img = ImagePart(
        data_base64=base64.b64encode(_PNG_BYTES).decode("ascii"),
        mime_type="image/png",
        size_bytes=len(_PNG_BYTES),
        fallback_text="Chart showing weekly uptime",
        source_ref="media/run1/chart.png",
    )
    doc = DocumentPart(
        file_name="notes.txt",
        mime_type="text/plain",
        text="Inert document body.",
        size_bytes=20,
        truncated=False,
        source_ref="media/run1/notes.txt",
    )
    msg = Message(role=Role.USER, content=[TextPart("Inspect these:"), img, doc])

    encoded = msg.to_dict()
    decoded = Message.from_dict(encoded)

    assert isinstance(decoded.content[0], TextPart)
    assert isinstance(decoded.content[1], ImagePart)
    assert isinstance(decoded.content[2], DocumentPart)
    assert decoded.content[1].mime_type == "image/png"
    assert decoded.content[1].fallback_text == "Chart showing weekly uptime"
    assert decoded.content[2].text == "Inert document body."
    assert msg.text == "Inspect these:"

    with pytest.raises(ValueError, match="Remote URL"):
        ImagePart(
            data_base64="https://evil.example/payload.png",
            mime_type="image/png",
            size_bytes=10,
        )

    with pytest.raises(ValueError, match="Remote URL"):
        ImagePart(
            data_base64=base64.b64encode(_PNG_BYTES).decode("ascii"),
            mime_type="image/png",
            size_bytes=len(_PNG_BYTES),
            source_ref="http://169.254.169.254/latest/meta-data",
        )


@pytest.mark.asyncio
async def test_fake_provider_receives_typed_parts_and_text_tool_calls_still_work() -> None:
    provider = FakeProvider(
        capabilities=ProviderCapabilities(
            vision=True,
            documents=True,
            tool_use=True,
            streaming=True,
            max_image_bytes=1024 * 1024,
            supported_image_mimes=frozenset({"image/png", "image/jpeg"}),
        )
    )
    img = ImagePart(
        data_base64=base64.b64encode(_PNG_BYTES).decode("ascii"),
        mime_type="image/png",
        size_bytes=len(_PNG_BYTES),
        fallback_text="diagram",
    )
    doc = DocumentPart(
        file_name="summary.txt",
        mime_type="text/plain",
        text="Quarterly metrics.",
        size_bytes=18,
    )
    tool_msg = Message(
        role=Role.ASSISTANT,
        content=[ToolCallPart(id="c1", name="telegram_list_chats", arguments={"limit": 5})],
    )
    tool_res = Message.tool_results([ToolResultPart(tool_call_id="c1", content='{"chats": []}')])
    user_msg = Message(role=Role.USER, content=[TextPart("See attached"), img, doc])

    provider.push_text("Processed attachment and tool state.")
    completion = await provider.complete(
        system="Be concise.",
        messages=[tool_msg, tool_res, user_msg],
    )

    assert completion.text == "Processed attachment and tool state."
    recorded = provider.requests[0].messages
    assert isinstance(recorded[0].content[0], ToolCallPart)
    assert isinstance(recorded[1].content[0], ToolResultPart)
    assert isinstance(recorded[2].content[1], ImagePart)
    assert isinstance(recorded[2].content[2], DocumentPart)


@pytest.mark.asyncio
async def test_unsupported_capability_error_and_explicit_fallback_without_silent_routing() -> None:
    text_only_provider = FakeProvider(
        model="text-only-model",
        capabilities=ProviderCapabilities(vision=False, documents=True),
    )
    vision_provider = FakeProvider(
        model="vision-model",
        capabilities=ProviderCapabilities(vision=True, documents=True),
    )
    img = ImagePart(
        data_base64=base64.b64encode(_PNG_BYTES).decode("ascii"),
        mime_type="image/png",
        size_bytes=len(_PNG_BYTES),
        fallback_text="Screenshot of error log",
    )
    messages = [Message(role=Role.USER, content=[TextPart("What happened?"), img])]

    with pytest.raises(UnsupportedCapabilityError, match="vision"):
        await text_only_provider.complete(system="sys", messages=messages)

    with pytest.raises(UnsupportedCapabilityError, match="vision"):
        negotiate_messages(messages, text_only_provider.capabilities, allow_text_fallback=False)

    degraded = negotiate_messages(
        messages,
        text_only_provider.capabilities,
        allow_text_fallback=True,
    )
    assert len(degraded) == 1
    assert all(isinstance(part, TextPart) for part in degraded[0].content)
    assert "Screenshot of error log" in degraded[0].text

    # Silent cross-provider transfer must be refused unless explicitly approved.
    with pytest.raises(UnsupportedCapabilityError, match="cross-provider"):
        negotiate_provider_route(
            primary=text_only_provider,
            messages=messages,
            fallback=vision_provider,
            allow_cross_provider_routing=False,
        )

    chosen, routed_messages = negotiate_provider_route(
        primary=text_only_provider,
        messages=messages,
        fallback=vision_provider,
        allow_cross_provider_routing=True,
    )
    assert chosen is vision_provider
    assert isinstance(routed_messages[0].content[1], ImagePart)


def test_media_manager_prepare_image_and_inert_document_limits(tmp_path: Path) -> None:
    settings = MediaSettings(
        download_dir=tmp_path,
        max_file_bytes=1024 * 1024,
        max_image_bytes=2048,
        max_document_extract_bytes=1024,
        max_extracted_chars=100,
        extraction_timeout_seconds=2.0,
    )
    manager = MediaManager(_DummyGateway(), settings, root=tmp_path)  # type: ignore[arg-type]
    run_dir = manager.run_directory("run-b11")

    png_path = run_dir / "photo.png"
    png_path.write_bytes(_PNG_BYTES)
    image_part = manager.prepare_image_part(
        png_path,
        mime_type="image/png",
        fallback_text="Tiny png",
    )
    assert image_part.mime_type == "image/png"
    assert base64.b64decode(image_part.data_base64) == _PNG_BYTES

    # Reject mismatched magic bytes / invalid image payload.
    bad_img = run_dir / "fake.png"
    bad_img.write_bytes(b"NOT_A_PNG_EXECUTABLE_OR_TEXT")
    with pytest.raises(MediaTypeRejected):
        manager.prepare_image_part(bad_img, mime_type="image/png")

    # Reject oversize image.
    big_img = run_dir / "big.png"
    big_img.write_bytes(_PNG_BYTES + (b"\x00" * 3000))
    with pytest.raises(MediaTooLarge):
        manager.prepare_image_part(big_img, mime_type="image/png")

    # Reject path outside quarantine root.
    outside = tmp_path.parent / "outside.png"
    outside.write_bytes(_PNG_BYTES)
    try:
        with pytest.raises(MediaError):
            manager.prepare_image_part(outside, mime_type="image/png")
    finally:
        outside.unlink(missing_ok=True)

    # Inert text extraction with bounded char limit and macro/binary rejection.
    doc_path = run_dir / "report.txt"
    doc_path.write_text("Line 1: hello world.\n" + ("x" * 150), encoding="utf-8")
    doc_part = manager.extract_document_text(doc_path, mime_type="text/plain")
    assert doc_part.truncated is True
    assert len(doc_part.text) == 100
    assert doc_part.text.startswith("Line 1: hello world.")

    macro_doc = run_dir / "bad.docm"
    macro_doc.write_bytes(b"PK\x03\x04macro")
    with pytest.raises(MediaTypeRejected):
        manager.extract_document_text(
            macro_doc, mime_type="application/vnd.ms-word.document.macroEnabled.12"
        )


def test_provider_wire_encoding_for_image_and_document_parts() -> None:
    img = ImagePart(
        data_base64=base64.b64encode(_PNG_BYTES).decode("ascii"),
        mime_type="image/png",
        size_bytes=len(_PNG_BYTES),
    )
    doc = DocumentPart(
        file_name="spec.txt",
        mime_type="text/plain",
        text="Inert spec text.",
        size_bytes=16,
    )
    msg = Message(role=Role.USER, content=[TextPart("Analyze:"), img, doc])

    anthropic_msg = AnthropicProvider._encode_message(msg)
    assert anthropic_msg["role"] == "user"
    assert anthropic_msg["content"][0] == {"type": "text", "text": "Analyze:"}
    assert anthropic_msg["content"][1]["type"] == "image"
    assert anthropic_msg["content"][1]["source"]["media_type"] == "image/png"
    assert "[Document: spec.txt" in anthropic_msg["content"][2]["text"]

    openai_msgs = OpenAICompatibleProvider._encode_message(msg)
    assert len(openai_msgs) == 1
    assert openai_msgs[0]["role"] == "user"
    content = openai_msgs[0]["content"]
    assert isinstance(content, list)
    assert content[0] == {"type": "text", "text": "Analyze:"}
    assert content[1]["type"] == "image_url"
    assert content[1]["image_url"]["url"].startswith("data:image/png;base64,")
    assert "[Document: spec.txt" in content[2]["text"]
