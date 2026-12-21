import asyncio
from types import SimpleNamespace

import pytest

from app.core.model import EventQueue, TwitchEvent
from app.feature.ai_bot.model import AiBotEvent, AiBotResponse
from app.feature.compact.data.compaction_provider import (
  CompactionProvider,
  format_events_for_compaction,
)
from app.feature.compact.domain import CompactionEvent
from app.feature.transcribe.model import TranscriptionEvents


@pytest.mark.asyncio
async def test_event_queue_cleared_previous_respects_max_count():
  queue = EventQueue(max_size=200)

  for i in range(12):
    await queue.append(
      TwitchEvent.StreamFrameDescription(description=f"frame {i}")
    )
  for i in range(3):
    await queue.append(
      TwitchEvent.StreamInfo(title=f"title {i}", category="Just Chatting")
    )
    await queue.append(TwitchEvent.Online(is_online=True))
    await queue.append(TwitchEvent.TwitchEmoteUpdate(emotes=[f"emote_{i}"]))
  for i in range(5):
    await queue.append(
      TwitchEvent.Message(id=f"m{i}", message=f"hi {i}", author="viewer")
    )
  await queue.append(TranscriptionEvents.Turn(text="стример что-то сказал"))
  await queue.append(AiBotEvent.AiTurn())

  await queue.append(CompactionEvent.CompactContext(summary="итоги стрима"))

  events = list(queue)
  frames = [e for e in events if isinstance(e, TwitchEvent.StreamFrameDescription)]
  infos = [e for e in events if isinstance(e, TwitchEvent.StreamInfo)]
  onlines = [e for e in events if isinstance(e, TwitchEvent.Online)]
  emotes = [e for e in events if isinstance(e, TwitchEvent.TwitchEmoteUpdate)]
  messages = [e for e in events if isinstance(e, TwitchEvent.Message)]
  turns = [e for e in events if isinstance(e, TranscriptionEvents.Turn)]
  ai_turns = [e for e in events if isinstance(e, AiBotEvent.AiTurn)]
  compacts = [e for e in events if isinstance(e, CompactionEvent.CompactContext)]

  assert [f.description for f in frames] == [
    "frame 7",
    "frame 8",
    "frame 9",
    "frame 10",
    "frame 11",
  ]
  assert len(infos) == 1 and infos[0].title == "title 2"
  assert len(onlines) == 2
  assert len(emotes) == 1 and emotes[0].emotes == ["emote_2"]
  assert len(messages) == 0
  assert len(turns) == 0
  assert len(ai_turns) == 0
  assert len(compacts) == 1 and compacts[0].summary == "итоги стрима"


def test_format_events_for_compaction_filters_noise_and_caps_frames():
  events = [
    CompactionEvent.CompactContext(
      summary="Please provide the list of events you would like me to summarize."
    ),
    TwitchEvent.TwitchEmoteUpdate(emotes=["fra3aLove"] * 50),
    AiBotEvent.AiTurn(),
    TwitchEvent.Message(id="1", message="привет чат", author="ignishn_"),
    TwitchEvent.SendMessage(message="привет", replies_to_id="1"),
    TranscriptionEvents.Turn(text="сегодня тестим агента"),
  ] + [
    TwitchEvent.StreamFrameDescription(description=f"frame {i}")
    for i in range(20)
  ]

  formatted = format_events_for_compaction(events, max_frames=3)
  assert "Please provide" not in formatted
  assert "fra3aLove" not in formatted
  assert "Chat ignishn_: привет чат" in formatted
  assert "Bot isskkra: привет" in formatted
  assert "Streamer audio: сегодня тестим агента" in formatted
  assert "frame 0" not in formatted
  assert "frame 17" in formatted
  assert "frame 19" in formatted


@pytest.mark.asyncio
async def test_compaction_provider_passes_events_and_prevents_concurrent_runs():
  queue = EventQueue(max_size=200)
  for i in range(6):
    await queue.append(
      TwitchEvent.Message(id=f"m{i}", message=f"msg {i}", author="u1")
    )

  calls: list[str] = []

  class FakeBot:
    async def run(self, bus, request):
      calls.append(request.instructions)
      await asyncio.sleep(0.05)
      return AiBotResponse(output="- зритель u1 написал 6 сообщений")

  config = SimpleNamespace(
    modules=SimpleNamespace(
      ai_bot=SimpleNamespace(impl=FakeBot(), compaction="compaction_params")
    ),
    providers=SimpleNamespace(compacter=SimpleNamespace(max_events=5)),
  )
  context = SimpleNamespace(
    config=config,
    event_queue=queue,
    event=TwitchEvent.Message(id="m5", message="msg 5", author="u1"),
  )
  bus = SimpleNamespace(context=context)

  published = []
  provider = CompactionProvider(cooldown_seconds=10.0)

  # Fire 3 concurrent events above max_events -> only 1 compaction should run
  await asyncio.gather(
    provider._on_event(bus, context, published.append),
    provider._on_event(bus, context, published.append),
    provider._on_event(bus, context, published.append),
  )

  # Immediate follow-up within cooldown should also be ignored
  await provider._on_event(bus, context, published.append)

  assert len(calls) == 1
  assert "Chat u1: msg 0" in calls[0]
  assert "Chat u1: msg 5" in calls[0]
  assert len(published) == 1
  assert isinstance(published[0], CompactionEvent.CompactContext)
  assert published[0].summary == "- зритель u1 написал 6 сообщений"
