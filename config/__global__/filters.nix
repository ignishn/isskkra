{ ... }:
rec {
  impl = [
    banwords.impl
    ai_safety.impl
    encoding.impl
    event_encoder.impl
  ];

  banwords = {
    impl = "app.core.data.filter.banword_filter.BanwordFilter";
    words = [
      "nigger"
      "nigga"
      "faggot"
      "пидор"
      "пидр"
      "негр"
      "ниггер"
      "даун"
      "аутис"
      "аутиз"
      "хохол"
      "кацап"
      "москаль"
      "чурк"
      "жид"
      "симп"
    ];
    words_regex = [
      "nigger"
      "nigga"
      "faggot"
      "пидор"
      "(?<!с)пидран|пидр(?!ан)"
      "негр(?!амот)"
      "ниггер"
      "(?<!кул)даун(?!лоад)"
      "аутис"
      "аутиз"
      "хохол(?!ок)"
      "кацап"
      "москаль"
      "чурк"
      "жид(?!к)"
      "симп"
    ];
    redacted_text = "[УДАЛЕНО]";
    fallback_text = "⚠️ Сообщение удалено из-за нарушения правил чата.";
  };

  ai_safety = {
    impl = "app.core.data.filter.ai_safety_filter.AiSafetyFilter";
    instruction = ''
      Message: {}.
    '';
  };

  encoding = {
    impl = "app.core.data.filter.encoding_filter.EncodingFilter";
  };

  event_encoder = {
    impl = "app.feature.ai_bot.data.EventEncoderFilter";
  };
}
