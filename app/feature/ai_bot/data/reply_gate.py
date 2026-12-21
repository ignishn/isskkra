import re
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from pydantic import BaseModel

from app.core.model import EventQueue, TwitchEvent

BOT_MENTION_RE = re.compile(
  r"(?:^|[\s,.:;!?()\"'«»\-])@?(?:isskkra|искр[аеуоыи]|искорк[аеуоыи])(?:$|[\s,.:;!?()\"'«»\-])",
  re.IGNORECASE,
)


class ReplyGateDecision(BaseModel):
  target: Literal["bot", "streamer", "other_viewer", "general_chat"]
  message_kind: Literal[
    "question_or_topic",
    "banter_or_comment",
    "answer_to_bot_question",
    "short_reaction_or_closing",
    "spam_repeat",
    "third_person_about_bot",
  ]

  def should_reply(self) -> bool:
    return self.target == "bot" and self.message_kind in (
      "question_or_topic",
      "banter_or_comment",
      "answer_to_bot_question",
    )


@dataclass(frozen=True)
class GateChatMessage:
  author: str
  text: str
  timestamp: datetime
  is_bot: bool = False
  reply_to_author: str | None = None
  reply_to_text: str | None = None


def check_rate_limit(
  bot_reply_timestamps: list[datetime],
  now: datetime,
  min_gap_seconds: int = 5,
  max_in_30s: int = 2,
  max_in_60s: int = 3,
) -> str | None:
  deltas = [
    max(0.0, (now - ts).total_seconds())
    for ts in bot_reply_timestamps
    if ts <= now
  ]
  if not deltas:
    return None
  last_s = min(deltas)
  if last_s < min_gap_seconds:
    return f"min_gap ({last_s:.1f}s < {min_gap_seconds}s)"
  in_30s = sum(1 for d in deltas if d <= 30)
  if in_30s >= max_in_30s:
    return f"max_in_30s ({in_30s} >= {max_in_30s})"
  in_60s = sum(1 for d in deltas if d <= 60)
  if in_60s >= max_in_60s:
    return f"max_in_60s ({in_60s} >= {max_in_60s})"
  return None


def is_gate_candidate(
  recent_messages: list[GateChatMessage],
  current_message: GateChatMessage,
  now: datetime,
  bot_name: str = "isskkra",
  match_regex: str | None = None,
  dialogue_window_seconds: int = 60,
) -> bool:
  bot_lower = bot_name.lower()
  if current_message.author.lower() == bot_lower:
    return False

  if BOT_MENTION_RE.search(current_message.text):
    return True
  if match_regex and re.search(match_regex, current_message.text, re.IGNORECASE):
    return True

  if (
    current_message.reply_to_author is not None
    and current_message.reply_to_author.lower() == bot_lower
  ):
    return True

  # If replying explicitly to someone else (without mentioning bot), skip
  if current_message.reply_to_author is not None:
    return False

  # Allow natural follow-up without @mention if the bot recently replied to this author
  author_lower = current_message.author.lower()
  for msg in reversed(recent_messages):
    delta = (now - msg.timestamp).total_seconds()
    if delta > dialogue_window_seconds:
      break
    if msg.is_bot and msg.reply_to_author and msg.reply_to_author.lower() == author_lower:
      return True

  return False


def format_reply_gate_input(
  recent_messages: list[GateChatMessage],
  current_message: GateChatMessage,
  now: datetime,
  bot_reply_timestamps: list[datetime],
  bot_name: str = "isskkra",
  streamer_name: str | None = None,
  max_history: int = 8,
) -> str:
  history = recent_messages[-max_history:]
  lines: list[str] = []
  if streamer_name:
    lines.append(f"Streamer on this channel: {streamer_name}")
  lines.append("Chat history:")
  if not history:
    lines.append("(empty)")
  else:
    for msg in history:
      delta = max(0, int((now - msg.timestamp).total_seconds()))
      role_tag = " [BOT]" if msg.is_bot else ""
      reply_tag = f" -> @{msg.reply_to_author}" if msg.reply_to_author else ""
      lines.append(f"[-{delta}s] {msg.author}{role_tag}{reply_tag}: {msg.text}")

  recent_bot_deltas = [
    max(0, int((now - ts).total_seconds()))
    for ts in bot_reply_timestamps
    if ts <= now
  ]
  last_reply_s = min(recent_bot_deltas) if recent_bot_deltas else None
  reply_tag = (
    f" -> @{current_message.reply_to_author}"
    if current_message.reply_to_author
    else ""
  )

  lines.extend([
    "",
    f"Seconds since isskkra last spoke: {last_reply_s if last_reply_s is not None else 'never'}",
  ])
  if current_message.reply_to_author and current_message.reply_to_text:
    lines.append(
      f"Replying to {current_message.reply_to_author}: {current_message.reply_to_text}"
    )
  lines.append(
    f"New message: {current_message.author}{reply_tag}: {current_message.text}"
  )
  return "\n".join(lines)


def extract_gate_context(
  event_queue: EventQueue,
  current_event: TwitchEvent.Message,
  bot_name: str = "isskkra",
) -> tuple[list[GateChatMessage], GateChatMessage]:
  id_to_author: dict[str, str] = {}
  messages: list[GateChatMessage] = []

  for ev in list(event_queue):
    if isinstance(ev, TwitchEvent.Message):
      if ev.id:
        id_to_author[ev.id] = ev.author
      if ev.event_id == current_event.event_id:
        continue
      reply_author = ev.replies_to.author if ev.replies_to else None
      if reply_author is None and ev.replies_to_id:
        reply_author = id_to_author.get(ev.replies_to_id)
      messages.append(
        GateChatMessage(
          author=ev.author,
          text=ev.message,
          timestamp=ev.timestamp,
          is_bot=ev.author.lower() == bot_name.lower(),
          reply_to_author=reply_author,
        )
      )
    elif isinstance(ev, TwitchEvent.SendMessage):
      reply_author = id_to_author.get(ev.replies_to_id) if ev.replies_to_id else None
      messages.append(
        GateChatMessage(
          author=bot_name,
          text=ev.message,
          timestamp=ev.timestamp,
          is_bot=True,
          reply_to_author=reply_author,
        )
      )

  reply_to_author = current_event.replies_to.author if current_event.replies_to else None
  reply_to_text = current_event.replies_to.message if current_event.replies_to else None
  if reply_to_author is None and current_event.replies_to_id:
    reply_to_author = id_to_author.get(current_event.replies_to_id)

  current_msg = GateChatMessage(
    author=current_event.author,
    text=current_event.message,
    timestamp=current_event.timestamp,
    is_bot=current_event.author.lower() == bot_name.lower(),
    reply_to_author=reply_to_author,
    reply_to_text=reply_to_text,
  )
  return messages, current_msg


def build_gate_input_from_queue(
  event_queue: EventQueue,
  current_event: TwitchEvent.Message,
  bot_reply_timestamps: list[datetime],
  bot_name: str = "isskkra",
  streamer_name: str | None = None,
  max_history: int = 8,
) -> str:
  messages, current_msg = extract_gate_context(
    event_queue=event_queue,
    current_event=current_event,
    bot_name=bot_name,
  )
  return format_reply_gate_input(
    recent_messages=messages,
    current_message=current_msg,
    now=current_event.timestamp,
    bot_reply_timestamps=bot_reply_timestamps,
    bot_name=bot_name,
    streamer_name=streamer_name,
    max_history=max_history,
  )
