from app.feature.extract.data.audio_segments_provider import sanitize_transcript


def test_sanitize_drops_pure_repetition_loop():
  raw = "Speaker 1: Hmm, no, " + ", ".join(["ano"] * 50)
  assert sanitize_transcript(raw) is None


def test_sanitize_collapses_tail_repetition_keeps_real_speech():
  raw = (
    "Speaker 1: Здравствуйте, добрый вечер. Как у вас дела? "
    + ", ".join(["привет"] * 30)
  )
  cleaned = sanitize_transcript(raw)
  assert cleaned is not None
  assert "Здравствуйте, добрый вечер" in cleaned
  assert cleaned.lower().count("привет") == 1


def test_sanitize_drops_hallucinated_timestamps_and_inaudible():
  raw = (
    "00:00:02:002 - 00:00:04:004\n"
    "00:00:02:002 - 00:00:04:004\n"
    "Speaker 1: [inaudible]\n"
  )
  assert sanitize_transcript(raw) is None


def test_sanitize_keeps_normal_russian_speech():
  raw = "Speaker 1: Блин, ну всё, короче, хочу искру в кохост."
  assert sanitize_transcript(raw) == raw


def test_sanitize_drops_inline_timestamps_with_inaudible_and_silence():
  raw = (
    "Speaker 1: [inaudible] [unintelligible] [inaudible] "
    "00:01 [unintelligible] 00:02 [unintelligible] 00:03 [unintelligible] 00:04"
  )
  assert sanitize_transcript(raw) is None
  assert sanitize_transcript("[silence]") is None
  assert sanitize_transcript("Speaker 1: [background noise]\n[music]") is None


def test_sanitize_drops_impossible_long_hallucinated_dialogue():
  raw = "\n".join(
    f"Speaker {(i % 2) + 1}: Ну поехали, я говорил что мы перерисуем это вдвоём."
    for i in range(12)
  )
  assert sanitize_transcript(raw, segment_seconds=5.0) is None
