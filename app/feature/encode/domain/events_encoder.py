from abc import ABCMeta, abstractmethod
from typing import Callable

from app.core.model import StreamEvent
from app.feature.encode.model import Message


class EventsEncoder(metaclass=ABCMeta):
  @abstractmethod
  def encode(
    self,
    events: list[StreamEvent],
    include_fitler: Callable[[StreamEvent], bool] | None = None,
    previous_events: list[StreamEvent] | None = None,
    **kwargs,
  ) -> list[Message]:
    pass
