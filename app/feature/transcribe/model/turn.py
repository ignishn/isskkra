from datetime import datetime
from pydantic import BaseModel


class TranscriptTurn(BaseModel):
  start: datetime | None = None
  end: datetime | None = None
  text: str
  speaker: str | None = None
