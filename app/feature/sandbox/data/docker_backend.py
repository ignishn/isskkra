import asyncio
import codecs
import json
import os
import shlex
import stat
from collections.abc import Callable
from pathlib import Path
from typing import override

from loguru import logger

from app.feature.sandbox.data.egress_proxy import close_writers, pipe_streams
from app.feature.sandbox.domain import SandboxBackend
from app.feature.sandbox.model import SandboxExecResult

_MAX_OUTPUT_CHARS = 256_000
_MAX_LINE_CHARS = 65_536


class DockerSandboxBackend(SandboxBackend):
  """Warm Docker container with --network=none, UDS egress/noVNC bridge, RO mounts, and cgroups."""

  def __init__(
    self,
    *,
    container_name: str,
    image: str = "isskkra-sandbox:latest",
    memory_limit: str = "4g",
    cpu_limit: str = "2.0",
    pids_limit: int = 256,
    shm_size: str = "2g",
    novnc_port: int | None = 0,
  ) -> None:
    self.container_name = container_name
    self._image = image
    self._memory_limit = memory_limit
    self._cpu_limit = cpu_limit
    self._pids_limit = pids_limit
    self._shm_size = shm_size
    self._novnc_port = novnc_port
    self._novnc_server: asyncio.AbstractServer | None = None
    self.bound_novnc_port: int | None = None
    self._novnc_writers: set[asyncio.StreamWriter] = set()

  def update_spec(self, *, image: str, memory_limit: str, cpu_limit: str, pids_limit: int, shm_size: str, novnc_port: int | None) -> None:
    self._image, self._memory_limit, self._cpu_limit = image, memory_limit, cpu_limit
    self._pids_limit, self._shm_size, self._novnc_port = pids_limit, shm_size, novnc_port

  async def _run_docker(self, *args: str, check: bool = True, timeout: float = 30.0) -> tuple[int, str, str]:
    proc = await asyncio.create_subprocess_exec(
      "docker", *args, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    try:
      out_b, err_b = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except TimeoutError:
      proc.kill()
      await proc.wait()
      raise RuntimeError(f"docker {' '.join(args[:2])} timed out")
    out, err = out_b.decode("utf-8", errors="replace").strip(), err_b.decode("utf-8", errors="replace").strip()
    rc = proc.returncode if proc.returncode is not None else -1
    if check and rc != 0:
      raise RuntimeError(f"docker {' '.join(args[:3])} failed ({rc}): {err or out}")
    return rc, out, err

  @override
  async def is_running(self) -> bool:
    rc, out, _ = await self._run_docker("inspect", "-f", "{{.State.Running}}", self.container_name, check=False)
    return rc == 0 and out.lower() == "true"

  async def _matches_spec(
    self, ws: Path, cfg: Path, skills: Path, proxy_dir: Path, novnc_dir: Path, proxy_port: int
  ) -> bool:
    rc, raw, _ = await self._run_docker("inspect", self.container_name, check=False)
    img_rc, img_id, _ = await self._run_docker("image", "inspect", "-f", "{{.Id}}", self._image, check=False)
    if rc != 0 or img_rc != 0 or not img_id:
      return False
    try:
      info = json.loads(raw)[0]
    except Exception:
      return False
    hc = info.get("HostConfig") or {}
    env = set(info.get("Config", {}).get("Env") or [])
    mounts = {m.get("Destination"): (m.get("Source"), bool(m.get("RW", True))) for m in (info.get("Mounts") or [])}
    expected_mounts = {
      "/workspace": (str(ws.resolve()), True),
      "/etc/sandbox-config": (str(cfg.resolve()), False),
      "/etc/sandbox-skills": (str(skills.resolve()), False),
      "/run/sandbox-proxy": (str(proxy_dir.resolve()), False),
      "/run/sandbox-novnc": (str(novnc_dir.resolve()), True),
    }
    return (
      bool(info.get("State", {}).get("Running"))
      and info.get("Image") == img_id
      and hc.get("NetworkMode") == "none"
      and hc.get("Init") is True
      and hc.get("Privileged") is not True
      and not hc.get("CapAdd")
      and not hc.get("SecurityOpt")
      and hc.get("PidsLimit") == self._pids_limit
      and f"HTTP_PROXY=http://127.0.0.1:{proxy_port}" in env
      and f"SANDBOX_ENABLE_NOVNC={'1' if self._novnc_port is not None else '0'}" in env
      and mounts == expected_mounts
    )

  async def _is_bridge_ready(self, port: int) -> bool:
    cmd = (
      f"for i in $(seq 1 30); do python3 -c \"import socket; s=socket.create_connection(('127.0.0.1',{port}),0.2); s.close()\" "
      "2>/dev/null && exit 0; sleep 0.1; done; exit 1"
    )
    rc, _, _ = await self._run_docker("exec", self.container_name, "bash", "-c", cmd, check=False, timeout=10.0)
    return rc == 0

  @override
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
    if await self._matches_spec(
      workspace_host_path, config_host_path, starter_skills_host_path, proxy_sock_dir, novnc_sock_dir, local_proxy_port
    ) and await self._is_bridge_ready(local_proxy_port):
      await self._ensure_novnc(novnc_sock_dir)
      return

    await self.close_local()
    await self._run_docker("rm", "-f", self.container_name, check=False)

    proxy_url = f"http://127.0.0.1:{local_proxy_port}"
    env_vars = {
      "HTTP_PROXY": proxy_url, "HTTPS_PROXY": proxy_url, "http_proxy": proxy_url, "https_proxy": proxy_url,
      "NO_PROXY": "127.0.0.1,localhost", "no_proxy": "127.0.0.1,localhost",
      "SANDBOX_LOCAL_PROXY_PORT": str(local_proxy_port),
      "SANDBOX_ENABLE_NOVNC": "1" if self._novnc_port is not None else "0",
    }
    args = [
      "run", "-d", "--name", self.container_name, "--hostname", "isskkra-sandbox",
      "--init", "--network", "none",
      "--shm-size", self._shm_size, "--memory", self._memory_limit,
      "--cpus", str(self._cpu_limit), "--pids-limit", str(self._pids_limit),
      "-v", f"{workspace_host_path.resolve()}:/workspace",
      "-v", f"{config_host_path.resolve()}:/etc/sandbox-config:ro",
      "-v", f"{starter_skills_host_path.resolve()}:/etc/sandbox-skills:ro",
      "-v", f"{proxy_sock_dir.resolve()}:/run/sandbox-proxy:ro",
      "-v", f"{novnc_sock_dir.resolve()}:/run/sandbox-novnc",
      *[item for k, v in env_vars.items() for item in ("-e", f"{k}={v}")],
      self._image,
    ]
    logger.info(f"Starting sandbox container {self.container_name} (image={self._image}, network=none)")
    await self._run_docker(*args, timeout=60.0)
    if not await self._is_bridge_ready(local_proxy_port):
      raise RuntimeError("Sandbox UDS proxy bridge failed to become ready")
    await self._ensure_novnc(novnc_sock_dir)

  async def _ensure_novnc(self, novnc_sock_dir: Path) -> None:
    if self._novnc_port is None:
      await self.close_local()
      return
    if self._novnc_server is not None:
      if self._novnc_port == 0 or self.bound_novnc_port == self._novnc_port:
        return
      await self.close_local()

    dir_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    path_flags = getattr(os, "O_PATH", os.O_RDONLY) | getattr(os, "O_NOFOLLOW", 0)

    async def _forward(cr: asyncio.StreamReader, cw: asyncio.StreamWriter) -> None:
      self._novnc_writers.add(cw)
      rw: asyncio.StreamWriter | None = None
      dfd = sfd = None
      try:
        dfd = os.open(str(novnc_sock_dir), dir_flags)
        sfd = os.open("novnc.sock", path_flags, dir_fd=dfd)
        if not stat.S_ISSOCK(os.fstat(sfd).st_mode):
          return
        rr, rw = await asyncio.wait_for(asyncio.open_unix_connection(f"/proc/self/fd/{sfd}"), timeout=5.0)
        os.close(sfd)
        sfd = None
        os.close(dfd)
        dfd = None
        self._novnc_writers.add(rw)
        await asyncio.gather(
          pipe_streams(cr, rw, idle_timeout=300.0),
          pipe_streams(rr, cw, idle_timeout=300.0),
          return_exceptions=True,
        )
      except (OSError, TimeoutError):
        pass
      finally:
        for fd in (sfd, dfd):
          if fd is not None:
            try:
              os.close(fd)
            except OSError:
              pass
        self._novnc_writers.discard(cw)
        if rw is not None:
          self._novnc_writers.discard(rw)
        await close_writers(rw, cw)

    try:
      self._novnc_server = await asyncio.start_server(_forward, host="127.0.0.1", port=self._novnc_port)
      self.bound_novnc_port = int(self._novnc_server.sockets[0].getsockname()[1])
      logger.info(f"Sandbox noVNC forwarded on http://127.0.0.1:{self.bound_novnc_port}/vnc.html")
    except OSError as exc:
      logger.warning(f"Could not bind local noVNC port {self._novnc_port}: {exc}")

  @override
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
    if cancel_event is not None and cancel_event.is_set():
      return SandboxExecResult(exit_code=-15, cancelled=True)

    docker_args = [
      "docker", "exec", "-w", cwd,
      *[item for k, v in (env or {}).items() for item in ("-e", f"{k}={v}")],
      self.container_name, "setsid", "-w", "bash", "-c",
      f"exec {' '.join(shlex.quote(a) for a in cmd)}",
    ]
    proc = await asyncio.create_subprocess_exec(
      *docker_args, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    out_tail = err_tail = ""

    async def _drain(stream: asyncio.StreamReader | None, is_stdout: bool) -> None:
      nonlocal out_tail, err_tail
      if stream is None:
        return
      dec = codecs.getincrementaldecoder("utf-8")("replace")
      pending = ""
      while True:
        chunk = await stream.read(8192)
        text = dec.decode(chunk or b"", final=not chunk)
        if text:
          if is_stdout:
            out_tail = (out_tail + text)[-_MAX_OUTPUT_CHARS:]
            if on_stdout_line is not None:
              pending += text
              while "\n" in pending:
                line, pending = pending.split("\n", 1)
                try:
                  on_stdout_line(line)
                except Exception:
                  pass
              if len(pending) > _MAX_LINE_CHARS:
                pending = pending[-_MAX_LINE_CHARS:]
          else:
            err_tail = (err_tail + text)[-_MAX_OUTPUT_CHARS:]
        if not chunk:
          break
      if is_stdout and on_stdout_line is not None and pending.strip():
        try:
          on_stdout_line(pending)
        except Exception:
          pass

    out_t = asyncio.create_task(_drain(proc.stdout, True))
    err_t = asyncio.create_task(_drain(proc.stderr, False))
    wait_t = asyncio.create_task(proc.wait())
    cancel_t = asyncio.create_task(cancel_event.wait()) if cancel_event is not None else None
    timed_out = cancelled = False

    async def _abort() -> None:
      await self.stop()  # Recycle container so detached setsid children cannot survive.
      if proc.returncode is None:
        try:
          proc.terminate()
          await asyncio.wait_for(proc.wait(), timeout=3.0)
        except (TimeoutError, ProcessLookupError):
          try:
            proc.kill()
            await proc.wait()
          except ProcessLookupError:
            pass

    try:
      waiters = {wait_t} | ({cancel_t} if cancel_t else set())
      done, pending = await asyncio.wait(waiters, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
      if not done:
        timed_out = True
      elif cancel_t is not None and cancel_t in done and wait_t not in done:
        cancelled = True
      if timed_out or cancelled:
        await _abort()
      for p in pending:
        p.cancel()
      await asyncio.gather(out_t, err_t, wait_t, return_exceptions=True)
    except asyncio.CancelledError:
      await _abort()
      for t in (out_t, err_t, wait_t, cancel_t):
        if t is not None and not t.done():
          t.cancel()
      await asyncio.gather(*(t for t in (out_t, err_t, wait_t, cancel_t) if t), return_exceptions=True)
      raise
    finally:
      if cancel_t is not None and not cancel_t.done():
        cancel_t.cancel()

    return SandboxExecResult(
      exit_code=proc.returncode if proc.returncode is not None else -1,
      stdout=out_tail, stderr=err_tail, timed_out=timed_out, cancelled=cancelled,
    )

  @override
  async def close_local(self) -> None:
    for w in list(self._novnc_writers):
      try:
        w.close()
      except OSError:
        pass
    self._novnc_writers.clear()
    if self._novnc_server is not None:
      self._novnc_server.close()
      try:
        await asyncio.wait_for(self._novnc_server.wait_closed(), timeout=3.0)
      except TimeoutError:
        pass
      self._novnc_server = None
    self.bound_novnc_port = None

  @override
  async def stop(self) -> None:
    await self.close_local()
    rc, _, err = await self._run_docker("rm", "-f", self.container_name, check=False, timeout=15.0)
    if rc != 0 and "no such container" not in err.lower():
      logger.warning(f"Failed to remove sandbox container {self.container_name}: {err}")
