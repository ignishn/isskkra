import asyncio
import os
import sys
from pathlib import Path

from loguru import logger
from pydantic import BaseModel

from app.core.data import CacheImpl, ConfigProvider, ProviderRegistryImpl
from app.core.data.cache_impl import (
  DbCache,
  RuntimeCache,
  SerializableCache,
)
from app.core.data.event_bus_impl import EventBusImpl
from app.core.data.event_queue_store import JsonlEventQueueStore
from app.core.data.filter.filter_registry import FilterRegistry
from app.core.model import BaseDbModel, Cache, EventQueue, StreamContext
from app.core.monitoring import start_monitoring_server
from app.feature.sandbox.data import SandboxRuntimeCache

logger.remove(0)
logger.add(
  sys.stderr, level="TRACE", backtrace=True, diagnose=True, enqueue=True
)
logger.add("logs/app.log", rotation="1 day")


async def async_main() -> None:
  logger.info("Starting app...")
  start_monitoring_server()
  main_config_path = os.getenv("TWITCHER_MAIN_CONFIG_PATH", "config/config.nix")

  async with ConfigProvider(main_config_path=main_config_path) as config_provider:
    async def run(sub: str):
      main_filter = FilterRegistry()
      cache = CacheImpl(
        loaders={
          BaseModel: SerializableCache(Path("storage") / sub),
          BaseDbModel: await DbCache()
        },
        default_loader=RuntimeCache()
      )
      initial_context = create_context(config_provider, cache, sub)
      bus = EventBusImpl(initial_context, main_filter)
      provider_registry = ProviderRegistryImpl()
      try:
        with bus:
          await provider_registry.run(bus)
      finally:
        try:
          async with cache.get(
            SandboxRuntimeCache, default=SandboxRuntimeCache
          ) as holder:
            if holder.manager is not None:
              await holder.manager.close()
        except Exception:
          logger.exception("Failed to close sandbox manager")
        try:
          close_fn = getattr(initial_context.config.modules.memory.impl, "close", None)
          if callable(close_fn):
            await close_fn()
        except Exception:
          logger.exception("Failed to close memory store")

    async with asyncio.TaskGroup() as tg:
      for sub in config_provider.get_subscriptions():
        tg.create_task(run(sub))


def create_context(config_provider: ConfigProvider, cache: Cache, sub: str):
  config = config_provider.get_for_subscription(sub)
  channel = config.providers.twitch.sub
  max_events = config.providers.compacter.max_events
  store = JsonlEventQueueStore(
    path=Path("storage") / sub / f"{channel}_events.jsonl",
    max_size=max_events,
  )
  return StreamContext(
    _config_getter=lambda: config_provider.get_for_subscription(sub),
    cache=cache,
    event_queue=EventQueue(max_size=max_events, store=store),
  )


def main():
  asyncio.run(async_main())


if __name__ == "__main__":
  main()
