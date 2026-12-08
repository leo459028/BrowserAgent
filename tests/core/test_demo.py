import json
import os
import subprocess
import sys


def test_demo_runs_with_no_infrastructure(tmp_path):
    proc = subprocess.run(
        [sys.executable, "examples/governed_session_demo.py", "--out", str(tmp_path)],
        capture_output=True,
        text=True,
        env={**os.environ, "PYTHONPATH": "src"},
        timeout=120,
    )
    assert proc.returncode == 0, proc.stderr
    types = [json.loads(l)["type"] for l in (tmp_path / "events.jsonl").read_text().splitlines()]
    assert types[0] == "session.started" and types[-1] == "session.ended"
    assert "navigation.blocked" in types and "approval.resolved" in types
    assert "demo-password" not in (tmp_path / "events.jsonl").read_text()
