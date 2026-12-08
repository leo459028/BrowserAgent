"""The platform ``db`` fixture gives each session its own connection, as PostgreSQL does in production.

With one shared SQLite connection (StaticPool), closing a session in another thread rolled back the
open transaction of every other session, so a runner's claim (status, run_id) could vanish mid-test.
"""

import threading

from browser_agent import models
from tests.platform.runner_helpers import all_steps


def test_closing_a_session_in_another_thread_does_not_roll_back_an_open_transaction(db, seed_task):
    task_id = seed_task(db)
    writer = db()
    try:
        task = writer.get(models.Task, task_id)
        task.status = "executing"
        writer.flush()  # the UPDATE is sent; the transaction stays open

        poller = threading.Thread(target=all_steps, args=(db, task_id))  # opens, reads, closes a session
        poller.start()
        poller.join()

        writer.commit()
    finally:
        writer.close()
    with db() as s:
        assert s.get(models.Task, task_id).status == "executing"
