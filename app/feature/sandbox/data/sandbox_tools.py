from typing import Any, override

from app.core.model import EventBus, TwitchEvent
from app.feature.sandbox.data.sandbox_manager import (
  SandboxManager,
  SandboxRuntimeCache,
)
from app.feature.sandbox.model import SandboxTask
from app.feature.tool.domain import ToolServer


def _resolve_request_origin(bus: EventBus) -> tuple[str | None, str | None]:
  """Extract triggering author and message_id from _DirectorBusProxy or current event."""
  meta = getattr(bus, "_meta", None)
  if isinstance(meta, dict):
    author = meta.get("author")
    msg_id = meta.get("target_message_id")
    if author or msg_id:
      return author, msg_id

  event = bus.context.event
  if isinstance(event, TwitchEvent.Message):
    return event.author, event.id
  return None, None


async def get_live_sandbox_manager(bus: EventBus) -> SandboxManager | None:
  """Return the single subscription-scoped SandboxManager that survives ConfigProvider reloads."""
  sandbox_cfg = getattr(bus.context.config.modules, "sandbox", None)
  if sandbox_cfg is None:
    return None

  async with bus.context.cache.get(
    SandboxRuntimeCache, default=SandboxRuntimeCache
  ) as holder:
    if holder.manager is None:
      impl = getattr(sandbox_cfg, "impl", None)
      if not isinstance(impl, SandboxManager):
        return None
      holder.manager = impl
    return holder.manager


class SandboxDelegateToolServer(ToolServer):
  def __init__(self) -> None:
    super().__init__("sandbox_delegate")

  @override
  async def call_tool(self, bus: EventBus, task: str) -> Any:
    manager = await get_live_sandbox_manager(bus)
    if manager is None:
      return "Sandbox is not configured."

    requested_by, reply_to_message_id = _resolve_request_origin(bus)
    result = await manager.delegate_task(
      bus,
      prompt=task,
      requested_by=requested_by,
      reply_to_message_id=reply_to_message_id,
    )
    if isinstance(result, SandboxTask):
      return (
        f"Started background sandbox task {result.task_id} (runner={result.runner}). "
        "You will be notified automatically when it finishes; use sandbox_status to check live progress."
      )
    return result


class SandboxStatusToolServer(ToolServer):
  def __init__(self) -> None:
    super().__init__("sandbox_status")

  @override
  async def call_tool(self, bus: EventBus, task_id: str | None = None) -> Any:
    manager = await get_live_sandbox_manager(bus)
    if manager is None:
      return "Sandbox is not configured."
    return manager.get_status(task_id=task_id)


class SandboxCancelToolServer(ToolServer):
  def __init__(self) -> None:
    super().__init__("sandbox_cancel")

  @override
  async def call_tool(self, bus: EventBus, task_id: str | None = None) -> Any:
    manager = await get_live_sandbox_manager(bus)
    if manager is None:
      return "Sandbox is not configured."
    return await manager.cancel_task(task_id=task_id)
