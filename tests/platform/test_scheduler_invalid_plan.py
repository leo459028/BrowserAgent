"""A schedule whose stored plan no longer validates is skipped; the other due schedules still run."""

import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from sqlalchemy import select

from browser_agent import models
from browser_agent.services.scheduler import evaluate_scheduled_tasks
from tests.platform.conftest import TENANT


class Bus:
    def publish(self, *args, **kwargs):
        return None


def _schedule(name, plan):
    return models.ScheduledTask(
        id=uuid.uuid4(), tenant_id=TENANT, name=name, cron_expression="*/5 * * * *", concurrency_policy="allow",
        is_active=True, next_run_at=datetime.now(timezone.utc) - timedelta(minutes=1),
        task_template={"title": name, "instructions": "scheduled", "risk_level": "low",
                       "metadata": {"domains": ["example.com"], "plan": plan}},
    )


def test_invalid_stored_plan_skips_only_that_schedule(db):
    goto = {"action": "goto", "url": "https://example.com"}
    bad = _schedule("too-long-wait", [goto, {"action": "wait_for", "target": "#x", "timeout_ms": 10 ** 9}])
    good = _schedule("fine", [goto])
    with db() as s:
        s.add_all([bad, good])
        s.commit()
    settings = SimpleNamespace(reliability_store="memory", worker_service_id=f"sched-{uuid.uuid4().hex[:6]}")
    with db() as s:
        result = evaluate_scheduled_tasks(s, Bus(), settings)
    assert result["dispatched"] == 1 and result["skipped"] == 1
    with db() as s:
        assert [t.title for t in s.execute(select(models.Task)).scalars()] == ["fine"]
        row = s.get(models.ScheduledTask, bad.id)
        assert row.next_run_at.replace(tzinfo=timezone.utc) > datetime.now(timezone.utc)
        audit = s.execute(select(models.AuditLog).where(models.AuditLog.entity_id == str(bad.id))).scalars().one()
        assert audit.action == "scheduled_task.skipped" and audit.payload["reason"] == "invalid_plan"
        assert audit.payload["errors"][0]["step_no"] == 2
