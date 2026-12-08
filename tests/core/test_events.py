import json

import pytest

from browser_guard import AuditUnavailable
from browser_guard.events import EventRecorder, InMemoryEventSink, JsonlEventSink
from browser_guard.redaction import Redactor


async def test_seq_is_gapless_and_labels_attached():
    sink = InMemoryEventSink()
    rec = EventRecorder("s1", sink, Redactor(), labels={"attempt": "2"})
    await rec.emit("session.started", {})
    await rec.emit("action.requested", {"k": "v"})
    assert [e.seq for e in sink.events] == [1, 2] and sink.events[1].labels == {"attempt": "2"}


async def test_payload_is_redacted_before_reaching_sink():
    sink = InMemoryEventSink()
    rec = EventRecorder("s1", sink, Redactor())
    await rec.emit("action.failed", {"error": "bad hunter2 Bearer abcdefghijklmnop12345"}, extra_secrets=["hunter2"])
    text = sink.events[0].to_json()
    assert "hunter2" not in text and "abcdefghijklmnop12345" not in text


async def test_block_mode_raises_audit_unavailable():
    class Broken:
        async def emit(self, event):
            raise OSError("disk full")

    with pytest.raises(AuditUnavailable):
        await EventRecorder("s1", Broken(), Redactor()).emit("action.requested", {})


async def test_warn_mode_continues(caplog):
    class Broken:
        async def emit(self, event):
            raise OSError("disk full")

    ev = await EventRecorder("s1", Broken(), Redactor(), audit_failure="warn").emit("action.requested", {})
    assert ev.seq == 1 and "disk full" in caplog.text


async def test_jsonl_sink_appends_parseable_lines(tmp_path):
    sink = JsonlEventSink(tmp_path / "e.jsonl")
    rec = EventRecorder("s1", sink, Redactor())
    await rec.emit("a", {})
    await rec.emit("b", {})
    assert [json.loads(l)["type"] for l in (tmp_path / "e.jsonl").read_text().splitlines()] == ["a", "b"]
