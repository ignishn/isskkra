from app.core.domain import EventFilter
from app.core.model import EventBus, StreamContext, StreamEvent
from app.core.monitoring import gauge

filter_metric = gauge(
  "each_filter_time",
  "Time for event to be filtered",
  labelnames=["name", "event_type"],
)


class StreamFilterChain(EventFilter):
  def __init__(self, filters: list[EventFilter]):
    self.filters: list[EventFilter] = filters

  async def filter(
    self, bus: EventBus, context: StreamContext, event: StreamEvent
  ) -> StreamEvent | None:
    current_event: StreamEvent | None = event

    for current_filter in self.filters:
      if current_event is None:
        return None
      with filter_metric.labels(
        name=type(current_filter).__name__,
        event_type=type(current_event).__name__,
      ).time():
        current_event = await current_filter.filter(bus, context, current_event)
    return current_event
