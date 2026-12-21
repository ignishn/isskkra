{ secrets, ... }:
rec {
  hosts = {
    main = {
      ip = secrets.integrations.hosts.main.ip;
      ollama = secrets.integrations.hosts.main.ollama;
      qdrant = {
        host = secrets.integrations.hosts.main.qdrant.host;
        port = secrets.integrations.hosts.main.qdrant.port;
      };
      vosk = secrets.integrations.hosts.main.vosk;
      openai_transcriptor = secrets.integrations.hosts.main.openai_transcriptor;
      wlk = secrets.integrations.hosts.main.wlk;
    };
  };
  ai_providers = {
    ollama = {
      base_url = "${hosts.main.ollama}/v1";
      api_key = secrets.integrations.ai_providers.ollama.api_key;
    };
    groq = {
      base_url = "https://api.groq.com/openai/v1";
      api_key = secrets.integrations.ai_providers.groq.api_key;
    };
    fireworks = {
      base_url = "https://api.fireworks.com/inference/v1";
      api_key = secrets.integrations.ai_providers.fireworks.api_key;
    };
    openrouter = {
      base_url = "https://openrouter.ai/api/v1";
      api_key = secrets.integrations.ai_providers.openrouter.api_key;
      extra_body = {
        sort = {
          by = "price";
          partition = "none";
        };
        preferred_min_throughput = {
          p90 = 40;
        };
      };
    };
    aika = {
      base_url = "https://api.aika-ai.com/v1";
      api_key = secrets.integrations.ai_providers.aika.api_key;
    };
    aitunnel = {
      base_url = "https://api.aitunnel.ru/v1";
      api_key = secrets.integrations.ai_providers.aitunnel.api_key;
    };
    proxyapi = {
      base_url = "https://api.proxyapi.ru/openrouter/v1";
      api_key = secrets.integrations.ai_providers.proxyapi.api_key;
    };
    cloudflare = {
      base_url = secrets.integrations.ai_providers.cloudflare.base_url;
      api_key = secrets.integrations.ai_providers.cloudflare.api_key;
    };
    bothub = {
      base_url = "https://bothub.chat/api/v2/openai/v1";
      api_key = secrets.integrations.ai_providers.bothub.api_key;
    };
    requesty = {
      base_url = "https://router.requesty.ai/v1";
      api_key = secrets.integrations.ai_providers.requesty.api_key;
    };
    vercel = {
      base_url = "https://ai-gateway.vercel.sh/v1";
      api_key = secrets.integrations.ai_providers.vercel.api_key;
    };
    aistudio = {
      base_url = "https://generativelanguage.googleapis.com/v1beta/openai/";
      api_key = secrets.integrations.ai_providers.aistudio.api_key;
    };
    llama_cpp = {
      base_url = "http://127.0.0.1:8080/v1";
      api_key = "not-needed";
    };
  };
  models = {
    kimi-k2-5 = ai_providers.openrouter // {
      model = "moonshotai/kimi-k2.5";
      features = {
        modality = {
          text = true;
          image = true;
          video = true;
        };
      };
    };
    minimax-m2-5 = ai_providers.openrouter // {
      model = "minimax/minimax-m2.5";
    };
    gemini-3-flash = ai_providers.bothub // {
      model = "gemini-3-flash-preview";
      features = {
        modality = {
          text = true;
          image = true;
          audio = true;
          video = true;
        };
      };
    };
    gemini-3-1-flash-lite = ai_providers.aistudio // {
      model = "gemini-3.1-flash-lite-preview";
      features = {
        modality = {
          text = true;
          image = true;
          audio = true;
          video = true;
        };
      };
    };
    gemini-2-5-flash = ai_providers.aitunnel // {
      model = "google/gemini-2.5-flash";
      # gemini-2-5-flash = ai_providers.aika // {
      # model = "Gemini-2.5-Flash";
      features = {
        modality = {
          text = true;
          image = true;
          audio = true;
          video = true;
        };
      };
    };
    gemini-2-5-flash-lite = ai_providers.bothub // {
      model = "gemini-2.5-flash-lite";
      features = {
        modality = {
          text = true;
          image = true;
          audio = true;
          video = true;
        };
      };
    };
    glm-4-5-air = ai_providers.openrouter // {
      model = "z-ai/glm-4.5-air:free";
    };
    qwen-3-vl-235b = ai_providers.openrouter // {
      model = "qwen/qwen3-vl-235b-a22b-thinking";
    };
    gpt-5-mini = ai_providers.openrouter // {
      model = "openai/gpt-5-mini";
      features = {
        modality = {
          text = true;
          image = true;
        };
      };
    };
    gpt-5 = ai_providers.aika // {
      model = "ChatGPT-5";
      features = {
        modality = {
          text = true;
          image = true;
        };
      };
    };
    deepseek-v3-1 = ai_providers.aitunnel // {
      model = "deepseek/deepseek-chat-v3.1";
    };
    qwen-2-5 = ai_providers.ollama // {
      model = "qwen2.5:3b";
    };
    ministral-3 = ai_providers.ollama // {
      model = "ministral-3:3b";
      features = {
        modality = {
          text = true;
          image = true;
        };
      };
    };
    llama-3-3-70b = ai_providers.groq // {
      model = "llama-3.3-70b-versatile";
    };
    # gpt-oss-120b = ai_providers.fireworks // {
    #   model = "accounts/fireworks/models/gpt-oss-120b";
    # };
    gpt-oss-120b = ai_providers.openrouter // {
      model = "openai/gpt-oss-120b";
      extra_body = {
        only = [ "Deepinfra" ];
      };
    };
    qwen-3-235b = ai_providers.aika // {
      model = "Qwen-3 235b-a22b";
    };
    qwen-3-5-397b = ai_providers.openrouter // {
      model = "qwen/qwen3.5-397b-a17b";
    };
    deepseek-v3-2 = ai_providers.openrouter // {
      model = "deepseek/deepseek-v3.2";
    };
    qwen-3-5-2b = ai_providers.llama_cpp // {
      model = "qwen3.5-2b";
      features = {
        modality = {
          text = true;
          image = true;
        };
      };
    };
    qwen-3-5-4b = ai_providers.llama_cpp // {
      model = "qwen3.5-4b";
      features = {
        modality = {
          text = true;
          image = true;
        };
      };
    };
  };
}
