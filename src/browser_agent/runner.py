from __future__ import annotations

import asyncio
import logging
import threading
import time
import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy.orm import Session, sessionmaker

from browser_guard import HeuristicLocatorResolver, LocalBrowserProvider, Redactor, SessionConfig
from browser_guard.guards import DEFAULT_MASK_SELECTORS

from . import models
from .audit import write_audit
from .config import get_settings
from .evaluator import evaluate_execution
from .execution.approval import BrokerApprovalGate, get_approval_broker
from .execution.artifacts import AsyncArtifactStore
from .execution.event_sink import SqlAlchemyEventSink
from .execution.fencing import LockGuardedControl, RunSuperseded, new_run_id, owns_run
from .execution.live import get_live_hub
from .execution.policy import StepApprovalPolicy
from .execution.session_run import RunOutcome, run_governed
from .execution.steps import StepTracker
from .execution.vault import build_session_vault
from .llm import HeuristicPlanner
from .metrics import TASK_DURATION, TASK_EXECUTED
from .planner import PlanValidationError, build_planner_metadata, validate_caller_plan
from .services.artifacts import build_artifact_store
from .services.tasks import add_step, mark_task_failed, set_task_status, set_task_status_with_audit
from .skillhub import SkillHub

_ENGINES = ("chromium", "firefox", "webkit")

logger = logging.getLogger(__name__)


class TaskRunner:
    """Database bookkeeping around one run of a task's plan through a GovernedSession."""

    def __init__(
        self,
        session: Session,
        artifact_base_path: str,
        headless: bool,
        allowed_domains: set[str],
        timeout_seconds: int = 120,
        worker_actor: str = "worker",
        record_video: bool = True,
        *,
        session_factory=None,
        settings=None,
        control=None,
        frame_sink=None,
        attempt: int = 1,
        lock_lost: threading.Event | None = None,
    ):
        self.session = session
        self.settings = settings or get_settings()
        self.artifact_store = build_artifact_store(artifact_base_path, self.settings)
        self.headless = headless
        self.timeout_seconds = timeout_seconds
        self.record_video = record_video
        self.allowed_domains = allowed_domains
        self.planner = HeuristicPlanner()
        self.worker_actor = worker_actor
        self.session_factory = session_factory or sessionmaker(
            bind=session.get_bind(), autoflush=False, autocommit=False, future=True
        )
        # With a lock_lost flag the session receives an abort (reason lock_lost) once the worker loses the task lock.
        self.control = LockGuardedControl(control, lock_lost) if lock_lost is not None else control
        self.frame_sink = frame_sink
        self.attempt = attempt
        self.lock_lost = lock_lost
        self.run_id: str | None = None

    # ----------------------------------------------------------------- planning

    def _build_plan(self, task: models.Task) -> list[dict]:
        metadata = task.metadata_ or {}
        planner_block = metadata.get("planner") or {}
        if planner_block.get("source") == "caller":
            # A caller plan is executed as given; it never falls back (PlanValidationError is terminal).
            plan = validate_caller_plan(metadata.get("plan"))
            return self._resolve_skills(task, plan, dict(planner_block))
        plan = self.planner.plan({
            "title": task.title,
            "instructions": task.instructions,
            "risk_level": task.risk_level,
            "metadata": task.metadata_,
        })
        planner_metadata = build_planner_metadata(
            plan,
            {"title": task.title, "risk_level": task.risk_level, "metadata": task.metadata_},
        )
        if planner_metadata["planner"]["fallback_used"]:
            write_audit(
                self.session, task.tenant_id, self.worker_actor, "task.plan_fallback_used", "task", str(task.id),
                {"validation_errors": planner_metadata["planner"]["validation_errors"],
                 "correlation_id": task.correlation_id},
            )
        return self._resolve_skills(task, planner_metadata["plan"], planner_metadata["planner"])

    def _resolve_skills(self, task: models.Task, plan: list[dict], planner: dict) -> list[dict]:
        resolved_plan = resolve_plan_step_skills(plan, tenant_id=task.tenant_id, skillhub=SkillHub(self.session))
        unresolved = [step["skill"]["name"] for step in resolved_plan if not step.get("skill", {}).get("resolved")]
        planner = {**planner, "skill_resolution": {"unresolved": unresolved, "unresolved_count": len(unresolved)}}
        task.metadata_ = {**(task.metadata_ or {}), "planner": planner, "plan": resolved_plan}
        if unresolved:
            write_audit(
                self.session, task.tenant_id, self.worker_actor, "task.skill_resolution", "task", str(task.id),
                {"resolved": False, "unresolved": unresolved, "correlation_id": task.correlation_id},
            )
        return resolved_plan

    # ----------------------------------------------------------------- session config

    def _engine(self, task: models.Task) -> str:
        return str((task.metadata_ or {}).get("browser_engine") or task.browser_engine or "chromium")

    def _session_config(self, task: models.Task, sink: SqlAlchemyEventSink, store: AsyncArtifactStore) -> SessionConfig:
        settings = self.settings
        metadata = task.metadata_ or {}
        dlp_enabled = bool(getattr(settings, "dlp_enabled", True))
        mask = DEFAULT_MASK_SELECTORS if dlp_enabled and getattr(settings, "dlp_mask_passwords", True) else ()
        resolver = (
            HeuristicLocatorResolver(float(settings.self_healing_threshold))
            if getattr(settings, "self_healing_enabled", True) else None
        )
        redactor = Redactor(enabled=dlp_enabled and bool(getattr(settings, "dlp_redact_tokens", True)))
        approval_timeout = float(getattr(settings, "action_approval_timeout_seconds", 300))
        # The gate redacts its pending record itself: the core hands it the raw request.
        approval_gate = BrokerApprovalGate(
            get_approval_broker(settings), task_id=str(task.id), redactor=redactor, tracker=sink.tracker,
            live_hub=get_live_hub(settings), timeout_seconds=approval_timeout,
        )
        return SessionConfig(
            allow_domains=sorted(self.allowed_domains),
            session_id=str(task.id),
            labels={"task_id": str(task.id), "tenant_id": str(task.tenant_id), "attempt": str(self.attempt)},
            browser=LocalBrowserProvider(self._engine(task), headless=self.headless),
            event_sink=sink,
            artifact_store=store,
            action_timeout_seconds=float(self.timeout_seconds),
            record_video=bool(metadata.get("record_video", self.record_video)),
            record_trace=bool(metadata.get("record_trace", False)),
            resolver=resolver,
            mask_selectors=mask,
            redactor=redactor,
            policy=StepApprovalPolicy(),
            approval_gate=approval_gate,
            approval_timeout_seconds=approval_timeout,
            on_heal=str(getattr(settings, "self_healing_on_heal", "allow")),
            # Built only when the task uses the vault, so a KMS problem fails session tasks, not every task.
            vault=build_session_vault(self.session_factory, self.artifact_store, settings,
                                      tenant_id=task.tenant_id, task_id=task.id)
            if metadata.get("use_session") or metadata.get("save_session_as") else None,
            use_session=metadata.get("use_session") or None,
            pause_timeout_seconds=float(getattr(settings, "remote_takeover_timeout_seconds", 300)),
            control=self.control,
            frame_sink=self.frame_sink,
            max_actions=None,
            max_duration_seconds=None,
        )

    # ----------------------------------------------------------------- run

    def run(self, task: models.Task) -> dict:
        started = time.monotonic()
        self.run_id = None
        plan_error: PlanValidationError | None = None
        try:
            plan = self._build_plan(task)
        except PlanValidationError as exc:
            plan_error = exc
        if self.lock_lost is not None and self.lock_lost.is_set():
            # The lock went while planning (or before): never claim the task.
            task_id, tenant_id = task.id, task.tenant_id
            self.session.rollback()
            self._discard(task_id, tenant_id, None, "lock_lost")
        if plan_error is not None:
            return self._failed(task, {"type": "PlanValidationError",
                                       "message": f"invalid caller plan: {plan_error.errors}", "step_no": None},
                                started)

        set_task_status_with_audit(self.session, task, "executing", action="task.execution_started",
                                   actor=self.worker_actor, payload={"attempt": self.attempt})
        task.started_at = datetime.now(timezone.utc)
        run_id = self.run_id = new_run_id()
        metadata = dict(task.metadata_ or {})
        metadata["reliability"] = {**(metadata.get("reliability") or {}), "attempt": self.attempt, "run_id": run_id}
        task.metadata_ = metadata
        self.session.add(task)
        step_ids: dict[int, uuid.UUID] = {}
        for step_no, step in enumerate(plan, start=1):
            row = add_step(self.session, task=task, step_no=step_no, action_type=step["action"],
                           instruction=f"Execute {step['action']}", target=step.get("target") or step.get("url"),
                           input_data=step)
            row.output_data = {"attempt": self.attempt}
            step_ids[step_no] = row.id
        self.session.commit()

        tracker = StepTracker()
        store = AsyncArtifactStore(self.artifact_store)
        sink = SqlAlchemyEventSink(
            self.session_factory, task_id=task.id, tenant_id=task.tenant_id, actor=self.worker_actor,
            correlation_id=task.correlation_id, attempt=self.attempt, tracker=tracker, step_ids=step_ids,
            backend=store.backend, trace_context=(task.metadata_ or {}).get("trace_context"), run_id=run_id,
        )
        config = self._session_config(task, sink, store)
        hub_tracker_owner = self.frame_sink if hasattr(self.frame_sink, "tracker") else None
        if hub_tracker_owner is not None:
            hub_tracker_owner.tracker = tracker
        try:
            outcome = asyncio.run(run_governed(
                config=config,
                plan=plan,
                start_url=(task.metadata_ or {}).get("start_url"),
                save_session_as=(task.metadata_ or {}).get("save_session_as") or None,
                sink=sink,
                tracker=tracker,
            ))
        except Exception as exc:
            # A sink that found the run superseded surfaces here as AuditUnavailable (audit_failure="block").
            self._ensure_owner(task, run_id, cause=exc)
            raise
        finally:
            sink.close()
            if self.control is not None and hasattr(self.control, "clear"):
                try:
                    self.control.clear(str(task.id))
                except Exception as exc:  # a stale command expires on its own (one hour)
                    logger.warning("task %s: control channel not cleared: %s", task.id, exc)
        self._ensure_owner(task, run_id)
        self.session.expire_all()
        return self._finish(task, outcome, sink, config, started)

    def _ensure_owner(self, task: models.Task, run_id: str, cause: BaseException | None = None) -> None:
        """Raise RunSuperseded, after one task.stale_run_discarded audit row, when this run lost the task."""
        if self.lock_lost is not None and self.lock_lost.is_set():
            reason = "lock_lost"
        else:
            with self.session_factory() as s:
                if owns_run(s, task.id, run_id):
                    return
            reason = "superseded"
        self._discard(task.id, task.tenant_id, run_id, reason, cause)

    def _commit_owned(self, task: models.Task) -> None:
        """Commit the run's final write only if the task still carries this run's run_id.

        The check locks the task row (SELECT ... FOR UPDATE) in the same transaction as the write,
        so a recovery that clears run_id either lands first (and this write is dropped) or waits.
        """
        if self.run_id is None:
            self.session.commit()
            return
        with self.session.no_autoflush:  # read the stored row, not this session's pending write
            owned = owns_run(self.session, task.id, self.run_id, for_update=True)
        if owned:
            self.session.commit()
            return
        task_id, tenant_id = task.id, task.tenant_id
        self.session.rollback()
        self._discard(task_id, tenant_id, self.run_id, "superseded")

    def _discard(self, task_id: uuid.UUID, tenant_id: uuid.UUID, run_id: str | None, reason: str,
                 cause: BaseException | None = None) -> None:
        """Write one task.stale_run_discarded audit row in a fresh session and raise RunSuperseded."""
        with self.session_factory() as s:
            write_audit(s, tenant_id, self.worker_actor, "task.stale_run_discarded", "task", str(task_id),
                        {"run_id": run_id, "attempt": self.attempt, "reason": reason})
            s.commit()
        logger.warning("task %s: run %s discarded (%s)", task_id, run_id, reason)
        raise RunSuperseded(f"task {task_id}: run {run_id} discarded ({reason})") from cause

    def _finish(self, task: models.Task, outcome: RunOutcome, sink: SqlAlchemyEventSink, config: SessionConfig,
                started: float) -> dict:
        if outcome.status == "aborted":
            return self._aborted(task, outcome)
        if outcome.status == "failed":
            return self._failed(task, outcome.error or {"type": "TaskFailed", "message": "task failed",
                                                        "step_no": None}, started)
        return self._complete(task, outcome, sink, config, started)

    def _aborted(self, task: models.Task, outcome: RunOutcome) -> dict:
        task.completed_at = datetime.now(timezone.utc)
        set_task_status(self.session, task, "aborted")
        task.metadata_ = {**(task.metadata_ or {}), "aborted": True, "abort_reason": outcome.abort_reason}
        self.session.add(task)
        write_audit(self.session, task.tenant_id, self.worker_actor, "task.aborted", "task", str(task.id),
                    {"reason": outcome.abort_reason, "attempt": self.attempt, "correlation_id": task.correlation_id})
        self._commit_owned(task)
        return task.metadata_

    def _failed(self, task: models.Task, error: dict, started: float) -> dict:
        """A deterministic failure: terminal, no retry, no DLQ."""
        checks = [{"check": "execution_completed", "passed": False, "error_type": error.get("type"),
                   "step_no": error.get("step_no")}]
        self.session.add(models.Evaluation(task_id=task.id, evaluator_ver="1.0.0", score=0, verdict="fail",
                                           checks=checks))
        write_audit(self.session, task.tenant_id, self.worker_actor, "task.evaluated", "task", str(task.id),
                    {"score": 0, "verdict": "fail", "correlation_id": task.correlation_id})
        task.metadata_ = {**(task.metadata_ or {}),
                          "evaluation": {"score": 0, "verdict": "fail", "checks": checks}}
        mark_task_failed(self.session, task, _step_failure(error), actor=self.worker_actor,
                         duration_seconds=time.monotonic() - started)
        task.metadata_ = {**(task.metadata_ or {}),
                          "error": {"type": error.get("type"), "message": error.get("message"),
                                    "step_no": error.get("step_no")}}
        self.session.add(task)
        self._commit_owned(task)
        return task.metadata_

    def _complete(self, task: models.Task, outcome: RunOutcome, sink: SqlAlchemyEventSink, config: SessionConfig,
                  started: float) -> dict:
        settings = self.settings
        healed = list(sink.healed)
        if healed:
            write_audit(self.session, task.tenant_id, self.worker_actor, "task.self_healed", "task", str(task.id),
                        {"healed_count": len(healed), "healed_steps": healed, "correlation_id": task.correlation_id})
        intervened = bool(sink.interventions or sink.human_actions)
        if intervened:
            task.human_intervened = True
            write_audit(self.session, task.tenant_id, self.worker_actor, "task.human_intervened", "task", str(task.id),
                        {"interventions_count": len(sink.interventions), "interventions": sink.interventions,
                         "human_actions": sink.human_actions, "correlation_id": task.correlation_id})
        task.dlp_masked = bool(config.mask_selectors)
        task.browser_engine = self._engine(task)

        eval_result = evaluate_execution(
            {"metadata": task.metadata_},
            {"final_url": outcome.final_url, "html": outcome.html, "artifacts": sink.artifacts},
        )
        self.session.add(models.Evaluation(task_id=task.id, evaluator_ver="1.0.0", score=eval_result.score,
                                           verdict=eval_result.verdict, checks=eval_result.checks))
        write_audit(self.session, task.tenant_id, self.worker_actor, "task.evaluated", "task", str(task.id),
                    {"score": eval_result.score, "verdict": eval_result.verdict,
                     "correlation_id": task.correlation_id})
        task.completed_at = datetime.now(timezone.utc)
        final_status = "completed" if eval_result.verdict == "pass" else "review"
        set_task_status(self.session, task, final_status)
        video_id = next((a["id"] for a in sink.artifacts if a["type"] == "video"), None)
        dlp_enabled = bool(getattr(settings, "dlp_enabled", True))
        task.metadata_ = {
            **(task.metadata_ or {}),
            "browser_engine": task.browser_engine,
            "matrix_id": task.matrix_id,
            "human_intervened": task.human_intervened,
            "dlp_masked": task.dlp_masked,
            "browser_result": {"final_url": outcome.final_url, "title": outcome.title,
                               "observations": sink.observations},
            "evaluation": {"score": eval_result.score, "verdict": eval_result.verdict, "checks": eval_result.checks},
            **({"video_artifact_id": video_id} if video_id else {}),
            **({"self_healing": {"healed_count": len(healed), "details": healed}} if healed else {}),
            **({"remote_takeover": {"intervened": True, "interventions": sink.interventions,
                                    "human_actions": sink.human_actions}} if intervened else {}),
            "dlp": {
                "enabled": dlp_enabled,
                "mask": "context_init_script",
                "mask_selectors_count": len(config.mask_selectors),
                "redact_tokens": bool(config.redactor.enabled),
            },
        }
        self.session.add(task)
        write_audit(self.session, task.tenant_id, self.worker_actor,
                    "task.completed" if final_status == "completed" else "task.review_required", "task", str(task.id),
                    {"status": final_status, "correlation_id": task.correlation_id})
        self._commit_owned(task)
        TASK_EXECUTED.inc()
        TASK_DURATION.observe(time.monotonic() - started)
        return task.metadata_


def _step_failure(error: dict) -> Exception:
    """An exception whose class name is the recorded error type, for mark_task_failed."""
    name = str(error.get("type") or "TaskFailed")
    if not name.isidentifier():
        name = "TaskFailed"
    return type(name, (Exception,), {})(str(error.get("message") or name))


def _artifact_media_type(artifact_type: str) -> str:
    if artifact_type == "screenshot":
        return "image/png"
    if artifact_type == "html":
        return "text/html; charset=utf-8"
    if artifact_type == "video":
        return "video/webm"
    if artifact_type == "storage_state":
        return "application/json"
    return "application/octet-stream"


def _artifact_metadata(artifact: dict) -> dict:
    metadata = dict(artifact.get("metadata") or {})
    content_type = artifact.get("content_type") or metadata.get("content_type") or _artifact_media_type(artifact["type"])
    metadata["content_type"] = content_type
    metadata["media_type"] = content_type
    metadata["size_bytes"] = artifact.get("size_bytes", metadata.get("size_bytes"))
    metadata["backend"] = artifact.get("backend", metadata.get("backend", "local"))
    metadata.setdefault("retention", {"policy": "default", "expires_at": None})
    metadata.setdefault("redaction", {"status": "not_applied", "strategy": "noop"})
    return metadata


def resolve_plan_step_skills(steps: list[dict], *, tenant_id, skillhub: SkillHub) -> list[dict]:
    resolved_steps = []
    for step in steps:
        action = step["action"]
        skill_name = f"browser.{action}"
        requested_version = step.get("skill_version")
        skill = skillhub.resolve(tenant_id, skill_name, requested_version)
        resolved = dict(step)
        if skill:
            resolved["skill"] = {
                "name": skill.name,
                "version": skill.version,
                "entrypoint": skill.entrypoint,
                "resolved": True,
            }
        else:
            resolved["skill"] = {
                "name": skill_name,
                "version": requested_version,
                "entrypoint": f"builtin.browser.{action}",
                "resolved": False,
            }
        resolved_steps.append(resolved)
    return resolved_steps
