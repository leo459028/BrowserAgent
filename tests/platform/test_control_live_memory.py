from browser_agent.execution.control import MemoryControlChannel
from browser_agent.execution.live import MemoryLiveHub
from tests.platform import control_live_cases as cases


async def test_commands_arrive_in_order_and_are_drained_once():
    await cases.commands_arrive_in_order_and_are_drained_once(MemoryControlChannel())


async def test_send_from_another_thread_wakes_receive():
    await cases.send_from_another_thread_wakes_receive(MemoryControlChannel())


async def test_receive_with_zero_timeout_returns_immediately():
    await cases.receive_with_zero_timeout_returns_immediately(MemoryControlChannel())


async def test_clear_drops_pending_commands():
    await cases.clear_drops_pending_commands(MemoryControlChannel())


async def test_frame_payload_has_the_ui_keys_and_step_number():
    await cases.frame_payload_has_the_ui_keys_and_step_number(MemoryLiveHub())


async def test_paused_frame_is_labelled_human_takeover():
    await cases.paused_frame_is_labelled_human_takeover(MemoryLiveHub())


async def test_subscriber_gets_the_latest_frame_first_then_events():
    await cases.subscriber_gets_the_latest_frame_first_then_events(MemoryLiveHub())
