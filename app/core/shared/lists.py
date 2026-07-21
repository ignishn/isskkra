from typing import Callable, TypeVar

T = TypeVar("T")


def find(predicate: Callable[[T], bool], target: list[T]) -> T | None:
  for item in target:
    if predicate(item) == True:
      return item
  return None
