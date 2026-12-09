# ADR 0004 (ADR-N02) — Unified Policy Scope, Consent, Approval Binding, and Control Transport

**Status:** Accepted · **Date:** 2026-12-08

## Context

Static audit findings A04 and A08 identified gaps between TGAGENT's existing method-tier permission engine (`security/permissions.py`) and the required policy/consent guarantees:

1. **Inventory of direct Telegram operations:**
   - **Gateway-mediated calls (`telegram/gateway.py`):** `TelegramGateway.call`, `TelegramGateway.download_media`, and `TelegramGateway.call_raw_object` handle all tool, sandbox bridge, autoreply, and scheduler read/write/edit/delete/download calls through `PermissionEngine` and `ConfirmationProvider`.
   - **Control-plane direct calls (`interfaces/telegram_control.py`):** `_send` calls `client.send_message`, `_edit` calls `client.edit_message`, and `_delete_own` calls `client.delete_messages` directly on `TelegramClientManager.client` to avoid approval recursion (answering or updating a confirmation prompt cannot itself wait for confirmation).
   - **Plugin boundary (`plugins/loader.py`):** Built-in/external plugin tools run behind `_GuardedTool` and cannot shadow core `telegram_*` tools.
2. **Missing deterministic Scope & Consent checks:** `OperationRequest` carried only `method`, `arguments`, `target`, and `origin`. There was no first-class `Scope` (`profile_id`, `account_id`, `chat_id`, `actor_id`, `purpose`) or `ConsentRecord` (`expires_at`, `revoked_at`, `purposes`, `proof_ref`) enforced before execution.
3. **Unbound approvals:** `ConfirmationOutcome` returned only `approved: bool` without binding the approval to the canonical `argument_digest`, `actor`, `target`, or a bounded `ttl`/`expires_at` verified right before execution.
4. **Control-plane audit & edit boundary (A04):** Direct control writes (`_send`, `_edit`, `_delete_own`) bypassed `AuditRepository`, and `_edit` did not verify that the target `(chat_id, message_id)` belonged to the bridge's own tracked messages (`_own_messages`).
5. **Emergency stop:** Operator `stop` needed to reliably cancel active runs, pending interactive confirmations, and pending/scheduled writes.

## Decision

1. **Deterministic Scope & Consent verification (`security/consent.py`, `security/permissions.py`):**
   - Introduce `Scope(profile_id, account_id, chat_id, actor_id, purpose)` and `ConsentRecord(scope, subject, purposes, expires_at, revoked_at, proof_ref)` with an in-memory/SQLite-backed `ConsentStore` protocol.
   - Extend `OperationRequest` and `CallContext` with optional `scope`, `actor_id`, `purpose`, and `consent_ref`.
   - When `require_consent` is enabled (or when a `ConsentStore` / scoped `Scope` is evaluated), `PermissionEngine.authorize` deterministically denies (`DENY`) any operation with:
     - unknown or mismatched `actor_id` / `chat_id` (cross-chat isolation),
     - missing, expired, or revoked `ConsentRecord`, or
     - an unpermitted `purpose`.
   - Maintain strict `alias` / `raw` / `friendly` canonical method matching so method spelling never bypasses policy or consent rules.

2. **Approval binding (`security/confirm.py`, `telegram/gateway.py`):**
   - Bind approvals via `ApprovalBinding(method_key, argument_digest, actor_id, target, expires_at)`.
   - `TelegramGateway` validates the binding immediately before executing an approved `CONFIRM` operation: any mutation to `arguments`, `target`/`destination`, `actor_id`, or expired `ttl` invalidates the approval and raises `PermissionDenied`.
   - `RunGrants` remain strictly isolated per run (`ContextVar`) and are never inherited across independent runs or concurrent tasks.

3. **Narrow authenticated control transport (`interfaces/telegram_control.py`):**
   - Keep `_send`, `_edit`, and `_delete_own` outside `TelegramGateway` confirmation recursion, strictly gated by `_authorise(source, event)`.
   - Deny any `_edit` targeting a `(chat_id, message_id)` not recorded in `_own_messages` (foreign edit denied) and record an audit entry for the denial.
   - Record every direct control write (`control.send`, `control.edit`, `control.delete_own`, `control.edit_denied`) in `AuditRepository` with redacted arguments and correlation context.
   - Localize operator-facing control messages, confirmation prompts, denials, and stop responses to Russian (`ru`) by default with optional English (`en`), preserving stable English machine identifiers and audit/log fields.

4. **Emergency stop & cancellation:**
   - Control `stop` cancels active runs, resolves any pending `ChatConfirmation` futures as denied/cancelled, and cancels/blocks pending scheduled writes.

## Consequences

- Every externally-visible or destructive operation is governed by deterministic policy, scope, consent, and argument-bound approval checks.
- Control-plane replies avoid confirmation deadlocks while remaining authenticated, non-foreign, and audited.
- Operator `stop` provides an immediate kill switch across active, pending, and scheduled writes.
