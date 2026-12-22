#!/usr/bin/env python3
"""Minimal bidirectional TCP <-> Unix domain socket bridge for --network=none sandboxes."""

import asyncio
import os
import signal
import sys


async def _pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
  try:
    while True:
      chunk = await reader.read(65536)
      if not chunk:
        break
      writer.write(chunk)
      await writer.drain()
  except (ConnectionError, asyncio.CancelledError, OSError):
    pass
  finally:
    try:
      if writer.can_write_eof():
        writer.write_eof()
    except OSError:
      pass


async def _bridge_pair(
  a_r: asyncio.StreamReader,
  a_w: asyncio.StreamWriter,
  b_r: asyncio.StreamReader,
  b_w: asyncio.StreamWriter,
) -> None:
  t1 = asyncio.create_task(_pipe(a_r, b_w))
  t2 = asyncio.create_task(_pipe(b_r, a_w))
  try:
    await asyncio.gather(t1, t2, return_exceptions=True)
  finally:
    for w in (a_w, b_w):
      try:
        w.close()
        await w.wait_closed()
      except OSError:
        pass


async def main() -> None:
  proxy_sock = os.environ.get("SANDBOX_PROXY_SOCK", "/run/sandbox-proxy/proxy.sock")
  proxy_port = int(os.environ.get("SANDBOX_LOCAL_PROXY_PORT", "3128"))
  novnc_sock = os.environ.get("SANDBOX_NOVNC_SOCK", "/run/sandbox-novnc/novnc.sock")
  enable_novnc = os.environ.get("SANDBOX_ENABLE_NOVNC", "1") == "1"

  servers: list[asyncio.AbstractServer] = []

  async def handle_proxy_client(
    client_r: asyncio.StreamReader, client_w: asyncio.StreamWriter
  ) -> None:
    try:
      remote_r, remote_w = await asyncio.wait_for(
        asyncio.open_unix_connection(proxy_sock), timeout=5.0
      )
    except (OSError, TimeoutError):
      client_w.close()
      return
    await _bridge_pair(client_r, client_w, remote_r, remote_w)

  servers.append(
    await asyncio.start_server(handle_proxy_client, host="127.0.0.1", port=proxy_port)
  )

  if enable_novnc and os.path.isdir(os.path.dirname(novnc_sock)):
    if os.path.exists(novnc_sock):
      try:
        os.unlink(novnc_sock)
      except OSError:
        pass

    async def handle_novnc_client(
      client_r: asyncio.StreamReader, client_w: asyncio.StreamWriter
    ) -> None:
      try:
        remote_r, remote_w = await asyncio.wait_for(
          asyncio.open_connection("127.0.0.1", 6080), timeout=5.0
        )
      except (OSError, TimeoutError):
        client_w.close()
        return
      await _bridge_pair(client_r, client_w, remote_r, remote_w)

    servers.append(await asyncio.start_unix_server(handle_novnc_client, path=novnc_sock))
    try:
      os.chmod(novnc_sock, 0o660)
    except OSError:
      pass

  stop_ev = asyncio.Event()
  loop = asyncio.get_running_loop()
  for sig in (signal.SIGTERM, signal.SIGINT):
    loop.add_signal_handler(sig, stop_ev.set)

  await stop_ev.wait()
  for srv in servers:
    srv.close()
    await srv.wait_closed()


if __name__ == "__main__":
  try:
    asyncio.run(main())
  except KeyboardInterrupt:
    sys.exit(0)
