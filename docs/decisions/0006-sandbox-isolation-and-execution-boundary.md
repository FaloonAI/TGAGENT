# ADR-0006 (ADR-N04): Sandbox Isolation and Execution Boundary

- Status: Accepted
- Date: 2026-12-08
- Backlog item: B05 (Sandbox hardening)
- Related findings: A06 (`docs/next/AUDIT.md`), `docs/sandboxing.md`

## Context

`PythonTool` (`python`) allows the agent to run model-generated Python against a
`tg` proxy. Prior to B05:

1. `FeatureFlags.code_execution` defaulted to `True` and `SandboxSettings.backend`
   defaulted to `"subprocess"`.
2. `Dockerfile` and `docker-compose.yml` also set
   `TGAGENT_SANDBOX__BACKEND=subprocess` in a container that mounts `/data`
   (holding the Telegram session, database, and backups).
3. `SubprocessSandbox` relies on CPython `-I`, scrubbed environment variables, an
   import allow-list, removed builtins, and POSIX `setrlimit` — which is not a
   hard OS boundary against a determined CPython escape and enforces no CPU/RAM
   limits on Windows.
4. `DockerSandbox` advertised `max_cpu_seconds` in `describe_isolation()` without
   passing CPU limits (`--cpus` / `--ulimit cpu=...`) in container `argv`.

## Decision

1. **Untrusted code execution is disabled by default (fail closed):**
   - `FeatureFlags.code_execution` defaults to `False`.
   - `SandboxSettings.backend` defaults to `"disabled"`.
   - `Dockerfile` and `docker-compose.yml` default to `TGAGENT_SANDBOX__BACKEND=disabled`
     (with `code_execution` disabled by default).

2. **No unsafe fallback:**
   - Selecting `"docker"` when the `docker` binary is unavailable raises
     `SandboxUnavailable`; it never falls back to `"subprocess"` or `"inprocess"`.
   - Selecting an unknown backend raises `SandboxError`.

3. **`subprocess` is development-only:**
   - `SubprocessSandbox` and `create_sandbox` with `backend="subprocess"` require
     explicit opt-in (`allow_subprocess=True` or `allow_unsafe=True`, or
     configured `SandboxSettings.allow_subprocess=True` for explicit dev/test
     configuration).
   - `inprocess` remains test-only and requires `allow_unsafe=True`.

4. **Hard OS-isolated worker boundary (`docker`):**
   - Non-privileged user (`--user 65534:65534`), `--cap-drop=ALL`,
     `--security-opt no-new-privileges`, `--network=none` (no network stack),
     `--read-only` rootfs with bounded `noexec,nosuid` `/tmp` tmpfs,
     `--pids-limit=64`, `--memory` / `--memory-swap`, and CPU limits (`--cpus`
     and `--ulimit cpu`).
   - Worker runs without credentials, host Docker socket, ambient env, or network,
     with `worker.py` mounted read-only.

5. **Bounded policy-checked RPC and resource/cancel cleanup:**
   - Every `tg.*` / `invoke_raw` call crosses the JSON-lines pipe to
     `GatewayBridge` → `TelegramGateway` stamped with `origin="sandbox"`,
     subject to `max_rpc_calls`, `max_concurrent_rpc`, and gateway policy.
   - `SubprocessSandbox.execute` cleans up the child process and temporary
     `workdir` on both `TimeoutError` and `asyncio.CancelledError`, and enforces
     `max_output_bytes` on both worker and host.

## Platform Limitations

- **Windows:** `resource.setrlimit` is unavailable; `subprocess` only enforces
  wall-clock timeout and output caps. Hard CPU/RAM/network/filesystem isolation
  on Windows requires the `docker` backend (Docker Desktop).
- **Inside containers without Docker socket:** `docker` backend is unavailable
  (and mounting the Docker socket would expose the host), so untrusted code
  execution remains disabled by default.

## Consequences

- Existing tests or dev workflows that exercise `python` / `SubprocessSandbox`
  must explicitly opt in (`allow_subprocess=True` / `allow_unsafe=True` and
  `features.code_execution = True`).
- Production deployments cannot accidentally execute model-generated code in a
  shared process or shared credential container.
