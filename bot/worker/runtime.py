"""Bounded concurrent executor for durable SQLite-backed background jobs."""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from bot.application.context import ExecutionContext

from bot.services.background_jobs import (
    hydrate_background_job,
    persist_worker_status,
    recover_background_job_runtime,
    settle_background_job,
)
from bot.services.access import process_access_lifecycle
from bot.services.domain_events import process_pending_domain_events, recover_domain_event_runtime
from bot.services.orders import expire_stale_orders
from bot.services.payments import process_due_payment_checks, recover_payment_runtime
from bot.services.marketing import (
    process_lapsed_access_campaign,
    process_pending_referral_rewards,
)
from bot.services.schedules import (
    SCHEDULE_DISPATCH_MAX_ATTEMPTS, process_ready_schedules, recover_schedule_runtime,
)
from bot.services.workflow_runtime import (
    process_ready_workflow_runs,
    recover_workflow_runtime,
)
from bot.worker.registry import get_job_handler_definition, initialize_core_job_handlers
from database.requests import (
    claim_background_job_record,
    get_background_job,
    get_setting,
    heartbeat_background_job_record,
    list_claimable_background_job_ids,
    mark_background_job_running_record,
    recover_event_claims,
    recover_scheduled_job_claims,
    recover_workflow_claims,
)


logger = logging.getLogger(__name__)


class RetryableJobError(RuntimeError):
    def __init__(self, code: str, detail: str, *, retry_after_seconds: int = 5) -> None:
        super().__init__(detail)
        self.code = str(code)[:128]
        self.detail = str(detail)[:512]
        self.retry_after_seconds = max(1, min(int(retry_after_seconds), 3600))


class TerminalJobError(RuntimeError):
    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code = str(code)[:128]
        self.detail = str(detail)[:512]


@dataclass(frozen=True)
class WorkerConfiguration:
    concurrency: int = 4
    poll_interval_seconds: float = 1.0
    lease_seconds: int = 120
    heartbeat_interval_seconds: float = 10.0
    shutdown_grace_seconds: float = 30.0
    schedule_batch_size: int = 100
    event_batch_size: int = 100
    workflow_batch_size: int = 100
    payment_batch_size: int = 10
    access_lifecycle_batch_size: int = 100
    marketing_batch_size: int = 100


def _setting_int(key: str, default: int, minimum: int, maximum: int) -> int:
    try:
        value = int(get_setting(key, str(default)) or default)
    except (TypeError, ValueError):
        return default
    return value if minimum <= value <= maximum else default


def load_worker_configuration() -> WorkerConfiguration:
    lease = _setting_int("worker_claim_lease_seconds", 120, 30, 3600)
    heartbeat = _setting_int("worker_heartbeat_seconds", 10, 1, max(1, lease // 2))
    return WorkerConfiguration(
        concurrency=_setting_int("worker_concurrency", 4, 1, 32),
        poll_interval_seconds=float(
            _setting_int("worker_poll_interval_seconds", 1, 1, 60)
        ),
        lease_seconds=lease,
        heartbeat_interval_seconds=float(heartbeat),
        shutdown_grace_seconds=float(
            _setting_int("worker_shutdown_grace_seconds", 30, 1, 300)
        ),
        schedule_batch_size=_setting_int("scheduler_batch_size", 100, 1, 500),
        event_batch_size=_setting_int("worker_event_batch_size", 100, 1, 500),
        workflow_batch_size=_setting_int("worker_workflow_batch_size", 100, 1, 500),
        payment_batch_size=_setting_int("payment_auto_check_batch_size", 10, 1, 500),
        access_lifecycle_batch_size=_setting_int(
            "access_lifecycle_batch_size", 100, 1, 500
        ),
        marketing_batch_size=_setting_int(
            "lapsed_access_batch_size", 100, 1, 500
        ),
    )


@dataclass(frozen=True)
class JobExecutionContext:
    job: Mapping[str, Any]
    payload: Mapping[str, Any]
    worker_id: str
    claim_token: str
    lease_seconds: int

    @property
    def execution(self) -> ExecutionContext:
        import json

        return ExecutionContext.from_record(json.loads(self.job["execution_json"]))

    async def progress(self, percent: int, message: str | None = None) -> None:
        bounded = int(percent)
        if not 0 <= bounded <= 100:
            raise ValueError("job progress must be between 0 and 100")
        updated = heartbeat_background_job_record(
            str(self.job["job_id"]),
            claim_token=self.claim_token,
            lease_seconds=self.lease_seconds,
            progress_percent=bounded,
            progress_message=message,
        )
        if updated is None:
            raise asyncio.CancelledError("background job claim is no longer owned")
        if bool(updated.get("cancellation_requested")):
            raise asyncio.CancelledError("background job cancellation was requested")

    async def heartbeat(self) -> None:
        updated = heartbeat_background_job_record(
            str(self.job["job_id"]),
            claim_token=self.claim_token,
            lease_seconds=self.lease_seconds,
        )
        if updated is None or bool(updated.get("cancellation_requested")):
            raise asyncio.CancelledError("background job claim was canceled or lost")

    async def raise_if_cancelled(self) -> None:
        await self.heartbeat()


async def _cancel_task(task: asyncio.Task[Any]) -> None:
    if not task.done():
        task.cancel()
    await asyncio.gather(task, return_exceptions=True)


def _retry_delay(attempt: int) -> int:
    return min(2 ** max(1, int(attempt)), 300)


async def execute_ready_background_job(job_id: str) -> dict[str, Any] | None:
    """Use the same durable claim for immediate adapter delivery and worker work."""
    configuration = load_worker_configuration()
    current = get_background_job(job_id)
    if current is None:
        return None
    claimed = claim_background_job_record(
        job_id, expected_version=int(current["version"]), worker_id="bot.prompt",
        claim_token=uuid.uuid4().hex, attempt_id=uuid.uuid4().hex,
        lease_seconds=configuration.lease_seconds,
        global_concurrency_limit=configuration.concurrency,
    )
    if claimed is None:
        return None
    return await execute_claimed_background_job(claimed, configuration=configuration)


async def execute_claimed_background_job(
    claimed_record: Mapping[str, Any],
    *,
    configuration: WorkerConfiguration | None = None,
) -> dict[str, Any]:
    """Execute one owned claim, heartbeat it, and settle exactly once."""
    config = configuration or load_worker_configuration()
    job = hydrate_background_job(
        claimed_record, tolerate_invalid=True
    ) or dict(claimed_record)
    job_id = str(job["job_id"])
    claim_token = str(job["claim_token"])
    running = mark_background_job_running_record(job_id, claim_token=claim_token)
    if running is None:
        raise RuntimeError("background job claim was lost before execution")
    job = hydrate_background_job(running, tolerate_invalid=True) or running
    if bool(job.get("cancellation_requested")):
        return settle_background_job(
            job, claim_token=claim_token, state="canceled",
            error_classification="canceled", error_code="canceled",
            error_detail="Cancellation was requested before the handler started.",
        )
    if job.get("invalid_persisted_json"):
        return settle_background_job(
            job,
            claim_token=claim_token,
            state="terminal_failed",
            error_classification="terminal",
            error_code="invalid_job_payload",
            error_detail="The persisted job payload is invalid.",
        )
    try:
        definition = get_job_handler_definition(job["job_type"])
    except ValueError:
        definition = None
    if definition is None:
        return settle_background_job(
            job,
            claim_token=claim_token,
            state="terminal_failed",
            error_classification="terminal",
            error_code="handler_unavailable",
            error_detail="The registered background job handler is unavailable.",
        )
    if int(job.get("payload_version") or 0) != int(definition.payload_version):
        return settle_background_job(
            job,
            claim_token=claim_token,
            state="terminal_failed",
            error_classification="terminal",
            error_code="payload_version_unavailable",
            error_detail="The persisted job payload version has no active handler.",
        )
    try:
        validated_payload = definition.payload_validator(job["payload"])
        if not isinstance(validated_payload, Mapping):
            raise TypeError("job payload validator must return an object")
        job["payload"] = dict(validated_payload)
    except (TypeError, ValueError):
        return settle_background_job(
            job,
            claim_token=claim_token,
            state="terminal_failed",
            error_classification="terminal",
            error_code="invalid_job_payload",
            error_detail="The persisted job payload no longer validates.",
        )
    except Exception as exc:
        return settle_background_job(
            job, claim_token=claim_token, state="terminal_failed",
            error_classification="terminal", error_code="payload_validator_error",
            error_detail=type(exc).__name__,
        )
    context = JobExecutionContext(
        job=job,
        payload=job["payload"],
        worker_id=str(job["worker_id"]),
        claim_token=claim_token,
        lease_seconds=config.lease_seconds,
    )
    handler_task = asyncio.create_task(
        definition.handler(context), name=f"job-handler-{job_id[:12]}"
    )
    started = time.monotonic()
    timeout_seconds = int(job["timeout_seconds"])
    cancellation_requested = False
    try:
        while not handler_task.done():
            elapsed = time.monotonic() - started
            remaining = timeout_seconds - elapsed
            if remaining <= 0:
                await _cancel_task(handler_task)
                if definition.replay_safe and int(job["attempts"]) < int(job["max_attempts"]):
                    return settle_background_job(
                        job,
                        claim_token=claim_token,
                        state="retryable_failed",
                        error_classification="timeout",
                        error_code="job_timeout",
                        error_detail="The replay-safe job exceeded its timeout.",
                        retry_delay_seconds=_retry_delay(int(job["attempts"])),
                    )
                return settle_background_job(
                    job,
                    claim_token=claim_token,
                    state="terminal_failed",
                    error_classification=(
                        "timeout" if definition.replay_safe else "ambiguous_external_effect"
                    ),
                    error_code=(
                        "job_timeout" if definition.replay_safe else "ambiguous_external_effect"
                    ),
                    error_detail="The timed-out job cannot be replayed safely.",
                )
            done, _ = await asyncio.wait(
                {handler_task},
                timeout=min(config.heartbeat_interval_seconds, remaining),
            )
            if done:
                break
            current = heartbeat_background_job_record(
                job_id,
                claim_token=claim_token,
                lease_seconds=config.lease_seconds,
            )
            if current is None:
                await _cancel_task(handler_task)
                raise RuntimeError("background job lease was lost during execution")
            if bool(current.get("cancellation_requested")):
                cancellation_requested = True
                await _cancel_task(handler_task)
                return settle_background_job(
                    job,
                    claim_token=claim_token,
                    state="canceled",
                    error_classification="canceled",
                    error_code="canceled",
                    error_detail="Cancellation was requested while the job was running.",
                )
        value = await handler_task
        if value is None:
            value = {}
        if not isinstance(value, Mapping):
            raise TerminalJobError(
                "invalid_job_result", "Background job handlers must return an object."
            )
        return settle_background_job(
            job,
            claim_token=claim_token,
            state="completed",
            result_reference=dict(value),
        )
    except RetryableJobError as exc:
        await _cancel_task(handler_task)
        if int(job["attempts"]) < int(job["max_attempts"]):
            return settle_background_job(
                job,
                claim_token=claim_token,
                state="retryable_failed",
                error_classification="retryable",
                error_code=exc.code,
                error_detail=exc.detail,
                retry_delay_seconds=exc.retry_after_seconds,
            )
        return settle_background_job(
            job,
            claim_token=claim_token,
            state="terminal_failed",
            error_classification="terminal",
            error_code="attempts_exhausted",
            error_detail=exc.detail,
        )
    except TerminalJobError as exc:
        await _cancel_task(handler_task)
        return settle_background_job(
            job,
            claim_token=claim_token,
            state="terminal_failed",
            error_classification="terminal",
            error_code=exc.code,
            error_detail=exc.detail,
        )
    except asyncio.CancelledError:
        await _cancel_task(handler_task)
        current = get_background_job(job_id)
        requested = cancellation_requested or bool(
            current and current.get("cancellation_requested")
        )
        if requested:
            return settle_background_job(
                job,
                claim_token=claim_token,
                state="canceled",
                error_classification="canceled",
                error_code="canceled",
                error_detail="The running background job was canceled gracefully.",
            )
        if definition.replay_safe and int(job["attempts"]) < int(job["max_attempts"]):
            return settle_background_job(
                job,
                claim_token=claim_token,
                state="retryable_failed",
                error_classification="retryable",
                error_code="worker_stopped",
                error_detail="The replay-safe job was interrupted by worker shutdown.",
                retry_delay_seconds=1,
            )
        return settle_background_job(
            job,
            claim_token=claim_token,
            state="terminal_failed",
            error_classification="ambiguous_external_effect",
            error_code="ambiguous_external_effect",
            error_detail="Worker shutdown interrupted a job that is unsafe to replay.",
        )
    except Exception as exc:
        await _cancel_task(handler_task)
        logger.warning(
            "Background job failed terminally: job_id=%s type=%s attempt=%s error=%s",
            job_id,
            job["job_type"],
            job["attempts"],
            type(exc).__name__,
        )
        return settle_background_job(
            job,
            claim_token=claim_token,
            state="terminal_failed",
            error_classification="terminal",
            error_code="handler_error",
            error_detail=type(exc).__name__,
        )


class DurableWorker:
    """One worker process with bounded global concurrency and durable claims."""

    def __init__(
        self,
        *,
        worker_id: str | None = None,
        configuration: WorkerConfiguration | None = None,
    ) -> None:
        self.worker_id = str(worker_id or f"worker-{uuid.uuid4().hex}")
        self.configuration = configuration or load_worker_configuration()
        self._active: dict[str, asyncio.Task[dict[str, Any]]] = {}
        self._stop = asyncio.Event()
        self._last_cycle: dict[str, Any] = {}
        self._shutdown_complete = False

    @property
    def active_count(self) -> int:
        return sum(1 for task in self._active.values() if not task.done())

    def request_stop(self) -> None:
        self._stop.set()

    def execution_context(self) -> ExecutionContext:
        request_id = f"worker:{self.worker_id}:{uuid.uuid4().hex}"
        return ExecutionContext(actor_id=None, source="worker", request_id=request_id, correlation_id=request_id)

    async def recover(self) -> dict[str, Any]:
        initialize_core_job_handlers()
        schedule = recover_schedule_runtime(
            limit=self.configuration.schedule_batch_size
        )
        jobs = recover_background_job_runtime()
        workflow = await recover_workflow_runtime(
            limit=self.configuration.workflow_batch_size
        )
        access = process_access_lifecycle(
            limit=self.configuration.access_lifecycle_batch_size
        )
        marketing = {
            "lapsed": process_lapsed_access_campaign(
                execution=self.execution_context(),
                limit=self.configuration.marketing_batch_size
            ),
            "referrals": await process_pending_referral_rewards(
                execution=self.execution_context(),
                limit=self.configuration.marketing_batch_size
            ),
        }
        events = await recover_domain_event_runtime(
            limit=self.configuration.event_batch_size
        )
        payments = await recover_payment_runtime(
            execution=self.execution_context(),
            limit=self.configuration.payment_batch_size
        )
        result = {
            "schedule": schedule,
            "jobs": jobs,
            "workflow": workflow,
            "access": access.__dict__,
            "marketing": marketing,
            "events": events,
            "payments": payments.__dict__,
        }
        persist_worker_status(
            worker_id=self.worker_id,
            state="running",
            active_jobs=self.active_count,
            concurrency=self.configuration.concurrency,
            last_cycle=result,
        )
        return result

    async def _collect_finished(self) -> int:
        finished = 0
        for job_id, task in list(self._active.items()):
            if not task.done():
                continue
            finished += 1
            try:
                await task
            except asyncio.CancelledError:
                logger.warning(
                    "Background job task was canceled before settlement: job_id=%s",
                    job_id,
                )
            except Exception:
                logger.exception("Background job task escaped its settlement: job_id=%s", job_id)
            self._active.pop(job_id, None)
        return finished

    async def run_cycle(self) -> dict[str, Any]:
        finished = await self._collect_finished()
        recovery = {
            "jobs": recover_background_job_runtime(),
            "schedules": recover_scheduled_job_claims(
                max_attempts=SCHEDULE_DISPATCH_MAX_ATTEMPTS,
                limit=self.configuration.schedule_batch_size,
            ),
            "events": recover_event_claims(limit=self.configuration.event_batch_size),
            "workflows": recover_workflow_claims(limit=self.configuration.workflow_batch_size),
        }
        schedules = process_ready_schedules(
            limit=self.configuration.schedule_batch_size
        )
        access = process_access_lifecycle(
            limit=self.configuration.access_lifecycle_batch_size
        )
        marketing = {
            "lapsed": process_lapsed_access_campaign(
                execution=self.execution_context(),
                limit=self.configuration.marketing_batch_size
            ),
            "referrals": await process_pending_referral_rewards(
                execution=self.execution_context(),
                limit=self.configuration.marketing_batch_size
            ),
        }
        events = await process_pending_domain_events(
            limit=self.configuration.event_batch_size
        )
        workflows = await process_ready_workflow_runs(
            limit=self.configuration.workflow_batch_size
        )
        from bot.application.interaction_delivery import discover_initial_prompts

        discover_initial_prompts(limit=self.configuration.workflow_batch_size)
        payments = await process_due_payment_checks(
            limit=self.configuration.payment_batch_size,
        )
        expired_orders = expire_stale_orders(limit=self.configuration.payment_batch_size)
        from database.requests import expire_stock_reservations_record
        recovery["stock_reservations"] = {"released_orders": expire_stock_reservations_record(limit=self.configuration.payment_batch_size)}
        claimed_count = 0
        capacity = max(0, self.configuration.concurrency - self.active_count)
        if not self._stop.is_set() and capacity:
            candidates = list_claimable_background_job_ids(
                limit=max(capacity * 4, capacity)
            )
            for job_id in candidates:
                if claimed_count >= capacity:
                    break
                current = get_background_job(job_id)
                if current is None or job_id in self._active:
                    continue
                token = uuid.uuid4().hex
                claimed = claim_background_job_record(
                    job_id,
                    expected_version=int(current["version"]),
                    worker_id=self.worker_id,
                    claim_token=token,
                    attempt_id=uuid.uuid4().hex,
                    lease_seconds=self.configuration.lease_seconds,
                    global_concurrency_limit=self.configuration.concurrency,
                )
                if claimed is None:
                    continue
                self._active[job_id] = asyncio.create_task(
                    execute_claimed_background_job(
                        claimed,
                        configuration=self.configuration,
                    ),
                    name=f"gimnast-job-{job_id[:12]}",
                )
                claimed_count += 1
        result = {
            "finished": finished,
            "recovery": recovery,
            "claimed": claimed_count,
            "active": self.active_count,
            "schedules": schedules,
            "access": access.__dict__,
            "marketing": marketing,
            "events": events,
            "workflows": workflows,
            "payments": payments,
            "expired_orders": expired_orders,
        }
        self._last_cycle = result
        persist_worker_status(
            worker_id=self.worker_id,
            state="stopping" if self._stop.is_set() else "running",
            active_jobs=self.active_count,
            concurrency=self.configuration.concurrency,
            last_cycle=result,
        )
        return result

    async def run_forever(self) -> None:
        await self.recover()
        try:
            while not self._stop.is_set():
                await self.run_cycle()
                try:
                    await asyncio.wait_for(
                        self._stop.wait(),
                        timeout=self.configuration.poll_interval_seconds,
                    )
                except asyncio.TimeoutError:
                    continue
        finally:
            await self.shutdown()

    async def drain_once(self, *, max_cycles: int = 100) -> dict[str, Any]:
        await self.recover()
        last: dict[str, Any] = {}
        idle_cycles = 0
        for _ in range(max(1, min(int(max_cycles), 1000))):
            last = await self.run_cycle()
            schedules = last.get("schedules") or {}
            schedule_activity = sum(
                int(value)
                for group in schedules.values()
                if isinstance(group, Mapping)
                for value in group.values()
                if isinstance(value, int)
            )
            events = last.get("events") or {}
            event_activity = sum(
                int(value) for value in events.values() if isinstance(value, int)
            )
            payments = last.get("payments") or {}
            payment_activity = sum(
                int(value) for value in payments.values() if isinstance(value, int)
            )
            access = last.get("access") or {}
            access_activity = sum(
                int(value) for value in access.values() if isinstance(value, int)
            )
            marketing = last.get("marketing") or {}
            marketing_activity = sum(
                int(value)
                for group in marketing.values()
                if isinstance(group, Mapping)
                for key, value in group.items()
                if key in {"issued", "applied", "failed"}
                and isinstance(value, int)
                and value > 0
            )
            cycle_activity = (
                int(last.get("finished", 0))
                + int(last.get("claimed", 0))
                + int(last.get("workflows", 0))
                + schedule_activity
                + event_activity
                + payment_activity
                + access_activity
                + marketing_activity
                + int(last.get("expired_orders", 0))
                + sum(
                    int(value)
                    for counts in (last.get("recovery") or {}).values()
                    for value in counts.values()
                )
            )
            if self.active_count == 0 and cycle_activity == 0:
                idle_cycles += 1
            else:
                idle_cycles = 0
            if idle_cycles >= 2:
                break
            await asyncio.sleep(0)
        await self._collect_finished()
        return last

    async def shutdown(self) -> None:
        if self._shutdown_complete:
            return
        self._stop.set()
        pending = [task for task in self._active.values() if not task.done()]
        if pending:
            done, remaining = await asyncio.wait(
                pending, timeout=self.configuration.shutdown_grace_seconds
            )
            del done
            for task in remaining:
                task.cancel()
            if remaining:
                await asyncio.gather(*remaining, return_exceptions=True)
        await self._collect_finished()
        persist_worker_status(
            worker_id=self.worker_id,
            state="stopped",
            active_jobs=0,
            concurrency=self.configuration.concurrency,
            last_cycle=self._last_cycle,
        )
        self._shutdown_complete = True


__all__ = [
    "DurableWorker",
    "JobExecutionContext",
    "RetryableJobError",
    "TerminalJobError",
    "WorkerConfiguration",
    "execute_claimed_background_job",
    "load_worker_configuration",
]
