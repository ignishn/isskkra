import asyncio
import base64
from typing import Callable, override

from reactivex import Observable, Subject

from app.core.model import StreamContext
from app.feature.transcribe.domain import Transcriptor
from app.feature.transcribe.model import TranscriptTurn


class NoopTranscriptor(Transcriptor):
  @override
  async def transcribe(
    self,
    context: StreamContext,
    audio: Observable[bytes],
    transcription: Subject[TranscriptTurn],
  ):
    def on_audio(data: bytes):
      transcription.on_next(
        TranscriptTurn(text=base64.b64encode(data).decode())
      )

    sub = audio.subscribe(on_audio)
    await asyncio.Future()
    sub.dispose()
