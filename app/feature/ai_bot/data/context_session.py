from typing import Callable, override

from agents import SessionABC, TResponseInputItem
from loguru import logger

from app.core.model import EventBus, StreamEvent
from app.feature.ai_bot.domain import AiBot
from app.feature.ai_bot.model import AiBotEvent
from app.feature.encode.model import Message


class ContextSession(SessionABC):
  def __init__(self, bus: EventBus, filter: Callable[[StreamEvent], bool]):
    self._bus = bus
    self._filter = filter

  @override
  async def get_items(self, limit: int | None = None) -> list[TResponseInputItem]:
    events = list(self._bus.context.event_queue)
    events = list(filter(self._filter, events))
    events_turns = list(map(lambda e: e.options.extras[AiBot], events))
    events_turns = list(map(lambda e: e.model_dump() if isinstance(e, Message) else e, events_turns))
    logger.debug(f"Returning items from context session: {events_turns[:limit]}")
    return events_turns[:limit]

  @override
  async def add_items(self, items: list[TResponseInputItem]) -> None:
    logger.debug(f"Adding items to context session: {items}")
    for item in items:
      event = AiBotEvent.AiTurn()
      event.options.extras[AiBot] = item
      event.options.ai_generated = True
      self._bus.publish(event)

  @override
  async def pop_item(self) -> TResponseInputItem | None:
    logger.warning("pop_item is not implemented for ContextSession")
    return None

  @override
  async def clear_session(self) -> None:
    logger.warning("clear_session is not implemented for ContextSession")
