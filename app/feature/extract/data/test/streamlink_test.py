import asyncio

from reactivex import Subject

from app.feature.extract.data import StreamlinkStreamExtractor


async def test_video_chunks_valid():
  url = "https://twitch.tv/fra3a"
  extractor = StreamlinkStreamExtractor()
  outgoing: Subject[bytes] = Subject()
  print("Starting")

  def save(bytes):
    print("got bytes")
    with open("test.webm", "wb") as f:
      f.write(bytes)

  outgoing.subscribe(save)
  async with asyncio.timeout(100):
    await extractor.video_from_url(url, outgoing, quality="worst")
