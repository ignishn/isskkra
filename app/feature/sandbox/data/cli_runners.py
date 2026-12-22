import json
from datetime import datetime
from pathlib import Path
from typing import Any, override

from app.feature.sandbox.data.workspace import atomic_write_text, safe_read_regular_file
from app.feature.sandbox.domain import CliAgentRunner
from app.feature.sandbox.model import TaskProgress

_PLAYWRIGHT_ARGS = ["--browser", "chromium", "--executable-path", "/usr/bin/chromium", "--no-sandbox"]


def _parse_obj(line: str) -> dict[str, Any] | None:
  s = line.strip()
  if not s.startswith("{"):
    return None
  try:
    obj = json.loads(s)
    return obj if isinstance(obj, dict) else None
  except json.JSONDecodeError:
    return None


def _extract_text(content: Any) -> str:
  if isinstance(content, str):
    return content.strip()
  if isinstance(content, list):
    parts = [
      (x if isinstance(x, str) else (x.get("text") or x.get("content") or ""))
      for x in content
      if isinstance(x, (str, dict))
    ]
    return "\n".join(p.strip() for p in parts if isinstance(p, str) and p.strip())
  return ""


def _clip(text: str, limit: int = 160) -> str:
  clean = " ".join(text.split())
  return clean if len(clean) <= limit else clean[: limit - 3].rstrip() + "..."


class MistralVibeRunner(CliAgentRunner):
  @property
  @override
  def name(self) -> str:
    return "vibe"

  @override
  def prepare_config(
    self, *, config_dir_host: Path, config_dir_container: str, llm_base_url: str, llm_token: str, model: str, exa_mcp_url: str | None = None
  ) -> dict[str, str]:
    toml = (
      'active_model = "sandbox-default"\nenable_auto_approve = true\n'
      'default_approval_policy = "auto-approve"\nenable_telemetry = false\n'
      'enable_update_checks = false\nenable_auto_update = false\n'
      'show_dangerous_directory_warning = false\n'
      'skill_paths = ["/workspace/skills", "/etc/sandbox-skills"]\n\n'
      '[[providers]]\nname = "sandbox-proxy"\n'
      f'api_base = {json.dumps(llm_base_url)}\napi_key_env_var = "SANDBOX_LLM_TOKEN"\n'
      'api_style = "openai"\nbackend = "generic"\npreserve_api_base = true\n\n'
      f'[models.sandbox-default]\nname = {json.dumps(model)}\nprovider = "sandbox-proxy"\nalias = "sandbox-default"\n\n'
      '[[mcp_servers]]\nname = "playwright"\ntransport = "stdio"\ncommand = "playwright-mcp"\n'
      f'args = {json.dumps(_PLAYWRIGHT_ARGS)}\nstartup_timeout_sec = 20.0\ntool_timeout_sec = 60.0\n'
    )
    if exa_mcp_url:
      toml += (
        '\n[[mcp_servers]]\nname = "exa"\ntransport = "streamable-http"\n'
        f'url = {json.dumps(exa_mcp_url)}\nstartup_timeout_sec = 20.0\ntool_timeout_sec = 60.0\n'
        '[mcp_servers.auth]\ntype = "static"\napi_key_env = "SANDBOX_LLM_TOKEN"\n'
      )
    atomic_write_text(config_dir_host / "vibe" / "config.toml", toml)
    return {"SANDBOX_VIBE_CONFIG": f"{config_dir_container}/vibe/config.toml", "SANDBOX_LLM_TOKEN": llm_token}

  @override
  def build_command(
    self, *, task_id: str, prompt: str, workdir: str, output_dir: str, max_turns: int, timeout_seconds: int
  ) -> list[str]:
    vibe_home = f"/tmp/vibe-home-{task_id}"
    return [
      "bash", "-c",
      f'export VIBE_HOME={json.dumps(vibe_home)}; '
      'trap \'chmod -R u+w "$VIBE_HOME" 2>/dev/null || true; rm -rf "$VIBE_HOME" 2>/dev/null || true\' EXIT; '
      'mkdir -p "$VIBE_HOME" && ln -sfn "$SANDBOX_VIBE_CONFIG" "$VIBE_HOME/config.toml" && vibe "$@"',
      "vibe-wrap",
      "-p", prompt, "--workdir", workdir, "--output", "streaming", "--output-dir", output_dir,
      "--max-turns", str(max_turns), "--time-limit", str(timeout_seconds),
      "--auto-approve", "--trust", "--model", "sandbox-default",
    ]

  @override
  def parse_stream_line(self, line: str, progress: TaskProgress) -> str | None:
    obj = _parse_obj(line)
    if obj is None:
      return None
    now = datetime.now()
    tcs = obj.get("tool_calls")
    if isinstance(tcs, list) and tcs and isinstance(tcs[0], dict):
      fn = tcs[0].get("function")
      tool = fn.get("name") if isinstance(fn, dict) else tcs[0].get("name")
      progress.step += 1
      progress.stage = "tool_call"
      if isinstance(tool, str) and tool:
        progress.last_tool = tool
      progress.updated_at = now
      return None
    if obj.get("role") == "tool":
      if isinstance(obj.get("name"), str) and obj["name"]:
        progress.last_tool = obj["name"]
      progress.stage, progress.updated_at = "tool_result", now
      return None
    if obj.get("role") == "assistant" and (text := _extract_text(obj.get("content"))):
      progress.step += 1
      progress.stage, progress.last_message, progress.updated_at = "responding", _clip(text), now
      return text
    return None

  @override
  def extract_final_summary(
    self, *, stdout: str, stderr: str, runs_dir_host: Path, task_id: str, last_assistant_text: str = ""
  ) -> str:
    if last_assistant_text.strip():
      return last_assistant_text.strip()
    if raw_exp := safe_read_regular_file(runs_dir_host, (task_id, "export.json")):
      try:
        data = json.loads(raw_exp)
        for k in ("final_message", "output", "outcome"):
          if isinstance(data.get(k), str) and data[k].strip():
            return data[k].strip()
      except json.JSONDecodeError:
        pass
    last = ""
    for line in stdout.splitlines():
      obj = _parse_obj(line)
      if obj and obj.get("role") == "assistant" and (t := _extract_text(obj.get("content"))):
        last = t
    return last or (stdout.strip() or stderr.strip() or "Task finished with no output.")[-1000:]


class OpenCodeRunner(CliAgentRunner):
  @property
  @override
  def name(self) -> str:
    return "opencode"

  @override
  def prepare_config(
    self, *, config_dir_host: Path, config_dir_container: str, llm_base_url: str, llm_token: str, model: str, exa_mcp_url: str | None = None
  ) -> dict[str, str]:
    mcp: dict[str, Any] = {
      "playwright": {"type": "local", "command": ["playwright-mcp", *_PLAYWRIGHT_ARGS], "enabled": True}
    }
    if exa_mcp_url:
      mcp["exa"] = {
        "type": "remote",
        "url": exa_mcp_url,
        "headers": {"Authorization": "Bearer {env:SANDBOX_LLM_TOKEN}"},
        "enabled": True,
      }
    cfg = {
      "$schema": "https://opencode.ai/config.json",
      "model": f"sandbox/{model}",
      "provider": {
        "sandbox": {
          "npm": "@ai-sdk/openai-compatible",
          "name": "Sandbox Proxy",
          "options": {"baseURL": llm_base_url, "apiKey": "{env:SANDBOX_LLM_TOKEN}"},
          "models": {model: {"name": model}},
        }
      },
      "mcp": mcp,
    }
    atomic_write_text(config_dir_host / "opencode" / "opencode.json", json.dumps(cfg, indent=2))
    return {"OPENCODE_CONFIG": f"{config_dir_container}/opencode/opencode.json", "SANDBOX_LLM_TOKEN": llm_token}

  @override
  def build_command(
    self, *, task_id: str, prompt: str, workdir: str, output_dir: str, max_turns: int, timeout_seconds: int
  ) -> list[str]:
    return ["opencode", "run", "--standalone", "--archived", "--format", "json", "--auto", "--title", f"sandbox-{task_id}", "--", prompt]

  @override
  def parse_stream_line(self, line: str, progress: TaskProgress) -> str | None:
    obj = _parse_obj(line)
    if obj is None:
      return None
    now = datetime.now()
    ev_type = str(obj.get("type") or "").lower()
    part = obj.get("part") if isinstance(obj.get("part"), dict) else {}
    if ev_type in ("tool_use", "tool_call") or part.get("type") == "tool":
      tool = part.get("tool") or part.get("name") or obj.get("tool") or obj.get("name")
      progress.step += 1
      progress.stage = "tool_call"
      if isinstance(tool, str) and tool:
        progress.last_tool = tool
      progress.updated_at = now
      return None
    if (ev_type == "text" or part.get("type") == "text") and (text := _extract_text(part.get("text") or obj.get("text") or obj.get("content"))):
      progress.step += 1
      progress.stage, progress.last_message, progress.updated_at = "responding", _clip(text), now
      return text
    if ev_type == "step_start":
      progress.step += 1
      progress.stage, progress.updated_at = "working", now
    return None

  @override
  def extract_final_summary(
    self, *, stdout: str, stderr: str, runs_dir_host: Path, task_id: str, last_assistant_text: str = ""
  ) -> str:
    if last_assistant_text.strip():
      return last_assistant_text.strip()
    texts = []
    for line in stdout.splitlines():
      obj = _parse_obj(line)
      if not obj:
        continue
      part = obj.get("part") if isinstance(obj.get("part"), dict) else {}
      if str(obj.get("type") or "").lower() == "text" or part.get("type") == "text":
        if t := _extract_text(part.get("text") or obj.get("text")):
          texts.append(t)
    return "\n".join(texts).strip() or (stdout.strip() or stderr.strip() or "Task finished with no output.")[-1000:]


_RUNNERS: dict[str, type[CliAgentRunner]] = {"vibe": MistralVibeRunner, "opencode": OpenCodeRunner}


def get_cli_runner(name: str) -> CliAgentRunner:
  cls = _RUNNERS.get((name or "vibe").strip().lower())
  if cls is None:
    raise ValueError(f"Unknown sandbox CLI runner {name!r}")
  return cls()
