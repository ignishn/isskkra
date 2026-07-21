from loguru import logger

from app.core.domain import EventFilter
from app.core.model import EventBus, StreamContext, StreamEvent
from app.feature.ai_bot.model import AiBotRequest


class AiSafetyFilter(EventFilter):
  async def filter(
    self, bus: EventBus, context: StreamContext, event: StreamEvent
  ) -> StreamEvent | None:
    if event.__metadata__.is_safe:
      return event
    ai_bot = context.config.modules.ai_bot.impl
    instruction = context.config.filters.ai_safety.instruction
    response = await ai_bot.run(
      bus,
      AiBotRequest(
        instructions=instruction.format(str(event)),
        params=context.config.modules.ai_bot.safety_check,
      ),
    )
    if response.output != "0":
      logger.warning(
        f"Ai safety check failed: {event} {response.output}. Dropping event."
      )
      return None
    return event
