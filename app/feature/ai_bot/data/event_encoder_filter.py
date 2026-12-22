from app.core.domain.filter import EventFilter
from app.core.model import EventBus, StreamContext, StreamEvent
from app.feature.ai_bot.domain import AiBot
from app.feature.encode.domain import EventsEncoder


class EventEncoderFilter(EventFilter):
  async def filter(
      self, bus: EventBus, context: StreamContext, event: StreamEvent
    ) -> StreamEvent | None:
      if event.__metadata__.platform == "sandbox":
        return event
      if AiBot not in event.options.extras:
        event_encoder: EventsEncoder = bus.context.config.modules.context_encoder.impl
        encoded = event_encoder.encode(events=[event])
        if encoded:
          event.options.extras[AiBot] = encoded[0]
      return event
