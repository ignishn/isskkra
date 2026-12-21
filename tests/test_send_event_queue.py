import asyncio
from types import SimpleNamespace

import pytest

from app.core.data.cache_impl import RuntimeCache
from app.core.model import EventQueue, StreamContext, TwitchEvent
from app.feature.ai_bot.data.send_event_tool_server import SendEventToolServer


class _FakeBus:
  def __init__(self, context: StreamContext):
    self.context = context
    self.subscription = SimpleNamespace(value=context)
    self.published: list[TwitchEvent.SendMessage] = []

  def publish(self, event):
    self.published.append(event)


def _make_bus(cooldown_s: int = 15, max_queued: int = 1, queue_delay_s: float = 0.08):
  cfg = SimpleNamespace(
    tools=SimpleNamespace(
      send_event=SimpleNamespace(
        cooldown=SimpleNamespace(
          seconds=cooldown_s,
          error_description="Event {} is on cooldown.",
        ),
        max_queued=max_queued,
        queue_delay_seconds=queue_delay_s,
        allowed_events=[
          SimpleNamespace(
            name="app.core.model.TwitchEvent.SendMessage",
            description="Send message",
            cooldown=None,
          )
        ],
      )
    )
  )
  ctx = StreamContext(
    _config_getter=lambda: cfg,
    cache=RuntimeCache(),
    event_queue=EventQueue(max_size=50),
  )
  return _FakeBus(ctx)


@pytest.mark.asyncio
async def test_send_event_queues_second_and_blocks_third():
  bus = _make_bus(cooldown_s=15, max_queued=1, queue_delay_s=0.08)
  tool = SendEventToolServer()

  r1 = await tool.call_tool(bus, "SendMessage", {"message": "первое (сабка)"})
  r2 = await tool.call_tool(bus, "SendMessage", {"message": "второе (ответ)", "replies_to_id": "m1"})
  r3 = await tool.call_tool(bus, "SendMessage", {"message": "третье (флуд)"})

  assert "published" in r1
  assert "queued" in r2
  assert "on cooldown" in r3

  # Immediately only the 1st message is published
  assert len(bus.published) == 1
  assert bus.published[0].message == "первое (сабка)"

  # After queue_delay_s the 2nd message arrives automatically, 3rd never arrives
  await asyncio.sleep(0.15)
  assert len(bus.published) == 2
  assert bus.published[1].message == "второе (ответ)"
  assert bus.published[1].replies_to_id == "m1"
