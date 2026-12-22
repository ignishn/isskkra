import asyncio
import hashlib
import json
import re
import secrets
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from loguru import logger

from app.core.model import EventBus, StreamContext
from app.feature.sandbox.data.cli_runners import get_cli_runner
from app.feature.sandbox.data.docker_backend import DockerSandboxBackend
from app.feature.sandbox.data.egress_proxy import SandboxEgressProxy
from app.feature.sandbox.data.workspace import SandboxWorkspace, safe_read_regular_file
from app.feature.sandbox.domain import CliAgentRunner, SandboxBackend
from app.feature.sandbox.model import (
  SandboxEvent,
  SandboxTask,
  TaskProgress,
  wrap_untrusted_sandbox_output,
)

_SLUG_RE = re.compile(r"[^a-zA-Z0-9_-]+")
_LOCAL_PROXY_PORT = 3128
_MAX_HISTORY = 50


def _slug(raw: str) -> str:
  text = (raw or "default").strip()
  base = _SLUG_RE.sub("-", text.lower()).strip("-") or "default"
  digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:6]
  return f"{base[:32]}-{digest}"


@dataclass
class SandboxRuntimeCache:
  manager: "SandboxManager | None" = None


class SandboxManager:
  """Orchestrates per-channel isolated sandbox container, async CLI tasks, and EventBus handback."""

  def __init__(
    self,
    *,
    backend: SandboxBackend | None = None,
    runner: CliAgentRunner | None = None,
    proxy: SandboxEgressProxy | None = None,
    workspace: SandboxWorkspace | None = None,
    clock: Callable[[], datetime] = datetime.now,
  ) -> None:
    self._backend = backend
    self._injected_runner = runner
    self._proxy = proxy
    self._workspace = workspace
    self._clock = clock
    self._start_lock = asyncio.Lock()
    self._started = False
    self._tasks: dict[str, SandboxTask] = {}
    self._order: deque[str] = deque()
    self._jobs: dict[str, asyncio.Task] = {}
    self._cancels: dict[str, asyncio.Event] = {}
    self._last_delegated: datetime | None = None
    self._stop_container_on_close = False

  def _cfg(self, context: StreamContext) -> Any:
    return getattr(context.config.modules, "sandbox", None)

  def _prune_history(self) -> None:
    while len(self._order) > _MAX_HISTORY:
      oldest = self._tasks.get(self._order[0])
      if oldest is not None and oldest.status in ("queued", "running"):
        break
      self._tasks.pop(self._order.popleft(), None)

  async def _ensure_ready(self, context: StreamContext) -> tuple[SandboxBackend, SandboxWorkspace, SandboxEgressProxy]:
    async with self._start_lock:
      cfg = self._cfg(context)
      if cfg is None or not cfg.enabled:
        raise RuntimeError("Sandbox is disabled")
      self._stop_container_on_close = bool(cfg.stop_container_on_shutdown)
      slug = _slug(context.config.channel or context.config.providers.twitch.sub or "default")

      if self._workspace is None:
        root = Path(cfg.workspace_root) if cfg.workspace_root else Path("storage") / slug / "sandbox"
        self._workspace = SandboxWorkspace(root)
      await asyncio.to_thread(self._workspace.ensure_initialized)

      if self._proxy is None:
        self._proxy = SandboxEgressProxy(
          unix_socket_path=self._workspace.proxy_sock_dir / "proxy.sock",
          llm_base_url=cfg.llm.base_url,
          llm_api_key=cfg.llm.api_key,
          upstream_proxy=cfg.upstream_proxy or None,
          exa_mcp_url=getattr(cfg, "exa_mcp_url", None) or None,
        )
      else:
        self._proxy.update_llm_upstream(
          llm_base_url=cfg.llm.base_url,
          llm_api_key=cfg.llm.api_key,
          upstream_proxy=cfg.upstream_proxy or None,
          exa_mcp_url=getattr(cfg, "exa_mcp_url", None) or None,
        )
      if not self._started:
        await self._proxy.start()
        self._started = True

      if self._backend is None:
        self._backend = DockerSandboxBackend(
          container_name=f"isskkra-sandbox-{slug}", image=cfg.image,
          memory_limit=cfg.memory_limit, cpu_limit=str(cfg.cpu_limit),
          pids_limit=cfg.pids_limit, shm_size=cfg.shm_size, novnc_port=cfg.novnc_port,
        )
      elif isinstance(self._backend, DockerSandboxBackend):
        self._backend.update_spec(
          image=cfg.image, memory_limit=cfg.memory_limit, cpu_limit=str(cfg.cpu_limit),
          pids_limit=cfg.pids_limit, shm_size=cfg.shm_size, novnc_port=cfg.novnc_port,
        )

      await self._backend.ensure_started(
        workspace_host_path=self._workspace.root,
        config_host_path=self._workspace.config_dir,
        starter_skills_host_path=self._workspace.starter_skills_dir,
        proxy_sock_dir=self._workspace.proxy_sock_dir,
        novnc_sock_dir=self._workspace.novnc_sock_dir,
        local_proxy_port=_LOCAL_PROXY_PORT,
      )
      return self._backend, self._workspace, self._proxy

  def _active_tasks(self) -> list[SandboxTask]:
    return [t for t in self._tasks.values() if t.status in ("queued", "running")]

  async def delegate_task(
    self, bus: EventBus, *, prompt: str, requested_by: str | None = None, reply_to_message_id: str | None = None
  ) -> SandboxTask | str:
    cfg = self._cfg(bus.context)
    if cfg is None or not cfg.enabled:
      return "Sandbox is currently disabled."
    clean = (prompt or "").strip()
    if not clean:
      return "Task prompt cannot be empty."

    now = self._clock()
    if cfg.cooldown_seconds > 0 and self._last_delegated is not None:
      rem = cfg.cooldown_seconds - (now - self._last_delegated).total_seconds()
      if rem > 0:
        return f"Sandbox is on cooldown. Try again in {max(1, int(round(rem)))}s."

    # Container is shared per channel, so serialize active tasks cleanly (1 at a time).
    active = self._active_tasks()
    if active:
      return f"Sandbox already has an active task ({active[0].task_id}). Check sandbox_status or cancel it first."

    runner = self._injected_runner or get_cli_runner(cfg.runner)
    task_id = f"t-{secrets.token_hex(4)}"
    task = SandboxTask(
      task_id=task_id, prompt=clean, runner=runner.name, status="queued",
      created_at=now, requested_by=requested_by, reply_to_message_id=reply_to_message_id,
      progress=TaskProgress(step=0, stage="queued", updated_at=now),
    )
    self._tasks[task_id] = task
    self._order.append(task_id)
    self._prune_history()
    self._last_delegated = now

    cancel_ev = asyncio.Event()
    self._cancels[task_id] = cancel_ev
    raw_bus = getattr(bus, "_bus", bus)
    self._jobs[task_id] = asyncio.create_task(self._execute_task(raw_bus, task, runner, cancel_ev))
    logger.info(f"Delegated sandbox task {task_id} (runner={runner.name}, by={requested_by})")
    return task

  async def _execute_task(
    self, bus: EventBus, task: SandboxTask, runner: CliAgentRunner, cancel_ev: asyncio.Event
  ) -> None:
    cfg = self._cfg(bus.context)
    task.status, task.started_at = "running", self._clock()
    task.progress.stage, task.progress.updated_at = "starting_sandbox", task.started_at
    stdout_tail = stderr_tail = ""
    workspace: SandboxWorkspace | None = None
    proxy: SandboxEgressProxy | None = None
    token: str | None = None

    try:
      backend, workspace, proxy = await self._ensure_ready(bus.context)
      if cancel_ev.is_set():
        task.status, task.summary = "cancelled", "Task was cancelled."
        return

      ok, used_mb = await asyncio.to_thread(workspace.check_disk_quota, cfg.disk_quota_mb)
      if not ok:
        raise RuntimeError(f"Sandbox disk quota exceeded ({used_mb:.1f} MB / {cfg.disk_quota_mb} MB)")

      # Prepare workspace dirs & git inside the container (zero host writes/git inside /workspace).
      prep_cmd = [
        "bash", "-c",
        f"mkdir -p /workspace/workspace /workspace/skills /workspace/proposals "
        f"/workspace/tasks/{task.task_id} /workspace/runs/{task.task_id} && "
        "if [ ! -d /workspace/.git ]; then "
        "git -C /workspace init -q && git -C /workspace config user.name isskkra-sandbox && "
        "git -C /workspace config user.email sandbox@isskkra.local; fi",
      ]
      await backend.exec_command(prep_cmd, cwd="/workspace", timeout=15.0, cancel_event=cancel_ev)
      if cancel_ev.is_set():
        task.status, task.summary = "cancelled", "Task was cancelled."
        return

      token = secrets.token_urlsafe(32)
      proxy.register_llm_token(token, allowed_model=cfg.llm.model, max_requests=max(20, int(cfg.max_turns) * 4))
      exa_proxy_url = f"http://127.0.0.1:{_LOCAL_PROXY_PORT}/mcp/exa" if getattr(cfg, "exa_mcp_url", None) else None
      async with self._start_lock:
        runner_env = await asyncio.to_thread(
          runner.prepare_config,
          config_dir_host=workspace.config_dir,
          config_dir_container="/etc/sandbox-config",
          llm_base_url=f"http://127.0.0.1:{_LOCAL_PROXY_PORT}/llm",
          llm_token=token,
          model=cfg.llm.model,
          exa_mcp_url=exa_proxy_url,
        )

      worker_prompt = (
        f"Task ID: {task.task_id}\nWorking directory: /workspace/workspace\n"
        f"Save files/screenshots in: /workspace/tasks/{task.task_id}/\n"
        f"Skills: /workspace/skills/ and /etc/sandbox-skills/\n"
        + ("For web search, prefer the `exa` MCP tools first.\n" if exa_proxy_url else "")
        + f"\nGoal:\n{task.prompt}\n\n"
        "Finish with a concise, factual summary of results and created file paths."
      )
      cmd = runner.build_command(
        task_id=task.task_id, prompt=worker_prompt, workdir="/workspace/workspace",
        output_dir=f"/workspace/runs/{task.task_id}", max_turns=cfg.max_turns,
        timeout_seconds=cfg.task_timeout_seconds,
      )
      task.progress.stage, task.progress.updated_at = "running_agent", self._clock()
      last_text = ""

      def _on_line(line: str) -> None:
        nonlocal last_text
        if t := runner.parse_stream_line(line, task.progress):
          last_text = t

      res = await backend.exec_command(
        cmd, cwd="/workspace/workspace", env=runner_env,
        timeout=float(cfg.task_timeout_seconds) + 15.0,
        on_stdout_line=_on_line, cancel_event=cancel_ev,
      )
      proxy.revoke_llm_token(token)
      token = None

      task.exit_code, stdout_tail, stderr_tail = res.exit_code, res.stdout[-4000:], res.stderr[-2000:]
      native_deadline = False
      if runner.name == "vibe" and res.exit_code == 3:
        if raw_exp := await asyncio.to_thread(safe_read_regular_file, workspace.runs_dir, (task.task_id, "export.json")):
          try:
            native_deadline = json.loads(raw_exp).get("outcome") == "deadline"
          except json.JSONDecodeError:
            pass

      if res.cancelled or cancel_ev.is_set():
        task.status, task.summary = "cancelled", "Task was cancelled."
      else:
        if res.timed_out or native_deadline:
          task.status, task.error = "timed_out", f"Timed out after {cfg.task_timeout_seconds}s"
          if native_deadline and not res.timed_out:
            await backend.stop()  # Recycle container so detached subshells cannot survive Vibe's deadline.
        elif res.exit_code == 0:
          task.status = "completed"
        else:
          task.status, task.error = "failed", f"Runner exited with code {res.exit_code}"
        task.summary = await asyncio.to_thread(
          runner.extract_final_summary, stdout=res.stdout, stderr=res.stderr,
          runs_dir_host=workspace.runs_dir, task_id=task.task_id, last_assistant_text=last_text,
        )

      task.artifacts = await asyncio.to_thread(workspace.collect_task_artifacts, task.task_id)
      if task.status == "completed":
        commit_cmd = [
          "bash", "-c",
          f'if [ -n "$(git -C /workspace status --porcelain -- skills 2>/dev/null)" ]; then '
          f'git -C /workspace add -- skills && git -C /workspace commit --no-verify -q -m "feat(skills): task {task.task_id}"; fi',
        ]
        await backend.exec_command(commit_cmd, cwd="/workspace", timeout=10.0)
    except asyncio.CancelledError:
      task.status, task.summary = "cancelled", "Task was cancelled."
      raise
    except Exception as exc:
      logger.exception(f"Sandbox task {task.task_id} crashed")
      task.status, task.error = "failed", type(exc).__name__
      task.summary = f"Sandbox task failed ({type(exc).__name__})."
    finally:
      if proxy is not None and token is not None:
        proxy.revoke_llm_token(token)
      task.finished_at = self._clock()
      task.progress.stage, task.progress.updated_at = task.status, task.finished_at
      self._jobs.pop(task.task_id, None)
      self._cancels.pop(task.task_id, None)
      self._prune_history()
      if workspace is not None:
        try:
          await asyncio.to_thread(
            workspace.write_trace, task.task_id,
            {"task": task.model_dump(mode="json"), "stdout_tail": stdout_tail, "stderr_tail": stderr_tail},
          )
        except Exception as exc:
          logger.warning(f"Failed to write trace for {task.task_id}: {exc}")
      if task.status != "cancelled":
        parts = [task.summary or task.error or ""]
        if task.artifacts:
          parts.append(f"Artifacts: {', '.join(task.artifacts[:5])}")
        bus.publish(SandboxEvent.TaskCompleted(
          task_id=task.task_id, status=task.status, prompt_preview=task.prompt[:160],
          summary=wrap_untrusted_sandbox_output("\n".join(p for p in parts if p)),
          artifacts=task.artifacts, requested_by=task.requested_by,
          reply_to_message_id=task.reply_to_message_id,
          elapsed_seconds=round(task.elapsed_seconds(task.finished_at), 1),
          timestamp=task.finished_at,
        ))

  def get_status(self, task_id: str | None = None) -> str:
    now = self._clock()
    if task_id:
      t = self._tasks.get(task_id.strip())
      return self._fmt(t, now, detailed=True) if t else f"No sandbox task found with id {task_id!r}."
    if not self._order:
      return "No sandbox tasks have been run yet."
    return "\n".join(
      self._fmt(self._tasks[tid], now, detailed=self._tasks[tid].status == "running")
      for tid in list(reversed(self._order))[:5] if tid in self._tasks
    )

  def _fmt(self, t: SandboxTask, now: datetime, *, detailed: bool = False) -> str:
    hdr = f"[{t.task_id}] status={t.status} runner={t.runner} elapsed={int(round(t.elapsed_seconds(now)))}s step={t.progress.step} stage={t.progress.stage}"
    if not detailed:
      return f"{hdr} | prompt={t.prompt[:80]!r}"
    untrusted = []
    if t.progress.last_tool:
      untrusted.append(f"last_tool: {t.progress.last_tool}")
    if t.status in ("queued", "running") and t.progress.last_message:
      untrusted.append(f"progress: {t.progress.last_message}")
    elif t.summary:
      untrusted.append(f"result: {t.summary}")
    if t.artifacts:
      untrusted.append(f"artifacts: {', '.join(t.artifacts[:5])}")
    parts = [hdr, f"prompt: {t.prompt[:160]}"]
    if untrusted:
      parts.append(wrap_untrusted_sandbox_output("\n".join(untrusted), max_chars=600))
    return "\n".join(parts)

  async def cancel_task(self, task_id: str | None = None) -> str:
    tid = task_id.strip() if task_id else (self._active_tasks()[-1].task_id if self._active_tasks() else None)
    if not tid:
      return "No active sandbox tasks to cancel."
    ev = self._cancels.get(tid)
    if ev is None:
      t = self._tasks.get(tid)
      return f"Task {tid} is already {t.status}." if t else f"No sandbox task found with id {tid!r}."
    ev.set()
    return f"Cancelling sandbox task {tid}."

  async def close(self) -> None:
    for ev in list(self._cancels.values()):
      ev.set()
    jobs = [j for j in self._jobs.values() if not j.done()]
    if jobs:
      _, pending = await asyncio.wait(jobs, timeout=3.0)
      for j in pending:
        j.cancel()
      if pending:
        await asyncio.gather(*pending, return_exceptions=True)
    self._jobs.clear()
    self._cancels.clear()
    if self._proxy is not None and self._started:
      await self._proxy.stop()
      self._started = False
    if self._backend is not None:
      await (self._backend.stop() if self._stop_container_on_close else self._backend.close_local())
