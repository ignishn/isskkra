import asyncio
import json
import os
import subprocess
from pathlib import Path
from threading import Lock
from typing import Any, Self

from loguru import logger
from watchfiles import awatch

from app.core.shared import merge_dicts


class ConfigProvider:
  def __init__(
    self,
    main_config_path: str,
    secrets_config_path: str | None = None,
    overrides: dict | None = None,
  ):
    if not os.path.exists(main_config_path):
      raise ValueError(f"Main config {main_config_path} does not exist")
    self.lock = Lock()
    self.main_config_path = main_config_path
    self.dir_config_path = Path(main_config_path).parent
    self.overrides = overrides

    self._cache = dict()
    self._cache_sub = dict()

  async def __aenter__(self) -> Self:
    self._watch_task = asyncio.create_task(self._watch_loop())
    return self

  async def __aexit__(self, exc_type, exc, tb):
    self._watch_task.cancel()

  async def _watch_loop(self):
    async for changes in awatch(self.dir_config_path):
      logger.info(f"Config changes detected: {changes}")
      self._update_cache()

  def get(self) -> dict:
    self._update_cache()
    return self._cache

  def get_subscriptions(self) -> set[str]:
    subs = self.get()
    return set(set(subs.keys()) - {"__global__"})

  def get_for_subscription(self, sub: str) -> Any:
    with self.lock:
      return self._cache_sub[sub]

  def merge_subscription(self, sub, config):
    result = config["__global__"]
    if config[sub] is not None:
      result = merge_dicts(config["__global__"], config[sub])
    from app.core.model.keys import Config

    final_config = Config.model_validate(result)
    final_config.channel = sub
    return final_config

  def _update_cache(self):
    with self.lock:
      logger.info("Updating config cache")
      with logger.catch("Failed to update config"):
        main_config = self._load_config(self.main_config_path)
      self._cache = main_config
      for key in self._cache.keys():
        if key != "__global__":
          self._cache_sub[key] = self.merge_subscription(key, main_config)

  def _load_config(self, path: str) -> dict:
    result = subprocess.run(
      [
        "nix",
        "eval",
        "--extra-experimental-features",
        "nix-command",
        "--json",
        "--impure",
        "--file",
        path,
        "--show-trace"
      ],
      check=True,
      stdout=subprocess.PIPE,
      encoding="utf-8",
    )
    return json.loads(result.stdout)
