from app.core.domain.filter import EventFilter
from app.core.model import EventBus, StreamContext, StreamEvent
from app.feature.ai_bot.domain import AiBot
from app.feature.encode.domain import EventsEncoder
from app.feature.encode.model import Message


class EventEncoderFilter(EventFilter):
  async def filter(
      self, bus: EventBus, context: StreamContext, event: StreamEvent
    ) -> StreamEvent | None:
      if AiBot not in event.options.extras:
        event_encoder: EventsEncoder = bus.context.config.modules.context_encoder.impl
        encoded_event: Message = event_encoder.encode(events=[event])[0]
        event.options.extras[AiBot] = encoded_event
      return event
