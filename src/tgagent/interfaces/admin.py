"""Changing policy and model settings from wherever the operator is.

The terminal is where this software is configured and the phone is where it is
used, and until now those were the same place only by accident. This module is the
narrow bridge: two families of chat command, ``agent policy …`` and ``agent llm …``,
that change what the running process is allowed to do and which model it talks to.

Both are answered by the bridge itself, never by a tool. That distinction is the
whole security argument:

* A tool call can be *reached* by content — a model reading a message decides to
  call it, and prompt injection has a path. A built-in word is parsed from a
  message that already passed the authorship check, so only the account owner's
  own messages can reach this code at all.
* On top of that, both families are **owner-only**. ``control.allowed_senders``
  grants somebody the ability to spend your tokens and act as your account; it
  does not extend to rewriting your permission policy or pointing the model at a
  different endpoint, and the two failures are not remotely comparable in size.

What can be changed, and what cannot
------------------------------------
Loosening is bounded; tightening never is. From a chat you may:

* set any method to ``allow``, ``confirm``, or ``deny`` — except the operations
  that can lock you out of the account (:func:`~tgagent.security.permissions.grantable`),
  and except any method your own policy file denies *by name*;
* change the model, provider, API key, and base URL — the four settings in
  :data:`~tgagent.config.local.SETTABLE`.

You may not touch anything else: not the sandbox, not the trust boundary, not
``read_only_mode``, not the chat allow/denylists. Those are the controls that make
the rest safe, and a message must not be able to move them.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any

from tgagent.config.local import (
    SECRET_KEYS,
    describe_local_overrides,
    load_local_overrides,
    mask,
    save_local_override,
)
from tgagent.config.policy import chat_policy_path, load_chat_overrides, save_chat_override
from tgagent.config.settings import Settings
from tgagent.interfaces.admin_i18n import (
    AdminLocale,
    localize,
    normalize_admin_locale,
)
from tgagent.observability.logging import get_logger
from tgagent.risk import PolicyDecision, RiskTier
from tgagent.security.permissions import (
    PermissionEngine,
    PolicyExplanation,
    classify,
    grantable,
)

log = get_logger(__name__)

#: What ``agent llm <name> …`` accepts, mapped to the settings key it writes.
_LLM_FIELDS: dict[str, str] = {
    "model": "llm.model",
    "provider": "llm.provider",
    "key": "llm.api_key",
    "api_key": "llm.api_key",
    "apikey": "llm.api_key",
    "url": "llm.base_url",
    "api_url": "llm.base_url",
    "base_url": "llm.base_url",
    "endpoint": "llm.base_url",
}

_DECISIONS: dict[str, PolicyDecision] = {
    "allow": PolicyDecision.ALLOW,
    "confirm": PolicyDecision.CONFIRM,
    "ask": PolicyDecision.CONFIRM,
    "deny": PolicyDecision.DENY,
    "block": PolicyDecision.DENY,
}


@dataclass(slots=True, frozen=True)
class AdminResult:
    """What to say back, and whether anything actually changed."""

    message: str
    changed: bool = False
    #: True when the command carried a credential, so the message that contained
    #: it should not be left sitting in the chat history.
    contained_secret: bool = False
    ok: bool = True


class RuntimeAdmin:
    """Reads and changes policy and model settings for a running process.

    Holds the live :class:`~tgagent.security.permissions.PermissionEngine` and
    settings rather than the application, so the interface layer stays unaware of
    the composition root — and so this is testable without one.
    """

    def __init__(
        self,
        settings: Settings,
        permissions: PermissionEngine,
        *,
        memory: Any = None,
        personas: Any = None,
        locale: AdminLocale | None = None,
        on_llm_changed: Callable[[], None] | None = None,
        on_plugins_changed: Callable[[], Any] | None = None,
    ) -> None:
        self._settings = settings
        self._permissions = permissions
        self._memory = memory
        self._personas = personas
        self._locale: AdminLocale = normalize_admin_locale(
            locale if locale is not None else settings.admin.locale
        )
        #: Rebuilds the tool registry after a plugin changes, so `plugin add`
        #: does not need a restart to mean anything.
        self._on_plugins_changed = on_plugins_changed
        #: Called after a model setting changes, so the next run builds a fresh
        #: provider. Without it the process would report a new model and keep
        #: using the old one, which is worse than refusing the change.
        self._on_llm_changed = on_llm_changed

    @property
    def locale(self) -> AdminLocale:
        return self._locale

    def set_locale(self, locale: str) -> AdminLocale:
        self._locale = normalize_admin_locale(locale)
        return self._locale

    def _msg(self, code: str, **kwargs: Any) -> str:
        return localize(code, self._locale, **kwargs)

    # -------------------------------------------------------- memory summary --
    async def inspect_memory_summary(self, scope: Any = None) -> AdminResult:
        """Inspect controlled memory summary and its source provenance (R03)."""
        if self._memory is None:
            return AdminResult(self._msg("admin_memory_unavailable"))
        from tgagent.storage.models import MemoryScope

        eff_scope = scope if scope is not None else MemoryScope()
        summary = await self._memory.get_summary(eff_scope, include_invalidated=True)
        if summary is None:
            return AdminResult(self._msg("admin_summary_missing", scope_key=eff_scope.scope_key))
        none_label = self._msg("admin_summary_none")
        sources = ", ".join(summary.source_fact_ids) if summary.source_fact_ids else none_label
        consents = (
            ", ".join(summary.source_consent_refs) if summary.source_consent_refs else none_label
        )
        reason = (
            self._msg("admin_summary_reason", reason=summary.invalidation_reason)
            if summary.invalidation_reason
            else ""
        )
        return AdminResult(
            self._msg(
                "admin_summary_view",
                scope_key=summary.scope_key,
                status=summary.status.value,
                reason=reason,
                sources=sources,
                consents=consents,
                text=summary.summary_text or self._msg("admin_summary_empty"),
            )
        )

    async def reset_memory_summary(self, scope: Any = None) -> AdminResult:
        """Reset stored controlled summary for the given scope (R03)."""
        if self._memory is None:
            return AdminResult(self._msg("admin_memory_unavailable"))
        from tgagent.storage.models import MemoryScope

        eff_scope = scope if scope is not None else MemoryScope()
        reset = await self._memory.reset_summary(eff_scope, reason="owner_reset")
        if not reset:
            return AdminResult(
                self._msg("admin_summary_reset_missing", scope_key=eff_scope.scope_key)
            )
        return AdminResult(self._msg("admin_summary_reset_done", scope_key=eff_scope.scope_key))

    # --------------------------------------------------------------- policy ---
    def policy(self, argument: str) -> AdminResult:
        """Handle ``policy``, ``policy <method>``, ``policy <decision> <method>``."""
        words = argument.split()
        if not words:
            return AdminResult(self._policy_overview())

        head = words[0].casefold()
        # `policy add send_message` reads naturally and means allow; so does
        # `policy allow send_message`. Both are accepted, because the operator
        # should not have to remember which verb this software prefers.
        if head in ("add", "grant"):
            head, words = "allow", ["allow", *words[1:]]
        if head in ("remove", "reset", "clear", "unset", "revoke"):
            if len(words) < 2:
                return AdminResult(self._policy_usage(self._msg("admin_policy_specify_reset")))
            return self._clear(words[1])
        if head in _DECISIONS:
            if len(words) < 2:
                return AdminResult(
                    self._policy_usage(self._msg("admin_policy_specify_decision", head=head))
                )
            return self._set(words[1], _DECISIONS[head])
        if len(words) == 1:
            return AdminResult(self._explain(words[0]))
        return AdminResult(self._policy_usage(self._msg("admin_policy_unknown_verb", head=head)))

    def _set(self, method: str, decision: PolicyDecision) -> AdminResult:
        method = method.strip()
        explanation = self._permissions.explain(method)

        # Tightening is always allowed — it can only ever reduce what the account
        # can do, so there is nothing to protect against.
        if decision is not PolicyDecision.DENY:
            if (refusal := grantable(method, self._operators_view(explanation))) is not None:
                return AdminResult(f"❌ {refusal}")
            if self._is_unknown(method):
                return AdminResult(self._msg("admin_policy_unknown_method", method=method))

        path = save_chat_override(self._settings.data_dir, method, decision)
        # Applied to the live engine as well as the file: a policy change that
        # needed a restart would be useless from a phone, which is the only place
        # this command exists for.
        self._permissions.settings.method_overrides[method] = decision
        log.warning(
            "admin.policy_changed",
            method=method,
            decision=decision.value,
            risk=explanation.risk.value,
            path=str(path),
        )
        verdict = self._permissions.explain(method)
        return AdminResult(
            self._msg(
                "admin_policy_changed",
                method=method,
                decision=decision.value,
                risk=explanation.risk.value,
                effect=self._effect_line(verdict.decision),
                filename=path.name,
                trigger=self._trigger(),
            ),
            changed=True,
        )

    def _operators_view(self, explanation: PolicyExplanation) -> PolicyExplanation:
        """The same explanation with chat-written overrides discounted.

        "A grant cannot lift what you forbade" has to mean the rule *you* wrote in
        your own policy file, not one this command wrote a minute ago. Without
        this, ``policy deny X`` from a chat would be a one-way door: the deny it
        just created would be the reason it refused to undo it, and the way out
        would be a terminal.
        """
        chat_set = load_chat_overrides(self._settings.data_dir)
        return replace(
            explanation,
            matched_overrides=tuple(
                name for name in explanation.matched_overrides if name not in chat_set
            ),
        )

    def _clear(self, method: str) -> AdminResult:
        method = method.strip()
        if method not in load_chat_overrides(self._settings.data_dir):
            return AdminResult(
                self._msg(
                    "admin_policy_not_chat_set",
                    method=method,
                    explanation=self._explain(method),
                )
            )
        save_chat_override(self._settings.data_dir, method, None)
        self._permissions.settings.method_overrides.pop(method, None)
        log.warning("admin.policy_reset", method=method)
        return AdminResult(
            self._msg(
                "admin_policy_reset_done",
                method=method,
                decision=self._permissions.explain(method).decision.value,
            ),
            changed=True,
        )

    def _explain(self, method: str) -> str:
        explanation = self._permissions.explain(method)
        lines = [
            f"`{method}`",
            self._msg("admin_policy_explain_risk", risk=explanation.risk.value),
            self._msg("admin_policy_explain_decision", decision=explanation.decision.value),
        ]
        if explanation.matched_overrides:
            lines.append(
                self._msg(
                    "admin_policy_explain_set_by",
                    rules=", ".join(explanation.matched_overrides),
                )
            )
        lines.append(self._effect_line(explanation.decision))
        return "\n".join(lines)

    def _policy_overview(self) -> str:
        settings = self._permissions.settings
        lines = [self._msg("admin_policy_overview_title")]
        for tier in RiskTier:
            decision = settings.defaults.get(tier, PolicyDecision.DENY)
            lines.append(f"· {tier.value}: **{decision.value}**")
        if settings.read_only_mode:
            lines.append(self._msg("admin_policy_overview_readonly"))
        lines.append(
            self._msg(
                "admin_policy_overview_unattended",
                decision=settings.non_interactive_decision.value,
            )
        )

        chat_set = load_chat_overrides(self._settings.data_dir)
        if settings.method_overrides:
            lines.append(self._msg("admin_policy_overview_per_method"))
            for method, decision in sorted(settings.method_overrides.items()):
                mark = self._msg("admin_policy_overview_from_chat") if method in chat_set else ""
                lines.append(f"· `{method}`: **{decision.value}**{mark}")
        trigger = self._trigger()
        lines.append(self._msg("admin_policy_overview_footer", trigger=trigger))
        return "\n".join(lines)

    def _policy_usage(self, problem: str) -> str:
        return self._msg("admin_policy_usage", problem=problem, trigger=self._trigger())

    def _effect_line(self, decision: PolicyDecision) -> str:
        code = {
            PolicyDecision.ALLOW: "admin_policy_effect_allow",
            PolicyDecision.CONFIRM: "admin_policy_effect_confirm",
            PolicyDecision.DENY: "admin_policy_effect_deny",
        }[decision]
        return self._msg(code)

    def _is_unknown(self, method: str) -> bool:
        """Whether this looks like a method name nothing will ever match.

        An `allow` on a typo is the quiet failure this catches: the policy grows an
        entry, the operator believes the job is permitted, and the call it actually
        makes is still refused. Classification's own fail-safe is what gives it
        away — an unrecognised, write-shaped name lands in `destructive` with no
        table entry behind it.
        """
        from tgagent.security.permissions import (
            _ACCOUNT_SECURITY_METHODS,
            _DESTRUCTIVE_METHODS,
            _EXTERNALLY_VISIBLE_METHODS,
            _READ_ONLY_METHODS,
            _REVERSIBLE_METHODS,
            canonical_method_key,
            normalise_method,
        )

        _, key = canonical_method_key(method)
        _, bare = normalise_method(method)
        known = (
            _ACCOUNT_SECURITY_METHODS
            | _DESTRUCTIVE_METHODS
            | _EXTERNALLY_VISIBLE_METHODS
            | _REVERSIBLE_METHODS
            | _READ_ONLY_METHODS
        )
        return key not in known and bare not in known and classify(method) is RiskTier.DESTRUCTIVE

    # ------------------------------------------------------------------ llm ---
    def llm(self, argument: str) -> AdminResult:
        """Handle ``llm``, ``llm <field> <value>``, ``llm reset <field>``."""
        words = argument.split(maxsplit=1)
        if not words:
            return AdminResult(self._llm_overview())

        head = words[0].casefold().replace("-", "_")
        rest = words[1].strip() if len(words) > 1 else ""

        if head in ("reset", "clear", "unset", "remove"):
            field = _LLM_FIELDS.get(rest.split()[0].casefold()) if rest else None
            if field is None:
                return AdminResult(self._llm_usage(self._msg("admin_llm_specify_reset")))
            save_local_override(self._settings.data_dir, field, None)
            self._reload_llm()
            return AdminResult(self._msg("admin_llm_reset_done", field=field), changed=True)

        key = _LLM_FIELDS.get(head)
        if key is None:
            return AdminResult(self._llm_usage(self._msg("admin_llm_unknown_setting", head=head)))
        if not rest:
            return AdminResult(self._llm_usage(self._msg("admin_llm_specify_value", head=head)))

        value = rest.split()[0] if key != "llm.model" else rest
        if key == "llm.base_url" and not value.lower().startswith(("http://", "https://")):
            return AdminResult(self._msg("admin_llm_invalid_url", value=value))

        save_local_override(self._settings.data_dir, key, value)
        self._apply_llm(key, value)
        self._reload_llm()
        secret = key in SECRET_KEYS
        shown = mask(value) if secret else f"`{value}`"
        log.warning("admin.llm_changed", key=key, secret=secret)

        message = [self._msg("admin_llm_changed", field=key.split(".")[1], shown=shown)]
        if secret:
            message.append(self._msg("admin_llm_secret_deleted"))
        if key == "llm.base_url":
            message.append(self._msg("admin_llm_baseurl_warning"))
        return AdminResult("\n".join(message), changed=True, contained_secret=secret)

    def _apply_llm(self, key: str, value: str) -> None:
        from pydantic import SecretStr

        from tgagent.observability.redaction import secret_registry

        field = key.split(".", 1)[1]
        if key in SECRET_KEYS:
            secret_registry.register(value)
            setattr(self._settings.llm, field, SecretStr(value))
        else:
            setattr(self._settings.llm, field, value)

    def _reload_llm(self) -> None:
        if self._on_llm_changed is not None:
            self._on_llm_changed()

    def _llm_overview(self) -> str:
        llm = self._settings.llm
        key = llm.api_key.get_secret_value() if llm.api_key else ""
        lines = [
            self._msg("admin_llm_overview_title"),
            self._msg("admin_llm_overview_provider", provider=llm.provider),
            self._msg("admin_llm_overview_model", model=llm.model),
            self._msg(
                "admin_llm_overview_api_key",
                shown=mask(key) if key else self._msg("admin_llm_overview_not_set"),
            ),
            self._msg(
                "admin_llm_overview_base_url",
                shown=llm.base_url or self._msg("admin_llm_overview_provider_default"),
            ),
        ]
        if overridden := describe_local_overrides(self._settings.data_dir):
            lines.append(
                self._msg(
                    "admin_llm_overview_chat_overrides",
                    keys=", ".join(sorted(overridden)),
                )
            )
        lines.append(self._msg("admin_llm_overview_footer", trigger=self._trigger()))
        return "\n".join(lines)

    def _llm_usage(self, problem: str) -> str:
        return self._msg("admin_llm_usage", problem=problem, trigger=self._trigger())

    # -------------------------------------------------------------- plugins ---
    async def plugins(self, argument: str) -> AdminResult:
        """Handle ``plugin``, ``plugin add|remove|on|off|set|info``.

        Async because installing one clones a repository. Owner-only for the same
        reason as everything else here, and more so: a plugin is code that will
        run with this account's credentials.
        """
        from tgagent.plugins import PluginError, PluginState

        words = argument.split()
        state = PluginState(self._settings.data_dir)
        verb = words[0].casefold() if words else "list"
        rest = words[1:]

        try:
            if verb in ("", "list", "ls", "status"):
                return AdminResult(await self._plugin_list(state))
            if verb in ("add", "install"):
                return await self._plugin_add(state, rest)
            if verb in ("remove", "rm", "uninstall", "delete"):
                return await self._plugin_remove(state, rest)
            if verb in ("on", "enable"):
                return await self._plugin_toggle(state, rest, enabled=True)
            if verb in ("off", "disable"):
                return await self._plugin_toggle(state, rest, enabled=False)
            if verb == "set":
                return await self._plugin_set(state, rest)
            if verb == "info":
                return AdminResult(await self._plugin_info(state, rest))
        except PluginError as exc:
            return AdminResult(f"\u274c {exc.user_message}")

        return AdminResult(self._plugin_usage(self._msg("admin_plugins_unknown_verb", verb=verb)))

    async def _plugin_list(self, state: Any) -> str:
        from tgagent.plugins import load_plugins

        _tools, report = load_plugins(self._settings)
        if not report:
            return self._msg("admin_plugins_none")

        trigger = self._trigger()
        lines = [self._msg("admin_plugins_title")]
        for entry in report:
            manifest, record = entry.manifest, entry.installed
            mark = "\u2705" if entry.ok else ("\u23f8" if not record.enabled else "\u26a0\ufe0f")
            origin = self._msg("admin_plugins_builtin") if record.builtin else record.source
            lines.append(f"{mark} **{manifest.name}** `{manifest.version}` \u00b7 {origin}")
            lines.append(f"   {manifest.description}")
            if entry.ok:
                tools = ", ".join(f"`{tool.name}`" for tool in entry.tools)
                lines.append(self._msg("admin_plugins_tools_prefix", tools=tools))
            else:
                lines.append(f"   _{entry.error}_")
        lines.append(self._msg("admin_plugins_footer", trigger=trigger))
        return "\n".join(lines)

    async def _plugin_add(self, state: Any, words: list[str]) -> AdminResult:
        from tgagent.plugins import install

        if not self._settings.plugins.allow_install:
            return AdminResult(self._msg("admin_plugins_install_disabled"))
        if not words:
            return AdminResult(self._plugin_usage(self._msg("admin_plugins_need_url")))

        settings = self._settings.plugins
        outcome = await install(
            words[0],
            state=state,
            trusted_hosts=settings.trusted_hosts,
            max_installed=settings.max_installed,
            ref=words[1] if len(words) > 1 else "",
            allow_install=settings.allow_install,
        )
        report = self._reload_plugins()
        loaded = next((e for e in report if e.manifest.name == outcome.manifest.name), None)

        replaced = self._msg("admin_plugins_replaced") if outcome.replaced else ""
        lines = [
            self._msg(
                "admin_plugins_installed",
                name=outcome.manifest.name,
                version=outcome.manifest.version,
                replaced=replaced,
            ),
            f"   {outcome.manifest.description}",
            self._msg("admin_plugins_commit", ref=outcome.record.ref[:12] or "unknown"),
        ]
        if loaded is not None and loaded.ok:
            tools = ", ".join(f"`{t.name}`" for t in loaded.tools)
            lines.append(self._msg("admin_plugins_tools_prefix", tools=tools))
            lines.append(self._msg("admin_plugins_available_now"))
        elif loaded is not None:
            lines.append(self._msg("admin_plugins_not_loaded", error=loaded.error))
        lines.append(self._msg("admin_plugins_trust_warning"))
        return AdminResult("\n".join(lines), changed=True)

    async def _plugin_remove(self, state: Any, words: list[str]) -> AdminResult:
        from tgagent.plugins import remove

        if not words:
            return AdminResult(self._plugin_usage(self._msg("admin_plugins_which_plugin")))
        name = words[0]
        deleted = remove(name, state=state)
        self._reload_plugins()
        if deleted:
            return AdminResult(self._msg("admin_plugins_removed", name=name), changed=True)
        return AdminResult(
            self._msg("admin_plugins_builtin_off", name=name, trigger=self._trigger()),
            changed=True,
        )

    async def _plugin_toggle(self, state: Any, words: list[str], *, enabled: bool) -> AdminResult:
        from tgagent.plugins import ensure_record

        if not words:
            return AdminResult(self._plugin_usage(self._msg("admin_plugins_which_plugin")))
        name = words[0]
        # A built-in with no row yet is "default", not "missing".
        ensure_record(state, name, settings=self._settings)
        state.set_enabled(name, enabled)
        report = self._reload_plugins()
        entry = next((e for e in report if e.manifest.name == name), None)

        if not enabled:
            return AdminResult(self._msg("admin_plugins_disabled", name=name), changed=True)
        if entry is not None and entry.ok:
            tools = ", ".join(f"`{t.name}`" for t in entry.tools)
            return AdminResult(
                self._msg("admin_plugins_enabled_ok", name=name, tools=tools),
                changed=True,
            )
        detail = entry.error if entry is not None else self._msg("admin_plugins_not_installed")
        return AdminResult(
            self._msg("admin_plugins_enabled_fail", name=name, detail=detail),
            changed=True,
        )

    async def _plugin_set(self, state: Any, words: list[str]) -> AdminResult:
        from tgagent.plugins import ensure_record

        if len(words) < 3:
            return AdminResult(
                self._plugin_usage(self._msg("admin_plugins_set_usage", trigger=self._trigger()))
            )
        name, key, value = words[0], words[1], " ".join(words[2:])
        ensure_record(state, name, settings=self._settings)
        state.set_config(name, {key: _coerce(value)})
        self._reload_plugins()

        secret = any(hint in key.lower() for hint in ("key", "token", "secret", "password"))
        shown = mask(value) if secret else f"`{value}`"
        message = [self._msg("admin_plugins_set_done", name=name, key=key, shown=shown)]
        if secret:
            message.append(self._msg("admin_llm_secret_deleted"))
        return AdminResult("\n".join(message), changed=True, contained_secret=secret)

    async def _plugin_info(self, state: Any, words: list[str]) -> str:
        from tgagent.plugins import load_plugins, missing_requirements

        if not words:
            return self._plugin_usage(self._msg("admin_plugins_which_plugin"))
        name = words[0]
        _tools, report = load_plugins(self._settings)
        entry = next((e for e in report if e.manifest.name == name), None)
        if entry is None:
            return self._msg("admin_plugins_info_missing", name=name, trigger=self._trigger())

        manifest, record = entry.manifest, entry.installed
        origin = self._msg("admin_plugins_builtin") if record.builtin else record.source
        enabled_text = (
            self._msg("admin_plugins_info_yes")
            if record.enabled
            else self._msg("admin_plugins_info_no")
        )
        status_text = self._msg("admin_plugins_info_loaded") if entry.ok else entry.error
        lines = [
            f"**{manifest.name}** `{manifest.version}`",
            manifest.description or self._msg("admin_plugins_info_no_desc"),
            self._msg("admin_plugins_info_source", source=origin),
            self._msg("admin_plugins_info_enabled", value=enabled_text),
            self._msg("admin_plugins_info_status", status=status_text),
        ]
        if record.ref:
            lines.append(self._msg("admin_plugins_commit", ref=record.ref[:12]).strip())
        if manifest.tools:
            tools = ", ".join(f"`{t}`" for t in manifest.tools)
            lines.append(self._msg("admin_plugins_tools_prefix", tools=tools).strip())
        if manifest.requires:
            missing = missing_requirements(manifest)
            state_text = (
                self._msg("admin_plugins_info_all_present")
                if not missing
                else self._msg("admin_plugins_info_missing_reqs", missing=", ".join(missing))
            )
            lines.append(
                self._msg(
                    "admin_plugins_info_requires",
                    reqs=", ".join(manifest.requires),
                    state=state_text,
                )
            )
        if record.config:
            shown = {
                key: (mask(str(value)) if _is_secret(key) else value)
                for key, value in record.config.items()
            }
            lines.append(self._msg("admin_plugins_info_config", shown=shown))
        if manifest.homepage:
            lines.append(f"\u00b7 {manifest.homepage}")
        return "\n".join(lines)

    def _plugin_usage(self, problem: str) -> str:
        return self._msg("admin_plugins_usage", problem=problem, trigger=self._trigger())

    def _reload_plugins(self) -> list[Any]:
        """Rebuild the live tool list, and report what loading found.

        The hook's job is to update the registry in the running process; the
        report always comes from the loader. Reading the answer out of the hook's
        return value instead made an un-wired hook look like a failed plugin —
        "is on but not installed" about a plugin that was plainly installed.
        """
        from tgagent.plugins import load_plugins

        if self._on_plugins_changed is not None:
            self._on_plugins_changed()
        _tools, report = load_plugins(self._settings)
        return list(report)

    # --------------------------------------------------------------- shared ---
    def _trigger(self) -> str:
        return self._settings.control.trigger

    def describe_for_log(self) -> dict[str, Any]:
        """A snapshot for the audit trail. Never includes a secret."""
        return {
            "provider": self._settings.llm.provider,
            "model": self._settings.llm.model,
            "chat_policy": sorted(load_chat_overrides(self._settings.data_dir)),
            "chat_settings": sorted(load_local_overrides(self._settings.data_dir)),
            "policy_file": str(chat_policy_path(self._settings.data_dir)),
        }

    # -------------------------------------------------------------- persona ---
    def _require_personas(self) -> Any:
        if self._personas is None:
            raise ValueError(self._msg("admin_persona_unconfigured"))
        return self._personas

    async def create_persona(
        self,
        *,
        persona_id: str,
        name: str,
        role_description: str = "",
        style_rules: str = "",
        tone: str = "",
        conversation_language: str = "ru",
        activate: bool = False,
    ) -> AdminResult:
        """Create a new versioned persona (draft/preview by default)."""
        from datetime import UTC, datetime

        from tgagent.persona.models import PersonaProfile, PersonaStatus

        repo = self._require_personas()
        existing = await repo.get_latest_profile(persona_id, active_only=False)
        if existing is not None:
            return AdminResult(
                message=self._msg(
                    "admin_persona_exists",
                    persona_id=persona_id,
                    version=existing.version,
                ),
                changed=False,
                ok=False,
            )

        now = datetime.now(UTC)
        status = PersonaStatus.ACTIVE if activate else PersonaStatus.DRAFT
        profile = PersonaProfile(
            persona_id=persona_id,
            version=1,
            name=name,
            role_description=role_description,
            style_rules=style_rules,
            tone=tone,
            conversation_language=conversation_language,
            status=status,
            created_at=now,
            updated_at=now,
        )
        await repo.save_profile(profile)
        state_label = (
            self._msg("admin_persona_state_active")
            if status == PersonaStatus.ACTIVE
            else self._msg("admin_persona_state_draft")
        )
        return AdminResult(
            message=self._msg(
                "admin_persona_created",
                persona_id=persona_id,
                state_label=state_label,
            ),
            changed=True,
        )

    async def edit_persona(
        self,
        *,
        persona_id: str,
        name: str | None = None,
        role_description: str | None = None,
        style_rules: str | None = None,
        tone: str | None = None,
        conversation_language: str | None = None,
        activate: bool = False,
    ) -> AdminResult:
        """Create the next version of an existing persona."""
        from datetime import UTC, datetime

        from tgagent.persona.models import PersonaProfile, PersonaStatus

        repo = self._require_personas()
        latest = await repo.get_latest_profile(persona_id, active_only=False)
        if latest is None:
            return AdminResult(
                message=self._msg("admin_persona_not_found", persona_id=persona_id),
                changed=False,
                ok=False,
            )

        now = datetime.now(UTC)
        status = PersonaStatus.ACTIVE if activate else PersonaStatus.DRAFT
        next_profile = PersonaProfile(
            persona_id=persona_id,
            version=latest.version + 1,
            name=name if name is not None else latest.name,
            role_description=(
                role_description if role_description is not None else latest.role_description
            ),
            style_rules=style_rules if style_rules is not None else latest.style_rules,
            tone=tone if tone is not None else latest.tone,
            conversation_language=(
                conversation_language
                if conversation_language is not None
                else latest.conversation_language
            ),
            status=status,
            created_at=latest.created_at,
            updated_at=now,
        )
        await repo.save_profile(next_profile)
        state_label = (
            self._msg("admin_persona_state_active")
            if status == PersonaStatus.ACTIVE
            else self._msg("admin_persona_state_draft")
        )
        return AdminResult(
            message=self._msg(
                "admin_persona_updated",
                persona_id=persona_id,
                version=next_profile.version,
                state_label=state_label,
            ),
            changed=True,
        )

    async def assign_persona(
        self,
        *,
        scope_key: str,
        persona_id: str,
        persona_version: int | None = None,
        override_style: str | None = None,
        override_language: str | None = None,
    ) -> AdminResult:
        """Assign a persona (and optional scoped overrides) to a scope key."""
        from datetime import UTC, datetime

        from tgagent.persona.models import PersonaAssignment

        repo = self._require_personas()
        target = await repo.get_latest_profile(persona_id, active_only=False)
        if target is None:
            return AdminResult(
                message=self._msg("admin_persona_not_found", persona_id=persona_id),
                changed=False,
                ok=False,
            )
        assignment = PersonaAssignment(
            scope_key=scope_key,
            persona_id=persona_id,
            persona_version=persona_version,
            override_style=override_style,
            override_language=override_language,
            assigned_at=datetime.now(UTC),
        )
        await repo.assign(assignment)
        return AdminResult(
            message=self._msg(
                "admin_persona_assigned",
                persona_id=persona_id,
                scope_key=scope_key,
            ),
            changed=True,
        )

    async def reset_persona(self, *, scope_key: str) -> AdminResult:
        """Remove a persona assignment for a scope key."""
        repo = self._require_personas()
        removed = await repo.remove_assignment(scope_key)
        if not removed:
            return AdminResult(
                message=self._msg("admin_persona_assignment_missing", scope_key=scope_key),
                changed=False,
            )
        return AdminResult(
            message=self._msg("admin_persona_assignment_reset", scope_key=scope_key),
            changed=True,
        )

    async def add_persona_example(
        self,
        *,
        example_id: str,
        persona_id: str,
        scope_key: str,
        user_input: str,
        assistant_reply: str,
        source: str = "owner_authored",
        consent_ref: str | None = None,
    ) -> AdminResult:
        """Add an owner-authored or explicitly permitted example scoped to persona & scope."""
        from datetime import UTC, datetime

        from tgagent.persona.models import ExampleSource, PersonaExample

        repo = self._require_personas()
        example = PersonaExample(
            example_id=example_id,
            persona_id=persona_id,
            scope_key=scope_key,
            user_input=user_input,
            assistant_reply=assistant_reply,
            source=ExampleSource(source),
            consent_ref=consent_ref,
            created_at=datetime.now(UTC),
        )
        await repo.add_example(example)
        return AdminResult(
            message=self._msg(
                "admin_persona_example_added",
                example_id=example_id,
                persona_id=persona_id,
                scope_key=scope_key,
            ),
            changed=True,
        )

    async def remove_persona_example(self, *, example_id: str) -> AdminResult:
        """Remove an authorized persona example by id."""
        repo = self._require_personas()
        removed = await repo.remove_example(example_id)
        if not removed:
            return AdminResult(
                message=self._msg("admin_persona_example_missing", example_id=example_id),
                changed=False,
            )
        return AdminResult(
            message=self._msg("admin_persona_example_removed", example_id=example_id),
            changed=True,
        )

    async def inspect_persona(self, *, persona_id: str) -> AdminResult:
        """Return a localized summary of the latest version of a persona."""
        repo = self._require_personas()
        profile = await repo.get_latest_profile(persona_id, active_only=False)
        if profile is None:
            return AdminResult(
                message=self._msg("admin_persona_not_found", persona_id=persona_id),
                changed=False,
                ok=False,
            )
        return AdminResult(
            message=self._msg(
                "admin_persona_inspect",
                persona_id=profile.persona_id,
                version=profile.version,
                status=profile.status.value,
                name=profile.name,
                language=profile.conversation_language,
                tone=profile.tone or "—",
            ),
            changed=False,
        )


__all__ = ["AdminResult", "RuntimeAdmin"]


def _is_secret(key: str) -> bool:
    return any(hint in key.lower() for hint in ("key", "token", "secret", "password"))


def _coerce(value: str) -> Any:
    """Turn a chat-typed value into the obvious type.

    `max_megabytes 50` should store 50, not "50" — a plugin reading its own
    config should not have to guess whether the operator typed it or the manifest
    declared it.
    """
    text = value.strip()
    if text.lower() in ("true", "yes", "on"):
        return True
    if text.lower() in ("false", "no", "off"):
        return False
    try:
        return int(text)
    except ValueError:
        pass
    try:
        return float(text)
    except ValueError:
        return text
