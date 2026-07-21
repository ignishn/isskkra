import random
import string
from typing import override

from app.core.domain import EventFilter
from app.core.model import EventBus, StreamContext, StreamEvent, TwitchEvent


class RandomAuthorFilter(EventFilter):
  @override
  async def filter(self, bus: EventBus, context: StreamContext, event: StreamEvent) -> StreamEvent | None:
    if isinstance(event, TwitchEvent.Message):
      event.author = ''.join(random.choice(string.ascii_uppercase + string.digits) for _ in range(5))
    return event
