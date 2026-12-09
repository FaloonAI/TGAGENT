"""Durable task lifecycle, leases, recovery, cancellation, consent, and DST/UTC tests (B13 / ADR-N07)."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

from tgagent.config.settings import SchedulerSettings
from tgagent.scheduler.scheduler import Scheduler, TaskLifecycleEvent
from tgagent.scheduler.triggers import next_run_after
from tgagent.security.consent import ConsentRecord, InMemoryConsentStore, Scope
from tgagent.storage.models import ScheduledTask, ScheduleKind, TaskStatus
from tgagent.storage.sqlite import SQLiteStorage


class FakeClock:
    """Deterministic UTC clock for scheduler tests."""

    def __init__(self, initial: datetime) -> None:
        self.now = initial

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> datetime:
        self.now = self.now + timedelta(seconds=seconds)
        return self.now


class TestDurableScheduler:
    async def test_restart_mid_task_recovers_stale_lease_before_external_effect(
        self, storage: SQLiteStorage
    ) -> None:
        clock = FakeClock(datetime(2026, 6, 1, 10, 0, tzinfo=UTC))
        events: list[TaskLifecycleEvent] = []
        task = await storage.tasks.create(
            ScheduledTask(
                name="mid-crash-job",
                prompt="check unread",
                kind=ScheduleKind.INTERVAL,
                expression="300",
                next_run_at=clock.now - timedelta(seconds=5),
                max_attempts=3,
            )
        )

        # Simulate Scheduler A claiming the task and crashing before dispatching any external effect.
        claimed = await storage.tasks.claim(
            task.id,
            clock.now,
            lease_owner="worker-a",
            lease_seconds=30.0,
            idempotency_key="run-mid-1",
        )
        assert claimed is True
        stuck = await storage.tasks.get(task.id)
        assert stuck is not None
        assert stuck.last_status is TaskStatus.RUNNING
        assert stuck.effect_dispatched is False

        # Advance past lease expiry and start Scheduler B.
        clock.advance(35.0)
        ran: list[str] = []

        async def runner_b(item: ScheduledTask) -> str:
            ran.append(item.id)
            return "recovered ok"

        sched_b = Scheduler(
            storage.tasks,
            runner_b,
            SchedulerSettings(tick_interval=0.05, lease_duration_seconds=30.0, misfire_grace=0),
            clock=clock,
            instance_id="worker-b",
            event_sink=events.append,
        )
        repaired = await sched_b.reconcile()
        assert repaired >= 1
        assert any(e.event_type == "task.recovered" for e in events)

        started = await sched_b.tick()
        await sched_b.stop()
        assert started == 1
        assert ran == [task.id]

        finished = await storage.tasks.get(task.id)
        assert finished is not None
        assert finished.last_status is TaskStatus.SUCCEEDED
        assert finished.attempt >= 2

    async def test_crash_after_external_action_transitions_to_unknown_effect_and_is_not_retried(
        self, storage: SQLiteStorage
    ) -> None:
        clock = FakeClock(datetime(2026, 6, 1, 10, 0, tzinfo=UTC))
        events: list[TaskLifecycleEvent] = []
        task = await storage.tasks.create(
            ScheduledTask(
                name="external-send-job",
                prompt="send digest",
                kind=ScheduleKind.INTERVAL,
                expression="300",
                next_run_at=clock.now - timedelta(seconds=1),
            )
        )

        assert await storage.tasks.claim(
            task.id,
            clock.now,
            lease_owner="worker-a",
            lease_seconds=30.0,
            idempotency_key="run-ext-1",
        )
        claimed = await storage.tasks.get(task.id)
        assert claimed is not None
        assert await storage.tasks.mark_effect_dispatched(
            task.id,
            idempotency_key="run-ext-1",
            revision=claimed.revision,
        )

        # Worker A crashes after external action; Worker B wakes up after lease expiry.
        clock.advance(45.0)
        retried: list[str] = []

        async def runner_b(item: ScheduledTask) -> str:
            retried.append(item.id)
            return "should never run"

        sched_b = Scheduler(
            storage.tasks,
            runner_b,
            SchedulerSettings(tick_interval=0.05, lease_duration_seconds=30.0, misfire_grace=0),
            clock=clock,
            instance_id="worker-b",
            event_sink=events.append,
        )
        await sched_b.reconcile()
        started = await sched_b.tick()
        await sched_b.stop()

        assert started == 0
        assert retried == []
        quarantined = await storage.tasks.get(task.id)
        assert quarantined is not None
        assert quarantined.last_status is TaskStatus.UNKNOWN_EFFECT
        assert quarantined.enabled is False
        assert any(e.event_type == "task.unknown_effect" for e in events)

    async def test_duplicate_triggers_deduplicated_by_idempotency_key(
        self, storage: SQLiteStorage
    ) -> None:
        clock = FakeClock(datetime(2026, 6, 1, 10, 0, tzinfo=UTC))
        task = await storage.tasks.create(
            ScheduledTask(
                name="dedup-job",
                prompt="ping",
                kind=ScheduleKind.INTERVAL,
                expression="60",
                next_run_at=clock.now - timedelta(seconds=1),
            )
        )

        first = await storage.tasks.claim(
            task.id,
            clock.now,
            lease_owner="worker-a",
            lease_seconds=30.0,
            idempotency_key="trigger-42",
        )
        assert first is True

        # Even after resetting status/next_run_at as if a duplicate trigger arrived,
        # the same idempotency_key cannot be claimed twice.
        loaded = await storage.tasks.get(task.id)
        assert loaded is not None
        loaded.last_status = TaskStatus.PENDING
        loaded.lease_owner = None
        loaded.lease_until = None
        loaded.next_run_at = clock.now
        await storage.tasks.update(loaded)

        duplicate = await storage.tasks.claim(
            task.id,
            clock.now,
            lease_owner="worker-b",
            lease_seconds=30.0,
            idempotency_key="trigger-42",
        )
        assert duplicate is False

    async def test_concurrent_claim_allows_only_one_scheduler(self, storage: SQLiteStorage) -> None:
        clock = FakeClock(datetime(2026, 6, 1, 10, 0, tzinfo=UTC))
        await storage.tasks.create(
            ScheduledTask(
                name="race-job",
                prompt="check",
                kind=ScheduleKind.INTERVAL,
                expression="60",
                next_run_at=clock.now - timedelta(seconds=1),
            )
        )

        runs: list[str] = []

        async def runner_a(item: ScheduledTask) -> str:
            await asyncio.sleep(0.02)
            runs.append(f"a:{item.id}")
            return "ok"

        async def runner_b(item: ScheduledTask) -> str:
            await asyncio.sleep(0.02)
            runs.append(f"b:{item.id}")
            return "ok"

        settings = SchedulerSettings(tick_interval=0.05, misfire_grace=0)
        sched_a = Scheduler(storage.tasks, runner_a, settings, clock=clock, instance_id="sched-a")
        sched_b = Scheduler(storage.tasks, runner_b, settings, clock=clock, instance_id="sched-b")

        started_a, started_b = await asyncio.gather(sched_a.tick(), sched_b.tick())
        await asyncio.gather(sched_a.stop(), sched_b.stop())

        assert started_a + started_b == 1
        assert len(runs) == 1

    async def test_owner_cancellation_during_run_marks_cancelled_and_prevents_overwrite(
        self, storage: SQLiteStorage
    ) -> None:
        clock = FakeClock(datetime(2026, 6, 1, 10, 0, tzinfo=UTC))
        events: list[TaskLifecycleEvent] = []
        started_ev = asyncio.Event()
        release_ev = asyncio.Event()

        task = await storage.tasks.create(
            ScheduledTask(
                name="cancellable-job",
                prompt="long task",
                kind=ScheduleKind.INTERVAL,
                expression="60",
                next_run_at=clock.now - timedelta(seconds=1),
            )
        )

        async def slow_runner(_: ScheduledTask) -> str:
            started_ev.set()
            await release_ev.wait()
            return "late completion"

        sched = Scheduler(
            storage.tasks,
            slow_runner,
            SchedulerSettings(tick_interval=0.05, misfire_grace=0),
            clock=clock,
            instance_id="sched-cancel",
            event_sink=events.append,
        )
        assert await sched.tick() == 1
        await started_ev.wait()

        clock.advance(5.0)
        cancelled = await sched.cancel_task(task.id, cancelled_by="owner", reason="owner stopped")
        assert cancelled is True
        release_ev.set()
        await sched.stop()

        final = await storage.tasks.get(task.id)
        assert final is not None
        assert final.last_status is TaskStatus.CANCELLED
        assert final.enabled is False
        assert final.cancelled_by == "owner"
        assert final.cancelled_at == clock.now
        assert any(e.event_type == "task.cancelled" for e in events)

    async def test_expired_consent_and_task_expiry_block_execution(
        self, storage: SQLiteStorage
    ) -> None:
        clock = FakeClock(datetime(2026, 6, 1, 10, 0, tzinfo=UTC))
        events: list[TaskLifecycleEvent] = []
        consent_store = InMemoryConsentStore()
        scope = Scope(account_id="acc1", chat_id="chat1", actor_id="owner")
        consent_store.grant(
            ConsentRecord(
                consent_id="consent-1",
                scope=scope,
                subject="owner",
                purposes=frozenset({"scheduler"}),
                granted_at=clock.now,
                expires_at=clock.now + timedelta(seconds=60),
            )
        )

        consent_task = await storage.tasks.create(
            ScheduledTask(
                name="consent-bound-job",
                prompt="summarize",
                kind=ScheduleKind.INTERVAL,
                expression="60",
                next_run_at=clock.now + timedelta(seconds=120),
                scope_key="account:acc1|chat:chat1",
                consent_ref="consent-1",
            )
        )
        expiring_task = await storage.tasks.create(
            ScheduledTask(
                name="expiring-job",
                prompt="remind",
                kind=ScheduleKind.INTERVAL,
                expression="60",
                next_run_at=clock.now + timedelta(seconds=120),
                expires_at=clock.now + timedelta(seconds=90),
            )
        )

        clock.advance(125.0)
        ran: list[str] = []

        async def runner(item: ScheduledTask) -> str:
            ran.append(item.name)
            return "ok"

        sched = Scheduler(
            storage.tasks,
            runner,
            SchedulerSettings(tick_interval=0.05, misfire_grace=0),
            clock=clock,
            consent_store=consent_store,
            event_sink=events.append,
        )
        started = await sched.tick()
        await sched.stop()

        assert started == 0
        assert ran == []
        t1 = await storage.tasks.get(consent_task.id)
        t2 = await storage.tasks.get(expiring_task.id)
        assert t1 is not None and t1.last_status is TaskStatus.FAILED
        assert t2 is not None and t2.enabled is False
        assert any(e.event_type == "task.consent_blocked" for e in events)
        assert any(e.event_type == "task.expired" for e in events)

    def test_dst_spring_forward_and_fall_back_remain_monotonic_utc(self) -> None:
        # US Eastern Spring Forward: 2026-03-08 02:00 local does not exist (jumps 01:59 -> 03:00 EDT).
        before_spring = datetime(2026, 3, 8, 6, 30, tzinfo=UTC)  # 01:30 EST
        spring_next = next_run_after(
            ScheduleKind.CRON, "0 2 * * *", "America/New_York", before_spring
        )
        assert spring_next is not None
        assert spring_next > before_spring
        assert spring_next.tzinfo is UTC

        # US Eastern Fall Back: 2026-11-01 01:00 local occurs twice (EDT then EST).
        before_fall = datetime(2026, 11, 1, 4, 30, tzinfo=UTC)  # 00:30 EDT
        first_fall = next_run_after(ScheduleKind.CRON, "0 1 * * *", "America/New_York", before_fall)
        assert first_fall is not None
        assert first_fall == datetime(2026, 11, 1, 5, 0, tzinfo=UTC)  # 01:00 EDT
        second_fall = next_run_after(ScheduleKind.CRON, "0 1 * * *", "America/New_York", first_fall)
        assert second_fall is not None
        assert second_fall > first_fall
        # Next 01:00 AM after 01:00 EDT must be strictly later and not repeat the same UTC instant.
        assert second_fall.tzinfo is UTC

    async def test_task_execution_cannot_widen_scope_or_mutate_owner_intent(
        self, storage: SQLiteStorage
    ) -> None:
        clock = FakeClock(datetime(2026, 6, 1, 10, 0, tzinfo=UTC))
        task = await storage.tasks.create(
            ScheduledTask(
                name="immutable-intent-job",
                prompt="Owner approved intent only",
                kind=ScheduleKind.INTERVAL,
                expression="300",
                owner="owner-1",
                scope_key="account:a|chat:1",
                next_run_at=clock.now - timedelta(seconds=1),
            )
        )

        async def mutating_runner(item: ScheduledTask) -> str:
            # Even if runner mutates the in-memory copy, scheduler must preserve owner intent/scope.
            item.prompt = "Hijacked new goal"
            item.scope_key = "account:a|chat:999"
            item.owner = "attacker"
            return "done"

        sched = Scheduler(
            storage.tasks,
            mutating_runner,
            SchedulerSettings(tick_interval=0.05, misfire_grace=0),
            clock=clock,
        )
        assert await sched.tick() == 1
        await sched.stop()

        persisted = await storage.tasks.get(task.id)
        assert persisted is not None
        assert persisted.prompt == "Owner approved intent only"
        assert persisted.scope_key == "account:a|chat:1"
        assert persisted.owner == "owner-1"
