import asyncio
import base64
from typing import override

from reactivex import Subject

from app.core.domain import EventProvider
from app.core.model import EventBus, TwitchEvent
from app.feature.ai_bot.model import AiBotRequest
from app.feature.encode.model import ImageContent, Message


class StreamFramesProvider(EventProvider):
  @override
  async def run(self, bus: EventBus):
    context = bus.subscription.value
    extractor = context.config.modules.extractor.impl
    ai_bot = context.config.modules.ai_bot.impl
    params = context.config.modules.ai_bot.frame_descriptor
    url = context.config.providers.frames.url
    quality = context.config.providers.frames.quality
    fps = context.config.providers.frames.fps
    enable_description = context.config.providers.frames.descriptor.enabled
    descriptor_detail = context.config.providers.frames.descriptor.detail
    outgoing_bytes: Subject[bytes] = Subject()

    async def save(bytes):
      data = base64.b64encode(bytes).decode('utf-8')
      if not enable_description:
        bus.publish(TwitchEvent.StreamFrame(b64encoded_frame=data))
      if enable_description:
        response = await ai_bot.run(bus, AiBotRequest(params=params, instructions=[
          Message(role="user", content=[
            ImageContent(
              detail=descriptor_detail,
              image_url=f"data:image/png;base64,{data}"
            )
          ])
        ]))
        bus.publish(TwitchEvent.StreamFrameDescription(description=response.output))

    sub = outgoing_bytes.subscribe(lambda bytes: asyncio.create_task(save(bytes)))
    try:
      await extractor.frames_from_url(url, outgoing_bytes, quality=quality, fps=fps)
    finally:
      sub.dispose()
