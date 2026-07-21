from datetime import datetime
from pathlib import Path
from typing import override

import aiofiles

from app.core.model import StreamContext
from app.feature.memory.domain import MemoryStore
from app.feature.memory.model import Memory


class SimpleMemoryStore(MemoryStore):
  @override
  async def add_from_messages(
    self,
    context: StreamContext,
    data: list[dict[str, str]],
  ):
    file_path = self._get_file_path(context)
    user_id = context.config.channel
    async with aiofiles.open(file_path, "a+") as f:
      for item in data:
        await f.write(f"{user_id}:{item}\n")

  @override
  async def add_direct(
    self,
    context: StreamContext,
    data: str,
  ):
    file_path = self._get_file_path(context)
    user_id = context.config.channel
    async with aiofiles.open(file_path, "a+") as f:
      await f.write(f"{user_id}:{data}\n")

  async def search(
    self, context: StreamContext, query: str, limit: int
  ) -> list[Memory]:
    file_path = self._get_file_path(context)
    results = []
    async with aiofiles.open(file_path, "r+") as f:
      async for line in f:
        results.append(
          Memory(memory=line.strip(), id="", created_at=datetime.now())
        )
    return results

  def _get_file_path(self, context: StreamContext) -> Path:
    path = Path(context.config.modules.memory.simple.file_path)
    path.touch(exist_ok=True)
    return path
