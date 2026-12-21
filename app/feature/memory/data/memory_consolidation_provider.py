import asyncio
import re
import time
from datetime import datetime
from typing import Any, override

from loguru import logger

from app.core.domain import EventProvider
from app.core.model import EventBus, StreamContext, StreamEvent, TwitchEvent
from app.feature.ai_bot.model import AiBotRequest
from app.feature.compact.domain import CompactionEvent
from app.feature.extract.data.audio_segments_provider import sanitize_transcript
from app.feature.memory.data.sqlite_memory_store import EntityRow, FactRow, SqliteMemoryStore
from app.feature.memory.model import ConsolidationPatch, ReflectionPatch
from app.feature.transcribe.model import TranscriptionEvents

_SERVICE_BOTS = frozenset({
  "nightbot", "streamelements", "moobot", "fossabot", "wizebot",
  "streamlabs", "jeetbot", "soundalerts", "kofistreambot", "sery_bot", "commanderroot",
})
_LOW_SIGNAL_RE = re.compile(
  r"^(?:[!./]\w+.*|[\s\W_]+|(?:а?ха+х?|хе+х?|ке+к+|ло+л+|лу+л+|о+р+|п+л+ю+с+|\+{1,5}|-{1,5}|"
  r"f|gg|wp|gl|hf|rip|omg|wtf|ok|ок|да|нет|ага|угу|спс|ку|прив|привет|пока|bb|бб|\d+)[!?.)]*)$",
  re.IGNORECASE,
)
_STT_FILLER_RE = re.compile(
  r"\b(?:типа|короче|ну вот|как бы|в общем|собственно|понятно|ладно|блин|давайте)\b",
  re.IGNORECASE,
)


def _clean_stt(text: str) -> str:
  base = sanitize_transcript(text)
  if not base:
    return ""
  cleaned = re.sub(r"\s+", " ", _STT_FILLER_RE.sub(" ", base)).strip(" ,.-")
  return cleaned if len(cleaned) >= 12 and len(cleaned.split()) >= 3 else ""


def format_events_for_memory(
  events: list[StreamEvent],
  voice_merge_window_seconds: float = 25.0,
  max_voice_block_chars: int = 360,
) -> tuple[str, list[str]]:
  lines: list[str] = []
  participants: list[str] = []
  seen_texts: dict[str, int] = {}
  v_ts: datetime | None = None
  v_speaker: str | None = None
  v_parts: list[str] = []

  def flush_voice() -> None:
    nonlocal v_ts, v_speaker, v_parts
    if v_parts and v_ts is not None:
      merged = " ".join(v_parts).strip()
      if len(merged) > max_voice_block_chars:
        merged = merged[:max_voice_block_chars].rsplit(" ", 1)[0] + "..."
      lines.append(f"[{v_ts.strftime('%H:%M:%S')}] {v_speaker} [STT]: {merged}")
    v_ts, v_speaker, v_parts = None, None, []

  def add_participant(name: str | None) -> None:
    if not name:
      return
    clean = name.strip().lstrip("@")
    low = clean.lower()
    if clean and low != "isskkra" and low not in _SERVICE_BOTS and all(p.lower() != low for p in participants):
      participants.append(clean)

  for ev in events:
    ts = ev.timestamp.strftime("%H:%M:%S")
    msg = ev.as_message()
    if msg is not None and not ev.options.ai_generated:
      if msg.author.strip().lower() in _SERVICE_BOTS:
        continue
      text = re.sub(r"\s+", " ", msg.message).strip()
      if not text or _LOW_SIGNAL_RE.match(text):
        continue
      norm = text.lower()
      seen_texts[norm] = seen_texts.get(norm, 0) + 1
      if seen_texts[norm] > 2:
        continue
      flush_voice()
      add_participant(msg.author)
      tts_tag = " [TTS]" if text.startswith("!!!") else ""
      body = text.lstrip("!").strip() if tts_tag else text
      replies_to = getattr(ev, "replies_to", None)
      reply_tag = f" (reply to @{replies_to.author})" if replies_to and getattr(replies_to, "author", None) else ""
      lines.append(f"[{ts}] {msg.author}{tts_tag}{reply_tag}: {body}")
    elif isinstance(ev, TwitchEvent.SendMessage) and (text := re.sub(r"\s+", " ", ev.message).strip()):
      flush_voice()
      lines.append(f"[{ts}] isskkra (bot): {text}")
    elif isinstance(ev, TranscriptionEvents.Turn):
      cleaned = _clean_stt(ev.text)
      if not cleaned:
        continue
      speaker = f"STREAM_AUDIO ({ev.speaker})" if ev.speaker else "STREAM_AUDIO"
      if (
        v_ts is not None
        and v_speaker == speaker
        and (ev.timestamp - v_ts).total_seconds() <= voice_merge_window_seconds
        and sum(len(p) for p in v_parts) + len(cleaned) <= max_voice_block_chars
      ):
        v_parts.append(cleaned)
      else:
        flush_voice()
        v_ts, v_speaker, v_parts = ev.timestamp, speaker, [cleaned]
    elif isinstance(ev, TwitchEvent.StreamInfo):
      flush_voice()
      lines.append(f"[{ts}] Stream info: title={ev.title!r}, category={ev.category!r}")

  flush_voice()
  return "\n".join(lines), participants


def format_existing_memory_context(
  entities_with_facts: list[tuple[EntityRow, list[FactRow]]],
) -> str:
  if not entities_with_facts:
    return "(no existing profiles or facts yet)"
  lines: list[str] = []
  for ent, facts in entities_with_facts:
    lines.append(f"Entity [{ent.entity_type}] {ent.display_name} (seen {ent.interaction_count}x):")
    if ent.summary:
      lines.append(f"  Summary: {ent.summary}")
    for f in facts:
      q = f' | quote="{f.quote}"' if f.quote else ""
      lines.append(f"  - id={f.id} [{f.kind}, imp={f.importance}, {f.valid_from.strftime('%Y-%m-%d')}]: {f.content}{q}")
    if not facts:
      lines.append("  (no facts)")
  return "\n".join(lines)


class MemoryConsolidationProvider(EventProvider):
  """Background Observer + Reflector that consolidates chat into SQLite memory."""

  def __init__(self) -> None:
    self._loop: asyncio.AbstractEventLoop | None = None
    self._lock: asyncio.Lock | None = None
    self._tasks: set[asyncio.Task[Any]] = set()
    self._buffer: list[StreamEvent] = []
    self._stream_offline = False
    self._last_activity_mono = 0.0
    self._last_consolidated_mono = 0.0
    self._episodes_since_reflection = 0

  def _get_lock(self) -> asyncio.Lock:
    if self._lock is None:
      self._lock = asyncio.Lock()
    return self._lock

  def _spawn_task(self, coro) -> asyncio.Task[Any]:
    task = asyncio.create_task(coro)
    self._tasks.add(task)
    task.add_done_callback(self._tasks.discard)
    return task

  def _schedule_event(self, bus: EventBus, ctx: StreamContext) -> None:
    if self._loop is not None:
      if self._loop.is_closed():
        return
      try:
        running = asyncio.get_running_loop()
      except RuntimeError:
        running = None
      if running is not self._loop:
        self._loop.call_soon_threadsafe(lambda: self._spawn_task(self._on_event_safe(bus, ctx)))
        return
    self._spawn_task(self._on_event_safe(bus, ctx))

  @override
  async def run(self, bus: EventBus):
    self._loop = asyncio.get_running_loop()
    self._lock = asyncio.Lock()
    sub = bus.subscription.subscribe(lambda ctx: self._schedule_event(bus, ctx))
    idle_task = asyncio.create_task(self._idle_loop(bus))
    try:
      await asyncio.Event().wait()
    finally:
      sub.dispose()
      idle_task.cancel()
      pending = list(self._tasks)
      for t in pending:
        t.cancel()
      await asyncio.gather(idle_task, *pending, return_exceptions=True)

  def _get_cfg(self, context: StreamContext):
    return getattr(context.config.providers, "memory_consolidator", None)

  def _is_relevant_event(self, event: StreamEvent | None) -> bool:
    if event is None:
      return False
    msg = event.as_message()
    if msg is not None and not event.options.ai_generated:
      return msg.author.strip().lower() not in _SERVICE_BOTS
    return isinstance(event, (TwitchEvent.SendMessage, TranscriptionEvents.Turn, TwitchEvent.StreamInfo))

  async def _on_event_safe(self, bus: EventBus, context: StreamContext) -> None:
    try:
      await self._on_event(bus, context)
    except Exception:
      logger.exception("Unhandled error in MemoryConsolidationProvider._on_event")

  async def _on_event(self, bus: EventBus, context: StreamContext) -> None:
    cfg = self._get_cfg(context)
    if (cfg is not None and not getattr(cfg, "enabled", True)) or context.event is None:
      return
    event = context.event
    batch_size = getattr(cfg, "batch_messages", 25)
    min_idle = getattr(cfg, "min_idle_messages", 6)
    should_flush = force_flush = trigger_reflection = False

    if self._is_relevant_event(event):
      self._buffer.append(event)
      self._last_activity_mono = time.monotonic()
      chat_count = sum(1 for e in self._buffer if e.as_message() is not None or isinstance(e, TwitchEvent.SendMessage))
      if self._stream_offline:
        should_flush = force_flush = True
      elif chat_count >= batch_size or len(self._buffer) >= batch_size * 3:
        should_flush = True
      store = getattr(getattr(context.config.modules, "memory", None), "impl", None)
      if isinstance(store, SqliteMemoryStore):
        try:
          await store.archive_event(context, event)
        except Exception:
          logger.exception("Failed to archive raw event to memory store")
    elif isinstance(event, CompactionEvent.CompactContext) and len(self._buffer) >= max(2, min_idle // 2):
      should_flush = True
    elif isinstance(event, TwitchEvent.Online):
      self._stream_offline = not event.is_online
      if self._stream_offline:
        should_flush = force_flush = trigger_reflection = True

    if should_flush:
      await self.consolidate_now(bus, force=force_flush)
    if trigger_reflection:
      await self.reflect_now(bus)

  async def _idle_loop(self, bus: EventBus) -> None:
    while True:
      await asyncio.sleep(15)
      try:
        cfg = self._get_cfg(bus.context)
        if cfg is not None and not getattr(cfg, "enabled", True):
          continue
        if (
          len(self._buffer) >= getattr(cfg, "min_idle_messages", 6)
          and self._last_activity_mono > 0
          and (time.monotonic() - self._last_activity_mono) >= getattr(cfg, "idle_seconds", 180)
        ):
          await self.consolidate_now(bus)
      except asyncio.CancelledError:
        raise
      except Exception:
        logger.exception("Error in MemoryConsolidationProvider idle loop")

  async def _run_llm(
    self, bus: EventBus, context: StreamContext, instructions: str, response_type: type
  ) -> Any:
    params = getattr(context.config.modules.ai_bot, "memory_consolidator", None)
    if params is None:
      return None
    res = await context.config.modules.ai_bot.impl.run(
      bus=bus, request=AiBotRequest(params=params, instructions=instructions, response_type=response_type)
    )
    return res.output if isinstance(res.output, response_type) else None

  async def _consolidate_one_batch(
    self, bus: EventBus, context: StreamContext, cfg: Any
  ) -> dict[str, int] | None:
    store = context.config.modules.memory.impl
    if not isinstance(store, SqliteMemoryStore) or not self._buffer:
      return None

    limit = max(getattr(cfg, "batch_messages", 25) * 3, 120)
    batch = self._buffer[:limit]
    del self._buffer[:limit]

    formatted, participants = format_events_for_memory(batch)
    if not formatted.strip():
      return {"episode_recorded": 0, "facts_added": 0, "facts_invalidated": 0, "profiles_updated": 0}

    started_at, ended_at = min(e.timestamp for e in batch), max(e.timestamp for e in batch)
    streamer = getattr(getattr(context.config.providers, "twitch", None), "sub", None) or context.config.channel or "channel"

    try:
      existing = format_existing_memory_context(
        await store.get_entities_with_facts(context, names=[streamer, *participants], include_channel=True)
      )
      instructions = (
        f"Channel / Streamer: {streamer}\nCurrent date/time: {ended_at.strftime('%Y-%m-%d %H:%M')}\n\n"
        f"=== Existing Memory ===\n{existing}\n\n=== New Conversation Batch ===\n{formatted}\n\n"
        "Extract ONLY durable, non-trivial facts, contradictions to invalidate, profile summary updates, and a concise episode summary."
      )
      patch = await self._run_llm(bus, context, instructions, ConsolidationPatch)
      if patch is None:
        self._buffer = batch + self._buffer
        return None
      stats = await store.apply_consolidation_patch(
        context, patch, participants=participants, started_at=started_at, ended_at=ended_at
      )
    except BaseException as exc:
      self._buffer = batch + self._buffer
      if not isinstance(exc, Exception):
        raise
      logger.exception("Memory consolidation failed; restoring batch for retry")
      return None

    self._last_consolidated_mono = time.monotonic()
    if stats.get("episode_recorded", 0):
      self._episodes_since_reflection += 1
    return stats

  async def consolidate_now(self, bus: EventBus, force: bool = False) -> dict[str, int] | None:
    lock = self._get_lock()
    if not force and lock.locked():
      return None
    async with lock:
      context = bus.context
      cfg = self._get_cfg(context)
      if (
        not force
        and self._last_consolidated_mono > 0
        and (time.monotonic() - self._last_consolidated_mono) < getattr(cfg, "cooldown_seconds", 30.0)
      ):
        return None
      totals: dict[str, int] | None = None
      while self._buffer:
        before = len(self._buffer)
        stats = await self._consolidate_one_batch(bus, context, cfg)
        if stats is None:
          break
        totals = dict(stats) if totals is None else {k: totals.get(k, 0) + v for k, v in stats.items()}
        if not force or len(self._buffer) >= before:
          break
      reflect_every = getattr(cfg, "reflect_every_n_episodes", 5)
      if not force and reflect_every > 0 and self._episodes_since_reflection >= reflect_every:
        self._episodes_since_reflection = 0
        self._spawn_task(self._reflect_safe(bus))
      return totals

  async def _reflect_safe(self, bus: EventBus) -> None:
    try:
      await self.reflect_now(bus)
    except Exception:
      logger.exception("Unhandled error during background memory reflection")

  async def reflect_now(self, bus: EventBus) -> dict[str, int] | None:
    async with self._get_lock():
      context = bus.context
      max_facts = getattr(self._get_cfg(context), "max_active_facts_per_entity", 12)
      store = context.config.modules.memory.impl
      if not isinstance(store, SqliteMemoryStore):
        return None
      self._episodes_since_reflection = 0
      candidates = await store.get_entities_for_reflection(context, max_facts=max_facts, limit=4)
      if not candidates:
        return None
      instructions = (
        f"Current date/time: {datetime.now().strftime('%Y-%m-%d %H:%M')}\n\n"
        f"REFLECTION PASS: entities exceeded {max_facts} active facts.\n"
        f"1. Invalidate duplicate/minor facts by exact id so each entity keeps AT MOST {max_facts} durable facts.\n"
        "2. Merge overlapping facts without inventing unsupported claims.\n"
        "3. Rewrite each entity's summary (1-3 sentences) grounded strictly in confirmed facts.\n\n"
        f"=== Entities to Reflect On ===\n{format_existing_memory_context(candidates)}"
      )
      patch = await self._run_llm(bus, context, instructions, ReflectionPatch)
      return await store.apply_reflection_patch(context, patch) if patch is not None else None
