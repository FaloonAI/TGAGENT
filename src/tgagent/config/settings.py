"""Typed, validated, environment-driven configuration.

Every tunable in the project lives here. Nothing else reads ``os.environ`` and
nothing else hard-codes a limit — that is the point.

Environment variables use the ``TGAGENT_`` prefix and ``__`` to descend into
nested sections::

    TGAGENT_TELEGRAM__API_ID=123456
    TGAGENT_LLM__MODEL=claude-opus-5
    TGAGENT_SANDBOX__BACKEND=docker

A ``.env`` file in the working directory is loaded automatically. Secrets are
held as :class:`~pydantic.SecretStr`, which keeps them out of ``repr()``,
tracebacks, and accidental log lines.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from tgagent.errors import ConfigError
from tgagent.risk import PolicyDecision, RiskTier

AdminLocale = Literal["ru", "en"]
VALID_ADMIN_LOCALES: frozenset[str] = frozenset({"ru", "en"})
DEFAULT_ADMIN_LOCALE: AdminLocale = "ru"


_SAFE_PG_SCHEMA_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_SAFE_ACCOUNT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")


def normalize_admin_locale(value: str | None) -> AdminLocale:
    """Validate and normalize an explicit admin locale value."""
    if value is None:
        return DEFAULT_ADMIN_LOCALE
    cleaned = value.strip().casefold()
    if cleaned == "ru":
        return "ru"
    if cleaned == "en":
        return "en"
    raise ValueError(f"Unsupported admin locale: {value!r}")


def default_data_dir() -> Path:
    """Per-user data directory, honouring XDG on POSIX and APPDATA on Windows."""
    if override := os.environ.get("TGAGENT_DATA_DIR"):
        return Path(override).expanduser()
    if os.name == "nt":
        base = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
    else:
        base = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
    return base / "tgagent"


class TelegramSettings(BaseModel):
    """MTProto client credentials and connection behaviour.

    ``api_id`` and ``api_hash`` come from https://my.telegram.org/apps and
    identify *the application*, not the account. They are still secrets.
    """

    api_id: int = Field(default=0, description="API ID from my.telegram.org/apps")
    api_hash: SecretStr = Field(default=SecretStr(""), description="API hash")
    phone: str | None = Field(default=None, description="E.164 phone number, e.g. +15551234567")

    session_name: str = Field(default="tgagent", description="Session file stem")
    session_dir: Path | None = Field(
        default=None, description="Directory holding session files; defaults to <data_dir>/sessions"
    )

    # Presented to Telegram in the "active sessions" list. Being honest here is
    # deliberate: the account owner should be able to recognise this client.
    device_model: str = Field(default="tgagent")
    system_version: str = Field(default="1.0")
    app_version: str = Field(default="tgagent")
    lang_code: str = Field(default="en")

    connection_retries: int = Field(default=5, ge=0, le=100)
    request_retries: int = Field(default=3, ge=0, le=20)
    retry_delay: float = Field(default=1.0, ge=0.0, le=60.0)
    timeout: float = Field(default=30.0, gt=0, le=600)

    #: FLOOD_WAIT values below this are slept through transparently by Telethon.
    #: Above it, the error surfaces so the agent can decide what to do.
    flood_sleep_threshold: int = Field(default=60, ge=0, le=3600)

    #: e.g. "socks5://user:pass@host:1080". Parsed by :func:`parse_proxy`.
    proxy: SecretStr | None = Field(default=None)

    #: Wait at most this long for an interactive code/password during login.
    login_timeout: float = Field(default=300.0, gt=0)

    #: How often to look at whether updates are still arriving. Cheap: it only
    #: reads a timestamp unless the connection has gone quiet.
    health_check_interval: float = Field(default=60.0, ge=5.0, le=3600.0)
    #: Quiet for this long and the connection is actively probed. A socket can
    #: die without either side noticing — a NAT or conntrack table drops the flow
    #: with no RST — and the result is a client that reports itself connected,
    #: never fires `disconnected`, and silently receives nothing again. Fifteen
    #: to thirty minutes is the classic interval for that on a VPS, which is
    #: exactly when a listener appears to be running and answers nothing.
    idle_probe_after: float = Field(default=300.0, ge=30.0, le=86_400.0)
    #: Consecutive failed recoveries before giving up and letting the supervisor
    #: restart the process. Exiting beats pretending to run.
    max_recovery_attempts: int = Field(default=5, ge=1, le=100)

    @field_validator("phone")
    @classmethod
    def _check_phone(cls, v: str | None) -> str | None:
        if v is None:
            return None
        v = v.strip().replace(" ", "").replace("-", "")
        if not v.startswith("+") or not v[1:].isdigit() or not 7 <= len(v) <= 16:
            raise ValueError("phone must be E.164, e.g. +15551234567")
        return v

    def is_configured(self) -> bool:
        return self.api_id > 0 and bool(self.api_hash.get_secret_value())


class LLMSettings(BaseModel):
    """Model provider selection and generation parameters.

    ``provider`` names an entry in :mod:`tgagent.llm.registry`; nothing about the
    rest of the system knows which vendor is in use.
    """

    provider: str = Field(default="anthropic", description="Registered provider name")
    model: str = Field(default="claude-opus-5")
    api_key: SecretStr | None = Field(default=None)
    base_url: str | None = Field(
        default=None, description="Override the provider endpoint (OpenAI-compatible gateways)"
    )

    max_output_tokens: int = Field(default=32768, ge=64, le=200_000)

    #: ``None`` means "do not send the parameter". Several current models reject
    #: sampling parameters outright, so an explicit opt-in is the only safe default.
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    top_p: float | None = Field(default=None, gt=0.0, le=1.0)

    #: Reasoning-effort hint. Providers that don't support it ignore it.
    effort: Literal["low", "medium", "high", "xhigh", "max"] | None = Field(default=None)
    thinking: bool = Field(
        default=True, description="Enable extended/adaptive thinking if supported"
    )

    #: Used for budgeting and compaction decisions, not sent to the provider.
    context_window: int = Field(default=200_000, ge=4_000)

    timeout: float = Field(default=180.0, gt=0, le=3600)
    max_retries: int = Field(default=4, ge=0, le=10)
    retry_base_delay: float = Field(default=1.0, gt=0, le=30)
    retry_max_delay: float = Field(default=30.0, gt=0, le=300)

    stream: bool = Field(
        default=True, description="Stream responses where the provider supports it"
    )

    #: Ask the provider to cache the unchanging prefix of each request — the tool
    #: schemas and the system prompt, together some 9k tokens that are otherwise
    #: re-read on every step of every run. Anthropic needs to be asked explicitly
    #: (this is that ask); OpenAI-compatible endpoints do it themselves and ignore
    #: the setting. Off is for a gateway that rejects the field.
    prompt_caching: bool = Field(default=True)

    #: Extra provider-specific keyword arguments, passed through untouched.
    extra: dict[str, Any] = Field(default_factory=dict)


class AgentSettings(BaseModel):
    """Execution budgets for a single agent run.

    These are the guardrails that stop a confused model from looping forever or
    spending an unbounded amount of money.
    """

    max_steps: int = Field(default=25, ge=1, le=500, description="LLM round trips per run")
    max_tool_calls: int = Field(default=200, ge=1, le=2000)
    max_consecutive_tool_errors: int = Field(default=4, ge=1, le=50)
    max_tokens_per_run: int | None = Field(
        default=None, ge=1, le=10_000_000, description="Maximum input+output tokens per run"
    )

    step_timeout: float = Field(default=300.0, gt=0, description="Seconds for one LLM+tools step")
    run_timeout: float = Field(default=1800.0, gt=0, description="Seconds for a whole run")
    tool_timeout: float = Field(default=120.0, gt=0, description="Default per-tool-call timeout")

    #: Fraction of the context window at which older turns get compacted.
    compaction_threshold: float = Field(default=0.7, gt=0.1, le=0.95)
    #: Never compact away the most recent N messages — they carry the live task.
    compaction_keep_recent: int = Field(default=6, ge=2, le=100)

    #: How many prior turns of an agent conversation to reload from storage.
    history_limit: int = Field(default=40, ge=0, le=1000)

    #: Cap on a single tool result before it is truncated, in characters.
    max_tool_result_chars: int = Field(default=24_000, ge=500, le=500_000)

    parallel_tool_calls: bool = Field(default=True)
    max_parallel_tools: int = Field(default=6, ge=1, le=32)


class PermissionSettings(BaseModel):
    """Permission policy: defaults, overrides, and where the YAML lives."""

    policy_file: Path | None = Field(default=None, description="YAML policy; overrides defaults")

    #: Baseline decision per risk tier. Deliberately conservative.
    defaults: dict[RiskTier, PolicyDecision] = Field(
        default_factory=lambda: {
            RiskTier.READ_ONLY: PolicyDecision.ALLOW,
            RiskTier.REVERSIBLE: PolicyDecision.ALLOW,
            RiskTier.EXTERNALLY_VISIBLE: PolicyDecision.CONFIRM,
            RiskTier.DESTRUCTIVE: PolicyDecision.CONFIRM,
            RiskTier.ACCOUNT_SECURITY: PolicyDecision.DENY,
        }
    )

    #: Per-method overrides, e.g. ``{"messages.SendMessage": "deny"}``.
    method_overrides: dict[str, PolicyDecision] = Field(default_factory=dict)

    #: If non-empty, only these chat identifiers may be *written to*.
    chat_allowlist: list[str] = Field(default_factory=list)
    #: Chats that may never be written to. Takes precedence over the allowlist.
    chat_denylist: list[str] = Field(default_factory=list)

    #: With no interactive user attached (scheduled runs), CONFIRM becomes this.
    non_interactive_decision: PolicyDecision = Field(default=PolicyDecision.DENY)

    #: Seconds to wait at a confirmation prompt before treating it as declined.
    confirmation_timeout: float = Field(default=300.0, gt=0)

    #: Global kill switch: force every write operation to DENY.
    read_only_mode: bool = Field(default=False)

    #: Cap on outbound messages per run, as a blast-radius limit independent of
    #: per-call confirmation.
    max_outbound_per_run: int = Field(default=20, ge=0, le=1000)

    #: Minimum spacing between externally-visible operations. Protects the
    #: account from tripping Telegram's spam heuristics if the agent loops.
    min_seconds_between_writes: float = Field(default=1.0, ge=0.0, le=60.0)

    #: Require an active ConsentRecord for scoped/actor-bound operations.
    require_consent: bool = Field(default=False)

    #: Default TTL (seconds) for an approved confirmation binding.
    approval_ttl_seconds: float = Field(default=300.0, gt=0)

    #: Purposes permitted for outbound LLM provider calls.
    allowed_egress_purposes: list[str] = Field(
        default_factory=lambda: ["general", "assistant", "autoreply", "scheduled"]
    )

    #: When True, block non-local LLM providers (only fake or loopback endpoints allowed).
    local_only_provider: bool = Field(default=False)

    @model_validator(mode="after")
    def _fill_missing_tiers(self) -> PermissionSettings:
        """Ensure every risk tier has a decision.

        A caller (or a policy file) that specifies only some tiers must not
        silently leave the rest undefined — the lookup would fall through to
        DENY and, say, break all reads because someone tightened `destructive`.
        Missing tiers inherit the conservative baseline instead.
        """
        baseline = {
            RiskTier.READ_ONLY: PolicyDecision.ALLOW,
            RiskTier.REVERSIBLE: PolicyDecision.ALLOW,
            RiskTier.EXTERNALLY_VISIBLE: PolicyDecision.CONFIRM,
            RiskTier.DESTRUCTIVE: PolicyDecision.CONFIRM,
            RiskTier.ACCOUNT_SECURITY: PolicyDecision.DENY,
        }
        for tier, decision in baseline.items():
            self.defaults.setdefault(tier, decision)
        return self


class SandboxSettings(BaseModel):
    """Code-execution isolation.

    ``backend`` picks the strategy; see ``docs/sandboxing.md`` for exactly what
    each one does and does not guarantee on each platform.
    """

    backend: Literal["subprocess", "docker", "inprocess", "disabled"] = Field(default="disabled")
    allow_subprocess: bool = Field(
        default=False,
        description="Development-only opt-in required to run the subprocess backend.",
    )

    timeout: float = Field(default=60.0, gt=0, le=900, description="Wall clock per execution")
    max_output_bytes: int = Field(default=256_000, ge=1_000, le=10_000_000)
    max_memory_mb: int = Field(default=512, ge=64, le=8192)
    max_cpu_seconds: int = Field(default=60, ge=1, le=900)

    #: Modules generated code may import. Anything else raises inside the worker.
    allowed_imports: list[str] = Field(
        default_factory=lambda: [
            "json",
            "re",
            "math",
            "statistics",
            "datetime",
            "time",
            "collections",
            "itertools",
            "functools",
            "operator",
            "string",
            "textwrap",
            "typing",
            "dataclasses",
            "enum",
            "decimal",
            "fractions",
            "random",
            "uuid",
            "hashlib",
            "base64",
            "csv",
            "difflib",
            "unicodedata",
            "zoneinfo",
        ]
    )

    #: Docker-specific. Only consulted when ``backend == "docker"``.
    docker_image: str = Field(default="python:3.12-slim")
    docker_network: str = Field(default="none")
    docker_extra_args: list[str] = Field(default_factory=list)

    #: Max concurrent RPC calls a single execution may have in flight.
    max_concurrent_rpc: int = Field(default=4, ge=1, le=32)
    #: Hard cap on total RPC calls in one execution — stops runaway loops.
    max_rpc_calls: int = Field(default=200, ge=1, le=10_000)


class StorageSettings(BaseModel):
    """Where persistent state lives."""

    backend: Literal["sqlite", "postgres"] = Field(default="sqlite")
    database_path: Path | None = Field(
        default=None, description="Defaults to <data_dir>/tgagent.db"
    )
    #: Retention for the audit log. 0 disables pruning.
    audit_retention_days: int = Field(default=90, ge=0, le=3650)
    busy_timeout_ms: int = Field(default=5000, ge=0)
    # Optional PostgreSQL settings (ADR-0008).
    postgres_dsn: SecretStr | None = Field(default=None)
    postgres_schema: str = Field(default="public", min_length=1)
    postgres_min_pool_size: int = Field(default=1, ge=1, le=50)
    postgres_max_pool_size: int = Field(default=5, ge=1, le=100)
    postgres_connect_timeout_seconds: float = Field(default=10.0, gt=0.1, le=120.0)
    pgvector_enabled: bool = Field(default=False)
    pgvector_dimensions: int = Field(default=384, ge=8, le=4096)

    @field_validator("postgres_schema")
    @classmethod
    def _validate_postgres_schema(cls, v: str) -> str:
        if not _SAFE_PG_SCHEMA_RE.fullmatch(v):
            raise ValueError("postgres_schema must match ^[A-Za-z_][A-Za-z0-9_]*$")
        return v

    @model_validator(mode="after")
    def _validate_postgres_settings(self) -> StorageSettings:
        if self.postgres_max_pool_size < self.postgres_min_pool_size:
            raise ValueError("postgres_max_pool_size must be >= postgres_min_pool_size")
        if self.backend == "postgres" and (
            self.postgres_dsn is None or not self.postgres_dsn.get_secret_value().strip()
        ):
            raise ValueError("postgres_dsn is required when storage.backend is 'postgres'")
        return self


class MediaSettings(BaseModel):
    """Download policy for Telegram media."""

    download_dir: Path | None = Field(default=None, description="Defaults to <data_dir>/media")
    max_file_bytes: int = Field(default=100 * 1024 * 1024, ge=1024)
    #: MIME prefixes that may be downloaded. Empty list means "anything".
    allowed_mime_prefixes: list[str] = Field(
        default_factory=lambda: [
            "image/",
            "video/",
            "audio/",
            "text/",
            "application/pdf",
            "application/json",
            "application/zip",
            "application/vnd.openxmlformats",
            "application/msword",
        ]
    )
    #: Extensions that are never written to disk regardless of MIME type.
    blocked_extensions: list[str] = Field(
        default_factory=lambda: [
            ".exe",
            ".dll",
            ".scr",
            ".com",
            ".pif",
            ".bat",
            ".cmd",
            ".ps1",
            ".vbs",
            ".js",
            ".jse",
            ".msi",
            ".msp",
            ".hta",
            ".cpl",
            ".lnk",
            ".jar",
            ".apk",
            ".app",
            ".dmg",
            ".sh",
        ]
    )
    retention_days: int = Field(default=7, ge=0, le=3650)
    max_image_bytes: int = Field(default=5 * 1024 * 1024, ge=1024)
    max_images_per_message: int = Field(default=4, ge=1, le=20)
    max_document_extract_bytes: int = Field(default=2 * 1024 * 1024, ge=256)
    max_extracted_chars: int = Field(default=24_000, ge=100)
    extraction_timeout_seconds: float = Field(default=5.0, gt=0.1, le=60.0)
    # B12 opt-in voice, OCR, and bounded video pipeline settings.
    stt_enabled: bool = False
    tts_enabled: bool = False
    ocr_enabled: bool = False
    video_processing_enabled: bool = False
    max_audio_bytes: int = Field(default=20 * 1024 * 1024, ge=1)
    max_audio_duration_seconds: float = Field(default=300.0, gt=0.1, le=3600.0)
    max_tts_chars: int = Field(default=4_000, ge=1, le=50_000)
    max_video_bytes: int = Field(default=50 * 1024 * 1024, ge=1)
    max_video_duration_seconds: float = Field(default=120.0, gt=0.1, le=1800.0)
    max_video_frames: int = Field(default=8, ge=1, le=60)
    media_processing_timeout_seconds: float = Field(default=30.0, gt=0.05, le=300.0)
    media_max_concurrency: int = Field(default=2, ge=1, le=16)
    require_external_media_consent: bool = True
    allow_voice_cloning: bool = False


class LoggingSettings(BaseModel):
    """Structured logging configuration."""

    level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = Field(default="INFO")
    format: Literal["console", "json"] = Field(default="console")
    file: Path | None = Field(default=None, description="Also write JSON lines here")
    #: Log the arguments of Telegram calls. Off by default: arguments contain
    #: message text, which is user data.
    log_call_arguments: bool = Field(default=False)


class TelegramControlSettings(BaseModel):
    """Driving the agent from inside Telegram itself.

    When the bridge is listening, typing ``agent summarise the last 20 messages``
    in any chat hands that instruction to the agent, together with the chat and
    message it was typed in, and the answer comes back as a reply.

    The defaults are the conservative reading of that idea: only the account
    owner's own messages count as commands, and the whole thing is off until it
    is turned on. See ``docs/telegram-control.md``.
    """

    #: Start the bridge as part of ``tgagent serve``. ``tgagent listen`` starts
    #: it regardless — this flag is about the unattended daemon.
    enabled: bool = Field(default=False)

    #: The word that turns a message into an instruction. Matched
    #: case-insensitively at the very start of the message, and it must be
    #: followed by the instruction, so ordinary sentences do not trigger.
    trigger: str = Field(default="agent", min_length=1, max_length=32)

    #: Treat the account owner's own outgoing messages as commands. This is the
    #: normal mode: you type in a chat you are already in.
    respond_to_self: bool = Field(default=True)

    #: Other people whose messages count as commands — ``@username`` or numeric
    #: id. Empty means nobody else, which is the safe default: anyone on this
    #: list can spend your tokens and act as your account.
    allowed_senders: list[str] = Field(default_factory=list)

    #: If non-empty, commands are only accepted in these chats.
    allowed_chats: list[str] = Field(default_factory=list)
    #: Chats where commands are never accepted. Takes precedence.
    ignored_chats: list[str] = Field(default_factory=list)

    #: Send the answer as a reply to the command, rather than a loose message.
    reply_to_command: bool = Field(default=True)
    #: Show the "typing…" indicator while a run is in progress.
    typing_indicator: bool = Field(default=True)

    #: Acknowledge a command immediately with a status message, keep editing it
    #: while the run is in flight, and finally edit the answer into it. Without
    #: this a slow run looks exactly like a bridge that died. Turn it off and the
    #: answer arrives as a fresh message instead — which is the one thing an edit
    #: does not do: Telegram does not notify for edits.
    progress_updates: bool = Field(default=True)
    #: How often that status message is rewritten, in seconds. Every edit is an
    #: API call, so this is a floor on how much chatter a long run costs.
    progress_interval: float = Field(default=5.0, ge=1.0, le=60.0)

    #: Include the message the command replied to, as fenced untrusted context.
    #: This is what makes ``agent translate this`` work.
    include_reply_context: bool = Field(default=True)
    reply_context_chars: int = Field(default=2000, ge=0, le=20_000)

    #: Telegram's own hard limit is 4096 characters; longer answers are split.
    max_reply_chars: int = Field(default=3800, ge=200, le=4096)

    #: Ask for confirmations in the chat the command came from, by replying
    #: ``yes`` or ``no``. With this off, a CONFIRM decision falls through to
    #: ``permissions.non_interactive_decision`` (deny, by default).
    confirm_in_chat: bool = Field(default=True)

    #: Runs in flight across all chats. One chat runs one command at a time
    #: regardless, because a chat's conversation history is a single thread.
    max_concurrent_runs: int = Field(default=2, ge=1, le=16)

    #: ``chat`` gives every chat its own conversation, so follow-ups in that
    #: chat keep their context. ``global`` puts every chat in one conversation.
    conversation_scope: Literal["chat", "global"] = Field(default="chat")

    #: Hard ceiling on accepted commands per minute, across all chats. This is a
    #: loop breaker, not a UX limit: if the agent ever sends a message that is
    #: itself a command, this is what stops it running away.
    max_commands_per_minute: int = Field(default=6, ge=1, le=120)

    #: Default communication locale for authenticated control/admin replies.
    admin_locale: AdminLocale = Field(default="ru")

    @field_validator("admin_locale", mode="before")
    @classmethod
    def _validate_control_locale(cls, v: Any) -> AdminLocale:
        return normalize_admin_locale(None if v is None else str(v))

    @field_validator("trigger")
    @classmethod
    def _clean_trigger(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("trigger must not be blank")
        return v


class AutoReplySettings(BaseModel):
    """Answering other people's messages on the account owner's behalf.

    A *watch* is a standing instruction bound to one chat — "reply to Alex the
    way I would while I am in the air" — that turns each arriving message in that
    chat into an agent run whose answer is sent back as the account.

    This is the only path in the system where the account speaks to somebody else
    without a per-message confirmation, so it is off until it is turned on, every
    watch expires on its own, and the limits below bound what a mistake costs.
    Read ``docs/autoreply.md`` before enabling it.
    """

    #: Off by default. Turning this on means arriving messages can cause the
    #: account to send messages, decided by a model, with nobody watching.
    enabled: bool = Field(default=False)

    #: Watches that may exist at once. Each one is a chat that can be answered
    #: without you.
    max_watches: int = Field(default=5, ge=1, le=100)

    #: How long a watch lives when the instruction does not say. A standing
    #: instruction to speak as you is not something to leave running by accident,
    #: so it ends on its own unless renewed.
    default_ttl_minutes: int = Field(default=240, ge=1, le=100_000)
    #: Ceiling on any requested lifetime, whatever the instruction asks for.
    max_ttl_minutes: int = Field(default=10_080, ge=1, le=525_600)

    #: Replies one watch may send before it stops. The default is a conversation,
    #: not a correspondence.
    max_replies_per_watch: int = Field(default=20, ge=1, le=1000)
    #: Replies across every watch in a rolling hour. The loop breaker: two
    #: accounts both running this would otherwise talk to each other forever.
    max_replies_per_hour: int = Field(default=30, ge=1, le=500)
    #: Minimum gap between two replies in the same chat, in seconds. Also
    #: collapses a burst of messages into one answer.
    cooldown_seconds: float = Field(default=5.0, ge=0.0, le=3600.0)

    #: Prepended to every automatic reply. Empty by default because the point is
    #: usually to sound like you — but the person on the other end is talking to
    #: a model believing they are talking to you, and some jurisdictions require
    #: that to be disclosed. ``"🤖 "`` is a reasonable value.
    prefix: str = Field(default="", max_length=64)

    #: Show "typing…" in the watched chat while the reply is being written.
    typing_indicator: bool = Field(default=True)


class PluginSettings(BaseModel):
    """Tools somebody else wrote. See ``docs/plugins.md``.

    A plugin runs in this process with this account's credentials — it is not the
    sandbox. These settings bound the surface: what may be installed, from where,
    and how much of the model's tool list any one plugin can occupy.
    """

    #: Master switch. Off means no plugin tools at all, built-in ones included.
    enabled: bool = Field(default=True)
    #: Whether the plugins that ship with tgagent start switched on. They still
    #: do nothing until their requirements are installed and configured.
    builtins_enabled: bool = Field(default=True)
    #: Whether `agent plugin add` may fetch code at all. Off by default so the
    #: set of plugins is whatever is already on disk — opt in explicitly.
    allow_install: bool = Field(default=False)
    #: Whether non-builtin plugins in ``data_dir/plugins`` may be imported and
    #: executed in this process. Off by default; built-in plugins are governed
    #: by ``builtins_enabled``.
    allow_third_party: bool = Field(default=False)
    #: Hosts a plugin may be installed from. https only, checked before fetching.
    trusted_hosts: list[str] = Field(
        default_factory=lambda: ["github.com", "gitlab.com", "codeberg.org"]
    )
    max_installed: int = Field(default=20, ge=1, le=200)
    #: One plugin should not be able to double the tool array on its own; every
    #: schema is re-read on every request.
    max_tools_per_plugin: int = Field(default=12, ge=1, le=64)


class SchedulerSettings(BaseModel):
    """Background task scheduling."""

    enabled: bool = Field(default=True)
    tick_interval: float = Field(default=20.0, gt=0, le=3600)
    #: A run more than this many seconds late is skipped rather than fired.
    misfire_grace: float = Field(default=900.0, ge=0)
    max_concurrent_tasks: int = Field(default=2, ge=1, le=32)
    default_timezone: str = Field(default="UTC")
    #: Lease duration (seconds) acquired when claiming a durable task.
    lease_duration_seconds: float = Field(default=60.0, gt=0, le=86400)


class FeatureFlags(BaseModel):
    """Coarse on/off switches for capability groups."""

    code_execution: bool = Field(default=False)
    media_download: bool = Field(default=True)
    media_upload: bool = Field(default=False)
    scheduling: bool = Field(default=True)
    memory: bool = Field(default=True)
    #: Scan untrusted content for prompt-injection patterns and annotate it.
    injection_scanner: bool = Field(default=True)


class MemorySettings(BaseModel):
    """Scoped memory, rolling context, and semantic RAG limits (references R02, R03)."""

    max_chat_context_entries: int = Field(default=20, ge=1, le=500)
    max_participant_context_entries: int = Field(default=10, ge=1, le=200)
    default_context_ttl_seconds: int = Field(default=86_400, ge=0, le=31_536_000)
    embeddings_enabled: bool = False
    embedding_version: str = Field(default="v1", min_length=1)
    retrieval_top_k: int = Field(default=5, ge=1, le=20)
    lexical_weight: float = Field(default=0.35, ge=0.0, le=1.0)
    semantic_weight: float = Field(default=0.65, ge=0.0, le=1.0)
    summary_max_source_facts: int = Field(default=50, ge=1, le=200)


class PersonaSettings(BaseModel):
    """Persona, style, scoped overrides, and AI disclosure settings (R01)."""

    enabled: bool = False
    default_draft_only: bool = True
    enforce_ai_disclosure: bool = True
    disclosure_marker: str = Field(default="[AI]", min_length=1)
    max_examples_in_prompt: int = Field(default=5, ge=0, le=20)


class AdminSettings(BaseModel):
    """Authenticated administrator interface localization preferences (LANGUAGE.md)."""

    locale: AdminLocale = Field(default="ru")

    @field_validator("locale", mode="before")
    @classmethod
    def _validate_locale(cls, v: Any) -> AdminLocale:
        return normalize_admin_locale(None if v is None else str(v))


class AdminAPISettings(BaseModel):
    """Local Admin API and Web UI server settings (ADR-N08, B21)."""

    enabled: bool = False
    host: str = Field(default="127.0.0.1", min_length=1)
    port: int = Field(default=8420, ge=0, le=65535)
    allow_remote: bool = False
    tls_enabled: bool = False
    tls_cert_file: Path | None = None
    tls_key_file: Path | None = None
    allowed_origins: list[str] = Field(default_factory=list)
    web_dist_dir: Path | None = None
    bearer_token: SecretStr | None = None
    operator_token: SecretStr | None = None
    viewer_token: SecretStr | None = None

    @model_validator(mode="after")
    def _validate_network_and_cors(self) -> AdminAPISettings:
        import ipaddress

        normalized = self.host.strip().lower()
        is_loopback = normalized == "localhost"
        if not is_loopback:
            try:
                is_loopback = ipaddress.ip_address(normalized).is_loopback
            except ValueError:
                is_loopback = False
        if not is_loopback and not (self.allow_remote and self.tls_enabled):
            raise ValueError(
                f"Non-loopback admin_api.host {self.host!r} requires allow_remote=True and tls_enabled=True"
            )
        for origin in self.allowed_origins:
            if origin.strip() == "*":
                raise ValueError("Wildcard CORS origin '*' is prohibited for Admin API")
        return self


class ModelProfileConfig(BaseModel):
    """Configuration for a named independent model profile (R04, B14)."""

    id: str = Field(min_length=1)
    provider: str = Field(min_length=1)
    model: str = Field(min_length=1)
    endpoint_ref: str | None = Field(default=None)
    secret_ref: str | None = Field(default=None)
    capabilities: Any = Field(default=None)
    timeout: float = Field(default=180.0, gt=0, le=3600)
    max_output_tokens: int = Field(default=32768, ge=64, le=200_000)
    context_window: int = Field(default=200_000, ge=4_000)
    allow_text_fallback: bool = Field(default=False)
    enabled: bool = Field(default=True)
    max_tokens_per_run: int | None = Field(default=None, ge=1, le=10_000_000)
    max_total_tokens: int | None = Field(default=None, ge=1, le=100_000_000)
    max_steps: int | None = Field(default=None, ge=1, le=500)
    max_tool_calls: int | None = Field(default=None, ge=1, le=2000)
    extra: dict[str, Any] = Field(default_factory=dict)

    def to_profile(self) -> Any:
        from tgagent.llm.base import ProviderCapabilities
        from tgagent.llm.profiles import ModelProfile, ModelProfileBudget

        caps = (
            self.capabilities
            if isinstance(self.capabilities, ProviderCapabilities)
            else ProviderCapabilities(vision=True, documents=True)
        )
        budget = (
            ModelProfileBudget(
                max_tokens_per_run=self.max_tokens_per_run,
                max_total_tokens=self.max_total_tokens,
                max_steps=self.max_steps,
                max_tool_calls=self.max_tool_calls,
            )
            if any(
                v is not None
                for v in (
                    self.max_tokens_per_run,
                    self.max_total_tokens,
                    self.max_steps,
                    self.max_tool_calls,
                )
            )
            else None
        )
        return ModelProfile(
            id=self.id,
            provider=self.provider,
            model=self.model,
            endpoint_ref=self.endpoint_ref,
            secret_ref=self.secret_ref,
            capabilities=caps,
            timeout=self.timeout,
            max_output_tokens=self.max_output_tokens,
            context_window=self.context_window,
            allow_text_fallback=self.allow_text_fallback,
            enabled=self.enabled,
            budget=budget,
            extra=dict(self.extra),
        )


def normalize_account_id(value: str | None) -> str:
    """Validate and normalise an account identifier for path and scope isolation."""
    if value is None:
        return "default"
    cleaned = value.strip()
    if not cleaned or not _SAFE_ACCOUNT_ID_RE.fullmatch(cleaned):
        raise ValueError(
            "account_id must contain only ASCII letters, digits, '-' or '_' (max 64 chars)."
        )
    return cleaned.casefold()


@dataclass(frozen=True, slots=True)
class ResolvedAccountProfile:
    """Resolved directories, credentials, lock path, and quotas for an account."""

    account_id: str
    data_dir: Path
    session_path: Path
    lock_path: Path
    database_path: Path
    download_dir: Path
    telegram: TelegramSettings
    enabled: bool = True
    manual_pause: bool = False
    model_profile: str | None = None
    persona_id: str | None = None
    max_outbound_per_run: int | None = None
    max_outbound_per_hour: int | None = None
    max_concurrent_tasks: int = 2
    reconnect_base_delay_seconds: float = 2.0
    reconnect_max_delay_seconds: float = 300.0
    max_recovery_attempts: int = 5


class AccountProfileConfig(BaseModel):
    """Isolated configuration for a named Telegram account profile (R04, R09, R10)."""

    account_id: str = Field(min_length=1)
    display_name: str | None = Field(default=None)
    enabled: bool = Field(default=True)
    manual_pause: bool = Field(default=False)
    telegram: TelegramSettings = Field(default_factory=TelegramSettings)
    model_profile: str | None = Field(default=None)
    persona_id: str | None = Field(default=None)
    data_dir: Path | None = Field(default=None)
    max_outbound_per_run: int | None = Field(default=None, ge=0, le=1000)
    max_outbound_per_hour: int | None = Field(default=None, ge=1, le=10_000)
    max_concurrent_tasks: int = Field(default=2, ge=1, le=32)
    reconnect_base_delay_seconds: float = Field(default=2.0, gt=0.0, le=300.0)
    reconnect_max_delay_seconds: float = Field(default=300.0, ge=1.0, le=3600.0)
    max_recovery_attempts: int = Field(default=5, ge=1, le=100)

    @field_validator("account_id", mode="before")
    @classmethod
    def _validate_account_id(cls, v: Any) -> str:
        return normalize_account_id(None if v is None else str(v))

    @model_validator(mode="after")
    def _validate_reconnect_bounds(self) -> AccountProfileConfig:
        if self.reconnect_max_delay_seconds < self.reconnect_base_delay_seconds:
            raise ValueError("reconnect_max_delay_seconds must be >= reconnect_base_delay_seconds")
        return self


class Settings(BaseSettings):
    """Root configuration object."""

    model_config = SettingsConfigDict(
        env_prefix="TGAGENT_",
        env_nested_delimiter="__",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        validate_default=True,
    )

    data_dir: Path = Field(default_factory=default_data_dir)
    active_account: str = Field(default="default")

    telegram: TelegramSettings = Field(default_factory=TelegramSettings)
    llm: LLMSettings = Field(default_factory=LLMSettings)
    agent: AgentSettings = Field(default_factory=AgentSettings)
    permissions: PermissionSettings = Field(default_factory=PermissionSettings)
    sandbox: SandboxSettings = Field(default_factory=SandboxSettings)
    storage: StorageSettings = Field(default_factory=StorageSettings)
    media: MediaSettings = Field(default_factory=MediaSettings)
    logging: LoggingSettings = Field(default_factory=LoggingSettings)
    scheduler: SchedulerSettings = Field(default_factory=SchedulerSettings)
    control: TelegramControlSettings = Field(default_factory=TelegramControlSettings)
    autoreply: AutoReplySettings = Field(default_factory=AutoReplySettings)
    plugins: PluginSettings = Field(default_factory=PluginSettings)
    features: FeatureFlags = Field(default_factory=FeatureFlags)
    memory: MemorySettings = Field(default_factory=MemorySettings)
    persona: PersonaSettings = Field(default_factory=PersonaSettings)
    admin: AdminSettings = Field(default_factory=AdminSettings)
    admin_api: AdminAPISettings = Field(default_factory=AdminAPISettings)
    profiles: dict[str, ModelProfileConfig] = Field(default_factory=dict)
    default_profile: str | None = Field(default=None)
    accounts: dict[str, AccountProfileConfig] = Field(default_factory=dict)

    @field_validator("active_account", mode="before")
    @classmethod
    def _validate_active_account(cls, v: Any) -> str:
        return normalize_account_id(None if v is None else str(v))

    def account_data_dir(self, account_id: str | None = None) -> Path:
        """Return the isolated data directory for *account_id*."""
        aid = normalize_account_id(account_id or self.active_account)
        root = self.data_dir.expanduser().resolve()
        if aid in self.accounts and self.accounts[aid].data_dir is not None:
            custom_dir = self.accounts[aid].data_dir
            assert custom_dir is not None
            return custom_dir.expanduser().resolve()
        if aid == "default":
            return root
        return root / "accounts" / aid

    def resolve_account(self, account_id: str | None = None) -> ResolvedAccountProfile:
        """Resolve paths, credentials, lock path, and limits for an account profile."""
        aid = normalize_account_id(account_id or self.active_account)
        profile = self.accounts.get(aid)
        if profile is None and aid == "default":
            profile = AccountProfileConfig(
                account_id="default",
                telegram=self.telegram,
                model_profile=self.default_profile,
                data_dir=self.data_dir,
                max_outbound_per_run=self.permissions.max_outbound_per_run,
                max_concurrent_tasks=self.scheduler.max_concurrent_tasks,
                max_recovery_attempts=self.telegram.max_recovery_attempts,
            )
        elif profile is None:
            raise ConfigError(f"Unknown account profile: {aid!r}")

        acc_dir = self.account_data_dir(aid)
        tg = (
            self.telegram
            if aid == "default" and not profile.telegram.is_configured()
            else profile.telegram
        )
        session_dir = (
            tg.session_dir.expanduser().resolve()
            if tg.session_dir is not None
            else (acc_dir / "sessions")
        )
        session_name = (
            tg.session_name
            if (aid == "default" or tg.session_name != "tgagent")
            else f"tgagent-{aid}"
        )
        session_path = session_dir / f"{session_name}.session"
        lock_path = session_dir / f".{session_name}.lock"
        db_path = (
            self.storage.database_path.expanduser().resolve()
            if (aid == "default" and self.storage.database_path is not None)
            else (acc_dir / "tgagent.db")
        )
        download_dir = (
            self.media.download_dir.expanduser().resolve()
            if (aid == "default" and self.media.download_dir is not None)
            else (acc_dir / "media")
        )
        return ResolvedAccountProfile(
            account_id=aid,
            data_dir=acc_dir,
            session_path=session_path,
            lock_path=lock_path,
            database_path=db_path,
            download_dir=download_dir,
            telegram=tg,
            enabled=profile.enabled,
            manual_pause=profile.manual_pause,
            model_profile=profile.model_profile or self.default_profile,
            persona_id=profile.persona_id,
            max_outbound_per_run=profile.max_outbound_per_run,
            max_outbound_per_hour=profile.max_outbound_per_hour,
            max_concurrent_tasks=profile.max_concurrent_tasks,
            reconnect_base_delay_seconds=profile.reconnect_base_delay_seconds,
            reconnect_max_delay_seconds=profile.reconnect_max_delay_seconds,
            max_recovery_attempts=profile.max_recovery_attempts,
        )

    @model_validator(mode="after")
    def _resolve_paths(self) -> Settings:
        """Fill in every path that defaults to a location under ``data_dir``."""
        self.data_dir = self.data_dir.expanduser().resolve()
        normalized_accounts: dict[str, AccountProfileConfig] = {}
        for key, cfg in self.accounts.items():
            norm_key = normalize_account_id(key)
            if norm_key != cfg.account_id:
                cfg = cfg.model_copy(update={"account_id": norm_key})
            normalized_accounts[norm_key] = cfg
        self.accounts = normalized_accounts

        if self.active_account != "default":
            if self.active_account not in self.accounts:
                self.accounts[self.active_account] = AccountProfileConfig(
                    account_id=self.active_account,
                    telegram=self.telegram,
                    model_profile=self.default_profile,
                )
            elif (
                not self.telegram.is_configured()
                and self.accounts[self.active_account].telegram.is_configured()
            ):
                self.telegram = self.accounts[self.active_account].telegram.model_copy()
            if (
                self.active_account in self.accounts
                and self.accounts[self.active_account].telegram.session_name == "tgagent"
                and self.telegram.session_name == "tgagent"
            ):
                self.telegram = self.telegram.model_copy(
                    update={"session_name": f"tgagent-{self.active_account}"}
                )

        effective_root = (
            self.account_data_dir(self.active_account)
            if self.active_account != "default"
            else self.data_dir
        )
        if self.telegram.session_dir is None:
            self.telegram.session_dir = effective_root / "sessions"
        if self.storage.database_path is None:
            self.storage.database_path = effective_root / "tgagent.db"
        if self.media.download_dir is None:
            self.media.download_dir = effective_root / "media"
        self.telegram.session_dir = self.telegram.session_dir.expanduser().resolve()
        self.storage.database_path = self.storage.database_path.expanduser().resolve()
        self.media.download_dir = self.media.download_dir.expanduser().resolve()

        seen_sessions: dict[Path, str] = {}
        for aid in self.accounts:
            resolved = self.resolve_account(aid)
            if not resolved.enabled:
                continue
            prev = seen_sessions.get(resolved.session_path)
            if prev is not None and prev != aid:
                raise ValueError(
                    f"Accounts {prev!r} and {aid!r} resolve to the same session path: "
                    f"{resolved.session_path}"
                )
            seen_sessions[resolved.session_path] = aid
        return self

    @property
    def session_path(self) -> Path:
        assert self.telegram.session_dir is not None  # set by _resolve_paths
        return self.telegram.session_dir / f"{self.telegram.session_name}.session"

    @property
    def schema_cache_path(self) -> Path:
        return self.data_dir / "cache" / "telethon-schema.json"

    def ensure_directories(self) -> None:
        """Create the runtime directories, tightening permissions on POSIX."""
        assert self.telegram.session_dir and self.storage.database_path and self.media.download_dir
        for path, private in (
            (self.data_dir, True),
            (self.telegram.session_dir, True),
            (self.storage.database_path.parent, True),
            (self.media.download_dir, True),
            (self.schema_cache_path.parent, False),
        ):
            path.mkdir(parents=True, exist_ok=True)
            if private and os.name != "nt":
                path.chmod(0o700)

    def require_telegram(self) -> None:
        """Fail fast, with an actionable message, if credentials are absent."""
        if not self.telegram.is_configured():
            raise ConfigError(
                "Telegram credentials are missing. Set TGAGENT_TELEGRAM__API_ID and "
                "TGAGENT_TELEGRAM__API_HASH (get them from https://my.telegram.org/apps). "
                "See docs/telegram-setup.md."
            )


def load_settings(**overrides: Any) -> Settings:
    """Build :class:`Settings` from the environment, applying explicit overrides.

    The runtime-settable subset in :mod:`tgagent.config.local` is applied last, and
    from the *resolved* data directory rather than a path fixed at import time —
    which is what keeps a developer's real overrides file out of the test suite.
    """
    from tgagent.config.local import apply_local_overrides

    return apply_local_overrides(Settings(**overrides))
