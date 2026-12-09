"""Named independent model profiles with secret references and isolated routing (B14, R04)."""

from __future__ import annotations

import os
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from pydantic import SecretStr

from tgagent.errors import LLMConfigError
from tgagent.llm.base import LLMProvider, ProviderCapabilities
from tgagent.llm.registry import available_providers, create_provider, missing_sdk

if TYPE_CHECKING:  # pragma: no cover
    from tgagent.config.settings import LLMSettings, ModelProfileConfig

SecretResolver = Callable[[str, str], str | None]


@dataclass(slots=True, frozen=True)
class SecretReference:
    """Opaque reference to a secret stored outside profile configuration.

    Examples: ``env:OPENAI_API_KEY``, ``vault:profile_alpha``.
    Never stores or formats plaintext secret material.
    """

    scheme: str
    name: str
    raw: str

    @classmethod
    def parse(cls, value: str) -> SecretReference:
        text = value.strip()
        if not text:
            raise LLMConfigError("Secret reference must not be empty.")
        if ":" in text:
            scheme, name = text.split(":", 1)
            scheme_norm = scheme.strip().lower()
            name_norm = name.strip()
        else:
            scheme_norm = "env"
            name_norm = text
        if not scheme_norm or not name_norm:
            raise LLMConfigError(f"Invalid secret reference format: {value!r}")
        if scheme_norm in {"raw", "plaintext", "literal"}:
            raise LLMConfigError(
                "Plaintext secret references are not allowed; use 'env:VAR_NAME' or a vault ref."
            )
        return cls(scheme=scheme_norm, name=name_norm, raw=f"{scheme_norm}:{name_norm}")

    def __repr__(self) -> str:
        return f"SecretReference({self.raw!r})"


@dataclass(slots=True, frozen=True)
class ModelProfileBudget:
    """Optional per-profile execution and token budget limits."""

    max_tokens_per_run: int | None = None
    max_total_tokens: int | None = None
    max_steps: int | None = None
    max_tool_calls: int | None = None


@dataclass(slots=True, frozen=True)
class ModelProfile:
    """Named independent model profile (R04, B14).

    Holds capability descriptors, endpoint reference, and a ``secret_ref``
    rather than plaintext API keys.
    """

    id: str
    provider: str
    model: str
    endpoint_ref: str | None = None
    secret_ref: str | None = None
    capabilities: ProviderCapabilities = field(
        default_factory=lambda: ProviderCapabilities(vision=True, documents=True)
    )
    timeout: float = 180.0
    max_output_tokens: int = 32768
    context_window: int = 200_000
    allow_text_fallback: bool = False
    enabled: bool = True
    budget: ModelProfileBudget | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    def parsed_secret_ref(self) -> SecretReference | None:
        if not self.secret_ref:
            return None
        return SecretReference.parse(self.secret_ref)

    def to_public_dict(self) -> dict[str, Any]:
        """Return a redacted representation safe for admin UI, logs, and audit."""
        return {
            "id": self.id,
            "provider": self.provider,
            "model": self.model,
            "endpoint_ref": self.endpoint_ref,
            "secret_ref": self.secret_ref,
            "enabled": self.enabled,
            "timeout": self.timeout,
            "max_output_tokens": self.max_output_tokens,
            "context_window": self.context_window,
            "allow_text_fallback": self.allow_text_fallback,
            "capabilities": {
                "vision": self.capabilities.vision,
                "documents": self.capabilities.documents,
                "supports_audio": self.capabilities.supports_audio,
            },
        }


def _default_secret_resolver(scheme: str, name: str) -> str | None:
    if scheme == "env":
        val = os.environ.get(name, "").strip()
        return val or None
    return None


class ModelProfileRegistry:
    """Registry of named independent model profiles with isolated credential resolution."""

    def __init__(
        self,
        profiles: Sequence[ModelProfile] = (),
        *,
        default_profile: str | None = None,
        secret_resolver: SecretResolver | None = None,
    ) -> None:
        self._profiles: dict[str, ModelProfile] = {}
        self._default_profile = default_profile
        self._secret_resolver = secret_resolver or _default_secret_resolver
        for profile in profiles:
            self.register(profile)

    @classmethod
    def from_configs(
        cls,
        configs: Sequence[ModelProfileConfig],
        *,
        default_profile: str | None = None,
        secret_resolver: SecretResolver | None = None,
    ) -> ModelProfileRegistry:
        profiles = [cfg.to_profile() for cfg in configs]
        return cls(
            profiles,
            default_profile=default_profile,
            secret_resolver=secret_resolver,
        )

    @property
    def default_profile(self) -> str | None:
        return self._default_profile

    def register(self, profile: ModelProfile, *, replace: bool = False) -> None:
        key = profile.id.strip()
        if not key:
            raise LLMConfigError("Model profile id must not be empty.")
        if key in self._profiles and not replace:
            raise LLMConfigError(f"Model profile {key!r} is already registered.")
        if profile.secret_ref:
            SecretReference.parse(profile.secret_ref)
        self._profiles[key] = profile

    def get(self, profile_id: str | None = None) -> ModelProfile:
        target = (profile_id or self._default_profile or "").strip()
        if not target:
            raise LLMConfigError("No model profile id was specified and no default profile is set.")
        profile = self._profiles.get(target)
        if profile is None:
            raise LLMConfigError(f"Unknown model profile {target!r}.")
        return profile

    def require_enabled(self, profile_id: str | None = None) -> ModelProfile:
        profile = self.get(profile_id)
        if not profile.enabled:
            raise LLMConfigError(f"Model profile {profile.id!r} is disabled.")
        return profile

    def list_public(self) -> list[dict[str, Any]]:
        return [self._profiles[k].to_public_dict() for k in sorted(self._profiles)]

    def resolve_secret(
        self, profile_id: str | None = None, *, required: bool = False
    ) -> SecretStr | None:
        profile = self.require_enabled(profile_id)
        ref = profile.parsed_secret_ref()
        if ref is None:
            if required:
                raise LLMConfigError(f"Model profile {profile.id!r} has no secret_ref configured.")
            return None
        resolved = self._secret_resolver(ref.scheme, ref.name)
        if not resolved:
            if required:
                raise LLMConfigError(
                    f"Secret reference {ref.raw!r} for profile {profile.id!r} could not be resolved."
                )
            return None
        return SecretStr(resolved)

    def to_llm_settings(self, profile_id: str | None = None) -> LLMSettings:
        from tgagent.config.settings import LLMSettings

        profile = self.require_enabled(profile_id)
        provider_key = profile.provider.strip().lower()
        if provider_key not in available_providers():
            raise LLMConfigError(
                f"Unsupported provider {profile.provider!r} in profile {profile.id!r}."
            )
        needs_secret = provider_key not in {"fake", "ollama"} and not profile.endpoint_ref
        secret = self.resolve_secret(profile.id, required=needs_secret)
        return LLMSettings(
            provider=profile.provider,
            model=profile.model,
            api_key=secret,
            base_url=profile.endpoint_ref,
            max_output_tokens=profile.max_output_tokens,
            context_window=profile.context_window,
            timeout=profile.timeout,
            extra=dict(profile.extra),
        )

    def instantiate_provider(self, profile_id: str | None = None) -> LLMProvider:
        profile = self.require_enabled(profile_id)
        llm_settings = self.to_llm_settings(profile.id)
        install_hint = missing_sdk(llm_settings)
        if install_hint is not None:
            raise LLMConfigError(
                f"Provider {profile.provider!r} for profile {profile.id!r} requires SDK installation: {install_hint}"
            )
        provider = create_provider(llm_settings)
        if hasattr(provider, "capabilities"):
            provider.capabilities = profile.capabilities
        return provider
