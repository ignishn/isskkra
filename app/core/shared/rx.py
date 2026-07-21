import asyncio
import queue
from typing import Awaitable, Callable, Generator, TypeVar

from reactivex import Observable, Subject

T = TypeVar("T")


def observable_to_generator(obs: Observable[T]) -> Generator[T, None, None]:
  q = queue.Queue()

  def on_next(x):
    q.put(x)

  def on_error(err):
    q.put(StopIteration)

  def on_completed():
    q.put(StopIteration)

  disp = obs.subscribe(on_next, on_error, on_completed)

  def _gen():
    try:
      while True:
        item = q.get()
        if item is StopIteration:
          break
        yield item
    finally:
      disp.dispose()

  return _gen()


class ProxySubject(Subject[T]):
  """
  A Subject that maps incoming values using a provided mapper function before
  emitting them to its observers.
  """

  def __init__(self, mapper: Callable[[T], Awaitable[T | None]]) -> None:
    super().__init__()
    self.mapper = mapper

  def on_next(self, value: T) -> None:
    asyncio.create_task(self._async_on_next(value))
    return None

  async def _async_on_next(self, value: T) -> None:
    mapped = await self.mapper(value)
    if mapped is not None:
      super().on_next(mapped)
