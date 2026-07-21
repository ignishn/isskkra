from abc import ABCMeta, abstractmethod

from app.core.model import StreamContext
from app.feature.memory.model import Memory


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
    data: str
  ):
    pass

  @abstractmethod
  async def search(
    self, context: StreamContext, query: str, limit: int
  ) -> list[Memory]:
    pass
