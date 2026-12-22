import asyncio
import json
import os
import stat
import struct
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import aiohttp
import pytest
from aiohttp import web

from app.core.data import CacheImpl, ConfigProvider
from app.core.data.cache_impl import RuntimeCache
from app.core.data.event_bus_impl import EventBusImpl
from app.core.data.event_queue_store import serialize_event
from app.core.data.filter.filter_registry import FilterRegistry
from app.core.model import EventBus, StreamContext
from app.core.model.event_queue import EventQueue
from app.feature.ai_bot.data.ai_bot_provider import AiBotProvider, _DirectorBusProxy
from app.feature.ai_bot.data.event_encoder_filter import EventEncoderFilter
from app.feature.ai_bot.data.openai_ai_bot import OpenAIBot
from app.feature.ai_bot.model import AiBotRequest
from app.feature.encode.data.events_encoder_impl import EventsEncoderImpl
from app.feature.sandbox.data.cli_runners import MistralVibeRunner, OpenCodeRunner
from app.feature.sandbox.data.egress_proxy import (
  SandboxEgressProxy,
  UpstreamProxyConfig,
  is_hostname_blocked,
  is_public_ip,
)
from app.feature.sandbox.data.sandbox_manager import SandboxManager, _slug
from app.feature.sandbox.data.sandbox_tools import (
  SandboxCancelToolServer,
  SandboxDelegateToolServer,
  SandboxStatusToolServer,
  get_live_sandbox_manager,
)
from app.feature.sandbox.data.workspace import SandboxWorkspace, safe_read_regular_file
from app.feature.sandbox.domain import SandboxBackend
from app.feature.sandbox.model import (
  SandboxEvent,
  SandboxExecResult,
  TaskProgress,
  wrap_untrusted_sandbox_output,
)


# ---------------------------------------------------------------------------
# Helpers & Fakes
# ---------------------------------------------------------------------------


class FakeBus:
  def __init__(self, context: StreamContext) -> None:
    self._ctx = context
    self.published: list[Any] = []

  @property
  def context(self) -> StreamContext:
    return self._ctx

  def publish(self, event: Any) -> None:
    self.published.append(event)


class FakeBackend(SandboxBackend):
  def __init__(self, handler: Callable[[list[str], dict[str, str] | None, asyncio.Event | None], Any]) -> None:
    self._handler = handler
    self.started = False
    self.stopped = 0
    self.commands: list[list[str]] = []

  async def is_running(self) -> bool:
    return self.started

  async def ensure_started(self, **kwargs: Any) -> None:
    self.started = True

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
    self.commands.append(cmd)
    res = self._handler(cmd, env, cancel_event)
    if asyncio.iscoroutine(res):
      res = await res
    if on_stdout_line and res.stdout:
      for line in res.stdout.splitlines():
        on_stdout_line(line)
    return res

  async def stop(self) -> None:
    self.stopped += 1
    self.started = False

  async def close_local(self) -> None:
    pass


@dataclass
class FakeSandboxCfg:
  impl: SandboxManager
  enabled: bool = True
  runner: str = "vibe"
  image: str = "isskkra-sandbox:latest"
  workspace_root: str = ""
  memory_limit: str = "2g"
  cpu_limit: str = "2.0"
  pids_limit: int = 256
  shm_size: str = "1g"
  disk_quota_mb: int = 1024
  task_timeout_seconds: int = 60
  max_turns: int = 10
  cooldown_seconds: int = 0
  novnc_port: int | None = None
  upstream_proxy: str = ""
  stop_container_on_shutdown: bool = False
  llm: Any = field(
    default_factory=lambda: SimpleNamespace(
      base_url="http://127.0.0.1:9999/v1", api_key="host-secret-key", model="gemini-3-flash"
    )
  )


def _make_bus(manager: SandboxManager, workspace: SandboxWorkspace, **cfg_kw: Any) -> FakeBus:
  cfg = FakeSandboxCfg(impl=manager, workspace_root=str(workspace.root), **cfg_kw)
  config = SimpleNamespace(
    channel="testchan",
    providers=SimpleNamespace(twitch=SimpleNamespace(sub="testchan")),
    modules=SimpleNamespace(sandbox=cfg),
  )
  ctx = StreamContext(_config_getter=lambda: config, cache=CacheImpl(loaders={}, default_loader=RuntimeCache()), event_queue=EventQueue(max_size=100))  # type: ignore[arg-type]
  return FakeBus(ctx)


async def _wait_for_task(manager: SandboxManager, task_id: str, timeout: float = 5.0) -> None:
  end = asyncio.get_running_loop().time() + timeout
  while asyncio.get_running_loop().time() < end:
    if manager._tasks[task_id].status not in ("queued", "running"):
      return
    await asyncio.sleep(0.02)
  raise AssertionError(f"Task {task_id} did not finish in time")


# ---------------------------------------------------------------------------
# 1. SSRF, IP validation & UpstreamProxyConfig
# ---------------------------------------------------------------------------


def test_ip_and_hostname_filtering() -> None:
  assert is_public_ip("8.8.8.8")
  assert is_public_ip("2606:4700:4700::1111")
  for bad in (
    "127.0.0.1", "10.0.0.1", "172.16.0.1", "192.168.1.1", "169.254.169.254",
    "100.64.0.1", "::1", "::ffff:127.0.0.1", "64:ff9b::8.8.8.8",
    "0x7f000001", "2130706433", "0177.0.0.1", "127.1",
  ):
    assert not is_public_ip(bad), f"Expected blocked IP: {bad}"

  assert not is_hostname_blocked("example.com")
  for bad_host in ("localhost", "foo.local", "service.internal", "127.0.0.1", "0x7f000001"):
    assert is_hostname_blocked(bad_host), f"Expected blocked host: {bad_host}"


def test_upstream_proxy_parse_sanitizes_errors() -> None:
  cfg = UpstreamProxyConfig.parse("socks5h://u:p@1.2.3.4:1080")
  assert cfg == UpstreamProxyConfig("socks5h", "1.2.3.4", 1080, "u", "p")
  with pytest.raises(ValueError) as exc:
    UpstreamProxyConfig.parse("ftp://secret_user:secret_pass@bad.host:21")
  assert "secret_user" not in str(exc.value)
  assert "secret_pass" not in str(exc.value)


# ---------------------------------------------------------------------------
# 2. SandboxEgressProxy security & LLM proxy invariants
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_egress_proxy_blocks_ssrf_and_enforces_llm_policy() -> None:
  seen_auth: list[str] = []
  gate = asyncio.Event()

  async def _chat(request: web.Request) -> web.Response:
    seen_auth.append(request.headers.get("Authorization", ""))
    await gate.wait()
    return web.json_response({"choices": [{"message": {"content": "ok"}}]})

  app = web.Application()
  app.router.add_post("/v1/chat/completions", _chat)
  runner = web.AppRunner(app)
  await runner.setup()
  site = web.TCPSite(runner, "127.0.0.1", 0)
  await site.start()
  upstream_port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]

  proxy = SandboxEgressProxy(
    bind_host="127.0.0.1",
    llm_base_url=f"http://127.0.0.1:{upstream_port}/v1",
    llm_api_key="real-host-api-key",
  )
  await proxy.start()
  proxy.register_llm_token("tok-1", allowed_model="gemini-3-flash", max_requests=1)

  try:
    async with aiohttp.ClientSession() as session:
      # Block LAN / metadata / non-canonical loopback
      for url in ("http://127.0.0.1:80/", "http://169.254.169.254/latest", "http://0x7f000001/"):
        async with session.get(url, proxy=proxy.proxy_url) as resp:
          assert resp.status == 403

      # Disallowed raw path traversal & model
      r_tr, w_tr = await asyncio.open_connection("127.0.0.1", proxy.port)
      w_tr.write(b"GET /llm/../secret HTTP/1.1\r\nHost: 127.0.0.1\r\nAuthorization: Bearer tok-1\r\n\r\n")
      await w_tr.drain()
      assert b"403" in await r_tr.readline()
      w_tr.close()
      await w_tr.wait_closed()

      hdrs = {"Authorization": "Bearer tok-1"}
      async with session.post(f"{proxy.llm_base_url}/chat/completions", headers=hdrs, json={"model": "wrong"}) as resp:
        assert resp.status == 403

      # Atomic 1-request grant under concurrent requests: exactly one 200 and one 429
      async def _call() -> int:
        async with session.post(
          f"{proxy.llm_base_url}/chat/completions", headers=hdrs, json={"model": "gemini-3-flash"}
        ) as resp:
          await resp.read()
          return resp.status

      t1 = asyncio.create_task(_call())
      t2 = asyncio.create_task(_call())
      await asyncio.sleep(0.05)
      gate.set()
      statuses = sorted(await asyncio.gather(t1, t2))
      assert statuses == [200, 429]
      assert seen_auth == ["Bearer real-host-api-key"]

    # Revocation mid-upload blocks forwarding even after headers passed initial check
    proxy.register_llm_token("tok-rev", allowed_model="gemini-3-flash", max_requests=5)
    r, w = await asyncio.open_connection("127.0.0.1", proxy.port)
    body = json.dumps({"model": "gemini-3-flash"}).encode()
    w.write(
      f"POST /llm/chat/completions HTTP/1.1\r\nHost: 127.0.0.1\r\n"
      f"Authorization: Bearer tok-rev\r\nContent-Length: {len(body)}\r\n\r\n".encode()
    )
    await w.drain()
    await asyncio.sleep(0.03)
    proxy.revoke_llm_token("tok-rev")
    w.write(body)
    await w.drain()
    resp_head = await r.readline()
    w.close()
    await w.wait_closed()
    assert b"401" in resp_head
    assert len(seen_auth) == 1
  finally:
    await proxy.stop()
    await runner.cleanup()


@pytest.mark.asyncio
async def test_egress_proxy_midstream_drop_does_not_inject_502() -> None:
  async def _broken_upstream(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
    await r.readuntil(b"\r\n\r\n")
    w.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nContent-Length: 500\r\n\r\ndata: hi\n\n")
    await w.drain()
    w.close()
    await w.wait_closed()

  srv = await asyncio.start_server(_broken_upstream, "127.0.0.1", 0)
  port = srv.sockets[0].getsockname()[1]
  proxy = SandboxEgressProxy(bind_host="127.0.0.1", llm_base_url=f"http://127.0.0.1:{port}", llm_api_key="k")
  await proxy.start()
  proxy.register_llm_token("tok", allowed_model="m", max_requests=5)
  try:
    r, w = await asyncio.open_connection("127.0.0.1", proxy.port)
    body = b'{"model":"m"}'
    w.write(
      f"POST /llm/chat/completions HTTP/1.1\r\nHost: 127.0.0.1\r\n"
      f"Authorization: Bearer tok\r\nContent-Length: {len(body)}\r\n\r\n".encode() + body
    )
    await w.drain()
    raw = await asyncio.wait_for(r.read(), timeout=3.0)
    w.close()
    await w.wait_closed()
    assert raw.startswith(b"HTTP/1.1 200")
    assert b"502 Bad Gateway" not in raw
  finally:
    await proxy.stop()
    srv.close()
    await srv.wait_closed()


@pytest.mark.asyncio
async def test_egress_proxy_socks5_pins_validated_ipv4(monkeypatch: pytest.MonkeyPatch) -> None:
  seen_connect: list[bytes] = []

  async def _fake_socks5(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
    await r.readexactly(3)
    w.write(b"\x05\x00")
    await w.drain()
    req = await r.readexactly(10)  # ver, cmd, rsv, atyp=1, 4-byte IPv4, 2-byte port
    seen_connect.append(req)
    w.write(b"\x05\x00\x00\x01\x00\x00\x00\x00\x00\x00")
    await w.drain()
    await r.read(16)
    w.write(b"pong")
    await w.drain()
    w.close()

  socks_srv = await asyncio.start_server(_fake_socks5, "127.0.0.1", 0)
  socks_port = socks_srv.sockets[0].getsockname()[1]

  async def _fake_resolve(host: str, port: int, *, blocked_ips: Any) -> list[str]:
    return ["93.184.216.34"]

  monkeypatch.setattr("app.feature.sandbox.data.egress_proxy.resolve_public_targets", _fake_resolve)
  proxy = SandboxEgressProxy(
    bind_host="127.0.0.1",
    llm_base_url="http://127.0.0.1:9",
    llm_api_key="k",
    upstream_proxy=f"socks5h://127.0.0.1:{socks_port}",
  )
  await proxy.start()
  try:
    r, w = await asyncio.open_connection("127.0.0.1", proxy.port)
    w.write(b"CONNECT example.com:443 HTTP/1.1\r\nHost: example.com:443\r\n\r\n")
    await w.drain()
    head = await r.readuntil(b"\r\n\r\n")
    assert b"200 Connection Established" in head
    w.write(b"ping")
    await w.drain()
    assert await r.read(4) == b"pong"
    w.close()
    await w.wait_closed()
    assert seen_connect == [bytes([5, 1, 0, 1, 93, 184, 216, 34]) + struct.pack("!H", 443)]
  finally:
    await proxy.stop()
    socks_srv.close()
    await socks_srv.wait_closed()


# ---------------------------------------------------------------------------
# 3. SandboxWorkspace symlink safety, quota fail-closed & FD leak check
# ---------------------------------------------------------------------------


def test_workspace_isolation_symlink_safety_and_zero_fd_leak(tmp_path: Path) -> None:
  ws = SandboxWorkspace(tmp_path / "sandbox")
  ws.ensure_initialized()

  # Starter skills live in host-only dir, not container-writable root
  assert (ws.starter_skills_dir / "browser-use" / "SKILL.md").is_file()
  assert not (ws.root / "skills").exists()

  secret = tmp_path / "host_secret.txt"
  secret.write_text("TOP_SECRET", encoding="utf-8")

  # Symlinks rejected by safe_read_regular_file and ignored by collect_task_artifacts
  task_dir = ws.root / "tasks" / "t-1"
  (task_dir / "nested").mkdir(parents=True)
  (task_dir / "nested" / "ok.txt").write_text("hello", encoding="utf-8")
  (task_dir / "link.txt").symlink_to(secret)
  assert safe_read_regular_file(ws.root, ("tasks", "t-1", "nested", "ok.txt")) == "hello"
  assert safe_read_regular_file(ws.root, ("tasks", "t-1", "link.txt")) is None
  assert ws.collect_task_artifacts("t-1") == ["tasks/t-1/nested/ok.txt"]

  # Zero FD leak across repeated nested scans
  before_fds = len(os.listdir("/proc/self/fd"))
  for _ in range(5):
    assert ws.collect_task_artifacts("t-1") == ["tasks/t-1/nested/ok.txt"]
    ok, _ = ws.check_disk_quota(100)
    assert ok
  after_fds = len(os.listdir("/proc/self/fd"))
  assert after_fds <= before_fds + 1

  # Fail-closed on unreadable directory
  locked = ws.root / "locked"
  locked.mkdir()
  locked.chmod(0o000)
  try:
    if os.geteuid() != 0:
      ok, _ = ws.check_disk_quota(100)
      assert not ok
  finally:
    locked.chmod(stat.S_IRWXU)


# ---------------------------------------------------------------------------
# 4. CLI Runners (Mistral Vibe & OpenCode)
# ---------------------------------------------------------------------------


def test_vibe_and_opencode_runners(tmp_path: Path) -> None:
  vibe = MistralVibeRunner()
  env = vibe.prepare_config(
    config_dir_host=tmp_path,
    config_dir_container="/etc/sandbox-config",
    llm_base_url="http://127.0.0.1:3128/llm",
    llm_token="tok-v",
    model="gemini-3-flash",
    exa_mcp_url="http://127.0.0.1:3128/mcp/exa",
  )
  toml = (tmp_path / "vibe" / "config.toml").read_text(encoding="utf-8")
  assert "http://127.0.0.1:3128/llm" in toml and "playwright-mcp" in toml and "tok-v" not in toml
  assert 'name = "exa"' in toml and "http://127.0.0.1:3128/mcp/exa" in toml and 'api_key_env = "SANDBOX_LLM_TOKEN"' in toml
  assert env["SANDBOX_LLM_TOKEN"] == "tok-v"
  cmd = vibe.build_command(
    task_id="t-1", prompt="hi", workdir="/workspace/workspace", output_dir="/workspace/runs/t-1", max_turns=5, timeout_seconds=30
  )
  assert "--trust" in cmd and "--time-limit" in cmd and "/tmp/vibe-home-t-1" in cmd[2]

  prog = TaskProgress()
  vibe.parse_stream_line(json.dumps({"role": "assistant", "tool_calls": [{"function": {"name": "bash"}}]}), prog)
  assert prog.last_tool == "bash" and prog.step == 1
  text = vibe.parse_stream_line(json.dumps({"role": "assistant", "content": "Done!"}), prog)
  assert text == "Done!" and prog.stage == "responding"

  oc = OpenCodeRunner()
  oc_env = oc.prepare_config(
    config_dir_host=tmp_path,
    config_dir_container="/etc/sandbox-config",
    llm_base_url="http://127.0.0.1:3128/llm",
    llm_token="tok-o",
    model="gemini-3-flash",
    exa_mcp_url="http://127.0.0.1:3128/mcp/exa",
  )
  cfg = json.loads((tmp_path / "opencode" / "opencode.json").read_text(encoding="utf-8"))
  assert cfg["model"] == "sandbox/gemini-3-flash" and "tok-o" not in json.dumps(cfg)
  assert cfg["mcp"]["exa"]["url"] == "http://127.0.0.1:3128/mcp/exa"
  assert oc_env["OPENCODE_CONFIG"] == "/etc/sandbox-config/opencode/opencode.json"
  oc_prog = TaskProgress()
  assert oc.parse_stream_line(json.dumps({"type": "text", "part": {"type": "text", "text": "Result"}}), oc_prog) == "Result"


# ---------------------------------------------------------------------------
# 5. SandboxManager, tools, reload stability & Vibe exit-3 classification
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_sandbox_manager_lifecycle_reload_and_vibe_exit3(tmp_path: Path) -> None:
  assert _slug("Foo.Bar") != _slug("foo-bar")

  ws = SandboxWorkspace(tmp_path / "sandbox")
  ws.ensure_initialized()
  proxy = SandboxEgressProxy(unix_socket_path=ws.proxy_sock_dir / "p.sock", llm_base_url="http://127.0.0.1:9", llm_api_key="k")
  next_outcome = {"code": 0, "export": None}

  def _fake_exec(cmd: list[str], env: dict[str, str] | None, cancel_ev: asyncio.Event | None) -> SandboxExecResult:
    if any("vibe" in a for a in cmd):
      tid = cmd[cmd.index("--output-dir") + 1].rsplit("/", 1)[-1]
      if next_outcome["export"] is not None:
        exp = ws.runs_dir / tid / "export.json"
        exp.parent.mkdir(parents=True, exist_ok=True)
        exp.write_text(json.dumps(next_outcome["export"]), encoding="utf-8")
      return SandboxExecResult(exit_code=next_outcome["code"], stdout=json.dumps({"role": "assistant", "content": "Finished"}))
    return SandboxExecResult(exit_code=0)

  backend = FakeBackend(_fake_exec)
  manager = SandboxManager(backend=backend, proxy=proxy, workspace=ws)
  bus = _make_bus(manager, ws)

  # Reload stability: replacing config.modules.sandbox.impl keeps live manager in cache
  live1 = await get_live_sandbox_manager(bus)
  bus.context.config.modules.sandbox = FakeSandboxCfg(impl=SandboxManager(), workspace_root=str(ws.root))
  live2 = await get_live_sandbox_manager(bus)
  assert live1 is manager and live2 is manager

  # Delegate via tool server & check completion event
  res_msg = await SandboxDelegateToolServer().call_tool(bus, task="compute 2+2")
  assert "Started background sandbox task" in res_msg
  tid = next(iter(manager._tasks))
  await _wait_for_task(manager, tid)
  assert manager._tasks[tid].status == "completed"
  assert isinstance(bus.published[-1], SandboxEvent.TaskCompleted)
  assert "<untrusted_sandbox_output>" in bus.published[-1].summary
  assert "status=completed" in await SandboxStatusToolServer().call_tool(bus, task_id=tid)

  # Realistic Vibe exit code 3: turn_limit (with limits.time_limit_s present!) -> failed, NO recycle
  next_outcome.update(code=3, export={"outcome": "turn_limit", "limits": {"time_limit_s": 30}})
  t_turn = await manager.delegate_task(bus, prompt="turn limit test")
  assert not isinstance(t_turn, str)
  await _wait_for_task(manager, t_turn.task_id)
  assert manager._tasks[t_turn.task_id].status == "failed"
  assert backend.stopped == 0

  # Realistic Vibe exit code 3: deadline -> timed_out + container recycled
  next_outcome.update(code=3, export={"outcome": "deadline", "limits": {"time_limit_s": 30}})
  t_dl = await manager.delegate_task(bus, prompt="deadline test")
  assert not isinstance(t_dl, str)
  await _wait_for_task(manager, t_dl.task_id)
  assert manager._tasks[t_dl.task_id].status == "timed_out"
  assert backend.stopped == 1

  # Active task serialization + cancel
  hold = asyncio.Event()

  async def _slow_exec(cmd: list[str], env: dict[str, str] | None, cancel_ev: asyncio.Event | None) -> SandboxExecResult:
    if any("vibe" in a for a in cmd):
      assert cancel_ev is not None
      await cancel_ev.wait()
      return SandboxExecResult(exit_code=-15, cancelled=True)
    return SandboxExecResult(exit_code=0)

  backend._handler = _slow_exec
  t_run = await manager.delegate_task(bus, prompt="long task")
  assert not isinstance(t_run, str)
  await asyncio.sleep(0.05)
  busy = await manager.delegate_task(bus, prompt="second task")
  assert "already has an active task" in str(busy)
  cancel_msg = await SandboxCancelToolServer().call_tool(bus, task_id=t_run.task_id)
  assert "Cancelling" in cancel_msg
  await _wait_for_task(manager, t_run.task_id)
  assert manager._tasks[t_run.task_id].status == "cancelled"
  hold.set()
  await manager.close()


@pytest.mark.asyncio
async def test_sandbox_crash_summary_never_leaks_credentials(tmp_path: Path) -> None:
  ws = SandboxWorkspace(tmp_path / "sandbox")
  manager = SandboxManager(backend=FakeBackend(lambda *_: SandboxExecResult(exit_code=0)), workspace=ws)
  bus = _make_bus(manager, ws, upstream_proxy="ftp://alice:supersecret@proxy.bad:21")
  t = await manager.delegate_task(bus, prompt="trigger crash")
  assert not isinstance(t, str)
  await _wait_for_task(manager, t.task_id)
  assert manager._tasks[t.task_id].status == "failed"
  assert "supersecret" not in (manager._tasks[t.task_id].summary or "")
  assert "supersecret" not in bus.published[-1].summary
  await manager.close()


# ---------------------------------------------------------------------------
# 6. Real EventBus + Filter + AiBotProvider scheduling & isolation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_real_event_bus_sandbox_completion_and_isolation() -> None:
  ev = SandboxEvent.TaskCompleted(
    task_id="t-abc", status="completed", prompt_preview="check",
    summary=wrap_untrusted_sandbox_output("all good"), requested_by="alice", reply_to_message_id="msg-1",
    elapsed_seconds=4.2, timestamp=datetime.now(),
  )
  assert serialize_event(ev) is None
  assert OpenAIBot._filter_event(None, None, ev) is False  # type: ignore[arg-type]

  received: list[AiBotRequest] = []
  fake_bot = SimpleNamespace(run=AsyncMock(side_effect=lambda *, bus, request: received.append(request)))
  class _FakeParams:
    def __init__(self) -> None:
      self.features = SimpleNamespace(
        tools=[SimpleNamespace(_name="send_event"), SimpleNamespace(_name="sandbox_delegate"), SimpleNamespace(_name="memory_search")],
        mcp_servers=["x"],
        max_tool_calls=5,
        session=SimpleNamespace(enabled=True),
        context=SimpleNamespace(enabled=True),
        memory=SimpleNamespace(prefetch=SimpleNamespace(enabled=True), save=SimpleNamespace(enabled=True)),
      )

    def model_copy(self, *, deep: bool = False) -> "_FakeParams":
      return _FakeParams()

  director_cfg = SimpleNamespace(
    enabled=True, high_debounce_seconds=0.1, min_gap_seconds=0.0,
    medium_max_sov=0.18, low_max_sov=0.12, user_spam_cooldown_seconds=60,
  )
  config = SimpleNamespace(
    channel="testchan",
    filters=SimpleNamespace(impl=[EventEncoderFilter()]),
    modules=SimpleNamespace(
      ai_bot=SimpleNamespace(impl=fake_bot, chatter_director=SimpleNamespace(), response=_FakeParams()),
      context_encoder=SimpleNamespace(impl=EventsEncoderImpl()),
    ),
    providers=SimpleNamespace(
      ai_bot=SimpleNamespace(director=director_cfg, spontaneous=SimpleNamespace(enabled=False))
    ),
  )
  ctx = StreamContext(_config_getter=lambda: config, cache=CacheImpl(loaders={}, default_loader=RuntimeCache()), event_queue=EventQueue(max_size=100))  # type: ignore[arg-type]
  bus = EventBusImpl(ctx, FilterRegistry())

  provider = AiBotProvider()
  with bus:
    run_task = asyncio.create_task(provider.run(bus))
    await asyncio.sleep(0.05)
    bus.publish(ev)
    await asyncio.sleep(0.2)
    run_task.cancel()
    await asyncio.gather(run_task, return_exceptions=True)

  assert len(received) == 1
  req = received[0]
  assert req.params.features.session.enabled is False
  assert req.params.features.context.enabled is False
  assert [t._name for t in req.params.features.tools] == ["send_event"]
  assert "replies_to_id='msg-1'" in req.instructions


@pytest.mark.asyncio
async def test_sandbox_handback_never_overlaps_director_and_records_legacy_rate_limit() -> None:
  active_runs = 0
  max_overlap = 0
  release_director = asyncio.Event()

  async def _fake_run(*, bus: EventBus, request: AiBotRequest) -> None:
    nonlocal active_runs, max_overlap
    active_runs += 1
    max_overlap = max(max_overlap, active_runs)
    await asyncio.sleep(0.03)
    active_runs -= 1

  params = SimpleNamespace(features=SimpleNamespace(tools=[SimpleNamespace(_name="send_event")]))
  director_cfg = SimpleNamespace(
    enabled=True, high_debounce_seconds=0.05, min_gap_seconds=0.0,
    medium_max_sov=0.18, low_max_sov=0.12, user_spam_cooldown_seconds=60,
  )
  config = SimpleNamespace(
    channel="testchan",
    modules=SimpleNamespace(ai_bot=SimpleNamespace(impl=SimpleNamespace(run=_fake_run), chatter_director=SimpleNamespace(), response=params)),
    providers=SimpleNamespace(ai_bot=SimpleNamespace(director=director_cfg, spontaneous=SimpleNamespace(enabled=False))),
  )
  ctx = StreamContext(_config_getter=lambda: config, cache=CacheImpl(loaders={}, default_loader=RuntimeCache()), event_queue=EventQueue(max_size=100))  # type: ignore[arg-type]
  bus = FakeBus(ctx)
  now = datetime(2026, 1, 1, 12, 0, 0)
  provider = AiBotProvider(clock=lambda: now)

  async def _busy_director() -> None:
    nonlocal active_runs, max_overlap
    active_runs += 1
    max_overlap = max(max_overlap, active_runs)
    await release_director.wait()
    active_runs -= 1

  provider._active_response_task = asyncio.create_task(_busy_director())
  ev = SandboxEvent.TaskCompleted(
    task_id="t-1", status="completed", prompt_preview="p", summary="s",
    requested_by="bob", reply_to_message_id="m1", elapsed_seconds=1.0, timestamp=now,
  )
  t = asyncio.create_task(provider._handle_sandbox_completed(bus, ev))
  await asyncio.sleep(0.05)
  release_director.set()
  await asyncio.gather(provider._active_response_task, t)
  assert max_overlap == 1

  # Legacy mode records reply_timestamps and last_used
  director_cfg.enabled = False
  await provider._handle_sandbox_completed(bus, ev)
  async with provider._cache(bus) as pd:
    assert len(pd.reply_timestamps) == 1
    assert pd.last_used == now

  # _DirectorBusProxy metadata propagation
  proxy_bus = _DirectorBusProxy(bus, meta={"author": "bob", "target_message_id": "m9"}, budgeter=pd.budgeter, clock=lambda: now)
  assert getattr(proxy_bus, "_meta")["target_message_id"] == "m9"


# ---------------------------------------------------------------------------
# 7. Real Nix config loads cleanly
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_egress_proxy_exa_mcp_injects_upstream_and_enforces_token() -> None:
  seen: list[tuple[str, str, str]] = []

  async def _exa(request: web.Request) -> web.Response:
    seen.append((request.method, request.query.get("exaApiKey", ""), request.headers.get("Authorization", "")))
    return web.json_response({"jsonrpc": "2.0", "id": 1, "result": {"ok": True}})

  app = web.Application()
  app.router.add_post("/mcp", _exa)
  runner = web.AppRunner(app)
  await runner.setup()
  site = web.TCPSite(runner, "127.0.0.1", 0)
  await site.start()
  port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]

  proxy = SandboxEgressProxy(
    bind_host="127.0.0.1",
    llm_base_url="http://127.0.0.1:9",
    llm_api_key="k",
    exa_mcp_url=f"http://127.0.0.1:{port}/mcp?exaApiKey=real-exa-secret",
  )
  await proxy.start()
  proxy.register_llm_token("tok-exa", max_requests=2)
  try:
    async with aiohttp.ClientSession() as s:
      # Missing token -> 401
      async with s.post(f"http://127.0.0.1:{proxy.port}/mcp/exa", json={"jsonrpc": "2.0"}) as r:
        assert r.status == 401
      # Valid token -> forwards to real exa_mcp_url on host, strips sandbox Authorization
      async with s.post(
        f"http://127.0.0.1:{proxy.port}/mcp/exa",
        headers={"Authorization": "Bearer tok-exa"},
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
      ) as r:
        assert r.status == 200
        assert (await r.json())["result"]["ok"] is True
      # Disallowed subpath -> 403
      async with s.post(
        f"http://127.0.0.1:{proxy.port}/mcp/exa/other",
        headers={"Authorization": "Bearer tok-exa"},
        json={},
      ) as r:
        assert r.status == 403
    assert seen == [("POST", "real-exa-secret", "")]
  finally:
    await proxy.stop()
    await runner.cleanup()


def test_nix_config_loads_sandbox_module_and_tools() -> None:
  cp = ConfigProvider("config/config.nix")
  cfg = cp.get_for_subscription(next(iter(cp.get_subscriptions())))
  assert cfg.modules.sandbox.enabled is True
  assert cfg.modules.sandbox.runner == "vibe"
  assert cfg.modules.sandbox.exa_mcp_url is not None
  tool_names = {getattr(t, "_name", None) for t in cfg.modules.ai_bot.response.features.tools}
  assert {"sandbox_delegate", "sandbox_status", "sandbox_cancel"} <= tool_names
  assert "sandbox_list_skills" not in tool_names
