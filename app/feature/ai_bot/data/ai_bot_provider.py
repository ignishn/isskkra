import asyncio
import random
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import override

from loguru import logger

from app.core.domain.provider import EventProvider
from app.core.model import EventBus, StreamContext, TwitchEvent
from app.feature.ai_bot.data.reply_gate import (
  ReplyGateDecision,
  check_rate_limit,
  extract_gate_context,
  format_reply_gate_input,
  is_gate_candidate,
)
from app.feature.ai_bot.model import AiBotRequest
from app.feature.transcribe.model.event import TranscriptionEvents


class AiBotProvider(EventProvider):
  @dataclass
  class AiBotProviderData:
    lock: asyncio.Lock
    last_used: datetime | None = None
    reply_timestamps: list[datetime] = field(default_factory=list)

  def __init__(self):
    self._spontaneous_reset = asyncio.Event()
    self._spontaneous_armed = False

  def _reset_spontaneous_timer(self) -> None:
    self._spontaneous_armed = False
    self._spontaneous_reset.set()

  @override
  async def run(self, bus: EventBus):
    self._spontaneous_reset.clear()
    self._spontaneous_armed = False
    sub = bus.subscription.subscribe(lambda c: asyncio.create_task(self._handle(bus, c)))
    spontaneous_task = asyncio.create_task(self._spontaneous_loop(bus))
    try:
      await asyncio.Event().wait()
    finally:
      spontaneous_task.cancel()
      sub.dispose()

  async def _spontaneous_loop(self, bus: EventBus):
    while True:
      cfg = bus.context.config.providers.ai_bot.spontaneous
      if not cfg.enabled:
        self._spontaneous_armed = False
        await asyncio.sleep(5)
        continue
      low = max(1, cfg.min_interval)
      high = max(low, cfg.max_interval)
      delay = random.uniform(low, high)
      logger.debug(f"Next spontaneous arm in {delay:.1f}s")
      try:
        await asyncio.wait_for(self._spontaneous_reset.wait(), timeout=delay)
        self._spontaneous_reset.clear()
        logger.debug("Spontaneous timer reset")
        continue
      except asyncio.TimeoutError:
        pass
      self._spontaneous_armed = True
      logger.debug("Spontaneous reply armed; waiting for next fresh event")
      await self._spontaneous_reset.wait()
      self._spontaneous_reset.clear()

  def _is_stream_online(self, context: StreamContext) -> bool:
    online_ev = context.event_queue.find_last(
      lambda e: isinstance(e, TwitchEvent.Online)
    )
    return isinstance(online_ev, TwitchEvent.Online) and online_ev.is_online

  def _count_new_activity_events(
    self, context: StreamContext, since: datetime | None
  ) -> int:
    count = 0
    for ev in list(context.event_queue):
      if since is not None and ev.timestamp <= since:
        continue
      if isinstance(ev, TwitchEvent.Message):
        if ev.author.lower() != "isskkra" and not ev.options.ai_generated:
          count += 1
      elif isinstance(
        ev,
        (
          TwitchEvent.StreamFrameDescription,
          TwitchEvent.StreamVideoDescription,
          TranscriptionEvents.Turn,
        ),
      ):
        count += 1
    return count

  async def _maybe_spontaneous_reply(self, bus: EventBus) -> bool:
    context = bus.context
    cfg = context.config.providers.ai_bot.spontaneous
    if not cfg.enabled:
      return False
    if cfg.only_when_online and not self._is_stream_online(context):
      logger.debug("Skipping spontaneous reply: stream is offline")
      return False

    async with bus.context.cache.get(
      AiBotProvider.AiBotProviderData,
      lambda: self._create_provider_data(context),
    ) as provider_data:
      lock = provider_data.lock
      if lock.locked():
        logger.debug("Skipping spontaneous reply: bot is busy")
        return False

      now = datetime.now()
      cutoff = now - timedelta(seconds=120)
      provider_data.reply_timestamps = [
        ts for ts in provider_data.reply_timestamps if ts >= cutoff
      ]

      min_wait = max(cfg.min_interval, context.config.providers.ai_bot.cooldown)
      if provider_data.last_used is not None:
        elapsed = (now - provider_data.last_used).total_seconds()
        if elapsed < min_wait:
          logger.debug(
            f"Skipping spontaneous reply: last spoke {elapsed:.1f}s ago (< {min_wait}s)"
          )
          return False

      rl_reason = check_rate_limit(provider_data.reply_timestamps, now)
      if rl_reason is not None:
        logger.debug(f"Skipping spontaneous reply: rate-limited ({rl_reason})")
        return False

      new_events = self._count_new_activity_events(context, provider_data.last_used)
      if new_events < cfg.min_new_events:
        logger.debug(
          f"Skipping spontaneous reply: only {new_events} new events (< {cfg.min_new_events})"
        )
        return False

      provider_data.last_used = now
      provider_data.reply_timestamps.append(now)
      self._spontaneous_armed = False

    logger.info(f"Triggering spontaneous reply ({new_events} new events)")
    bot = context.config.modules.ai_bot.impl
    try:
      async with lock:
        await bot.run(
          bus=bus,
          request=AiBotRequest(
            params=context.config.modules.ai_bot.response,
            instructions=cfg.instruction,
          ),
        )
    finally:
      self._reset_spontaneous_timer()
    return True

  def _is_spontaneous_trigger_event(self, event) -> bool:
    if event is None or event.options.ai_generated:
      return False
    if isinstance(event, TranscriptionEvents.Turn):
      return True
    if isinstance(event, TwitchEvent.Message):
      return event.author.lower() != "isskkra"
    return False

  async def _handle(self, bus: EventBus, context: StreamContext):
    logger.info(f"Handling message: {context.event}")
    replied = await self._handle_message(bus, context)
    if (
      not replied
      and self._spontaneous_armed
      and self._is_spontaneous_trigger_event(context.event)
    ):
      try:
        await self._maybe_spontaneous_reply(bus)
      except Exception:
        logger.exception("Error triggering armed spontaneous reply")

  async def _handle_message(self, bus: EventBus, context: StreamContext) -> bool:
    event = context.event
    if event is None or not isinstance(event, TwitchEvent.Message):
      return False
    if event.options.ai_generated:
      return False
    if event.author.lower() == "isskkra":
      return False

    recent_messages, current_msg = extract_gate_context(
      event_queue=context.event_queue,
      current_event=event,
    )
    if not is_gate_candidate(
      recent_messages=recent_messages,
      current_message=current_msg,
      now=event.timestamp,
      match_regex=context.config.providers.ai_bot.match_regex,
    ):
      return False

    async with bus.context.cache.get(
      AiBotProvider.AiBotProviderData,
      lambda: self._create_provider_data(context),
    ) as provider_data:
      lock = provider_data.lock
      if lock.locked():
        logger.debug("Skipping message: bot is currently generating a reply")
        return False

      now = datetime.now()
      cutoff = now - timedelta(seconds=120)
      provider_data.reply_timestamps = [
        ts for ts in provider_data.reply_timestamps if ts >= cutoff
      ]

      cooldown = context.config.providers.ai_bot.cooldown
      if cooldown > 0 and provider_data.last_used is not None:
        if (now - provider_data.last_used).total_seconds() < cooldown:
          return False

      rl_reason = check_rate_limit(provider_data.reply_timestamps, now)
      if rl_reason is not None:
        logger.info(f"Reply gate rate-limited: {rl_reason}")
        return False

      reply_timestamps_snapshot = list(provider_data.reply_timestamps)

    should_reply = await self._detect_message_to_reply(
      bus, recent_messages, current_msg, reply_timestamps_snapshot
    )
    if not should_reply:
      return False

    bot = context.config.modules.ai_bot.impl
    async with bus.context.cache.get(
      AiBotProvider.AiBotProviderData,
      lambda: self._create_provider_data(context),
    ) as provider_data:
      lock = provider_data.lock
      if lock.locked():
        logger.debug("Skipping message after gate: bot became busy")
        return False

      now = datetime.now()
      cooldown = context.config.providers.ai_bot.cooldown
      if cooldown > 0 and provider_data.last_used is not None:
        if (now - provider_data.last_used).total_seconds() < cooldown:
          logger.info("Reply gate blocked by hard cooldown after check")
          return False

      rl_reason = check_rate_limit(provider_data.reply_timestamps, now)
      if rl_reason is not None:
        logger.info(f"Reply gate rate-limited after check: {rl_reason}")
        return False

      provider_data.last_used = now
      provider_data.reply_timestamps.append(now)

    self._reset_spontaneous_timer()
    reply_instruction = (
      f"Reply directly to this Twitch chat message from {event.author} "
      f"(id={event.id!r}): {event.message!r}\n"
      f"Pass replies_to_id={event.id!r} in send_event unless the user explicitly asked to send without replying."
    )
    async with lock:
      await bot.run(
        bus=bus,
        request=AiBotRequest(
          params=context.config.modules.ai_bot.response,
          instructions=reply_instruction,
          user_id=event.author,
        ),
      )
    self._reset_spontaneous_timer()
    return True

  def _create_provider_data(self, context: StreamContext) -> AiBotProviderData:
    cutoff = datetime.now() - timedelta(seconds=120)
    recent_sent = [
      ev.timestamp
      for ev in list(context.event_queue)
      if isinstance(ev, TwitchEvent.SendMessage) and ev.timestamp >= cutoff
    ]
    return AiBotProvider.AiBotProviderData(
      lock=asyncio.Lock(),
      last_used=max(recent_sent) if recent_sent else None,
      reply_timestamps=recent_sent,
    )

  async def _detect_message_to_reply(
    self,
    bus: EventBus,
    recent_messages,
    current_msg,
    reply_timestamps: list[datetime],
  ) -> bool:
    context = bus.context
    gate_input = format_reply_gate_input(
      recent_messages=recent_messages,
      current_message=current_msg,
      now=current_msg.timestamp,
      bot_reply_timestamps=reply_timestamps,
      streamer_name=context.config.providers.twitch.sub,
    )
    bot = context.config.modules.ai_bot.impl
    response = await bot.run(
      bus=bus,
      request=AiBotRequest(
        params=context.config.modules.ai_bot.addressing_detector,
        instructions=gate_input,
        response_type=ReplyGateDecision,
      ),
    )
    output = response.output
    if isinstance(output, ReplyGateDecision):
      logger.info(
        f"Reply gate decision: target={output.target} kind={output.message_kind} -> reply={output.should_reply()}"
      )
      return output.should_reply()
    return str(output).strip() == "1"
