import asyncio
from asyncio import Event
from typing import Callable

from loguru import logger

from app.core.domain import EventProvider
from app.core.model import EventBus, StreamContext, StreamEvent
from app.feature.ai_bot.model import AiBotRequest
from app.feature.compact.domain import CompactionEvent


class CompactionProvider(EventProvider):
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
    ai_bot = context.config.modules.ai_bot.impl
    max_events = context.config.providers.compacter.max_events
    events = list(context.event_queue)
    last_compaction_index = 0
    for index in range(len(events) - 1, -1, -1):
      if isinstance(events[index], CompactionEvent.CompactContext):
        last_compaction_index = index
        break

    logger.debug(f"last compaction index: {last_compaction_index}")
    if not len(events) - last_compaction_index > max_events:
      return

    response = await ai_bot.run(
      bus, AiBotRequest(params=context.config.modules.ai_bot.compaction)
    )
    outgoing(CompactionEvent.CompactContext(summary=response.output))
