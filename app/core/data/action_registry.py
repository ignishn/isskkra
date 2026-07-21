import asyncio
from typing import Any

from app.core.model import Action


class ActionRegistry:
  def __init__(self, actions: list[Action]):
    self._actions = actions

  def register(self, action: Action):
    self._actions.append(action)

  def unregister(self, action: Action):
    self._actions.remove(action)

  async def __call__(self, input: Any) -> Any | None:
    tasks = [action(input) for action in self._actions]
    results = await asyncio.gather(*tasks)
    for result in results:
      if result is not None:
        return result
    return None
