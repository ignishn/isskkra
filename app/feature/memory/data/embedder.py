from typing import Literal

import numpy as np
from google import genai
from google.genai import types as genai_types
from loguru import logger
from openai import AsyncOpenAI

from app.core.model import StreamContext


def _normalize_vec(vec: list[float] | np.ndarray) -> np.ndarray:
  arr = np.asarray(vec, dtype=np.float32)
  norm = float(np.linalg.norm(arr))
  return arr / norm if norm > 0.0 else arr


def pack_embedding(vec: list[float] | np.ndarray) -> bytes:
  return _normalize_vec(vec).tobytes()


def unpack_embedding(blob: bytes | None) -> np.ndarray | None:
  if not blob:
    return None
  arr = np.frombuffer(blob, dtype=np.float32)
  return arr if arr.size else None


def cosine_similarity_normalized(a: np.ndarray, b: np.ndarray) -> float:
  return float(np.dot(a, b)) if a.shape == b.shape else 0.0


class MemoryEmbedder:
  """Multilingual embedding client supporting Gemini, OpenAI-compatible, or disabled mode."""

  def __init__(self) -> None:
    self._gemini: dict[str, genai.Client] = {}
    self._openai: dict[tuple[str, str], AsyncOpenAI] = {}

  async def close(self) -> None:
    for client in list(self._openai.values()):
      try:
        await client.close()
      except Exception:
        pass
    self._openai.clear()
    for client in list(self._gemini.values()):
      try:
        aio = getattr(client, "aio", None)
        if aio is not None and hasattr(aio, "aclose"):
          await aio.aclose()
      except Exception:
        pass
    self._gemini.clear()

  async def embed(
    self,
    context: StreamContext,
    text: str,
    purpose: Literal["document", "query"] = "document",
  ) -> np.ndarray | None:
    clean = text.strip()
    emb_cfg = getattr(context.config.modules.memory, "embedding", None)
    if not clean or emb_cfg is None:
      return None

    provider = (getattr(emb_cfg, "provider", "none") or "none").strip().lower()
    model = getattr(emb_cfg, "model", "") or ""
    dims = getattr(emb_cfg, "dims", None)
    if provider in ("none", "disabled", "off", "") or not model:
      return None

    try:
      if provider == "gemini":
        api_key = getattr(emb_cfg, "api_key", "") or ""
        if not api_key:
          return None
        client = self._gemini.setdefault(
          api_key,
          genai.Client(api_key=api_key, http_options=genai_types.HttpOptions(timeout=8000)),
        )
        cfg = {"task_type": "RETRIEVAL_QUERY" if purpose == "query" else "RETRIEVAL_DOCUMENT"}
        if dims:
          cfg["output_dimensionality"] = dims
        res = await client.aio.models.embed_content(
          model=model, contents=clean, config=genai_types.EmbedContentConfig(**cfg)
        )
        embs = getattr(res, "embeddings", None)
        return _normalize_vec(embs[0].values) if embs and embs[0].values else None

      if provider in ("openai", "ollama", "llama_cpp", "openai_compat"):
        base_url = (getattr(emb_cfg, "base_url", "") or "").rstrip("/")
        if provider == "ollama" and base_url and not base_url.endswith("/v1"):
          base_url += "/v1"
        api_key = getattr(emb_cfg, "api_key", "") or "not-needed"
        client = self._openai.setdefault(
          (base_url, api_key),
          AsyncOpenAI(api_key=api_key, base_url=base_url or None, timeout=8.0, max_retries=1),
        )
        kwargs: dict = {"model": model, "input": clean}
        if dims and "openai" in (base_url or "openai"):
          kwargs["dimensions"] = dims
        res = await client.embeddings.create(**kwargs)
        return _normalize_vec(res.data[0].embedding) if res.data else None

      logger.warning(f"Unsupported memory embedding provider: {provider}")
    except Exception as exc:
      logger.warning(f"Memory embedding failed (provider={provider}, model={model}): {exc}")
    return None
