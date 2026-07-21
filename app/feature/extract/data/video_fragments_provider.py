import asyncio
import base64
from typing import override

from reactivex import Subject

from app.core.domain import EventProvider
from app.core.model import EventBus, TwitchEvent
from app.feature.ai_bot.model import AiBotRequest
from app.feature.encode.model import ImageContent, Message
from app.feature.encode.model.message import VideoContent


class VideoFragmentsProvider(EventProvider):
  @override
  async def run(self, bus: EventBus):
    context = bus.subscription.value
    extractor = context.config.modules.extractor.impl
    ai_bot = context.config.modules.ai_bot.impl
    params = context.config.modules.ai_bot.frame_descriptor
    url = context.config.providers.video_segments.url
    quality = context.config.providers.video_segments.quality
    segment_size = context.config.providers.video_segments.segment_size
    enable_description = context.config.providers.frames.descriptor.enabled
    outgoing_bytes: Subject[bytes] = Subject()

    async def save(bytes):
      data = base64.b64encode(bytes).decode('utf-8')
      bus.publish(TwitchEvent.StreamVideoFragment(payload=data))
      if enable_description:
        format = TwitchEvent.StreamVideoFragment.__metadata__.modality.video_format
        response = await ai_bot.run(bus, AiBotRequest(params=params, instructions=[
          Message(role="user", content=[
            VideoContent(
              video_url=f"data:video/{format};base64,{data}"
            )
          ])
        ]))
        bus.publish(TwitchEvent.StreamFrameDescription(description=response.output))

    sub = outgoing_bytes.subscribe(lambda bytes: asyncio.create_task(save(bytes)))
    try:
      await extractor.video_from_url(url, outgoing_bytes, quality=quality, chunk_size_seconds=segment_size)
    finally:
      sub.dispose()
