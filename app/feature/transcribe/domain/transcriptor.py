from abc import ABCMeta, abstractmethod

from reactivex import Observable, Subject

from app.core.model import StreamContext
from app.feature.transcribe.model import TranscriptTurn


class Transcriptor(metaclass=ABCMeta):
  @abstractmethod
  async def transcribe(
    self,
    context: StreamContext,
    audio: Observable[bytes],
    transcription: Subject[TranscriptTurn],
  ):
    pass
