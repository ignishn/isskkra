from app.core.data.filter.filter_chain import StreamFilterChain
from app.core.domain import EventFilter
from app.core.model import EventBus, StreamContext, StreamEvent


class FilterRegistry(EventFilter):
  async def filter(
    self, bus: EventBus, context: StreamContext, event: StreamEvent
  ) -> StreamEvent | None:
    filters = context.config.filters.impl
    filter_chain = StreamFilterChain(filters)
    return await filter_chain.filter(bus, context, event)
