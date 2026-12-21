{
  lib,
  secrets,
  integrations,
  tools,
  filters,
  ...
}:
{
  ai_bot = {
    impl = "app.feature.ai_bot.data.openai_ai_bot.OpenAIBot";
    tracing = {
      api_key = secrets.modules.ai_bot.tracing.api_key;
      include_sensitive_data = true;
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
        max_tool_calls = 3;
        mcp_servers = tools.remote;
        # Not using context here because it is handled by the session
        context.enabled = false;
        memory = {
          search_limit = 3;
          prefetch = {
            enabled = false;
            context_limit = 5;
            context_offset = 0;
          };
          save = {
            enabled = true;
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
    impl = "app.feature.memory.data.Mem0MemoryStore";
    vectordb = {
      host = integrations.hosts.main.qdrant.host;
      port = integrations.hosts.main.qdrant.port;
      provider = "qdrant";
      collection_name = "stream_memories";
      embedding_dims = 768;
    };
    llm = rec {
      base_model = integrations.models.qwen-3-5-4b;
      base_url = base_model.base_url;
      api_key = base_model.api_key;
      model = base_model.model;
      provider = "openai";
      prompt = import ./prompts/memory.nix { };
      temperature = 0;
      max_tokens = 2000;
    };
    embedding = {
      base_url = integrations.hosts.main.ollama;
      api_key = integrations.ai_providers.ollama.api_key;
      provider = "ollama";
      model = "nomic-embed-text";
    };
    simple = {
      file_path = "memories.txt";
    };
  };

  context_encoder = {
    impl = "app.feature.encode.data.events_encoder_impl.EventsEncoderImpl";
  };
}
