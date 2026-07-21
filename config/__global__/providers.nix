{ secrets, ... }:
rec {
  impl = [
    twitch.impl
    # transcription.impl
    "app.core.data.commands_event_provider.CommandsEventProvider"
    compacter.impl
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
    cooldown = 30;
  };

  audio_segments = {
    impl = "app.feature.extract.data.audio_segments_provider.AudioSegmentsProvider";
    url = "https://twitch.tv/fra3a";
    segment_size = 10.0;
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
}
