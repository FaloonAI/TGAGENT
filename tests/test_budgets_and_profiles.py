"""B14 TDD tests: budgets, quotas, model profiles, conservative usage, and safe timeouts."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from tgagent.agent.budgets import (
    QuotaConfig,
    QuotaLedger,
    reconcile_usage,
)
from tgagent.agent.events import EventKind
from tgagent.agent.runtime import AgentRuntime, RuntimeDependencies
from tgagent.config.settings import (
    AgentSettings,
    LLMSettings,
    ModelProfileConfig,
    Settings,
)
from tgagent.errors import LLMConfigError, RuntimeLimitExceeded, UnsupportedCapabilityError
from tgagent.llm.base import (
    Completion,
    Message,
    ProviderCapabilities,
    StopReason,
    TextPart,
    ToolCallPart,
    Usage,
)
from tgagent.llm.profiles import (
    ModelProfile,
    ModelProfileRegistry,
    SecretReference,
)
from tgagent.llm.providers.fake import FakeProvider, text_completion, tool_call_completion
from tgagent.llm.retry import retry_async
from tgagent.risk import RiskTier
from tgagent.tools.base import ToolContext, ToolRegistry, ToolResult, object_schema


class _EchoTool:
    name = "echo_read"
    description = "Read-only echo tool."
    parameters = object_schema({"text": {"type": "string"}}, required=["text"])
    risk_hint = RiskTier.READ_ONLY

    def __init__(self) -> None:
        self.calls = 0

    async def run(self, arguments: dict[str, Any], context: ToolContext) -> ToolResult:
        self.calls += 1
        return ToolResult.ok(str(arguments.get("text", "")))


class _ExternalWriteTimeoutTool:
    name = "send_external"
    description = "Externally visible write that may time out."
    parameters = object_schema({"text": {"type": "string"}}, required=["text"])
    risk_hint = RiskTier.EXTERNALLY_VISIBLE

    def __init__(self, delay_seconds: float = 0.2) -> None:
        self.delay_seconds = delay_seconds
        self.attempts = 0

    async def run(self, arguments: dict[str, Any], context: ToolContext) -> ToolResult:
        self.attempts += 1
        await asyncio.sleep(self.delay_seconds)
        return ToolResult.ok("sent")


@pytest.mark.asyncio
async def test_per_run_token_quota_terminates_run_and_reports_reason() -> None:
    provider = FakeProvider(
        script=[
            Completion(
                message=Message(
                    role="assistant",  # type: ignore[arg-type]
                    content=[ToolCallPart(id="c1", name="echo_read", arguments={"text": "hi"})],
                ),
                stop_reason=StopReason.TOOL_USE,
                usage=Usage(input_tokens=60, output_tokens=30),
                model="fake-model",
            ),
            text_completion("Should not run after quota exceeded", model="fake-model"),
        ]
    )
    registry = ToolRegistry()
    registry.register(_EchoTool())

    settings = Settings(
        llm=LLMSettings(provider="fake", model="fake-model", stream=False),
        agent=AgentSettings(max_tokens_per_run=95, max_steps=5),
    )
    runtime = AgentRuntime(provider, registry, settings)
    result = await runtime.run("Check quota")

    assert result.stopped_because == "token_quota_exceeded"
    assert result.total_tokens >= 90
    assert (
        "token" in result.owner_summary_ru().lower() or "токен" in result.owner_summary_ru().lower()
    )


@pytest.mark.asyncio
async def test_parallel_reservations_cannot_overspend_aggregate_quota() -> None:
    ledger = QuotaLedger(
        QuotaConfig(max_total_tokens=100, max_concurrent_reservations=10),
    )

    async def _worker(idx: int) -> bool:
        try:
            reservation = await ledger.reserve(scope_key="profile:fast", tokens=40)
        except RuntimeLimitExceeded:
            return False
        await asyncio.sleep(0.01)
        await ledger.commit(reservation, actual_tokens=40)
        return True

    outcomes = await asyncio.gather(*(_worker(i) for i in range(5)))
    assert sum(1 for ok in outcomes if ok) == 2
    snapshot = ledger.snapshot("profile:fast")
    assert snapshot.committed_tokens == 80
    assert snapshot.reserved_tokens == 0
    assert snapshot.committed_tokens <= 100


@pytest.mark.asyncio
async def test_mock_missing_usage_uses_conservative_estimate() -> None:
    provider = FakeProvider(
        script=[
            Completion(
                message=Message.assistant("Conservative fallback answer with some length."),
                stop_reason=StopReason.END_TURN,
                usage=Usage(input_tokens=0, output_tokens=0),
                model="fake-model",
            )
        ]
    )
    settings = Settings(llm=LLMSettings(provider="fake", model="fake-model", stream=False))
    runtime = AgentRuntime(provider, ToolRegistry(), settings)
    result = await runtime.run("Hello world prompt")

    assert result.usage_source == "estimated_conservative"
    assert result.estimated_input_tokens > 0
    assert result.estimated_output_tokens > 0
    assert result.input_tokens >= result.estimated_input_tokens
    assert result.output_tokens >= result.estimated_output_tokens


@pytest.mark.asyncio
async def test_reconcile_usage_helper_prefers_conservative_when_missing() -> None:
    reconciled = reconcile_usage(
        reported=Usage(input_tokens=0, output_tokens=0),
        estimated_input=42,
        estimated_output=18,
    )
    assert reconciled.input_tokens == 42
    assert reconciled.output_tokens == 18
    assert reconciled.source == "estimated_conservative"


@pytest.mark.asyncio
async def test_external_write_not_retried_on_uncertain_timeout() -> None:
    tool = _ExternalWriteTimeoutTool(delay_seconds=0.2)
    registry = ToolRegistry()
    registry.register(tool)

    provider = FakeProvider(
        script=[
            tool_call_completion("send_external", {"text": "hello"}, call_id="ext1"),
            text_completion("Finished with uncertain timeout notice.", model="fake-model"),
        ]
    )
    settings = Settings(
        llm=LLMSettings(provider="fake", model="fake-model", stream=False),
        agent=AgentSettings(tool_timeout=0.03, max_steps=3),
    )
    events = []

    async def _collect(ev: Any) -> None:
        events.append(ev)

    runtime = AgentRuntime(provider, registry, settings)
    result = await runtime.run("Send external message", on_event=_collect)

    assert tool.attempts == 1
    finished = [e for e in events if e.kind is EventKind.TOOL_CALL_FINISHED]
    assert len(finished) == 1
    assert finished[0].data["ok"] is False
    assert finished[0].data["metadata"].get("uncertain_effect") is True
    assert finished[0].data["metadata"].get("retry_blocked") is True
    assert result.stopped_because in (None, "uncertain_external_timeout")

    # retry_async also refuses to retry when uncertain_external_write=True
    attempts = 0

    async def _timeout_op() -> str:
        nonlocal attempts
        attempts += 1
        raise TimeoutError("gateway timed out")

    with pytest.raises(TimeoutError):
        await retry_async(
            _timeout_op,
            max_retries=3,
            uncertain_external_write=True,
        )
    assert attempts == 1


@pytest.mark.asyncio
async def test_model_profiles_isolate_secrets_and_prevent_implicit_failover(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TGAGENT_PROFILE_A_SECRET", "sk-secret-alpha-999")
    monkeypatch.setenv("TGAGENT_PROFILE_B_SECRET", "sk-secret-beta-888")

    profiles = [
        ModelProfileConfig(
            id="alpha",
            provider="fake",
            model="fake-alpha",
            secret_ref="env:TGAGENT_PROFILE_A_SECRET",
            capabilities=ProviderCapabilities(vision=False, documents=True),
            timeout=30.0,
            max_output_tokens=2048,
        ),
        ModelProfileConfig(
            id="beta",
            provider="fake",
            model="fake-beta",
            secret_ref="env:TGAGENT_PROFILE_B_SECRET",
            capabilities=ProviderCapabilities(vision=True, documents=True),
            timeout=45.0,
            max_output_tokens=4096,
        ),
        ModelProfileConfig(
            id="disabled_prof",
            provider="fake",
            model="fake-off",
            secret_ref="env:TGAGENT_PROFILE_B_SECRET",
            enabled=False,
        ),
    ]
    registry = ModelProfileRegistry.from_configs(profiles, default_profile="alpha")

    public = registry.get("alpha").to_public_dict()
    assert "sk-secret-alpha-999" not in str(public)
    assert public["secret_ref"] == "env:TGAGENT_PROFILE_A_SECRET"

    resolved_secret = registry.resolve_secret("alpha")
    assert resolved_secret is not None
    assert resolved_secret.get_secret_value() == "sk-secret-alpha-999"
    assert "sk-secret-alpha-999" not in repr(SecretReference.parse("env:TGAGENT_PROFILE_A_SECRET"))

    # Unknown or disabled profile fails clearly
    with pytest.raises(LLMConfigError):
        registry.get("missing")
    with pytest.raises(LLMConfigError):
        registry.require_enabled("disabled_prof")

    # Unsupported model / capability on assigned profile fails clearly without implicit failover
    alpha_profile: ModelProfile = registry.get("alpha")
    fake_alpha = FakeProvider(
        script=[text_completion("unreachable")],
        model=alpha_profile.model,
        capabilities=alpha_profile.capabilities,
    )
    settings = Settings(
        llm=LLMSettings(provider="fake", model="fake-alpha", stream=False),
        profiles={p.id: p for p in profiles},
        default_profile="alpha",
    )
    runtime = AgentRuntime(
        fake_alpha,
        ToolRegistry(),
        settings,
        dependencies=RuntimeDependencies(profile_id="alpha"),
    )
    # Trying to route an image through non-vision profile raises UnsupportedCapabilityError
    from tgagent.llm.registry import negotiate_provider_route

    msg_with_img = Message(
        role="user",  # type: ignore[arg-type]
        content=[
            TextPart(text="see"),
            # tiny valid inline base64 image
            __import__("tgagent.llm.base", fromlist=["ImagePart"]).ImagePart(
                data_base64="AAAA",
                mime_type="image/png",
                size_bytes=4,
            ),
        ],
    )
    fake_beta = FakeProvider(model="fake-beta", capabilities=ProviderCapabilities(vision=True))
    with pytest.raises(UnsupportedCapabilityError):
        negotiate_provider_route(
            primary=fake_alpha,
            messages=[msg_with_img],
            fallback=fake_beta,
            allow_cross_provider_routing=False,
        )
    assert runtime._profile_id == "alpha"
