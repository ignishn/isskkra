import asyncio
from typing import Callable

from loguru import logger

from app.core.domain.command_endpoint import CommandEndpoint
from app.core.domain.provider import EventProvider
from app.core.model import EventBus
from app.core.model.context import StreamContext
from app.core.model.event import StreamEvent


class CommandsEventProvider(EventProvider):
  async def run(self, bus: EventBus):
    context = bus.subscription.value
    commands = context.config.commands.impl
    sub = bus.subscription.subscribe(
      lambda ctx: asyncio.create_task(self._on_event(bus, ctx, commands))
    )
    try:
      await asyncio.Event().wait()
    finally:
      sub.dispose()

  async def _on_event(
    self,
    bus: EventBus,
    context: StreamContext,
    commands: list[CommandEndpoint]
  ):
    for command in commands:
      logger.info(f"Processing command endpoint: {command.__class__.__name__}")
      if match_result := await command.match(bus, context):
        logger.info(f"Matched command for endpoint: {command.__class__.__name__}")
        await command.handle(bus, context, match_result)
