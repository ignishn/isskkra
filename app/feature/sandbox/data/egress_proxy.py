import asyncio
import base64
import hmac
import ipaddress
import json
import os
import posixpath
import socket
import struct
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import aiohttp
from loguru import logger

_EXTRA_BLOCKED_NETS = (
  ipaddress.ip_network("100.64.0.0/10"),
  ipaddress.ip_network("64:ff9b::/96"),
  ipaddress.ip_network("64:ff9b:1::/48"),
)
_BLOCKED_HOSTS = frozenset({
  "localhost", "localhost.localdomain", "ip6-localhost", "ip6-loopback",
  "host.docker.internal", "gateway.docker.internal", "metadata.google.internal",
})
_BLOCKED_SUFFIXES = (".local", ".internal", ".localhost", ".lan", ".home.arpa")
_HOP_HEADERS = frozenset({
  "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
  "proxy-connection", "te", "trailers", "transfer-encoding", "upgrade",
})
_LLM_PREFIX = "/llm"
_EXA_MCP_PREFIX = "/mcp/exa"
_LLM_ENDPOINTS = {"POST": frozenset({"/chat/completions"}), "GET": frozenset({"/models"})}
_EXA_SAFE_HEADERS = frozenset({"accept", "content-type", "mcp-session-id", "mcp-protocol-version", "last-event-id"})
_MAX_BODY = 16 * 1024 * 1024
_MAX_LLM_BODY = 4 * 1024 * 1024


async def pipe_streams(
  reader: asyncio.StreamReader, writer: asyncio.StreamWriter, *, idle_timeout: float = 120.0
) -> None:
  try:
    while chunk := await asyncio.wait_for(reader.read(65536), timeout=idle_timeout):
      writer.write(chunk)
      await asyncio.wait_for(writer.drain(), timeout=idle_timeout)
  except (ConnectionError, TimeoutError, asyncio.CancelledError, OSError):
    pass
  finally:
    try:
      if writer.can_write_eof():
        writer.write_eof()
    except OSError:
      pass


async def close_writers(*writers: asyncio.StreamWriter | None) -> None:
  for w in writers:
    if w is None:
      continue
    try:
      w.close()
      await w.wait_closed()
    except OSError:
      pass


def _parse_ip(raw: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
  s = raw.strip("[]").split("%", 1)[0]
  try:
    ip = ipaddress.ip_address(s)
  except ValueError:
    try:
      ip = ipaddress.IPv4Address(socket.inet_aton(s))
    except OSError:
      return None
  return ip.ipv4_mapped if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped else ip


def is_public_ip(raw_ip: str) -> bool:
  ip = _parse_ip(raw_ip)
  if ip is None or any(ip in net for net in _EXTRA_BLOCKED_NETS):
    return False
  return (
    ip.is_global
    and not ip.is_private
    and not ip.is_loopback
    and not ip.is_link_local
    and not ip.is_multicast
    and not ip.is_reserved
    and not ip.is_unspecified
  )


def is_hostname_blocked(host: str) -> bool:
  if not host or any(c in host for c in "\r\n\t "):
    return True
  clean = host.strip().rstrip(".").lower()
  if not clean or clean in _BLOCKED_HOSTS or clean.endswith(_BLOCKED_SUFFIXES):
    return True
  ip = _parse_ip(clean)
  return ip is not None and not is_public_ip(str(ip))


def _local_host_ips() -> set[ipaddress.IPv4Address | ipaddress.IPv6Address]:
  ips: set[ipaddress.IPv4Address | ipaddress.IPv6Address] = set()
  try:
    for _, _, _, _, sa in socket.getaddrinfo(socket.gethostname(), None):
      if ip := _parse_ip(str(sa[0])):
        ips.add(ip)
  except OSError:
    pass
  return ips


async def resolve_public_targets(
  host: str, port: int, *, blocked_ips: set[ipaddress.IPv4Address | ipaddress.IPv6Address]
) -> list[str]:
  if is_hostname_blocked(host):
    raise PermissionError(f"Blocked non-public host: {host}")
  if lit := _parse_ip(host):
    if lit in blocked_ips:
      raise PermissionError(f"Blocked host-local IP: {lit}")
    return [str(lit)]

  loop = asyncio.get_running_loop()
  try:
    infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
  except socket.gaierror as exc:
    raise PermissionError(f"DNS lookup failed for {host}") from exc
  if not infos:
    raise PermissionError(f"No DNS records for {host}")

  v4, v6, seen = [], [], set()
  for _, _, _, _, sa in infos:
    ip = _parse_ip(str(sa[0]))
    if ip is None or not is_public_ip(str(ip)) or ip in blocked_ips:
      raise PermissionError(f"Blocked non-public resolved IP for {host}")
    if (s := str(ip)) not in seen:
      seen.add(s)
      (v4 if isinstance(ip, ipaddress.IPv4Address) else v6).append(s)
  return [*v4, *v6]


@dataclass(frozen=True)
class UpstreamProxyConfig:
  scheme: str
  host: str
  port: int
  username: str | None = None
  password: str | None = None

  @classmethod
  def parse(cls, url: str | None) -> "UpstreamProxyConfig | None":
    if not url or not url.strip():
      return None
    p = urlsplit(url.strip())
    scheme = p.scheme.lower()
    if scheme not in ("http", "https", "socks5", "socks5h"):
      raise ValueError(f"Unsupported upstream_proxy scheme: {scheme!r}")
    if not p.hostname:
      raise ValueError("Missing host in upstream_proxy configuration")
    return cls(scheme, p.hostname, p.port or (1080 if scheme.startswith("socks") else 8080), p.username, p.password)


async def _open_via_upstream(
  up: UpstreamProxyConfig, target_ip: str, port: int, timeout: float
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
  ssl_ctx = True if up.scheme == "https" else None
  r, w = await asyncio.wait_for(asyncio.open_connection(up.host, up.port, ssl=ssl_ctx), timeout=timeout)
  try:
    if up.scheme.startswith("socks"):
      methods = b"\x00\x02" if up.username is not None else b"\x00"
      w.write(bytes([5, len(methods)]) + methods)
      await w.drain()
      ver, method = await asyncio.wait_for(r.readexactly(2), timeout=timeout)
      if ver != 5 or method == 0xFF:
        raise ConnectionError("SOCKS5 auth negotiation failed")
      if method == 2:
        u, p = (up.username or "").encode(), (up.password or "").encode()
        w.write(bytes([1, len(u)]) + u + bytes([len(p)]) + p)
        await w.drain()
        if await asyncio.wait_for(r.readexactly(2), timeout=timeout) != b"\x01\x00":
          raise ConnectionError("SOCKS5 authentication failed")
      ip_obj = ipaddress.ip_address(target_ip.strip("[]"))
      atyp = 1 if isinstance(ip_obj, ipaddress.IPv4Address) else 4
      w.write(bytes([5, 1, 0, atyp]) + ip_obj.packed + struct.pack("!H", port))
      await w.drain()
      head = await asyncio.wait_for(r.readexactly(4), timeout=timeout)
      if head[0] != 5 or head[1] != 0:
        raise ConnectionError(f"SOCKS5 CONNECT failed ({head[1]})")
      skip = {1: 6, 4: 18}.get(head[3])
      if skip is not None:
        await asyncio.wait_for(r.readexactly(skip), timeout=timeout)
      else:
        (dlen,) = await asyncio.wait_for(r.readexactly(1), timeout=timeout)
        await asyncio.wait_for(r.readexactly(dlen + 2), timeout=timeout)
    else:
      hf = f"[{target_ip}]" if ":" in target_ip else target_ip
      lines = [f"CONNECT {hf}:{port} HTTP/1.1", f"Host: {hf}:{port}"]
      if up.username is not None:
        b64 = base64.b64encode(f"{up.username}:{up.password or ''}".encode()).decode("ascii")
        lines.append(f"Proxy-Authorization: Basic {b64}")
      w.write(("\r\n".join(lines) + "\r\n\r\n").encode("ascii"))
      await w.drain()
      status = (await asyncio.wait_for(r.readline(), timeout=timeout)).split(None, 2)
      if len(status) < 2 or status[1] != b"200":
        raise ConnectionError("Upstream HTTP proxy CONNECT failed")
      while await asyncio.wait_for(r.readline(), timeout=timeout) not in (b"\r\n", b"\n", b""):
        pass
    return r, w
  except Exception:
    await close_writers(w)
    raise


@dataclass
class _Grant:
  allowed_model: str | None = None
  max_requests: int = 200
  used: int = 0


class _HttpErr(Exception):
  def __init__(self, status: int, reason: str, body: str = "") -> None:
    super().__init__(body or reason)
    self.status, self.reason, self.body = status, reason, body or reason


class SandboxEgressProxy:
  """Host-side SSRF-blocking forward proxy + task-scoped credential-injecting LLM proxy."""

  def __init__(
    self,
    *,
    bind_host: str | None = None,
    bind_port: int = 0,
    unix_socket_path: Path | None = None,
    llm_base_url: str,
    llm_api_key: str,
    upstream_proxy: str | None = None,
    exa_mcp_url: str | None = None,
    connect_timeout: float = 15.0,
    idle_timeout: float = 120.0,
    llm_timeout: float = 180.0,
    max_connections: int = 64,
  ) -> None:
    if unix_socket_path is None and not bind_host:
      raise ValueError("Either bind_host or unix_socket_path is required")
    self._bind_host, self._requested_port, self._unix_path = bind_host, bind_port, unix_socket_path
    self._llm_base_url, self._llm_api_key = llm_base_url.rstrip("/"), llm_api_key
    self._upstream = UpstreamProxyConfig.parse(upstream_proxy)
    self._exa_mcp_url = (exa_mcp_url or "").strip() or None
    self._tokens: dict[str, _Grant] = {}
    self._connect_timeout, self._idle_timeout, self._llm_timeout = connect_timeout, idle_timeout, llm_timeout
    self._max_conns, self._active_conns = max_connections, 0
    self._writers: set[asyncio.StreamWriter] = set()
    self._server: asyncio.AbstractServer | None = None
    self._session: aiohttp.ClientSession | None = None
    self._actual_port: int | None = None

  def register_llm_token(self, token: str, *, allowed_model: str | None = None, max_requests: int = 200) -> None:
    self._tokens[token] = _Grant(allowed_model=allowed_model, max_requests=max_requests)

  def revoke_llm_token(self, token: str) -> None:
    self._tokens.pop(token, None)

  def update_llm_upstream(
    self, *, llm_base_url: str, llm_api_key: str, upstream_proxy: str | None = None, exa_mcp_url: str | None = None
  ) -> None:
    self._llm_base_url = llm_base_url.rstrip("/")
    self._llm_api_key = llm_api_key
    self._upstream = UpstreamProxyConfig.parse(upstream_proxy)
    self._exa_mcp_url = (exa_mcp_url or "").strip() or None

  @property
  def port(self) -> int:
    if self._actual_port is None:
      raise RuntimeError("Proxy is not listening on TCP")
    return self._actual_port

  @property
  def proxy_url(self) -> str:
    return f"http://{self._bind_host}:{self.port}"

  @property
  def llm_base_url(self) -> str:
    return f"http://{self._bind_host}:{self.port}{_LLM_PREFIX}"

  async def start(self) -> None:
    if self._server is not None:
      return
    session = aiohttp.ClientSession(
      timeout=aiohttp.ClientTimeout(total=self._llm_timeout, connect=self._connect_timeout),
      auto_decompress=False,
    )
    try:
      if self._unix_path is not None:
        self._unix_path.parent.mkdir(parents=True, exist_ok=True)
        self._unix_path.unlink(missing_ok=True)
        self._server = await asyncio.start_unix_server(self._handle_client, path=str(self._unix_path))
        os.chmod(self._unix_path, 0o660)
      else:
        assert self._bind_host is not None
        self._server = await asyncio.start_server(self._handle_client, host=self._bind_host, port=self._requested_port)
        self._actual_port = int(self._server.sockets[0].getsockname()[1])
      self._session = session
      logger.info(f"SandboxEgressProxy started (upstream={'configured' if self._upstream else 'direct'})")
    except Exception:
      await session.close()
      raise

  async def stop(self) -> None:
    for w in list(self._writers):
      try:
        w.close()
      except OSError:
        pass
    self._writers.clear()
    if self._server is not None:
      self._server.close()
      try:
        await asyncio.wait_for(self._server.wait_closed(), timeout=3.0)
      except TimeoutError:
        pass
      self._server = None
    if self._session is not None:
      await self._session.close()
      self._session = None
    if self._unix_path is not None:
      self._unix_path.unlink(missing_ok=True)
    self._actual_port = None

  async def _open_egress(self, host: str, port: int) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    ips = await resolve_public_targets(host, port, blocked_ips=_local_host_ips())
    last_exc: Exception | None = None
    for ip in ips:
      try:
        if self._upstream is not None:
          return await _open_via_upstream(self._upstream, ip, port, self._connect_timeout)
        return await asyncio.wait_for(asyncio.open_connection(ip, port), timeout=self._connect_timeout)
      except Exception as exc:
        last_exc = exc
    raise last_exc or ConnectionError("Failed to connect")

  async def _send_error(self, w: asyncio.StreamWriter, status: int, reason: str, body: str = "") -> None:
    payload = (body or reason).encode("utf-8")
    raw = (
      f"HTTP/1.1 {status} {reason}\r\nContent-Type: text/plain; charset=utf-8\r\n"
      f"Content-Length: {len(payload)}\r\nConnection: close\r\n\r\n"
    ).encode("ascii") + payload
    try:
      w.write(raw)
      await w.drain()
    except OSError:
      pass

  async def _read_head(self, r: asyncio.StreamReader) -> tuple[str, str, str, list[tuple[str, str]]] | None:
    try:
      raw = await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), timeout=self._connect_timeout)
    except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, TimeoutError, ConnectionError):
      return None
    if len(raw) > 65_536:
      raise _HttpErr(400, "Bad Request", "Headers too large")
    lines = raw[:-4].decode("latin-1").split("\r\n")
    if not lines or any("\r" in ln or "\n" in ln for ln in lines):
      raise _HttpErr(400, "Bad Request")
    parts = lines[0].split(" ", 2)
    if len(parts) != 3:
      raise _HttpErr(400, "Bad Request")
    hdrs: list[tuple[str, str]] = []
    for ln in lines[1:]:
      if ":" not in ln:
        raise _HttpErr(400, "Bad Request")
      k, v = ln.split(":", 1)
      hdrs.append((k.strip(), v.strip()))
    return parts[0], parts[1], parts[2], hdrs

  async def _read_body(self, r: asyncio.StreamReader, hdrs: list[tuple[str, str]], max_bytes: int) -> bytes:
    te = [v.lower() for k, v in hdrs if k.lower() == "transfer-encoding"]
    cl = [v for k, v in hdrs if k.lower() == "content-length"]
    if te and cl or len(set(cl)) > 1:
      raise _HttpErr(400, "Bad Request", "Invalid framing headers")
    if any("chunked" in v for v in te):
      buf = bytearray()
      while True:
        ln = await asyncio.wait_for(r.readline(), timeout=self._connect_timeout)
        try:
          sz = int(ln.strip().split(b";", 1)[0], 16)
        except ValueError as exc:
          raise _HttpErr(400, "Bad Request") from exc
        if sz < 0:
          raise _HttpErr(400, "Bad Request")
        if sz == 0:
          await asyncio.wait_for(r.readexactly(2), timeout=self._connect_timeout)
          return bytes(buf)
        if len(buf) + sz > max_bytes:
          raise _HttpErr(413, "Payload Too Large")
        buf.extend(await asyncio.wait_for(r.readexactly(sz), timeout=self._connect_timeout))
        await asyncio.wait_for(r.readexactly(2), timeout=self._connect_timeout)
    if not cl:
      return b""
    try:
      n = int(cl[0])
    except ValueError as exc:
      raise _HttpErr(400, "Bad Request") from exc
    if n < 0:
      raise _HttpErr(400, "Bad Request")
    if n > max_bytes:
      raise _HttpErr(413, "Payload Too Large")
    return b"" if n == 0 else await asyncio.wait_for(r.readexactly(n), timeout=self._connect_timeout)

  def _match_token(self, auth: str) -> _Grant | None:
    if not auth.startswith("Bearer "):
      return None
    tok = auth[7:].strip()
    return next((g for k, g in list(self._tokens.items()) if hmac.compare_digest(tok, k)), None) if tok else None

  async def _handle_client(self, r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
    if self._active_conns >= self._max_conns:
      await self._send_error(w, 503, "Service Unavailable")
      await close_writers(w)
      return
    self._active_conns += 1
    self._writers.add(w)
    started = [False]
    try:
      parsed = await self._read_head(r)
      if parsed is None:
        return
      method, target, ver, hdrs = parsed
      m_up = method.upper()
      if m_up == "CONNECT":
        await self._handle_connect(target, r, w, started)
      elif target == _LLM_PREFIX or target.startswith(_LLM_PREFIX + "/"):
        await self._handle_llm(m_up, target, hdrs, r, w, started)
      elif target == _EXA_MCP_PREFIX or target.startswith(_EXA_MCP_PREFIX + "/"):
        await self._handle_exa_mcp(m_up, target, hdrs, r, w, started)
      elif target.startswith("http://"):
        await self._handle_http(method, target, ver, hdrs, r, w, started)
      elif target.startswith("https://"):
        raise _HttpErr(400, "Bad Request", "Use CONNECT for HTTPS")
      else:
        raise _HttpErr(404, "Not Found")
    except _HttpErr as exc:
      if not started[0]:
        await self._send_error(w, exc.status, exc.reason, exc.body)
    except PermissionError as exc:
      logger.warning(f"Sandbox proxy blocked request: {exc}")
      if not started[0]:
        await self._send_error(w, 403, "Forbidden", "Blocked by egress policy")
    except Exception as exc:
      logger.debug(f"SandboxEgressProxy error: {exc}")
      if not started[0]:
        await self._send_error(w, 502, "Bad Gateway", "Upstream connection failed")
    finally:
      self._active_conns -= 1
      self._writers.discard(w)
      await close_writers(w)

  async def _handle_connect(self, target: str, cr: asyncio.StreamReader, cw: asyncio.StreamWriter, started: list[bool]) -> None:
    try:
      if target.startswith("["):
        end = target.index("]")
        host, port = target[1:end], int(target[end + 1 :].lstrip(":") or 443)
      elif ":" in target:
        host, ps = target.rsplit(":", 1)
        port = int(ps)
      else:
        host, port = target, 443
    except ValueError as exc:
      raise _HttpErr(400, "Bad Request") from exc
    if not (1 <= port <= 65535):
      raise _HttpErr(400, "Bad Request")

    rr, rw = await self._open_egress(host, port)
    self._writers.add(rw)
    try:
      started[0] = True
      cw.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
      await cw.drain()
      await asyncio.gather(
        pipe_streams(cr, rw, idle_timeout=self._idle_timeout),
        pipe_streams(rr, cw, idle_timeout=self._idle_timeout),
        return_exceptions=True,
      )
    finally:
      self._writers.discard(rw)
      await close_writers(rw)

  async def _handle_http(
    self, method: str, target: str, ver: str, hdrs: list[tuple[str, str]],
    cr: asyncio.StreamReader, cw: asyncio.StreamWriter, started: list[bool],
  ) -> None:
    p = urlsplit(target)
    try:
      port = p.port or 80
    except ValueError as exc:
      raise _HttpErr(400, "Bad Request") from exc
    if not p.hostname or not (1 <= port <= 65535):
      raise _HttpErr(400, "Bad Request")
    body = await self._read_body(cr, hdrs, _MAX_BODY)
    rr, rw = await self._open_egress(p.hostname, port)
    self._writers.add(rw)
    try:
      path = (p.path or "/") + (f"?{p.query}" if p.query else "")
      host_hdr = f"[{p.hostname}]" if ":" in p.hostname else p.hostname
      if port != 80:
        host_hdr = f"{host_hdr}:{port}"
      lines = [f"{method} {path} {ver}", f"Host: {host_hdr}", "Connection: close"]
      if body or method.upper() in ("POST", "PUT", "PATCH"):
        lines.append(f"Content-Length: {len(body)}")
      lines.extend(f"{k}: {v}" for k, v in hdrs if k.lower() not in _HOP_HEADERS and k.lower() not in ("host", "content-length"))
      rw.write(("\r\n".join(lines) + "\r\n\r\n").encode("latin-1") + body)
      await asyncio.wait_for(rw.drain(), timeout=self._connect_timeout)
      started[0] = True
      await pipe_streams(rr, cw, idle_timeout=self._idle_timeout)
    finally:
      self._writers.discard(rw)
      await close_writers(rw)

  async def _handle_llm(
    self, method: str, target: str, hdrs: list[tuple[str, str]],
    cr: asyncio.StreamReader, cw: asyncio.StreamWriter, started: list[bool],
  ) -> None:
    auth = next((v for k, v in hdrs if k.lower() == "authorization"), "")
    if self._match_token(auth) is None:
      raise _HttpErr(401, "Unauthorized", "Invalid or expired sandbox LLM token")

    raw_sub = target[len(_LLM_PREFIX) :]
    if not raw_sub or any(c in raw_sub for c in "\\?#") or any(ord(c) < 32 or ord(c) == 127 for c in raw_sub):
      raise _HttpErr(403, "Forbidden", "Disallowed LLM path")
    if any(seg in (".", "..") for seg in raw_sub.split("/") if seg):
      raise _HttpErr(403, "Forbidden", "Disallowed LLM path")
    subpath = posixpath.normpath("/" + raw_sub.lstrip("/"))
    if subpath not in _LLM_ENDPOINTS.get(method, frozenset()):
      raise _HttpErr(403, "Forbidden", "LLM endpoint or method not permitted")

    body = await self._read_body(cr, hdrs, _MAX_LLM_BODY)
    payload: dict | None = None
    if method == "POST":
      try:
        obj = json.loads(body.decode("utf-8"))
      except Exception as exc:
        raise _HttpErr(400, "Bad Request", "Invalid JSON") from exc
      if not isinstance(obj, dict):
        raise _HttpErr(400, "Bad Request", "JSON body must be an object")
      payload = obj

    # Atomically revalidate live grant and reserve request quota right before forwarding.
    grant = self._match_token(auth)
    if grant is None:
      raise _HttpErr(401, "Unauthorized", "Sandbox LLM token was revoked")
    if payload is not None and grant.allowed_model and payload.get("model") != grant.allowed_model:
      raise _HttpErr(403, "Forbidden", "Requested LLM model not permitted")
    if grant.used >= grant.max_requests:
      raise _HttpErr(429, "Too Many Requests", "Task LLM request limit exceeded")
    grant.used += 1

    fwd_hdrs = {"Authorization": f"Bearer {self._llm_api_key}", "Accept": "application/json, text/event-stream"}
    if method == "POST":
      fwd_hdrs["Content-Type"] = "application/json"

    assert self._session is not None
    await self._forward_http_stream(
      method, f"{self._llm_base_url}{subpath}", fwd_hdrs, body or None, cw, started
    )

  async def _handle_exa_mcp(
    self, method: str, target: str, hdrs: list[tuple[str, str]],
    cr: asyncio.StreamReader, cw: asyncio.StreamWriter, started: list[bool],
  ) -> None:
    if not self._exa_mcp_url:
      raise _HttpErr(404, "Not Found", "Exa MCP is not configured")
    auth = next((v for k, v in hdrs if k.lower() == "authorization"), "")
    if self._match_token(auth) is None:
      raise _HttpErr(401, "Unauthorized", "Invalid or expired sandbox token")
    if target != _EXA_MCP_PREFIX or method not in ("POST", "GET", "DELETE"):
      raise _HttpErr(403, "Forbidden", "Disallowed Exa MCP endpoint or method")

    body = await self._read_body(cr, hdrs, _MAX_LLM_BODY) if method == "POST" else b""
    grant = self._match_token(auth)
    if grant is None:
      raise _HttpErr(401, "Unauthorized", "Sandbox token was revoked")
    if grant.used >= grant.max_requests:
      raise _HttpErr(429, "Too Many Requests", "Task request limit exceeded")
    grant.used += 1

    fwd_hdrs = {k: v for k, v in hdrs if k.lower() in _EXA_SAFE_HEADERS}
    fwd_hdrs.setdefault("Accept", "application/json, text/event-stream")
    await self._forward_http_stream(method, self._exa_mcp_url, fwd_hdrs, body or None, cw, started)

  async def _forward_http_stream(
    self, method: str, url: str, fwd_hdrs: dict[str, str], body: bytes | None,
    cw: asyncio.StreamWriter, started: list[bool],
  ) -> None:
    assert self._session is not None
    async with self._session.request(method, url, headers=fwd_hdrs, data=body, allow_redirects=False) as resp:
      out_hdrs = [f"{k}: {v}" for k, v in resp.headers.items() if k.lower() not in _HOP_HEADERS]
      chunked = not any(k.lower() == "content-length" for k in resp.headers)
      if chunked:
        out_hdrs.append("Transfer-Encoding: chunked")
      out_hdrs.append("Connection: close")
      head = (f"HTTP/1.1 {resp.status} {resp.reason or ''}\r\n" + "\r\n".join(out_hdrs) + "\r\n\r\n").encode("latin-1")
      started[0] = True
      cw.write(head)
      await asyncio.wait_for(cw.drain(), timeout=self._idle_timeout)
      async for chunk in resp.content.iter_any():
        if not chunk:
          continue
        cw.write((f"{len(chunk):x}\r\n".encode("ascii") + chunk + b"\r\n") if chunked else chunk)
        await asyncio.wait_for(cw.drain(), timeout=self._idle_timeout)
      if chunked:
        cw.write(b"0\r\n\r\n")
        await asyncio.wait_for(cw.drain(), timeout=self._idle_timeout)
