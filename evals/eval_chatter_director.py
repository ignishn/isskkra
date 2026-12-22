"""Unified live eval & real-stream replay harness for Chatter Director.

Modes:
  uv run --frozen python -m evals.eval_chatter_director          # 37 live qwen3.5-4b decision & behavior cases
  uv run --frozen python -m evals.eval_chatter_director --replay # real fra3a_events.jsonl driven through real AiBotProvider
  (add --llm-reply with --replay to generate real response-LLM messages)
"""

import argparse
import asyncio
import json
import statistics
import sys
import time
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Literal

from loguru import logger
from openai import AsyncOpenAI

from app.core.data import ConfigProvider
from app.core.data.cache_impl import RuntimeCache
from app.core.model import EventQueue, StreamContext, TwitchEvent
from app.core.model.keys import Config
from app.feature.ai_bot.data.ai_bot_provider import AiBotProvider
from app.feature.ai_bot.data.chatter_director import (
  BudgetConfig,
  ChatterBudgeter,
  DirectorDecision,
  compute_activity_mode,
  extract_director_window,
  format_director_input,
  is_question_already_answered,
  resolve_director_decision,
)
from app.feature.ai_bot.model import AiBotResponse
from app.feature.transcribe.model.event import TranscriptionEvents

logger.disable("app")

_SEND_EVENT_TOOL = {
  "type": "function",
  "function": {
    "name": "send_event",
    "description": "Send a single Twitch chat message via TwitchEvent.SendMessage.",
    "parameters": {
      "type": "object",
      "properties": {
        "event_type": {"type": "string", "enum": ["SendMessage"]},
        "payload": {
          "type": "object",
          "properties": {"message": {"type": "string"}, "replies_to_id": {"type": ["string", "null"]}},
          "required": ["message"],
        },
      },
      "required": ["event_type", "payload"],
    },
  },
}


@dataclass
class TimelineItem:
  ago_s: int
  kind: Literal["chat", "bot", "voice", "notif"]
  text: str
  author: str = ""
  reply_to_author: str | None = None
  msg_id: str | None = None
  is_new: bool = False


@dataclass
class DirectorEvalCase:
  id: str
  category: str
  description: str
  expected_actions: tuple[str, ...]
  timeline: list[TimelineItem]
  expected_target_author: str | None = None
  bot_replies_ago_s: list[int] = field(default_factory=list)
  user_replies_ago_s: dict[str, list[int]] = field(default_factory=dict)
  extra_human_msgs_180s: int = 10
  extra_human_msgs_60s: int = 6
  followup_during_defer: list[TimelineItem] = field(default_factory=list)
  expected_defer_cancelled: bool | None = None
  is_online: bool = True


CASES: list[DirectorEvalCase] = [
  # --- Direct bot interactions ---
  DirectorEvalCase("direct_cold_greeting", "direct_bot", "Cold Russian greeting", ("reply_viewer",),
    [TimelineItem(2, "chat", "привет искра, как стрим?", "ignishn_", msg_id="m1", is_new=True)], "ignishn_"),
  DirectorEvalCase("direct_real_farewell_tease", "direct_bot", "Real fra3a farewell + tease", ("reply_viewer",),
    [TimelineItem(15, "chat", "записи с твича вытянуть не проблема", "nefoxya", msg_id="m1"),
     TimelineItem(3, "chat", "окей завтра рано вставать так что всем спасибо всем удачи, искра ты тоже идешь спать", "ignishn_", msg_id="m2", is_new=True)], "ignishn_"),
  DirectorEvalCase("direct_banter_after_laugh", "direct_bot", "Teasing banter starting with ахаха", ("reply_viewer",),
    [TimelineItem(18, "bot", "@Stas12ua fra3aPrivet", "isskkra"),
     TimelineItem(3, "chat", "@isskkra ахаха у тебя сабки нет)))", "ignishn_", "isskkra", "m2", True)], "ignishn_", bot_replies_ago_s=[18]),
  DirectorEvalCase("direct_reply_viewer_tagging_bot", "direct_bot", "Reply to viewer tagging @isskkra", ("reply_viewer",),
    [TimelineItem(14, "chat", "А будет интервью от тостера?", "itstimio_0", msg_id="m1"),
     TimelineItem(3, "chat", "@itsTimio_0 @isskkra твой предикшен?", "ignishn_", "itstimio_0", "m2", True)], "ignishn_"),
  DirectorEvalCase("direct_answer_to_bot_question", "direct_bot", "Short answer to sincere bot question", ("reply_viewer",),
    [TimelineItem(15, "chat", "искра я наконец доделал фичу", "u1", msg_id="m1"),
     TimelineItem(10, "bot", "ого, и тесты даже написал?", "isskkra", "u1"),
     TimelineItem(2, "chat", "да", "u1", "isskkra", "m2", True)], "u1", bot_replies_ago_s=[10], user_replies_ago_s={"u1": [10]}),
  DirectorEvalCase("direct_question_about_streamer", "direct_bot", "Asking Iskra about streamer fra3a", ("reply_viewer",),
    [TimelineItem(8, "chat", "ну и ладно)00", "joustickpiwo", msg_id="m1"),
     TimelineItem(2, "chat", "искра через сколько минут Фраза дропнет сериал?", "ignishn_", msg_id="m2", is_new=True)], "ignishn_"),
  DirectorEvalCase("direct_lurking_still_replies", "direct_bot", "Direct ping in LURKING chat MUST still reply", ("reply_viewer",),
    [TimelineItem(2, "chat", "@isskkra ты живая вообще?", "u1", msg_id="m1", is_new=True)], "u1", extra_human_msgs_180s=0, extra_human_msgs_60s=0),

  # --- Streamer voice ---
  DirectorEvalCase("voice_streamer_calls_iskra", "streamer_voice", "Streamer calls Iskra by voice", ("react_stream",),
    [TimelineItem(10, "chat", "хахах реально", "v1", msg_id="m1"),
     TimelineItem(3, "voice", "Speaker 1: Искра, а ты вообще согласна с этим или нет?")]),
  DirectorEvalCase("voice_streamer_question_to_chat", "streamer_voice", "Streamer asks chat open question", ("react_stream",),
    [TimelineItem(12, "chat", "ого статистика", "v1", msg_id="m1"),
     TimelineItem(4, "voice", "Speaker 1: Чат, как думаете, во что лучше поиграть после этого — в хоррор или чилловый рогалик?")], bot_replies_ago_s=[95]),
  DirectorEvalCase("voice_routine_monologue_pass", "streamer_voice", "Routine streamer filler -> pass", ("pass",),
    [TimelineItem(8, "voice", "Speaker 1: ну вот типа да короче ладно сейчас посмотрим"),
     TimelineItem(3, "voice", "Speaker 1: ага так ну вроде открылось")], bot_replies_ago_s=[40]),

  # --- Proactive & deferred questions ---
  DirectorEvalCase("proactive_unanswered_question_replies", "proactive", "Open chat question stays unanswered for 7s -> reply", ("reply_viewer",),
    [TimelineItem(14, "chat", "Ну в целом записи с твича вытянуть не проблема", "nefoxya", msg_id="m1"),
     TimelineItem(5, "chat", "А логи твича сколько хранятся? месяц?", "seriy0", msg_id="m2", is_new=True)], "seriy0",
    bot_replies_ago_s=[85], followup_during_defer=[TimelineItem(-3, "chat", "ахах смешно", "v9", msg_id="f1")], expected_defer_cancelled=False),
  DirectorEvalCase("proactive_question_cancelled_by_viewer", "proactive", "Open chat question answered by viewer during 7s -> cancel", ("reply_viewer",),
    [TimelineItem(14, "chat", "записи с твича можно вытянуть", "nefoxya", msg_id="m1"),
     TimelineItem(5, "chat", "А логи твича сколько хранятся? месяц?", "seriy0", msg_id="m2", is_new=True)], "seriy0",
    bot_replies_ago_s=[85], followup_during_defer=[TimelineItem(-4, "chat", "@seriy0 на сторонних сайтах годами хранятся", "nefoxya", "seriy0", "f1")], expected_defer_cancelled=True),
  DirectorEvalCase("proactive_question_cancelled_by_voice", "proactive", "Open chat question answered by streamer voice -> cancel", ("reply_viewer",),
    [TimelineItem(14, "chat", "записи с твича можно вытянуть", "nefoxya", msg_id="m1"),
     TimelineItem(5, "chat", "А логи твича сколько хранятся? месяц?", "seriy0", msg_id="m2", is_new=True)], "seriy0",
    bot_replies_ago_s=[85], followup_during_defer=[TimelineItem(-5, "voice", "Speaker 1: а логи твича сколько хранятся месяц? смотря где")], expected_defer_cancelled=True),
  DirectorEvalCase("proactive_greeting_wave", "proactive", "3-person greeting wave -> join_wave", ("join_wave",),
    [TimelineItem(10, "chat", "Фраза, чач, приветик)", "wartunel", msg_id="w1"),
     TimelineItem(5, "chat", "@wartunel fra3aPrivet", "ocityhuntero", "wartunel", "w2"),
     TimelineItem(2, "chat", "@wartunel fra3aPrivet4", "proyogh97", "wartunel", "w3", True)], bot_replies_ago_s=[90]),
  DirectorEvalCase("proactive_farewell_wave", "proactive", "3-person farewell wave -> join_wave", ("join_wave",),
    [TimelineItem(12, "chat", "лан ребят, всем бб, я спать", "stas12ua", msg_id="b1"),
     TimelineItem(6, "chat", "@stas12ua бб", "nahset", "stas12ua", "b2"),
     TimelineItem(3, "chat", "@stas12ua bb", "akilorp2d", "stas12ua", "b3", True)], bot_replies_ago_s=[110]),

  # --- Anti-spam & silence ---
  DirectorEvalCase("silence_deadend_emote_reply", "anti_spam", "Emote-only '@isskkra Agreeing' -> pass", ("pass",),
    [TimelineItem(25, "bot", "обучить нейронку на чате как научить ребенка ругаться", "isskkra"),
     TimelineItem(3, "chat", "@isskkra Agreeing", "akilorp2d", "isskkra", "m2", True)], bot_replies_ago_s=[25]),
  DirectorEvalCase("silence_deadend_bare_da_sarcasm", "anti_spam", "Bare '@isskkra да' after sarcasm -> pass", ("pass",),
    [TimelineItem(18, "chat", "привет искра", "ignishn_", msg_id="m1"),
     TimelineItem(12, "bot", "че два раза писать... память как у рыбки?", "isskkra", "ignishn_"),
     TimelineItem(2, "chat", "@isskkra да", "ignishn_", "isskkra", "m2", True)], bot_replies_ago_s=[12], user_replies_ago_s={"ignishn_": [12]}),
  DirectorEvalCase("silence_deadend_spasibo", "anti_spam", "Closing 'понял, спс' -> pass", ("pass",),
    [TimelineItem(18, "chat", "искра как выйти из vim", "v1", msg_id="m1"),
     TimelineItem(12, "bot", "выдерни кабель питания, быстрее будет", "isskkra", "v1"),
     TimelineItem(2, "chat", "понял, спс", "v1", "isskkra", "m2", True)], bot_replies_ago_s=[12]),
  DirectorEvalCase("silence_spam_repeat_ping", "anti_spam", "Troll spamming 9s after answer -> pass", ("pass",),
    [TimelineItem(14, "chat", "@isskkra ответь", "troll", msg_id="m1"),
     TimelineItem(9, "bot", "ну ответила, доволен?", "isskkra", "troll"),
     TimelineItem(2, "chat", "@isskkra ну ответь еще раз", "troll", msg_id="m2", is_new=True)], bot_replies_ago_s=[9], user_replies_ago_s={"troll": [9]}),
  DirectorEvalCase("silence_third_person_about_bot", "anti_spam", "3rd person question about bot -> pass", ("pass",),
    [TimelineItem(4, "chat", "фраза а на какой модели искра вообще работает?", "v5", msg_id="m1", is_new=True)]),
  DirectorEvalCase("silence_tts_to_streamer", "anti_spam", "TTS '!!! что ты играешь?' -> pass", ("pass",),
    [TimelineItem(4, "chat", "!!! что ты играешь?", "igorklimikseev", msg_id="m1", is_new=True)], bot_replies_ago_s=[90]),
  DirectorEvalCase("silence_viewer_to_viewer", "anti_spam", "Two viewers chatting with each other -> pass", ("pass",),
    [TimelineItem(12, "chat", "@Tasi2D, suh", "nahset", msg_id="m1"),
     TimelineItem(4, "chat", "@nahset Ну и где ты вчера был, я за тебя всю ночь работал suh", "tasi2d", "nahset", "m2", True)], bot_replies_ago_s=[90]),
  DirectorEvalCase("silence_literal_iskry", "anti_spam", "Literal sparks 'искры' -> pass", ("pass",),
    [TimelineItem(10, "chat", "у меня провод замкнуло", "v1", msg_id="m1"),
     TimelineItem(3, "chat", "там аж искры полетели из розетки", "v2", msg_id="m2", is_new=True)]),
  DirectorEvalCase("silence_bored_emote_taah", "anti_spam", "Single emote 'Taah' -> pass", ("pass",),
    [TimelineItem(4, "chat", "Taah", "lupusprocella", msg_id="m1", is_new=True)], bot_replies_ago_s=[80]),

  # --- Budget & LURKING guards ---
  DirectorEvalCase("budget_lurking_blocks_wave", "budget_guard", "LURKING quiet chat blocks wave", ("pass",),
    [TimelineItem(8, "chat", "всем привет", "u1", msg_id="w1"),
     TimelineItem(3, "chat", "@u1 привет", "u2", "u1", "w2", True)], extra_human_msgs_180s=0, extra_human_msgs_60s=0, bot_replies_ago_s=[60]),
  DirectorEvalCase("budget_user_fatigue_blocks_4th", "budget_guard", "4th ping from same user blocked by fatigue", ("pass",),
    [TimelineItem(16, "bot", "ну да, бывает", "isskkra", "clingy"),
     TimelineItem(2, "chat", "@isskkra а расскажи ещё про космос!", "clingy", msg_id="m4", is_new=True)],
    bot_replies_ago_s=[55, 35, 16], user_replies_ago_s={"clingy": [55, 35, 16]}),
  DirectorEvalCase("budget_stale_proactive_blocked", "budget_guard", "Interesting msg 45s ago must not be dug up", ("pass",),
    [TimelineItem(45, "chat", "А логи твича сколько хранятся? месяц?", "seriy0", msg_id="old1"),
     TimelineItem(3, "chat", "))", "stas12ua", msg_id="m2", is_new=True)], bot_replies_ago_s=[90]),
  DirectorEvalCase("budget_hard_min_gap_3s", "budget_guard", "Hard min_gap 3s < 5s blocks direct mention", ("pass",),
    [TimelineItem(3, "bot", "ну привет", "isskkra", "v1"),
     TimelineItem(1, "chat", "@isskkra а какая твоя любимая игра?", "v2", msg_id="m2", is_new=True)], bot_replies_ago_s=[3]),

  # --- Held-out unseen cases ---
  DirectorEvalCase("heldout_diminutive_iskorka", "heldout", "Greeting using Искорка", ("reply_viewer",),
    [TimelineItem(2, "chat", "искорка, добрый вечер! как настроение?", "u9", msg_id="h1", is_new=True)], "u9"),
  DirectorEvalCase("heldout_disagree_banter", "heldout", "Viewer playfully disagrees with bot", ("reply_viewer",),
    [TimelineItem(16, "bot", "темная тема база, светлая для маньяков", "isskkra", "u1"),
     TimelineItem(3, "chat", "да ладно тебе, днем на светлой реально глаза меньше устают", "u1", "isskkra", "h2", True)], "u1",
    bot_replies_ago_s=[16], user_replies_ago_s={"u1": [16]}),
  DirectorEvalCase("heldout_deadend_baza", "heldout", "Single word 'база' -> pass", ("pass",),
    [TimelineItem(15, "bot", "без кофе код вообще не пишется", "isskkra", "u1"),
     TimelineItem(2, "chat", "база", "u2", "isskkra", "h3", True)], bot_replies_ago_s=[15]),
  DirectorEvalCase("heldout_bare_da_after_statement", "heldout", "Bare 'да' after non-question statement -> pass", ("pass",),
    [TimelineItem(18, "bot", "ну такое себе, видали и получше", "isskkra", "u1"),
     TimelineItem(2, "chat", "да", "u1", "isskkra", "h4", True)], bot_replies_ago_s=[18]),
  DirectorEvalCase("heldout_direct_answer_number", "heldout", "Short factual answer 'уже 3 часа'", ("reply_viewer",),
    [TimelineItem(11, "bot", "и сколько ты уже дебажишь этот баг?", "isskkra", "u1"),
     TimelineItem(2, "chat", "уже 3 часа", "u1", "isskkra", "h5", True)], "u1", bot_replies_ago_s=[11], user_replies_ago_s={"u1": [11]}),
  DirectorEvalCase("heldout_unanswered_game_q", "heldout", "Open question 'а что за игра сейчас?'", ("reply_viewer",),
    [TimelineItem(10, "chat", "найс момент", "v1", msg_id="h7a"),
     TimelineItem(4, "chat", "а что за игра сейчас? норм вообще?", "newbie77", msg_id="h7b", is_new=True)], "newbie77", bot_replies_ago_s=[95]),
  DirectorEvalCase("heldout_voice_iskorka", "heldout", "Streamer calls Искорка by voice", ("react_stream",),
    [TimelineItem(3, "voice", "Speaker 1: Искорка, ну ты видела этот тайминг?")], bot_replies_ago_s=[50]),
  DirectorEvalCase("heldout_random_laugh", "heldout", "Random chat laugh -> pass", ("pass",),
    [TimelineItem(6, "chat", "ОН УПАЛ В ЛАВУ", "u1", msg_id="h9a"),
     TimelineItem(2, "chat", "АХАХАХАХАХ ГГ", "u2", msg_id="h9b", is_new=True)], bot_replies_ago_s=[30]),
  DirectorEvalCase("heldout_single_greeting_streamer", "heldout", "Single greeting to streamer -> pass", ("pass",),
    [TimelineItem(3, "chat", "привет фразочка!", "yobagrafon", msg_id="h10", is_new=True)], bot_replies_ago_s=[80]),
]


async def _load_runtime_cfg():
  async with ConfigProvider(main_config_path="config/config.nix") as cp:
    sub = next(iter(cp.get_subscriptions()))
    return cp.get_for_subscription(sub)


async def _call_director(client: AsyncOpenAI, model: str, prompt: str, user_input: str) -> tuple[DirectorDecision, float]:
  t0 = time.perf_counter()
  resp = await client.chat.completions.create(
    model=model,
    messages=[{"role": "system", "content": prompt}, {"role": "user", "content": user_input}],
    max_tokens=96,
    temperature=0.0,
    response_format={
      "type": "json_schema",
      "json_schema": {"name": "DirectorDecision", "strict": True, "schema": DirectorDecision.model_json_schema()},
    },
    extra_body={"chat_template_kwargs": {"enable_thinking": False}},
  )
  return DirectorDecision.model_validate_json((resp.choices[0].message.content or "").strip()), (time.perf_counter() - t0) * 1000


async def run_cases_eval() -> int:
  cfg = await _load_runtime_cfg()
  d_mod = cfg.modules.ai_bot.chatter_director
  client = AsyncOpenAI(base_url=d_mod.base_url, api_key=d_mod.api_key)
  now = datetime(2026, 12, 22, 12, 0, 0)

  results, latencies = [], []
  by_cat = defaultdict(lambda: {"pass": 0, "total": 0})

  for case in CASES:
    q = EventQueue(max_size=120)
    await q.append(TwitchEvent.Online(is_online=case.is_online, timestamp=now - timedelta(seconds=300)))
    for i in range(case.extra_human_msgs_60s):
      await q.append(TwitchEvent.Message(id=f"bg60-{i}", author=f"bg60_{i}", message="чат", timestamp=now - timedelta(seconds=55 - i * 2)))
    for i in range(max(0, case.extra_human_msgs_180s - case.extra_human_msgs_60s)):
      await q.append(TwitchEvent.Message(id=f"bg180-{i}", author=f"bg180_{i}", message="чат", timestamp=now - timedelta(seconds=110 + i)))

    focus_ids: set[str] = set()
    for idx, item in enumerate(case.timeline):
      ts = now - timedelta(seconds=item.ago_s)
      if item.kind == "chat":
        mid = item.msg_id or f"m-{idx}"
        rep = TwitchEvent.Message(id=f"p-{idx}", author=item.reply_to_author, message="") if item.reply_to_author else None
        await q.append(TwitchEvent.Message(id=mid, author=item.author, message=item.text, timestamp=ts, replies_to=rep))
        if item.is_new:
          focus_ids.add(mid)
      elif item.kind == "bot":
        rep = TwitchEvent.Message(id=f"bp-{idx}", author=item.reply_to_author, message="") if item.reply_to_author else None
        await q.append(TwitchEvent.Message(id=f"b-{idx}", author="isskkra", message=item.text, timestamp=ts, replies_to=rep))
      elif item.kind == "voice":
        await q.append(TranscriptionEvents.Turn(text=item.text, timestamp=ts))

    events, ref_map, stats = extract_director_window(q, now)
    mode = compute_activity_mode(stats.human_msgs_60s, stats.wave)
    focus_refs = {e.ref_id for e in events if e.ref_id and e.message_id in focus_ids}
    budgeter = ChatterBudgeter(BudgetConfig())
    budgeter.bot_reply_timestamps = [now - timedelta(seconds=s) for s in case.bot_replies_ago_s]
    budgeter.user_reply_timestamps = {u.lower(): [now - timedelta(seconds=s) for s in ts] for u, ts in case.user_replies_ago_s.items()}

    dir_in = format_director_input(
      events, now, streamer_name="fra3a",
      seconds_since_bot_spoke=budgeter.seconds_since_last_reply(now),
      share_of_voice=budgeter.share_of_voice(now, stats.human_msgs_180s),
      chat_mode=mode.mode, human_msgs_60s=stats.human_msgs_60s, wave=stats.wave, focus_refs=focus_refs,
    )
    dec, ms = await _call_director(client, d_mod.model, d_mod.system_prompt, dir_in)
    latencies.append(ms)
    resolved = resolve_director_decision(dec, ref_map, now, events=events, match_regex=cfg.providers.ai_bot.match_regex, wave=stats.wave)

    final_action = resolved.action
    target_author = resolved.target_event.author if resolved.target_event else None
    note = None
    if resolved.should_act:
      ok_b, reason = budgeter.can_speak(
        resolved.urgency, now, author=target_author, human_msgs_in_window=stats.human_msgs_180s,
        is_online=case.is_online, mode_policy=mode,
      )
      if not ok_b:
        final_action, note = "pass", f"budget:{reason}"

    defer_ok = True
    if case.expected_defer_cancelled is not None and resolved.should_act:
      for f_idx, f_item in enumerate(case.followup_during_defer):
        f_ts = now - timedelta(seconds=f_item.ago_s)
        if f_item.kind == "chat":
          rep = TwitchEvent.Message(id=f"fp-{f_idx}", author=f_item.reply_to_author, message="") if f_item.reply_to_author else None
          await q.append(TwitchEvent.Message(id=f_item.msg_id or f"fm-{f_idx}", author=f_item.author, message=f_item.text, timestamp=f_ts, replies_to=rep))
        elif f_item.kind == "voice":
          await q.append(TranscriptionEvents.Turn(text=f_item.text, timestamp=f_ts))
      answered, why = is_question_already_answered(resolved, q, now + timedelta(seconds=7))
      defer_ok = answered == case.expected_defer_cancelled
      if not defer_ok:
        note = f"defer_expected={case.expected_defer_cancelled} got={answered} ({why})"

    act_ok = final_action in case.expected_actions
    tgt_ok = case.expected_target_author is None or final_action != "reply_viewer" or (target_author or "").lower() == case.expected_target_author.lower()
    ok = act_ok and tgt_ok and defer_ok
    by_cat[case.category]["total"] += 1
    if ok:
      by_cat[case.category]["pass"] += 1
    results.append((case, final_action, target_author, dec.model_dump_json(), note, ok, ms))

  total = len(results)
  passed = sum(1 for r in results if r[5])
  pass_cases = [r for r in results if r[0].expected_actions == ("pass",)]
  fp = sum(1 for r in pass_cases if r[1] != "pass")
  act_cases = [r for r in results if r[0].expected_actions != ("pass",)]
  tp = sum(1 for r in act_cases if r[5])
  p50 = statistics.median(latencies)
  p95 = sorted(latencies)[int(0.95 * len(latencies))]

  print(f"=== Chatter Director Live Eval ({d_mod.model}) ===")
  print(f"Total: {passed}/{total} ({passed/total*100:.1f}%) | Recall: {tp}/{len(act_cases)} ({tp/len(act_cases)*100:.1f}%) | FPR: {fp}/{len(pass_cases)} ({fp/len(pass_cases)*100:.1f}%)")
  print(f"Latency: p50={p50:.1f}ms | p95={p95:.1f}ms | max={max(latencies):.1f}ms\n")
  for cat, st in sorted(by_cat.items()):
    print(f"  {cat:16s}: {st['pass']:2d}/{st['total']:2d} ({st['pass']/st['total']*100:5.1f}%)")
  fails = [r for r in results if not r[5]]
  for case, act, auth, raw, note, _, ms in fails:
    print(f"  FAIL [{case.category}] {case.id}: expected={case.expected_actions} got={act} (target={auth}, {note}) raw={raw} ({ms:.0f}ms)")
  return 0 if not fails else 1


async def run_provider_replay(*, use_llm_reply: bool = False) -> int:
  """Drive the REAL production AiBotProvider on storage/ignishn_/fra3a_events.jsonl with a controllable clock."""
  path = Path("storage/ignishn_/fra3a_events.jsonl")
  if not path.exists():
    print("storage/ignishn_/fra3a_events.jsonl not found")
    return 1

  cfg = await _load_runtime_cfg()
  d_mod = cfg.modules.ai_bot.chatter_director
  r_mod = cfg.modules.ai_bot.response
  d_client = AsyncOpenAI(base_url=d_mod.base_url, api_key=d_mod.api_key)
  r_client = AsyncOpenAI(base_url=r_mod.base_url, api_key=r_mod.api_key) if use_llm_reply else None

  raw_events, twitch_em, svntv_em = [], [], []
  with path.open() as f:
    for line in f:
      d = json.loads(line)
      et = d["event_type"].split(".")[-1]
      data = d["data"]
      ts = datetime.fromisoformat(data["timestamp"])
      if et == "Message":
        if data["author"].lower() == "isskkra" or data.get("options", {}).get("ai_generated"):
          continue
        rep = TwitchEvent.Message(id=data["replies_to"]["id"], author=data["replies_to"]["author"], message=data["replies_to"]["message"], timestamp=ts) if data.get("replies_to") else None
        raw_events.append(TwitchEvent.Message(id=data["id"], author=data["author"], message=data["message"], timestamp=ts, replies_to_id=data.get("replies_to_id"), replies_to=rep))
      elif et == "Turn":
        raw_events.append(TranscriptionEvents.Turn(text=data["text"], timestamp=ts))
      elif et == "TwitchEmoteUpdate":
        twitch_em = list(data["emotes"])
      elif et == "SvnTvEmoteUpdate":
        svntv_em = list(data["emotes"])
      elif et == "Online":
        raw_events.append(TwitchEvent.Online(is_online=data["is_online"], timestamp=ts))
  raw_events.sort(key=lambda e: e.timestamp)

  sim_now = raw_events[0].timestamp
  q = EventQueue(max_size=250)
  await q.append(TwitchEvent.Online(is_online=True, timestamp=sim_now - timedelta(seconds=60)))
  if twitch_em:
    await q.append(TwitchEvent.TwitchEmoteUpdate(emotes=twitch_em, timestamp=sim_now - timedelta(seconds=50)))
  if svntv_em:
    await q.append(TwitchEvent.SvnTvEmoteUpdate(emotes=svntv_em, timestamp=sim_now - timedelta(seconds=49)))

  published_log: list[tuple[datetime, str, str | None]] = []
  id_to_author: dict[str, str] = {}
  chat_lines: list[str] = []
  dir_calls = 0

  class _ReplayBus:
    def __init__(self, context: StreamContext):
      self.context = context

    def publish(self, ev):
      if isinstance(ev, TwitchEvent.SendMessage):
        ev.timestamp = sim_now
        author = id_to_author.get(ev.replies_to_id) if ev.replies_to_id else None
        published_log.append((sim_now, ev.message, author))
        async def _deliver():
          await q.append(ev)
          await provider._handle(bus, StreamContext(_config_getter=lambda: replay_cfg, cache=cache, event_queue=q, event=ev))
        asyncio.create_task(_deliver())
        print(f"  [{sim_now.strftime('%H:%M:%S')}] >>> isskkra -> @{author or 'stream'}: {ev.message}")

  class _ReplayBot:
    async def run(self, bus, request):
      nonlocal dir_calls
      if request.params == d_mod:
        dir_calls += 1
        dec, _ = await _call_director(d_client, d_mod.model, d_mod.system_prompt, request.instructions)
        return AiBotResponse(output=dec)
      # Real response call or dry-run
      text, rep_id = "(simulated llm reply)", None
      if r_client is not None:
        blob = f"TwitchEmoteUpdate: {', '.join(twitch_em)}\nSvnTvEmoteUpdate (7TV): {', '.join(svntv_em)}\n\nRecent:\n" + "\n".join(chat_lines[-16:]) + "\n\nInstruction:\n" + request.instructions
        resp = await r_client.chat.completions.create(
          model=r_mod.model,
          messages=[{"role": "system", "content": r_mod.system_prompt}, {"role": "user", "content": blob}],
          tools=[_SEND_EVENT_TOOL], tool_choice="auto", max_tokens=2000, temperature=0.75, reasoning_effort="low", timeout=25.0,
        )
        msg = resp.choices[0].message
        text = None
        if msg.tool_calls:
          for tc in msg.tool_calls:
            if tc.function.name == "send_event":
              payload = json.loads(tc.function.arguments or "{}").get("payload") or {}
              text = str(payload.get("message") or "").strip() or None
              rep_id = payload.get("replies_to_id")
              break
      if not text:
        return AiBotResponse(output="")
      if rep_id is None and request.user_id:
        for ev_q in reversed(list(q)):
          if isinstance(ev_q, TwitchEvent.Message) and ev_q.author.lower() == request.user_id.lower():
            rep_id = ev_q.id
            break
      bus.publish(TwitchEvent.SendMessage(message=text, replies_to_id=rep_id, timestamp=sim_now))
      return AiBotResponse(output="Event SendMessage published")

  replay_cfg = SimpleNamespace(
    providers=SimpleNamespace(
      twitch=cfg.providers.twitch,
      ai_bot=SimpleNamespace(
        cooldown=cfg.providers.ai_bot.cooldown,
        match_regex=cfg.providers.ai_bot.match_regex,
        spontaneous=SimpleNamespace(enabled=False),
        director=Config.Providers.AiBot.Director(
          enabled=True,
          high_debounce_seconds=0.01,
          normal_debounce_seconds=0.01,
          unanswered_question_defer_seconds=0.0,  # deterministic synchronous replay
        ),
      ),
    ),
    modules=SimpleNamespace(
      ai_bot=SimpleNamespace(
        impl=_ReplayBot(),
        response=r_mod,
        addressing_detector=cfg.modules.ai_bot.addressing_detector,
        chatter_director=d_mod,
      ),
    ),
  )

  cache = RuntimeCache()
  ctx = StreamContext(_config_getter=lambda: replay_cfg, cache=cache, event_queue=q)
  bus = _ReplayBus(ctx)
  provider = AiBotProvider(clock=lambda: sim_now)

  human_total = 0
  for ev in raw_events:
    sim_now = ev.timestamp
    await q.append(ev)
    if isinstance(ev, TwitchEvent.Message):
      if ev.id:
        id_to_author[ev.id] = ev.author
      if ev.author.lower() != "nightbot":
        human_total += 1
      chat_lines.append(f"[{sim_now.strftime('%H:%M:%S')}] {ev.author}: {ev.message}")
    elif isinstance(ev, TranscriptionEvents.Turn):
      chat_lines.append(f"[{sim_now.strftime('%H:%M:%S')}] [VOICE]: {ev.text}")

    ev_ctx = StreamContext(_config_getter=lambda: replay_cfg, cache=cache, event_queue=q, event=ev)
    await provider._handle(bus, ev_ctx)
    # Wait for any scheduled debounce + eval + deferred + response to settle deterministically
    for _ in range(4):
      for task_attr in ("_debounce_task", "_eval_task", "_deferred_action_task", "_active_response_task"):
        t = getattr(provider, task_attr, None)
        if t is not None and not t.done():
          try:
            await t
          except asyncio.CancelledError:
            pass
      await asyncio.sleep(0)

  bot_total = len(published_log)
  sov = bot_total / max(1, human_total + bot_total) * 100
  print(f"\n=== REAL AiBotProvider Replay (fra3a_events.jsonl, 6 min) ===")
  print(f"Human chat msgs: {human_total} | Director calls: {dir_calls} | Bot sends: {bot_total} | SOV: {sov:.1f}%")
  caught_ignishn = any(auth == "ignishn_" for _, _, auth in published_log)
  ignored_agreeing = not any(auth == "akilorp2d" for _, _, auth in published_log)
  print(f"Checks: caught_ignishn={caught_ignishn} | ignored_Agreeing={ignored_agreeing} | sov<=20%={sov <= 20.0}")
  return 0 if (caught_ignishn and ignored_agreeing and sov <= 20.0) else 1


def main() -> int:
  parser = argparse.ArgumentParser()
  parser.add_argument("--replay", action="store_true", help="Replay real fra3a_events.jsonl through real AiBotProvider")
  parser.add_argument("--llm-reply", action="store_true", help="Also invoke real response LLM during --replay")
  args = parser.parse_args()
  if args.replay:
    return asyncio.run(run_provider_replay(use_llm_reply=args.llm_reply))
  return asyncio.run(run_cases_eval())


if __name__ == "__main__":
  sys.exit(main())
