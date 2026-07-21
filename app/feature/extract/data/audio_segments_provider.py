import asyncio
import base64
from typing import override

from reactivex import Subject

from app.core.domain import EventProvider
from app.core.model import EventBus, TwitchEvent
from app.feature.ai_bot.model import AiBotRequest
from app.feature.encode.model import AudioContent, Message
from app.feature.transcribe.model.event import TranscriptionEvents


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
    params = context.config.modules.ai_bot.audio_descriptor
    outgoing_bytes: Subject[bytes] = Subject()

    async def save(bytes):
      data = base64.b64encode(bytes).decode('utf-8')
      if not descriptor_enabled:
        bus.publish(TwitchEvent.StreamAudioFragment(payload=data))
      if descriptor_enabled:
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
        if response.output:
          bus.publish(TranscriptionEvents.Turn(text=response.output))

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
