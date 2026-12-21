from asyncio import Lock
from collections import defaultdict
from typing import Callable, Optional, Protocol, Type, TypeVar

from loguru import logger

from app.core.model.event import StreamEvent
from app.core.monitoring import histogram

T = TypeVar("T")

time_histogram = histogram(
  "event_append_time", "Time for event to append new event"
)


class EventQueueStore(Protocol):
  def load(self) -> list[StreamEvent]: ...
  def append(self, event: StreamEvent) -> None: ...
  def rewrite(self, events: list[StreamEvent]) -> None: ...
  def maybe_compact(self, events: list[StreamEvent]) -> None: ...


class EventQueue:
  def __init__(
    self,
    max_size: int,
    max_same_type_size: int = 0,
    store: EventQueueStore | None = None,
  ):
    self._store = store
    self._events: list[StreamEvent] = store.load() if store is not None else []
    self.max_size = max_size
    self.max_same_type_size = max_same_type_size
    self._lock = Lock()

  def last(self) -> StreamEvent | None:
    if len(self._events) == 0:
      return None
    return self._events[-1]

  def __str__(self):
    return str(self._events)

  def __iter__(self):
    return self._events.__iter__()

  def __len__(self):
    return len(self._events)

  @time_histogram.time()
  async def append(self, event: StreamEvent):
    async with self._lock:
      metadata = event.__metadata__
      rewrote = False
      if metadata.overrides_previous:
        self._events = self._cleared_previous()
        rewrote = True
      self._events.append(event)
      if self._store is not None:
        if rewrote:
          self._store.rewrite(self._events)
        else:
          self._store.append(event)
          self._store.maybe_compact(self._events)
      logger.info(f"Added event: {event}")
      logger.info(f"Current events are: {self._events}")

  def _cleared_previous(self):
    filtered_events = []
    type_counts: dict[type, int] = defaultdict(int)
    for event_index in range(len(self._events) - 1, -1, -1):
      event = self._events[event_index]
      metadata = event.__metadata__
      event_type = type(event)
      if metadata.max_count is not None:
        if type_counts[event_type] < metadata.max_count:
          filtered_events.append(event)
      elif not metadata.compactable:
        filtered_events.append(event)
      type_counts[event_type] += 1
    return list(reversed(filtered_events))

  def find(
    self, predicate: Callable[[StreamEvent], bool]
  ) -> StreamEvent | None:
    for event in self._events:
      if predicate(event):
        return event
    return None

  def find_last(
    self, predicate: Callable[[StreamEvent], bool]
  ) -> StreamEvent | None:
    for event in reversed(self._events):
      if predicate(event):
        return event
    return None

  def find_by_type(
    self, event_type: Type[T], predicate: Callable[[T], bool]
  ) -> Optional[T]:
    for event in self._events:
      if isinstance(event, event_type) and predicate(event):
        return event
    return None

  def __copy__(self):
    new_queue = EventQueue(self.max_size, self.max_same_type_size)
    new_queue._events = list(self._events)
    return new_queue

  def __deepcopy__(self, memo):
    return self.__copy__()
