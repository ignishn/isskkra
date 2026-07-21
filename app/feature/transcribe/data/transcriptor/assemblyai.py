import asyncio
from typing import override

from assemblyai.streaming.v3 import (
  BeginEvent,
  StreamingClient,
  StreamingClientOptions,
  StreamingError,
  StreamingEvents,
  StreamingParameters,
  StreamingSessionParameters,
  TerminationEvent,
  TurnEvent,
)
from reactivex import Observable, Subject

from app.core.model import StreamContext
from app.core.shared import observable_to_generator
from app.feature.transcribe.domain import Transcriptor
from app.feature.transcribe.model import TranscriptTurn


class AssemblyAiTranscriptor(Transcriptor):
  @override
  async def transcribe(
    self,
    context: StreamContext,
    audio: Observable[bytes],
    transcription: Subject[TranscriptTurn],
  ):
    api_key = context.config.modules.transcriptor.assemblyai.api_key
    base_url = context.config.modules.transcriptor.assemblyai.base_url

    def on_begin(self: type[StreamingClient], event: BeginEvent):
      print(f"Start: {event}")

    def on_turn(self: type[StreamingClient], event: TurnEvent):
      print(f"{event.transcript} ({event.end_of_turn})")
      if event.end_of_turn and not event.turn_is_formatted:
        params = StreamingSessionParameters(
          format_turns=True,
        )
        self.set_params(params)

    def on_terminated(self: type[StreamingClient], event: TerminationEvent):
      print(
        f"Session terminated: {event.audio_duration_seconds} seconds of audio processed"
      )

    def on_error(self: type[StreamingClient], error: StreamingError):
      print(f"Error occurred: {error}")

    client = StreamingClient(
      StreamingClientOptions(
        api_key=api_key,
        api_host=base_url,
      )
    )

    client.on(StreamingEvents.Begin, on_begin)
    client.on(StreamingEvents.Turn, on_turn)
    client.on(StreamingEvents.Termination, on_terminated)
    client.on(StreamingEvents.Error, on_error)

    def start():
      client.connect(
        StreamingParameters(
          end_of_turn_confidence_threshold=0.1,
          sample_rate=16000,
          format_turns=True,
        )
      )
      client.stream(observable_to_generator(audio))

    try:
      await asyncio.to_thread(start)
    finally:
      client.disconnect(terminate=True)
