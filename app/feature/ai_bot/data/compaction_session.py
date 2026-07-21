import asyncio
from typing import List

from agents import SessionABC
from agents.items import TResponseInputItem

from app.core.model import EventBus
from app.feature.ai_bot.model import AiBotRequest


class CompactionSession(SessionABC):
  def __init__(self, session: SessionABC, bus: EventBus):
    self._session = session
    self._bus = bus
    self._compaction_lock = asyncio.Lock()

  async def get_items(self, limit: int | None = None) -> List[TResponseInputItem]:
    return await self._session.get_items(limit)

  async def add_items(self, items: List[TResponseInputItem]) -> None:
    if await self._is_session_full():
      async with self._compaction_lock:
        # Double checking to avoid race conditions (e.g. multiple concurrent calls)
        if await self._is_session_full():
          await self._compact_session()
    await self._session.add_items(items)

  async def pop_item(self) -> TResponseInputItem | None:
    return await self._session.pop_item()

  async def clear_session(self) -> None:
    await self._session.clear_session()

  async def _is_session_full(self) -> bool:
    return len(await self._session.get_items()) > self._bus.context.config.modules.compacter.max_turns

  async def _compact_session(self) -> None:
    ai_bot = self._bus.context.config.modules.ai_bot.impl
    ai_bot_params = self._bus.context.config.modules.ai_bot.compaction
    compaction_response = await ai_bot.run(self._bus, AiBotRequest(ai_bot_params))
    compaction_item: TResponseInputItem = {
      "content": compaction_response.output,
      "role": "assistant"
    }
    last_items = await self._session.get_items(limit=self._bus.context.config.modules.compacter.turns_offset)
    await self._session.clear_session()
    await self._session.add_items([compaction_item, *last_items])
