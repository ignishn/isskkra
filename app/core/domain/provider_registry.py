from abc import ABCMeta, abstractmethod

from app.core.model import EventBus

# TODO: Rename class


class ProviderRegistry(metaclass=ABCMeta):
  @abstractmethod
  async def run(self, bus: EventBus):
    pass
