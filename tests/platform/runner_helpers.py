"""Helpers for tests that run a task through TaskRunner against the local site."""

from __future__ import annotations

import tempfile
from types import SimpleNamespace

from sqlalchemy import select

from browser_agent import models
from browser_agent.llm import HeuristicPlanner
from browser_agent.planner import PLANNER_VERSION
from browser_agent.runner import TaskRunner


def default_settings(**overrides):
    values = dict(
        kms_provider="local", kms_master_key="0123456789abcdef0123456789abcdef", kms_key_id="local-kek-v1",
        kms_region="us-east-1", vault_addr="", vault_token="", self_healing_enabled=True, self_healing_threshold=0.65,
        dlp_enabled=True, dlp_mask_passwords=True, dlp_redact_tokens=True, remote_takeover_timeout_seconds=300,
        remote_takeover_enabled=False, live_broadcast_enabled=False, reliability_store="memory", artifact_backend="local",
    )
    values.update(overrides)
    return SimpleNamespace(**values)


def run(db, task_id, site, *, settings=None, artifact_path=None, allowed_domains=None, timeout_seconds=10, **kw):
    session = db()
    try:
        task = session.get(models.Task, task_id)
        runner = TaskRunner(
            session=session,
            artifact_base_path=artifact_path or tempfile.mkdtemp(prefix="ba-platform-"),
            headless=True,
            allowed_domains=set(site.allow_domains) if allowed_domains is None else allowed_domains,
            timeout_seconds=timeout_seconds,
            record_video=False,
            session_factory=db,
            settings=settings or default_settings(),
            **kw,
        )
        result = runner.run(task)
        session.commit()
        return result
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def use_plan(monkeypatch, plan):
    def _plan(self, task):
        return {"goal": task.get("title"), "version": PLANNER_VERSION, "source": "heuristic", "steps": list(plan),
                "risk_level": "low"}

    monkeypatch.setattr(HeuristicPlanner, "plan", _plan)


def load(db, task_id):
    with db() as s:
        task = s.get(models.Task, task_id)
        steps = sorted(task.steps, key=lambda r: r.step_no)
        _ = list(task.artifacts)
        return task, steps


def all_steps(db, task_id):
    with db() as s:
        return list(s.execute(select(models.TaskStep).where(models.TaskStep.task_id == task_id)).scalars())


def audit_actions(db, task_id):
    with db() as s:
        rows = s.execute(select(models.AuditLog).where(models.AuditLog.entity_id == str(task_id))
                         .order_by(models.AuditLog.created_at)).scalars()
        return [r.action for r in rows]


def evaluation(db, task_id):
    with db() as s:
        return s.execute(select(models.Evaluation).where(models.Evaluation.task_id == task_id)).scalars().first()


def goto(site, page="/index.html"):
    return {"action": "goto", "url": site.allowed + page}
