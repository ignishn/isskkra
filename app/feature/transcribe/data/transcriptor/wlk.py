import asyncio
import json
from typing import override

import websockets
from loguru import logger
from reactivex import Observable, Subject

from app.core.model import StreamContext
from app.feature.transcribe.domain import Transcriptor
from app.feature.transcribe.model import TranscriptTurn


class WlkTranscriptor(Transcriptor):
  @override
  async def transcribe(
    self,
    context: StreamContext,
    audio: Observable[bytes],
    transcription: Subject[TranscriptTurn],
  ):
    base_url = context.config.modules.transcriptor.wlk.base_url
    async with asyncio.TaskGroup() as tg:
      async with websockets.connect(base_url + "/asr") as conn:

        async def on_audio(data: bytes):
          await conn.send(data)

        audio.subscribe(lambda data: tg.create_task(on_audio(data)))
        cache = ""
        while True:
          try:
            received = await conn.recv()
            data_json: dict = json.loads(received)
            new_cache, turn = self._to_turn(cache, data_json)
            cache = new_cache
            if turn is not None:
              transcription.on_next(turn)
          except asyncio.CancelledError:
            raise
          except Exception:
            logger.exception("Error in WlkTranscriptor")

  def _to_turn(
    self, cache: str, data_json: dict
  ) -> tuple[str, TranscriptTurn | None]:
    lines: list[dict] = data_json["lines"]
    combined = " ".join([line["text"] for line in lines])
    diff = combined.replace(cache, "").strip()
    if not diff:
      return (combined, None)
    return (combined, TranscriptTurn(text=diff))
