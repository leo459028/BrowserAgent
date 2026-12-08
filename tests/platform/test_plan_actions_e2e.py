import pytest

from tests.platform.runner_helpers import goto, load, run, use_plan


@pytest.mark.parametrize("browser_engine", ["chromium", "firefox", "webkit"])
def test_select_and_wait_for_run_end_to_end(db, seed_task, site, monkeypatch, browser_engine):
    plan = [goto(site, "/widgets.html"),
            {"action": "select", "target": "#colour", "value": "green"},
            {"action": "click", "target": 'role=button[name="Reveal"]'},
            {"action": "wait_for", "target": "#late", "timeout_ms": 5000},
            {"action": "extract_text", "target": "#late"}]
    task_id = seed_task(db, plan=plan, browser_engine=browser_engine)
    use_plan(monkeypatch, plan)
    run(db, task_id, site)
    task, steps = load(db, task_id)
    assert task.status == "completed" and [s.status for s in steps] == ["completed"] * 5
    assert steps[4].output_data["value"] == "Arrived late"
