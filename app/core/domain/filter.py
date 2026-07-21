from abc import ABCMeta, abstractmethod

from app.core.model import EventBus, StreamContext, StreamEvent


class EventFilter(metaclass=ABCMeta):
  @abstractmethod
  async def filter(
    self, bus: EventBus, context: StreamContext, event: StreamEvent
  ) -> StreamEvent | None:
    pass
