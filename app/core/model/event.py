import abc
from datetime import datetime
from typing import Any, ClassVar, Self, Type, TypeVar

from pydantic import BaseModel, Field, model_validator

T = TypeVar("T", bound=BaseModel)


class Modality:
  class Text(BaseModel):
    fallback_for: type['Modality.Image'] | type['Modality.Audio'] | type['Modality.Video'] | None = None

  class Image(BaseModel):
    payload_field: str
    detail: str = "low"
    image_format: str = "png"

  class Audio(BaseModel):
    payload_field: str
    audio_format: str = "mp3"

  class Video(BaseModel):
    payload_field: str
    video_format: str = "mp4"

class metadata(BaseModel):
  is_safe: bool = False
  ignorable: bool = False
  compactable: bool = True
  is_system: bool = False
  max_count: int | None = None
  overrides_previous: bool = False
  platform: str | None = None
  modality: Modality.Text | Modality.Image | Modality.Audio | Modality.Video = Modality.Text()

  def __call__(self, cls: Type[T]) -> Type[T]:
    cls.__metadata__ = self
    return cls

  @model_validator(mode="after")
  def check_metadata(self) -> Self:
    if not self.compactable and self.max_count is None:
      raise ValueError("max_count required when compactable is False")
    return self


class Options(BaseModel):
  ignored: bool = False
  safe: bool = True
  ai_generated: bool = False
  extras: dict[Any, Any] = Field(default_factory=dict)


class StreamEvent(BaseModel, abc.ABC):
  __metadata__: ClassVar[metadata] = metadata()
  options: Options = Field(default_factory=Options)
  timestamp: datetime = Field(default_factory=datetime.now)
  event_id: str | None = None

  @model_validator(mode="after")
  def _set_event_id(self):
    if self.event_id is None:
      self.event_id = str(self.timestamp)
    return self

  def as_message(self) -> "CommonEvents.Message | None":
    return None

  def __hash__(self):
    return hash(self.event_id)

class CommonEvents:
  class Message(StreamEvent):
    id: str
    message: str
    author: str
    platform: str | None = None
    replies_to_id: str | None = None
