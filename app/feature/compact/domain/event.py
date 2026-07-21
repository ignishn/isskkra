from app.core.model import StreamEvent
from app.core.model.event import metadata


class CompactionEvent:
  @metadata(overrides_previous=True)
  class CompactContext(StreamEvent):
    summary: str
