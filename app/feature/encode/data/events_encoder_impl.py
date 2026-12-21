import base64
from typing import Callable, override

from loguru import logger

from app.core.model import Modality, StreamEvent
from app.feature.encode.domain import EventsEncoder
from app.feature.encode.model import (
  AudioContent,
  ImageContent,
  Message,
  MessageContent,
  TextContent,
)
from app.feature.encode.model.message import VideoContent


class EventsEncoderImpl(EventsEncoder):
  @override
  def encode(
    self,
    events: list[StreamEvent],
    include_fitler: Callable[[StreamEvent], bool] | None = None,
    previous_events: list[StreamEvent] | None = None,
    **kwargs,
  ) -> list[Message]:
    if previous_events is not None:
      events = list(set(events) - set(previous_events))
    events = self._filtered(events, include_fitler)
    encoded_events = [self._encode_message(event) for event in events]
    if kwargs:
      logger.info(
        f"Encoding kwargs keys={list(kwargs.keys())} "
        f"chars={sum(len(str(v)) for v in kwargs.values())}"
      )
      kwargs_str = "\n\n".join(f"{k}: {v}" for k, v in kwargs.items())
      encoded_events.append(Message(role="user", content=[TextContent(text=kwargs_str)]))
    return encoded_events

  def _encode_message(self, event: StreamEvent) -> Message:
    role = "user"
    if event.options.ai_generated:
      role = "assistant"
    return Message(role=role, content=[self._encode_event(event)])

  def _encode_event(self, event: StreamEvent) -> MessageContent:
    modality = event.__metadata__.modality
    if isinstance(modality, Modality.Text):
      encoded_body = event.model_dump(
        exclude={"event_id", "timestamp", "options", "timestamp"}, exclude_none=True,
        exclude_defaults=True, exclude_unset=True
      )
      text = f"{event.__class__.__name__}[{event.event_id}] {encoded_body}"
      return TextContent(text=text)
    elif isinstance(modality, Modality.Image):
      payload = getattr(event, modality.payload_field)
      if isinstance(payload, bytes):
        base64_str = base64.b64encode(payload).decode("utf-8")
      elif isinstance(payload, str):
        base64_str = payload
      else:
        raise ValueError(f"Unknown payload type: {type(payload)}")
      return ImageContent(
        detail="low",
        image_url=f"data:image/{modality.image_format};base64,{base64_str}",
      )
    elif isinstance(modality, Modality.Audio):
      payload = getattr(event, modality.payload_field)
      if isinstance(payload, bytes):
        base64_str = base64.b64encode(payload).decode("utf-8")
      elif isinstance(payload, str):
        base64_str = payload
      else:
        raise ValueError(f"Unknown payload type: {type(payload)}")
      return AudioContent(
        input_audio=AudioContent.InputAudio(data=base64_str, format=modality.audio_format)
      )
    elif isinstance(modality, Modality.Video):
      payload = getattr(event, modality.payload_field)
      if isinstance(payload, bytes):
        base64_str = base64.b64encode(payload).decode("utf-8")
      elif isinstance(payload, str):
        base64_str = payload
      else:
        raise ValueError(f"Unknown payload type: {type(payload)}")
      return VideoContent(
        video_url=f"data:video/{modality.video_format};base64,{base64_str}"
      )
    raise ValueError(f"Unknown modality: {modality}")

  def _filtered(
    self,
    events: list[StreamEvent],
    include_fitler: Callable[[StreamEvent], bool] | None,
  ) -> list[StreamEvent]:
    return list(
      filter(
        lambda e: not (e.__metadata__.ignorable and e.options.ignored)
        and (include_fitler is None or include_fitler(e)),
        events,
      )
    )
