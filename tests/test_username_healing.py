from app.core.data.twitchapi_stream_provider import heal_reply_username


def test_strips_leading_at_mention():
  assert (
    heal_reply_username("@ignishn_ я его не трогала", "ignishn_")
    == "я его не трогала"
  )


def test_strips_case_insensitive_and_punctuation():
  assert (
    heal_reply_username("@Ignishn_, привет", "ignishn_")
    == "привет"
  )
  assert (
    heal_reply_username("ignishn_: привет", "ignishn_")
    == "привет"
  )


def test_strips_repeated_mentions_and_display_name():
  assert (
    heal_reply_username(
      "@ignishn_ @ignishn_ я его не трогала", "ignishn_"
    )
    == "я его не трогала"
  )
  assert (
    heal_reply_username("@IgnishN_ привет", "ignishn_", "IgnishN_")
    == "привет"
  )


def test_preserves_other_users_and_partial_prefix_words():
  assert (
    heal_reply_username("@otheruser привет", "ignishn_")
    == "@otheruser привет"
  )
  assert (
    heal_reply_username("@ignishn_2 привет", "ignishn_")
    == "@ignishn_2 привет"
  )
  assert (
    heal_reply_username("ananas is good", "ana")
    == "ananas is good"
  )
  assert (
    heal_reply_username("bob's house", "bob")
    == "bob's house"
  )
