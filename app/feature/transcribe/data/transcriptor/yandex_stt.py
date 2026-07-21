from typing import override

import grpc
import yandex.cloud.ai.stt.v3.stt_pb2 as stt_pb2
import yandex.cloud.ai.stt.v3.stt_service_pb2_grpc as stt_service_pb2_grpc
from loguru import logger
from reactivex import Observable, Subject

from app.core.model import StreamContext
from app.core.shared import observable_to_generator, to_thread_with_loop
from app.feature.transcribe.domain import Transcriptor
from app.feature.transcribe.model import TranscriptTurn


class YandexSttTranscriptor(Transcriptor):
  @override
  async def transcribe(
    self,
    context: StreamContext,
    audio: Observable[bytes],
    transcription: Subject[TranscriptTurn],
  ):
    api_key = context.config.modules.transcriptor.yandex.api_key
    await to_thread_with_loop(
      lambda: self._generate_transcription(audio, transcription, api_key)
    )

  def _generate_transcription(
    self,
    audio: Observable[bytes],
    transcription: Subject[TranscriptTurn],
    api_key: str,
  ):
    cred = grpc.ssl_channel_credentials()
    channel = grpc.secure_channel("stt.api.cloud.yandex.net:443", cred)
    stub = stt_service_pb2_grpc.RecognizerStub(channel)
    it = stub.RecognizeStreaming(
      self._gen_requests(audio),
      metadata=(("authorization", f"Api-Key {api_key}"),),
    )
    try:
      for r in it:
        event_type, alternatives = r.WhichOneof("Event"), None
        if event_type == "final":
          alternatives = [a.text for a in r.final.alternatives]
          if alternatives and alternatives[0]:
            logger.info(f"Transcription received: {alternatives[0]}")
            transcription.on_next(TranscriptTurn(text=str(alternatives)))
    except grpc._channel._Rendezvous as err:
      logger.error(
        f"Error code {err._state.code}, message: {err._state.details}"
      )
      raise err
    finally:
      channel.close()

  def _gen_requests(self, audio: Observable[bytes]):
    recognize_options = stt_pb2.StreamingOptions(
      recognition_model=stt_pb2.RecognitionModelOptions(
        audio_format=stt_pb2.AudioFormatOptions(
          raw_audio=stt_pb2.RawAudio(
            audio_encoding=stt_pb2.RawAudio.LINEAR16_PCM,
            sample_rate_hertz=16000,
            audio_channel_count=1,
          )
        ),
        text_normalization=stt_pb2.TextNormalizationOptions(
          text_normalization=stt_pb2.TextNormalizationOptions.TEXT_NORMALIZATION_ENABLED,
          profanity_filter=True,
          literature_text=False,
        ),
        language_restriction=stt_pb2.LanguageRestrictionOptions(
          restriction_type=stt_pb2.LanguageRestrictionOptions.WHITELIST,
          language_code=["ru-RU"],
        ),
        audio_processing_type=stt_pb2.RecognitionModelOptions.REAL_TIME,
      )
    )
    yield stt_pb2.StreamingRequest(session_options=recognize_options)

    generator = observable_to_generator(audio)
    for data in generator:
      if not data:
        break
      yield stt_pb2.StreamingRequest(chunk=stt_pb2.AudioChunk(data=data))
