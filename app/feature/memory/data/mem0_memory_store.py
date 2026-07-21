from datetime import datetime
from typing import Any, override

from loguru import logger
from mem0 import AsyncMemory

from app.core.model.context import StreamContext
from app.feature.memory.domain.memory_store import MemoryStore
from app.feature.memory.model.memory import Memory


class Mem0MemoryStore(MemoryStore):
  @override
  async def add_from_messages(
    self,
    context: StreamContext,
    data: list[dict[str, str]] | str,
  ):
    memory = await self._get_memory(context)
    prompt = context.config.modules.memory.llm.prompt
    logger.info(f"Adding memory with infer with data: {data}")
    await memory.add(
      data, agent_id=context.config.channel, prompt=prompt, infer=True
    )

  @override
  async def add_direct(
    self,
    context: StreamContext,
    data: str
  ):
    memory = await self._get_memory(context)
    prompt = context.config.modules.memory.llm.prompt
    logger.info(f"Adding memory directly with data: {data}")
    await memory.add(
      {
        "role": "user",
        "content": data
      }, agent_id=context.config.channel, prompt=prompt, infer=False
    )

  @override
  async def search(
    self, context: StreamContext, query: str, limit: int
  ) -> list[Memory]:
    logger.info(f"Searching memory with query: {query} and limit: {limit}")
    memory = await self._get_memory(context)
    results = await memory.search(
      query, agent_id=context.config.channel, limit=limit
    )
    memory_results = self._search_results_to_memory(results)
    logger.info(f"Memory search results: {memory_results}")
    return memory_results

  def _search_results_to_memory(self, results: dict[str, Any]) -> list[Memory]:
    memories = results["results"]
    return list(
      map(
        lambda mem: Memory(
          id=mem["id"],
          memory=mem["memory"],
          created_at=datetime.fromisoformat(mem["created_at"]),
        ),
        memories,
      )
    )

  async def _get_memory(self, context: StreamContext) -> AsyncMemory:
    config = context.config
    memory_config = {
      "vector_store": {
        "provider": config.modules.memory.vectordb.provider,
        "config": {
          "collection_name": config.modules.memory.vectordb.collection_name,
          "host": config.modules.memory.vectordb.host,
          "port": config.modules.memory.vectordb.port,
          "embedding_model_dims": config.modules.memory.vectordb.embedding_dims,
        },
      },
      "llm": {
        "provider": config.modules.memory.llm.provider,
        "config": {
          "model": config.modules.memory.llm.model,
          "temperature": config.modules.memory.llm.temperature,
          "max_tokens": config.modules.memory.llm.max_tokens,
          "api_key": config.modules.memory.llm.api_key,
          "openai_base_url": config.modules.memory.llm.base_url,
        },
      },
      "embedder": {
        "provider": config.modules.memory.embedding.provider,
        "config": {
          "model": config.modules.memory.embedding.model,
          "ollama_base_url": config.modules.memory.embedding.base_url,
        },
      },
    }

    return await AsyncMemory.from_config(memory_config)
