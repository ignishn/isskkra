import asyncio
import base64
import json

import websockets
from reactivex import Observable, Subject

from app.core.model import StreamContext
from app.feature.transcribe.domain import Transcriptor
from app.feature.transcribe.model import TranscriptTurn


class OpenAITranscriptor(Transcriptor):
  async def transcribe(
    self,
    context: StreamContext,
    audio: Observable[bytes],
    transcription: Subject[TranscriptTurn],
  ):
    api_key = context.config.modules.transcriptor.openai.api_key
    base_url = context.config.modules.transcriptor.openai.base_url
    model = context.config.modules.transcriptor.openai.model

    ws_base_url = base_url.replace("http://", "ws://").replace(
      "https://", "wss://"
    )
    ws_url = (
      f"{ws_base_url}/realtime?model={model}&intent=transcription&language=ru"
    )

    try:
      async with websockets.connect(
        ws_url, additional_headers={"Authorization": f"Bearer {api_key}"}
      ) as ws:
        print(f"Connected to {ws_url}")

        await ws.send(
          json.dumps(
            {
              "type": "session.update",
              "session": {
                "modalities": ["text"],
                "input_audio_transcription": {"model": model, "language": "ru"},
                "create_response": False,
                "turn_detection": {
                  "type": "server_vad",
                  "threshold": 0.5,
                  "prefix_padding_ms": 300,
                  "silence_duration_ms": 500,
                },
              },
            }
          )
        )

        async def send_audio_chunk(data: bytes):
          try:
            b64 = base64.b64encode(data).decode("utf-8")
            print(f"Sending audio chunk: {len(b64)} bytes")
            await ws.send(
              json.dumps({"type": "input_audio_buffer.append", "audio": b64})
            )
          except Exception as e:
            print(f"Error sending audio: {e}")

        subscription = audio.subscribe(
          on_next=lambda data: asyncio.create_task(send_audio_chunk(data)),
          on_error=lambda e: print(f"Audio stream error: {e}"),
          on_completed=lambda: print("Audio stream completed"),
        )

        try:
          async for message in ws:
            try:
              event = json.loads(message)
              print(f"EVENT: {event}")
            except json.JSONDecodeError:
              print(f"Received non-JSON message: {type(message)}")

        finally:
          subscription.dispose()

    except websockets.exceptions.ConnectionClosed as e:
      print(f"WebSocket connection closed: {e}")
    except Exception as e:
      print(f"WebSocket error: {e}")
