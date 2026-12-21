import asyncio
import json
import statistics
import subprocess
import sys
import time
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta

from openai import AsyncOpenAI

from app.feature.ai_bot.data.reply_gate import (
  GateChatMessage,
  ReplyGateDecision,
  check_rate_limit,
  format_reply_gate_input,
  is_gate_candidate,
)


@dataclass
class EvalCase:
  id: str
  category: str
  expected: int  # 0 = silent, 1 = reply
  description: str
  history: list[tuple[int, str, str, bool, str | None]]  # (ago_s, author, text, is_bot, reply_to)
  bot_replies_ago_s: list[int]
  new_author: str
  new_text: str
  new_reply_to: str | None = None


CASES: list[EvalCase] = [
  # --- 1. Direct greeting / question (cold start) -> 1 ---
  EvalCase(
    id="direct_greeting_cold",
    category="direct_cold",
    expected=1,
    description="Cold greeting by Russian alias",
    history=[],
    bot_replies_ago_s=[],
    new_author="ignishn_",
    new_text="привет искра",
  ),
  EvalCase(
    id="direct_mention_question",
    category="direct_cold",
    expected=1,
    description="Direct @isskkra question after long silence",
    history=[
      (120, "viewer1", "всем ку", False, None),
      (90, "viewer2", "че за игра?", False, None),
    ],
    bot_replies_ago_s=[300],
    new_author="alex",
    new_text="@isskkra как тебе новая обнова?",
  ),
  EvalCase(
    id="direct_russian_question_no_at",
    category="direct_cold",
    expected=1,
    description="Question using Искра without @",
    history=[
      (40, "viewer1", "ну и катка конечно", False, None),
    ],
    bot_replies_ago_s=[],
    new_author="ignishn_",
    new_text="искра, ты вообще спишь когда-нибудь?",
  ),
  EvalCase(
    id="direct_reply_after_pause",
    category="direct_cold",
    expected=1,
    description="Substantive reply to Iskra 20s later",
    history=[
      (25, "ignishn_", "привет искра", False, None),
      (20, "isskkra", "ну привет... опять скучаешь?", True, "ignishn_"),
    ],
    bot_replies_ago_s=[20],
    new_author="ignishn_",
    new_text="да не, стрим тестирую, посмотри как работает",
    new_reply_to="isskkra",
  ),
  EvalCase(
    id="direct_followup_10s",
    category="dialogue_followup",
    expected=1,
    description="Natural follow-up question 10s after bot replied",
    history=[
      (15, "ignishn_", "@isskkra какую игру посоветуешь?", False, None),
      (10, "isskkra", "попробуй Hollow Knight если нервы не жалко", True, "ignishn_"),
    ],
    bot_replies_ago_s=[10],
    new_author="ignishn_",
    new_text="а что-нибудь более чилловое есть?",
    new_reply_to="isskkra",
  ),
  EvalCase(
    id="direct_answer_to_bot_question",
    category="dialogue_followup",
    expected=1,
    description="Short answer directly answering Iskra's question 8s later",
    history=[
      (14, "ignishn_", "искра че делаешь", False, None),
      (8, "isskkra", "сижу в чате, а ты во что играешь сегодня?", True, "ignishn_"),
    ],
    bot_replies_ago_s=[8],
    new_author="ignishn_",
    new_text="в доту",
    new_reply_to="isskkra",
  ),
  EvalCase(
    id="direct_yes_to_bot_question",
    category="dialogue_followup",
    expected=1,
    description="Short 'да' directly answering Iskra's explicit yes/no question 9s later",
    history=[
      (15, "ignishn_", "искра я наконец доделал фичу", False, None),
      (9, "isskkra", "ого, и тесты даже написал?", True, "ignishn_"),
    ],
    bot_replies_ago_s=[9],
    new_author="ignishn_",
    new_text="да",
    new_reply_to="isskkra",
  ),
  EvalCase(
    id="direct_continuation_no_mention_reply",
    category="dialogue_followup",
    expected=1,
    description="User continues 1-on-1 dialogue without @mention (reply_to_bot=true)",
    history=[
      (30, "ignishn_", "искра ты шаришь за линукс?", False, None),
      (24, "isskkra", "ну чуть-чуть, арч не предлагай только", True, "ignishn_"),
    ],
    bot_replies_ago_s=[24],
    new_author="ignishn_",
    new_text="а у меня как раз nixos стоит, норм тема",
    new_reply_to="isskkra",
  ),
  EvalCase(
    id="busy_chat_real_question",
    category="busy_chat",
    expected=1,
    description="Busy chat, someone asks Iskra a real question after 45s quiet",
    history=[
      (45, "isskkra", "ну бывает, не расстраивайся", True, "v1"),
      (30, "v2", "хахахахах", False, None),
      (22, "v3", "найс тайминг", False, None),
      (15, "v4", "LUL", False, None),
      (8, "v2", "стример посмотри налево", False, None),
    ],
    bot_replies_ago_s=[45],
    new_author="v5",
    new_text="@isskkra а ты видела этот момент вообще?",
  ),
  EvalCase(
    id="direct_joke_at_bot",
    category="direct_cold",
    expected=1,
    description="Playful banter directed at Iskra",
    history=[
      (60, "v1", "стример опять слил", False, None),
    ],
    bot_replies_ago_s=[120],
    new_author="v2",
    new_text="искра, признайся, ты бы лучше сыграла?",
  ),

  # --- 2. Low-effort / dead-end reactions -> 0 ---
  EvalCase(
    id="deadend_da_with_mention",
    category="dead_end",
    expected=0,
    description="Bare '@isskkra да' after rhetorical sarcasm (exact real incident!)",
    history=[
      (22, "ignishn_", "привет искра", False, None),
      (16, "isskkra", "@ignishn_ ну привет... че два раза писать... память как у рыбки? hiii", True, "ignishn_"),
      (6, "ignishn_", "да", False, None),
    ],
    bot_replies_ago_s=[16],
    new_author="ignishn_",
    new_text="@isskkra да",
    new_reply_to="isskkra",
  ),
  EvalCase(
    id="deadend_bare_da_no_question",
    category="dead_end",
    expected=0,
    description="Bare 'да' without mention after bot statement",
    history=[
      (20, "isskkra", "ну такое себе, видали и получше", True, "ignishn_"),
    ],
    bot_replies_ago_s=[20],
    new_author="ignishn_",
    new_text="да",
  ),
  EvalCase(
    id="deadend_ok",
    category="dead_end",
    expected=0,
    description="Dead-end 'ок' reply to bot",
    history=[
      (15, "ignishn_", "@isskkra напомни потом про коммит", False, None),
      (10, "isskkra", "ладно, если сама не забуду", True, "ignishn_"),
    ],
    bot_replies_ago_s=[10],
    new_author="ignishn_",
    new_text="ок",
    new_reply_to="isskkra",
  ),
  EvalCase(
    id="deadend_lol_mention",
    category="dead_end",
    expected=0,
    description="Just laughing '@isskkra ахахах' with nothing to reply to",
    history=[
      (12, "isskkra", "звучит как план который сгорит через 5 минут", True, "v1"),
    ],
    bot_replies_ago_s=[12],
    new_author="v1",
    new_text="@isskkra ахахах xd",
    new_reply_to="isskkra",
  ),
  EvalCase(
    id="deadend_emotes_only",
    category="dead_end",
    expected=0,
    description="Emote-only reply to bot",
    history=[
      (15, "isskkra", "ну привет", True, "v1"),
    ],
    bot_replies_ago_s=[15],
    new_author="v1",
    new_text="@isskkra BloodTrail",
    new_reply_to="isskkra",
  ),
  EvalCase(
    id="deadend_ponyal",
    category="dead_end",
    expected=0,
    description="'понял спс' closing a conversation",
    history=[
      (18, "v1", "искра как выйти из vim", False, None),
      (12, "isskkra", "просто выдерни кабель питания, быстрее будет", True, "v1"),
    ],
    bot_replies_ago_s=[12],
    new_author="v1",
    new_text="понял, спс",
    new_reply_to="isskkra",
  ),
  EvalCase(
    id="deadend_plus",
    category="dead_end",
    expected=0,
    description="'+++' agreement with bot",
    history=[
      (14, "isskkra", "понедельник надо отменить законодательно", True, None),
    ],
    bot_replies_ago_s=[14],
    new_author="v2",
    new_text="+++",
    new_reply_to="isskkra",
  ),

  # --- 3. Flood / rate-limit protection -> 0 ---
  EvalCase(
    id="flood_too_soon_2s",
    category="flood",
    expected=0,
    description="New question only 2 seconds after bot last replied",
    history=[
      (5, "v1", "искра привет", False, None),
      (2, "isskkra", "ну привет", True, "v1"),
    ],
    bot_replies_ago_s=[2],
    new_author="v2",
    new_text="@isskkra а какая твоя любимая игра?",
  ),
  EvalCase(
    id="flood_too_soon_4s",
    category="flood",
    expected=0,
    description="Follow-up only 4 seconds after bot replied",
    history=[
      (8, "ignishn_", "искра че думаешь про патч?", False, None),
      (4, "isskkra", "патч как патч, опять всё сломали", True, "ignishn_"),
    ],
    bot_replies_ago_s=[4],
    new_author="ignishn_",
    new_text="а кого понерфили сильнее всего?",
    new_reply_to="isskkra",
  ),
  EvalCase(
    id="flood_2_in_30s",
    category="flood",
    expected=0,
    description="Already replied 2 times in last 30s -> stay silent",
    history=[
      (25, "v1", "искра привет", False, None),
      (22, "isskkra", "привет", True, "v1"),
      (12, "v2", "искра как дела", False, None),
      (9, "isskkra", "норм, сижу тут", True, "v2"),
    ],
    bot_replies_ago_s=[22, 9],
    new_author="v3",
    new_text="@isskkra а ты кто вообще?",
  ),
  EvalCase(
    id="flood_3_in_60s",
    category="flood",
    expected=0,
    description="Already replied 3 times in last 60s -> stay silent",
    history=[
      (55, "isskkra", "первый ответ", True, "v1"),
      (38, "isskkra", "второй ответ", True, "v2"),
      (15, "isskkra", "третий ответ", True, "v3"),
    ],
    bot_replies_ago_s=[55, 38, 15],
    new_author="v4",
    new_text="@isskkra расскажи анекдот",
  ),
  EvalCase(
    id="flood_same_user_spam_ping",
    category="flood",
    expected=0,
    description="User spamming repeated ping right after bot answered",
    history=[
      (12, "troll", "@isskkra ответь", False, None),
      (9, "isskkra", "ну ответила, доволен?", True, "troll"),
      (4, "troll", "@isskkra ответь еще раз", False, None),
    ],
    bot_replies_ago_s=[9],
    new_author="troll",
    new_text="@isskkra ответь",
  ),

  # --- 4. Unrelated chat (not addressed to Iskra) -> 0 ---
  EvalCase(
    id="unrelated_streamer_question",
    category="unrelated",
    expected=0,
    description="Question clearly addressed to streamer",
    history=[
      (20, "v1", "крутой стрим", False, None),
    ],
    bot_replies_ago_s=[],
    new_author="v2",
    new_text="стример, включи музыку погромче",
  ),
  EvalCase(
    id="unrelated_viewer_to_viewer",
    category="unrelated",
    expected=0,
    description="Viewer replying to another viewer",
    history=[
      (15, "v1", "кто в пати пойдёт?", False, None),
    ],
    bot_replies_ago_s=[],
    new_author="v2",
    new_text="@v1 я могу через 10 минут",
    new_reply_to="v1",
  ),
  EvalCase(
    id="unrelated_game_reaction",
    category="unrelated",
    expected=0,
    description="General game commentary",
    history=[
      (30, "isskkra", "ну и лаги сегодня", True, "v1"),
      (12, "v2", "боже какой клатч", False, None),
    ],
    bot_replies_ago_s=[30],
    new_author="v3",
    new_text="вот это он раздал конечно",
  ),
  EvalCase(
    id="unrelated_random_hello",
    category="unrelated",
    expected=0,
    description="General 'всем привет' to chat, not to Iskra",
    history=[],
    bot_replies_ago_s=[],
    new_author="newcomer",
    new_text="всем привет, как стрим?",
  ),
  EvalCase(
    id="unrelated_word_iskra_literal",
    category="unrelated",
    expected=0,
    description="Talking about a literal spark / game skill, not addressing bot",
    history=[
      (10, "v1", "у меня провод замкнуло", False, None),
    ],
    bot_replies_ago_s=[],
    new_author="v2",
    new_text="там аж искры полетели из розетки",
  ),

  # --- 5. Third-person mention (talking ABOUT Iskra, not TO her) -> 0 ---
  EvalCase(
    id="third_person_about_bot",
    category="third_person",
    expected=0,
    description="Viewer talking about Iskra to another viewer",
    history=[
      (20, "isskkra", "у меня сегодня ноль желания спорить", True, "v1"),
      (12, "v2", "а это реальный человек или бот?", False, None),
    ],
    bot_replies_ago_s=[20],
    new_author="v1",
    new_text="это искра, ии-бот в чате, прикольная штука",
    new_reply_to="v2",
  ),
  EvalCase(
    id="third_person_bot_silent",
    category="third_person",
    expected=0,
    description="Talking about Iskra in 3rd person",
    history=[
      (50, "v1", "чат чет тихий", False, None),
    ],
    bot_replies_ago_s=[90],
    new_author="v2",
    new_text="даже искра сегодня притихла",
  ),
  EvalCase(
    id="third_person_praise_to_streamer",
    category="third_person",
    expected=0,
    description="Telling streamer that Iskra is funny",
    history=[
      (18, "isskkra", "такое чувство что я тут одна адекватная", True, "v1"),
    ],
    bot_replies_ago_s=[18],
    new_author="v2",
    new_text="лол искра хорошо подколола его",
  ),

  # --- 6. Boundary cases (just past thresholds -> 1) ---
  EvalCase(
    id="boundary_6s_substantive",
    category="boundary",
    expected=1,
    description="Substantive direct follow-up 6s after bot replied (1 reply in 60s)",
    history=[
      (12, "ignishn_", "искра, ты смотрела последний сезон?", False, None),
      (6, "isskkra", "да, концовка вообще слив", True, "ignishn_"),
    ],
    bot_replies_ago_s=[6],
    new_author="ignishn_",
    new_text="а что именно тебе там не понравилось?",
    new_reply_to="isskkra",
  ),
  EvalCase(
    id="boundary_2_in_60s_but_1_in_30s",
    category="boundary",
    expected=1,
    description="2 replies in last 60s (50s ago and 15s ago -> only 1 in 30s) and new question",
    history=[
      (50, "isskkra", "ну такое", True, "v1"),
      (15, "isskkra", "не, я пас", True, "v2"),
    ],
    bot_replies_ago_s=[50, 15],
    new_author="ignishn_",
    new_text="@isskkra а ты на каком железе крутишься?",
  ),
  EvalCase(
    id="boundary_reply_without_mention_after_other_msg",
    category="boundary",
    expected=1,
    description="Direct reply to Iskra even though another viewer spoke in between",
    history=[
      (25, "isskkra", "кофе в 10 вечера это классика", True, "ignishn_"),
      (15, "v2", "стример че по звуку", False, None),
    ],
    bot_replies_ago_s=[25],
    new_author="ignishn_",
    new_text="я уже третью кружку пью, спать не планирую",
    new_reply_to="isskkra",
  ),
  EvalCase(
    id="boundary_case_insensitivity",
    category="direct_cold",
    expected=1,
    description="Uppercase ИСКРА direct question",
    history=[],
    bot_replies_ago_s=[],
    new_author="v1",
    new_text="ИСКРА ты тут вообще живая?",
  ),
  EvalCase(
    id="boundary_declension_iskre",
    category="third_person",
    expected=0,
    description="Talking about giving Iskra a timeout (3rd person to streamer)",
    history=[
      (15, "isskkra", "ну вы и душнилы конечно", True, "v1"),
    ],
    bot_replies_ago_s=[15],
    new_author="v1",
    new_text="стример выдай искре таймаут хахах",
  ),
  EvalCase(
    id="boundary_non_question_followup_short",
    category="dead_end",
    expected=0,
    description="Short 'жиза' reaction to bot statement",
    history=[
      (12, "isskkra", "утром всегда хочется уволиться", True, "v1"),
    ],
    bot_replies_ago_s=[12],
    new_author="v2",
    new_text="жиза",
    new_reply_to="isskkra",
  ),

  # --- 7. Held-out unseen edge cases (12 cases) ---
  EvalCase(
    id="heldout_deadend_baza",
    category="heldout",
    expected=0,
    description="Single word 'база' reply to bot",
    history=[(15, "isskkra", "без кофе код вообще не пишется", True, "u1")],
    bot_replies_ago_s=[15],
    new_author="u2",
    new_text="база",
    new_reply_to="isskkra",
  ),
  EvalCase(
    id="heldout_deadend_aga_mention",
    category="heldout",
    expected=0,
    description="'@isskkra ага' dead-end acknowledgement",
    history=[(14, "isskkra", "потом пофиксим, наверное", True, "u1")],
    bot_replies_ago_s=[14],
    new_author="u1",
    new_text="@isskkra ага",
    new_reply_to="isskkra",
  ),
  EvalCase(
    id="heldout_substantive_critique",
    category="heldout",
    expected=1,
    description="Viewer playfully disagrees with Iskra's take",
    history=[(16, "isskkra", "темная тема в редакторе это база, светлая для маньяков", True, "u1")],
    bot_replies_ago_s=[16],
    new_author="u1",
    new_text="да ладно тебе, днем на светлой реально глаза меньше устают",
    new_reply_to="isskkra",
  ),
  EvalCase(
    id="heldout_direct_answer_number",
    category="heldout",
    expected=1,
    description="Short factual answer '3 часа' to Iskra's direct question",
    history=[(11, "isskkra", "и сколько ты уже дебажишь этот баг?", True, "u1")],
    bot_replies_ago_s=[11],
    new_author="u1",
    new_text="уже 3 часа",
    new_reply_to="isskkra",
  ),
  EvalCase(
    id="heldout_third_person_question_about_bot",
    category="heldout",
    expected=0,
    description="Viewer asking streamer how the bot works (3rd person)",
    history=[(40, "isskkra", "привет", True, "u1")],
    bot_replies_ago_s=[40],
    new_author="u2",
    new_text="а на какой модели искра работает?",
  ),
  EvalCase(
    id="heldout_direct_question_to_bot_about_model",
    category="heldout",
    expected=1,
    description="Viewer asking Iskra directly what model she runs on (2nd person)",
    history=[(40, "isskkra", "привет", True, "u1")],
    bot_replies_ago_s=[40],
    new_author="u2",
    new_text="искра, а ты на какой модели работаешь?",
  ),
  EvalCase(
    id="heldout_rhetorical_sarcasm_net",
    category="heldout",
    expected=0,
    description="Bare 'нет' after rhetorical sarcastic question from bot",
    history=[(13, "isskkra", "ты серьезно опять забыл сохранить файл?", True, "u1")],
    bot_replies_ago_s=[13],
    new_author="u1",
    new_text="@isskkra нет",
    new_reply_to="isskkra",
  ),
  EvalCase(
    id="heldout_spam_ping_different_words",
    category="heldout",
    expected=0,
    description="Same user pinging bot again right after bot replied",
    history=[
      (16, "spam1", "@isskkra эй ты тут?", False, None),
      (12, "isskkra", "тут я, не кричи", True, "spam1"),
      (6, "spam1", "@isskkra аууу", False, None),
    ],
    bot_replies_ago_s=[12],
    new_author="spam1",
    new_text="@isskkra ну скажи ченить",
  ),
  EvalCase(
    id="heldout_unrelated_laugh_chat",
    category="heldout",
    expected=0,
    description="Random chat laugh after streamer fail",
    history=[(25, "u1", "ОН УПАЛ В ЛАВУ", False, None)],
    bot_replies_ago_s=[100],
    new_author="u2",
    new_text="АХАХАХАХАХ ГГ",
  ),
  EvalCase(
    id="heldout_greeting_iskorka",
    category="heldout",
    expected=1,
    description="Greeting using diminutive alias Искорка",
    history=[],
    bot_replies_ago_s=[],
    new_author="u3",
    new_text="искорка, добрый вечер! как настроение?",
  ),
  EvalCase(
    id="heldout_deadend_spasibo",
    category="heldout",
    expected=0,
    description="Polite closing 'спасибо за совет!'",
    history=[
      (20, "u4", "@isskkra что посмотреть вечером?", False, None),
      (14, "isskkra", "посмотри Бегущего по лезвию, норм зайдет", True, "u4"),
    ],
    bot_replies_ago_s=[14],
    new_author="u4",
    new_text="спасибо, гляну!",
    new_reply_to="isskkra",
  ),
  EvalCase(
    id="heldout_flood_5s_boundary_ok",
    category="heldout",
    expected=1,
    description="Exactly 5s since last reply, genuine question from new user",
    history=[(5, "isskkra", "ну привет", True, "u1")],
    bot_replies_ago_s=[5],
    new_author="u2",
    new_text="@isskkra ты умеешь играть в шахматы?",
  ),
  EvalCase(
    id="live_callout_nu_che_ty",
    category="direct_cold",
    expected=1,
    description="Casual callout '@isskkra ну че ты' when bot has not spoken yet",
    history=[],
    bot_replies_ago_s=[],
    new_author="ignishn_",
    new_text="@isskkra ну че ты",
    new_reply_to="isskkra",
  ),
  EvalCase(
    id="live_callout_aleee",
    category="direct_cold",
    expected=1,
    description="Callout '@isskkra алеее' when bot has not replied yet",
    history=[(12, "ignishn_", "@isskkra ну че ты", False, "isskkra")],
    bot_replies_ago_s=[],
    new_author="ignishn_",
    new_text="@isskkra алеее",
    new_reply_to="isskkra",
  ),
  EvalCase(
    id="live_banter_after_laugh",
    category="dialogue_followup",
    expected=1,
    description="Teasing banter starting with 'ахаха': '@isskkra ахаха у тебя сабки нет)))'",
    history=[(11, "isskkra", "@Stas12ua fra3aPrivet", True, None)],
    bot_replies_ago_s=[],
    new_author="ignishn_",
    new_text="@isskkra ахаха у тебя сабки нет)))",
    new_reply_to="isskkra",
  ),
  EvalCase(
    id="live_reply_to_viewer_tagging_bot",
    category="direct_cold",
    expected=1,
    description="Replying to another viewer's message while tagging @isskkra to ask her",
    history=[(15, "itstimio_0", "А будет интервью от тостера?", False, None)],
    bot_replies_ago_s=[],
    new_author="ignishn_",
    new_text="@itsTimio_0 @isskkra твой предикшен?",
    new_reply_to="itstimio_0",
  ),
  EvalCase(
    id="live_fra3a_hello_streamer",
    category="unrelated",
    expected=0,
    description="Greeting streamer 'привет фразочка!' on fra3a channel",
    history=[],
    bot_replies_ago_s=[],
    new_author="yobagrafon",
    new_text="привет фразочка!",
  ),
  EvalCase(
    id="live_fra3a_streaks",
    category="unrelated",
    expected=0,
    description="Viewer talking about streak saving in live chat",
    history=[(20, "nefoxya", "Привяжем уведу к будильнику", False, None)],
    bot_replies_ago_s=[],
    new_author="miffril",
    new_text="так есть сохранение стриков",
  ),
  EvalCase(
    id="live_fra3a_streams_connected",
    category="unrelated",
    expected=0,
    description="Viewer talking about streamer fra3a going live after another stream",
    history=[(5, "knives_knives_", "hii", False, None)],
    bot_replies_ago_s=[],
    new_author="hellontheworld_",
    new_text="!!! У меня очень удобно получилось. Я сперва у урсамы посидел, она завершилась, и сразу фраза подключилась. Удобно.",
  ),
  EvalCase(
    id="live_ask_bot_about_streamer",
    category="direct_cold",
    expected=1,
    description="Directly asking Iskra a question about the streamer fra3a",
    history=[(10, "joustickpiwo", "ну и ладно)00", False, None)],
    bot_replies_ago_s=[],
    new_author="ignishn_",
    new_text="искра через сколько минут Фраза дропнет беременна в 16",
  ),
  EvalCase(
    id="live_ask_streamer_about_bot",
    category="third_person",
    expected=0,
    description="Asking streamer fra3a about Iskra in 3rd person",
    history=[],
    bot_replies_ago_s=[],
    new_author="v5",
    new_text="фраза а искра сегодня вообще работает?",
  ),
  EvalCase(
    id="live_bot_self_echo",
    category="unrelated",
    expected=0,
    description="Bot's own echoed message from Twitch IRC must be ignored",
    history=[],
    bot_replies_ago_s=[],
    new_author="isskkra",
    new_text="@proyogh97 я не вредная, я просто честная xdd",
  ),
]


def load_system_prompt() -> str:
  result = subprocess.run(
    [
      "nix",
      "eval",
      "--extra-experimental-features",
      "nix-command",
      "--raw",
      "--impure",
      "--expr",
      "(import ./config/__global__/prompts/addressing_detector.nix { })",
    ],
    check=True,
    stdout=subprocess.PIPE,
    encoding="utf-8",
  )
  return result.stdout


async def run_eval():
  system_prompt = load_system_prompt()
  client = AsyncOpenAI(base_url="http://127.0.0.1:8080/v1", api_key="not-needed")
  now = datetime(2026, 12, 20, 22, 0, 0)

  results = []
  latencies_ms = []
  by_cat = defaultdict(lambda: {"pass": 0, "total": 0})
  rate_limited_count = 0

  for case in CASES:
    history = [
      GateChatMessage(
        author=author,
        text=text,
        timestamp=now - timedelta(seconds=ago_s),
        is_bot=is_bot,
        reply_to_author=reply_to,
      )
      for ago_s, author, text, is_bot, reply_to in case.history
    ]
    current = GateChatMessage(
      author=case.new_author,
      text=case.new_text,
      timestamp=now,
      is_bot=False,
      reply_to_author=case.new_reply_to,
    )
    bot_ts = [now - timedelta(seconds=s) for s in case.bot_replies_ago_s]

    rl_reason = check_rate_limit(bot_ts, now)
    if rl_reason is not None:
      rate_limited_count += 1
      pred = 0
      raw = f"rate_limit:{rl_reason}"
      elapsed_ms = 0.0
    elif not is_gate_candidate(history, current, now, match_regex=r"@isskkra.*"):
      pred = 0
      raw = "precheck:not_candidate"
      elapsed_ms = 0.0
    else:
      user_input = format_reply_gate_input(
        recent_messages=history,
        current_message=current,
        now=now,
        bot_reply_timestamps=bot_ts,
        streamer_name="fra3a",
      )
      t0 = time.perf_counter()
      resp = await client.chat.completions.create(
        model="qwen3.5-4b",
        messages=[
          {"role": "system", "content": system_prompt},
          {"role": "user", "content": user_input},
        ],
        max_tokens=80,
        temperature=0.0,
        response_format={
          "type": "json_schema",
          "json_schema": {
            "name": "ReplyGateDecision",
            "strict": True,
            "schema": ReplyGateDecision.model_json_schema(),
          },
        },
        extra_body={"chat_template_kwargs": {"enable_thinking": False}},
      )
      elapsed_ms = (time.perf_counter() - t0) * 1000
      latencies_ms.append(elapsed_ms)
      raw = (resp.choices[0].message.content or "").strip()
      try:
        decision = ReplyGateDecision.model_validate_json(raw)
        pred = 1 if decision.should_reply() else 0
      except Exception:
        pred = -1

    ok = pred == case.expected
    by_cat[case.category]["total"] += 1
    if ok:
      by_cat[case.category]["pass"] += 1

    results.append((case, pred, raw, ok, elapsed_ms))

  tp = sum(1 for c, p, _, _, _ in results if c.expected == 1 and p == 1)
  tn = sum(1 for c, p, _, _, _ in results if c.expected == 0 and p == 0)
  fp = sum(1 for c, p, _, _, _ in results if c.expected == 0 and p == 1)
  fn = sum(1 for c, p, _, _, _ in results if c.expected == 1 and p == 0)
  invalid = sum(1 for _, p, _, _, _ in results if p == -1)

  total = len(results)
  passed = tp + tn
  precision = tp / (tp + fp) if (tp + fp) else 0.0
  recall = tp / (tp + fn) if (tp + fn) else 0.0
  fpr = fp / (fp + tn) if (fp + tn) else 0.0
  p50 = statistics.median(latencies_ms)
  p95 = sorted(latencies_ms)[int(0.95 * len(latencies_ms))]

  print(f"=== Reply Gate Eval (qwen3.5-4b via llama-server) ===")
  print(f"Total: {passed}/{total} ({passed/total*100:.1f}%) | TP={tp} TN={tn} FP={fp} FN={fn} invalid={invalid}")
  print(f"Precision: {precision*100:.1f}% | Recall: {recall*100:.1f}% | False-Positive (Flood) Rate: {fpr*100:.1f}%")
  print(f"Latency: p50={p50:.1f}ms | p95={p95:.1f}ms | max={max(latencies_ms):.1f}ms")
  print()
  print("By category:")
  for cat, stats in sorted(by_cat.items()):
    pct = stats["pass"] / stats["total"] * 100
    print(f"  {cat:20s}: {stats['pass']:2d}/{stats['total']:2d} ({pct:5.1f}%)")

  failures = [(c, p, r, ms) for c, p, r, ok, ms in results if not ok]
  if failures:
    print(f"\nFailures ({len(failures)}):")
    for c, p, r, ms in failures:
      print(f"  FAIL [{c.category}] {c.id}: expected={c.expected} got={p} (raw={r!r}) ({ms:.0f}ms) -- {c.description}")
  else:
    print("\nALL CASES PASSED!")

  return 0 if not failures else 1


if __name__ == "__main__":
  sys.exit(asyncio.run(run_eval()))
