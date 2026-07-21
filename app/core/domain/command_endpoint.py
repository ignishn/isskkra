from abc import ABCMeta, abstractmethod
from typing import Generic, TypeVar

from app.core.model import EventBus, StreamContext

R = TypeVar('R')

class CommandEndpoint(Generic[R], metaclass=ABCMeta):
  @abstractmethod
  async def match(self, bus: EventBus, context: StreamContext) -> R | None:
    pass

  @abstractmethod
  async def handle(self, bus: EventBus, context: StreamContext, result: R) -> None:
    pass
