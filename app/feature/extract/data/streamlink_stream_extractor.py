import asyncio
import os
import shlex
import shutil
import tempfile
from typing import override

from loguru import logger
from reactivex import Subject

from app.feature.extract.domain import StreamExtractor


class StreamlinkStreamExtractor(StreamExtractor):
  @override
  async def audio_from_url(
    self,
    url: str,
    outgoing: Subject[bytes],
    chunk_size=5000,
    codec: str = "pcm_s16le",
  ):
    cmd = (
      "streamlink -O "
      f'"{url}" '
      "audio_only --twitch-low-latency --loglevel warning | "
      f"ffmpeg -i pipe:0 -vn -acodec {codec} -ar 16000 -ac 2 -f s16le pipe:1"
    )
    proc = await asyncio.create_subprocess_shell(
      cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL
    )

    try:
      while True:
        chunk = await proc.stdout.readexactly(chunk_size)
        if not chunk:
          break
        outgoing.on_next(chunk)
    except Exception:
      logger.exception("Error in StreamlinkStreamExtractor")
    finally:
      await proc.wait()

  @override
  async def audio_segments_from_url(
    self,
    url: str,
    outgoing: Subject[bytes],
    chunk_size_seconds: float = 5,
    codec: str = "ogg",
  ):
    normalized_codec = codec.strip().lower()
    if normalized_codec == "ogg":
      audio_codec = "libopus"
      bitrate = "96k"
      extension = "ogg"
    elif normalized_codec == "mp3":
      audio_codec = "libmp3lame"
      bitrate = "128k"
      extension = "mp3"
    else:
      raise ValueError(
        f"Unsupported audio segment codec '{codec}'. Supported codecs: ogg, mp3"
      )

    temp_dir = tempfile.mkdtemp(prefix="twitcher_audio_")
    proc = None

    try:
      output_pattern = os.path.join(temp_dir, f"%03d.{extension}")
      cmd = (
        f"streamlink --stdout {shlex.quote(url)} audio_only "
        "--twitch-low-latency --hls-live-edge 1 --loglevel warning | "
        "ffmpeg -fflags nobuffer -flags low_delay "
        "-analyzeduration 500000 -probesize 32768 -i pipe:0 "
        f"-vn -c:a {audio_codec} -b:a {bitrate} "
        f"-f segment -segment_time {chunk_size_seconds} -segment_format {extension} "
        f"-reset_timestamps 1 {shlex.quote(output_pattern)}"
      )

      proc = await asyncio.create_subprocess_shell(
        cmd,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
      )

      segment_index = 0

      while True:
        file_path = os.path.join(temp_dir, f"{segment_index:03d}.{extension}")
        next_file_path = os.path.join(
          temp_dir, f"{segment_index + 1:03d}.{extension}"
        )

        # Wait until ffmpeg starts the next segment (meaning current segment is closed and flushed).
        while not os.path.exists(next_file_path):
          if proc.returncode is not None:
            break
          await asyncio.sleep(0.05)

        if not os.path.exists(file_path):
          if proc.returncode is not None:
            return
          await asyncio.sleep(0.05)
          continue

        with open(file_path, "rb") as f:
          data = f.read()
          if data:
            outgoing.on_next(data)

        try:
          os.unlink(file_path)
        except OSError:
          pass

        if proc.returncode is not None and not os.path.exists(next_file_path):
          return

        segment_index += 1

    except Exception as e:
      logger.error(f"Error in audio_segments_from_url: {e}")
    finally:
      try:
        shutil.rmtree(temp_dir)
      except Exception as e:
        logger.error(f"Error cleaning up temporary directory: {e}")

      if proc and proc.returncode is None:
        proc.kill()
        await proc.wait()

  async def frames_from_url(
    self,
    url: str,
    outgoing: Subject[bytes],
    quality: str | None = None,
    fps: float = 2,
  ):
    cmd = (
      f"streamlink --stdout '{url}' {quality or 'worst'} --twitch-low-latency 2>&1 | "
      f"ffmpeg -fflags nobuffer -flags low_delay -i pipe:0 -vf fps={fps} "
      f"-f image2pipe -vcodec mjpeg -q:v 2 pipe:1 2>&1"
    )

    proc = await asyncio.create_subprocess_shell(
      cmd,
      stdout=asyncio.subprocess.PIPE,
      stderr=asyncio.subprocess.DEVNULL,
    )
    try:
      buffer = b""
      frame_count = 0
      first_data_received = False

      while True:
        try:
          chunk = await asyncio.wait_for(proc.stdout.read(8192), timeout=50.0)
        except asyncio.TimeoutError:
          if proc.returncode is not None:
            break
          if not first_data_received:
            raise Exception("Stream timeout - no data received")
          continue

        if not chunk:
          break

        if not first_data_received:
          first_data_received = True

        buffer += chunk

        while True:
          start = buffer.find(b"\xff\xd8")
          if start == -1:
            buffer = b""
            break

          if start > 0:
            buffer = buffer[start:]

          end = buffer.find(b"\xff\xd9")
          if end == -1:
            break

          frame = buffer[: end + 2]
          buffer = buffer[end + 2 :]

          frame_count += 1

          outgoing.on_next(frame)

    finally:
      try:
        proc.terminate()
        await asyncio.wait_for(proc.wait(), timeout=3.0)
      except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()

  @override
  async def video_from_url(self,
    url: str,
    outgoing: Subject[bytes],
    chunk_size_seconds: float = 10,
    quality: str = "best"
  ):
      import os
      import shutil
      import tempfile

      temp_dir = tempfile.mkdtemp(prefix="twitcher_video_")
      proc = None

      try:
          cmd = (
            f"streamlink --stdout '{url}' {quality} --twitch-low-latency --loglevel warning | "
            f"ffmpeg -fflags nobuffer -flags low_delay -i pipe:0 "
            f"-c:v libvpx-vp9 -c:a libopus "
            f"-deadline realtime -cpu-used 8 "
            f"-f segment -segment_time {chunk_size_seconds} -segment_format webm "
            f"-reset_timestamps 1 \"{temp_dir}/%03d.webm\""
          )

          proc = await asyncio.create_subprocess_shell(
            cmd,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
          )

          segment_index = 0

          while True:
              file_path = os.path.join(temp_dir, f"{segment_index:03d}.webm")

              while not os.path.exists(file_path):
                  if proc.returncode is not None:
                      return
                  await asyncio.sleep(0.1)

              # Wait until file size stabilizes to ensure a valid WebM segment.
              last_size = -1
              stable_checks = 0
              while stable_checks < 2:
                  size = os.path.getsize(file_path)
                  if size == last_size and size > 0:
                      stable_checks += 1
                  else:
                      stable_checks = 0
                      last_size = size
                  await asyncio.sleep(0.2)

              with open(file_path, "rb") as f:
                  data = f.read()
                  if data:
                      outgoing.on_next(data)

              segment_index += 1

      except Exception as e:
          logger.error(f"Error in video_from_url: {e}")
      finally:
          try:
              shutil.rmtree(temp_dir)
          except Exception as e:
              logger.error(f"Error cleaning up temporary directory: {e}")

          if proc and proc.returncode is None:
              proc.kill()
              await proc.wait()
