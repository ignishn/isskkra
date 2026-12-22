import asyncio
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
    pending_count: dict[str, int] = field(default_factory=dict)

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

  async def _publish_delayed(
    self,
    bus: EventBus,
    event: StreamEvent,
    event_key: str,
    delay: float,
  ) -> None:
    try:
      await asyncio.sleep(delay)
      event.timestamp = datetime.now()
      bus.publish(event)
      logger.info(f"Published delayed event {event_key} after {delay:.1f}s")
    except asyncio.CancelledError:
      raise
    except Exception:
      logger.exception(f"Failed to publish delayed event {event_key}")
    finally:
      async with bus.context.cache.get(
        SendEventToolServer.SendEventToolServerCache,
        default=lambda: SendEventToolServer.SendEventToolServerCache(),
      ) as cache:
        current = cache.pending_count.get(event_key, 0)
        if current > 0:
          cache.pending_count[event_key] = current - 1

  @override
  async def call_tool(self, bus: EventBus, event_type: str, payload: dict) -> str:
    async with bus.context.cache.get(
      SendEventToolServer.SendEventToolServerCache,
      default=lambda: SendEventToolServer.SendEventToolServerCache(),
    ) as cache:
      context = bus.subscription.value
      send_cfg = context.config.tools.send_event
      allowed_events = send_cfg.allowed_events
      for allowed_event in allowed_events:
        if allowed_event.name.endswith(event_type):
          event_class: type[StreamEvent] = import_class(allowed_event.name)
          event_key = event_class.__name__
          cooldown_seconds = getattr(allowed_event.cooldown, "seconds", None) or send_cfg.cooldown.seconds
          cooldown_error_description = getattr(allowed_event.cooldown, "error_description", None) \
            or send_cfg.cooldown.error_description
          max_queued = getattr(send_cfg, "max_queued", 1)
          queue_delay = getattr(send_cfg, "queue_delay_seconds", 5)

          try:
            new_event = event_class.model_validate(payload)
            new_event.options.safe = False
            new_event.options.ai_generated = True
          except Exception as e:
            logger.error(f"Failed to create event {event_type}: {e}")
            return f"Failed to create event {event_type}: {e}"

          now = datetime.now()
          last_ts = cache.cooldown_cache.get(event_key, datetime.min)
          on_cooldown = last_ts + timedelta(seconds=cooldown_seconds) > now

          if not on_cooldown:
            cache.cooldown_cache[event_key] = now
            bus.publish(new_event)
            return f"Event {event_type} published"

          pending = cache.pending_count.get(event_key, 0)
          if pending < max_queued:
            scheduled_at = max(now, last_ts) + timedelta(seconds=queue_delay)
            delay = max(0.0, (scheduled_at - now).total_seconds())
            cache.cooldown_cache[event_key] = scheduled_at
            cache.pending_count[event_key] = pending + 1
            asyncio.create_task(
              self._publish_delayed(bus, new_event, event_key, delay)
            )
            logger.info(
              f"Queued {event_key} for delayed publish in {delay:.1f}s (pending={pending + 1}/{max_queued})"
            )
            return (
              f"Event {event_type} queued and will be published in {int(round(delay))}s. "
              "Do not send it again."
            )

          return cooldown_error_description.format(event_type)

    logger.warning(f"Tried to send disallowed event {event_type}")
    return "This event is not allowed"
