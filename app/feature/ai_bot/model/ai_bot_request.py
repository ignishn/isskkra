from dataclasses import dataclass
from typing import Any

from app.feature.encode.model import Message


@dataclass
class AiBotRequest:
  params: "Config.Modules.AiBot.Params"  # type: ignore
  instructions: str | list[Message] | None = None
  user_id: str | None = None
  system_prompt: str | None = None
  response_type: Any | None = None
