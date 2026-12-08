import os
import subprocess
import sys

FORBIDDEN = ["browser_agent", "sqlalchemy", "fastapi", "redis", "confluent_kafka", "boto3", "pydantic_settings"]


def test_core_import_pulls_no_infrastructure():
    code = (
        "import sys, browser_guard, browser_guard.session, browser_guard.vault;"
        f"bad=[m for m in {FORBIDDEN!r} if m in sys.modules];print(bad);sys.exit(1 if bad else 0)"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        env={**os.environ, "PYTHONPATH": "src"},
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
