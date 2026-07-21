from typing import Literal
from pydantic import BaseModel


class ToolDescription(BaseModel):
  name: str
  description: str
  tool_type: Literal["http", "sse", "local", "func"] = "func"
  url: str | None = None
  headers: dict[str, str] | None = None
  timeout: int | None = None
  requires_approval: bool | None = None
  command: str | None = None
  args: list[str] | None = None
  allowed_tools: list[str] | None = None
  denied_tools: list[str] | None = None
