import asyncio
from datetime import datetime
from pathlib import Path

import pytest

from app.core.data.cache_impl import RuntimeCache
from app.core.data.event_bus_impl import EventBusImpl
from app.core.data.event_queue_store import JsonlEventQueueStore
from app.core.domain.filter import EventFilter
from app.core.model import EventQueue, StreamContext, StreamEvent, TwitchEvent
from app.feature.ai_bot.data.context_session import ContextSession
from app.feature.ai_bot.domain import AiBot
from app.feature.ai_bot.model import AiBotEvent
from app.feature.compact.domain import CompactionEvent
from app.feature.encode.model import Message, TextContent


class _PassFilter(EventFilter):
  async def filter(self, bus, context, event: StreamEvent) -> StreamEvent | None:
    if AiBot not in event.options.extras:
      event.options.extras[AiBot] = Message(
        role="assistant" if event.options.ai_generated else "user",
        content=[TextContent(text=f"{type(event).__name__}:{event.event_id}")],
      )
    return event


@pytest.mark.asyncio
async def test_event_queue_persists_and_restores_all_types(tmp_path: Path):
  path = tmp_path / "fra3a_events.jsonl"
  store = JsonlEventQueueStore(path=path, max_size=50)
  queue = EventQueue(max_size=50, store=store)

  msg = TwitchEvent.Message(
    id="m1",
    message="привет искра",
    author="ignishn_",
    replies_to_id="m0",
    replies_to=TwitchEvent.Message(id="m0", message="исходник", author="isskkra"),
  )
  msg.options.extras[AiBot] = Message(
    role="user",
    content=[TextContent(text="Message[m1] привет искра")],
  )

  call_turn = AiBotEvent.AiTurn()
  call_turn.options.ai_generated = True
  call_turn.options.extras[AiBot] = {
    "type": "function_call",
    "call_id": "call_1",
    "name": "send_event",
    "arguments": "{}",
  }

  output_turn = AiBotEvent.AiTurn()
  output_turn.options.ai_generated = True
  output_turn.options.extras[AiBot] = {
    "type": "function_call_output",
    "call_id": "call_1",
    "output": "Event published",
  }

  orphan_call = AiBotEvent.AiTurn()
  orphan_call.options.ai_generated = True
  orphan_call.options.extras[AiBot] = {
    "type": "function_call",
    "call_id": "call_orphan",
    "name": "send_event",
    "arguments": "{}",
  }

  sent = TwitchEvent.SendMessage(message="ну привет", replies_to_id="m1")
  sent.options.ai_generated = True
  sent.options.extras[AiBot] = Message(
    role="assistant",
    content=[TextContent(text="SendMessage ну привет")],
  )

  frame = TwitchEvent.StreamFrame(b64encoded_frame="AAAA" * 100)
  frame_desc = TwitchEvent.StreamFrameDescription(description="игрок бежит по карте")
  frame_desc.options.extras[AiBot] = Message(
    role="user",
    content=[TextContent(text="StreamFrameDescription")],
  )

  for ev in [msg, call_turn, output_turn, orphan_call, sent, frame, frame_desc]:
    await queue.append(ev)

  # Inject a corrupted line to ensure graceful recovery
  with path.open("a", encoding="utf-8") as f:
    f.write("{corrupted json\n")

  # Simulate restart
  reloaded_store = JsonlEventQueueStore(path=path, max_size=50)
  reloaded_queue = EventQueue(max_size=50, store=reloaded_store)
  events = list(reloaded_queue)

  # StreamFrame skipped, orphan_call dropped, corrupted line skipped -> 5 events restored
  assert len(events) == 5
  assert isinstance(events[0], TwitchEvent.Message)
  assert events[0].message == "привет искра"
  assert events[0].replies_to is not None
  assert events[0].replies_to.message == "исходник"
  assert isinstance(events[0].options.extras[AiBot], Message)

  assert isinstance(events[1], AiBotEvent.AiTurn)
  assert events[1].options.extras[AiBot]["call_id"] == "call_1"
  assert isinstance(events[2], AiBotEvent.AiTurn)
  assert events[2].options.extras[AiBot]["type"] == "function_call_output"

  assert isinstance(events[3], TwitchEvent.SendMessage)
  assert events[3].message == "ну привет"
  assert isinstance(events[4], TwitchEvent.StreamFrameDescription)
  assert events[4].description == "игрок бежит по карте"


@pytest.mark.asyncio
async def test_event_bus_persists_and_context_session_reloads(tmp_path: Path):
  path = tmp_path / "bus_events.jsonl"
  q1 = EventQueue(max_size=50, store=JsonlEventQueueStore(path=path, max_size=50))
  ctx1 = StreamContext(_config_getter=lambda: None, cache=RuntimeCache(), event_queue=q1)
  bus1 = EventBusImpl(ctx1, _PassFilter())

  with bus1:
    bus1.publish(TwitchEvent.Message(id="1", message="первое", author="u1"))
    bus1.publish(TwitchEvent.Message(id="2", message="второе", author="u2"))
    await asyncio.sleep(0.05)

  assert path.exists()

  # Restart with fresh queue & bus
  q2 = EventQueue(max_size=50, store=JsonlEventQueueStore(path=path, max_size=50))
  ctx2 = StreamContext(_config_getter=lambda: None, cache=RuntimeCache(), event_queue=q2)
  bus2 = EventBusImpl(ctx2, _PassFilter())
  session = ContextSession(bus2, filter=lambda e: True)
  items = await session.get_items()
  assert len(items) == 2
  assert items[0]["role"] == "user"
  assert "Message:" in items[0]["content"][0]["text"]


@pytest.mark.asyncio
async def test_compaction_rewrites_store(tmp_path: Path):
  path = tmp_path / "compact_events.jsonl"
  q = EventQueue(max_size=50, store=JsonlEventQueueStore(path=path, max_size=50))
  await q.append(TwitchEvent.Message(id="1", message="старое", author="u1"))
  await q.append(TwitchEvent.Message(id="2", message="старое 2", author="u2"))
  await q.append(CompactionEvent.CompactContext(summary="краткий итог"))

  reloaded = list(EventQueue(max_size=50, store=JsonlEventQueueStore(path=path, max_size=50)))
  assert len(reloaded) == 1
  assert isinstance(reloaded[0], CompactionEvent.CompactContext)
  assert reloaded[0].summary == "краткий итог"
