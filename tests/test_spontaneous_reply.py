import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from app.core.data.cache_impl import RuntimeCache
from app.core.model import EventQueue, StreamContext, TwitchEvent
from app.feature.ai_bot.data.ai_bot_provider import AiBotProvider
from app.feature.transcribe.model.event import TranscriptionEvents


class _FakeBot:
  def __init__(self):
    self.calls = []

  async def run(self, bus, request):
    self.calls.append(request)


class _FakeBus:
  def __init__(self, context: StreamContext):
    self.context = context


def _make_config(
  bot: _FakeBot,
  enabled: bool = True,
  min_interval: int = 30,
  max_interval: int = 120,
  only_when_online: bool = True,
  min_new_events: int = 3,
  cooldown: int = 15,
):
  return SimpleNamespace(
    providers=SimpleNamespace(
      ai_bot=SimpleNamespace(
        cooldown=cooldown,
        spontaneous=SimpleNamespace(
          enabled=enabled,
          min_interval=min_interval,
          max_interval=max_interval,
          only_when_online=only_when_online,
          min_new_events=min_new_events,
          instruction="spontaneous test instruction",
        ),
      ),
    ),
    modules=SimpleNamespace(
      ai_bot=SimpleNamespace(
        impl=bot,
        response="response_params",
      ),
    ),
  )


@pytest.mark.asyncio
async def test_spontaneous_skips_when_offline():
  bot = _FakeBot()
  q = EventQueue(max_size=50)
  await q.append(TwitchEvent.Online(is_online=False))
  for i in range(4):
    await q.append(TwitchEvent.Message(id=str(i), message=f"msg {i}", author="u1"))

  cfg = _make_config(bot)
  ctx = StreamContext(_config_getter=lambda: cfg, cache=RuntimeCache(), event_queue=q)
  provider = AiBotProvider()

  triggered = await provider._maybe_spontaneous_reply(_FakeBus(ctx))
  assert triggered is False
  assert len(bot.calls) == 0


@pytest.mark.asyncio
async def test_spontaneous_skips_with_too_few_events():
  bot = _FakeBot()
  q = EventQueue(max_size=50)
  await q.append(TwitchEvent.Online(is_online=True))
  await q.append(TwitchEvent.Message(id="1", message="one", author="u1"))
  await q.append(TwitchEvent.Message(id="2", message="two", author="u2"))

  cfg = _make_config(bot, min_new_events=3)
  ctx = StreamContext(_config_getter=lambda: cfg, cache=RuntimeCache(), event_queue=q)
  provider = AiBotProvider()

  triggered = await provider._maybe_spontaneous_reply(_FakeBus(ctx))
  assert triggered is False
  assert len(bot.calls) == 0


@pytest.mark.asyncio
async def test_spontaneous_triggers_when_online_and_active():
  bot = _FakeBot()
  q = EventQueue(max_size=50)
  await q.append(TwitchEvent.Online(is_online=True))
  await q.append(TwitchEvent.Message(id="1", message="msg 1", author="u1"))
  await q.append(TwitchEvent.Message(id="2", message="msg 2", author="u2"))
  await q.append(TwitchEvent.StreamFrameDescription(description="streamer laughing"))

  cfg = _make_config(bot, min_new_events=3)
  ctx = StreamContext(_config_getter=lambda: cfg, cache=RuntimeCache(), event_queue=q)
  provider = AiBotProvider()

  triggered = await provider._maybe_spontaneous_reply(_FakeBus(ctx))
  assert triggered is True
  assert len(bot.calls) == 1
  assert bot.calls[0].instructions == "spontaneous test instruction"

  # Immediately calling again must be blocked by min_interval / last_used
  await q.append(TwitchEvent.Message(id="3", message="msg 3", author="u3"))
  await q.append(TwitchEvent.Message(id="4", message="msg 4", author="u4"))
  await q.append(TwitchEvent.Message(id="5", message="msg 5", author="u5"))
  triggered_again = await provider._maybe_spontaneous_reply(_FakeBus(ctx))
  assert triggered_again is False
  assert len(bot.calls) == 1


@pytest.mark.asyncio
async def test_spontaneous_respects_recent_reactive_reply():
  bot = _FakeBot()
  q = EventQueue(max_size=50)
  now = datetime.now()
  await q.append(TwitchEvent.Online(is_online=True))
  await q.append(
    TwitchEvent.SendMessage(
      message="recent reply",
      timestamp=now - timedelta(seconds=10),
    )
  )
  for i in range(4):
    await q.append(TwitchEvent.Message(id=str(i), message=f"msg {i}", author="u1"))

  cfg = _make_config(bot, min_interval=30, min_new_events=3)
  ctx = StreamContext(_config_getter=lambda: cfg, cache=RuntimeCache(), event_queue=q)
  provider = AiBotProvider()

  triggered = await provider._maybe_spontaneous_reply(_FakeBus(ctx))
  assert triggered is False
  assert len(bot.calls) == 0


@pytest.mark.asyncio
async def test_spontaneous_loop_resets_timer_on_reactive_reply():
  bot = _FakeBot()
  q = EventQueue(max_size=50)
  await q.append(TwitchEvent.Online(is_online=True))
  for i in range(4):
    await q.append(TwitchEvent.Message(id=str(i), message=f"msg {i}", author="u1"))

  cfg = _make_config(bot, min_interval=1, max_interval=1, min_new_events=3, cooldown=0)
  ctx = StreamContext(_config_getter=lambda: cfg, cache=RuntimeCache(), event_queue=q)
  provider = AiBotProvider()
  bus = _FakeBus(ctx)

  task = asyncio.create_task(provider._spontaneous_loop(bus))
  try:
    await asyncio.sleep(0.5)
    provider._reset_spontaneous_timer()
    await asyncio.sleep(0.6)
    # 1.1s total elapsed, but only 0.6s since reset -> must NOT be armed yet
    assert provider._spontaneous_armed is False
    assert len(bot.calls) == 0
    await asyncio.sleep(0.6)
    # 1.2s since reset -> armed, waiting for next fresh event (doesn't fire blind)
    assert provider._spontaneous_armed is True
    assert len(bot.calls) == 0

    # Frame alone should NOT trigger armed spontaneous reply
    frame_ctx = StreamContext(
      _config_getter=lambda: cfg,
      cache=ctx.cache,
      event_queue=q,
      event=TwitchEvent.StreamFrameDescription(description="static desktop"),
    )
    await provider._handle(bus, frame_ctx)
    assert len(bot.calls) == 0
    assert provider._spontaneous_armed is True

    # Fresh Turn (streamer speech) triggers immediately and disarms
    turn = TranscriptionEvents.Turn(text="стример сказал что-то смешное")
    await q.append(turn)
    turn_ctx = StreamContext(
      _config_getter=lambda: cfg,
      cache=ctx.cache,
      event_queue=q,
      event=turn,
    )
    await provider._handle(bus, turn_ctx)
    assert len(bot.calls) == 1
    assert provider._spontaneous_armed is False
  finally:
    task.cancel()
    try:
      await task
    except asyncio.CancelledError:
      pass


@pytest.mark.asyncio
async def test_reactive_reply_pins_triggering_message_even_if_newer_turn_arrives():
  from app.feature.ai_bot.data.reply_gate import ReplyGateDecision
  from app.feature.ai_bot.model import AiBotResponse

  q = EventQueue(max_size=50)
  msg = TwitchEvent.Message(
    id="msg-tts-1",
    message='искра напиши "!tts magical_girls"',
    author="ignishn_",
  )
  await q.append(msg)

  class _GateAndResponseBot:
    def __init__(self):
      self.response_requests = []

    async def run(self, bus, request):
      if request.params == "gate_params":
        # Simulate a newer Turn arriving while the gate is running
        await q.append(TranscriptionEvents.Turn(text="Limit 15 minutes."))
        return AiBotResponse(
          output=ReplyGateDecision(target="bot", message_kind="question_or_topic")
        )
      self.response_requests.append(request)
      return AiBotResponse(output="")

  bot = _GateAndResponseBot()
  cfg = SimpleNamespace(
    providers=SimpleNamespace(
      twitch=SimpleNamespace(sub="fra3a"),
      ai_bot=SimpleNamespace(
        cooldown=0,
        match_regex="@isskkra.*",
        spontaneous=SimpleNamespace(
          enabled=False,
          min_interval=60,
          max_interval=120,
          only_when_online=True,
          min_new_events=3,
          instruction="",
        ),
      ),
    ),
    modules=SimpleNamespace(
      ai_bot=SimpleNamespace(
        impl=bot,
        response="response_params",
        addressing_detector="gate_params",
      ),
    ),
  )
  ctx = StreamContext(
    _config_getter=lambda: cfg,
    cache=RuntimeCache(),
    event_queue=q,
    event=msg,
  )
  provider = AiBotProvider()
  replied = await provider._handle_message(_FakeBus(ctx), ctx)

  assert replied is True
  assert len(bot.response_requests) == 1
  instr = bot.response_requests[0].instructions
  assert "ignishn_" in instr
  assert "msg-tts-1" in instr
  assert "!tts magical_girls" in instr
