import asyncio
from collections import defaultdict
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator, Callable, Type, TypeVar, override

import aiofiles
from loguru import logger
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.model import BaseDbModel, Cache, CacheKey

T = TypeVar('T')

class CacheImpl(Cache):
  def __init__(self, loaders: dict[Type, Cache], default_loader: Cache):
    self._default_loader = default_loader
    self._loaders: dict[Type, Cache] = loaders
    self._cache: dict[Type, Any] = {}
    self._locks: dict[Any, asyncio.Lock] = defaultdict(asyncio.Lock)

  def _get_loader(self, cls: Type[T]) -> Cache:
    if existing := self._loaders.get(cls):
      return existing
    for key, value in self._loaders.items():
      if issubclass(cls, key):
        return value
    return self._default_loader

  @override
  @asynccontextmanager
  async def get(self, key: CacheKey[T], default: Callable[[], T], **kwargs) -> AsyncIterator[T | None]:
    async with self._locks[key]:
      class_key = key[0] if isinstance(key, tuple) else key
      loader = self._get_loader(class_key)
      async with loader.get(key, default, **kwargs) as value:
        yield value

  @override
  async def replace(self, key: CacheKey[T], value: T, **kwargs) -> None:
    async with self._locks[key]:
      class_key = key[0] if isinstance(key, tuple) else key
      loader = self._get_loader(class_key)
      await loader.replace(key, value, **kwargs)


S = TypeVar('S', bound=BaseModel)

class SerializableCache(Cache):
  def __init__(self, path: Path) -> None:
    self._configs_dir_path = path
    self._configs_dir_path.mkdir(parents=True, exist_ok=True)

  @override
  @asynccontextmanager
  async def get(self, key: CacheKey[S], default: Callable[[], S], **kwargs) -> AsyncIterator[S]:
    class_key = key[0] if isinstance(key, tuple) else key
    try:
      async with aiofiles.open(self._path_from_key(key), 'r+') as f:
        content = await f.read()
      model = class_key.model_validate_json(content)
    except FileNotFoundError:
      model = default()
    yield model
    await self._write(key, model)

  @override
  async def replace(self, key: CacheKey[S], value: S, **kwargs) -> None:
    await self._write(key, value)

  def _path_from_key(self, key: CacheKey[S]) -> Path:
    class_key = key[0] if isinstance(key, tuple) else key
    key_value = key[1:] if isinstance(key, tuple) else 1
    return self._configs_dir_path / f'{class_key.__name__}_{key_value}.json'

  async def _write(self, key: CacheKey[S], value: S):
    class_key = key[0] if isinstance(key, tuple) else key
    async with aiofiles.open(self._path_from_key(key), 'w') as f:
      await f.write(class_key.model_dump_json(value, indent=2))
      await f.flush()

D = TypeVar('D', bound=BaseDbModel)

class DbCache(Cache):
  def __init__(self) -> None:
    self._engine = create_async_engine('sqlite+aiosqlite:///db.sqlite', echo=True)
    self._sessionmaker = async_sessionmaker(bind=self._engine, autoflush=True)

  def __await__(self):
    async def closure():
      async with self._engine.begin() as conn:
        await conn.run_sync(BaseDbModel.metadata.create_all)
      return self
    return closure().__await__()

  @override
  @asynccontextmanager
  async def get(self, key: CacheKey[D], default: Callable[[], D], **kwargs) -> AsyncIterator[D]:
    async with self._sessionmaker.begin() as session:
      class_key = key[0] if isinstance(key, tuple) else key
      primary_key = key[1:] if isinstance(key, tuple) else 1
      obj = await session.get(class_key, primary_key)
      if obj is None:
        obj = default()
      yield obj

  @override
  async def replace(self, key: CacheKey[D], value: D, **kwargs) -> None:
    async with self._sessionmaker.begin() as session:
      await session.merge(value)
      await session.commit()

class RuntimeCache(Cache):
  def __init__(self) -> None:
    self._cache: dict[Any, Any] = {}
  @override
  @asynccontextmanager
  async def get(self, key: CacheKey[T], default: Callable[[], T], **kwargs) -> AsyncIterator[T]:
    logger.info(f"Current cache: {self._cache}")
    cache_key = (key, frozenset(kwargs.items()))
    if cache_key in self._cache:
      yield self._cache[cache_key]
    else:
      new_value = default()
      self._cache[cache_key] = new_value
      yield new_value

  @override
  async def replace(self, key: CacheKey[T], value: T, **kwargs) -> None:
    cache_key = (key, frozenset(kwargs.items()))
    self._cache[cache_key] = value
