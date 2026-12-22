import re

from pydantic import Field

from app.core.model.event import StreamEvent, metadata

_SANDBOX_TAG = "untrusted_sandbox_output"
_TAG_ESCAPE_RE = re.compile(rf"(?i)<(/?\s*{_SANDBOX_TAG}\b)")


def wrap_untrusted_sandbox_output(text: str, *, max_chars: int = 1200) -> str:
  cleaned = (text or "").strip()
  if len(cleaned) > max_chars:
    cleaned = cleaned[: max_chars - 3].rstrip() + "..."
  cleaned = _TAG_ESCAPE_RE.sub(r"<\\\1", cleaned)
  return f"<{_SANDBOX_TAG}>\n{cleaned}\n</{_SANDBOX_TAG}>"


class SandboxEvent:
  @metadata(
    is_safe=True,
    is_system=True,
    ignorable=True,
    compactable=True,
    platform="sandbox",
  )
  class TaskCompleted(StreamEvent):
    task_id: str
    status: str
    prompt_preview: str
    summary: str
    artifacts: list[str] = Field(default_factory=list)
    requested_by: str | None = None
    reply_to_message_id: str | None = None
    elapsed_seconds: float = 0.0
