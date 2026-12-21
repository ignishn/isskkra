import asyncio
from asyncio import Event
import time
from typing import Callable

from loguru import logger

from app.core.domain import EventProvider
from app.core.model import EventBus, StreamContext, StreamEvent, TwitchEvent
from app.feature.ai_bot.model import AiBotEvent, AiBotRequest
from app.feature.compact.domain import CompactionEvent
from app.feature.transcribe.model import TranscriptionEvents

_MAX_FRAMES_IN_COMPACTION = 15
_COMPACTION_COOLDOWN_SECONDS = 10.0


def format_events_for_compaction(
  events: list[StreamEvent],
  max_frames: int = _MAX_FRAMES_IN_COMPACTION,
) -> str:
  frame_indices = [
    idx
    for idx, event in enumerate(events)
    if isinstance(event, TwitchEvent.StreamFrameDescription)
  ]
  kept_frame_indices = set(frame_indices[-max_frames:]) if max_frames > 0 else set()

  lines: list[str] = []
  for idx, event in enumerate(events):
    ts = event.timestamp.strftime("%H:%M:%S")
    if isinstance(event, CompactionEvent.CompactContext):
      summary = event.summary.strip()
      if summary and not summary.lower().startswith(
        ("please provide the list of events", "i am ready. please provide")
      ):
        lines.append(f"[{ts}] Previous summary: {summary}")
    elif isinstance(event, TwitchEvent.Message):
      reply_note = ""
      if event.replies_to is not None:
        reply_note = f" (replying to {event.replies_to.author})"
      lines.append(f"[{ts}] Chat {event.author}{reply_note}: {event.message}")
    elif isinstance(event, TwitchEvent.SendMessage):
      lines.append(f"[{ts}] Bot isskkra: {event.message}")
    elif isinstance(event, TranscriptionEvents.Turn):
      lines.append(f"[{ts}] Streamer audio: {event.text}")
    elif isinstance(event, TwitchEvent.StreamFrameDescription):
      if idx in kept_frame_indices:
        lines.append(f"[{ts}] Video frame: {event.description}")
    elif isinstance(event, TwitchEvent.StreamInfo):
      lines.append(
        f"[{ts}] Stream info: title={event.title!r}, category={event.category!r}"
      )
    elif isinstance(event, TwitchEvent.Online):
      lines.append(
        f"[{ts}] Stream status: {'online' if event.is_online else 'offline'}"
      )
    elif isinstance(
      event,
      (
        AiBotEvent.AiTurn,
        TwitchEvent.TwitchEmoteUpdate,
        TwitchEvent.SvnTvEmoteUpdate,
        TwitchEvent.StreamFrame,
        TwitchEvent.StreamAudioFragment,
        TwitchEvent.StreamVideoFragment,
      ),
    ):
      continue

  return "\n".join(lines)


class CompactionProvider(EventProvider):
  def __init__(self, cooldown_seconds: float = _COMPACTION_COOLDOWN_SECONDS):
    self._lock = asyncio.Lock()
    self._cooldown_seconds = cooldown_seconds
    self._last_compacted_monotonic = 0.0

  async def run(self, bus: EventBus):
    sub = bus.subscription.subscribe(
      lambda c: asyncio.create_task(self._on_event(bus, c, bus.publish))
    )
    try:
      await Event().wait()
    finally:
      sub.dispose()

  async def _on_event(
    self, bus: EventBus, context: StreamContext, outgoing: Callable[[StreamEvent], None]
  ):
    if isinstance(context.event, CompactionEvent.CompactContext):
      return
    if self._lock.locked():
      return

    async with self._lock:
      now = time.monotonic()
      if (
        self._last_compacted_monotonic > 0
        and now - self._last_compacted_monotonic < self._cooldown_seconds
      ):
        return

      ai_bot = context.config.modules.ai_bot.impl
      max_events = context.config.providers.compacter.max_events
      events = list(bus.context.event_queue)
      last_compaction_index = 0
      for index in range(len(events) - 1, -1, -1):
        if isinstance(events[index], CompactionEvent.CompactContext):
          last_compaction_index = index
          break

      logger.debug(
        f"last compaction index: {last_compaction_index}, total events: {len(events)}"
      )
      if not (
        len(events) - last_compaction_index > max_events
        or len(events) > max_events
      ):
        return

      formatted = format_events_for_compaction(events)
      if not formatted:
        logger.warning("Compaction skipped: no summarizable events found")
        return

      logger.info(
        f"Running compaction on {len(events)} events ({len(formatted)} chars)"
      )
      response = await ai_bot.run(
        bus,
        AiBotRequest(
          params=context.config.modules.ai_bot.compaction,
          instructions=f"Events to summarize:\n\n{formatted}",
        ),
      )
      summary = (response.output or "").strip()
      if not summary:
        logger.warning("Compaction returned empty summary, skipping publish")
        return

      self._last_compacted_monotonic = time.monotonic()
      outgoing(CompactionEvent.CompactContext(summary=summary))
