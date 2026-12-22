from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

TaskStatus = Literal[
  "queued",
  "running",
  "completed",
  "failed",
  "cancelled",
  "timed_out",
]


class TaskProgress(BaseModel):
  step: int = 0
  stage: str = "queued"
  last_tool: str | None = None
  last_message: str = ""
  updated_at: datetime = Field(default_factory=datetime.now)


class SandboxTask(BaseModel):
  task_id: str
  prompt: str
  runner: str
  status: TaskStatus = "queued"
  created_at: datetime = Field(default_factory=datetime.now)
  started_at: datetime | None = None
  finished_at: datetime | None = None
  requested_by: str | None = None
  reply_to_message_id: str | None = None
  progress: TaskProgress = Field(default_factory=TaskProgress)
  summary: str = ""
  error: str | None = None
  artifacts: list[str] = Field(default_factory=list)
  exit_code: int | None = None

  def elapsed_seconds(self, now: datetime | None = None) -> float:
    ref = self.finished_at or now or datetime.now()
    start = self.started_at or self.created_at
    return max(0.0, (ref - start).total_seconds())


class SandboxExecResult(BaseModel):
  exit_code: int
  stdout: str = ""
  stderr: str = ""
  timed_out: bool = False
  cancelled: bool = False
