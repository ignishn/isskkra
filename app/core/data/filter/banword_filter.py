import re

from loguru import logger

from app.core.domain import EventFilter
from app.core.model import EventBus, StreamContext, StreamEvent, TwitchEvent
from app.core.shared import traverse_strings_in_obj


class BanwordFilter(EventFilter):
  async def filter(
    self, bus: EventBus, context: StreamContext, event: StreamEvent
  ) -> StreamEvent | None:
    if event.__metadata__.is_safe:
      return event
    banwords_regexs = context.config.filters.banwords.words_regex
    banwords = list(map(lambda x: re.compile(x), banwords_regexs))
    if banword := self._contains_banwords(event, banwords):
      self._redact_event(event, banwords, context.config.filters.banwords.redacted_text)
      if self._contains_banwords(event, banwords):
        logger.warning(
          f"Banword '{banword}' detected in event. Dropping event."
        )
        return None
    return event

  def _contains_banwords(self, event: StreamEvent, banwords: list[re.Pattern]) -> re.Pattern | None:
    event_str = str(event)
    for banword in banwords:
      if banword.search(event_str):
        return banword
    return None

  def _redact_event(self, target, banwords: list[re.Pattern], redacted_text: str):
    traverse_strings_in_obj(target, lambda x: self._redact_str(x, banwords, redacted_text))

  def _redact_str(self, string: str, banwords: list[re.Pattern], redacted_text: str) -> str:
    for banword in banwords:
      string = re.sub(banword, redacted_text, string)
    return string
