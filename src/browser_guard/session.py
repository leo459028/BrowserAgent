"""GovernedSession: one browser context, context-wide guards, and a single action gate."""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import shutil
import tempfile
import time
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, AsyncIterator, Awaitable, Callable, Literal, Sequence

from playwright.async_api import Page

from .approval import DenyApprovalGate
from .artifacts import LocalArtifactStore
from .browser import LocalBrowserProvider
from .errors import (
    ActionFailed,
    ApprovalDenied,
    ApprovalTimeout,
    BudgetExceeded,
    GuardError,
    NavigationBlocked,
    PolicyDenied,
    SessionAborted,
    VaultError,
)
from .events import EventRecorder, InMemoryEventSink
from .guards import CONTEXT_DEFAULTS, DEFAULT_MASK_SELECTORS, install_dlp_mask, install_network_guard, navigation_allowed
from .policy import RulePolicy
from .ports import (
    ApprovalGate,
    ArtifactStore,
    BrowserProvider,
    ControlChannel,
    EventSink,
    FrameSink,
    LocatorResolver,
    Policy,
)
from .redaction import Redactor
from .tracing import action_span
from .vault import SessionVault
from .types import (
    SECRET_PLACEHOLDER,
    ActionRequest,
    ActionResult,
    ApprovalOutcome,
    ControlCommand,
    Decision,
    Observation,
    SessionState,
    StoredArtifact,
    json_safe,
)

logger = logging.getLogger("browser_guard.session")

__all__ = ["GovernedSession", "SessionConfig"]

Executor = Callable[[Page, ActionRequest], Awaitable[Any]]

# Kinds whose target is not a page element.
_NON_ELEMENT_KINDS = frozenset({"goto", "screenshot"})
_VALUE_LIMIT = 2000
_TEXT_LIMIT = 200
# Values shorter than this are not added to the session-wide secret set (they would turn
# ordinary words into placeholders). Secret arguments are still hidden in their own request.
_MIN_SESSION_SECRET = 4


@dataclass
class SessionConfig:
    allow_domains: Sequence[str]
    policy: Policy = field(default_factory=RulePolicy)
    browser: BrowserProvider = field(default_factory=LocalBrowserProvider)
    event_sink: EventSink = field(default_factory=InMemoryEventSink)
    artifact_store: ArtifactStore | None = None
    approval_gate: ApprovalGate = field(default_factory=DenyApprovalGate)
    approval_timeout_seconds: float = 300.0
    redactor: Redactor = field(default_factory=Redactor)
    subresources: Literal["any", "allowlist"] = "any"
    mask_selectors: Sequence[str] = DEFAULT_MASK_SELECTORS
    record_video: bool = False
    record_trace: bool = False
    max_actions: int | None = None
    max_duration_seconds: float | None = None
    action_timeout_seconds: float = 30.0
    audit_failure: Literal["block", "warn"] = "block"
    storage_state: dict | None = None
    viewport: tuple[int, int] = (1440, 900)
    labels: dict[str, str] = field(default_factory=dict)
    session_id: str | None = None
    control: ControlChannel | None = None
    frame_sink: FrameSink | None = None
    pause_timeout_seconds: float = 300.0
    # While paused, publish a live frame at most once per interval (0 disables the periodic frame).
    paused_frame_interval_seconds: float = 1.0
    resolver: LocatorResolver | None = None
    on_heal: Literal["allow", "require_approval", "deny"] = "allow"
    vault: SessionVault | None = None
    use_session: str | None = None

    def __post_init__(self) -> None:
        if isinstance(self.allow_domains, (str, bytes)):
            raise TypeError("allow_domains must be a list of host names, not a string")
        self.allow_domains = tuple(self.allow_domains)
        if self.subresources not in ("any", "allowlist"):
            raise ValueError("subresources must be 'any' or 'allowlist'")
        if self.audit_failure not in ("block", "warn"):
            raise ValueError("audit_failure must be 'block' or 'warn'")
        if self.use_session is not None and self.vault is None:
            raise ValueError("use_session requires a vault")
        if self.use_session is not None and self.storage_state is not None:
            raise ValueError("use_session and storage_state cannot both be set")
        if self.on_heal not in ("allow", "require_approval", "deny"):
            raise ValueError("on_heal must be 'allow', 'require_approval' or 'deny'")


# --------------------------------------------------------------------------- executors


def _ms(request: ActionRequest) -> float:
    return float(request.context.get("timeout_ms", 30000))


async def _exec_goto(page: Page, request: ActionRequest) -> Any:
    response = await page.goto(request.target or "", timeout=_ms(request))
    return response.status if response is not None else None


async def _exec_click(page: Page, request: ActionRequest) -> Any:
    await page.locator(request.target or "").click(timeout=_ms(request))


async def _exec_fill(page: Page, request: ActionRequest) -> Any:
    await page.locator(request.target or "").fill(str(request.args.get("value", "")), timeout=_ms(request))


async def _exec_press(page: Page, request: ActionRequest) -> Any:
    await page.locator(request.target or "").press(str(request.args.get("key", "")), timeout=_ms(request))


async def _exec_select(page: Page, request: ActionRequest) -> Any:
    return await page.locator(request.target or "").select_option(
        str(request.args.get("value", "")), timeout=_ms(request)
    )


async def _exec_wait_for(page: Page, request: ActionRequest) -> Any:
    if request.target:
        timeout = _ms(request)
        if request.args.get("timeout_ms") is not None:
            timeout = min(float(request.args["timeout_ms"]), timeout)
        await page.locator(request.target).wait_for(state="visible", timeout=timeout)
    else:
        await page.wait_for_timeout(float(request.args.get("ms") or 0))


async def _exec_extract_text(page: Page, request: ActionRequest) -> Any:
    return await page.locator(request.target or "").inner_text(timeout=_ms(request))


async def _exec_screenshot(page: Page, request: ActionRequest) -> Any:
    return await page.screenshot(
        full_page=bool(request.args.get("full_page", True)), type="png", timeout=_ms(request)
    )


BUILTIN_EXECUTORS: dict[str, Executor] = {
    "goto": _exec_goto,
    "click": _exec_click,
    "fill": _exec_fill,
    "press": _exec_press,
    "select": _exec_select,
    "wait_for": _exec_wait_for,
    "extract_text": _exec_extract_text,
    "screenshot": _exec_screenshot,
}


# --------------------------------------------------------------------------- session


class GovernedSession:
    """A governed browser session. Create it with ``async with GovernedSession.open(config)``."""

    def __init__(self, config: SessionConfig) -> None:
        if config.artifact_store is None:
            config = dataclasses.replace(
                config, artifact_store=LocalArtifactStore(tempfile.mkdtemp(prefix="browser-guard-"))
            )
        self.config = config
        self.session_id = config.session_id or uuid.uuid4().hex
        self.state = SessionState(
            session_id=self.session_id, url="about:blank", action_count=0, started_at=time.time(),
            action_level_governed=True,
        )
        self._recorder = EventRecorder(
            self.session_id, config.event_sink, config.redactor, config.audit_failure, config.labels
        )
        self._executors: dict[str, Executor] = dict(BUILTIN_EXECUTORS)
        self._lock = asyncio.Lock()
        self._emit_lock = asyncio.Lock()
        self._secrets: set[str] = set()
        self._terminal: GuardError | None = None
        self._end_status: str | None = None
        self._blocked_count = 0  # main-frame navigations of the session page blocked by the guard
        self._raw_flagged = False
        self._background: set[asyncio.Task] = set()
        self._browser: Any = None
        self._context: Any = None
        self._page: Any = None
        self._video_dir: str | None = None
        self._trace_dir: str | None = None
        self._started_monotonic = time.monotonic()
        self._loaded_state: dict | None = None

    # ----------------------------------------------------------------- lifecycle

    @classmethod
    @asynccontextmanager
    async def open(cls, config: SessionConfig) -> AsyncIterator["GovernedSession"]:
        session = cls(config)
        await session._start()
        status = "ok"
        try:
            yield session
        except BaseException as exc:
            status = "aborted" if isinstance(exc, SessionAborted) else (
                "budget_exceeded" if isinstance(exc, BudgetExceeded) else "error"
            )
            raise
        finally:
            await session._finish(session._end_status or status)

    async def _start(self) -> None:
        cfg = self.config
        await self._before_start()
        self._browser = await cfg.browser.acquire()
        try:
            options: dict[str, Any] = {
                **CONTEXT_DEFAULTS,
                "viewport": {"width": cfg.viewport[0], "height": cfg.viewport[1]},
            }
            storage_state = await self._initial_storage_state()
            if storage_state is not None:
                options["storage_state"] = storage_state
            if cfg.record_video:
                self._video_dir = tempfile.mkdtemp(prefix="browser-guard-video-")
                options["record_video_dir"] = self._video_dir
                options["record_video_size"] = {"width": cfg.viewport[0], "height": cfg.viewport[1]}
            self._context = await self._browser.new_context(**options)
            await install_network_guard(self._context, cfg.allow_domains, cfg.subresources, self._on_blocked)
            await install_dlp_mask(self._context, cfg.mask_selectors)
            if cfg.record_trace:
                await self._context.tracing.start(screenshots=True, snapshots=True)
            self._page = await self._context.new_page()
            self._started_monotonic = time.monotonic()
            self.state.started_at = time.time()
            await self._emit(
                "session.started",
                {
                    "engine": self._engine_name(),
                    "allow_domains": list(cfg.allow_domains),
                    "labels": dict(cfg.labels),
                    "subresources": cfg.subresources,
                    "record_video": cfg.record_video,
                    "record_trace": cfg.record_trace,
                },
            )
        except BaseException:
            await self._close_browser()
            raise

    async def _before_start(self) -> None:
        """Load the vault session, if any, before a browser is acquired (fails closed)."""
        cfg = self.config
        if cfg.use_session is not None:
            self._loaded_state = await cfg.vault.load_state(cfg.use_session)  # type: ignore[union-attr]

    async def _initial_storage_state(self) -> dict | None:
        return self._loaded_state if self._loaded_state is not None else self.config.storage_state

    @property
    def vault(self) -> "_BoundVault":
        """The configured vault, bound to this session's browser context."""
        if self.config.vault is None:
            raise VaultError("no vault configured for this session")
        return _BoundVault(self)

    async def _save_to_vault(self, name: str) -> dict:
        async with self._lock:
            await self._drain_background()
            self._raise_if_terminal()
            vault = self.config.vault
            state = await self._context.storage_state()
            meta = await vault.save_state(name, state)  # type: ignore[union-attr]
            await self._emit(
                "artifact.written",
                {"artifact_type": "storage_state", "uri": f"vault://{vault.scope}/{name}",  # type: ignore[union-attr]
                 "sha256": None, "content_type": "application/json", "size_bytes": None,
                 "unredacted": False, "encrypted": True},
            )
            return meta

    def _engine_name(self) -> str:
        engine = getattr(self.config.browser, "engine", None)
        if engine:
            return str(engine)
        try:
            return self._browser.browser_type.name
        except Exception:
            return "unknown"

    async def _finish(self, status: str) -> None:
        cfg = self.config
        try:
            await self._drain_background()
            if cfg.record_trace and self._context is not None:
                await self._quietly("write trace", self._write_trace())
            video = None
            if cfg.record_video and self._page is not None:
                video = self._page.video
            if self._context is not None:
                await self._quietly("close context", self._context.close())
            if video is not None:
                await self._quietly("write video", self._write_video(video))
            await self._quietly(
                "emit session.ended",
                self._emit(
                    "session.ended",
                    {
                        "status": status,
                        "action_count": self.state.action_count,
                        "duration_ms": round((time.monotonic() - self._started_monotonic) * 1000, 3),
                        "action_level_governed": self.state.action_level_governed,
                    },
                ),
            )
        finally:
            await self._close_browser()
            for tmp in (self._video_dir, self._trace_dir):
                if tmp:
                    shutil.rmtree(tmp, ignore_errors=True)

    async def _quietly(self, what: str, coro: Awaitable[Any]) -> None:
        try:
            await coro
        except Exception as exc:
            logger.warning("session %s: failed to %s: %s", self.session_id, what, exc)

    async def _close_browser(self) -> None:
        browser, self._browser = self._browser, None
        if browser is not None:
            try:
                await self.config.browser.release(browser)
            except Exception as exc:
                logger.warning("session %s: failed to release browser: %s", self.session_id, exc)

    async def _write_trace(self) -> None:
        self._trace_dir = tempfile.mkdtemp(prefix="browser-guard-trace-")
        path = Path(self._trace_dir) / "trace.zip"
        await self._context.tracing.stop(path=str(path))
        await self._store_artifact("trace", path.read_bytes(), ".zip", "application/zip", unredacted=True)

    async def _write_video(self, video: Any) -> None:
        path = await video.path()
        data = await asyncio.to_thread(Path(path).read_bytes)
        await self._store_artifact("video", data, ".webm", "video/webm", unredacted=False)

    async def _store_artifact(
        self, artifact_type: str, data: bytes, suffix: str, content_type: str, *, unredacted: bool
    ) -> StoredArtifact:
        artifact = await self.config.artifact_store.write(  # type: ignore[union-attr]
            self.session_id,
            artifact_type,
            data,
            suffix=suffix,
            content_type=content_type,
            metadata={"unredacted": unredacted},
        )
        await self._emit(
            "artifact.written",
            {
                "artifact_type": artifact_type,
                "uri": artifact.uri,
                "sha256": artifact.sha256,
                "content_type": artifact.content_type,
                "size_bytes": artifact.size_bytes,
                "unredacted": unredacted,
            },
        )
        return artifact

    # ----------------------------------------------------------------- events

    def _remember_secrets(self, values: Any) -> None:
        self._secrets.update(v for v in values if isinstance(v, str) and len(v) >= _MIN_SESSION_SECRET)

    async def _emit(self, type: str, payload: dict, extra_secrets: Sequence[str] = ()) -> Any:
        if not self.state.action_level_governed:
            payload = {**payload, "action_level_governed": False}
        async with self._emit_lock:
            return await self._recorder.emit(type, payload, extra_secrets=[*self._secrets, *extra_secrets])

    def _spawn(self, coro: Awaitable[Any]) -> None:
        task = asyncio.ensure_future(coro)
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    async def _drain_background(self) -> None:
        while self._background:
            results = await asyncio.gather(*list(self._background), return_exceptions=True)
            for result in results:
                if isinstance(result, Exception):
                    logger.warning("session %s: background event failed: %s", self.session_id, result)

    async def _on_blocked(self, url: str, resource_type: str, frame: Any = None) -> None:
        main_frame = frame is not None and self._page is not None and frame == self._page.main_frame
        if main_frame:
            self._blocked_count += 1
        await self._emit("navigation.blocked", {"url": url, "resource_type": resource_type, "main_frame": main_frame})

    # ----------------------------------------------------------------- public API

    def register_action(self, kind: str, executor: Executor) -> None:
        """Add a custom action kind. Built-in kinds cannot be replaced."""
        if not kind or kind in BUILTIN_EXECUTORS:
            raise ValueError(f"cannot register action kind {kind!r}")
        self._executors[kind] = executor

    def raw_page(self) -> Page:
        """The real Playwright page. Context guards still apply; action-level governance does not."""
        if self._page is None:
            raise GuardError("session is not open")
        self.state.action_level_governed = False
        if not self._raw_flagged:
            self._raw_flagged = True
            self._spawn(self._emit("raw.accessed", {"url": self._page.url}))
        return self._page

    async def goto(self, url: str) -> ActionResult:
        return await self.act(ActionRequest(kind="goto", target=url))

    async def click(self, target: str) -> ActionResult:
        return await self.act(ActionRequest(kind="click", target=target))

    async def fill(self, target: str, value: str, *, secret: bool = False) -> ActionResult:
        return await self.act(
            ActionRequest(
                kind="fill", target=target, args={"value": value},
                secret_args=frozenset({"value"}) if secret else frozenset(),
            )
        )

    async def press(self, target: str, key: str) -> ActionResult:
        return await self.act(ActionRequest(kind="press", target=target, args={"key": key}))

    async def select(self, target: str, value: str) -> ActionResult:
        return await self.act(ActionRequest(kind="select", target=target, args={"value": value}))

    async def wait_for(self, target: str | None = None, *, ms: int | None = None) -> ActionResult:
        if target is None and ms is None:
            raise ValueError("wait_for needs a target or ms")
        return await self.act(ActionRequest(kind="wait_for", target=target, args={"ms": ms}))

    async def extract_text(self, target: str) -> ActionResult:
        return await self.act(ActionRequest(kind="extract_text", target=target))

    async def screenshot(self, *, full_page: bool = True) -> ActionResult:
        return await self.act(ActionRequest(kind="screenshot", args={"full_page": full_page}))

    async def capture_html(self) -> StoredArtifact:
        """Store the redacted HTML of the page. Not an action: no policy, no budget."""
        async with self._lock:
            self._raise_if_terminal()
            await self._collect_masked_values()
            html = await self._page.content()
            redacted = self.config.redactor.text(html, extra_secrets=list(self._secrets))
            return await self._store_artifact(
                "html", redacted.encode("utf-8"), ".html", "text/html; charset=utf-8", unredacted=False
            )

    async def observe(self, *, screenshot: bool = False) -> Observation:
        """Redacted, untrusted view of the page. Not an action: no policy, no budget."""
        async with self._lock:
            await self._drain_background()
            self._raise_if_terminal()
            await self._collect_masked_values()
            secrets = list(self._secrets)
            redact = self.config.redactor.text
            page = self._page
            snapshot = await page.locator("body").aria_snapshot(timeout=self._timeout_ms())
            shot = await self._jpeg() if screenshot else None
            observation = Observation(
                url=redact(page.url, extra_secrets=secrets),
                title=redact(await page.title(), extra_secrets=secrets),
                aria_snapshot=redact(snapshot or "", extra_secrets=secrets),
                screenshot=shot,
            )
            await self._emit(
                "observation.captured",
                {"url": observation.url, "title": observation.title,
                 "aria_snapshot_chars": len(observation.aria_snapshot), "has_screenshot": shot is not None},
            )
            return observation

    async def _collect_masked_values(self) -> None:
        """Treat the current values of masked fields (passwords, card numbers...) in every
        frame as secrets, whether or not they were typed through a secret argument: an
        accessibility snapshot reports input values in plain text."""
        selectors = ", ".join(self.config.mask_selectors)
        if not selectors or self._page is None:
            return
        for frame in self._page.frames:
            try:
                values = await frame.evaluate(
                    """sel => {
                        const skip = ['checkbox', 'radio', 'button', 'submit', 'reset', 'file', 'image', 'range', 'color'];
                        return Array.from(document.querySelectorAll(sel))
                            .filter(e => !skip.includes((e.getAttribute('type') || '').toLowerCase()))
                            .map(e => e.value).filter(v => typeof v === 'string' && v);
                    }""",
                    selectors,
                )
            except Exception as exc:  # detached or navigating frame
                logger.debug("session %s: masked values not read from a frame: %s", self.session_id, exc)
                continue
            self._remember_secrets(values or [])

    async def _jpeg(self) -> bytes:
        return await self._page.screenshot(type="jpeg", quality=65, timeout=self._timeout_ms())

    # ----------------------------------------------------------------- the gate

    async def act(self, request: ActionRequest) -> ActionResult:
        async with self._lock:
            return await self._gate(request)

    def _raise_if_terminal(self) -> None:
        if self._terminal is not None:
            exc = self._terminal
            if isinstance(exc, SessionAborted):
                raise SessionAborted(str(exc), reason=exc.reason)
            if isinstance(exc, BudgetExceeded):
                raise BudgetExceeded(str(exc), budget=exc.budget)
            raise GuardError(str(exc))

    async def _gate(self, request: ActionRequest) -> ActionResult:
        await self._drain_background()
        self._raise_if_terminal()
        await self._control_check()
        self._remember_secrets(request.secret_values())
        working = dataclasses.replace(request, url=self._page.url)

        # 1. Request: nothing below runs unless this is recorded.
        await self._emit("action.requested", {"request": working.recorded()})

        with action_span(working, self.session_id):
            return await self._decide_and_execute(working)

    async def _decide_and_execute(self, working: ActionRequest) -> ActionResult:
        cfg = self.config
        # 2. Budget.
        self._check_budget(working)
        if self._terminal is not None:
            await self._emit(
                "budget.exceeded",
                {"request_id": working.id, "budget": self._terminal.budget,  # type: ignore[attr-defined]
                 "action_count": self.state.action_count},
            )
            self._raise_if_terminal()

        executor = self._executors.get(working.kind)
        if executor is None:
            await self._emit_decided(working, Decision("deny", reason=f"unknown action kind {working.kind!r}"))
            raise GuardError(f"unknown action kind {working.kind!r}")

        # 3. goto pre-check.
        if working.kind == "goto":
            destination = working.target or ""
            if not navigation_allowed(destination, cfg.allow_domains):
                await self._emit(
                    "navigation.blocked",
                    {"url": destination, "resource_type": "document", "request_id": working.id,
                     "main_frame": True},
                )
                raise NavigationBlocked(f"navigation to {destination!r} is not allowed", url=destination)

        # 4. Policy pre-check on the request as given.
        decision = await self._evaluate(working)
        if decision.verdict == "deny":
            await self._emit_decided(working, decision)
            raise PolicyDenied(f"denied: {decision.reason}", request=working, decision=decision)

        # 5. Resolve the target, then the final policy decision.
        started = time.monotonic()
        try:
            working, healed, decision = await self._resolve_and_decide(working, decision)
        except GuardError:
            raise
        except Exception as exc:
            await self._fail(working, exc, started)
        await self._emit_decided(working, decision)
        if decision.verdict == "deny":
            raise PolicyDenied(f"denied: {decision.reason}", request=working, decision=decision)

        # 6. Approval.
        if decision.verdict == "require_approval":
            await self._approve(working, decision)

        # 7. Execute and record.
        return await self._execute(executor, working, healed)

    async def checkpoint(self) -> None:
        """Apply pending control commands now, outside an action."""
        async with self._lock:
            await self._drain_background()
            self._raise_if_terminal()
            await self._control_check()

    async def _control_check(self) -> None:
        """Apply pending control commands in arrival order; block while paused."""
        channel = self.config.control
        if channel is None:
            return
        queue = list(await channel.receive(self.session_id, 0))
        paused = False
        paused_at = 0.0
        last_frame = 0.0
        interval = self.config.paused_frame_interval_seconds
        while True:
            while queue:
                command = queue.pop(0)
                if command.type == "abort":
                    await self._abort(str(command.payload.get("reason") or "operator"), command.operator)
                elif command.type == "pause":
                    if not paused:
                        paused, paused_at = True, time.monotonic()
                        last_frame = paused_at
                        await self._emit(
                            "control.paused",
                            {"operator": command.operator, "reason": command.payload.get("reason", "")},
                        )
                elif command.type == "resume":
                    if paused:
                        paused = False
                        await self._emit(
                            "control.resumed",
                            {"operator": command.operator,
                             "duration_seconds": round(time.monotonic() - paused_at, 3)},
                        )
                elif command.type == "human_action" and paused:
                    await self._human_action(command)
                    await self._publish_frame(paused=True, request_id=None)
                    last_frame = time.monotonic()
            if not paused:
                return
            remaining = self.config.pause_timeout_seconds - (time.monotonic() - paused_at)
            if remaining <= 0:
                await self._abort("pause_timeout", None)
            wait = min(0.3, remaining)
            if interval > 0:
                wait = min(wait, max(interval - (time.monotonic() - last_frame), 0.0))
            queue = list(await channel.receive(self.session_id, wait))
            if not queue and interval > 0 and time.monotonic() - last_frame >= interval:
                await self._publish_frame(paused=True, request_id=None)
                last_frame = time.monotonic()

    async def _abort(self, reason: str, operator: str | None) -> None:
        self._terminal = SessionAborted(f"session aborted: {reason}", reason=reason)
        self._end_status = "aborted"
        await self._emit("control.aborted", {"reason": reason, "operator": operator})
        self._raise_if_terminal()

    async def _human_action(self, command: ControlCommand) -> None:
        """Run an operator's input. Recorded and bound by context guards; RulePolicy is not consulted."""
        payload = command.payload or {}
        action = payload.get("action")
        page = self._page
        record: dict[str, Any] = {"action": action, "operator": command.operator, "source": "human"}
        try:
            if action == "click":
                x, y = float(payload["x"]), float(payload["y"])
                record.update(x=x, y=y)
                record["element"] = await page.evaluate(
                    """([x, y]) => {
                        const el = document.elementFromPoint(x, y);
                        if (!el) return null;
                        return { tag: el.tagName.toLowerCase(), id: el.id || "",
                                 text: (el.innerText || "").trim().slice(0, 80) };
                    }""",
                    [x, y],
                )
                await page.mouse.click(x, y)
            elif action == "type":
                text = str(payload.get("text", ""))
                self._remember_secrets([text])
                record.update(text=SECRET_PLACEHOLDER, text_length=len(text))
                await page.keyboard.type(text)
            elif action == "press":
                record["key"] = str(payload.get("key", ""))
                await page.keyboard.press(record["key"])
            elif action == "scroll":
                dx, dy = float(payload.get("delta_x", 0)), float(payload.get("delta_y", 0))
                record.update(delta_x=dx, delta_y=dy)
                await page.mouse.wheel(dx, dy)
            else:
                record["error"] = "unsupported action"
        except Exception as exc:
            record["error"] = f"{type(exc).__name__}: {exc}"
        await self._emit("human.action", record)
        self.state.url = page.url

    async def _publish_frame(self, *, paused: bool, request_id: str | None) -> None:
        sink = self.config.frame_sink
        if sink is None or self._page is None:
            return
        try:
            jpeg = await self._jpeg()
            await sink.publish(self.session_id, jpeg, {"url": self._page.url, "paused": paused,
                                                       "request_id": request_id})
        except Exception as exc:
            logger.warning("session %s: frame not published: %s", self.session_id, exc)

    def _check_budget(self, request: ActionRequest) -> None:
        cfg = self.config
        if cfg.max_actions is not None and self.state.action_count >= cfg.max_actions:
            self._terminal = BudgetExceeded(f"max_actions={cfg.max_actions} reached", budget="max_actions")
        elif (
            cfg.max_duration_seconds is not None
            and time.monotonic() - self._started_monotonic > cfg.max_duration_seconds
        ):
            self._terminal = BudgetExceeded(
                f"max_duration_seconds={cfg.max_duration_seconds} exceeded", budget="max_duration_seconds"
            )
        if self._terminal is not None:
            self._end_status = "budget_exceeded"

    async def _evaluate(self, request: ActionRequest) -> Decision:
        try:
            decision = await self.config.policy.evaluate(request, self.state)
            if not isinstance(decision, Decision) or decision.verdict not in ("allow", "deny", "require_approval"):
                raise TypeError(f"policy returned {decision!r}")
            return decision
        except Exception as exc:
            return Decision("deny", reason=f"policy error: {type(exc).__name__}: {exc}")

    async def _emit_decided(self, request: ActionRequest, decision: Decision) -> None:
        await self._emit(
            "action.decided",
            {"request_id": request.id, "verdict": decision.verdict, "reason": decision.reason,
             "rule_id": decision.rule_id},
            request.secret_values(),
        )

    def _timeout_ms(self) -> float:
        return self.config.action_timeout_seconds * 1000

    def _has_element_target(self, request: ActionRequest) -> bool:
        return bool(request.target) and request.kind not in _NON_ELEMENT_KINDS

    async def _resolve_and_decide(
        self, request: ActionRequest, decision: Decision
    ) -> tuple[ActionRequest, dict | None, Decision]:
        healed: dict | None = None
        if not self._has_element_target(request):
            return request, healed, decision
        request, healed = await self._resolve_target(request)
        needs_text = bool(getattr(self.config.policy, "needs_target_text", False))
        if needs_text:
            text = await self._page.locator(request.target).first.inner_text(timeout=self._timeout_ms())
            request = dataclasses.replace(
                request, context={**request.context, "target_text": text.strip()[:_TEXT_LIMIT]}
            )
        if needs_text or healed is not None:
            decision = await self._evaluate(request)
        if healed is not None and decision.verdict != "deny":
            if self.config.on_heal == "deny":
                decision = Decision("deny", reason="healed targets are denied (on_heal=deny)", rule_id="on_heal")
            elif self.config.on_heal == "require_approval" and decision.verdict != "require_approval":
                decision = Decision(
                    "require_approval", reason="healed targets need approval (on_heal=require_approval)",
                    rule_id="on_heal",
                )
        return request, healed, decision

    async def _resolve_target(self, request: ActionRequest) -> tuple[ActionRequest, dict | None]:
        """Wait for the target element, healing it through the resolver when configured.

        Raises the Playwright error when the element never appears and nothing replaces it.
        """
        if request.kind == "wait_for":
            return request, None
        resolver = self.config.resolver
        locator = self._page.locator(request.target).first
        if resolver is None:
            await locator.wait_for(state="attached", timeout=self._timeout_ms())
            return request, None
        probe_ms = min(self._timeout_ms(), 3000)
        try:
            await locator.wait_for(state="visible", timeout=probe_ms)
            return request, None
        except Exception as original:
            try:
                healed = await resolver.resolve(self._page, request, int(probe_ms))
            except Exception as exc:
                logger.warning("session %s: resolver failed: %s", self.session_id, exc)
                healed = None
            if not healed or not isinstance(healed.get("target"), str) or not healed["target"]:
                raise original
        healed = {**healed, "original_target": request.target}
        request = dataclasses.replace(
            request, target=healed["target"], context={**request.context, "healed": healed}
        )
        await self._emit(
            "action.healed",
            {"request_id": request.id, "original_target": healed["original_target"], "target": healed["target"],
             "strategy": healed.get("strategy"), "confidence": healed.get("confidence")},
            request.secret_values(),
        )
        return request, healed

    async def _approve(self, request: ActionRequest, decision: Decision) -> None:
        cfg = self.config
        await self._emit(
            "approval.requested",
            {"request_id": request.id, "reason": decision.reason, "rule_id": decision.rule_id},
            request.secret_values(),
        )
        timed_out = False
        try:
            outcome = await asyncio.wait_for(
                cfg.approval_gate.request(request, decision, self.state), cfg.approval_timeout_seconds
            )
            if not isinstance(outcome, ApprovalOutcome):
                outcome = ApprovalOutcome(approved=False, reason=f"approval gate returned {outcome!r}")
        except asyncio.TimeoutError:
            timed_out = True
            outcome = ApprovalOutcome(approved=False, reason="approval timed out")
        except Exception as exc:
            outcome = ApprovalOutcome(approved=False, reason=f"approval gate error: {type(exc).__name__}")
        await self._emit(
            "approval.resolved",
            {"request_id": request.id, "approved": outcome.approved, "approver": outcome.approver,
             "reason": outcome.reason, "timed_out": timed_out},
            request.secret_values(),
        )
        if timed_out:
            raise ApprovalTimeout("approval timed out", request=request, outcome=outcome)
        if not outcome.approved:
            raise ApprovalDenied(f"approval denied: {outcome.reason}", request=request, outcome=outcome)

    async def _execute(self, executor: Executor, request: ActionRequest, healed: dict | None) -> ActionResult:
        run = dataclasses.replace(request, context={**request.context, "timeout_ms": self._timeout_ms()})
        blocked_before = self._blocked_count
        started = time.monotonic()
        try:
            value = await executor(self._page, run)
        except Exception as exc:
            if self._blocked_count > blocked_before:
                await self._fail(request, exc, started, blocked=True)
            await self._fail(request, exc, started)
        if request.kind == "goto" and self._blocked_count > blocked_before:
            # The engine reported the cancelled navigation as a success.
            await self._fail(request, GuardError("navigation was blocked by the allowlist"), started, blocked=True)
        duration_ms = round((time.monotonic() - started) * 1000, 3)
        self.state.action_count += 1
        self.state.url = self._page.url
        artifact = None
        if isinstance(value, (bytes, bytearray)):
            is_png = bytes(value[:4]) == b"\x89PNG"
            artifact = await self._store_artifact(
                request.kind, bytes(value), ".png" if is_png else ".bin",
                "image/png" if is_png else "application/octet-stream", unredacted=False,
            )
            value = None
        elif isinstance(value, str):
            value = self.config.redactor.text(value, extra_secrets=[*self._secrets, *request.secret_values()])
        await self._emit(
            "action.completed",
            {"request_id": request.id, "kind": request.kind, "duration_ms": duration_ms,
             "value": _truncate(json_safe(value)), "artifact_uri": artifact.uri if artifact else None,
             "healed": healed},
            request.secret_values(),
        )
        await self._after_action(request)
        return ActionResult(
            request_id=request.id, kind=request.kind, value=value, duration_ms=duration_ms,
            healed=healed, artifact=artifact,
        )

    async def _after_action(self, request: ActionRequest | None) -> None:
        """Run after each completed or failed action: publish a live frame."""
        await self._publish_frame(paused=False, request_id=request.id if request else None)

    async def _fail(self, request: ActionRequest, exc: Exception, started: float, *, blocked: bool = False):
        secrets = [*self._secrets, *request.secret_values()]
        raw = f"{type(exc).__name__}: {exc}"
        message = self.config.redactor.text(raw, extra_secrets=secrets)
        duration_ms = round((time.monotonic() - started) * 1000, 3)
        await self._emit(
            "action.failed",
            {"request_id": request.id, "kind": request.kind, "duration_ms": duration_ms,
             "error": message[:_VALUE_LIMIT], "error_type": type(exc).__name__},
            request.secret_values(),
        )
        await self._after_action(request)
        leaks = any(s and s in raw for s in secrets)
        if blocked:
            error: GuardError = NavigationBlocked(f"{request.kind} was blocked by the allowlist: {message}")
        else:
            error = ActionFailed(f"{request.kind} failed: {message}", request=request)
        if leaks:
            # The original error text carries a secret: do not chain it.
            raise error from None
        raise error from exc


class _BoundVault:
    def __init__(self, session: GovernedSession) -> None:
        self._session = session

    async def save(self, name: str) -> dict:
        """Capture the context's storage state and save it, encrypted, under name."""
        return await self._session._save_to_vault(name)


def _truncate(value: Any) -> Any:
    if isinstance(value, str) and len(value) > _VALUE_LIMIT:
        return value[:_VALUE_LIMIT]
    return value
