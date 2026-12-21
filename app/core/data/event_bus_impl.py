import asyncio
from copy import deepcopy
from typing import override

from loguru import logger
from reactivex import Subject
from reactivex.subject import BehaviorSubject

from app.core.domain import EventFilter
from app.core.model import (
  Action,
  Disposable,
  EventBus,
  StreamContext,
  StreamEvent,
)


class EventBusImpl(EventBus):
  def __init__(self, context: StreamContext, filter: EventFilter, subject: Subject[StreamEvent] | None = None):
    self._incoming: Subject[StreamEvent] = subject or Subject()
    self._outgoing: BehaviorSubject[StreamContext] = BehaviorSubject(context)
    self._context: StreamContext = deepcopy(context)
    self._context.event_queue = context.event_queue
    self._actions: list[Action] = []
    self._filter = filter
    self._lock = asyncio.Lock()

  def __enter__(self):
    self.sub = self._incoming.subscribe(lambda event: asyncio.create_task(self._on_next(event)))

  def __exit__(self, exc_type, exc_val, exc_tb):
    self.sub.dispose()

  async def _on_next(self, event: StreamEvent) -> None:
    logger.info("Received event: {}", event)
    async with self._lock:
      temp_context = deepcopy(self._context)
      temp_context.event = event
    filtered_event = await self._filter.filter(self, temp_context, event)
    if filtered_event is not None:
      async with self._lock:
        await self._context.event_queue.append(filtered_event)
        context_copy = deepcopy(self._context)
      context_copy.event = filtered_event
      self._outgoing.on_next(context_copy)
      logger.info("Published event: {}", filtered_event)

  @override
  def publish(self, event: StreamEvent) -> None:
    self._incoming.on_next(event)

  @property
  @override
  def subscription(self) -> BehaviorSubject[StreamContext]:
    return self._outgoing

  @override
  async def call(self, event: StreamEvent) -> StreamEvent | None:
    tasks = [action(event) for action in self._actions]
    results = await asyncio.gather(*tasks)
    for result in results:
      if result is not None:
        return result
    return None

  @override
  def register_action(self, action: Action) -> Disposable:
    self._actions.append(action)
    return Disposable(lambda: self._actions.remove(action))
