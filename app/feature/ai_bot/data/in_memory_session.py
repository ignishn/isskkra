from typing import List

from agents import SessionABC
from agents.items import TResponseInputItem
from loguru import logger


class InMemorySession(SessionABC):
  def __init__(self):
    self._items: list[TResponseInputItem] = []

  async def get_items(self, limit: int | None = None) -> List[TResponseInputItem]:
    logger.info(f"Current memory session items: {self._items}")
    return self._items[:limit]

  async def add_items(self, items: List[TResponseInputItem]) -> None:
    logger.info(f"Adding items to memory session: {items}")
    self._items.extend(items)
    logger.info(f"After adding items: {self._items}")

  async def pop_item(self) -> TResponseInputItem | None:
    logger.info(f"Removing item from memory session: {self._items[-1] if self._items else None}")
    return self._items.pop() if self._items else None

  async def clear_session(self) -> None:
    self._items.clear()
