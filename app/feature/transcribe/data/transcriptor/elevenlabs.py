import asyncio
import base64
from typing import override

from elevenlabs import (
  AudioFormat,
  CommitStrategy,
  ElevenLabs,
  RealtimeAudioOptions,
  RealtimeEvents,
)
from loguru import logger
from reactivex import Observable, Subject

from app.core.model import StreamContext
from app.feature.transcribe.domain import Transcriptor
from app.feature.transcribe.model import TranscriptTurn


class ElevenLabsTranscriptor(Transcriptor):
  @override
  async def transcribe(self,
    context: StreamContext,
    audio: Observable[bytes],
    transcription: Subject[TranscriptTurn]):
    sample_rate = context.config.modules.transcriptor.sample_rate
    elevenlabs = ElevenLabs(
      api_key=context.config.modules.transcriptor.elevenlabs.api_key
    )
    stop_event = asyncio.Event()
    connection = await elevenlabs.speech_to_text.realtime.connect(RealtimeAudioOptions(
      model_id="scribe_v2_realtime",
      audio_format=AudioFormat.PCM_16000,
      sample_rate=sample_rate,
      commit_strategy=CommitStrategy.MANUAL,
      include_timestamps=True,
    ))

    def on_session_started(data):
      logger.info(f"Session started: {data}")

    def on_partial_transcript(data):
      logger.info(f"Partial transcript: {data}")

    def on_commited_transcript(data):
      logger.info(f"Commited transcript: {data}")

    def on_commited_transcript_with_timestamps(data):
      logger.info(f"Commited transcript with timestamps: {data}")

    def on_error(error):
      logger.error(f"Error: {error}")
      stop_event.set()

    def on_close():
      logger.info("Connection closed")
      stop_event.set()

    connection.on(RealtimeEvents.SESSION_STARTED, on_session_started)
    connection.on(RealtimeEvents.PARTIAL_TRANSCRIPT, on_partial_transcript)
    connection.on(RealtimeEvents.COMMITTED_TRANSCRIPT, on_commited_transcript)
    connection.on(RealtimeEvents.COMMITTED_TRANSCRIPT_WITH_TIMESTAMPS, on_commited_transcript_with_timestamps)
    connection.on(RealtimeEvents.ERROR, on_error)
    connection.on(RealtimeEvents.CLOSE, on_close)

    def on_audio(data: bytes):
      chunk_base64 = base64.b64encode(data).decode('utf-8')
      asyncio.create_task(connection.send({"audio_base_64": chunk_base64, "sample_rate": sample_rate}))

    with audio.subscribe(on_audio):
      await stop_event.wait()
