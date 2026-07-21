from copy import deepcopy
from dataclasses import dataclass
from typing import Any, Callable

from app.core.model.cache import Cache
from app.core.model.event import StreamEvent
from app.core.model.event_queue import EventQueue


@dataclass
class StreamContext:
  _config_getter: Callable[[], Any]
  event_queue: EventQueue
  cache: Cache
  event: StreamEvent | None = None

  @property
  def config(self):
    from app.core.model.keys import Config

    result: Config = self._config_getter()
    return result

  def __deepcopy__(self, memo):
    return StreamContext(
      _config_getter=self._config_getter,
      cache=self.cache,
      event_queue=deepcopy(self.event_queue, memo),
      event=self.event
    )
