from pydantic import BaseModel


class BaseContent(BaseModel):
  class CacheControl(BaseModel):
    type: str = "ephemeral"
  type: str
  cache_control: CacheControl | None = None

class TextContent(BaseContent):
  text: str
  type: str = "input_text"


class ImageContent(BaseContent):
  detail: str
  image_url: str
  type: str = "input_image"

class VideoContent(BaseContent):
  video_url: str
  type: str = "input_video"


class AudioContent(BaseContent):
  class InputAudio(BaseModel):
    data: str
    format: str
  input_audio: InputAudio
  type: str = "input_audio"


MessageContent = TextContent | ImageContent | AudioContent | VideoContent


class Message(BaseModel):
  role: str
  content: list[MessageContent]
