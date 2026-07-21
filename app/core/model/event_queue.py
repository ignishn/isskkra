from asyncio import Lock
from collections import defaultdict
from typing import Callable, Optional, Type, TypeVar

from loguru import logger

from app.core.model.event import StreamEvent
from app.core.monitoring import histogram

T = TypeVar("T")

time_histogram = histogram(
  "event_append_time", "Time for event to append new event"
)


class EventQueue:
  def __init__(self, max_size: int, max_same_type_size: int = 0):
    self._events: list[StreamEvent] = []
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
      if metadata.overrides_previous:
        self._events = self._cleared_previous()
      self._events.append(event)
      logger.info(f"Added event: {event}")
      logger.info(f"Current events are: {self._events}")

  def _cleared_previous(self):
    filtered_events = []
    for event_index in range(len(self._events) - 1, -1, -1):
      event = self._events[event_index]
      metadata = event.__metadata__
      type_counts = defaultdict(int)
      event_type = type(event)
      less_max_count = (
        metadata.max_count and type_counts[event_type] < metadata.max_count
      )
      if less_max_count or not metadata.compactable:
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
