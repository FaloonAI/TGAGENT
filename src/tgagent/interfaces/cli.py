"""Command-line interface.

The CLI is a *consumer* of :class:`~tgagent.agent.runtime.AgentRuntime`, not a
part of it: it subscribes to events and renders them, and supplies a confirmation
provider that prompts on the terminal. A web UI or an HTTP API would implement
the same two things and reuse everything else unchanged.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import selectors
import signal
import sys
from contextvars import ContextVar
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any

import typer
from rich.console import Console
from rich.markdown import Markdown
from rich.panel import Panel
from rich.prompt import Confirm, Prompt
from rich.table import Table

from tgagent.__about__ import __version__
from tgagent.agent.events import AgentEvent, EventKind
from tgagent.app import Application
from tgagent.config.settings import Settings, load_settings, normalize_account_id
from tgagent.errors import TgAgentError
from tgagent.interfaces.admin import RuntimeAdmin
from tgagent.interfaces.admin_i18n import (
    DEFAULT_ADMIN_LOCALE,
    AdminLocale,
    localize,
    normalize_admin_locale,
)
from tgagent.interfaces.autoreply import (
    STOPPED_BY_OPERATOR,
    AutoReplyWatcher,
    describe_watch,
)
from tgagent.interfaces.telegram_control import TelegramControlBridge
from tgagent.risk import RiskTier
from tgagent.security.confirm import (
    AutoApproveConfirmation,
    CallbackConfirmation,
    ConfirmationOutcome,
    ConfirmationRequest,
)
from tgagent.security.permissions import PermissionEngine
from tgagent.storage.models import ScheduledTask, ScheduleKind
from tgagent.telegram.auth import LoginFlow
from tgagent.telegram.client import TelegramClientManager

console = Console()
err_console = Console(stderr=True)

app = typer.Typer(
    name="tgagent",
    help="An autonomous AI agent that operates your Telegram account over MTProto.",
    no_args_is_help=True,
    add_completion=False,
)
tasks_app = typer.Typer(help="Manage scheduled tasks.", no_args_is_help=True)
config_app = typer.Typer(help="Inspect configuration and policy.", no_args_is_help=True)
autoreply_app = typer.Typer(
    help="Inspect and stop chats being answered automatically.", no_args_is_help=True
)
app.add_typer(tasks_app, name="tasks")
app.add_typer(config_app, name="config")
plugins_app = typer.Typer(help="Extra tools: install, inspect, switch off.", no_args_is_help=True)
accounts_app = typer.Typer(help="Manage isolated Telegram account profiles.", no_args_is_help=True)
storage_app = typer.Typer(
    help="Export, import, and roll back storage snapshots.", no_args_is_help=True
)
app.add_typer(autoreply_app, name="autoreply")
app.add_typer(plugins_app, name="plugins")
app.add_typer(accounts_app, name="accounts")
app.add_typer(storage_app, name="storage")


_ACTIVE_ACCOUNT_VAR: ContextVar[str | None] = ContextVar("_ACTIVE_ACCOUNT_VAR", default=None)


def _load_cli_settings() -> Settings:
    account = _ACTIVE_ACCOUNT_VAR.get()
    if account is not None:
        return load_settings(active_account=account)
    return load_settings()


@app.callback()
def _main_options(
    ctx: typer.Context,
    account: Annotated[
        str | None,
        typer.Option(
            "--account",
            envvar="TGAGENT_ACTIVE_ACCOUNT",
            help="Select isolated account profile.",
        ),
    ] = None,
) -> None:
    """Global options applied before any subcommand."""
    token = _ACTIVE_ACCOUNT_VAR.set(normalize_account_id(account) if account is not None else None)
    ctx.call_on_close(lambda: _ACTIVE_ACCOUNT_VAR.reset(token))


_RISK_STYLE = {
    RiskTier.READ_ONLY: "green",
    RiskTier.REVERSIBLE: "cyan",
    RiskTier.EXTERNALLY_VISIBLE: "yellow",
    RiskTier.DESTRUCTIVE: "red",
    RiskTier.ACCOUNT_SECURITY: "bold red",
}


# --------------------------------------------------------------- plumbing ----
def _build_watcher(application: Application, settings: Settings) -> AutoReplyWatcher | None:
    """The autoreply watcher, or ``None`` where the deployment has it switched off.

    ``None`` rather than a disabled watcher so that the bridge's own checks are a
    single ``is None``, and so a deployment that never turns this on carries none
    of it at runtime.
    """
    if not settings.autoreply.enabled:
        return None
    return AutoReplyWatcher(application.storage.watches, settings.autoreply)


def _cli_locale(settings: Settings | None = None) -> AdminLocale:
    """Resolve the active CLI admin locale (`ru` default, `en` opt-in)."""
    if settings is not None:
        return normalize_admin_locale(settings.admin.locale)
    raw = os.environ.get("TGAGENT_ADMIN__LOCALE")
    if raw:
        try:
            return normalize_admin_locale(raw)
        except ValueError:
            return DEFAULT_ADMIN_LOCALE
    return DEFAULT_ADMIN_LOCALE


def _build_admin(application: Application, settings: Settings) -> RuntimeAdmin:
    """The policy and model surface the owner drives from a chat.

    Given the live permission engine and settings, so a change takes effect in this
    process rather than only in a file waiting for a restart.
    """
    return RuntimeAdmin(
        settings,
        application.permissions,
        locale=settings.admin.locale,
        on_llm_changed=application.reload_llm,
        on_plugins_changed=application.reload_plugins,
    )


def _run(coro: Any, *, locale: AdminLocale | None = None, use_selector_loop: bool = False) -> Any:
    """Run a coroutine, turning project errors into clean CLI failures."""
    loc = locale if locale is not None else _cli_locale()
    try:
        if sys.platform == "win32" and (
            use_selector_loop
            or os.environ.get("TGAGENT_STORAGE__BACKEND", "").strip().lower() == "postgres"
        ):
            with asyncio.Runner(
                loop_factory=lambda: asyncio.SelectorEventLoop(selectors.SelectSelector())
            ) as runner:
                return runner.run(coro)
        return asyncio.run(coro)
    except KeyboardInterrupt:
        err_console.print(f"\n{localize('cli_cancelled', loc)}")
        raise typer.Exit(130) from None
    except TgAgentError as exc:
        err_console.print(localize("cli_error_prefix", loc, message=exc.user_message))
        raise typer.Exit(1) from None


async def _ask_on_terminal(
    request: ConfirmationRequest, *, locale: AdminLocale = DEFAULT_ADMIN_LOCALE
) -> ConfirmationOutcome:
    """Prompt for confirmation without blocking the event loop."""
    style = _RISK_STYLE.get(request.risk, "yellow")

    def prompt() -> ConfirmationOutcome:
        console.print(
            Panel(
                request.render(),
                title=f"[{style}]{localize('cli_confirm_title', locale)}[/{style}]",
                border_style=style,
            )
        )
        approved = Confirm.ask(localize("cli_confirm_allow", locale), default=False)
        if not approved:
            return ConfirmationOutcome(
                approved=False, reason=localize("cli_confirm_declined", locale)
            )
        remember = False
        if request.risk is not RiskTier.DESTRUCTIVE:
            remember = Confirm.ask(
                localize("cli_confirm_remember", locale, method=request.method),
                default=False,
            )
        return ConfirmationOutcome(
            approved=True,
            reason=localize("cli_confirm_approved", locale),
            remember=remember,
        )

    return await asyncio.to_thread(prompt)


def _terminal_confirmations(settings: Settings) -> CallbackConfirmation:
    loc = _cli_locale(settings)
    return CallbackConfirmation(
        lambda request: _ask_on_terminal(request, locale=loc),
        timeout=settings.permissions.confirmation_timeout,
    )


class _Renderer:
    """Turns runtime events into terminal output."""

    def __init__(self, *, verbose: bool, stream: bool) -> None:
        self.verbose = verbose
        self.stream = stream
        self._streaming = False

    def __call__(self, event: AgentEvent) -> None:
        if event.kind is EventKind.TEXT_DELTA and self.stream:
            self._streaming = True
            console.print(event.text, end="", markup=False, highlight=False)
            return

        if self._streaming and event.kind is not EventKind.TEXT_DELTA:
            console.print()
            self._streaming = False

        if event.kind is EventKind.TOOL_CALL_STARTED:
            tool = event.data.get("tool", "?")
            detail = ""
            if self.verbose:
                arguments = json.dumps(event.data.get("arguments", {}), default=str)
                detail = f" {arguments[:160]}"
            console.print(f"[dim]→ {tool}{detail}[/dim]")
        elif event.kind is EventKind.TOOL_CALL_FINISHED:
            ok = event.data.get("ok", True)
            mark, style = ("✓", "dim green") if ok else ("✗", "red")
            console.print(
                f"[{style}]  {mark} {event.data.get('tool')} "
                f"({event.data.get('duration_ms', 0):.0f}ms)[/{style}]"
            )
        elif event.kind is EventKind.CONTEXT_COMPACTED:
            console.print(f"[dim yellow]⟳ {event.text}[/dim yellow]")
        elif event.kind is EventKind.WARNING:
            console.print(f"[yellow]! {event.text}[/yellow]")
        elif event.kind is EventKind.ERROR:
            console.print(f"[red]! {event.text}[/red]")
        elif event.kind is EventKind.ASSISTANT_MESSAGE and not self.stream:
            console.print(Markdown(event.text))


# ------------------------------------------------------------------ auth ----
@app.command()
def login(
    phone: Annotated[str | None, typer.Option(help="Phone number in E.164 format.")] = None,
) -> None:
    """Sign in to Telegram and store an authorised session."""

    async def main() -> None:
        settings = load_settings()
        loc = _cli_locale(settings)
        settings.require_telegram()
        settings.ensure_directories()

        manager = TelegramClientManager(settings.telegram, settings.session_path)
        flow = LoginFlow(
            manager,
            phone=phone or settings.telegram.phone,
            request_phone=lambda: asyncio.to_thread(Prompt.ask, localize("cli_login_phone", loc)),
            request_code=lambda: asyncio.to_thread(Prompt.ask, localize("cli_login_code", loc)),
            request_password=lambda: asyncio.to_thread(
                Prompt.ask, localize("cli_login_password", loc), password=True
            ),
        )
        try:
            result = await flow.run()
        finally:
            await manager.stop()

        if result.was_already_authorized:
            console.print(localize("cli_login_already", loc))
        else:
            console.print(localize("cli_login_success", loc))
        console.print(f"  Account : {result.first_name or ''} (id {result.user_id})")
        if result.username:
            console.print(f"  Username: @{result.username}")
        console.print(f"  Session : {result.session_path}")
        console.print(localize("cli_login_session_note", loc))

    _run(main())


@app.command()
def logout() -> None:
    """Revoke the Telegram session and delete the local session file."""

    async def main() -> None:
        settings = load_settings()
        loc = _cli_locale(settings)
        settings.require_telegram()
        manager = TelegramClientManager(settings.telegram, settings.session_path)
        flow = LoginFlow(manager, phone=settings.telegram.phone)
        revoked = await flow.logout()
        console.print(
            localize("cli_logout_revoked", loc) if revoked else localize("cli_logout_local", loc)
        )

    _run(main())


@app.command()
def whoami() -> None:
    """Show which account is signed in."""

    async def main() -> None:
        settings = load_settings()
        loc = _cli_locale(settings)
        application = Application(settings)
        try:
            await application.start(connect_telegram=True)
            account = application.account or {}
            console.print(
                localize("cli_whoami_signed_in", loc, name=account.get("first_name", "")).rstrip()
            )
            for key in ("id", "username", "phone", "premium"):
                if key in account:
                    console.print(f"  {key}: {account[key]}")
        finally:
            await application.stop()

    _run(main())


# ------------------------------------------------------------------- run ----
@app.command()
def run(
    prompt: Annotated[str, typer.Argument(help="What you want the agent to do.")],
    conversation: Annotated[
        str | None, typer.Option("--conversation", "-c", help="Continue a conversation by id.")
    ] = None,
    verbose: Annotated[bool, typer.Option("--verbose", "-v", help="Show tool arguments.")] = False,
    yes: Annotated[
        bool,
        typer.Option(
            "--yes",
            "-y",
            help="Approve every confirmation automatically. Dangerous — the policy "
            "file is then your only protection.",
        ),
    ] = False,
    read_only: Annotated[
        bool, typer.Option("--read-only", help="Block every write operation for this run.")
    ] = False,
) -> None:
    """Run a single request and print the answer."""

    async def main() -> None:
        settings = load_settings()
        if read_only:
            settings.permissions.read_only_mode = True

        confirmations = AutoApproveConfirmation() if yes else _terminal_confirmations(settings)
        if yes:
            console.print(localize("cli_yes_warning", _cli_locale(settings)))

        application = Application(settings, confirmations=confirmations)
        try:
            await application.start(connect_telegram=True)
            runtime = application.build_runtime()
            renderer = _Renderer(verbose=verbose, stream=settings.llm.stream)
            result = await runtime.run(
                prompt, conversation_id=conversation, interactive=True, on_event=renderer
            )
            _print_result(result, settings.llm.stream)
        finally:
            await application.stop()

    _run(main())


@app.command()
def chat(
    conversation: Annotated[
        str | None, typer.Option("--conversation", "-c", help="Resume a conversation.")
    ] = None,
    verbose: Annotated[bool, typer.Option("--verbose", "-v")] = False,
) -> None:
    """Start an interactive session. Ctrl-C cancels a run; Ctrl-D exits."""

    async def main() -> None:
        settings = load_settings()
        loc = _cli_locale(settings)
        application = Application(settings, confirmations=_terminal_confirmations(settings))
        try:
            await application.start(connect_telegram=True)
            runtime = application.build_runtime()
            conversation_id = conversation

            account = application.account or {}
            console.print(
                Panel(
                    localize(
                        "cli_chat_banner",
                        loc,
                        version=__version__,
                        account=account.get("username") or account.get("id"),
                        tools=len(application.registry),
                        sandbox=application.sandbox.name if application.sandbox else "none",
                    ),
                    title=localize("cli_chat_title", loc),
                    border_style="cyan",
                )
            )

            while True:
                try:
                    prompt = await asyncio.to_thread(Prompt.ask, "\n[bold cyan]you[/bold cyan]")
                except (EOFError, KeyboardInterrupt):
                    console.print(localize("cli_chat_goodbye", loc))
                    return

                if not prompt.strip():
                    continue
                if prompt.strip().lower() in {"/exit", "/quit"}:
                    return

                renderer = _Renderer(verbose=verbose, stream=settings.llm.stream)
                cancel = asyncio.Event()
                task = asyncio.create_task(
                    runtime.run(
                        prompt,
                        conversation_id=conversation_id,
                        interactive=True,
                        on_event=renderer,
                        cancel=cancel,
                    )
                )
                try:
                    result = await task
                except KeyboardInterrupt:
                    cancel.set()
                    task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await task
                    console.print(localize("cli_cancelled", loc))
                    continue

                conversation_id = result.conversation_id
                _print_result(result, settings.llm.stream)
        finally:
            await application.stop()

    _run(main())


@app.command()
def listen(
    trigger: Annotated[
        str | None, typer.Option("--trigger", help="Override the trigger word.")
    ] = None,
    scheduler: Annotated[
        bool,
        typer.Option(
            "--scheduler/--no-scheduler",
            help="Also run scheduled tasks. On by default: a listener that accepts "
            '"every morning at 8" and then never runs it is a trap.',
        ),
    ] = True,
) -> None:
    """Take instructions from your Telegram chats instead of this terminal.

    In any chat, type `agent <instruction>`. The agent gets the instruction plus
    the chat it was typed in, and answers as a reply there. Confirmations are
    asked in the same chat: reply `yes` or `no`.

    Only your own outgoing messages count as commands unless
    `control.allowed_senders` says otherwise. See docs/telegram-control.md.
    """

    async def main() -> None:
        settings = load_settings()
        if trigger:
            settings.control.trigger = trigger

        application = Application(settings)
        # The bridge is built before start() because its confirmation provider has
        # to be the one the gateway captures when Telegram connects.
        bridge = TelegramControlBridge(
            application.telegram,
            application.build_runtime,
            settings.control,
            audit=application.storage.audit,
            confirmation_timeout=settings.permissions.confirmation_timeout,
            log_arguments=settings.logging.log_call_arguments,
            watcher=_build_watcher(application, settings),
            admin=_build_admin(application, settings),
            tasks=application.storage.tasks,
            scheduler_running=lambda: (
                application.scheduler is not None and application.scheduler.running
            ),
            permissions=application.permissions,
            scheduler=lambda: application.scheduler,
            locale=settings.admin.locale,
        )
        application.use_confirmations(bridge.confirmations)

        ready_path = _readiness_path(settings)
        stop = asyncio.Event()
        _install_stop_signals(asyncio.get_running_loop(), stop)
        failed = False
        try:
            await application.start(connect_telegram=True, start_scheduler=scheduler)
            await bridge.start()
            _write_readiness(ready_path)
            account = application.account or {}
            enabled_tasks = len(await application.storage.tasks.list_all(enabled_only=True))
            console.print(
                Panel(
                    f"Listening as {account.get('username') or account.get('id')}.\n"
                    f"Type [bold]{settings.control.trigger} <instruction>[/bold] in any chat.\n"
                    f"[dim]{settings.control.trigger} stop · "
                    f"{settings.control.trigger} reset · "
                    f"{settings.control.trigger} help[/dim]\n\n"
                    f"Commands are accepted from: "
                    f"{'your own messages' if settings.control.respond_to_self else 'nobody'}"
                    + (
                        f", {', '.join(settings.control.allowed_senders)}"
                        if settings.control.allowed_senders
                        else ""
                    )
                    + (
                        "\n\n[yellow]Automatic replies are ON[/yellow] — ask me to answer "
                        "someone and I will, as you.\n"
                        f"[dim]{settings.control.trigger} watches · "
                        f"{settings.control.trigger} unwatch[/dim]"
                        if settings.autoreply.enabled
                        else ""
                    )
                    + (
                        f"\n\n[green]Scheduler running[/green] — {enabled_tasks} enabled "
                        f"task(s) will fire on time."
                        if application.scheduler is not None and application.scheduler.running
                        else "\n\n[yellow]Scheduler is OFF[/yellow] — anything scheduled from a "
                        "chat is saved but never runs. Drop --no-scheduler to change that."
                    )
                    + "\nPress Ctrl-C to stop.",
                    title="Telegram control",
                    border_style="cyan",
                )
            )
            # Whichever comes first: a deliberate stop, or the connection being
            # declared unrecoverable. Waiting only on the bridge is how a listener
            # that can no longer hear anything stays up looking healthy — the
            # process must end so a supervisor can replace it.
            stopped = asyncio.create_task(bridge.wait_closed())
            broken = asyncio.create_task(application.telegram.failed.wait())
            signaled = asyncio.create_task(stop.wait())
            with contextlib.suppress(KeyboardInterrupt):
                await asyncio.wait({stopped, broken, signaled}, return_when=asyncio.FIRST_COMPLETED)
            for task in (stopped, broken, signaled):
                task.cancel()
            if broken.done() and not broken.cancelled():
                err_console.print(
                    "[red]The Telegram connection could not be recovered.[/red] Exiting so "
                    "the service manager restarts a working one."
                )
                failed = True
        finally:
            _remove_readiness(ready_path)
            console.print("[dim]Shutting down…[/dim]")
            await bridge.stop()
            await application.stop()
        if failed:
            raise typer.Exit(1)

    _run(main())


def _resolve_web_dist_dir(settings: Settings) -> Path | None:
    """Resolve the built Web UI dist directory if present."""
    if settings.admin_api.web_dist_dir is not None:
        return settings.admin_api.web_dist_dir
    candidates = [
        Path(__file__).resolve().parents[3] / "web" / "dist",
        Path("/opt/tgagent/web/dist"),
    ]
    for candidate in candidates:
        if candidate.is_dir():
            return candidate
    return None


def _build_admin_api_server(
    application: Application,
    settings: Settings,
    *,
    stop_event: asyncio.Event,
    host: str | None = None,
    port: int | None = None,
) -> tuple[Any, Any]:
    """Build the AdminAPIServer and AdminRunManager for ``tgagent serve``."""
    import secrets

    from tgagent.interfaces.admin_api import (
        AdminAPIConfig,
        AdminAPIContext,
        AdminAPIServer,
        AdminApprovalStore,
        AdminCredential,
    )
    from tgagent.interfaces.admin_runs import AdminRunManager

    cfg_host = host or settings.admin_api.host
    cfg_port = settings.admin_api.port if port is None else port
    config = AdminAPIConfig(
        host=cfg_host,
        port=cfg_port,
        allowed_origins=tuple(settings.admin_api.allowed_origins),
        allow_remote=settings.admin_api.allow_remote,
        tls_enabled=settings.admin_api.tls_enabled,
        tls_cert_file=settings.admin_api.tls_cert_file,
        tls_key_file=settings.admin_api.tls_key_file,
        web_dist_dir=_resolve_web_dist_dir(settings),
        default_locale=settings.admin.locale,
    )
    credentials: list[AdminCredential] = []
    if settings.admin_api.bearer_token is not None:
        tok = settings.admin_api.bearer_token.get_secret_value().strip()
        if tok:
            credentials.append(
                AdminCredential(
                    token=tok,
                    actor_id="owner",
                    role="owner",
                    locale=settings.admin.locale,
                )
            )
    if settings.admin_api.operator_token is not None:
        tok = settings.admin_api.operator_token.get_secret_value().strip()
        if tok:
            credentials.append(
                AdminCredential(
                    token=tok,
                    actor_id="operator",
                    role="operator",
                    locale=settings.admin.locale,
                )
            )
    if settings.admin_api.viewer_token is not None:
        tok = settings.admin_api.viewer_token.get_secret_value().strip()
        if tok:
            credentials.append(
                AdminCredential(
                    token=tok,
                    actor_id="viewer",
                    role="viewer",
                    locale=settings.admin.locale,
                )
            )
    if not credentials:
        ephemeral = secrets.token_urlsafe(24)
        credentials.append(
            AdminCredential(
                token=ephemeral,
                actor_id="owner",
                role="owner",
                locale=settings.admin.locale,
            )
        )

    approvals = AdminApprovalStore()
    run_manager = AdminRunManager(
        runtime_factory=lambda provider, _acct: application.build_runtime(confirmations=provider),
        approvals=approvals,
    )

    async def _stop_callback(_actor_id: str) -> dict[str, Any]:
        stop_event.set()
        return {"halted": True}

    context = AdminAPIContext(
        storage=application.storage,
        settings=settings,
        admin=_build_admin(application, settings),
        permissions=application.permissions,
        approvals=approvals,
        run_manager=run_manager,
        status_provider=lambda: {
            "mode": "live" if application.telegram_connected else "offline",
            "connected": application.telegram_connected,
            "components": [
                {
                    "name": "telegram",
                    "status": "ok" if application.telegram_connected else "offline",
                },
                {
                    "name": "scheduler",
                    "status": "ok"
                    if application.scheduler is not None and application.scheduler.running
                    else "offline",
                },
            ],
        },
        stop_callback=_stop_callback,
        runtime_locale=settings.admin.locale,
    )
    server = AdminAPIServer(config, context, credentials=credentials)
    return server, run_manager


@app.command()
def serve(
    verbose: Annotated[bool, typer.Option("--verbose", "-v")] = False,
    admin_api: Annotated[
        bool | None,
        typer.Option("--admin-api/--no-admin-api", help="Run the Admin API and Web UI server."),
    ] = None,
    admin_host: Annotated[
        str | None,
        typer.Option("--admin-host", help="Bind host for the Admin API (default 127.0.0.1)."),
    ] = None,
    admin_port: Annotated[
        int | None,
        typer.Option("--admin-port", help="Bind port for the Admin API (default 8420)."),
    ] = None,
) -> None:
    """Run the scheduler in the foreground until interrupted.

    Scheduled runs are unattended: anything needing confirmation is decided by
    `permissions.non_interactive_decision` (deny, by default). If
    `control.enabled` is set, the Telegram control bridge runs alongside it, and
    chat-initiated runs *do* have someone to ask.
    """

    async def main() -> None:
        settings = load_settings()
        application = Application(settings)
        bridge: TelegramControlBridge | None = None
        if settings.control.enabled:
            bridge = TelegramControlBridge(
                application.telegram,
                application.build_runtime,
                settings.control,
                audit=application.storage.audit,
                confirmation_timeout=settings.permissions.confirmation_timeout,
                log_arguments=settings.logging.log_call_arguments,
                watcher=_build_watcher(application, settings),
                admin=_build_admin(application, settings),
                tasks=application.storage.tasks,
                scheduler_running=lambda: (
                    application.scheduler is not None and application.scheduler.running
                ),
                locale=settings.admin.locale,
            )
            application.use_confirmations(bridge.confirmations)

        ready_path = _readiness_path(settings)
        stop = asyncio.Event()
        _install_stop_signals(asyncio.get_running_loop(), stop)
        enable_admin_api = settings.admin_api.enabled if admin_api is None else admin_api
        admin_server: Any = None
        run_manager: Any = None
        if enable_admin_api:
            admin_server, run_manager = _build_admin_api_server(
                application,
                settings,
                stop_event=stop,
                host=admin_host,
                port=admin_port,
            )
        failed = False
        try:
            await application.start(connect_telegram=True, start_scheduler=True)
            if bridge is not None:
                await bridge.start()
            if admin_server is not None:
                await admin_server.start()
            _write_readiness(ready_path)
            enabled = await application.storage.tasks.list_all(enabled_only=True)
            console.print(
                f"[green]Scheduler running[/green] with {len(enabled)} enabled task(s). "
                f"Press Ctrl-C to stop."
            )
            if admin_server is not None:
                scheme = "https" if admin_server.config.tls_enabled else "http"
                console.print(
                    f"[green]Admin API listening[/green] at "
                    f"[bold]{scheme}://{admin_server.config.host}:{admin_server.bound_port}[/bold]"
                )
            if bridge is not None:
                console.print(
                    f"[green]Telegram control listening[/green] for "
                    f"[bold]{settings.control.trigger} …[/bold] in your chats."
                )
            if verbose:
                _print_tasks(enabled)
            waiters: set[asyncio.Task[Any]] = {asyncio.create_task(stop.wait())}
            broken_task: asyncio.Task[Any] | None = None
            if bridge is not None:
                broken_task = asyncio.create_task(application.telegram.failed.wait())
                waiters.add(asyncio.create_task(bridge.wait_closed()))
                waiters.add(broken_task)
            with contextlib.suppress(KeyboardInterrupt):
                await asyncio.wait(waiters, return_when=asyncio.FIRST_COMPLETED)
            for task in waiters:
                task.cancel()
            if broken_task is not None and broken_task.done() and not broken_task.cancelled():
                err_console.print(
                    "[red]The Telegram connection could not be recovered.[/red] Exiting so "
                    "the service manager restarts a working one."
                )
                failed = True
        finally:
            _remove_readiness(ready_path)
            console.print("[dim]Shutting down…[/dim]")
            if run_manager is not None:
                await run_manager.shutdown()
            if admin_server is not None:
                await admin_server.stop()
            if bridge is not None:
                await bridge.stop()
            await application.stop()
        if failed:
            raise typer.Exit(1)

    _run(main())


# ------------------------------------------------------------- autoreply ----
@autoreply_app.command("list")
def autoreply_list(
    all_watches: Annotated[
        bool, typer.Option("--all", help="Include watches that have already stopped.")
    ] = False,
) -> None:
    """Show which chats are being answered automatically.

    Works whether or not a listener is running, and without Telegram: the watches
    are rows in the database, so this is the answer to "is it still replying to
    anyone?" even from a second terminal.
    """

    async def main() -> None:
        settings = load_settings()
        loc = _cli_locale(settings)
        application = Application(settings)
        try:
            await application.start(connect_telegram=False)
            watches = await application.storage.watches.list_all(enabled_only=not all_watches)
            if not settings.autoreply.enabled:
                console.print(localize("cli_autoreply_disabled", loc))
            if not watches:
                console.print(localize("cli_autoreply_empty", loc))
                return

            now = datetime.now(UTC)
            table = Table(title=localize("cli_autoreply_table_title", loc))
            for column in ("Chat", "Replies", "Ends in", "Active", "Instruction"):
                table.add_column(column)
            for watch in watches:
                info = describe_watch(watch, now=now)
                left = info["minutes_left"]
                table.add_row(
                    info["chat"],
                    f"{watch.reply_count}/{watch.max_replies}",
                    f"{left} min" if left is not None else "-",
                    "[green]yes[/green]"
                    if info["active"]
                    else f"[dim]no — {watch.stopped_because or 'stopped'}[/dim]",
                    watch.instruction[:60] + ("…" if len(watch.instruction) > 60 else ""),
                )
            console.print(table)
        finally:
            await application.stop()

    _run(main())


@autoreply_app.command("stop")
def autoreply_stop(
    chat: Annotated[
        str | None,
        typer.Argument(help="Chat id to stop answering. Omit to stop every one of them."),
    ] = None,
) -> None:
    """Stop answering — the kill switch, from the terminal.

    Needs no model, no Telegram connection, and no running listener: a listener
    reads each watch from the database as messages arrive, so disabling the row
    stops it within a message.
    """

    async def main() -> None:
        settings = load_settings()
        loc = _cli_locale(settings)
        application = Application(settings)
        try:
            await application.start(connect_telegram=False)
            repository = application.storage.watches
            if chat is None:
                stopped = await repository.disable_all(reason=STOPPED_BY_OPERATOR)
                console.print(localize("cli_autoreply_stopped_all", loc, count=stopped))
                return

            try:
                chat_id = int(chat)
            except ValueError:
                err_console.print(localize("cli_autoreply_bad_chat_id", loc))
                raise typer.Exit(2) from None

            watch = await repository.for_chat(chat_id)
            if watch is None:
                console.print(localize("cli_autoreply_not_found", loc, chat_id=chat_id))
                return
            watch.enabled = False
            watch.stopped_because = STOPPED_BY_OPERATOR
            await repository.update(watch)
            console.print(
                localize(
                    "cli_autoreply_stopped_one",
                    loc,
                    target=watch.chat_title or chat_id,
                    count=watch.reply_count,
                )
            )
        finally:
            await application.stop()

    _run(main())


# --------------------------------------------------------------- plugins ----
@plugins_app.command("list")
def plugins_list() -> None:
    """What is installed, what is loading, and why anything is not."""

    async def main() -> None:
        from tgagent.plugins import load_plugins

        settings = load_settings()
        loc = _cli_locale(settings)
        _tools, report = load_plugins(settings)
        if not report:
            console.print(localize("cli_plugins_empty", loc))
            return

        table = Table(title=localize("cli_plugins_table_title", loc))
        for column in ("Name", "Version", "Source", "Status", "Tools"):
            table.add_column(column)
        for entry in report:
            manifest, record = entry.manifest, entry.installed
            if entry.ok:
                status = "[green]loaded[/green]"
            elif not record.enabled:
                status = "[dim]off[/dim]"
            else:
                status = f"[yellow]{entry.error}[/yellow]"
            table.add_row(
                manifest.name,
                manifest.version,
                "built in" if record.builtin else record.source,
                status,
                ", ".join(tool.name for tool in entry.tools) or ", ".join(manifest.tools),
            )
        console.print(table)
        console.print(localize("cli_plugins_trust_note", loc))

    _run(main())


@plugins_app.command("add")
def plugins_add(
    url: Annotated[str, typer.Argument(help="Git URL, or owner/repo on GitHub.")],
    ref: Annotated[str | None, typer.Option("--ref", help="Branch or tag to install.")] = None,
) -> None:
    """Install a plugin from a git repository."""

    async def main() -> None:
        from tgagent.plugins import PluginState, install

        settings = load_settings()
        loc = _cli_locale(settings)
        if not settings.plugins.allow_install:
            console.print(localize("cli_plugins_install_disabled", loc))
            raise typer.Exit(1)
        settings.ensure_directories()
        console.print(localize("cli_plugins_install_warning", loc))
        if not Confirm.ask(localize("cli_plugins_install_prompt", loc, url=url), default=False):
            console.print(localize("cli_plugins_left_alone", loc))
            return

        outcome = await install(
            url,
            state=PluginState(settings.data_dir),
            trusted_hosts=settings.plugins.trusted_hosts,
            max_installed=settings.plugins.max_installed,
            ref=ref or "",
            allow_install=settings.plugins.allow_install,
        )
        console.print(
            localize(
                "cli_plugins_installed",
                loc,
                name=outcome.manifest.name,
                version=outcome.manifest.version,
                ref=outcome.record.ref[:12] or "unknown",
            )
        )
        console.print(f"[dim]{outcome.manifest.description}[/dim]")
        console.print(localize("cli_plugins_enable_hint", loc, name=outcome.manifest.name))

    _run(main())


@plugins_app.command("remove")
def plugins_remove(
    name: Annotated[str, typer.Argument(help="The plugin's name.")],
) -> None:
    """Delete an installed plugin, or switch off a built-in one."""

    async def main() -> None:
        from tgagent.plugins import PluginState, remove

        settings = load_settings()
        loc = _cli_locale(settings)
        state = PluginState(settings.data_dir)
        if remove(name, state=state):
            console.print(localize("cli_plugins_removed", loc, name=name))
        else:
            console.print(localize("cli_plugins_builtin_off", loc, name=name))

    _run(main())


@plugins_app.command("toggle")
def plugins_toggle(
    name: Annotated[str, typer.Argument(help="The plugin's name.")],
    on: Annotated[bool, typer.Option("--on/--off", help="Switch it on or off.")] = True,
) -> None:
    """Switch a plugin on or off without deleting it."""

    async def main() -> None:
        from tgagent.plugins import PluginState, ensure_record

        settings = load_settings()
        loc = _cli_locale(settings)
        state = PluginState(settings.data_dir)
        ensure_record(state, name, settings=settings)
        state.set_enabled(name, on)
        console.print(localize("cli_plugins_toggled", loc, name=name, state="on" if on else "off"))

    _run(main())


@plugins_app.command("set")
def plugins_set(
    name: Annotated[str, typer.Argument(help="The plugin's name.")],
    key: Annotated[str, typer.Argument(help="Config key, e.g. api_key.")],
    value: Annotated[str, typer.Argument(help="The value.")],
) -> None:
    """Configure a plugin — an API key, a limit."""

    async def main() -> None:
        from tgagent.interfaces.admin import _coerce
        from tgagent.plugins import PluginState, ensure_record

        settings = load_settings()
        loc = _cli_locale(settings)
        state = PluginState(settings.data_dir)
        ensure_record(state, name, settings=settings)
        state.set_config(name, {key: _coerce(value)})
        console.print(localize("cli_plugins_config_set", loc, name=name, key=key))

    _run(main())


# ----------------------------------------------------------------- tasks ----
@tasks_app.command("list")
def tasks_list() -> None:
    """List scheduled tasks."""

    async def main() -> None:
        settings = load_settings()
        loc = _cli_locale(settings)
        application = Application(settings)
        try:
            await application.start(connect_telegram=False)
            _print_tasks(await application.storage.tasks.list_all(), locale=loc)
        finally:
            await application.stop()

    _run(main())


@tasks_app.command("add")
def tasks_add(
    name: Annotated[str, typer.Argument(help="Unique task name.")],
    prompt: Annotated[str, typer.Argument(help="Instruction to run each time.")],
    cron: Annotated[str | None, typer.Option(help="Cron expression, e.g. '0 8 * * *'.")] = None,
    every: Annotated[int | None, typer.Option(help="Interval in seconds.")] = None,
    once: Annotated[str | None, typer.Option(help="ISO-8601 timestamp for a one-off.")] = None,
    timezone: Annotated[str, typer.Option(help="IANA timezone for cron.")] = "UTC",
) -> None:
    """Create a scheduled task."""
    provided = [x for x in (cron, every, once) if x is not None]
    if len(provided) != 1:
        err_console.print(localize("cli_tasks_trigger_conflict", _cli_locale()))
        raise typer.Exit(2)

    async def main() -> None:
        from tgagent.scheduler.triggers import next_run_after, validate_schedule

        if cron is not None:
            kind, expression = ScheduleKind.CRON, cron
        elif every is not None:
            kind, expression = ScheduleKind.INTERVAL, str(every)
        else:
            kind, expression = ScheduleKind.ONCE, str(once)

        validate_schedule(kind, expression, timezone)

        settings = load_settings()
        loc = _cli_locale(settings)
        application = Application(settings)
        try:
            await application.start(connect_telegram=False)
            if await application.storage.tasks.get_by_name(name):
                err_console.print(localize("cli_tasks_duplicate", loc, name=name))
                raise typer.Exit(1)

            now = datetime.now(UTC)
            task = ScheduledTask(
                name=name,
                prompt=prompt,
                kind=kind,
                expression=expression,
                timezone=timezone,
                next_run_at=next_run_after(kind, expression, timezone, now),
                metadata={"created_by": "cli"},
            )
            await application.storage.tasks.create(task)
            console.print(
                f"[green]Created[/green] {name} — next run "
                f"{task.next_run_at.isoformat() if task.next_run_at else 'never'}"
            )
        finally:
            await application.stop()

    _run(main())


@tasks_app.command("remove")
def tasks_remove(name: Annotated[str, typer.Argument()]) -> None:
    """Delete a scheduled task."""

    async def main() -> None:
        application = Application(load_settings())
        try:
            await application.start(connect_telegram=False)
            task = await application.storage.tasks.get_by_name(name)
            if task is None:
                err_console.print(f"[red]No task named {name!r}.[/red]")
                raise typer.Exit(1)
            await application.storage.tasks.delete(task.id)
            console.print(f"[green]Deleted[/green] {name}")
        finally:
            await application.stop()

    _run(main())


@tasks_app.command("run")
def tasks_run(
    name: Annotated[str, typer.Argument()],
    verbose: Annotated[bool, typer.Option("--verbose", "-v")] = False,
) -> None:
    """Run a scheduled task once, right now, as an unattended run."""

    async def main() -> None:
        settings = load_settings()
        application = Application(settings)
        try:
            await application.start(connect_telegram=True)
            task = await application.storage.tasks.get_by_name(name)
            if task is None:
                err_console.print(f"[red]No task named {name!r}.[/red]")
                raise typer.Exit(1)

            grants = task.metadata.get("grants") or []
            console.print(
                f"[dim]Running {name} (unattended semantics"
                + (f", granted {', '.join(str(g) for g in grants)}" if grants else "")
                + ")…[/dim]"
            )
            # Through the application, not a runtime of our own: this has to be
            # the same execution the scheduler performs, grants included, or
            # testing a task here proves nothing about what it does at 04:00.
            result = await application.run_task(
                task, on_event=_Renderer(verbose=verbose, stream=False)
            )
            _print_result(result, streamed=False)
        finally:
            await application.stop()

    _run(main())


# ---------------------------------------------------------------- config ----
@config_app.command("show")
def config_show(
    show_secrets: Annotated[
        bool, typer.Option("--show-secrets", help="Reveal secret values. Be careful.")
    ] = False,
) -> None:
    """Print the effective configuration."""
    settings = load_settings()
    payload = settings.model_dump(mode="json")
    if not show_secrets:
        payload = _mask(payload)
    console.print_json(json.dumps(payload, default=str))


@config_app.command("check")
def config_check() -> None:
    """Validate configuration and report what is and is not ready."""

    async def main() -> None:
        settings = load_settings()
        loc = _cli_locale(settings)
        table = Table(title=localize("cli_config_check_title", loc), show_lines=False)
        table.add_column(localize("cli_config_col_check", loc))
        table.add_column(localize("cli_config_col_status", loc))
        table.add_column(localize("cli_config_col_detail", loc))

        ok = "[green]ok[/green]"
        bad = localize("cli_config_status_missing", loc)
        warn = localize("cli_config_status_warning", loc)

        configured = settings.telegram.is_configured()
        table.add_row(
            "Telegram credentials",
            ok if configured else bad,
            "api_id/api_hash present"
            if configured
            else "set TGAGENT_TELEGRAM__API_ID and __API_HASH",
        )
        session_exists = settings.session_path.exists()
        table.add_row(
            "Telegram session",
            ok if session_exists else warn,
            str(settings.session_path) if session_exists else "run `tgagent login`",
        )
        has_key = settings.llm.api_key is not None
        table.add_row(
            "LLM provider",
            ok,
            f"{settings.llm.provider} / {settings.llm.model}"
            + ("" if has_key else " (key from provider environment)"),
        )
        table.add_row("Database", ok, str(settings.storage.database_path))
        table.add_row(
            "Sandbox",
            ok if settings.sandbox.backend != "inprocess" else warn,
            settings.sandbox.backend
            + (" — NO ISOLATION" if settings.sandbox.backend == "inprocess" else ""),
        )
        table.add_row(
            "Policy file",
            ok if settings.permissions.policy_file else "[dim]default[/dim]",
            str(settings.permissions.policy_file or "built-in defaults"),
        )
        console.print(table)

        if not configured:
            raise typer.Exit(1)

    _run(main())


@config_app.command("policy")
def config_policy(
    method: Annotated[
        str | None, typer.Argument(help="Explain the classification of one method.")
    ] = None,
) -> None:
    """Show the permission policy, or explain one method's classification."""
    settings = load_settings()
    loc = _cli_locale(settings)
    from tgagent.config.policy import resolve_permissions

    permissions = resolve_permissions(settings.permissions)

    if method:
        # Asked of the engine rather than recomputed here. An override no longer
        # has to be spelled the way the call is — `send_message` governs
        # `messages.SendMessage` and vice versa — so a lookup reimplemented in
        # this file would confidently report "Override: no" about a policy line
        # that does in fact govern the call. Someone running this command is
        # doing so precisely because they need the answer to be true.
        explanation = PermissionEngine(permissions).explain(method)
        style = _RISK_STYLE.get(explanation.risk, "white")
        lines = [
            f"Method   : {method}",
            f"Risk tier: [{style}]{explanation.risk.value}[/{style}]",
            f"Decision : {explanation.decision.value}",
        ]
        if explanation.from_override:
            governed = ", ".join(explanation.matched_overrides)
            lines.append(f"Override : yes — {governed}")
        else:
            lines.append("Override : no (risk-tier default)")
        console.print(
            Panel("\n".join(lines), title=localize("cli_config_policy_explain_title", loc))
        )
        return

    table = Table(title=localize("cli_config_policy_title", loc))
    table.add_column("Risk tier")
    table.add_column("Default decision")
    for tier in RiskTier:
        decision = permissions.defaults.get(tier)
        style = _RISK_STYLE.get(tier, "white")
        table.add_row(f"[{style}]{tier.value}[/{style}]", decision.value if decision else "deny")
    console.print(table)

    if permissions.method_overrides:
        overrides = Table(title="Method overrides")
        overrides.add_column("Method")
        overrides.add_column("Decision")
        for name, decision in sorted(permissions.method_overrides.items()):
            overrides.add_row(name, decision.value)
        console.print(overrides)

    console.print(f"read_only_mode: {permissions.read_only_mode}")
    console.print(f"max_outbound_per_run: {permissions.max_outbound_per_run}")
    console.print(f"non_interactive_decision: {permissions.non_interactive_decision.value}")


# ------------------------------------------------------------------ misc ----
@app.command("api")
def api_search(
    query: Annotated[str, typer.Argument(help="What to look for in the Telegram API.")],
    limit: Annotated[int, typer.Option("--limit", "-n")] = 10,
) -> None:
    """Search the Telegram API index — the same index the agent uses."""
    from tgagent.telegram.schema import TelegramSchemaIndex, format_entry

    settings = load_settings()
    settings.ensure_directories()
    index = TelegramSchemaIndex(settings.schema_cache_path)
    hits = index.search(query, limit=limit)
    if not hits:
        console.print(f"[yellow]No match for {query!r}.[/yellow]")
        return
    console.print(f"[dim]{len(index)} methods indexed[/dim]\n")
    for hit in hits:
        console.print(format_entry(hit.entry))
        console.print()


@app.command()
def audit(
    limit: Annotated[int, typer.Option("--limit", "-n")] = 30,
    run_id: Annotated[str | None, typer.Option("--run")] = None,
) -> None:
    """Show recent security-relevant operations."""

    async def main() -> None:
        settings = load_settings()
        loc = _cli_locale(settings)
        application = Application(settings)
        try:
            await application.start(connect_telegram=False)
            entries = await application.storage.audit.list_recent(run_id=run_id, limit=limit)
            if not entries:
                console.print(localize("cli_audit_empty", loc))
                return
            table = Table(title=localize("cli_audit_title", loc))
            for column in ("When", "Method", "Risk", "Decision", "Target", "Origin", "OK", "Flag"):
                table.add_column(column)
            for entry in entries:
                style = _RISK_STYLE.get(RiskTier(entry.risk), "white") if entry.risk else "white"
                # The injection-scanner score, shown only when there is one. A
                # blank cell here means the content that came back looked clean —
                # which is what almost every row should say.
                flag = f"[yellow]⚠ {entry.suspicion:.2f}[/yellow]" if entry.suspicion else ""
                table.add_row(
                    entry.timestamp.strftime("%Y-%m-%d %H:%M:%S"),
                    entry.method,
                    f"[{style}]{entry.risk}[/{style}]",
                    entry.decision,
                    (entry.target or "")[:24],
                    entry.origin,
                    "[green]✓[/green]" if entry.succeeded else "[red]✗[/red]",
                    flag,
                )
            console.print(table)
        finally:
            await application.stop()

    _run(main())


@app.command("sandbox")
def sandbox_check() -> None:
    """Report what the configured sandbox backend actually isolates."""

    async def main() -> None:
        from tgagent.sandbox import create_sandbox
        from tgagent.sandbox.base import ExecutionRequest

        settings = load_settings()
        runner = create_sandbox(settings.sandbox, allow_unsafe=True, allow_subprocess=True)
        console.print(Panel(runner.describe_isolation(), title=f"Backend: {runner.name}"))

        async def deny(method: str, _arguments: dict[str, Any]) -> Any:
            raise RuntimeError(f"Telegram is not connected in this check ({method}).")

        probes = {
            "arithmetic": "result = 6 * 7",
            "filesystem (should fail)": "open('/etc/passwd')",
            "os import (should fail)": "import os",
            "network import (should fail)": "import socket",
        }
        table = Table(title="Isolation probes")
        table.add_column("Probe")
        table.add_column("Outcome")
        for label, code in probes.items():
            outcome = await runner.execute(ExecutionRequest(code=code, timeout=20), deny)
            expected_failure = "should fail" in label
            good = outcome.ok is not expected_failure
            mark = "[green]as expected[/green]" if good else "[red]UNEXPECTED[/red]"
            table.add_row(label, f"{mark} — {(outcome.error or 'ok')[:70]}")
        console.print(table)
        await runner.close()

    _run(main())


@app.command()
def healthcheck() -> None:
    """Verify the running serve/listen process is initialized and alive."""
    settings = load_settings()
    loc = _cli_locale(settings)
    ready_path = _readiness_path(settings)
    if not ready_path.is_file():
        err_console.print(localize("cli_health_not_ready_missing", loc, path=ready_path))
        raise typer.Exit(1)
    try:
        payload = json.loads(ready_path.read_text(encoding="utf-8"))
        pid = payload.get("pid")
        if not isinstance(pid, int) or pid <= 0:
            raise ValueError("invalid pid in readiness marker")
        os.kill(pid, 0)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        err_console.print(localize("cli_health_not_ready_error", loc, error=exc))
        raise typer.Exit(1) from exc
    console.print(f"ready (pid {pid})")


@app.command()
def version() -> None:
    """Print version information."""
    console.print(f"tgagent {__version__}")


@app.command()
def demo(
    data_dir: Annotated[
        Path | None,
        typer.Option(
            "--data-dir",
            help="Directory for demo SQLite state (defaults to a temporary directory).",
        ),
    ] = None,
) -> None:
    """Run an offline demo with FakeProvider, SQLite roundtrip, and scheduler tick."""
    import tempfile
    from datetime import UTC, datetime, timedelta

    from tgagent.agent.runtime import AgentRuntime, RuntimeDependencies
    from tgagent.config.settings import (
        LLMSettings,
        PermissionSettings,
        SandboxSettings,
        SchedulerSettings,
        Settings,
        TelegramSettings,
    )
    from tgagent.llm.providers.fake import FakeProvider, text_completion, tool_call_completion
    from tgagent.scheduler.scheduler import Scheduler
    from tgagent.storage.sqlite import SQLiteStorage
    from tgagent.tools import build_core_registry

    async def main() -> None:
        with tempfile.TemporaryDirectory(prefix="tgagent-demo-") as tmp_dir:
            target_dir = data_dir if data_dir is not None else Path(tmp_dir)
            settings = Settings(
                data_dir=target_dir,
                telegram=TelegramSettings(),
                llm=LLMSettings(provider="fake", model="fake-demo", stream=False),
                sandbox=SandboxSettings(backend="disabled", timeout=10.0),
                permissions=PermissionSettings(min_seconds_between_writes=0.0),
            )
            settings.ensure_directories()

            db_path = settings.storage.database_path or (target_dir / "tgagent.db")
            storage = SQLiteStorage(db_path)
            await storage.connect()
            try:
                provider = FakeProvider(
                    [
                        tool_call_completion(
                            "memory_write",
                            {
                                "key": "demo.status",
                                "value": "offline-ready",
                                "category": "demo",
                            },
                        ),
                        tool_call_completion(
                            "schedule_create",
                            {
                                "name": "demo-heartbeat",
                                "prompt": "Report offline demo status.",
                                "kind": "interval",
                                "expression": "60",
                            },
                        ),
                        text_completion("Offline demo completed: memory saved and task scheduled."),
                    ],
                    model="fake-demo",
                )

                runtime = AgentRuntime(
                    provider=provider,
                    registry=build_core_registry(settings),
                    settings=settings,
                    dependencies=RuntimeDependencies(
                        memory=storage.memory,
                        tasks=storage.tasks,
                        conversations=storage.conversations,
                        scheduler_running=lambda: True,
                    ),
                )
                result = await runtime.run(
                    "Store demo status in memory and schedule a heartbeat task."
                )

                fact = await storage.memory.get("demo.status")
                task = await storage.tasks.get_by_name("demo-heartbeat")
                if fact is None or task is None:
                    raise RuntimeError("Demo SQLite roundtrip failed to persist expected records.")

                executed_tasks: list[str] = []

                async def demo_runner(scheduled: Any) -> str:
                    executed_tasks.append(scheduled.name)
                    return f"Executed {scheduled.name}"

                task.next_run_at = datetime.now(UTC) - timedelta(seconds=1)
                await storage.tasks.update(task)

                scheduler = Scheduler(
                    storage.tasks,
                    demo_runner,
                    SchedulerSettings(enabled=True, tick_interval=0.1, misfire_grace=60.0),
                )
                fired = await scheduler.tick()
                await asyncio.sleep(0.05)
                await scheduler.stop(drain=True)

                updated_task = await storage.tasks.get_by_name("demo-heartbeat")
                run_count = updated_task.run_count if updated_task is not None else 0

                console.print(f"[green]{result.answer}[/green]")
                console.print(
                    f"Steps: {result.steps} | Tool calls: {result.tool_calls} | "
                    f"Memory(demo.status)={fact.value} | "
                    f"Task(demo-heartbeat) fired={fired} run_count={run_count} "
                    f"executed={executed_tasks}",
                    markup=False,
                )
            finally:
                await storage.close()

    _run(main())
    console.print(f"python  {sys.version.split()[0]}")
    with contextlib.suppress(ImportError):
        import telethon

        console.print(f"telethon {telethon.__version__}")


# --------------------------------------------------------------- helpers ----
def _readiness_path(settings: Settings) -> Path:
    return settings.data_dir / "ready.json"


def _write_readiness(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"pid": os.getpid(), "started_at": datetime.now(UTC).isoformat()}
    path.write_text(json.dumps(payload), encoding="utf-8")


def _remove_readiness(path: Path) -> None:
    with contextlib.suppress(OSError):
        path.unlink(missing_ok=True)


def _install_stop_signals(loop: asyncio.AbstractEventLoop, stop: asyncio.Event) -> None:
    """Ask the event loop to set *stop* on SIGTERM/SIGINT when supported."""
    for sig_name in ("SIGTERM", "SIGINT"):
        sig = getattr(signal, sig_name, None)
        if sig is None:
            continue
        with contextlib.suppress(NotImplementedError, RuntimeError):
            loop.add_signal_handler(sig, stop.set)


def _print_result(result: Any, streamed: bool) -> None:
    if not streamed and result.answer:
        console.print()
    console.print(f"\n[dim]{result.summary_line()}[/dim]")
    if result.errors:
        for message in result.errors[:5]:
            console.print(f"[yellow]  ! {message}[/yellow]")
    console.print(f"[dim]conversation: {result.conversation_id}[/dim]")


def _print_tasks(tasks: list[ScheduledTask], *, locale: AdminLocale = DEFAULT_ADMIN_LOCALE) -> None:
    from tgagent.scheduler.triggers import describe_schedule

    if not tasks:
        console.print(localize("cli_tasks_empty", locale))
        return
    table = Table(title=localize("cli_tasks_title", locale))
    for column in ("Name", "Schedule", "Enabled", "Next run", "Last status", "Runs", "Granted"):
        table.add_column(column)
    for task in tasks:
        grants = task.metadata.get("grants") or []
        table.add_row(
            task.name,
            describe_schedule(task),
            "[green]yes[/green]" if task.enabled else "[dim]no[/dim]",
            task.next_run_at.strftime("%Y-%m-%d %H:%M") if task.next_run_at else "-",
            task.last_status.value if task.last_status else "-",
            str(task.run_count),
            # Anything here is an operation this task may perform unattended that
            # the policy would otherwise refuse. It belongs in the same view as the
            # task, not somewhere an operator has to think to look.
            "[yellow]" + ", ".join(str(g) for g in grants) + "[/yellow]" if grants else "-",
        )
    console.print(table)


def _mask(payload: Any) -> Any:
    """Replace anything that looks secret before printing configuration."""
    hints = ("api_hash", "api_key", "password", "secret", "token", "proxy", "phone")
    if isinstance(payload, dict):
        return {
            key: ("***" if any(h in key.lower() for h in hints) and value else _mask(value))
            for key, value in payload.items()
        }
    if isinstance(payload, list):
        return [_mask(item) for item in payload]
    return payload


@app.command()
def backup(
    output: Annotated[
        Path,
        typer.Option("--output", "-o", help="Путь к зашифрованному файлу резервной копии."),
    ],
    key_file: Annotated[
        Path | None,
        typer.Option(
            "--key-file",
            help="Путь к файлу мастер-ключа (иначе используется TGAGENT_MASTER_KEY / TGAGENT_MASTER_KEY_FILE).",
        ),
    ] = None,
) -> None:
    """Создать зашифрованную резервную копию сессии, БД, метаданных и загрузок."""
    from tgagent.errors import CryptoError
    from tgagent.observability.redaction import redact_text
    from tgagent.security.backup import create_encrypted_backup
    from tgagent.security.keystore import MasterKeyStore

    settings = load_settings()
    loc = _cli_locale(settings)
    settings.ensure_directories()
    try:
        master_key = MasterKeyStore(key_file=key_file).load_key()
        metadata_paths = [
            path
            for path in (
                settings.permissions.policy_file,
                settings.data_dir / "policy.chat.yaml",
            )
            if path is not None and path.exists() and path.is_file()
        ]
        manifest = create_encrypted_backup(
            output_path=output,
            master_key=master_key,
            session_path=settings.session_path,
            database_path=settings.storage.database_path,
            downloads_dir=settings.media.download_dir,
            metadata_paths=metadata_paths,
        )
    except CryptoError as exc:
        err_console.print(localize("cli_backup_error", loc, error=redact_text(str(exc))))
        raise typer.Exit(1) from exc
    console.print(localize("cli_backup_ok", loc, output=output, count=len(manifest.files)))


@app.command()
def restore(
    backup_file: Annotated[
        Path,
        typer.Option("--backup-file", "-b", help="Путь к зашифрованному архиву резервной копии."),
    ],
    target_dir: Annotated[
        Path | None,
        typer.Option("--target-dir", help="Целевой каталог данных (по умолчанию data_dir)."),
    ] = None,
    key_file: Annotated[
        Path | None,
        typer.Option("--key-file", help="Путь к файлу мастер-ключа."),
    ] = None,
) -> None:
    """Восстановить данные из зашифрованной резервной копии."""
    from tgagent.errors import CryptoError
    from tgagent.observability.redaction import redact_text
    from tgagent.security.backup import restore_encrypted_backup
    from tgagent.security.keystore import MasterKeyStore

    settings = load_settings()
    loc = _cli_locale(settings)
    destination = target_dir or settings.data_dir
    try:
        master_key = MasterKeyStore(key_file=key_file).load_key()
        manifest = restore_encrypted_backup(
            backup_file, target_data_dir=destination, master_key=master_key
        )
    except CryptoError as exc:
        err_console.print(localize("cli_restore_error", loc, error=redact_text(str(exc))))
        raise typer.Exit(1) from exc
    console.print(
        localize("cli_restore_ok", loc, destination=destination, count=len(manifest.files))
    )


@app.command("session-encrypt")
def session_encrypt(
    key_file: Annotated[
        Path | None,
        typer.Option("--key-file", help="Путь к файлу мастер-ключа."),
    ] = None,
    keep_plaintext: Annotated[
        bool,
        typer.Option(
            "--keep-plaintext",
            help="Не удалять исходный .session после шифрования.",  # noqa: RUF001
        ),
    ] = False,
) -> None:
    """Мигрировать локальную Telethon-сессию в зашифрованный формат (.session.enc)."""
    from tgagent.errors import CryptoError
    from tgagent.observability.redaction import redact_text
    from tgagent.security.keystore import MasterKeyStore
    from tgagent.security.session_vault import migrate_session_to_encrypted

    settings = load_settings()
    loc = _cli_locale(settings)
    try:
        master_key = MasterKeyStore(key_file=key_file).load_key()
        result = migrate_session_to_encrypted(
            session_path=settings.session_path,
            master_key=master_key,
            remove_plaintext=not keep_plaintext,
        )
    except CryptoError as exc:
        err_console.print(localize("cli_session_enc_error", loc, error=redact_text(str(exc))))
        raise typer.Exit(1) from exc
    console.print(
        localize(
            "cli_session_enc_ok",
            loc,
            vault_path=result.vault_path,
            rollback_path=result.rollback_path,
        )
    )


@app.command("rotate-key")
def rotate_key(
    key_file: Annotated[
        Path,
        typer.Option("--key-file", help="Путь к файлу текущего мастер-ключа."),
    ],
    recovery_output: Annotated[
        Path | None,
        typer.Option(
            "--recovery-output", help="Необязательный путь для зашифрованного recovery-пакета."
        ),
    ] = None,
) -> None:
    """Выполнить ротацию мастер-ключа и перешифровать локальный vault сессии."""
    from tgagent.errors import CryptoError
    from tgagent.observability.redaction import redact_text
    from tgagent.security.keystore import MasterKeyStore, rotate_master_key

    settings = load_settings()
    loc = _cli_locale(settings)
    vault_path = settings.session_path.with_suffix(".session.enc")
    vaults = [vault_path] if vault_path.exists() else []
    recovery_passphrase: str | None = None
    if recovery_output is not None:
        recovery_passphrase = typer.prompt(
            localize("cli_rotate_key_prompt", loc), hide_input=True, confirmation_prompt=True
        )
    try:
        result = rotate_master_key(
            key_store=MasterKeyStore(key_file=key_file),
            vault_paths=vaults,
            recovery_passphrase=recovery_passphrase,
            recovery_output=recovery_output,
        )
    except CryptoError as exc:
        err_console.print(localize("cli_rotate_key_error", loc, error=redact_text(str(exc))))
        raise typer.Exit(1) from exc
    console.print(localize("cli_rotate_key_ok", loc, count=len(result.rotated_vaults)))


@accounts_app.command("list")
def accounts_list() -> None:
    """List configured Telegram account profiles and their isolated directories."""
    settings = _load_cli_settings()
    loc = _cli_locale(settings)
    if not settings.accounts:
        console.print(localize("cli_accounts_empty", loc))
        return
    table = Table(title="Accounts")
    table.add_column("Account")
    table.add_column("Enabled")
    table.add_column("Paused")
    table.add_column("Data Dir")
    for aid in sorted(settings.accounts):
        resolved = settings.resolve_account(aid)
        table.add_row(
            resolved.account_id,
            str(resolved.enabled),
            str(resolved.manual_pause),
            str(resolved.data_dir),
        )
    console.print(table)


@accounts_app.command("status")
def accounts_status(account_id: Annotated[str, typer.Argument()] = "default") -> None:
    """Show isolated configuration and health metadata for an account profile."""
    from tgagent.telegram.accounts import AccountLifecycleManager

    settings = _load_cli_settings()
    manager = AccountLifecycleManager(settings=settings)
    snap = manager.get_handle(account_id).to_health_snapshot().to_dict()
    console.print(json.dumps(snap, indent=2, ensure_ascii=False))


@accounts_app.command("pause")
def accounts_pause(
    account_id: Annotated[str, typer.Argument()],
    reason: Annotated[str, typer.Option("--reason")] = "paused by cli",
) -> None:
    """Pause scheduled and outbound execution for one isolated account."""
    from tgagent.app import create_storage
    from tgagent.telegram.accounts import AccountLifecycleManager

    settings = _load_cli_settings()
    loc = _cli_locale(settings)

    async def main() -> None:
        store = create_storage(settings)
        await store.connect()
        try:
            manager = AccountLifecycleManager(settings=settings, storage=store)
            handle = await manager.pause_account(account_id, reason=reason, actor="cli")
            console.print(localize("account_paused", loc, account_id=handle.profile.account_id))
        finally:
            await store.close()

    _run(main(), locale=loc, use_selector_loop=settings.storage.backend == "postgres")


@accounts_app.command("resume")
def accounts_resume(account_id: Annotated[str, typer.Argument()]) -> None:
    """Resume execution for one paused account."""
    from tgagent.app import create_storage
    from tgagent.telegram.accounts import AccountLifecycleManager

    settings = _load_cli_settings()
    loc = _cli_locale(settings)

    async def main() -> None:
        store = create_storage(settings)
        await store.connect()
        try:
            manager = AccountLifecycleManager(settings=settings, storage=store)
            handle = await manager.resume_account(account_id, actor="cli")
            console.print(localize("account_resumed", loc, account_id=handle.profile.account_id))
        finally:
            await store.close()

    _run(main(), locale=loc, use_selector_loop=settings.storage.backend == "postgres")


@storage_app.command("export")
def storage_export(
    output: Annotated[Path, typer.Argument(help="Destination snapshot file (.json or .tgenc).")],
    account_id: Annotated[str | None, typer.Option("--account-id")] = None,
    encrypt: Annotated[bool, typer.Option("--encrypt")] = False,
    key_file: Annotated[Path | None, typer.Option("--key-file")] = None,
) -> None:
    """Export all storage repositories into a verified snapshot."""
    from tgagent.app import create_storage
    from tgagent.security.keystore import MasterKeyStore
    from tgagent.storage.portability import export_storage_snapshot, write_snapshot_file

    settings = _load_cli_settings()
    loc = _cli_locale(settings)

    async def main() -> None:
        store = create_storage(settings)
        await store.connect()
        try:
            snap = await export_storage_snapshot(
                store, source_backend=settings.storage.backend, account_id=account_id
            )
            eff_key_file = key_file or (settings.account_data_dir() / ".master.key")
            key = MasterKeyStore(key_file=eff_key_file).get_or_create_key() if encrypt else None
            write_snapshot_file(snap, output, master_key=key)
            console.print(localize("cli_storage_export_ok", loc, path=output))
        finally:
            await store.close()

    _run(main(), locale=loc, use_selector_loop=settings.storage.backend == "postgres")


@storage_app.command("import")
def storage_import(
    snapshot_path: Annotated[Path, typer.Argument(help="Snapshot file (.json or .tgenc).")],
    rollback_dir: Annotated[Path | None, typer.Option("--rollback-dir")] = None,
    key_file: Annotated[Path | None, typer.Option("--key-file")] = None,
    clear_existing: Annotated[bool, typer.Option("--clear-existing")] = False,
) -> None:
    """Import a verified snapshot after capturing a pre-import rollback snapshot."""
    from tgagent.app import create_storage
    from tgagent.security.crypto import ENVELOPE_MAGIC
    from tgagent.security.keystore import MasterKeyStore
    from tgagent.storage.portability import import_storage_snapshot, read_snapshot_file

    settings = _load_cli_settings()
    loc = _cli_locale(settings)

    async def main() -> None:
        raw_head = snapshot_path.read_bytes()[:8] if snapshot_path.exists() else b""
        eff_key_file = key_file or (settings.account_data_dir() / ".master.key")
        key = (
            MasterKeyStore(key_file=eff_key_file).load_key()
            if (raw_head.startswith(ENVELOPE_MAGIC) or key_file is not None)
            else None
        )
        snap = read_snapshot_file(snapshot_path, master_key=key)
        store = create_storage(settings)
        await store.connect()
        try:
            rb_dir = rollback_dir or (settings.account_data_dir() / "rollback")
            res = await import_storage_snapshot(
                store,
                snap,
                rollback_dir=rb_dir,
                master_key=key,
                clear_existing=clear_existing,
            )
            console.print(localize("cli_storage_import_ok", loc, rollback=res.rollback_path))
        finally:
            await store.close()

    _run(main(), locale=loc, use_selector_loop=settings.storage.backend == "postgres")


@storage_app.command("rollback")
def storage_rollback(
    rollback_path: Annotated[Path, typer.Argument(help="Pre-import rollback file.")],
    key_file: Annotated[Path | None, typer.Option("--key-file")] = None,
) -> None:
    """Restore storage from a captured pre-import rollback snapshot."""
    from tgagent.app import create_storage
    from tgagent.security.crypto import ENVELOPE_MAGIC
    from tgagent.security.keystore import MasterKeyStore
    from tgagent.storage.portability import rollback_storage_import

    settings = _load_cli_settings()
    loc = _cli_locale(settings)

    async def main() -> None:
        raw_head = rollback_path.read_bytes()[:8] if rollback_path.exists() else b""
        eff_key_file = key_file or (settings.account_data_dir() / ".master.key")
        key = (
            MasterKeyStore(key_file=eff_key_file).load_key()
            if (raw_head.startswith(ENVELOPE_MAGIC) or key_file is not None)
            else None
        )
        store = create_storage(settings)
        await store.connect()
        try:
            await rollback_storage_import(store, rollback_path, master_key=key)
            console.print(localize("cli_storage_rollback_ok", loc, path=rollback_path))
        finally:
            await store.close()

    _run(main(), locale=loc, use_selector_loop=settings.storage.backend == "postgres")


def main() -> None:
    """Console-script entry point."""
    from tgagent.observability.redaction import install_redacted_excepthook

    install_redacted_excepthook()
    app()


if __name__ == "__main__":
    main()
