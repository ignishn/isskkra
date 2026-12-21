import asyncio
import base64
import re
from typing import override

from reactivex import Subject

from app.core.domain import EventProvider
from app.core.model import EventBus, TwitchEvent
from app.feature.ai_bot.model import AiBotRequest
from app.feature.encode.model import AudioContent, Message
from app.feature.transcribe.model.event import TranscriptionEvents

# Collapse hallucinated repetition loops like "нету, нету, нету, нету..." or "ano, ano, ano..."
_REPEATED_TOKEN_RE = re.compile(
  r"(\b[\wа-яА-ЯёЁ\-]{1,20}\b)(?:[\s,.;:!?]+\1){3,}",
  re.IGNORECASE,
)
_REPEATED_BIGRAM_RE = re.compile(
  r"(\b[\wа-яА-ЯёЁ\-]+\s+[\wа-яА-ЯёЁ\-]+\b)(?:[\s,.;:!?]+\1){3,}",
  re.IGNORECASE,
)
_TIMESTAMP_LINE_RE = re.compile(
  r"^\s*\d{2}(?::\d{2,3}){1,3}(?:\s*-\s*\d{2}(?::\d{2,3}){1,3})?\s*$",
  re.MULTILINE,
)
_INLINE_TIMESTAMP_RE = re.compile(r"\b\d{2}(?::\d{2,3}){1,3}\b")
_SPEAKER_PREFIX_RE = re.compile(r"^\s*Speaker\s+\d+:\s*", re.IGNORECASE)
_BRACKET_TAG_RE = re.compile(r"\[[^\]]{1,40}\]")


def _line_has_speech(line: str) -> bool:
  stripped = _SPEAKER_PREFIX_RE.sub("", line)
  stripped = _BRACKET_TAG_RE.sub(" ", stripped)
  stripped = _INLINE_TIMESTAMP_RE.sub(" ", stripped)
  words = re.findall(r"[A-Za-zА-Яа-яЁё0-9]+", stripped)
  return bool(words)


def sanitize_transcript(text: str, segment_seconds: float = 5.0) -> str | None:
  if not text or not text.strip():
    return None

  cleaned = _TIMESTAMP_LINE_RE.sub("", text)
  cleaned = _REPEATED_TOKEN_RE.sub(r"\1", cleaned)
  cleaned = _REPEATED_BIGRAM_RE.sub(r"\1", cleaned)
  cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()

  lines = [ln.strip() for ln in cleaned.splitlines() if ln.strip()]
  meaningful_lines = [ln for ln in lines if _line_has_speech(ln)]
  if not meaningful_lines:
    return None

  # Drop impossible hallucinated multi-turn scripts for a short audio chunk
  speaker_turns = sum(1 for ln in meaningful_lines if _SPEAKER_PREFIX_RE.match(ln))
  max_speaker_turns = max(6, int(segment_seconds * 1.2))
  if speaker_turns > max_speaker_turns:
    return None

  result = "\n".join(meaningful_lines)
  speech_only = _BRACKET_TAG_RE.sub(" ", _SPEAKER_PREFIX_RE.sub("", result))
  word_count = len(re.findall(r"[A-Za-zА-Яа-яЁё0-9]+", speech_only))
  max_words = max(45, int(segment_seconds * 9))
  if word_count > max_words:
    return None

  # If a massive chunk collapsed down to a tiny stub of a hallucinated loop, drop it
  if len(text) > 120 and len(result) < 25:
    return None
  return result


class AudioSegmentsProvider(EventProvider):
  @override
  async def run(self, bus: EventBus):
    context = bus.subscription.value
    extractor = context.config.modules.extractor.impl
    url = context.config.providers.audio_segments.url
    segment_size = context.config.providers.audio_segments.segment_size
    codec = context.config.providers.audio_segments.codec
    descriptor_enabled = context.config.providers.audio_segments.descriptor.enabled
    ai_bot = context.config.modules.ai_bot.impl
    outgoing_bytes: Subject[bytes] = Subject()

    async def save(bytes):
      data = base64.b64encode(bytes).decode('utf-8')
      if not descriptor_enabled:
        bus.publish(TwitchEvent.StreamAudioFragment(payload=data))
      if descriptor_enabled:
        params = bus.context.config.modules.ai_bot.audio_descriptor
        response = await ai_bot.run(bus, request=AiBotRequest(
          params=params,
          instructions=[
            Message(role="user", content=[
              AudioContent(
                input_audio=AudioContent.InputAudio(
                  data=data,
                  format=codec
                )
              )
            ])
          ]
        ))
        cleaned = (
          sanitize_transcript(response.output, segment_seconds=segment_size)
          if isinstance(response.output, str)
          else None
        )
        if cleaned:
          bus.publish(TranscriptionEvents.Turn(text=cleaned))

    sub = outgoing_bytes.subscribe(lambda bytes: asyncio.create_task(save(bytes)))
    try:
      await extractor.audio_segments_from_url(
        url,
        outgoing_bytes,
        chunk_size_seconds=segment_size,
        codec=codec,
      )
    finally:
      sub.dispose()
