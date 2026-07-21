from abc import ABCMeta, abstractmethod
from typing import Callable

from reactivex.subject import BehaviorSubject

from app.core.model import Action, StreamContext, StreamEvent


class Disposable:
  def __init__(self, dispose: Callable[[], None]):
    self._dispose = dispose
    self._is_disposed = False

  def __enter__(self) -> None:
    pass

  def __exit__(self, exc_type, exc_value, traceback) -> None:
    if not self._is_disposed:
      self._dispose()

  def dispose(self) -> None:
    if not self._is_disposed:
      self._dispose()
      self._is_disposed = True


class EventBus(metaclass=ABCMeta):
  @abstractmethod
  def publish(self, event: StreamEvent) -> None:
    raise NotImplementedError()

  @property
  @abstractmethod
  def subscription(self) -> BehaviorSubject[StreamContext]:
    raise NotImplementedError()

  @property
  def context(self) -> StreamContext:
    return self.subscription.value

  @abstractmethod
  async def call(self, event: StreamEvent) -> StreamEvent | None:
    raise NotImplementedError()

  @abstractmethod
  def register_action(self, action: Action) -> Disposable:
    raise NotImplementedError()
