"""A control command sent during the last step is applied at the checkpoint after the loop (v1.5.1 Task 3)."""

import threading
import time

from browser_agent import models
from browser_agent.execution.control import MemoryControlChannel
from browser_guard import ControlCommand
from tests.platform.runner_helpers import all_steps, audit_actions, goto, run, use_plan


def _send_during_last_step(db, task_id, channel, *commands, gap=0.5):
    def worker():
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if any(s.step_no == 2 and s.status == "running" for s in all_steps(db, task_id)):
                break
            time.sleep(0.02)
        time.sleep(0.3)
        for i, command in enumerate(commands):
            if i:
                time.sleep(gap)
            channel.send(str(task_id), command)

    thread = threading.Thread(target=worker)
    thread.start()
    return thread


def test_abort_sent_during_the_last_step_is_applied(db, seed_task, site, monkeypatch):
    plan = [goto(site), {"action": "wait", "ms": 1500}]
    task_id = seed_task(db, plan=plan)
    use_plan(monkeypatch, plan)
    channel = MemoryControlChannel()
    thread = _send_during_last_step(db, task_id, channel, ControlCommand("abort", {"reason": "stop"}))
    run(db, task_id, site, control=channel)
    thread.join()
    with db() as s:
        assert s.get(models.Task, task_id).status == "aborted"


def test_pause_sent_during_the_last_step_is_applied(db, seed_task, site, monkeypatch):
    plan = [goto(site), {"action": "wait", "ms": 1500}]
    task_id = seed_task(db, plan=plan)
    use_plan(monkeypatch, plan)
    channel = MemoryControlChannel()
    thread = _send_during_last_step(db, task_id, channel, ControlCommand("pause"), ControlCommand("resume"))
    run(db, task_id, site, control=channel)
    thread.join()
    actions = audit_actions(db, task_id)
    assert "guard.control.paused" in actions and "guard.control.resumed" in actions
    with db() as s:
        assert s.get(models.Task, task_id).status == "completed"
