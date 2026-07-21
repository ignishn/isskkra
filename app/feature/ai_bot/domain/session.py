from abc import ABCMeta, abstractmethod

from agents.memory.session import SessionABC

from app.core.model.event_bus import EventBus


class SessionStorage(metaclass=ABCMeta):
  @abstractmethod
  async def get(self, bus: EventBus, session_id: str) -> SessionABC:
    pass
