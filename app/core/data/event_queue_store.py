import json
import os
from pathlib import Path
from typing import Any

from loguru import logger
from pydantic import BaseModel

from app.core.model.event import Modality, StreamEvent
from app.core.shared import import_class
from app.feature.ai_bot.domain import AiBot
from app.feature.ai_bot.model import AiBotEvent


def _class_path(cls: type) -> str:
  return f"{cls.__module__}.{cls.__qualname__}"


def _should_persist(event: StreamEvent) -> bool:
  if event.__metadata__.platform == "sandbox":
    return False
  return isinstance(event.__metadata__.modality, Modality.Text)


def serialize_event(event: StreamEvent) -> dict[str, Any] | None:
  if not _should_persist(event):
    return None

  data = event.model_dump(mode="json", exclude={"options": {"extras"}})
  extras_serialized: list[dict[str, Any]] = []
  for key, val in event.options.extras.items():
    if isinstance(key, type):
      key_entry: dict[str, Any] = {"key_type": _class_path(key)}
    elif isinstance(key, str):
      key_entry = {"key_str": key}
    else:
      continue

    if isinstance(val, BaseModel):
      key_entry["val_type"] = _class_path(type(val))
      key_entry["val"] = val.model_dump(mode="json")
    else:
      try:
        json.dumps(val)
      except TypeError:
        continue
      key_entry["val_type"] = None
      key_entry["val"] = val

    extras_serialized.append(key_entry)

  return {
    "event_type": _class_path(type(event)),
    "data": data,
    "extras": extras_serialized,
  }


def deserialize_event(record: dict[str, Any]) -> StreamEvent | None:
  event_type_path = record.get("event_type")
  if not isinstance(event_type_path, str):
    return None

  event_cls = import_class(event_type_path)
  if event_cls is None or not issubclass(event_cls, StreamEvent):
    logger.warning(f"Unknown persisted event type: {event_type_path}")
    return None

  event: StreamEvent = event_cls.model_validate(record.get("data", {}))
  for entry in record.get("extras", []):
    if "key_type" in entry:
      key = import_class(entry["key_type"])
      if key is None:
        continue
    elif "key_str" in entry:
      key = entry["key_str"]
    else:
      continue

    val_type_path = entry.get("val_type")
    raw_val = entry.get("val")
    if isinstance(val_type_path, str):
      val_cls = import_class(val_type_path)
      if val_cls is None or not issubclass(val_cls, BaseModel):
        continue
      val = val_cls.model_validate(raw_val)
    else:
      val = raw_val

    event.options.extras[key] = val

  return event


def _sanitize_tool_call_pairs(events: list[StreamEvent]) -> list[StreamEvent]:
  """Drop orphaned function_call / function_call_output AiTurns so LLM APIs stay valid."""
  call_ids: set[str] = set()
  output_ids: set[str] = set()
  for ev in events:
    if isinstance(ev, AiBotEvent.AiTurn):
      item = ev.options.extras.get(AiBot)
      if isinstance(item, dict):
        item_type = item.get("type")
        cid = item.get("call_id")
        if item_type == "function_call" and isinstance(cid, str):
          call_ids.add(cid)
        elif item_type == "function_call_output" and isinstance(cid, str):
          output_ids.add(cid)

  matched_ids = call_ids & output_ids
  cleaned: list[StreamEvent] = []
  for ev in events:
    if isinstance(ev, AiBotEvent.AiTurn):
      item = ev.options.extras.get(AiBot)
      if isinstance(item, dict):
        item_type = item.get("type")
        cid = item.get("call_id")
        if item_type in ("function_call", "function_call_output") and cid not in matched_ids:
          continue
    cleaned.append(ev)
  return cleaned


class JsonlEventQueueStore:
  def __init__(self, path: Path, max_size: int = 200):
    self._path = path
    self._max_size = max_size
    self._written_lines = 0
    self._path.parent.mkdir(parents=True, exist_ok=True)

  @property
  def path(self) -> Path:
    return self._path

  def load(self) -> list[StreamEvent]:
    if not self._path.exists():
      return []

    events: list[StreamEvent] = []
    line_count = 0
    try:
      with self._path.open("r", encoding="utf-8") as f:
        for line_no, raw_line in enumerate(f, start=1):
          line = raw_line.strip()
          if not line:
            continue
          line_count += 1
          try:
            record = json.loads(line)
            event = deserialize_event(record)
            if event is not None:
              events.append(event)
          except Exception as exc:
            logger.warning(
              f"Skipping corrupted event line {line_no} in {self._path}: {exc}"
            )
    except Exception as exc:
      logger.error(f"Failed to load persisted events from {self._path}: {exc}")
      return []

    self._written_lines = line_count
    if len(events) > self._max_size:
      events = events[-self._max_size:]
    events = _sanitize_tool_call_pairs(events)
    logger.info(f"Loaded {len(events)} persisted events from {self._path}")
    return events

  def append(self, event: StreamEvent) -> None:
    record = serialize_event(event)
    if record is None:
      return
    try:
      with self._path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")
      self._written_lines += 1
    except Exception as exc:
      logger.error(f"Failed to append event to {self._path}: {exc}")

  def rewrite(self, events: list[StreamEvent]) -> None:
    trimmed = events[-self._max_size:] if len(events) > self._max_size else events
    tmp_path = self._path.with_suffix(self._path.suffix + ".tmp")
    written = 0
    try:
      with tmp_path.open("w", encoding="utf-8") as f:
        for ev in trimmed:
          record = serialize_event(ev)
          if record is not None:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
            written += 1
      os.replace(tmp_path, self._path)
      self._written_lines = written
    except Exception as exc:
      logger.error(f"Failed to rewrite events to {self._path}: {exc}")
      if tmp_path.exists():
        tmp_path.unlink(missing_ok=True)

  def maybe_compact(self, events: list[StreamEvent]) -> None:
    if self._written_lines > self._max_size * 2:
      self.rewrite(events)
