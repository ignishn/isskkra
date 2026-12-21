{ secrets, ... }:
rec {
  impl = [
    knowledge_add.impl
    knowledge_search.impl
    send_event.impl
  ];

  send_event = {
    impl = "app.feature.ai_bot.data.send_event_tool_server.SendEventToolServer";
    description = "Send event to the chat. Each event can be sent only once every n seconds. Allowed events: {}";
    cooldown = {
      seconds = 15;
      error_description = "Event {} is not published, it is on cooldown. Do not try to send it again.";
    };
    max_queued = 1;
    queue_delay_seconds = 5;
    allowed_events = [
      {
        name = "app.core.model.TwitchEvent.SendMessage";
        description = ''
          Sends a message to the chat. You must use this event to reply or send messages,
          user does not see your responses outside this event.
          Rules:
          - ALWAYS pass replies_to_id (exact message id) whenever you are replying or reacting to a specific viewer's chat message
          - omit replies_to_id ONLY when reacting to the streamer's speech/video or speaking to the whole chat
          - when replying to message, dont add nickname to the start of the message
          - if you want to be voiced by the TTS, start message with "!!! ". TTS only will work if you are not replying to message
          - you can reply ONLY to one message/question per tool call
        '';
      }
    ];
  };

  remote = [ ];

  knowledge_add = {
    impl = "app.feature.memory.data.mem_tool_server.MemoryAddToolServer";
    description = ''
      Save long-term knowledge about the user or world information you didn't know.
    '';
  };

  knowledge_search = {
    impl = "app.feature.memory.data.mem_tool_server.MemorySearchToolServer";
    description = "Searches knowledge about user or world by query.";
    limit = 10;
  };

  exa = {
    name = "exa_search";
    description = "Search the web for relevant information";
    tool_type = "http";
    url = secrets.tools.exa.url;
  };
}
