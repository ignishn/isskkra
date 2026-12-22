{
  lib,
  secrets,
  integrations,
  tools,
  filters,
  ...
}:
{
  ai_bot = rec {
    impl = "app.feature.ai_bot.data.openai_ai_bot.OpenAIBot";
    tracing = {
      api_key = secrets.modules.ai_bot.tracing.api_key;
      include_sensitive_data = false;
    };
    response = lib.recursiveUpdate integrations.models.gemini-3-flash {
      agent_name = "responser";
      workflow_name = "Response";
      extra_body = {
        # max_completion_tokens = modules.ai_bot.response.settings.max_tokens;
      };
      settings = {
        max_tokens = 5000;
        temperature = 0.75;
        top_p = 0.95;
        cache = {
          enabled = true;
          policy = {
            cache_every_event = 5;
          };
        };
        reasoning = {
          effort = "low";
        };
      };
      features = {
        tools = tools.impl;
        max_tool_calls = 4;
        mcp_servers = tools.remote;
        # Not using context here because it is handled by the session
        context.enabled = false;
        memory = {
          search_limit = 5;
          prefetch = {
            enabled = true;
            context_limit = 6;
            context_offset = 0;
          };
          save = {
            enabled = false;
            context_limit = 2;
            context_offset = 0;
          };
        };
        session = {
          enabled = true;
        };
      };
      system_prompt = import ./prompts/response.nix { inherit filters; };
    };
    safety_check = lib.recursiveUpdate integrations.models.qwen-3-5-4b {
      agent_name = "Safety Checker";
      workflow_name = "Safety Check";
      extra_body = {
        chat_template_kwargs = {
          enable_thinking = false;
        };
      };
      settings = {
        max_tokens = 1;
        temperature = 0.0;
      };
      system_prompt = import ./prompts/safety_check.nix { inherit filters; };
    };
    compaction = lib.recursiveUpdate integrations.models.gemini-3-flash {
      agent_name = "compacter";
      workflow_name = "Compact";
      settings = {
        max_tokens = 2000;
        temperature = 0.3;
        top_p = 0.95;
        reasoning = {
          effort = "low";
        };
      };
      features = {
        context.enabled = false;
      };
      system_prompt = import ./prompts/compaction.nix { };
    };
    frame_descriptor = lib.recursiveUpdate integrations.models.qwen-3-5-4b {
      agent_name = "Frame descriptor";
      workflow_name = "Frame Description";
      extra_body = {
        chat_template_kwargs = {
          enable_thinking = false;
        };
      };
      system_prompt = import ./prompts/frame_descriptor.nix { };
    };
    audio_descriptor = lib.recursiveUpdate integrations.models.gemini-2-5-flash-lite {
      agent_name = "Audio descriptor";
      workflow_name = "Audio Description";
      system_prompt = import ./prompts/audio_descriptor.nix { };
      settings = {
        max_tokens = 150;
        temperature = 0.0;
      };
    };
    addressing_detector = lib.recursiveUpdate integrations.models.qwen-3-5-4b {
      agent_name = "Addressing detector";
      workflow_name = "Addressing Detection";
      extra_body = {
        chat_template_kwargs = {
          enable_thinking = false;
        };
      };
      settings = {
        max_tokens = 80;
        temperature = 0.0;
      };
      features = {
        context = {
          enabled = false;
          limit = 0;
        };
      };
      system_prompt = import ./prompts/addressing_detector.nix { };
    };
    chatter_director = lib.recursiveUpdate addressing_detector {
      agent_name = "Chatter Director";
      workflow_name = "Chatter Director";
      settings.max_tokens = 96;
      system_prompt = import ./prompts/chatter_director.nix { };
    };
    memory_consolidator = lib.recursiveUpdate integrations.models.gemini-3-flash {
      agent_name = "Memory Consolidator";
      workflow_name = "MemoryConsolidation";
      settings = {
        max_tokens = 2000;
        temperature = 0.1;
        reasoning = {
          effort = "low";
        };
      };
      features = {
        context = {
          enabled = false;
          limit = 0;
        };
        session = {
          enabled = false;
        };
      };
      system_prompt = import ./prompts/memory_consolidator.nix { };
    };
  };

  extractor = {
    impl = "app.feature.extract.data.streamlink_stream_extractor.StreamlinkStreamExtractor";
  };

  session_storage = {
    impl = "app.feature.ai_bot.data.SessionStorageImpl";
  };

  compacter = {
    max_turns = 200;
    turns_offset = 5;
  };

  transcriptor = {
    impl = "app.feature.transcribe.data.transcriptor.GeminiLiveTranscriptor";
    sample_rate = 16000;
    assemblyai = {
      base_url = "streaming.assemblyai.com";
      api_key = secrets.modules.transcriptor.assemblyai.api_key;
    };
    openai = {
      api_key = secrets.modules.transcriptor.openai.api_key;
      base_url = integrations.hosts.main.openai_transcriptor;
      model = "Systran/faster-whisper-medium";
    };
    vosk = {
      base_url = integrations.hosts.main.vosk;
    };
    wlk = {
      base_url = integrations.hosts.main.wlk;
      model = "large-v3-turbo";
    };
    yandex = {
      api_key = secrets.modules.transcriptor.yandex.api_key;
    };
    elevenlabs = {
      api_key = secrets.modules.transcriptor.elevenlabs.api_key;
    };
    speechmatics = {
      api_key = secrets.modules.transcriptor.speechmatics.api_key;
    };
    gemini_live = {
      api_key = secrets.modules.transcriptor.gemini_live.api_key;
      model = "gemini-2.5-flash-native-audio-preview-12-2025";
      system_instructions = import ./prompts/transcription.nix { };
    };
    timeout = {
      seconds = 600;
      restart_delay = 60;
    };
  };

  memory = {
    impl = "app.feature.memory.data.SqliteMemoryStore";
    sqlite = {
      db_path = "storage/memory.sqlite";
      recent_episodes_limit = 2;
      max_facts_in_profile = 5;
      dedup_cosine_threshold = 0.90;
      rrf_k = 60;
    };
    embedding = {
      base_url = integrations.ai_providers.aistudio.base_url;
      api_key = integrations.ai_providers.aistudio.api_key;
      provider = "gemini";
      model = "gemini-embedding-001";
      dims = 768;
    };
  };

  context_encoder = {
    impl = "app.feature.encode.data.events_encoder_impl.EventsEncoderImpl";
  };

  sandbox = {
    impl = "app.feature.sandbox.data.SandboxManager";
    enabled = true;
    runner = "vibe"; # "vibe" | "opencode"
    image = "isskkra-sandbox:latest";
    memory_limit = "4g";
    cpu_limit = 2.0;
    pids_limit = 256;
    shm_size = "2g";
    novnc_port = 0; # 0 = auto-allocate loopback port per subscription (null disables)
    upstream_proxy = secrets.modules.sandbox.upstream_proxy or null;
    exa_mcp_url = secrets.tools.exa.url or null;
    task_timeout_seconds = 600;
    max_turns = 100;
    cooldown_seconds = 5;
    disk_quota_mb = 2048;
    stop_container_on_shutdown = false;
    llm = lib.recursiveUpdate {
      base_url = integrations.models.gemini-3-flash.base_url;
      api_key = integrations.models.gemini-3-flash.api_key;
      model = integrations.models.gemini-3-flash.model;
    } (secrets.modules.sandbox.llm or { });
  };
}
