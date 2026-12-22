from typing import Callable, override

from agents import SessionABC, TResponseInputItem
from loguru import logger

from app.core.model import EventBus, StreamEvent
from app.feature.ai_bot.domain import AiBot
from app.feature.ai_bot.model import AiBotEvent
from app.feature.encode.model import Message

_EPHEMERAL_TOOL_NAMES = frozenset({"knowledge_search", "sandbox_status"})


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
    ephemeral_call_ids = {
      item["call_id"]
      for item in items
      if (
        isinstance(item, dict)
        and item.get("type") == "function_call"
        and item.get("name") in _EPHEMERAL_TOOL_NAMES
        and isinstance(item.get("call_id"), str)
      )
    }
    logger.debug(
      f"Adding {len(items)} items to context session "
      f"(redacted={len(ephemeral_call_ids)})"
    )
    for item in items:
      stored_item = (
        {
          **item,
          "output": "(ephemeral tool output omitted from session history)",
        }
        if (
          isinstance(item, dict)
          and item.get("type") == "function_call_output"
          and item.get("call_id") in ephemeral_call_ids
        )
        else item
      )
      event = AiBotEvent.AiTurn()
      event.options.extras[AiBot] = stored_item
      event.options.ai_generated = True
      self._bus.publish(event)

  @override
  async def pop_item(self) -> TResponseInputItem | None:
    logger.warning("pop_item is not implemented for ContextSession")
    return None

  @override
  async def clear_session(self) -> None:
    logger.warning("clear_session is not implemented for ContextSession")
