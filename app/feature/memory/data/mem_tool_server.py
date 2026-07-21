from typing import Any, override

from app.core.model import EventBus, StreamContext
from app.feature.tool.domain import ToolServer


class MemoryAddToolServer(ToolServer):
  def __init__(self) -> None:
    super().__init__("knowledge_add")

  @override
  async def call_tool(
    self,
    bus: EventBus,
    data: str
  ) -> Any:
    context = bus.context
    memory_store = context.config.modules.memory.impl
    await memory_store.add_direct(
      context=context,
      data=data,
    )


class MemorySearchToolServer(ToolServer):
  def __init__(self) -> None:
    super().__init__("knowledge_search")

  @override
  async def call_tool(self, bus: EventBus, query: str) -> Any:
    context = bus.context
    memory_store = context.config.modules.memory.impl
    limit = context.config.tools.knowledge_search.limit
    result = await memory_store.search(
      context=context, query=query, limit=limit
    )
    return [memory.model_dump(exclude={"id", "created_at"}, exclude_defaults=True) for memory in result]
