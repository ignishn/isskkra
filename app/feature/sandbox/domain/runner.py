from abc import ABC, abstractmethod
from pathlib import Path

from app.feature.sandbox.model import TaskProgress


class CliAgentRunner(ABC):
  @property
  @abstractmethod
  def name(self) -> str:
    """Short identifier of the CLI agent (e.g. 'vibe', 'opencode')."""

  @abstractmethod
  def prepare_config(
    self,
    *,
    config_dir_host: Path,
    config_dir_container: str,
    llm_base_url: str,
    llm_token: str,
    model: str,
    exa_mcp_url: str | None = None,
  ) -> dict[str, str]:
    """Write runner config files atomically and return env vars for container exec."""

  @abstractmethod
  def build_command(
    self,
    *,
    task_id: str,
    prompt: str,
    workdir: str,
    output_dir: str,
    max_turns: int,
    timeout_seconds: int,
  ) -> list[str]:
    """Build the headless CLI command to execute inside the container."""

  @abstractmethod
  def parse_stream_line(
    self,
    line: str,
    progress: TaskProgress,
  ) -> str | None:
    """Parse one NDJSON stdout line, updating progress and returning text if any."""

  @abstractmethod
  def extract_final_summary(
    self,
    *,
    stdout: str,
    stderr: str,
    runs_dir_host: Path,
    task_id: str,
    last_assistant_text: str = "",
  ) -> str:
    """Extract a concise human-readable final summary after exit."""
