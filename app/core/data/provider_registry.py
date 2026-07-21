import asyncio
from copy import deepcopy
from typing import override

from loguru import logger

from app.core.domain import EventProvider, ProviderRegistry
from app.core.model import EventBus, StreamContext
from app.core.monitoring import gauge

filter_total_time = gauge(
  "filter_total_time",
  "Time for event to be filtered",
  labelnames=["event_type"],
)

provider_uptime = gauge(
  "provider_uptime",
  "Uptime of provider",
  labelnames=["provider_name"],
)


class ProviderRegistryImpl(ProviderRegistry):
  @override
  async def run(self, bus: EventBus):
    providers = bus.subscription.value.config.providers.impl

    async def run_provider(provider: EventProvider):
      while True:
        provider_name = provider.__class__.__name__
        logger.info(f"Starting provider: {provider_name}")
        provider_uptime.labels(provider_name).inc(0)
        with logger.catch():
          await provider.run(bus)
        provider_uptime.labels(provider_name).inc()
        logger.warning(f"Provider stopped: {provider_name}")
        await asyncio.sleep(2)

    tasks = [
      asyncio.create_task(run_provider(provider)) for provider in providers
    ]

    await asyncio.gather(*tasks)
