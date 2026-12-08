import sys

from browser_guard import ActionRequest
from browser_guard.tracing import action_span


async def test_each_action_is_a_span_without_arguments(make_session, site):
    from opentelemetry import trace
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    trace.set_tracer_provider(provider)
    gs = await make_session()
    await gs.goto(site.allowed + "/index.html")
    await gs.fill("#pass", "hunter2-s3cret", secret=True)
    spans = exporter.get_finished_spans()
    assert [s.name for s in spans] == ["browser_guard.action:goto", "browser_guard.action:fill"]
    assert "hunter2-s3cret" not in str([dict(s.attributes) for s in spans])
    assert set(spans[1].attributes) == {
        "browser_guard.session_id", "browser_guard.request_id", "browser_guard.kind", "browser_guard.source"
    }


def test_action_span_is_noop_without_opentelemetry(monkeypatch):
    monkeypatch.setitem(sys.modules, "opentelemetry", None)
    with action_span(ActionRequest(kind="click"), "s"):
        pass
