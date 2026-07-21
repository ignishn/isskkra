import asyncio
from collections import defaultdict
from traceback import print_exc

from agents import SessionABC
from loguru import logger

from app.core.model import EventBus
from app.feature.ai_bot.data import CompactionSession, InMemorySession
from app.feature.ai_bot.domain import SessionStorage


class SessionStorageImpl(SessionStorage):
  def __init__(self) -> None:
    logger.info("Initializing session storage")
    self._sessions: dict[str, SessionABC] = {}
    self._lock = asyncio.Lock()

  async def get(self, bus: EventBus, session_id: str) -> SessionABC:
    async with self._lock:
      if session_id not in self._sessions.keys():
        logger.info(f"Creating session: {session_id} because not found in sessions: {self._sessions.keys()}")
        self._sessions[session_id] = self._create_session(bus, session_id)
        logger.info(f"Current sessions: {self._sessions}")
      return self._sessions[session_id]

  def _create_session(self, bus: EventBus, session_id: str) -> SessionABC:
    in_memory_session = InMemorySession()
    compaction_session = CompactionSession(in_memory_session, bus)
    return compaction_session
