import random
from dataclasses import dataclass, field
from datetime import datetime
from typing import override

from loguru import logger

from app.core.domain import CommandEndpoint
from app.core.model import (
  CommonEvents,
  EventBus,
  StreamContext,
  TwitchEvent,
)


class PastaEndpoint(CommandEndpoint):
  @dataclass
  class Data:
      @dataclass
      class MessageData:
        message: str
        last_timestamp: datetime
        authors: set[str]
        platform: str
        min_participants: int
        last_used: datetime | None = None
      messages: dict[str, MessageData] = field(default_factory=dict)

  @override
  async def match(self, bus: EventBus, context: StreamContext) -> str | None:
    config = context.config.commands.pasta
    event = context.event
    logger.trace(f"Event: {type(event)}")
    if not event:
      return
    message = event.as_message()
    if not message:
      return
    async with bus.context.cache.get(PastaEndpoint.Data, lambda: PastaEndpoint.Data()) as data:
      logger.trace(f"Received Data: {data}")
      self._actualize_data(context, data, message)
      logger.trace(f"New data: {data}")
      message_data = data.messages.get(message.message)
      if message_data \
        and len(message_data.authors) >= message_data.min_participants \
        and message_data.last_used is None:
        message_data.last_used = datetime.now()
        if random.random() <= config.chance:
          return message_data.message

  def _actualize_data(self, context: StreamContext, data: Data, event: CommonEvents.Message):
    config = context.config.commands.pasta
    message = event.message
    timestamp = event.timestamp
    if message not in data.messages:
      data.messages[message] = PastaEndpoint.Data.MessageData(
        message=message,
        last_timestamp=timestamp,
        authors={event.author},
        platform=event.platform or "unknown",
        min_participants=random.randint(config.min_participants, config.max_participants)
      )
    else:
      data.messages[message].authors.add(event.author)
      data.messages[message].last_timestamp = timestamp
    now = datetime.now()
    for key, value in list(data.messages.items()):
      if (now - value.last_timestamp).seconds > config.max_age:
        del data.messages[key]

  @override
  async def handle(self, bus: EventBus, context: StreamContext, result: str) -> None:
    bus.publish(TwitchEvent.SendMessage(message=result))
