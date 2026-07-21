from abc import ABCMeta, abstractmethod

from reactivex import Subject


class StreamExtractor(metaclass=ABCMeta):
  @abstractmethod
  async def audio_from_url(
    self,
    url: str,
    outgoing: Subject[bytes],
    chunk_size: int = 5000,
    codec: str = "pcm_s16le",
  ):
    pass

  @abstractmethod
  async def audio_segments_from_url(
    self,
    url: str,
    outgoing: Subject[bytes],
    chunk_size_seconds: float = 5,
    codec: str = "ogg",
  ):
    pass

  @abstractmethod
  async def frames_from_url(
    self,
    url: str,
    outgoing: Subject[bytes],
    quality: str | None = None,
    fps: float = 2,
  ):
    pass

  @abstractmethod
  async def video_from_url(
    self,
    url: str,
    outgoing: Subject[bytes],
    chunk_size_seconds: float = 5,
    quality: str = "best",
  ):
    pass
