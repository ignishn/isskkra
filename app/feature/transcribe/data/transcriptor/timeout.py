import asyncio

from loguru import logger
from reactivex import Observable, Subject

from app.core.model import StreamContext
from app.feature.transcribe.domain import Transcriptor
from app.feature.transcribe.model import TranscriptTurn


class TimeoutTranscriptor(Transcriptor):
  def __init__(self, transcriptor: Transcriptor):
    self.transcriptor = transcriptor

  async def transcribe(
    self,
    context: StreamContext,
    audio: Observable[bytes],
    transcription: Subject[TranscriptTurn],
  ):
    while True:
      try:
        async with asyncio.timeout(
          context.config.modules.transcriptor.timeout.seconds
        ):
          await self.transcriptor.transcribe(context, audio, transcription)
      except asyncio.TimeoutError:
        logger.info("Restarting transcriptor")
      except Exception:
        logger.exception(f"{self.transcriptor} failed")
        await asyncio.sleep(
          context.config.modules.transcriptor.timeout.restart_delay
        )
