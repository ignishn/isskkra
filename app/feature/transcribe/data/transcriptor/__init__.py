from .assemblyai import AssemblyAiTranscriptor
from .elevenlabs import ElevenLabsTranscriptor
from .gemini_live import GeminiLiveTranscriptor
from .noop import NoopTranscriptor
from .openai import OpenAITranscriptor
from .speechmatics import SpeechmaticsTranscriptor
from .timeout import TimeoutTranscriptor
from .vosk import VoskTranscriptor
from .wlk import WlkTranscriptor


def __getattr__(name: str):
  if name == "YandexSttTranscriptor":
    from .yandex_stt import YandexSttTranscriptor

    return YandexSttTranscriptor
  raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

__all__ = [
  "AssemblyAiTranscriptor",
  "ElevenLabsTranscriptor",
  "NoopTranscriptor",
  "OpenAITranscriptor",
  "TimeoutTranscriptor",
  "VoskTranscriptor",
  "WlkTranscriptor",
  "YandexSttTranscriptor",
  "SpeechmaticsTranscriptor",
  "GeminiLiveTranscriptor"
]
