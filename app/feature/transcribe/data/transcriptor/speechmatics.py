import asyncio
from typing import override

from loguru import logger
from reactivex import Observable, Subject
from speechmatics.rt import (
  AsyncClient,
  AudioEncoding,
  AudioFormat,
  ServerMessageType,
  StaticKeyAuth,
  TranscriptionConfig,
)

from app.core.model import StreamContext
from app.feature.transcribe.domain import Transcriptor
from app.feature.transcribe.model import TranscriptTurn


class SpeechmaticsTranscriptor(Transcriptor):
  @override
  async def transcribe(self,
    context: StreamContext,
    audio: Observable[bytes],
    transcription: Subject[TranscriptTurn]):
    sample_rate = context.config.modules.transcriptor.sample_rate
    api_key = context.config.modules.transcriptor.speechmatics.api_key
    stop_event = asyncio.Event()
    async with AsyncClient(
      api_key=api_key
    ) as client:
      @client.on(ServerMessageType.ADD_TRANSCRIPT)
      def on_transcript(transcript):
        logger.info(f"Received transcript: {transcript}")

      @client.on(ServerMessageType.ADD_PARTIAL_TRANSCRIPT)
      def on_partial_transcript(partial_transcript):
        logger.info(f"Received partial transcript: {partial_transcript}")

      @client.on(ServerMessageType.ERROR)
      def on_error(error):
        logger.error(f"Speechmatics error: {error}")
        stop_event.set()

      @client.on(ServerMessageType.END_OF_TRANSCRIPT)
      def on_end_of_transcript():
        logger.info("End of transcript")
        stop_event.set()

      def on_audio(audio_chunk: bytes):
        asyncio.create_task(client.send_audio(audio_chunk))

      await client.start_session(
        transcription_config=TranscriptionConfig(language="ru", enable_partials=True),
        audio_format=AudioFormat(encoding=AudioEncoding.PCM_S16LE, sample_rate=sample_rate)
      )
      with audio.subscribe(on_audio):
        await stop_event.wait()
