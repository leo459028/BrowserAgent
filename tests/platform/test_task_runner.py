import pytest
from browser_agent import models
from browser_agent.execution.session_run import RunOutcome
from browser_guard import LocalBrowserProvider, VaultError
from tests.platform.runner_helpers import audit_actions, goto, load, run, use_plan


def test_multi_step_plan_runs_with_real_per_step_durations(db, seed_task, site, monkeypatch):
    plan = [goto(site), {"action": "fill", "target": "#user", "value": "alice"},
            {"action": "wait", "ms": 300}, {"action": "extract_text", "target": "h1"}, {"action": "screenshot"}]
    task_id = seed_task(db, plan=plan)
    use_plan(monkeypatch, plan)
    run(db, task_id, site)
    task, steps = load(db, task_id)
    assert task.status == "completed" and [s.status for s in steps] == ["completed"] * 5
    durations = [s.output_data["duration_ms"] for s in steps]
    # time.monotonic() ticks every ~15.6 ms on Windows; allow one tick below the 300 ms wait.
    assert len(set(durations)) > 1 and durations[2] >= 300 - 20
    assert steps[4].output_data["screenshot_artifact_id"] and "screenshot_artifact_id" not in steps[0].output_data
    assert steps[3].output_data["value"] == "Index"
    assert steps[0].output_data["dom_summary"].startswith("URL: ") and steps[0].output_data["browser_engine"] == "chromium"
    assert {a.artifact_type for a in task.artifacts} == {"screenshot", "html"}
    assert task.metadata_["browser_result"]["final_url"].endswith("/index.html")
    assert task.metadata_["browser_result"]["title"] == "Governed Index"
    assert len(task.metadata_["browser_result"]["observations"]) == 5
    assert task.metadata_["reliability"]["attempt"] == 1
    assert task.metadata_["evaluation"]["verdict"] == "pass" and task.started_at and task.completed_at
    assert task.dlp_masked is True and task.metadata_["dlp"]["mask"] == "context_init_script"
    actions = audit_actions(db, task_id)
    assert "guard.session.started" in actions and "task.completed" in actions and "task.evaluated" in actions


def test_executing_status_is_committed_before_the_browser_starts(db, seed_task, site, monkeypatch):
    plan = [goto(site), {"action": "screenshot"}]
    task_id = seed_task(db, plan=plan)
    use_plan(monkeypatch, plan)
    seen = []

    async def fake_run_governed(**kwargs):
        with db() as s:
            seen.append(s.get(models.Task, task_id).status)
        return RunOutcome("ok", final_url=site.allowed + "/index.html", title="x", html="<p>x</p>")

    monkeypatch.setattr("browser_agent.runner.run_governed", fake_run_governed)
    run(db, task_id, site)
    assert seen == ["executing"]


def test_click_that_leaves_the_allowlist_is_blocked(db, seed_task, site, monkeypatch):
    plan = [goto(site), {"action": "click", "target": "#out"}, {"action": "wait", "ms": 500}]
    task_id = seed_task(db, plan=plan)
    use_plan(monkeypatch, plan)
    run(db, task_id, site)
    task, _ = load(db, task_id)
    assert "guard.navigation.blocked" in audit_actions(db, task_id)
    assert task.metadata_["browser_result"]["final_url"].startswith(site.allowed)


def test_revoked_use_session_never_starts_a_browser(db, seed_task, site, monkeypatch):  # Review Focus 3
    plan = [goto(site), {"action": "screenshot"}]
    task_id = seed_task(db, plan=plan, metadata={"use_session": "portal"})
    use_plan(monkeypatch, plan)

    async def no_browser(self):
        raise AssertionError("a browser was started")

    monkeypatch.setattr(LocalBrowserProvider, "acquire", no_browser)
    run(db, task_id, site)  # a vault failure is terminal (Task 6): the task fails, the run does not raise
    task, _ = load(db, task_id)
    assert task.status == "failed" and task.metadata_["error"]["type"] == VaultError.__name__


def test_self_healing_uses_the_configured_threshold(db, seed_task, site, monkeypatch):
    plan = [goto(site, "/healed.html"), {"action": "click", "target": "#btn-continue-old", "instruction": "click continue"}]
    task_id = seed_task(db, plan=plan)
    use_plan(monkeypatch, plan)
    run(db, task_id, site)
    task, steps = load(db, task_id)
    assert task.status == "completed" and steps[1].output_data["self_healed"] is True
    assert steps[1].output_data["self_healing"]["target"] == "#btn-continue-v2"
    assert "task.self_healed" in audit_actions(db, task_id)
    assert task.metadata_["self_healing"]["healed_count"] == 1


def test_firefox_task_runs_on_firefox(db, seed_task, site, monkeypatch):
    plan = [goto(site), {"action": "screenshot"}]
    task_id = seed_task(db, plan=plan, browser_engine="firefox")
    use_plan(monkeypatch, plan)
    run(db, task_id, site)
    task, steps = load(db, task_id)
    assert task.status == "completed" and task.browser_engine == "firefox"
    assert steps[0].output_data["browser_engine"] == "firefox"


def test_task_detail_and_replay_show_the_latest_attempt(db, seed_task):
    from datetime import datetime, timezone

    from browser_agent.api import serialize_task

    task_id = seed_task(db)
    with db() as s:
        for attempt in (1, 2):
            for n in (1, 2):
                s.add(models.TaskStep(task_id=task_id, step_no=n, action_type="goto", instruction="x",
                                      status="completed", input_data={}, output_data={"attempt": attempt},
                                      created_at=datetime.now(timezone.utc)))
        s.commit()
        task = s.get(models.Task, task_id)
        body = serialize_task(task)
    assert [(st["step_no"], st["output_data"]["attempt"]) for st in body["steps"]] == [(1, 2), (2, 2)]
