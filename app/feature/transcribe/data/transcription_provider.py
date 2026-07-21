import asyncio
from typing import override

from reactivex import Subject

from app.core.domain import EventProvider
from app.core.model import EventBus
from app.feature.extract.domain import StreamExtractor
from app.feature.transcribe.data.transcriptor import TimeoutTranscriptor
from app.feature.transcribe.domain import Transcriptor
from app.feature.transcribe.model import TranscriptionEvents, TranscriptTurn


class TranscriptionProvider(EventProvider):
  @override
  async def run(
    self,
    bus: EventBus
  ):
    context = bus.subscription.value
    url = context.config.providers.transcription.url
    transcriptor: Transcriptor = context.config.modules.transcriptor.impl
    final_transcriptor: Transcriptor = TimeoutTranscriptor(transcriptor)
    stream_extractor: StreamExtractor = context.config.modules.extractor.impl
    sample_rate = context.config.modules.transcriptor.sample_rate
    stream_bytes = Subject[bytes]()
    transcription = Subject[TranscriptTurn]()

    def on_turn(turn: TranscriptTurn):
      event = TranscriptionEvents.Turn(
        start=turn.start, end=turn.end, text=turn.text, speaker=turn.speaker
      )
      bus.publish(event)

    sub = transcription.subscribe(on_turn)
    asyncio.create_task(
      stream_extractor.audio_from_url(url, stream_bytes, chunk_size=sample_rate)
    )
    try:
      await final_transcriptor.transcribe(context, stream_bytes, transcription)
    finally:
      sub.dispose()
