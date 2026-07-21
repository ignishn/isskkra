import asyncio
import json
from typing import override

import websockets
from loguru import logger
from reactivex import Observable, Subject

from app.core.model import StreamContext
from app.feature.transcribe.domain import Transcriptor
from app.feature.transcribe.model import TranscriptTurn


class VoskTranscriptor(Transcriptor):
  @override
  async def transcribe(
    self,
    context: StreamContext,
    audio: Observable[bytes],
    transcription: Subject[TranscriptTurn],
  ):
    base_url = context.config.modules.transcriptor.vosk.base_url
    async with websockets.connect(base_url) as conn:
      await conn.send(json.dumps({"config": {"sample_rate": 16000}}))

      async def on_audio(data: bytes):
        await conn.send(data)

      audio.subscribe(lambda data: asyncio.create_task(on_audio(data)))
      while True:
        with logger.catch():
          received = await conn.recv()
          data_json: dict = json.loads(received)
          if data_json.get("text") is None:
            continue
          transcription.on_next(TranscriptTurn(text=data_json["text"]))
