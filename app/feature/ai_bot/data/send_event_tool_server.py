from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, override

from loguru import logger

from app.core.model import EventBus, StreamEvent
from app.core.shared import import_class
from app.feature.tool.domain.tool_server import ToolServer
from app.feature.tool.model import ToolDescription


class SendEventToolServer(ToolServer):
  @dataclass
  class SendEventToolServerCache:
    cooldown_cache: dict[str, datetime] = field(default_factory=dict)

  def __init__(self):
    super().__init__("send_event")

  @override
  def get_tool_description(self, bus: EventBus) -> ToolDescription:
    context = bus.subscription.value
    allowed_events = context.config.tools.send_event.allowed_events
    allowed_events_params = [self._format_event(event) for event in allowed_events]
    description = super().get_tool_description(bus)
    description.description = description.description.format(allowed_events_params)
    return description

  def _format_event(self, event) -> str:
    event_class = import_class(event.name)
    return f"{event.name}, event_params: {self._get_params_for_event(event_class)}, description: {event.description}"

  def _get_params_for_event(self, event_class: type[StreamEvent]) -> dict[str, Any]:
    fields = {name: field for name, field in event_class.model_fields.items() if name not in StreamEvent.model_fields}
    return {name: getattr(field.annotation, "__name__", str(field.annotation))
      if field.annotation is not None else "something"
      for name, field in fields.items()}

  @override
  async def call_tool(self, bus: EventBus, event_type: str, payload: dict) -> str:
    async with bus.context.cache.get(SendEventToolServer.SendEventToolServerCache, default=lambda: SendEventToolServer.SendEventToolServerCache()) as cache:
      context = bus.subscription.value
      allowed_events = context.config.tools.send_event.allowed_events
      for allowed_event in allowed_events:
        if allowed_event.name.endswith(event_type):
          event_class: StreamEvent = import_class(allowed_event.name)
          cooldown_seconds = getattr(allowed_event.cooldown, "seconds", None) or context.config.tools.send_event.cooldown.seconds
          cooldown_error_description = getattr(allowed_event.cooldown, "error_description", None) \
            or context.config.tools.send_event.cooldown.error_description

          if cache.cooldown_cache.get(event_class.__name__, datetime.min) + timedelta(seconds=cooldown_seconds) > datetime.now():
            return cooldown_error_description.format(event_type)
          cache.cooldown_cache[event_class.__name__] = datetime.now()
          try:
            new_event = event_class.model_validate(payload)
            new_event.options.safe = False
            new_event.options.ai_generated = True
            bus.publish(new_event)
          except Exception as e:
            logger.error(f"Failed to create event {event_type}: {e}")
            return f"Failed to create event {event_type}: {e}"
          return f"Event {event_type} published"
    logger.warning(f"Tried to send disallowed event {event_type}")
    return "This event is not allowed"
