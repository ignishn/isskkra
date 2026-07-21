from app.core.domain import EventFilter
from app.core.model import EventBus, StreamContext, StreamEvent, TwitchEvent


class EncodingFilter(EventFilter):
  async def filter(
    self, bus: EventBus, context: StreamContext, event: StreamEvent
  ) -> StreamEvent | None:
    if isinstance(event, TwitchEvent.SendMessage):
      event.message = self._replace_characters(event.message)
    if isinstance(event, TwitchEvent.Message):
      event.message = self._replace_incoming_characters(event.message)
    return event

  def _replace_incoming_characters(self, message: str) -> str:
    return message.strip().strip("\u034F").strip(" ")

  def _replace_characters(self, message: str) -> str:
    return message.replace("\n", " ").replace("\\n", " ")
