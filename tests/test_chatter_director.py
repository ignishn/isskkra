import asyncio
import random
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from app.core.data.cache_impl import RuntimeCache
from app.core.model import EventQueue, StreamContext, TwitchEvent
from app.core.model.keys import Config
from app.feature.ai_bot.data.ai_bot_provider import AiBotProvider
from app.feature.ai_bot.data.chatter_director import (
  BudgetConfig,
  ChatterBudgeter,
  DirectorDecision,
  DirectorEvent,
  FastWaveResponder,
  ResolvedDirectorAction,
  WaveSignal,
  classify_event_trigger,
  collect_channel_emotes,
  compute_activity_mode,
  extract_director_window,
  is_action_still_fresh,
  is_question_already_answered,
  resolve_director_decision,
)
from app.feature.ai_bot.data.openai_ai_bot import OpenAIBot, is_send_event_accepted
from app.feature.ai_bot.data.send_event_tool_server import SendEventToolServer
from app.feature.ai_bot.model import AiBotResponse
from app.feature.transcribe.model.event import TranscriptionEvents


class _FakeBus:
  def __init__(self, context: StreamContext, *, on_publish=None, block_send: bool = False):
    self.context = context
    self.subscription = SimpleNamespace(value=context)
    self.published: list = []
    self._on_publish = on_publish
    self._block_send = block_send

  def publish(self, event):
    if self._block_send and isinstance(event, TwitchEvent.SendMessage):
      return
    self.published.append(event)
    if self._on_publish is not None:
      self._on_publish(event)


def _make_director_config(bot, **director_overrides):
  defaults = dict(
    enabled=True,
    high_debounce_seconds=0.04,
    normal_debounce_seconds=0.06,
    min_normal_check_interval_seconds=0.0,
    unanswered_question_defer_seconds=0.10,
  )
  defaults.update(director_overrides)
  return SimpleNamespace(
    providers=SimpleNamespace(
      twitch=SimpleNamespace(sub="fra3a"),
      ai_bot=SimpleNamespace(
        cooldown=15,
        match_regex="@isskkra.*",
        spontaneous=SimpleNamespace(enabled=False),
        director=Config.Providers.AiBot.Director(**defaults),
      ),
    ),
    modules=SimpleNamespace(
      ai_bot=SimpleNamespace(
        impl=bot,
        response="response_params",
        addressing_detector="gate_params",
        chatter_director="director_params",
      ),
    ),
  )


def test_budgeter_modes_respect_configured_sov_and_quiet_chat():
  now = datetime(2026, 12, 22, 12, 0, 0)
  b = ChatterBudgeter(BudgetConfig(medium_max_sov=0.10, low_max_sov=0.08))

  lurk = compute_activity_mode(1)
  chill = compute_activity_mode(8)
  hype = compute_activity_mode(20)
  assert (lurk.mode, chill.mode, hype.mode) == ("LURKING", "CHILL", "HYPE")
  assert lurk.sov_scale < chill.sov_scale < hype.sov_scale

  # Quiet chat blocks medium/low, allows high
  ok_low, r_low = b.can_speak("low", now, human_msgs_in_window=1, mode_policy=lurk)
  assert not ok_low and "quiet_chat" in (r_low or "")
  ok_high, _ = b.can_speak("high", now, author="u1", human_msgs_in_window=1, mode_policy=lurk)
  assert ok_high

  # Configured medium_max_sov=0.10 is respected (not overridden by hardcoded 0.18!)
  b.record_reply(now - timedelta(seconds=40), author="u1")
  # 1 bot / (8 human + 1 bot) = 0.111 >= 0.10 -> must be blocked in CHILL!
  ok_med, r_med = b.can_speak("medium", now, author="u2", human_msgs_in_window=8, mode_policy=chill)
  assert not ok_med and "sov_medium" in (r_med or "")


def test_budgeter_fatigue_spam_brushoff_and_ordered_dedup():
  t0 = datetime(2026, 12, 22, 12, 0, 0)
  b = ChatterBudgeter(BudgetConfig(max_in_30s=5, max_in_60s=5))
  b.record_reply(t0, author="u1", target_message_id="m1")
  assert b.can_speak("high", t0 + timedelta(seconds=8), author="u1", human_msgs_in_window=10)[0]
  b.record_reply(t0 + timedelta(seconds=8), author="u1", target_message_id="m2")
  ok3_early, r3 = b.can_speak("high", t0 + timedelta(seconds=15), author="u1", human_msgs_in_window=10)
  assert not ok3_early and "user_third_turn_gap" in (r3 or "")
  b.record_reply(t0 + timedelta(seconds=22), author="u1", target_message_id="m3")
  ok4, r4 = b.can_speak("high", t0 + timedelta(seconds=42), author="u1", human_msgs_in_window=10)
  assert not ok4 and "user_fatigue" in (r4 or "")

  # Spam brushoff fires ONCE on 2nd DISTINCT offending msg_id, and cooldown commits ONLY on confirm
  b2 = ChatterBudgeter(BudgetConfig(min_gap_seconds=5))
  b2.record_reply(t0, author="troll")
  assert b2.should_brushoff_spam("troll", "spam-1", t0 + timedelta(seconds=6)) is False
  # Re-evaluating the SAME message ID must NOT generate a 2nd strike!
  assert b2.should_brushoff_spam("troll", "spam-1", t0 + timedelta(seconds=8)) is False
  assert b2.should_brushoff_spam("troll", "spam-2", t0 + timedelta(seconds=12)) is True
  # Before confirm_spam_brushoff, user is NOT yet in 60s spam cooldown (protects against silent/failed roast)
  assert b2.can_speak("high", t0 + timedelta(seconds=20), author="troll")[0] is True
  b2.confirm_spam_brushoff("troll", t0 + timedelta(seconds=12))
  assert b2.should_brushoff_spam("troll", "spam-3", t0 + timedelta(seconds=25)) is False
  ok_troll, r_troll = b2.can_speak("high", t0 + timedelta(seconds=30), author="troll")
  assert not ok_troll and "user_spam_cooldown" in (r_troll or "")

  # Ordered FIFO eviction keeps the newest message IDs intact
  b3 = ChatterBudgeter(BudgetConfig(min_gap_seconds=0))
  for i in range(320):
    b3.record_reply(t0 + timedelta(seconds=i), target_message_id=f"msg-{i}")
  assert "msg-319" in b3.replied_message_ids
  assert "msg-0" not in b3.replied_message_ids


def test_resolve_director_guardrails_including_promoted_pass():
  now = datetime(2026, 12, 22, 12, 0, 0)
  ev_tts = DirectorEvent("chat", "!!! что ты играешь?", now - timedelta(seconds=3), ref_id=1, message_id="m1", author="igor", is_tts=True)
  ev_stale = DirectorEvent("chat", "на этой базе можно обучить ии", now - timedelta(seconds=40), ref_id=2, message_id="m2", author="peter")
  ev_v2v = DirectorEvent("chat", "@u2 погнали в катку", now - timedelta(seconds=4), ref_id=3, message_id="m3", author="u1", reply_to_author="u2")
  ev_direct = DirectorEvent("chat", "искра ты тоже спать?", now - timedelta(seconds=2), ref_id=4, message_id="m4", author="ignishn_")
  ev_vtuber = DirectorEvent("chat", "ты же настоящая робот, какая игра", now - timedelta(seconds=2), ref_id=5, message_id="m5", author="igor")
  ref_map = {1: ev_tts, 2: ev_stale, 3: ev_v2v, 4: ev_direct, 5: ev_vtuber}
  events = list(ref_map.values())

  assert not resolve_director_decision(
    DirectorDecision(addressed_to="general_chat", intent="unanswered_chat_question", action="reply_viewer", target_ref=1, urgency="medium"),
    ref_map, now, events=events,
  ).should_act
  assert not resolve_director_decision(
    DirectorDecision(addressed_to="general_chat", intent="funny_or_notable_moment", action="reply_viewer", target_ref=2, urgency="medium"),
    ref_map, now, events=events,
  ).should_act
  assert not resolve_director_decision(
    DirectorDecision(addressed_to="other_viewer", intent="funny_or_notable_moment", action="reply_viewer", target_ref=3, urgency="medium"),
    ref_map, now, events=events,
  ).should_act

  # Promoted action="pass" with unrelated message MUST NOT bypass has_link guardrail!
  r_bypass = resolve_director_decision(
    DirectorDecision(addressed_to="bot", intent="direct_question_or_topic", action="pass", target_ref=5, urgency="low"),
    ref_map, now, events=events,
  )
  assert not r_bypass.should_act and r_bypass.override_reason == "unverified_direct_bot_link"

  # Direct banter with real mention resolves to high
  r_ok = resolve_director_decision(
    DirectorDecision(addressed_to="bot", intent="direct_banter_or_farewell", action="reply_viewer", target_ref=4, urgency="medium"),
    ref_map, now, events=events,
  )
  assert r_ok.should_act and r_ok.urgency == "high" and r_ok.target_event == ev_direct

  # join_wave always prefers verified wave root even if LLM returns unrelated/out-of-range ref
  wave = WaveSignal("greeting", ("u1", "u2"), target_ref=4, target_author="ignishn_", target_message_id="m4")
  r_wave = resolve_director_decision(
    DirectorDecision(addressed_to="general_chat", intent="greeting_or_farewell_wave", action="join_wave", target_ref=5, urgency="low"),
    ref_map, now, events=events, wave=wave,
  )
  assert r_wave.should_act and r_wave.target_event == ev_direct

  # Internal spam_brushoff intent must NOT leak into LLM DirectorDecision schema
  assert "spam_brushoff" not in str(DirectorDecision.model_json_schema())


def test_voice_event_binding_and_event_id_dedup():
  now = datetime(2026, 12, 22, 12, 0, 0)
  v_old = DirectorEvent("voice", "Искра ты тут?", now - timedelta(seconds=10), message_id="voice-1")
  v_other = DirectorEvent("voice", "ладно погнали дальше", now - timedelta(seconds=3), message_id="voice-2")
  dec = DirectorDecision(addressed_to="bot", intent="streamer_voice_to_bot", action="react_stream", urgency="high")

  res = resolve_director_decision(dec, {}, now, events=[v_old, v_other])
  assert res.should_act and res.target_event is not None and res.target_event.message_id == "voice-1"
  from app.feature.ai_bot.data.chatter_director import build_response_instruction
  instr = build_response_instruction(res, now, streamer_name="fra3a")
  assert "Искра ты тут?" in instr

  # Once voice-1 is replied, re-evaluating it is blocked by already_replied
  b = ChatterBudgeter(BudgetConfig(min_gap_seconds=0))
  b.record_reply(now, target_message_id=res.target_event.message_id)
  ok, reason = b.can_speak("high", now + timedelta(seconds=4), target_message_id=res.target_event.message_id)
  assert not ok and reason == "already_replied:voice-1"

  # streamer_question_to_chat binds exact question turn (ignoring newer non-question monologue) & quotes it
  v_q = DirectorEvent("voice", "Чат, во что поиграть после этого?", now - timedelta(seconds=6), ref_id=1, message_id="voice-q")
  v_mono = DirectorEvent("voice", "ну вот типа ладно сейчас открою", now - timedelta(seconds=2), ref_id=2, message_id="voice-m")
  r_q = resolve_director_decision(
    DirectorDecision(addressed_to="general_chat", intent="streamer_question_to_chat", action="react_stream", target_ref=1, urgency="medium"),
    {1: v_q, 2: v_mono}, now, events=[v_q, v_mono],
  )
  assert r_q.should_act and r_q.target_event == v_q
  assert "во что поиграть" in build_response_instruction(r_q, now, streamer_name="fra3a")

  # reply_viewer MUST reject a voice target_ref
  r_bad_kind = resolve_director_decision(
    DirectorDecision(addressed_to="bot", intent="direct_question_or_topic", action="reply_viewer", target_ref=1, urgency="high"),
    {1: v_q}, now, events=[v_q],
  )
  assert not r_bad_kind.should_act

  # Stale voice rejected for streamer_question_to_chat
  v_stale = DirectorEvent("voice", "чат как думаете?", now - timedelta(seconds=30), message_id="voice-old")
  r_stale = resolve_director_decision(
    DirectorDecision(addressed_to="general_chat", intent="streamer_question_to_chat", action="react_stream", urgency="medium"),
    {}, now, events=[v_stale],
  )
  assert not r_stale.should_act and r_stale.override_reason == "stale_or_missing_voice"

  # answer_to_bot_question rejects reply addressed to another viewer; prune=False preserves cooldowns
  ev_other_q = DirectorEvent("chat", "да", now - timedelta(seconds=2), ref_id=3, message_id="mo", author="u1", reply_to_author="u2", reply_to_text="ты идешь?")
  bot_prev = DirectorEvent("bot", "ты как?", now - timedelta(seconds=10), author="isskkra", reply_to_author="u1")
  r_other = resolve_director_decision(
    DirectorDecision(addressed_to="bot", intent="answer_to_bot_question", action="reply_viewer", target_ref=3, urgency="high"),
    {3: ev_other_q}, now, events=[bot_prev, ev_other_q],
  )
  assert not r_other.should_act and r_other.override_reason == "reply_not_to_bot"

  b_prune = ChatterBudgeter(BudgetConfig(user_spam_cooldown_seconds=10))
  b_prune.confirm_spam_brushoff("other_user", now)
  assert b_prune.check_user_fatigue("u1", "high", now + timedelta(seconds=20), prune=False) is None
  assert "other_user" in b_prune.user_spam_cooldown_until


def test_is_send_event_accepted_and_concurrent_send_guard():
  assert is_send_event_accepted("Event SendMessage published") is True
  assert is_send_event_accepted("Event SendMessage queued and will be published in 5s.") is True
  assert is_send_event_accepted("Event SendMessage is not published, it is on cooldown.") is False
  assert is_send_event_accepted("Failed to create event SendMessage: bad") is False

  # Verify concurrent parallel send_event calls only publish ONCE
  async def _run():
    cfg = SimpleNamespace(
      tools=SimpleNamespace(
        send_event=SimpleNamespace(
          description="Send event {}",
          cooldown=SimpleNamespace(seconds=5, error_description="Event {} is not published, it is on cooldown."),
          max_queued=1,
          queue_delay_seconds=0.05,
          allowed_events=[SimpleNamespace(name="app.core.model.TwitchEvent.SendMessage", description="Send", cooldown=None)],
        )
      )
    )
    ctx = StreamContext(_config_getter=lambda: cfg, cache=RuntimeCache(), event_queue=EventQueue(max_size=20))
    bus = _FakeBus(ctx)
    bot = OpenAIBot()
    server = SendEventToolServer()
    from app.feature.tool.model import ToolDescription
    desc = ToolDescription(name="send_event", description="Send", tool_type="func")
    send_guard = {"claimed": False}
    tool = bot._func_tool_server_to_tool(bus, server, desc, send_guard=send_guard)
    # Invoke both parallel calls concurrently via on_invoke_tool
    r1, r2 = await asyncio.gather(
      tool.on_invoke_tool(None, '{"event_type":"SendMessage","payload":{"message":"first"}}'),
      tool.on_invoke_tool(None, '{"event_type":"SendMessage","payload":{"message":"second"}}'),
    )
    await asyncio.sleep(0.1)
    assert len(bus.published) == 1
    assert any("Already sent" in r for r in (r1, r2))

  asyncio.run(_run())


def test_wave_detection_echo_dedup_and_question_answered():
  t0 = datetime(2026, 12, 22, 12, 0, 0)
  q = EventQueue(max_size=50)
  asyncio.run(q.append(TwitchEvent.Message(id="nb", author="nightbot", message="7TV", timestamp=t0 - timedelta(seconds=12))))
  asyncio.run(q.append(TwitchEvent.SendMessage(message="привет всем", timestamp=t0 - timedelta(seconds=9))))
  asyncio.run(q.append(TwitchEvent.Message(id="v_mid", author="u1", message="ку", timestamp=t0 - timedelta(seconds=8))))
  # IRC echo arriving AFTER another viewer message must still be deduplicated!
  asyncio.run(q.append(TwitchEvent.Message(id="echo", author="isskkra", message="привет всем", timestamp=t0 - timedelta(seconds=7))))
  asyncio.run(q.append(TwitchEvent.Message(id="w1", author="wartunel", message="Фраза, чат, приветик)", timestamp=t0 - timedelta(seconds=6))))
  asyncio.run(q.append(TwitchEvent.Message(
    id="w2", author="ocity", message="@wartunel fra3aPrivet", timestamp=t0 - timedelta(seconds=2),
    replies_to_id="w1", replies_to=TwitchEvent.Message(id="w1", author="wartunel", message="Фраза, чат, приветик)"),
  )))
  events, _, stats = extract_director_window(q, t0)
  assert sum(1 for e in events if e.kind == "bot") == 1
  assert all(e.author != "nightbot" for e in events)
  assert stats.wave is not None and stats.wave.kind == "greeting" and stats.wave.target_author == "wartunel"

  # Echoing a question ("?") must NOT count as answering it; streamer voice DOES count
  q_ev = DirectorEvent("chat", "А логи твича сколько хранятся? месяц?", t0, ref_id=1, message_id="q1", author="seriy0")
  res = ResolvedDirectorAction("reply_viewer", "medium", "unanswered_chat_question", q_ev)
  q2 = EventQueue(max_size=20)
  asyncio.run(q2.append(TwitchEvent.Message(id="q1", author="seriy0", message=q_ev.text, timestamp=t0)))
  asyncio.run(q2.append(TwitchEvent.Message(id="e1", author="v2", message="тоже интересно, логи твича сколько хранятся?", timestamp=t0 + timedelta(seconds=2))))
  assert is_question_already_answered(res, q2, t0 + timedelta(seconds=5))[0] is False
  asyncio.run(q2.append(TranscriptionEvents.Turn(text="Speaker 1: логи твича сколько хранятся? смотря где", timestamp=t0 + timedelta(seconds=4))))
  assert is_question_already_answered(res, q2, t0 + timedelta(seconds=6)) == (True, "answered_by_streamer_voice")

  # Voice mention trigger check
  assert classify_event_trigger(TranscriptionEvents.Turn(text="Искра, как тебе?", timestamp=t0), [], t0) == "high"
  assert classify_event_trigger(TranscriptionEvents.Turn(text="Ну погнали дальше", timestamp=t0), [], t0) == "normal"

  # Bare emotes (channel + cross-channel CamelCase) and streamer-account easter eggs are ignored
  from app.feature.ai_bot.data.chatter_director import is_bare_emote_or_reaction
  assert is_bare_emote_or_reaction("@isskkra fra3aStesnyaetsa", ["fra3aStesnyaetsa"]) is True
  assert is_bare_emote_or_reaction("@isskkra henyaFlushed", []) is True
  assert is_bare_emote_or_reaction("@isskkra xd", []) is True
  assert is_bare_emote_or_reaction("@isskkra чв", []) is False
  assert classify_event_trigger(
    TwitchEvent.Message(id="em1", author="a2mechka", message="@isskkra fra3aStesnyaetsa", timestamp=t0),
    [], t0, channel_emotes=["fra3aStesnyaetsa"],
  ) == "ignore"
  assert classify_event_trigger(
    TwitchEvent.Message(id="em2", author="potapkam", message="@isskkra henyaFlushed", timestamp=t0),
    [], t0,
  ) == "ignore"
  assert classify_event_trigger(
    TwitchEvent.Message(id="egg1", author="fra3a", message="@isskkra йоу бро я некрониха", timestamp=t0),
    [], t0, streamer_name="fra3a",
  ) == "ignore"
  # Non-bot greeting wave with emotes still triggers normal check
  assert classify_event_trigger(
    TwitchEvent.Message(id="gw1", author="ocity", message="@wartunel fra3aPrivet", timestamp=t0),
    [], t0, channel_emotes=["fra3aPrivet"],
  ) == "normal"


def test_fast_wave_responder_and_freshness():
  q = EventQueue(max_size=20)
  asyncio.run(q.append(TwitchEvent.TwitchEmoteUpdate(emotes=["fra3aPrivet", "fra3aLeave"])))
  asyncio.run(q.append(TwitchEvent.SvnTvEmoteUpdate(emotes=["guraWave", "peepoBye", "Bedge"])))
  emotes = collect_channel_emotes(q)
  r = FastWaveResponder(rng=random.Random(42))
  greets = [r.generate("greeting", emotes) for _ in range(4)]
  assert len(set(greets)) == 4
  now = datetime(2026, 12, 22, 12, 0, 0)
  stale = ResolvedDirectorAction("reply_viewer", "low", "funny_or_notable_moment", DirectorEvent("chat", "hi", now - timedelta(seconds=30)))
  assert is_action_still_fresh(stale, now, max_non_high_age_seconds=20) is False


@pytest.mark.asyncio
async def test_preemption_with_real_min_gap_does_not_burn_budget():
  """Production min_gap_seconds=5 MUST NOT block high ping when preempting an unsent low task."""
  now = datetime.now()
  q = EventQueue(max_size=50)
  await q.append(TwitchEvent.Online(is_online=True, timestamp=now - timedelta(seconds=60)))
  for i in range(4):
    await q.append(TwitchEvent.Message(id=f"bg-{i}", author=f"v{i}", message=f"сообщение {i}", timestamp=now - timedelta(seconds=10 - i)))

  low_started = asyncio.Event()
  low_cancelled = asyncio.Event()
  high_done = asyncio.Event()
  response_calls: list[str] = []

  class _MockBot:
    def __init__(self):
      self.dir_calls = 0

    async def run(self, bus, request):
      if request.params == "director_params":
        self.dir_calls += 1
        if self.dir_calls == 1:
          return AiBotResponse(output=DirectorDecision(addressed_to="general_chat", intent="funny_or_notable_moment", action="react_stream", urgency="low"))
        return AiBotResponse(output=DirectorDecision(addressed_to="bot", intent="direct_question_or_topic", action="reply_viewer", target_ref=5, urgency="high"))
      response_calls.append(request.instructions)
      if len(response_calls) == 1:
        low_started.set()
        try:
          await asyncio.sleep(5.0)
        except asyncio.CancelledError:
          low_cancelled.set()
          raise
      else:
        bus.publish(TwitchEvent.SendMessage(message="тут я", replies_to_id="ping-1", timestamp=datetime.now()))
        high_done.set()
      return AiBotResponse(output="Event SendMessage published")

  cfg = _make_director_config(_MockBot(), min_gap_seconds=5)  # REAL 5s min_gap!
  cache = RuntimeCache()
  ctx = StreamContext(_config_getter=lambda: cfg, cache=cache, event_queue=q)
  provider = AiBotProvider()
  bus = _FakeBus(
    ctx,
    on_publish=lambda ev: asyncio.create_task(
      provider._handle(bus, StreamContext(_config_getter=lambda: cfg, cache=cache, event_queue=q, event=ev))
    ),
  )

  await provider._run_director_cycle(bus, trigger_kind="normal")
  await asyncio.wait_for(low_started.wait(), timeout=1.0)

  ping = TwitchEvent.Message(id="ping-1", author="ignishn_", message="искра, ты тут?", timestamp=datetime.now())
  await q.append(ping)
  await provider._handle(bus, StreamContext(_config_getter=lambda: cfg, cache=cache, event_queue=q, event=ping))

  await asyncio.wait_for(low_cancelled.wait(), timeout=1.0)
  await asyncio.wait_for(high_done.wait(), timeout=1.0)
  await asyncio.sleep(0.03)
  assert len(response_calls) == 2 and "ping-1" in response_calls[1]
  async with provider._cache(bus) as pd:
    assert len(pd.budgeter.bot_reply_timestamps) == 1
    assert "ping-1" in pd.budgeter.replied_message_ids


@pytest.mark.asyncio
async def test_spam_brushoff_never_roasts_innocent_bystander():
  now = datetime.now()
  q = EventQueue(max_size=50)
  await q.append(TwitchEvent.Online(is_online=True, timestamp=now - timedelta(seconds=60)))
  await q.append(TwitchEvent.Message(id="t1", author="troll", message="@isskkra ответь", timestamp=now - timedelta(seconds=12)))
  await q.append(TwitchEvent.SendMessage(message="че надо", replies_to_id="t1", timestamp=now - timedelta(seconds=10)))
  await q.append(TwitchEvent.Message(id="t2", author="troll", message="@isskkra ну ответь", timestamp=now - timedelta(seconds=3)))
  # Innocent bystander writes right after troll during debounce window!
  await q.append(TwitchEvent.Message(id="b1", author="bystander", message="найс момент", timestamp=now - timedelta(seconds=1)))

  roasted: list[str] = []

  class _MockBot:
    async def run(self, bus, request):
      if request.params == "director_params":
        return AiBotResponse(output=DirectorDecision(addressed_to="bot", intent="spam_repeat", action="pass", target_ref=None, urgency="low"))
      roasted.append(request.user_id or "")
      bus.publish(TwitchEvent.SendMessage(message="отстань уже", replies_to_id="t2", timestamp=datetime.now()))
      return AiBotResponse(output="Event SendMessage published")

  cfg = _make_director_config(_MockBot())
  cache = RuntimeCache()
  ctx = StreamContext(_config_getter=lambda: cfg, cache=cache, event_queue=q)
  provider = AiBotProvider()
  bus = _FakeBus(
    ctx,
    on_publish=lambda ev: asyncio.create_task(
      provider._handle(bus, StreamContext(_config_getter=lambda: cfg, cache=cache, event_queue=q, event=ev))
    ),
  )
  # Seed 1 prior distinct strike on troll so 2nd strike fires brushoff ONLY on troll, never bystander!
  async with provider._cache(bus) as pd:
    pd.budgeter.should_brushoff_spam("troll", "t1-nag", now - timedelta(seconds=6))
  provider._focus_message_ids = {"t2": None, "b1": None}

  await provider._run_director_cycle(bus, trigger_kind="high")
  await asyncio.sleep(0.06)
  assert roasted == ["troll"]
  async with provider._cache(bus) as pd:
    assert "troll" in pd.budgeter.user_spam_cooldown_until


@pytest.mark.asyncio
async def test_min_gap_hold_calls_director_once_without_spin_loop():
  """A high ping hitting min_gap must sleep once and launch directly, NOT re-invoke Director in a loop."""
  now = datetime.now()
  q = EventQueue(max_size=50)
  await q.append(TwitchEvent.Online(is_online=True, timestamp=now - timedelta(seconds=60)))
  await q.append(TwitchEvent.Message(id="m1", author="u1", message="привет", timestamp=now - timedelta(seconds=2)))
  await q.append(TwitchEvent.Message(id="m2", author="u2", message="@isskkra как дела?", timestamp=now))

  dir_calls = 0
  resp_done = asyncio.Event()

  class _MockBot:
    async def run(self, bus, request):
      nonlocal dir_calls
      if request.params == "director_params":
        dir_calls += 1
        return AiBotResponse(output=DirectorDecision(addressed_to="bot", intent="direct_question_or_topic", action="reply_viewer", target_ref=2, urgency="high"))
      bus.publish(TwitchEvent.SendMessage(message="норм", replies_to_id="m2", timestamp=datetime.now()))
      resp_done.set()
      return AiBotResponse(output="Event SendMessage published")

  cfg = _make_director_config(_MockBot(), min_gap_seconds=1, high_debounce_seconds=0.02)
  cache = RuntimeCache()
  ctx = StreamContext(_config_getter=lambda: cfg, cache=cache, event_queue=q)
  provider = AiBotProvider()
  bus = _FakeBus(
    ctx,
    on_publish=lambda ev: asyncio.create_task(
      provider._handle(bus, StreamContext(_config_getter=lambda: cfg, cache=cache, event_queue=q, event=ev))
    ),
  )
  # Recent send 0.75s ago -> 0.25s remaining on 1s min_gap
  async with provider._cache(bus) as pd:
    pd.budgeter.record_reply(datetime.now() - timedelta(milliseconds=750), author="u1", target_message_id="m1")

  await provider._run_director_cycle(bus, trigger_kind="high")
  assert dir_calls == 1
  await asyncio.wait_for(resp_done.wait(), timeout=1.0)
  assert dir_calls == 1  # ZERO extra Director LLM calls during hold!
  assert len(bus.published) == 1


@pytest.mark.asyncio
async def test_bus_send_accounting_preempted_and_fast_wave():
  """SendMessage on bus is single source of truth: preempted send counts; safety-blocked fast-wave does not."""
  now = datetime.now()
  q = EventQueue(max_size=50)
  await q.append(TwitchEvent.Online(is_online=True, timestamp=now - timedelta(seconds=60)))
  await q.append(TwitchEvent.TwitchEmoteUpdate(emotes=["fra3aPrivet"]))
  for i in range(3):
    await q.append(TwitchEvent.Message(id=f"bg-{i}", author=f"v{i}", message="чат", timestamp=now - timedelta(seconds=30 - i)))
  await q.append(TwitchEvent.Message(id="w1", author="u1", message="всем приветик", timestamp=now - timedelta(seconds=5)))
  await q.append(TwitchEvent.Message(id="w2", author="u2", message="@u1 fra3aPrivet", timestamp=now - timedelta(seconds=2), replies_to_id="w1"))

  # Case A: Fast-wave blocked by EventBus safety filter -> 0 budget consumed
  llm_replies = 0

  class _WaveBot:
    async def run(self, bus, request):
      nonlocal llm_replies
      if request.params == "director_params":
        return AiBotResponse(output=DirectorDecision(addressed_to="general_chat", intent="greeting_or_farewell_wave", action="join_wave", target_ref=1, urgency="low"))
      llm_replies += 1
      return AiBotResponse(output="Event SendMessage published")

  cfg = _make_director_config(_WaveBot(), min_gap_seconds=0)
  cache_a = RuntimeCache()
  ctx_a = StreamContext(_config_getter=lambda: cfg, cache=cache_a, event_queue=q)
  prov_a = AiBotProvider()
  bus_blocked = _FakeBus(ctx_a, block_send=True)
  # Use 0 wave delay via patched mode_policy? Just await task directly
  await prov_a._run_director_cycle(bus_blocked, trigger_kind="normal")
  if prov_a._active_response_task:
    await prov_a._active_response_task
  assert llm_replies == 0
  async with prov_a._cache(bus_blocked) as pd:
    assert len(pd.budgeter.bot_reply_timestamps) == 0

  # Case B: Fast-wave accepted by EventBus -> 1 budget consumed, 0 response LLM calls
  cache_b = RuntimeCache()
  ctx_b = StreamContext(_config_getter=lambda: cfg, cache=cache_b, event_queue=q)
  prov_b = AiBotProvider()
  bus_ok = _FakeBus(
    ctx_b,
    on_publish=lambda ev: asyncio.create_task(
      prov_b._handle(bus_ok, StreamContext(_config_getter=lambda: cfg, cache=cache_b, event_queue=q, event=ev))
    ),
  )
  await prov_b._run_director_cycle(bus_ok, trigger_kind="normal")
  if prov_b._active_response_task:
    await prov_b._active_response_task
  await asyncio.sleep(0.03)
  assert llm_replies == 0 and len(bus_ok.published) == 1
  async with prov_b._cache(bus_ok) as pd:
    assert len(pd.budgeter.bot_reply_timestamps) == 1

  # Case C: LLM sends via bus and is immediately cancelled before run() returns -> STILL counted!
  published_evt = asyncio.Event()

  class _PreemptedSendBot:
    async def run(self, bus, request):
      if request.params == "director_params":
        return AiBotResponse(output=DirectorDecision(addressed_to="bot", intent="direct_question_or_topic", action="reply_viewer", target_ref=1, urgency="medium"))
      bus.publish(TwitchEvent.SendMessage(message="привет", replies_to_id="w1", timestamp=datetime.now()))
      published_evt.set()
      await asyncio.sleep(5.0)  # cancelled before returning!
      return AiBotResponse(output="Event SendMessage published")

  cfg_c = _make_director_config(_PreemptedSendBot(), min_gap_seconds=0)
  cache_c = RuntimeCache()
  ctx_c = StreamContext(_config_getter=lambda: cfg_c, cache=cache_c, event_queue=q)
  prov_c = AiBotProvider()
  bus_c = _FakeBus(
    ctx_c,
    on_publish=lambda ev: asyncio.create_task(
      prov_c._handle(bus_c, StreamContext(_config_getter=lambda: cfg_c, cache=cache_c, event_queue=q, event=ev))
    ),
  )
  await prov_c._launch_director_response(
    bus_c,
    ResolvedDirectorAction("reply_viewer", "medium", "funny_or_notable_moment", DirectorEvent("chat", "hi", now, ref_id=1, message_id="w1", author="u1")),
    mode_policy=compute_activity_mode(8),
  )
  await asyncio.wait_for(published_evt.wait(), timeout=1.0)
  prov_c._active_response_task.cancel()
  await asyncio.wait([prov_c._active_response_task])
  await asyncio.sleep(0.03)
  async with prov_c._cache(bus_c) as pd:
    assert len(pd.budgeter.bot_reply_timestamps) == 1
    assert "w1" in pd.budgeter.replied_message_ids


@pytest.mark.asyncio
async def test_rapid_high_pings_do_not_cancel_inflight_director_eval():
  now = datetime.now()
  q = EventQueue(max_size=50)
  await q.append(TwitchEvent.Online(is_online=True, timestamp=now - timedelta(seconds=60)))
  m1 = TwitchEvent.Message(id="m1", author="u1", message="искра привет", timestamp=now)
  await q.append(m1)

  eval_started = asyncio.Event()
  release_eval = asyncio.Event()
  cancelled_evals = 0
  completed_evals = 0

  class _MockBot:
    async def run(self, bus, request):
      nonlocal cancelled_evals, completed_evals
      if request.params == "director_params":
        eval_started.set()
        try:
          await release_eval.wait()
        except asyncio.CancelledError:
          cancelled_evals += 1
          raise
        completed_evals += 1
        return AiBotResponse(output=DirectorDecision(addressed_to="bot", intent="short_reaction_or_closing", action="pass", urgency="low"))
      return AiBotResponse(output="Event SendMessage published")

  cfg = _make_director_config(_MockBot(), high_debounce_seconds=0.02)
  cache = RuntimeCache()
  ctx = StreamContext(_config_getter=lambda: cfg, cache=cache, event_queue=q, event=m1)
  bus = _FakeBus(ctx)
  provider = AiBotProvider()

  await provider._handle(bus, ctx)
  await asyncio.wait_for(eval_started.wait(), timeout=1.0)

  # Second high ping arrives WHILE director LLM call is in progress -> must NOT cancel eval!
  m2 = TwitchEvent.Message(id="m2", author="u2", message="искра ау", timestamp=datetime.now())
  await q.append(m2)
  await provider._handle(bus, StreamContext(_config_getter=lambda: cfg, cache=cache, event_queue=q, event=m2))
  assert provider._pending_high_flush is True

  release_eval.set()
  await asyncio.sleep(0.15)
  assert cancelled_evals == 0
  assert completed_evals >= 2


@pytest.mark.asyncio
async def test_deferred_question_end_to_end():
  now = datetime.now()
  q = EventQueue(max_size=50)
  await q.append(TwitchEvent.Online(is_online=True, timestamp=now - timedelta(seconds=60)))
  for i in range(4):
    await q.append(TwitchEvent.Message(id=f"bg-{i}", author=f"v{i}", message="чат", timestamp=now - timedelta(seconds=30 - i)))
  await q.append(TwitchEvent.Message(id="q1", author="seriy0", message="А логи твича сколько хранятся?", timestamp=now))

  responses: list[str] = []

  class _MockBot:
    async def run(self, bus, request):
      if request.params == "director_params":
        return AiBotResponse(output=DirectorDecision(addressed_to="general_chat", intent="unanswered_chat_question", action="reply_viewer", target_ref=5, urgency="medium"))
      responses.append(request.instructions)
      bus.publish(TwitchEvent.SendMessage(message="около месяца", replies_to_id="q1", timestamp=datetime.now()))
      return AiBotResponse(output="Event SendMessage published")

  cfg = _make_director_config(_MockBot(), unanswered_question_defer_seconds=0.08)
  cache = RuntimeCache()
  ctx = StreamContext(_config_getter=lambda: cfg, cache=cache, event_queue=q)
  provider = AiBotProvider()
  bus = _FakeBus(
    ctx,
    on_publish=lambda ev: asyncio.create_task(
      provider._handle(bus, StreamContext(_config_getter=lambda: cfg, cache=cache, event_queue=q, event=ev))
    ),
  )
  await provider._run_director_cycle(bus, trigger_kind="normal")
  assert len(responses) == 0
  await asyncio.sleep(0.16)
  assert len(responses) == 1 and "q1" in responses[0]


@pytest.mark.asyncio
async def test_slow_filter_window_blocks_duplicate_and_unrelated_send_cannot_steal_brushoff():
  """R3 blockers: slow EventBus filter cannot allow duplicate sends; unrelated SendMessage cannot trigger brushoff cooldown."""
  now = datetime.now()
  q = EventQueue(max_size=50)
  await q.append(TwitchEvent.Online(is_online=True, timestamp=now - timedelta(seconds=60)))
  await q.append(TwitchEvent.Message(id="m1", author="u1", message="@isskkra привет", timestamp=now - timedelta(seconds=2)))
  await q.append(TwitchEvent.Message(id="m2", author="u2", message="@isskkra ау", timestamp=now - timedelta(seconds=1)))

  # 1) Slow EventBus safety filter (150ms): second Director cycle during filter MUST NOT send duplicate to m1 or violate min_gap
  class _SlowFilterBot:
    async def run(self, bus, request):
      if request.params == "director_params":
        return AiBotResponse(output=DirectorDecision(addressed_to="bot", intent="direct_question_or_topic", action="reply_viewer", target_ref=1, urgency="high"))
      bus.publish(TwitchEvent.SendMessage(message="привет", replies_to_id="m1", timestamp=datetime.now()))
      return AiBotResponse(output="Event SendMessage published")

  cfg = _make_director_config(_SlowFilterBot(), min_gap_seconds=5)
  cache = RuntimeCache()
  ctx = StreamContext(_config_getter=lambda: cfg, cache=cache, event_queue=q)
  provider = AiBotProvider()

  def _slow_deliver(ev):
    async def _delayed():
      await asyncio.sleep(0.15)
      await provider._handle(bus, StreamContext(_config_getter=lambda: cfg, cache=cache, event_queue=q, event=ev))
    asyncio.create_task(_delayed())

  bus = _FakeBus(ctx, on_publish=_slow_deliver)
  await provider._run_director_cycle(bus, trigger_kind="high")
  if provider._active_response_task:
    await provider._active_response_task
  # Filter is STILL pending (150ms)! Immediate second cycle targeting m1 must be blocked by pending_target:m1!
  res2 = await provider._run_director_cycle(bus, trigger_kind="high")
  assert res2 is not None and not res2.should_act and "pending_target:m1" in (res2.override_reason or "")
  await asyncio.sleep(0.2)
  assert len(bus.published) == 1

  # 2) Silent spam_brushoff followed by unrelated SendMessage (like PastaEndpoint) MUST NOT apply 60s cooldown to troll!
  q2 = EventQueue(max_size=50)
  await q2.append(TwitchEvent.Online(is_online=True, timestamp=now - timedelta(seconds=60)))
  await q2.append(TwitchEvent.Message(id="t1", author="troll", message="@isskkra ответь", timestamp=now - timedelta(seconds=12)))
  await q2.append(TwitchEvent.SendMessage(message="че", replies_to_id="t1", timestamp=now - timedelta(seconds=10)))
  await q2.append(TwitchEvent.Message(id="t2", author="troll", message="@isskkra ну ответь", timestamp=now - timedelta(seconds=2)))

  class _SilentBrushoffBot:
    async def run(self, bus, request):
      if request.params == "director_params":
        return AiBotResponse(output=DirectorDecision(addressed_to="bot", intent="spam_repeat", action="pass", target_ref=2, urgency="low"))
      return AiBotResponse(output="")  # Silent — never sends!

  cfg2 = _make_director_config(_SilentBrushoffBot())
  cache2 = RuntimeCache()
  ctx2 = StreamContext(_config_getter=lambda: cfg2, cache=cache2, event_queue=q2)
  prov2 = AiBotProvider()
  bus2 = _FakeBus(ctx2)
  async with prov2._cache(bus2) as pd:
    pd.budgeter.should_brushoff_spam("troll", "t1-nag", now - timedelta(seconds=6))
  await prov2._run_director_cycle(bus2, trigger_kind="high")
  if prov2._active_response_task:
    await prov2._active_response_task
  # Now an unrelated PastaEndpoint SendMessage (no director extras) arrives on the bus
  pasta_ev = TwitchEvent.SendMessage(message="копипаста дня", timestamp=datetime.now())
  await prov2._handle(bus2, StreamContext(_config_getter=lambda: cfg2, cache=cache2, event_queue=q2, event=pasta_ev))
  async with prov2._cache(bus2) as pd:
    assert "troll" not in pd.budgeter.user_spam_cooldown_until
    assert "t2" not in pd.budgeter.replied_message_ids
