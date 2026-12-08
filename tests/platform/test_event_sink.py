import uuid
from types import SimpleNamespace as S

import pytest
from sqlalchemy import select
from sqlalchemy.exc import OperationalError

from browser_agent import models
from browser_agent.execution.artifacts import AsyncArtifactStore
from browser_agent.execution.event_sink import SqlAlchemyEventSink
from browser_agent.execution.steps import StepTracker
from browser_agent.services.tasks import latest_attempt_steps
from browser_agent.storage import LocalArtifactStore
from tests.platform.conftest import TENANT, event

U = "/artifacts/task/screenshot-abc.png"


def make_sink(db, task_id, steps=2, attempt=1):
    step_ids = {}
    with db() as s:
        for n in range(1, steps + 1):
            row = models.TaskStep(task_id=task_id, step_no=n, action_type="goto" if n == 1 else "click",
                                  instruction="x", status="created", input_data={}, output_data={"attempt": attempt})
            s.add(row)
            s.flush()
            step_ids[n] = row.id
        s.commit()
    tracker = StepTracker()
    sink = SqlAlchemyEventSink(db, task_id=task_id, tenant_id=TENANT, actor="worker", correlation_id="corr-1",
                               attempt=attempt, tracker=tracker, step_ids=step_ids, backend="local")
    return sink, tracker


def step(db, n):
    with db() as s:
        return s.execute(select(models.TaskStep).where(models.TaskStep.step_no == n)).scalar_one()


def audits(db):
    with db() as s:
        return list(s.execute(select(models.AuditLog).order_by(models.AuditLog.created_at)).scalars())


def artifact(db, uri):
    with db() as s:
        return s.execute(select(models.TaskArtifact).where(models.TaskArtifact.uri == uri)).scalar_one()


def raising(exc_type):
    def _raise(*a, **k):
        raise exc_type("stmt", {}, Exception("db down"))
    return _raise


async def test_completed_action_updates_its_step_row_as_it_happens(db, seed_task):
    sink, tracker = make_sink(db, seed_task(db))
    tracker.bind("r1", 1, "goto")
    await sink.emit(event("action.requested", {"request": {"id": "r1", "kind": "goto", "target": "http://x"}}))
    assert step(db, 1).status == "running" and step(db, 1).started_at is not None
    await sink.emit(event("action.completed", {"request_id": "r1", "kind": "goto", "duration_ms": 41.5,
                                                "value": 200, "artifact_uri": None, "healed": None}, seq=2))
    row = step(db, 1)
    assert row.status == "completed" and row.output_data["duration_ms"] == 41.5 and row.output_data["attempt"] == 1
    assert row.output_data["value"] == 200 and row.output_data["span_id"]
    assert step(db, 2).status == "created"
    assert [a.action for a in audits(db)] == ["guard.action.requested", "guard.action.completed"]
    assert audits(db)[1].payload["seq"] == 2 and audits(db)[1].payload["step_no"] == 1
    assert audits(db)[1].payload["attempt"] == 1 and audits(db)[1].payload["correlation_id"] == "corr-1"
    assert sink.observations == [{"step_no": 1, "action": "goto", "target": "http://x", "duration_ms": 41.5,
                                  "value": 200}]


async def test_failed_action_marks_only_its_step_and_sets_last_error(db, seed_task):
    sink, tracker = make_sink(db, seed_task(db))
    tracker.bind("r2", 2, "click")
    await sink.emit(event("action.requested", {"request": {"id": "r2", "kind": "click", "target": "#x"}}))
    await sink.emit(event("action.failed", {"request_id": "r2", "kind": "click", "duration_ms": 2001.0,
                                             "error": "TimeoutError: waiting for #x", "error_type": "TimeoutError"}, seq=2))
    row = step(db, 2)
    assert row.status == "failed" and "waiting for #x" in row.error_message and row.completed_at is not None
    assert row.output_data["error_type"] == "TimeoutError" and row.output_data["duration_ms"] == 2001.0
    assert step(db, 1).status == "created"
    assert sink.last_error == {"type": "TimeoutError", "message": "TimeoutError: waiting for #x", "step_no": 2}
    assert sink.observations[0]["error"] == "TimeoutError: waiting for #x"


async def test_denied_or_blocked_request_fails_its_step(db, seed_task):
    sink, tracker = make_sink(db, seed_task(db))
    tracker.bind("r1", 1, "goto")
    await sink.emit(event("action.requested", {"request": {"id": "r1", "kind": "goto"}}))
    await sink.emit(event("navigation.blocked", {"url": "http://evil.test/", "resource_type": "document",
                                                  "request_id": "r1", "main_frame": True}, seq=2))
    assert step(db, 1).status == "failed" and "http://evil.test/" in step(db, 1).error_message
    assert sink.last_error["type"] == "NavigationBlocked" and sink.last_error["step_no"] == 1


async def test_screenshot_artifact_links_to_its_own_step(db, seed_task):
    sink, tracker = make_sink(db, seed_task(db))
    tracker.bind("r1", 1, "goto")
    await sink.emit(event("action.completed", {"request_id": "r1", "kind": "goto", "duration_ms": 5.0,
                                                "value": 200, "artifact_uri": None, "healed": None}))
    tracker.bind("r2", 2, "screenshot")
    await sink.emit(event("artifact.written", {"artifact_type": "screenshot", "uri": U, "sha256": "ab" * 32,
                                                "content_type": "image/png", "size_bytes": 10, "unredacted": False}, seq=2))
    await sink.emit(event("action.completed", {"request_id": "r2", "kind": "screenshot", "duration_ms": 7.0,
                                                "value": None, "artifact_uri": U, "healed": None}, seq=3))
    assert step(db, 2).output_data["screenshot_artifact_id"] == sink.artifact_ids[U]
    assert "screenshot_artifact_id" not in step(db, 1).output_data
    row = artifact(db, U)
    assert row.metadata_["redaction"] == {"status": "applied", "strategy": "browser_guard"}
    assert row.step_id == step(db, 2).id and row.metadata_["backend"] == "local"
    assert row.metadata_["media_type"] == "image/png" and row.metadata_["unredacted"] is False
    written = [a for a in audits(db) if a.action == "task.artifact_written"]
    assert written and written[0].payload["seq"] == 2 and written[0].payload["unredacted"] is False
    assert "guard.artifact.written" not in [a.action for a in audits(db)]


async def test_trace_artifact_is_stored_as_unredacted(db, seed_task):
    sink, _ = make_sink(db, seed_task(db))
    await sink.emit(event("artifact.written", {"artifact_type": "trace", "uri": "/t.zip", "sha256": "x",
                                                "content_type": "application/zip", "size_bytes": 3, "unredacted": True}))
    row = artifact(db, "/t.zip")
    assert row.metadata_["unredacted"] is True and row.metadata_["redaction"]["status"] == "not_applied"
    assert row.step_id is None


async def test_storage_state_event_writes_no_artifact_row(db, seed_task):
    sink, _ = make_sink(db, seed_task(db))
    await sink.emit(event("artifact.written", {"artifact_type": "storage_state", "uri": "vault://t/portal",
                                                "sha256": None, "content_type": "application/json",
                                                "size_bytes": None, "unredacted": False, "encrypted": True}))
    with db() as s:
        assert s.execute(select(models.TaskArtifact)).first() is None
    assert [a.action for a in audits(db)] == ["task.artifact_written"]


async def test_resume_and_human_action_are_collected(db, seed_task):
    sink, _ = make_sink(db, seed_task(db))
    await sink.emit(event("control.paused", {"operator": "op@example.com", "reason": "check"}))
    await sink.emit(event("human.action", {"action": "click", "operator": "op@example.com", "source": "human"}, seq=2))
    await sink.emit(event("control.resumed", {"operator": "op@example.com", "duration_seconds": 1.5}, seq=3))
    assert sink.human_actions == 1
    assert sink.interventions[0]["duration_seconds"] == 1.5 and sink.interventions[0]["operator"] == "op@example.com"
    assert sink.interventions[0]["resumed_at"]


async def test_healed_action_is_recorded_on_its_step(db, seed_task):
    sink, tracker = make_sink(db, seed_task(db))
    tracker.bind("r2", 2, "click")
    healed = {"target": "#go", "original_target": "#old", "strategy": "text", "confidence": 0.9}
    await sink.emit(event("action.healed", {"request_id": "r2", "original_target": "#old", "target": "#go",
                                             "strategy": "text", "confidence": 0.9}))
    await sink.emit(event("action.completed", {"request_id": "r2", "kind": "click", "duration_ms": 3.0,
                                                "value": None, "artifact_uri": None, "healed": healed}, seq=2))
    out = step(db, 2).output_data
    assert out["self_healed"] is True and out["self_healing"] == healed
    assert sink.healed[0]["step_no"] == 2 and sink.observations[0]["self_healed"] is True


async def test_database_error_propagates(db, seed_task):
    sink, _ = make_sink(db, seed_task(db))
    sink._session.commit = raising(OperationalError)
    with pytest.raises(Exception):
        await sink.emit(event("session.started", {}))


async def test_note_step_merges_into_output_data(db, seed_task):
    sink, _ = make_sink(db, seed_task(db))
    sink.note_step(1, {"dom_summary": "URL: x"})
    assert step(db, 1).output_data == {"attempt": 1, "dom_summary": "URL: x"}


def test_latest_attempt_steps_hides_earlier_attempts():
    rows = [S(step_no=1, output_data={"attempt": 1}), S(step_no=1, output_data={"attempt": 2}),
            S(step_no=2, output_data={"attempt": 2})]
    assert [(r.step_no, r.output_data["attempt"]) for r in latest_attempt_steps(rows)] == [(1, 2), (2, 2)]
    assert latest_attempt_steps([S(step_no=1, output_data={})])[0].step_no == 1
    assert latest_attempt_steps([]) == []


async def test_async_artifact_store_round_trip(tmp_path):
    store = AsyncArtifactStore(LocalArtifactStore(tmp_path))
    a = await store.write("task-1", "html", b"<p>x</p>", suffix=".html", content_type="text/html",
                          metadata={"unredacted": False})
    assert a.metadata["backend"] == "local" and a.metadata["unredacted"] is False
    assert await store.read(a.uri) == b"<p>x</p>" and store.backend == "local"
