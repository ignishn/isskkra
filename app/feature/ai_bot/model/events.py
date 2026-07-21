from app.core.model import StreamEvent
from app.core.model.event import metadata


class AiBotEvent:
  @metadata(
    # True here because these turns are ai-generated and
    # never shown to user
    is_safe=True
  )
  class AiTurn(StreamEvent):
    # No fields because everything is in options.extras
    pass
