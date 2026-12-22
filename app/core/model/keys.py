from typing import Literal

from pydantic import Field

from app.core.domain import CommandEndpoint, EventFilter, EventProvider
from app.core.model import ConfigModel
from app.feature.ai_bot.domain import AiBot, SessionStorage
from app.feature.encode.domain import EventsEncoder
from app.feature.extract.domain import StreamExtractor
from app.feature.memory.domain import MemoryStore
from app.feature.sandbox.data.sandbox_manager import SandboxManager
from app.feature.tool.domain import ToolServer
from app.feature.transcribe.domain import Transcriptor


class Config(ConfigModel):
  class Providers(ConfigModel):
    class Twitch(ConfigModel):
      impl: EventProvider
      client_id: str
      client_secret: str
      auth_scope: list[str]
      bot_id: str
      owner_id: str
      sub: str
      sub_id: str
      allowed_emotes: list[str]
      enable_username_response_healing: bool = False

    class AiBot(ConfigModel):
      class Spontaneous(ConfigModel):
        enabled: bool = False
        min_interval: int = 60
        max_interval: int = 120
        only_when_online: bool = True
        min_new_events: int = 3
        instruction: str = (
          "React ONLY to the most recent events from the last 15-20 seconds "
          "(latest audio/transcription, latest frame description, or latest chat messages) — "
          "never comment on older frames or chat topics from 1+ minutes ago. "
          "Write one short, natural Twitch chat comment on strictly one topic as a regular viewer; "
          "do not use the '!!!' TTS prefix on spontaneous comments. "
          "If your comment reacts to a specific viewer's chat message, you MUST pass its exact id in replies_to_id; "
          "omit replies_to_id ONLY when reacting directly to the streamer's speech or video. "
          "If nothing interesting happened in the last 20 seconds, stay silent and do not call send_event."
        )

      class Director(ConfigModel):
        enabled: bool = True
        only_when_online: bool = True
        high_debounce_seconds: float = 1.2
        normal_debounce_seconds: float = 2.5
        min_normal_check_interval_seconds: float = 8.0
        min_new_events_for_normal: int = 2
        min_gap_seconds: int = 5
        medium_max_sov: float = 0.18
        low_max_sov: float = 0.12
        unanswered_question_defer_seconds: float = 7.0
        fast_wave_enabled: bool = True
        user_spam_cooldown_seconds: int = 60

      impl: EventProvider
      match_regex: str
      instruction: str
      cooldown: int = 30
      spontaneous: Spontaneous = Field(default_factory=Spontaneous)
      director: Director = Field(default_factory=Director)

    class Compacter(ConfigModel):
      impl: EventProvider
      max_events: int

    class MemoryConsolidator(ConfigModel):
      impl: EventProvider
      enabled: bool = True
      batch_messages: int = 25
      min_idle_messages: int = 6
      idle_seconds: int = 180
      cooldown_seconds: float = 30.0
      reflect_every_n_episodes: int = 5
      max_active_facts_per_entity: int = 12

    class Transcription(ConfigModel):
      impl: EventProvider
      url: str

    class Frames(ConfigModel):
      class Descriptor(ConfigModel):
        enabled: bool = False
        detail: str = "low"

      impl: EventProvider
      url: str
      quality: str
      fps: float
      descriptor: Descriptor

    class VideoSegments(ConfigModel):
      class Descriptor(ConfigModel):
        enabled: bool = False

      impl: EventProvider
      url: str
      segment_size: float
      quality: str
      descriptor: Descriptor

    class AudioSegments(ConfigModel):
      class Descriptor(ConfigModel):
        enabled: bool = False

      impl: EventProvider
      url: str
      segment_size: float
      descriptor: Descriptor
      codec: str = "ogg"

    impl: list[EventProvider]
    twitch: Twitch
    compacter: Compacter
    memory_consolidator: MemoryConsolidator | None = None
    transcription: Transcription
    ai_bot: AiBot
    frames: Frames
    video_segments: VideoSegments
    audio_segments: AudioSegments

  class Modules(ConfigModel):
    class AiBot(ConfigModel):
      class Params(ConfigModel):
        class Features(ConfigModel):
          class Modality(ConfigModel):
            text: bool = True
            image: bool = False
            audio: bool = False
            video: bool = False

          class Memory(ConfigModel):
            class Prefetch(ConfigModel):
              enabled: bool = False
              context_limit: int = 10
              context_offset: int = 0

            class Save(ConfigModel):
              enabled: bool = False
              context_limit: int = 10
              context_offset: int = 0

            prefetch: Prefetch = Field(default_factory=Prefetch)
            save: Save = Field(default_factory=Save)
            search_limit: int = 10

          class Context(ConfigModel):
            enabled: bool = False
            limit: int = 0

          class Session(ConfigModel):
            enabled: bool = False
            session_id: str | None = None

          tools: list[ToolServer] = []
          max_tool_calls: int = 10
          mcp_servers: list[str] = []
          context: Context = Context()
          memory: Memory = Memory()
          modality: Modality = Modality()
          allowed_send_events: list[str] = []
          session: Session = Session()

        class Settings(ConfigModel):
          class Cache(ConfigModel):
            class Policy(ConfigModel):
              cache_every_event: int = 1
            enabled: bool = False
            type: str = "ephemeral"
            policy: Policy = Policy()

          class Reasoning(ConfigModel):
            effort: str | None = None

          temperature: float | None = None
          top_p: float | None = None
          seed: int | None = None
          max_tokens: int | None = None
          cache: Cache = Cache()
          reasoning: Reasoning = Field(default_factory=Reasoning)

        agent_name: str
        workflow_name: str
        api_key: str
        base_url: str
        model: str
        extra_body: dict = {}
        system_prompt: str
        settings: Settings = Settings()
        features: Features = Features()

      class Tracing(ConfigModel):
        api_key: str | None = None
        include_sensitive_data: bool = False

      impl: AiBot
      tracing: Tracing
      response: Params
      safety_check: Params
      compaction: Params
      frame_descriptor: Params
      audio_descriptor: Params
      addressing_detector: Params
      chatter_director: Params | None = None
      memory_consolidator: Params | None = None

    class Extractor(ConfigModel):
      impl: StreamExtractor

    class Transcriptor(ConfigModel):
      class Assemblyai(ConfigModel):
        api_key: str
        base_url: str

      class Vosk(ConfigModel):
        base_url: str

      class Wlk(ConfigModel):
        base_url: str
        model: str

      class OpenAI(ConfigModel):
        api_key: str
        base_url: str
        model: str

      class Yandex(ConfigModel):
        api_key: str

      class Elevenlabs(ConfigModel):
        api_key: str

      class Speechmatics(ConfigModel):
        api_key: str

      class GeminiLive(ConfigModel):
        api_key: str
        model: str
        system_instructions: str

      class Timeout(ConfigModel):
        seconds: int
        restart_delay: int

      impl: Transcriptor
      sample_rate: int
      assemblyai: Assemblyai
      vosk: Vosk
      wlk: Wlk
      openai: OpenAI
      yandex: Yandex
      elevenlabs: Elevenlabs
      speechmatics: Speechmatics
      gemini_live: GeminiLive
      timeout: Timeout

    class Memory(ConfigModel):
      class Embedding(ConfigModel):
        model: str = ""
        provider: str = "none"
        base_url: str = ""
        api_key: str = ""
        dims: int | None = None

      class Sqlite(ConfigModel):
        db_path: str = "storage/memory.sqlite"
        recent_episodes_limit: int = 2
        max_facts_in_profile: int = 5
        dedup_cosine_threshold: float = 0.90
        rrf_k: int = 60

      impl: MemoryStore
      embedding: Embedding
      sqlite: Sqlite = Field(default_factory=Sqlite)

    class ContextEncoder(ConfigModel):
      impl: EventsEncoder

    class SessionStorage(ConfigModel):
      impl: SessionStorage
    class Compacter(ConfigModel):
      max_turns: int
      turns_offset: int

    class Sandbox(ConfigModel):
      class Llm(ConfigModel):
        base_url: str
        api_key: str
        model: str

      impl: SandboxManager
      enabled: bool = True
      runner: Literal["vibe", "opencode"] = "vibe"
      image: str = "isskkra-sandbox:latest"
      workspace_root: str | None = None
      memory_limit: str = "4g"
      cpu_limit: float = 2.0
      pids_limit: int = 256
      shm_size: str = "2g"
      novnc_port: int | None = 0
      upstream_proxy: str | None = None
      exa_mcp_url: str | None = None
      task_timeout_seconds: int = 600
      max_turns: int = 100
      cooldown_seconds: int = 5
      disk_quota_mb: int = 2048
      stop_container_on_shutdown: bool = False
      llm: Llm

    ai_bot: AiBot
    extractor: Extractor
    transcriptor: Transcriptor
    memory: Memory
    context_encoder: ContextEncoder
    compacter: Compacter
    session_storage: SessionStorage
    sandbox: Sandbox | None = None

  class Filters(ConfigModel):
    class Banwords(ConfigModel):
      words: list[str]
      words_regex: list[str]
      redacted_text: str
      fallback_text: str

    class AiSafety(ConfigModel):
      instruction: str

    impl: list[EventFilter]
    banwords: Banwords
    ai_safety: AiSafety

  class Tools(ConfigModel):
    class ToolServerDescription(ConfigModel):
      impl: ToolServer
      description: str
      tool_type: Literal["http", "sse", "local", "func"] = "func"
      url: str | None = None
      headers: dict | None = None
      timeout: int = 10
      requires_approval: bool = False
      allowed_tools: list[str] | None = None
      denied_tools: list[str] | None = None

    class SendEvent(ToolServerDescription):
      class AllowedEvent(ConfigModel):
        class Cooldown(ConfigModel):
          seconds: int
          error_description: str

        name: str
        description: str
        cooldown: Cooldown | None = None

      allowed_events: list[AllowedEvent] = []
      cooldown: AllowedEvent.Cooldown
      max_queued: int = 1
      queue_delay_seconds: int = 5

    class MemorySearch(ToolServerDescription):
      limit: int

    class MemoryAdd(ToolServerDescription):
      pass

    impl: list[ToolServer]
    remote: list[str]
    knowledge_search: MemorySearch
    knowledge_add: MemoryAdd
    send_event: SendEvent
    sandbox_delegate: ToolServerDescription | None = None
    sandbox_status: ToolServerDescription | None = None
    sandbox_cancel: ToolServerDescription | None = None

  class Commands(ConfigModel):
    class Pasta(ConfigModel):
      impl: CommandEndpoint
      min_participants: int
      max_participants: int
      max_age: int
      cooldown: int
      chance: float = 1

    impl: list[CommandEndpoint]
    pasta: Pasta

  providers: Providers
  modules: Modules
  filters: Filters
  tools: Tools
  commands: Commands
  channel: str | None = None
