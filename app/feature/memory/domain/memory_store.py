from abc import ABCMeta, abstractmethod

from app.core.model import StreamContext
from app.feature.memory.model import Memory, MemoryContextPacket


class MemoryStore(metaclass=ABCMeta):
  @abstractmethod
  async def add_from_messages(
    self,
    context: StreamContext,
    data: list[dict[str, str]] | str,
  ):
    pass

  @abstractmethod
  async def add_direct(
    self,
    context: StreamContext,
    data: str,
  ):
    pass

  @abstractmethod
  async def search(
    self,
    context: StreamContext,
    query: str,
    limit: int,
  ) -> list[Memory]:
    pass

  async def build_context_packet(
    self,
    context: StreamContext,
    author: str | None = None,
    mentioned_names: list[str] | None = None,
    query: str | None = None,
    recall_limit: int = 5,
  ) -> MemoryContextPacket:
    if not query:
      return MemoryContextPacket()
    recalled = await self.search(context, query=query, limit=recall_limit)
    return MemoryContextPacket(recalled_items=recalled)
