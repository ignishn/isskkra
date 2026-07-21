from abc import ABCMeta, abstractmethod

from app.core.model import EventBus


class EventProvider(metaclass=ABCMeta):
  @abstractmethod
  async def run(
    self,
    bus: EventBus,
  ):
    pass
