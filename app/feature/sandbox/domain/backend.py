import asyncio
from abc import ABC, abstractmethod
from collections.abc import Callable
from pathlib import Path

from app.feature.sandbox.model import SandboxExecResult


class SandboxBackend(ABC):
  @abstractmethod
  async def ensure_started(
    self,
    *,
    workspace_host_path: Path,
    config_host_path: Path,
    starter_skills_host_path: Path,
    proxy_sock_dir: Path,
    novnc_sock_dir: Path,
    local_proxy_port: int = 3128,
  ) -> None:
    """Start or verify the isolated sandbox environment."""

  @abstractmethod
  async def exec_command(
    self,
    cmd: list[str],
    *,
    cwd: str = "/workspace",
    env: dict[str, str] | None = None,
    timeout: float | None = None,
    on_stdout_line: Callable[[str], None] | None = None,
    cancel_event: asyncio.Event | None = None,
  ) -> SandboxExecResult:
    """Execute a command inside the sandbox with optional streaming & cancel."""

  @abstractmethod
  async def is_running(self) -> bool:
    """Return True if the sandbox backend container/instance is running."""

  @abstractmethod
  async def close_local(self) -> None:
    """Release host-side sockets/forwarders without necessarily removing the container."""

  @abstractmethod
  async def stop(self) -> None:
    """Stop and clean up the sandbox backend and all host-side resources."""
