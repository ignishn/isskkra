from datetime import datetime

from app.core.model import Modality, StreamEvent
from app.core.model.event import metadata


class TranscriptionEvents:
  @metadata(
    modality=Modality.Text(fallback_for=Modality.Audio),
  )
  class Turn(StreamEvent):
    start: datetime | None = None
    end: datetime | None = None
    text: str
    speaker: str | None = None
