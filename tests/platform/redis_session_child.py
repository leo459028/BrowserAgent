"""Child process for the cross-process control test: a GovernedSession that takes commands from Redis.

Usage: python -m tests.platform.redis_session_child <task_id> <url> <redis_url> <events_path>
"""

from __future__ import annotations

import asyncio
import sys

from browser_agent.execution.control import RedisControlChannel
from browser_guard import GovernedSession, JsonlEventSink, LocalBrowserProvider, SessionConfig


async def main(task_id: str, url: str, redis_url: str, events_path: str) -> None:
    config = SessionConfig(
        allow_domains=["localhost"],
        session_id=task_id,
        browser=LocalBrowserProvider("chromium"),
        event_sink=JsonlEventSink(events_path),
        control=RedisControlChannel(redis_url),
        pause_timeout_seconds=30,
    )
    async with GovernedSession.open(config) as gs:
        await gs.goto(url)
        for _ in range(3):
            await gs.wait_for(ms=1000)
        await gs.checkpoint()


if __name__ == "__main__":
    asyncio.run(main(*sys.argv[1:5]))
