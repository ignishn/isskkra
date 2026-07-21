import asyncio
from typing import Any, Awaitable, Callable

from loguru import logger


async def periodic_task(
  task: Callable[[], Awaitable[None]],
  delay_seconds: float,
  initial_delay: float = 0,
):
  await asyncio.sleep(initial_delay)
  while True:
    try:
      await task()
    except asyncio.CancelledError:
      raise
    except Exception:
      logger.exception("Error in periodic task")
    await asyncio.sleep(delay_seconds)


async def to_thread_with_loop(func: Callable[[], Any]):
  def wrapped(func):
    async def runner():
      func()
      pending = asyncio.all_tasks() - {asyncio.current_task()}
      if pending:
        await asyncio.gather(*pending)

    asyncio.run(runner())

  await asyncio.to_thread(wrapped, func)
