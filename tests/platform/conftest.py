"""Shared fixtures for platform tests: a per-test SQLite database, a task seeder and the local site."""

from __future__ import annotations

import time
import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.dialects.postgresql import ARRAY as PG_ARRAY, UUID as PG_UUID
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import sessionmaker

from browser_agent import models
from browser_agent.db import Base
from browser_guard import SessionEvent
from tests.core.conftest import site  # noqa: F401  (re-exported fixture)

TENANT = uuid.UUID("00000000-0000-0000-0000-000000000001")


@compiles(PG_UUID, "sqlite")
def _uuid_as_text_on_sqlite(type_, compiler, **kw):
    # A column declared "UUID" has NUMERIC affinity in SQLite, which turns an all-digit hex
    # value such as the test tenant id into an integer. Store it as text instead.
    return "CHAR(32)"


@compiles(PG_ARRAY, "sqlite")
def _array_as_json_on_sqlite(type_, compiler, **kw):
    # skills.policy_tags; the platform tests only query the table (SkillHub resolution).
    return "JSON"


_TABLES = ["tenants", "users", "skills", "scheduled_tasks", "tasks", "task_steps", "task_artifacts", "evaluations", "audit_logs"]


@pytest.fixture
def db(tmp_path):
    # A file database, so each session gets its own connection as on PostgreSQL. A shared in-memory
    # connection (StaticPool) let a session closed in a test thread roll back the runner's open
    # transaction, e.g. its claim (status executing, metadata.reliability.run_id).
    engine = create_engine(f"sqlite:///{tmp_path / 'platform.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine, tables=[Base.metadata.tables[name] for name in _TABLES])
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True, expire_on_commit=False)
    with factory() as s:
        s.add(models.Tenant(id=TENANT, name="test"))
        s.commit()
    yield factory
    engine.dispose()


@pytest.fixture
def seed_task():
    def _seed(db, *, metadata=None, status="queued", plan=None, browser_engine="chromium", title="Platform test"):
        meta = dict(metadata or {})
        if plan is not None:
            meta["plan"] = plan
        task_id = uuid.uuid4()
        with db() as s:
            s.add(models.Task(
                id=task_id, tenant_id=TENANT, title=title, instructions="platform test", status=status,
                risk_level="low", metadata_=meta, browser_engine=browser_engine, correlation_id=f"corr-{task_id.hex[:8]}",
            ))
            s.commit()
        return task_id

    return _seed


@pytest.fixture
def settings32():
    return SimpleNamespace(
        kms_provider="local",
        kms_master_key="0123456789abcdef0123456789abcdef",
        kms_key_id="local-kek-v1",
        kms_region="us-east-1",
        vault_addr="",
        vault_token="",
        self_healing_enabled=True,
        self_healing_threshold=0.65,
        dlp_enabled=True,
        dlp_mask_passwords=True,
        dlp_redact_tokens=True,
        remote_takeover_timeout_seconds=300,
        remote_takeover_enabled=False,
        live_broadcast_enabled=False,
        reliability_store="memory",
        artifact_backend="local",
    )


def event(type, payload, seq=1, session_id="s1"):
    return SessionEvent(session_id=session_id, seq=seq, ts=time.time(), type=type, payload=payload, labels={})
