from abc import ABCMeta, abstractmethod
from contextlib import AbstractAsyncContextManager
from typing import Any, Callable, Type, TypeVar

T = TypeVar('T', bound=Any)

CacheKey = Type[T] | tuple[Type[T], ...]

class Cache(metaclass=ABCMeta):
  @abstractmethod
  def get(self, key: CacheKey[T], default: Callable[[], T], **kwargs) -> AbstractAsyncContextManager[T]:
    raise NotImplementedError()

  @abstractmethod
  async def replace(self, key: CacheKey[T], value: T, **kwargs) -> None:
    raise NotImplementedError()
