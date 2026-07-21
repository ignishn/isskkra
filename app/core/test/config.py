from app.core.data import ConfigProvider
from app.core.model import EventQueue, StreamContext, StreamEvent


def _create_initial_context(sub: str | None, queue_size: int) -> StreamContext:
  config_provider = ConfigProvider(
    main_config_path="config/config.nix",
    secrets_config_path="config/secrets.nix",
  )
  return StreamContext(
    _config_getter=lambda: config_provider.get_for_subscription(
      sub or "__global__"
    ),
    event_queue=EventQueue(max_size=queue_size),
  )


async def create_test_context(
  *events: StreamEvent, sub: str | None = None, queue_size: int = 100
) -> StreamContext:
  context = _create_initial_context(sub=sub, queue_size=queue_size)
  for event in events:
    await context.event_queue.append(event)
  return context
