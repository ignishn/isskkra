from abc import ABC, abstractmethod
from typing import Any, Callable, Iterable, TypeVar, cast

import prometheus_client as prom

F = TypeVar("F", bound=Callable[..., Any])
T = TypeVar("T", bound="AbstractMetric")


class AbstractMetric(ABC):
  @abstractmethod
  def labels(self: T, *labelvalues: Any, **labelkwargs: Any) -> T:
    pass


class Timer:
  @abstractmethod
  def __call__(self, f: F) -> F:
    pass

  @abstractmethod
  def __enter__(self):
    pass

  @abstractmethod
  def __exit__(self, exc_type, exc_val, exc_tb):
    pass


class Counter(AbstractMetric):
  @abstractmethod
  def inc(self, amount: float = 1, **kwargs) -> None:
    pass


class Gauge(AbstractMetric):
  @abstractmethod
  def inc(self, amount: float = 1) -> None:
    pass

  @abstractmethod
  def dec(self, amount: float = 1) -> None:
    pass

  @abstractmethod
  def set(self, value: float) -> None:
    pass

  @abstractmethod
  def time(self) -> Timer:
    pass


class Histogram(AbstractMetric):
  @abstractmethod
  def observe(self, amount: float, **kwargs) -> None:
    pass

  @abstractmethod
  def time(self) -> Timer:
    pass


class Summary(AbstractMetric):
  @abstractmethod
  def observe(self, amount: float) -> None:
    pass

  @abstractmethod
  def time(self) -> Timer:
    pass


def counter(
  name: str, documentation: str, labelnames: Iterable[str] = ()
) -> Counter:
  return cast(Counter, prom.Counter(name, documentation, labelnames))


def gauge(
  name: str, documentation: str, labelnames: Iterable[str] = ()
) -> Gauge:
  return cast(Gauge, prom.Gauge(name, documentation, labelnames))


def histogram(
  name: str, documentation: str, labelnames: Iterable[str] = ()
) -> Histogram:
  return cast(Histogram, prom.Histogram(name, documentation, labelnames))


def summary(
  name: str, documentation: str, labelnames: Iterable[str] = ()
) -> Summary:
  return cast(Summary, prom.Summary(name, documentation, labelnames))


def start_monitoring_server():
  prom.disable_created_metrics()
  prom.start_http_server(8000)
