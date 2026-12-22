from __future__ import annotations

import random
import re
from collections import deque
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Literal

from pydantic import BaseModel

from app.core.model import EventQueue, StreamEvent, TwitchEvent
from app.feature.ai_bot.data.reply_gate import BOT_MENTION_RE, check_rate_limit
from app.feature.memory.data.memory_consolidation_provider import _SERVICE_BOTS
from app.feature.transcribe.model.event import TranscriptionEvents

SERVICE_BOTS = _SERVICE_BOTS | frozenset({"poopoobotg", "jeetbot"})

_TTS_PREFIX_RE = re.compile(r"^\s*!{3,}\s*")
_COMMAND_PREFIX_RE = re.compile(r"^\s*![a-zA-Zа-яА-ЯёЁ0-9_]+")
_INVISIBLE_RE = re.compile(r"[\u034f\u200b-\u200f\u2060\ufeff]+")
_PUNCT_STRIP = ".,!?;:()[]{}<>\"'«»—–-…~*/\\|@#№"
_BARE_REACTIONS = frozenset({
  "xd", "xdd", "xddd", "xdx", "lol", "lul", "lulw", "kek", "kekw", "lmfao", "lmao",
  "лол", "кек", "ахах", "ахаха", "ахахах", "хах", "хаха", "хахах", "пхах",
  "ок", "ok", "okay", "ага", "угу", "спс", "спасибо", "thx", "ty", "понял", "понятно",
  "жиза", "база", "факт", "факты", "плюс", "плюсую", "реально", "согл", "согласен",
  "gg", "гг", "f", "ф", "rip", "рип", "мда", "пон", "окак", "окда",
})
_EMOJI_ONLY_RE = re.compile(r"^[\W_\d\U00010000-\U0010ffff\u2600-\u27bf\ufe0f]+$")
_CAMEL_EMOTE_RE = re.compile(r"^[a-z0-9]+[A-Z][a-zA-Z0-9]*$")
_GREETING_WAVE_RE = re.compile(
  r"(?:^|[\s,.:;!?()\"'«»\-])(?:прив(?:ет(?:ик)?)?|ку|здаров(?:а|о)?|хай|хэллоу|здравствуй(?:те)?|"
  r"добр(?:ый|ого|ое)\s+(?:вечер|день|утр)|suh|hii+|hello|privet|wave|fra3aprivet\w*|yui2dwave)"
  r"(?:$|[\s,.:;!?()\"'«»\-])",
  re.IGNORECASE,
)
_FAREWELL_WAVE_RE = re.compile(
  r"(?:^|[\s,.:;!?()\"'«»\-])(?:бб|bb|пока|спок(?:и|ойной)|сладких\s+снов|удачи|до\s+завтра|"
  r"пойду\s+спать|иду\s+спать|gn|bye)(?:$|[\s,.:;!?()\"'«»\-])",
  re.IGNORECASE,
)
_WORD_RE = re.compile(r"[a-zA-Zа-яА-ЯёЁ0-9]{4,}", re.IGNORECASE)
_STOPWORDS = frozenset({
  "если", "чтобы", "когда", "почему", "вообще", "можно", "будет", "только",
  "очень", "просто", "реально", "кстати", "знает", "ктото", "нибудь",
  "какой", "какая", "какие", "сколько", "потом", "сейчас", "сегодня",
  "этого", "этом", "меня", "тебя", "тебе", "него", "этой", "этих",
  "like", "this", "that", "with", "from", "what", "when", "where", "have",
})

_GREET_SUBS = ("privet", "wave", "hello", "goodmorning", "hug", "heart")
_GREET_EXACT = frozenset({"hi", "hii", "hiii", "hey", "suh", "wave"})
_BYE_SUBS = ("leave", "sleep", "bedge", "peepobye", "wave", "love", "heart", "pat")
_BYE_EXACT = frozenset({"bye", "bb", "gn", "bedge", "sleep"})

Urgency = Literal["high", "medium", "low"]
ActivityMode = Literal["LURKING", "CHILL", "HYPE"]
DirectorAction = Literal["pass", "reply_viewer", "react_stream", "join_wave"]
DirectorIntent = Literal[
  "direct_question_or_topic", "direct_banter_or_farewell", "answer_to_bot_question",
  "streamer_voice_to_bot", "streamer_question_to_chat", "unanswered_chat_question",
  "greeting_or_farewell_wave", "funny_or_notable_moment", "short_reaction_or_closing",
  "spam_repeat", "third_person_about_bot", "routine_chatter",
]
ResolvedIntent = DirectorIntent | Literal["spam_brushoff"]

_PASS_INTENTS = frozenset({"short_reaction_or_closing", "spam_repeat", "third_person_about_bot", "routine_chatter"})
_DIRECT_BOT_INTENTS = frozenset({"direct_question_or_topic", "direct_banter_or_farewell", "answer_to_bot_question"})
_PROACTIVE_INTENTS = frozenset({
  "streamer_voice_to_bot", "streamer_question_to_chat", "unanswered_chat_question",
  "greeting_or_farewell_wave", "funny_or_notable_moment",
})


def is_service_bot(author: str | None) -> bool:
  return bool(author and author.strip().lstrip("@").lower() in SERVICE_BOTS)


def is_tts_message(text: str) -> bool:
  return bool(text and _TTS_PREFIX_RE.match(text))


def is_command_message(text: str) -> bool:
  s = (text or "").strip()
  return bool(s and not is_tts_message(s) and _COMMAND_PREFIX_RE.match(s))


def mentions_bot(text: str, match_regex: str | None = None) -> bool:
  return bool(text and (BOT_MENTION_RE.search(text) or (match_regex and re.search(match_regex, text, re.IGNORECASE))))


def is_bare_emote_or_reaction(text: str, channel_emotes: set[str] | frozenset[str] | list[str] | None = None) -> bool:
  """Return True if message (after stripping @mentions) contains only channel emotes, emoji, or bare filler reactions."""
  cleaned = _INVISIBLE_RE.sub("", text or "").strip()
  if not cleaned:
    return True
  emote_low = {e.lower() for e in (channel_emotes or ())}
  tokens = [t for t in cleaned.split() if not t.startswith("@")]
  if not tokens:
    return True
  for tok in tokens:
    raw = tok.strip(_PUNCT_STRIP)
    low = raw.lower()
    if not low:
      continue
    if low in emote_low or low in _BARE_REACTIONS:
      continue
    if _EMOJI_ONLY_RE.match(low) or _CAMEL_EMOTE_RE.match(raw):
      continue
    return False
  return True


class DirectorDecision(BaseModel):
  addressed_to: Literal["bot", "streamer", "other_viewer", "general_chat", "none"]
  intent: DirectorIntent
  action: DirectorAction
  target_ref: int | None = None
  urgency: Urgency


@dataclass(frozen=True)
class DirectorEvent:
  kind: Literal["chat", "bot", "voice", "notif"]
  text: str
  timestamp: datetime
  ref_id: int | None = None
  message_id: str | None = None
  author: str | None = None
  reply_to_author: str | None = None
  reply_to_id: str | None = None
  reply_to_text: str | None = None
  is_tts: bool = False


@dataclass(frozen=True)
class WaveSignal:
  kind: Literal["greeting", "farewell"]
  participants: tuple[str, ...]
  target_ref: int | None = None
  target_author: str | None = None
  target_message_id: str | None = None


@dataclass(frozen=True)
class WindowStats:
  human_msgs_180s: int
  human_msgs_60s: int
  wave: WaveSignal | None = None


@dataclass(frozen=True)
class ResolvedDirectorAction:
  action: DirectorAction
  urgency: Urgency
  intent: ResolvedIntent
  target_event: DirectorEvent | None = None
  wave: WaveSignal | None = None
  override_reason: str | None = None

  @property
  def should_act(self) -> bool:
    return self.action != "pass"


@dataclass(frozen=True)
class ModePolicy:
  """Relative scaling applied on top of configured BudgetConfig thresholds."""
  mode: ActivityMode
  sov_scale: float
  cooldown_scale: float
  min_human_delta: int
  wave_delay_range: tuple[float, float]


_MODE_POLICIES: dict[ActivityMode, ModePolicy] = {
  "HYPE": ModePolicy("HYPE", sov_scale=1.25, cooldown_scale=0.80, min_human_delta=0, wave_delay_range=(0.5, 1.3)),
  "CHILL": ModePolicy("CHILL", sov_scale=1.00, cooldown_scale=1.00, min_human_delta=0, wave_delay_range=(1.0, 2.2)),
  "LURKING": ModePolicy("LURKING", sov_scale=0.67, cooldown_scale=1.40, min_human_delta=1, wave_delay_range=(1.5, 2.8)),
}


def compute_activity_mode(
  human_msgs_60s: int,
  wave: WaveSignal | None = None,
  *,
  lurking_max_rpm: int = 3,
  hype_min_rpm: int = 15,
) -> ModePolicy:
  if human_msgs_60s >= hype_min_rpm or (wave is not None and len(wave.participants) >= 3):
    return _MODE_POLICIES["HYPE"]
  if human_msgs_60s < lurking_max_rpm:
    return _MODE_POLICIES["LURKING"]
  return _MODE_POLICIES["CHILL"]


@dataclass
class BudgetConfig:
  min_gap_seconds: int = 5
  max_in_30s: int = 2
  max_in_60s: int = 3
  medium_cooldown_seconds: int = 22
  low_cooldown_seconds: int = 50
  sov_window_seconds: int = 180
  medium_max_sov: float = 0.18
  low_max_sov: float = 0.12
  min_human_msgs_for_medium: int = 3
  min_human_msgs_for_low: int = 2
  user_window_seconds: int = 120
  user_rapid_gap_seconds: int = 6
  user_third_turn_gap_seconds: int = 12
  user_fatigue_cooldown_seconds: int = 45
  user_max_burst_replies: int = 3
  user_spam_cooldown_seconds: int = 60
  user_spam_strike_window_seconds: int = 45
  user_spam_brushoff_strikes: int = 2


_PENDING_SEND_TTL_SECONDS = 4.0


class ChatterBudgeter:
  """Deterministic anti-spam regulator: flood caps, mode-scaled SOV/cooldowns, per-user fatigue, dedup."""

  def __init__(self, config: BudgetConfig | None = None):
    self.config = config or BudgetConfig()
    self.bot_reply_timestamps: list[datetime] = []
    self.user_reply_timestamps: dict[str, list[datetime]] = {}
    self.user_spam_strikes: dict[str, dict[str, datetime]] = {}
    self.user_spam_cooldown_until: dict[str, datetime] = {}
    self.replied_message_ids: dict[str, None] = {}
    self._recorded_send_ids: dict[str, None] = {}
    self._pending_sends: dict[str, tuple[datetime, str | None]] = {}

  def seed_from_queue(self, event_queue: EventQueue, now: datetime | None = None) -> None:
    ref = now or datetime.now()
    cutoff = ref - timedelta(seconds=max(self.config.sov_window_seconds, 180))
    id_to_author: dict[str, str] = {}
    sent: list[datetime] = []
    for ev in list(event_queue):
      if isinstance(ev, TwitchEvent.Message) and ev.id:
        id_to_author[ev.id] = ev.author
      elif isinstance(ev, TwitchEvent.SendMessage) and ev.timestamp >= cutoff:
        sent.append(ev.timestamp)
        if ev.event_id:
          self._recorded_send_ids[ev.event_id] = None
        if ev.replies_to_id:
          self.replied_message_ids[ev.replies_to_id] = None
          if auth := id_to_author.get(ev.replies_to_id):
            self.user_reply_timestamps.setdefault(auth.lower(), []).append(ev.timestamp)
    self.bot_reply_timestamps = sorted(sent)

  def _prune(self, now: datetime) -> None:
    cfg = self.config
    sov_cut = now - timedelta(seconds=max(cfg.sov_window_seconds, 180))
    self.bot_reply_timestamps = [ts for ts in self.bot_reply_timestamps if ts >= sov_cut]
    u_cut = now - timedelta(seconds=cfg.user_window_seconds)
    for u in list(self.user_reply_timestamps):
      kept = [ts for ts in self.user_reply_timestamps[u] if ts >= u_cut]
      if kept:
        self.user_reply_timestamps[u] = kept
      else:
        del self.user_reply_timestamps[u]
    s_cut = now - timedelta(seconds=cfg.user_spam_strike_window_seconds)
    for u in list(self.user_spam_strikes):
      kept_map = {mid: ts for mid, ts in self.user_spam_strikes[u].items() if ts >= s_cut}
      if kept_map:
        self.user_spam_strikes[u] = kept_map
      else:
        del self.user_spam_strikes[u]
    for u in [k for k, until in self.user_spam_cooldown_until.items() if until <= now]:
      del self.user_spam_cooldown_until[u]
    p_cut = now - timedelta(seconds=_PENDING_SEND_TTL_SECONDS)
    for sid in [k for k, (ts, _) in self._pending_sends.items() if ts < p_cut]:
      del self._pending_sends[sid]

  def reserve_pending_send(
    self,
    send_event_id: str | None,
    now: datetime,
    target_message_id: str | None = None,
  ) -> None:
    """Temporarily reserve a send while EventBus safety filtering is in flight."""
    if not send_event_id:
      return
    self._prune(now)
    self._pending_sends[send_event_id] = (now, target_message_id)

  def has_recent_interaction(self, author: str | None, now: datetime) -> bool:
    low = (author or "").strip().lstrip("@").lower()
    if not low:
      return False
    self._prune(now)
    return bool(self.user_reply_timestamps.get(low) or self.user_spam_strikes.get(low))

  def should_brushoff_spam(self, author: str | None, message_id: str | None, now: datetime) -> bool:
    """Record a unique offending message ID; return True ONCE when ready for a sharp shutdown roast.

    Does NOT set cooldown yet — call `confirm_spam_brushoff` once the roast send actually succeeds.
    """
    low = (author or "").strip().lstrip("@").lower()
    if not low or not message_id:
      return False
    self._prune(now)
    if now < self.user_spam_cooldown_until.get(low, datetime.min):
      return False
    strikes = self.user_spam_strikes.setdefault(low, {})
    if message_id in strikes:
      return False
    strikes[message_id] = now
    if len(strikes) < self.config.user_spam_brushoff_strikes:
      return False
    effective_ts = [*self.bot_reply_timestamps, *(ts for ts, _ in self._pending_sends.values())]
    return check_rate_limit(
      effective_ts, now,
      min_gap_seconds=self.config.min_gap_seconds,
      max_in_30s=self.config.max_in_30s,
      max_in_60s=self.config.max_in_60s,
    ) is None

  def confirm_spam_brushoff(self, author: str | None, now: datetime) -> None:
    low = (author or "").strip().lstrip("@").lower()
    if low:
      self.user_spam_strikes.pop(low, None)
      self.user_spam_cooldown_until[low] = now + timedelta(seconds=self.config.user_spam_cooldown_seconds)

  def record_reply(
    self,
    now: datetime,
    author: str | None = None,
    target_message_id: str | None = None,
    send_event_id: str | None = None,
  ) -> bool:
    """Idempotently record a confirmed outbound send. Returns False if `send_event_id` was already recorded."""
    if send_event_id:
      self._pending_sends.pop(send_event_id, None)
    if send_event_id and send_event_id in self._recorded_send_ids:
      return False
    if send_event_id:
      self._recorded_send_ids[send_event_id] = None
      if len(self._recorded_send_ids) > 300:
        for old_key in list(self._recorded_send_ids)[: len(self._recorded_send_ids) - 200]:
          del self._recorded_send_ids[old_key]
    self._prune(now)
    self.bot_reply_timestamps.append(now)
    if target_message_id:
      self.replied_message_ids[target_message_id] = None
      if len(self.replied_message_ids) > 300:
        for old_key in list(self.replied_message_ids)[: len(self.replied_message_ids) - 200]:
          del self.replied_message_ids[old_key]
    if low := (author or "").strip().lstrip("@").lower():
      self.user_reply_timestamps.setdefault(low, []).append(now)
    return True

  def share_of_voice(self, now: datetime, human_msgs_in_window: int) -> float:
    self._prune(now)
    cut = now - timedelta(seconds=self.config.sov_window_seconds)
    bot_n = sum(1 for ts in self.bot_reply_timestamps if ts >= cut)
    return bot_n / (human_msgs_in_window + bot_n) if (human_msgs_in_window + bot_n) > 0 else 0.0

  def seconds_since_last_reply(self, now: datetime) -> float | None:
    self._prune(now)
    deltas = [(now - ts).total_seconds() for ts in self.bot_reply_timestamps if ts <= now]
    return min(deltas) if deltas else None

  def seconds_until_min_gap(self, now: datetime) -> float:
    self._prune(now)
    all_ts = [*self.bot_reply_timestamps, *(ts for ts, _ in self._pending_sends.values())]
    deltas = [(now - ts).total_seconds() for ts in all_ts if ts <= now]
    last_s = min(deltas) if deltas else None
    if last_s is None or last_s >= self.config.min_gap_seconds:
      return 0.0
    return max(0.0, self.config.min_gap_seconds - last_s)

  def check_user_fatigue(self, author: str | None, urgency: Urgency, now: datetime, *, prune: bool = True) -> str | None:
    low = (author or "").strip().lstrip("@").lower()
    if not low:
      return None
    if prune:
      self._prune(now)
    cfg = self.config
    if (until := self.user_spam_cooldown_until.get(low)) and now < until:
      return f"user_spam_cooldown ({low}: {(until - now).total_seconds():.1f}s remaining)"
    u_cut = now - timedelta(seconds=cfg.user_window_seconds)
    history = [ts for ts in self.user_reply_timestamps.get(low, []) if u_cut <= ts <= now]
    if not history:
      return None
    gap, count = (now - max(history)).total_seconds(), len(history)
    if gap < cfg.user_rapid_gap_seconds:
      return f"user_rapid_gap ({low}: {gap:.1f}s < {cfg.user_rapid_gap_seconds}s)"
    if count >= cfg.user_max_burst_replies and gap < cfg.user_fatigue_cooldown_seconds:
      return f"user_fatigue ({low}: {count} replies, last {gap:.1f}s ago < {cfg.user_fatigue_cooldown_seconds}s)"
    if count >= 2 and urgency != "high" and gap < cfg.user_fatigue_cooldown_seconds:
      return f"user_non_high_fatigue ({low}: {count} recent replies)"
    if count == 2 and urgency == "high" and gap < cfg.user_third_turn_gap_seconds:
      return f"user_third_turn_gap ({low}: {gap:.1f}s < {cfg.user_third_turn_gap_seconds}s)"
    return None

  def can_speak(
    self,
    urgency: Urgency,
    now: datetime,
    *,
    author: str | None = None,
    target_message_id: str | None = None,
    human_msgs_in_window: int = 0,
    is_online: bool = True,
    only_when_online: bool = True,
    mode_policy: ModePolicy | None = None,
  ) -> tuple[bool, str | None]:
    self._prune(now)
    cfg = self.config

    if target_message_id and target_message_id in self.replied_message_ids:
      return False, f"already_replied:{target_message_id}"
    if target_message_id and any(mid == target_message_id for _, mid in self._pending_sends.values()):
      return False, f"pending_target:{target_message_id}"
    effective_ts = [*self.bot_reply_timestamps, *(ts for ts, _ in self._pending_sends.values())]
    if rl := check_rate_limit(
      effective_ts, now,
      min_gap_seconds=cfg.min_gap_seconds, max_in_30s=cfg.max_in_30s, max_in_60s=cfg.max_in_60s,
    ):
      return False, f"hard_rate_limit:{rl}"
    if user_reason := self.check_user_fatigue(author, urgency, now):
      return False, user_reason
    if urgency == "high":
      return True, None
    if only_when_online and not is_online:
      return False, "stream_offline"

    mode = mode_policy or _MODE_POLICIES["CHILL"]
    is_med = urgency == "medium"
    cd = (cfg.medium_cooldown_seconds if is_med else cfg.low_cooldown_seconds) * mode.cooldown_scale
    min_h = (cfg.min_human_msgs_for_medium if is_med else cfg.min_human_msgs_for_low) + mode.min_human_delta
    max_sov = (cfg.medium_max_sov if is_med else cfg.low_max_sov) * mode.sov_scale

    last_s = self.seconds_since_last_reply(now)
    sov = self.share_of_voice(now, human_msgs_in_window)
    if last_s is not None and last_s < cd:
      return False, f"{urgency}_cooldown ({last_s:.1f}s < {cd:.0f}s)"
    if human_msgs_in_window < min_h:
      return False, f"quiet_chat_{urgency} ({human_msgs_in_window} < {min_h})"
    if sov >= max_sov:
      return False, f"sov_{urgency} ({sov:.2f} >= {max_sov:.2f})"
    return True, None


def detect_social_wave(
  events: list[DirectorEvent],
  now: datetime,
  window_seconds: int = 20,
  min_participants: int = 2,
) -> WaveSignal | None:
  greet: dict[str, DirectorEvent] = {}
  bye: dict[str, DirectorEvent] = {}
  for ev in events:
    if ev.kind != "chat" or not ev.author:
      continue
    age = (now - ev.timestamp).total_seconds()
    text = ev.text.strip()
    if age < 0 or age > window_seconds or len(text) > 55 or len(text.split()) > 8:
      continue
    if _FAREWELL_WAVE_RE.search(text):
      bye[ev.author.lower()] = ev
    elif _GREETING_WAVE_RE.search(text):
      greet[ev.author.lower()] = ev

  for kind, bucket in (("farewell", bye), ("greeting", greet)):
    if len(bucket) < min_participants:
      continue
    target = max(bucket.values(), key=lambda e: e.timestamp)
    if reply_targets := [ev.reply_to_author.lower() for ev in bucket.values() if ev.reply_to_author]:
      root = max(set(reply_targets), key=reply_targets.count)
      for ev in reversed(events):
        if ev.kind == "chat" and ev.author and ev.author.lower() == root:
          if (now - ev.timestamp).total_seconds() <= window_seconds + 15:
            target = ev
            break
    return WaveSignal(
      kind=kind,
      participants=tuple(ev.author or "" for ev in bucket.values()),
      target_ref=target.ref_id,
      target_author=target.author,
      target_message_id=target.message_id,
    )
  return None


def extract_director_window(
  event_queue: EventQueue,
  now: datetime,
  *,
  bot_name: str = "isskkra",
  max_items: int = 16,
  max_age_seconds: int = 90,
  sov_window_seconds: int = 180,
) -> tuple[list[DirectorEvent], dict[int, DirectorEvent], WindowStats]:
  bot_low = bot_name.lower()
  id_to_author: dict[str, str] = {}
  raw: list[DirectorEvent] = []
  h180 = h60 = 0

  for ev in list(event_queue):
    age = (now - ev.timestamp).total_seconds()
    if isinstance(ev, TwitchEvent.Message):
      if ev.id:
        id_to_author[ev.id] = ev.author
      a_low = ev.author.lower()
      is_bot = a_low == bot_low or ev.options.ai_generated
      if not is_bot and not is_service_bot(ev.author) and not is_command_message(ev.message):
        if 0 <= age <= sov_window_seconds:
          h180 += 1
        if 0 <= age <= 60:
          h60 += 1
      if age > max_age_seconds or is_service_bot(ev.author) or (not is_bot and is_command_message(ev.message)):
        continue
      rep_author = (ev.replies_to.author if ev.replies_to else None) or (
        id_to_author.get(ev.replies_to_id) if ev.replies_to_id else None
      )
      raw.append(DirectorEvent(
        kind="bot" if is_bot else "chat", text=ev.message, timestamp=ev.timestamp,
        message_id=ev.id, author=ev.author, reply_to_author=rep_author,
        reply_to_id=ev.replies_to_id, reply_to_text=ev.replies_to.message if ev.replies_to else None,
        is_tts=is_tts_message(ev.message),
      ))
    elif isinstance(ev, TwitchEvent.SendMessage) and age <= max_age_seconds:
      raw.append(DirectorEvent(
        kind="bot", text=ev.message, timestamp=ev.timestamp, message_id=ev.event_id, author=bot_name,
        reply_to_author=id_to_author.get(ev.replies_to_id) if ev.replies_to_id else None,
        reply_to_id=ev.replies_to_id,
      ))
    elif isinstance(ev, TranscriptionEvents.Turn) and age <= max_age_seconds and ev.text and ev.text.strip():
      raw.append(DirectorEvent(kind="voice", text=ev.text.strip(), timestamp=ev.timestamp, message_id=ev.event_id))
    elif isinstance(ev, TwitchEvent.Notification) and age <= max_age_seconds:
      if summary := (ev.system_message or ev.message or "").strip():
        raw.append(DirectorEvent(kind="notif", text=summary, timestamp=ev.timestamp, message_id=ev.event_id, author=ev.author))

  # Deduplicate bot SendMessage + IRC echo against the last 6 BOT entries (regardless of chat velocity)
  deduped: list[DirectorEvent] = []
  recent_bots: deque[DirectorEvent] = deque(maxlen=6)
  for ev in raw:
    if ev.kind == "bot":
      ev_t = ev.text.strip()
      if any(
        abs((ev.timestamp - prev.timestamp).total_seconds()) <= 5.0
        and (ev_t in prev.text.strip() or prev.text.strip() in ev_t)
        for prev in recent_bots
      ):
        continue
      recent_bots.append(ev)
    deduped.append(ev)

  numbered: list[DirectorEvent] = []
  ref_map: dict[int, DirectorEvent] = {}
  next_ref = 1
  for ev in deduped[-max_items:]:
    if ev.kind in ("chat", "voice"):
      ev_ref = replace(ev, ref_id=next_ref)
      ref_map[next_ref] = ev_ref
      numbered.append(ev_ref)
      next_ref += 1
    else:
      numbered.append(ev)

  return numbered, ref_map, WindowStats(h180, h60, detect_social_wave(numbered, now))


def is_director_candidate_event(
  event: StreamEvent | None,
  bot_name: str = "isskkra",
  *,
  streamer_name: str | None = None,
) -> bool:
  if event is None or event.options.ai_generated:
    return False
  if isinstance(event, TranscriptionEvents.Turn):
    return bool((event.text or "").strip())
  if isinstance(event, TwitchEvent.Notification):
    return True
  if isinstance(event, TwitchEvent.Message):
    a_low = event.author.lower()
    if a_low == bot_name.lower() or is_service_bot(event.author) or is_command_message(event.message):
      return False
    # Channel-owner chat messages during live streams are overwhelmingly Streamer.bot easter eggs/alerts;
    # the streamer addresses Iskra via voice ([VOICE streamer]).
    if streamer_name and a_low == streamer_name.strip().lstrip("@").lower():
      return False
    return True
  return False


def classify_event_trigger(
  event: StreamEvent | None,
  recent_events: list[DirectorEvent],
  now: datetime,
  *,
  bot_name: str = "isskkra",
  streamer_name: str | None = None,
  match_regex: str | None = None,
  channel_emotes: list[str] | set[str] | None = None,
  dialogue_window_seconds: int = 60,
) -> Literal["high", "normal", "ignore"]:
  if not is_director_candidate_event(event, bot_name=bot_name, streamer_name=streamer_name):
    return "ignore"
  if isinstance(event, TranscriptionEvents.Turn):
    return "high" if mentions_bot(event.text or "", match_regex) else "normal"
  if isinstance(event, TwitchEvent.Notification):
    return "normal"
  assert isinstance(event, TwitchEvent.Message)

  bot_low, a_low = bot_name.lower(), event.author.lower()
  is_bare = is_bare_emote_or_reaction(event.message, channel_emotes)
  if mentions_bot(event.message, match_regex):
    return "ignore" if is_bare else "high"
  if event.replies_to and event.replies_to.author:
    if event.replies_to.author.lower() == bot_low:
      return "ignore" if is_bare else "high"
    return "normal"
  if is_bare:
    return "normal"
  for ev in reversed(recent_events):
    if (now - ev.timestamp).total_seconds() > dialogue_window_seconds:
      break
    if ev.kind == "bot" and ev.reply_to_author and ev.reply_to_author.lower() == a_low:
      return "high"
  return "normal"


def format_director_input(
  events: list[DirectorEvent],
  now: datetime,
  *,
  bot_name: str = "isskkra",
  streamer_name: str | None = None,
  seconds_since_bot_spoke: float | None = None,
  share_of_voice: float = 0.0,
  chat_mode: str | None = None,
  human_msgs_60s: int = 0,
  wave: WaveSignal | None = None,
  focus_refs: set[int] | None = None,
) -> str:
  lines: list[str] = []
  if streamer_name:
    lines.append(f"Streamer: {streamer_name}")
  last_s = f"{int(round(seconds_since_bot_spoke))}s ago" if seconds_since_bot_spoke is not None else "never"
  pace = f"{chat_mode} ({human_msgs_60s} msgs/min)" if chat_mode else f"{human_msgs_60s} msgs/min"
  lines.append(f"Bot status: last_spoke={last_s} | share_of_voice={int(round(share_of_voice * 100))}% | Chat pace: {pace}")
  if wave is not None:
    root = f", root=#{wave.target_ref}" if wave.target_ref else ""
    lines.append(f"Detected wave: {wave.kind} ({len(wave.participants)} viewers: {', '.join(wave.participants[:4])}){root}")
  lines.extend(["", "Recent stream timeline (oldest -> newest):"])
  if not events:
    lines.append("(empty)")
    return "\n".join(lines)

  for ev in events:
    age = max(0, int(round((now - ev.timestamp).total_seconds())))
    if ev.kind == "voice":
      ref_prefix = f"#{ev.ref_id} " if ev.ref_id is not None else ""
      lines.append(f"[-{age}s] {ref_prefix}[VOICE streamer]: {ev.text}")
    elif ev.kind == "notif":
      lines.append(f"[-{age}s] [NOTIF]: {ev.text}")
    elif ev.kind == "bot":
      rep = f" -> @{ev.reply_to_author}" if ev.reply_to_author else ""
      lines.append(f"[-{age}s] {bot_name} [BOT]{rep}: {ev.text}")
    else:
      tags = [t for t in ("TTS->streamer" if ev.is_tts else None, "NEW" if focus_refs and ev.ref_id in focus_refs else None) if t]
      tag_str = f" [{' '.join(tags)}]" if tags else ""
      rep = f" -> @{ev.reply_to_author}" if ev.reply_to_author else ""
      lines.append(f"[-{age}s] #{ev.ref_id} {ev.author}{tag_str}{rep}: {ev.text}")
  return "\n".join(lines)


def resolve_director_decision(
  decision: DirectorDecision,
  ref_map: dict[int, DirectorEvent],
  now: datetime,
  *,
  events: list[DirectorEvent] | None = None,
  bot_name: str = "isskkra",
  streamer_name: str | None = None,
  match_regex: str | None = None,
  channel_emotes: list[str] | set[str] | None = None,
  max_high_age_seconds: int = 35,
  max_non_high_age_seconds: int = 18,
  wave: WaveSignal | None = None,
) -> ResolvedDirectorAction:
  """Deterministic post-validator over LLM DirectorDecision."""
  bot_low = bot_name.lower()

  def _pass(intent: ResolvedIntent = decision.intent, reason: str | None = None) -> ResolvedDirectorAction:
    return ResolvedDirectorAction("pass", "low", intent, override_reason=reason)

  if decision.intent in _PASS_INTENTS:
    return _pass(reason=f"pass_intent:{decision.intent}")

  is_direct_bot = decision.addressed_to == "bot" and decision.intent in _DIRECT_BOT_INTENTS
  if decision.action == "pass" and not is_direct_bot:
    return _pass()

  if decision.intent == "streamer_voice_to_bot":
    cand_v = ref_map.get(decision.target_ref) if decision.target_ref is not None else None
    voice_ev: DirectorEvent | None = (
      cand_v
      if cand_v is not None and cand_v.kind == "voice"
      and (now - cand_v.timestamp).total_seconds() <= max_non_high_age_seconds
      and mentions_bot(cand_v.text, match_regex)
      else None
    )
    if voice_ev is None and events is not None:
      voice_ev = next(
        (ev for ev in reversed(events)
         if ev.kind == "voice" and (now - ev.timestamp).total_seconds() <= max_non_high_age_seconds
         and mentions_bot(ev.text, match_regex)),
        None,
      )
    if voice_ev is None and (events is not None or decision.target_ref is not None):
      return _pass("routine_chatter", "unverified_voice_mention")
    return ResolvedDirectorAction("react_stream", "high", decision.intent, target_event=voice_ev)

  if is_direct_bot:
    cand = ref_map.get(decision.target_ref) if decision.target_ref is not None else None
    target = cand if cand is not None and cand.kind == "chat" else None
    if target is None and decision.action != "pass":
      target = next(
        (ref_map[r] for r in sorted(ref_map, reverse=True)
         if ref_map[r].kind == "chat"
         and (mentions_bot(ref_map[r].text, match_regex) or (ref_map[r].reply_to_author or "").lower() == bot_low)),
        None,
      )
    if target is None:
      return _pass(reason="missing_target_for_bot_reply")
    if streamer_name and (target.author or "").lower() == streamer_name.strip().lstrip("@").lower():
      return _pass("routine_chatter", "streamer_chat_bot_message")
    if decision.intent != "answer_to_bot_question" and is_bare_emote_or_reaction(target.text, channel_emotes):
      return _pass("short_reaction_or_closing", "bare_emote_or_reaction")
    if (now - target.timestamp).total_seconds() > max_high_age_seconds:
      return _pass(reason="stale_high_target")
    if events is not None:
      has_link = (
        mentions_bot(target.text, match_regex)
        or (target.reply_to_author or "").lower() == bot_low
        or bool(target.author and any(
          ev.kind == "bot" and ev.timestamp <= target.timestamp
          and (target.timestamp - ev.timestamp).total_seconds() <= 60
          and (ev.reply_to_author or "").lower() == target.author.lower()
          for ev in events
        ))
      )
      if not has_link:
        return _pass("routine_chatter", "unverified_direct_bot_link")
      if decision.intent == "answer_to_bot_question":
        if target.reply_to_author and target.reply_to_author.lower() != bot_low:
          return _pass("short_reaction_or_closing", "reply_not_to_bot")
        if target.reply_to_text and target.reply_to_text.strip():
          has_q = "?" in target.reply_to_text
        else:
          t_low = (target.author or "").lower()
          prev_bot = next(
            (ev for ev in reversed(events)
             if ev.kind == "bot" and ev.timestamp <= target.timestamp
             and (not ev.reply_to_author or ev.reply_to_author.lower() == t_low)),
            None,
          )
          has_q = bool(prev_bot and "?" in prev_bot.text)
        if not has_q:
          return _pass("short_reaction_or_closing", "no_bot_question_found")
    override = "promoted_direct_bot_intent" if decision.action == "pass" else None
    return ResolvedDirectorAction("reply_viewer", "high", decision.intent, target, override_reason=override)

  if decision.intent not in _PROACTIVE_INTENTS:
    return _pass(reason=f"disallowed_non_bot_intent:{decision.intent}")

  if decision.action == "join_wave" or decision.intent == "greeting_or_farewell_wave":
    if wave is None:
      return _pass("routine_chatter", "no_verified_wave")
    # Always prefer the verified wave root over an arbitrary LLM ref
    cand_w = ref_map.get(wave.target_ref or -1)
    target = cand_w if cand_w is not None and cand_w.kind == "chat" else None
    if target is not None and (now - target.timestamp).total_seconds() > max_non_high_age_seconds + 10:
      return _pass("greeting_or_farewell_wave", "stale_wave")
    return ResolvedDirectorAction("join_wave", "low", "greeting_or_farewell_wave", target, wave=wave)

  if decision.action == "reply_viewer" or decision.intent == "unanswered_chat_question":
    cand_r = ref_map.get(decision.target_ref) if decision.target_ref is not None else None
    target = cand_r if cand_r is not None and cand_r.kind == "chat" else None
    if target is None:
      return _pass(reason="invalid_target_ref")
    age = (now - target.timestamp).total_seconds()
    if age > max_non_high_age_seconds:
      return _pass(reason=f"stale_target ({age:.0f}s > {max_non_high_age_seconds}s)")
    if target.is_tts and not mentions_bot(target.text, match_regex):
      return _pass(reason="tts_for_streamer")
    if target.reply_to_author and target.reply_to_author.lower() != bot_low and not mentions_bot(target.text, match_regex):
      return _pass(reason="viewer_to_viewer_reply")
    urg: Urgency = "medium" if decision.intent in ("unanswered_chat_question", "funny_or_notable_moment") else "low"
    return ResolvedDirectorAction("reply_viewer", urg, decision.intent, target)

  # react_stream: bind to exact referenced (or freshest matching) voice event for dedup & quoting
  stream_ev: DirectorEvent | None = None
  if decision.intent == "streamer_question_to_chat":
    cand_q = ref_map.get(decision.target_ref) if decision.target_ref is not None else None
    if (
      cand_q is not None and cand_q.kind == "voice"
      and (now - cand_q.timestamp).total_seconds() <= max_non_high_age_seconds
      and "?" in cand_q.text
    ):
      stream_ev = cand_q
    elif events is not None:
      stream_ev = next(
        (ev for ev in reversed(events)
         if ev.kind == "voice" and (now - ev.timestamp).total_seconds() <= max_non_high_age_seconds
         and "?" in ev.text),
        None,
      )
    if stream_ev is None and (events is not None or decision.target_ref is not None):
      return _pass("routine_chatter", "stale_or_missing_voice")
  elif decision.intent == "funny_or_notable_moment" and events is not None:
    # Require a real [NOTIF] (raid/milestone) or 2+ distinct viewers repeating a meme/chant in the last 18s
    has_recent_notif = any(
      ev.kind == "notif" and (now - ev.timestamp).total_seconds() <= max_non_high_age_seconds
      for ev in events
    )
    if not has_recent_notif:
      recent_chats = [
        ev for ev in events
        if ev.kind == "chat" and ev.author and (now - ev.timestamp).total_seconds() <= max_non_high_age_seconds
      ]
      # Check if 2+ distinct viewers share a notable non-trivial token (raid chant / mass hype)
      tok_authors: dict[str, set[str]] = {}
      for ev in recent_chats:
        for w in {m.lower() for m in _WORD_RE.findall(ev.text or "")} - _STOPWORDS:
          tok_authors.setdefault(w, set()).add(ev.author.lower())
      has_chant = any(len(auths) >= 2 for auths in tok_authors.values())
      if not has_chant:
        return _pass("routine_chatter", "no_notable_moment_or_chant")
  urg = "medium" if decision.intent == "streamer_question_to_chat" else "low"
  return ResolvedDirectorAction("react_stream", urg, decision.intent, target_event=stream_ev)


def is_question_already_answered(
  resolved: ResolvedDirectorAction,
  event_queue: EventQueue,
  now: datetime,
  *,
  bot_name: str = "isskkra",
) -> tuple[bool, str | None]:
  target = resolved.target_event
  if target is None or not target.author:
    return True, "missing_target"
  q_low, bot_low = target.author.lower(), bot_name.lower()
  q_kw = {w.lower().replace("ё", "е") for w in _WORD_RE.findall(target.text or "")} - _STOPWORDS

  for ev in list(event_queue):
    if ev.timestamp <= target.timestamp or ev.timestamp > now:
      continue
    if isinstance(ev, TwitchEvent.SendMessage):
      return True, "bot_already_spoke"
    if isinstance(ev, TwitchEvent.Message):
      a_low = ev.author.lower()
      if a_low == bot_low or ev.options.ai_generated:
        return True, "bot_already_spoke"
      if a_low == q_low or is_service_bot(ev.author):
        continue
      if target.message_id and ev.replies_to_id == target.message_id:
        return True, f"replied_by:{ev.author}"
      if ev.replies_to and ev.replies_to.author.lower() == q_low:
        return True, f"replied_to_author_by:{ev.author}"
      if f"@{q_low}" in ev.message.lower():
        return True, f"mentioned_by:{ev.author}"
      if q_kw and not ev.message.strip().endswith("?"):
        ev_kw = {w.lower().replace("ё", "е") for w in _WORD_RE.findall(ev.message or "")} - _STOPWORDS
        if len(q_kw & ev_kw) >= 2:
          return True, f"topical_chat_answer_by:{ev.author}"
    elif isinstance(ev, TranscriptionEvents.Turn) and q_kw and ev.text:
      ev_kw = {w.lower().replace("ё", "е") for w in _WORD_RE.findall(ev.text or "")} - _STOPWORDS
      if len(q_kw & ev_kw) >= 2:
        return True, "answered_by_streamer_voice"
  return False, None


def collect_channel_emotes(event_queue: EventQueue) -> list[str]:
  twitch_em: list[str] = []
  svntv_em: list[str] = []
  for ev in list(event_queue):
    if isinstance(ev, TwitchEvent.TwitchEmoteUpdate):
      twitch_em = list(ev.emotes)
    elif isinstance(ev, TwitchEvent.SvnTvEmoteUpdate):
      svntv_em = list(ev.emotes)
  return list(dict.fromkeys([*twitch_em, *svntv_em]))


class FastWaveResponder:
  """Lightweight, anti-repeat micro-responder for social greeting/farewell waves (skips response LLM)."""

  def __init__(self, rng: random.Random | None = None):
    self._rng = rng or random.Random()
    self._recent: deque[str] = deque(maxlen=6)

  def _pick_emote(self, emotes: list[str], subs: tuple[str, ...], exact: frozenset[str]) -> str | None:
    matches = [em for em in emotes if em.lower() in exact or any(h in em.lower() for h in subs)]
    if not matches:
      return None
    fresh = [m for m in matches if all(m not in prev for prev in self._recent)]
    return self._rng.choice(fresh or matches)

  def generate(self, wave_kind: Literal["greeting", "farewell"], channel_emotes: list[str]) -> str:
    if wave_kind == "greeting":
      em = self._pick_emote(channel_emotes, _GREET_SUBS, _GREET_EXACT)
      cands = [em, f"приветик {em}", f"ку {em}", f"привет) {em}", f"здарова {em}"] if em else ["приветик", "ку", "здарова", "привет)", "хай"]
    else:
      em = self._pick_emote(channel_emotes, _BYE_SUBS, _BYE_EXACT)
      cands = [f"бб {em}", f"bb {em}", f"сладких снов {em}", f"споки {em}", "бб"] if em else ["бб", "bb", "сладких снов)", "споки)", "бб, до следующего"]
    choice = self._rng.choice([c for c in cands if c not in self._recent] or cands)
    self._recent.append(choice)
    return choice


def is_action_still_fresh(
  resolved: ResolvedDirectorAction,
  now: datetime,
  *,
  max_high_age_seconds: int = 35,
  max_non_high_age_seconds: int = 22,
) -> bool:
  if resolved.target_event is None:
    return True
  limit = max_high_age_seconds if resolved.urgency == "high" else max_non_high_age_seconds
  return (now - resolved.target_event.timestamp).total_seconds() <= limit


_REPLY_INTENT_HINTS: dict[str, str] = {
  "direct_question_or_topic": "They addressed you directly.",
  "direct_banter_or_farewell": "They are bantering with you or saying goodbye to you.",
  "answer_to_bot_question": "They answered your previous question.",
  "unanswered_chat_question": "They asked an open question to chat and nobody answered yet — drop a brief, in-character answer.",
  "funny_or_notable_moment": "React in character as a regular in chat.",
  "spam_brushoff": (
    "This viewer keeps nagging/spamming you for replies. "
    "Shut them down ONCE with a sharp, biting, deadpan Runet/imageboard roast (3-10 words max) so they back off."
  ),
}


def build_response_instruction(
  resolved: ResolvedDirectorAction,
  now: datetime,
  *,
  streamer_name: str | None = None,
  chat_mode: str | None = None,
) -> str:
  now_str = now.strftime("%H:%M:%S")
  pace = (
    "\nChat is moving fast (HYPE): keep it ultra-short (1-5 words or 1 emote)." if chat_mode == "HYPE"
    else "\nChat is quiet: keep it brief and unforced." if chat_mode == "LURKING"
    else ""
  )
  single = "Send AT MOST ONE message via send_event. Do NOT comment on older topics from earlier in the session."

  if resolved.action == "reply_viewer" and resolved.target_event is not None:
    t = resolved.target_event
    age_s = max(0, int(round((now - t.timestamp).total_seconds())))
    hint = _REPLY_INTENT_HINTS.get(resolved.intent, "Reply in character.")
    return (
      f"Current time: {now_str}.\n{hint}\n"
      f"Reply directly to this Twitch chat message from {t.author} ({age_s}s ago, id={t.message_id!r}): {t.text!r}\n"
      f"Pass replies_to_id={t.message_id!r} in send_event (unless they explicitly asked you to post without replying). "
      f"Do not start with @{t.author}. Do not use '!!!'.\n{single}{pace}"
    )

  if resolved.action == "join_wave":
    wkind = resolved.wave.kind if resolved.wave else "greeting"
    tpart = (
      f"You may pass replies_to_id={resolved.target_event.message_id!r} (to {resolved.target_event.author}) or omit it. "
      if resolved.target_event and resolved.target_event.message_id
      else ""
    )
    return (
      f"Current time: {now_str}.\nChat is doing a {wkind} wave right now. "
      f"Join in with ONE ultra-short natural Twitch {wkind} (1-3 words and/or 1 fitting emote).\n"
      f"{tpart}Do not use '!!!'.\n{single}{pace}"
    )

  if resolved.intent == "streamer_voice_to_bot":
    v_ev = resolved.target_event
    if v_ev is not None and v_ev.kind == "voice":
      age_s = max(0, int(round((now - v_ev.timestamp).total_seconds())))
      return (
        f"Current time: {now_str}.\n{streamer_name or 'The streamer'} just addressed YOU by voice ({age_s}s ago): {v_ev.text!r}\n"
        f"Respond directly to that exact remark.\n"
        f"Omit replies_to_id. Do not use '!!!' unless explicitly asked.\n{single}{pace}"
      )
    return (
      f"Current time: {now_str}.\n{streamer_name or 'The streamer'} just addressed YOU by voice on stream! "
      f"Respond directly to what they just said in the newest voice transcription.\n"
      f"Omit replies_to_id. Do not use '!!!' unless explicitly asked.\n{single}{pace}"
    )

  if resolved.intent == "streamer_question_to_chat" and resolved.target_event is not None and resolved.target_event.kind == "voice":
    v_ev = resolved.target_event
    age_s = max(0, int(round((now - v_ev.timestamp).total_seconds())))
    return (
      f"Current time: {now_str}.\n{streamer_name or 'The streamer'} just asked chat by voice ({age_s}s ago): {v_ev.text!r}\n"
      f"Drop ONE short, natural Twitch chatter answer to that exact question. Omit replies_to_id. Do not use '!!!'.\n"
      f"If nothing worth saying, stay silent and do not call send_event.\n{single}{pace}"
    )

  return (
    f"Current time: {now_str}.\nReact ONLY to the very latest stream moment (last 5-12s of streamer speech/event) — "
    f"never dig up older messages from 20+ seconds ago.\n"
    f"Write ONE short, natural Twitch chatter remark. Omit replies_to_id. Do not use '!!!'.\n"
    f"If nothing fresh is actually worth saying, stay silent and do not call send_event.\n{single}{pace}"
  )
