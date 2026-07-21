from abc import ABCMeta, abstractmethod

from app.core.model import EventBus
from app.feature.ai_bot.model import AiBotRequest, AiBotResponse


class AiBot(metaclass=ABCMeta):
  @abstractmethod
  async def run(
    self, bus: EventBus, request: AiBotRequest
  ) -> AiBotResponse:
    pass
