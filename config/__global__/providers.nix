{ secrets, ... }:
rec {
  impl = [
    twitch.impl
    # transcription.impl
    "app.core.data.commands_event_provider.CommandsEventProvider"
    compacter.impl
    memory_consolidator.impl
    ai_bot.impl
    frames.impl
    # video_segments.impl
    audio_segments.impl
  ];

  ai_bot = {
    impl = "app.feature.ai_bot.data.AiBotProvider";
    match_regex = "@isskkra.*";
    instruction = ''
      Respond to last message. You may not respond if you find it not necessary. Use tools.
      You should respond ONLY if it responds to you or asks you.
      Don't add user nickname with @ at the start.
    '';
    cooldown = 15;
    spontaneous = {
      enabled = true;
      min_interval = 60;
      max_interval = 120;
      only_when_online = true;
      min_new_events = 3;
      instruction = ''
        React ONLY to the very latest event that just arrived (within the last 5-8 seconds: the newest audio transcription or newest chat message) — never comment on older speech, frames, or chat topics from 10+ seconds ago.
        Write one short, natural Twitch chat reaction on strictly one topic as a regular viewer; do not use the '!!!' TTS prefix on spontaneous comments.
        If your comment reacts to a specific viewer's chat message, you MUST pass its exact id in replies_to_id; omit replies_to_id ONLY when reacting directly to the streamer's speech or video.
        If the latest event isn't worth reacting to, stay silent and do not call send_event.
      '';
    };
    director = {
      enabled = true;
    };
  };

  audio_segments = {
    impl = "app.feature.extract.data.audio_segments_provider.AudioSegmentsProvider";
    url = "https://twitch.tv/fra3a";
    segment_size = 5.0;
    descriptor = {
      enabled = true;
    };
    codec = "mp3";
  };

  transcription = {
    impl = "app.feature.transcribe.data.TranscriptionProvider";
    url = "https://twitch.tv/mokimioki";
  };

  frames = {
    impl = "app.feature.extract.data.frames_provider.StreamFramesProvider";
    url = "https://twitch.tv/fra3a";
    quality = "best";
    fps = 0.1;
    descriptor = {
      enabled = true;
      detail = "low";
    };
  };
  video_segments = {
    impl = "app.feature.extract.data.video_fragments_provider.VideoFragmentsProvider";
    url = "https://twitch.tv/fra3a";
    segment_size = 10.0;
    quality = "worst";
    descriptor = {
      enabled = false;
    };
  };

  twitch = {
    impl = "app.core.data.twitchapi_stream_provider.TwitchAPIStreamProvider";
    # sub = "ignishn_";
    # sub_id = "1338835465";
    sub = "fra3a";
    sub_id = "1239759441";
    auth_scope = [
      "chat:read"
      "chat:edit"
      "user:read:chat"
      "user:read:emotes"
    ];
    allowed_emotes = [
      "fra3a.*"
      "alexst39.*"
      "vedal.*"
      # "yui2d.*"
      "BloodTrail"
    ];
    client_id = secrets.providers.twitch.client_id;
    client_secret = secrets.providers.twitch.client_secret;
    bot_id = secrets.providers.twitch.bot_id;
    owner_id = secrets.providers.twitch.owner_id;
    enable_username_response_healing = true;
  };

  compacter = {
    impl = "app.feature.compact.data.CompactionProvider";
    max_events = 200;
    event_offset = 5;
  };

  memory_consolidator = {
    impl = "app.feature.memory.data.MemoryConsolidationProvider";
    enabled = true;
    batch_messages = 25;
    min_idle_messages = 6;
    idle_seconds = 180;
    cooldown_seconds = 30.0;
    reflect_every_n_episodes = 5;
    max_active_facts_per_entity = 12;
  };
}
