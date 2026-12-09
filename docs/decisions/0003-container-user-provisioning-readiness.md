# ADR 0003 (ADR-N01) — Container user, provisioning, policy mount, and readiness

**Status:** Accepted · **Date:** 2026-12-08

## Context

Static audit findings A01–A03 identified three container startup and readiness gaps:

1. **A01 (Idle default command & non-verifying healthcheck):** `Dockerfile` left `CMD ["sleep", "infinity"]` active and `HEALTHCHECK` ran `tgagent version`, which exits `0` even when the scheduler, listener, or configuration is broken.
2. **A02 (`cap_drop: ALL` vs root `chown`/`setuid`):** `docker-compose.yml` drops all Linux capabilities (`cap_drop: [ALL]`) with `no-new-privileges: true`, while `Dockerfile` started as `USER root` and `docker/entrypoint.py` called `os.chown` and `os.setgroups`/`setgid`/`setuid`. Without `CAP_CHOWN`, `CAP_SETUID`, and `CAP_SETGID`, privilege-dropping entrypoint logic fails with `PermissionError` (`EPERM`).
3. **A03 (Policy mount & missing file):** `docker-compose.yml` unconditionally bind-mounted `./policy.yaml:/etc/tgagent/policy.yaml:ro` without setting `TGAGENT_PERMISSIONS__POLICY_FILE`. When `./policy.yaml` is absent on the host, Docker creates a directory at that path, and the application silently ignores the mount.

## Decision

1. **Non-root default runtime (`tgagent`, `10001:10001`):**
   - `Dockerfile` ends with `USER tgagent` (`uid=10001`, `gid=10001`) and pre-creates `/data` with `0700` owned by `tgagent:tgagent`.
   - `docker-compose.yml` explicitly sets `user: "10001:10001"`, keeping `cap_drop: [ALL]`, `no-new-privileges: true`, `read_only: true`, and no `privileged` or `docker.sock` mount.
   - `docker/entrypoint.py` remains safe in both modes: when already non-root (`os.geteuid() != 0`), it verifies `DATA_DIR` is writable (failing closed with exit `1` and an actionable message if a volume is root-owned/unwritable) and installs `TGAGENT_SESSION_B64` if present. The root `take_ownership` + `drop_privileges` path is retained only for managed platforms that intentionally start as `root` with capabilities.
   - When `argv` is empty, `entrypoint.py` defaults to `["tgagent", "serve"]` rather than bare `["serve"]`.

2. **Real startup command, readiness probe, and `SIGTERM` shutdown:**
   - `Dockerfile` sets `CMD ["tgagent", "serve"]`.
   - `tgagent serve` and `tgagent listen` register `SIGTERM`/`SIGINT` handlers (with fallback on platforms without `loop.add_signal_handler`) so container stop signals cleanly close the control bridge, scheduler, and SQLite storage.
   - Startup writes a readiness marker (`<data_dir>/ready.json` with `pid` and `started_at`) only after `application.start(...)` (and `bridge.start()` if enabled) succeeds, and removes it in `finally:` on shutdown.
   - A new `tgagent healthcheck` command verifies the readiness marker exists, parses cleanly, and its `pid` is alive (`os.kill(pid, 0)`), exiting `0` only when ready and `1` otherwise. Both `Dockerfile` and `docker-compose.yml` use `tgagent healthcheck`.

3. **Explicit optional policy mount:**
   - Remove the unconditional `./policy.yaml` bind mount from `docker-compose.yml` so fresh deployments do not auto-create an empty directory. Document the paired mount (`./policy.yaml:/etc/tgagent/policy.yaml:ro`) and `TGAGENT_PERMISSIONS__POLICY_FILE: /etc/tgagent/policy.yaml` in `docker-compose.yml` and `docs/deployment.md`.

## Consequences

- `docker compose up` starts `tgagent serve` as `10001:10001` with `cap_drop: ALL` and reports `healthy` only when the process is initialized and running.
- Host bind mounts for `/data` must be writable by `10001:10001`; named volumes (`tgagent-data`) inherit `tgagent:tgagent` from the image's `/data` directory.
- Unattended `serve` / `listen` processes shut down cleanly on `SIGTERM` without corrupting SQLite WAL state.
