from abc import abstractmethod
from typing import Any, final

from app.core.model import EventBus, StreamContext
from app.feature.tool.model import ToolDescription


class ToolServer:
  def __init__(self, name: str) -> None:
    self._name = name

  def get_tool_description(self, bus: EventBus) -> ToolDescription:
    config = getattr(bus.subscription.value.config.tools, self._name)
    return ToolDescription(
      name=self._name,
      description=config.description,
      tool_type=config.tool_type,
      url=config.url,
      headers=config.headers,
      timeout=config.timeout,
      requires_approval=config.requires_approval,
      allowed_tools=config.allowed_tools,
      denied_tools=config.denied_tools,
    )

  @abstractmethod
  async def call_tool(self, bus: EventBus, **kwargs) -> Any:
    pass
