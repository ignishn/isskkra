import asyncio

from google import genai
from google.genai import types
from reactivex import Observable, Subject

from app.core.model import StreamContext
from app.feature.transcribe.domain import Transcriptor
from app.feature.transcribe.model import TranscriptTurn


class GeminiLiveTranscriptor(Transcriptor):
  async def transcribe(
    self,
    context: StreamContext,
    audio: Observable[bytes],
    transcription: Subject[TranscriptTurn],
  ):
    api_key = context.config.modules.transcriptor.gemini_live.api_key
    model = context.config.modules.transcriptor.gemini_live.model
    system_instructions = context.config.modules.transcriptor.gemini_live.system_instructions
    client = genai.Client(
      api_key=api_key,
    )
    config = types.LiveConnectConfig(
      response_modalities=[types.Modality.AUDIO],
      system_instruction=system_instructions,
      output_audio_transcription=types.AudioTranscriptionConfig(),
      speech_config=types.SpeechConfig(
        language_code="ru-RU",
      ),
      thinking_config=types.ThinkingConfig(
        thinking_level=types.ThinkingLevel.MINIMAL,
        thinking_budget=0
      ),
      input_audio_transcription=types.AudioTranscriptionConfig(),
      realtime_input_config=types.RealtimeInputConfig(
        automatic_activity_detection=types.AutomaticActivityDetection(
          disabled=True
        )
      )
    )
    async with client.aio.live.connect(model=model, config=config) as session:
      async def on_audio(audio_bytes: bytes):
        await session.send_realtime_input(
          audio=types.Blob(data=audio_bytes, mime_type="audio/pcm;rate=16000")
        )
      await session.send_realtime_input(activity_start=types.ActivityStart())
      with audio.subscribe(lambda a: asyncio.create_task(on_audio(a))):
        async for response in session.receive():
          if response.server_content is None:
            continue
          input_transcript = response.server_content.input_transcription
          output_transcript = response.server_content.output_transcription
          if output_transcript and output_transcript.finished and output_transcript.text:
            transcription.on_next(TranscriptTurn(text=output_transcript.text))
