import asyncio
import json
import re
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, override

import numpy as np
from loguru import logger
from sqlalchemy import (
  DateTime,
  Float,
  ForeignKey,
  Index,
  Integer,
  LargeBinary,
  String,
  Text,
  UniqueConstraint,
  event,
  func,
  select,
  text,
  update,
)
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import (
  AsyncEngine,
  AsyncSession,
  async_sessionmaker,
  create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.core.model import StreamContext, StreamEvent, TwitchEvent
from app.feature.memory.data.embedder import (
  MemoryEmbedder,
  cosine_similarity_normalized,
  pack_embedding,
  unpack_embedding,
)
from app.feature.memory.domain.memory_store import MemoryStore
from app.feature.memory.model import (
  ConsolidationPatch,
  EntityType,
  FactCandidate,
  FactInvalidation,
  FactKind,
  Memory,
  MemoryContextPacket,
  ProfileUpdate,
  ReflectionPatch,
)
from app.feature.transcribe.model import TranscriptionEvents

_HALF_LIFE_DAYS = {
  "channel_lore": 180.0,
  "meme": 180.0,
  "bot_opinion": 120.0,
  "relationship": 90.0,
  "user_fact": 60.0,
  "preference": 60.0,
  "event": 14.0,
  "episode": 14.0,
}


def _sql_fold(expr: str) -> str:
  return f"replace(replace({expr}, 'ё', 'е'), 'Ё', 'е')"


_FTS_DDL: tuple[str, ...] = (
  """
  CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(
    item_id UNINDEXED, item_type UNINDEXED, scope UNINDEXED,
    entity_name, content, tokenize='unicode61 remove_diacritics 2'
  )
  """,
  f"""
  CREATE TRIGGER IF NOT EXISTS facts_fts_ai AFTER INSERT ON facts
  WHEN NEW.invalidated_at IS NULL BEGIN
    INSERT INTO memory_fts(item_id, item_type, scope, entity_name, content)
    VALUES (NEW.id, 'fact', NEW.scope,
      {_sql_fold("COALESCE(NEW.entity_name, '')")},
      {_sql_fold("trim(NEW.content || COALESCE(' ' || NEW.quote, ''))")});
  END
  """,
  f"""
  CREATE TRIGGER IF NOT EXISTS facts_fts_au
  AFTER UPDATE OF scope, entity_id, entity_name, content, quote, invalidated_at ON facts BEGIN
    DELETE FROM memory_fts WHERE item_id = OLD.id AND item_type = 'fact';
    INSERT INTO memory_fts(item_id, item_type, scope, entity_name, content)
    SELECT NEW.id, 'fact', NEW.scope,
      {_sql_fold("COALESCE(NEW.entity_name, '')")},
      {_sql_fold("trim(NEW.content || COALESCE(' ' || NEW.quote, ''))")}
    WHERE NEW.invalidated_at IS NULL;
  END
  """,
  "CREATE TRIGGER IF NOT EXISTS facts_fts_ad AFTER DELETE ON facts BEGIN DELETE FROM memory_fts WHERE item_id = OLD.id AND item_type = 'fact'; END",
  f"""
  CREATE TRIGGER IF NOT EXISTS episodes_fts_ai AFTER INSERT ON episodes BEGIN
    INSERT INTO memory_fts(item_id, item_type, scope, entity_name, content)
    VALUES (NEW.id, 'episode', NEW.scope,
      {_sql_fold("NEW.participants_json")},
      {_sql_fold("trim(NEW.summary || ' ' || NEW.topics_json || ' ' || NEW.participants_json)")});
  END
  """,
  f"""
  CREATE TRIGGER IF NOT EXISTS episodes_fts_au
  AFTER UPDATE OF scope, summary, topics_json, participants_json ON episodes BEGIN
    DELETE FROM memory_fts WHERE item_id = OLD.id AND item_type = 'episode';
    INSERT INTO memory_fts(item_id, item_type, scope, entity_name, content)
    VALUES (NEW.id, 'episode', NEW.scope,
      {_sql_fold("NEW.participants_json")},
      {_sql_fold("trim(NEW.summary || ' ' || NEW.topics_json || ' ' || NEW.participants_json)")});
  END
  """,
  "CREATE TRIGGER IF NOT EXISTS episodes_fts_ad AFTER DELETE ON episodes BEGIN DELETE FROM memory_fts WHERE item_id = OLD.id AND item_type = 'episode'; END",
)


class MemoryBase(DeclarativeBase):
  pass


class EntityRow(MemoryBase):
  __tablename__ = "entities"
  __table_args__ = (UniqueConstraint("scope", "canonical_key"),)
  id: Mapped[str] = mapped_column(String, primary_key=True)
  scope: Mapped[str] = mapped_column(String, nullable=False)
  entity_type: Mapped[str] = mapped_column(String, nullable=False)
  canonical_key: Mapped[str] = mapped_column(String, nullable=False)
  display_name: Mapped[str] = mapped_column(String, nullable=False)
  summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
  interaction_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
  first_seen_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
  last_seen_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
  updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)


class EntityAliasRow(MemoryBase):
  __tablename__ = "entity_aliases"
  scope: Mapped[str] = mapped_column(String, primary_key=True)
  alias_lower: Mapped[str] = mapped_column(String, primary_key=True)
  entity_id: Mapped[str] = mapped_column(
    String, ForeignKey("entities.id", ondelete="CASCADE"), nullable=False
  )


class FactRow(MemoryBase):
  __tablename__ = "facts"
  __table_args__ = (
    Index("idx_facts_scope_active", "scope", "invalidated_at", "entity_id"),
    Index("idx_facts_scope_norm", "scope", "entity_id", "content_norm"),
  )
  id: Mapped[str] = mapped_column(String, primary_key=True)
  scope: Mapped[str] = mapped_column(String, nullable=False)
  entity_id: Mapped[str | None] = mapped_column(
    String, ForeignKey("entities.id", ondelete="SET NULL"), nullable=True
  )
  entity_name: Mapped[str | None] = mapped_column(String, nullable=True)
  kind: Mapped[str] = mapped_column(String, nullable=False)
  content: Mapped[str] = mapped_column(Text, nullable=False)
  content_norm: Mapped[str] = mapped_column(Text, nullable=False)
  quote: Mapped[str | None] = mapped_column(Text, nullable=True)
  importance: Mapped[int] = mapped_column(Integer, nullable=False, default=3)
  confidence: Mapped[float] = mapped_column(Float, nullable=False, default=0.8)
  valid_from: Mapped[datetime] = mapped_column(DateTime, nullable=False)
  invalidated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
  invalidation_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
  source_episode_id: Mapped[str | None] = mapped_column(String, nullable=True)
  created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
  embedding: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)


class EpisodeRow(MemoryBase):
  __tablename__ = "episodes"
  __table_args__ = (Index("idx_episodes_scope_time", "scope", "ended_at"),)
  id: Mapped[str] = mapped_column(String, primary_key=True)
  scope: Mapped[str] = mapped_column(String, nullable=False)
  summary: Mapped[str] = mapped_column(Text, nullable=False)
  participants_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
  topics_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
  started_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
  ended_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
  created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
  embedding: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)


class RawMessageRow(MemoryBase):
  __tablename__ = "raw_messages"
  __table_args__ = (
    Index("idx_raw_messages_scope_ts", "scope", "timestamp"),
    Index("idx_raw_messages_scope_author", "scope", "author", "timestamp"),
  )
  id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
  scope: Mapped[str] = mapped_column(String, nullable=False)
  platform: Mapped[str] = mapped_column(String, nullable=False, default="twitch")
  channel_id: Mapped[str | None] = mapped_column(String, nullable=True)
  event_type: Mapped[str] = mapped_column(String, nullable=False)
  message_id: Mapped[str | None] = mapped_column(String, nullable=True)
  author: Mapped[str | None] = mapped_column(String, nullable=True)
  content: Mapped[str] = mapped_column(Text, nullable=False)
  replies_to_id: Mapped[str | None] = mapped_column(String, nullable=True)
  replies_to_author: Mapped[str | None] = mapped_column(String, nullable=True)
  is_bot: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
  is_tts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
  timestamp: Mapped[datetime] = mapped_column(DateTime, nullable=False)


def _fold_ru(val: str) -> str:
  return val.lower().replace("ё", "е")


def normalize_text(val: str) -> str:
  return re.sub(r"\s+", " ", _fold_ru(val.strip())).strip(".,;:!?\"'«»()[]").strip()


def normalize_alias(name: str) -> str:
  return _fold_ru(name.strip().lstrip("@"))


def build_fts_query(query: str) -> str | None:
  terms = list(
    dict.fromkeys(
      tok.strip("_")
      for tok in re.findall(r"\w+", _fold_ru(query))
      if len(tok.strip("_")) >= 2
    )
  )[:24]
  return " OR ".join(f'"{t}"' for t in terms) if terms else None


def _time_decay(kind: str, ts: datetime, now: datetime) -> float:
  age_days = max(0.0, (now - ts).total_seconds()) / 86400.0
  return max(0.25, 0.5 ** (age_days / _HALF_LIFE_DAYS.get(kind, 60.0)))


def _importance_boost(importance: int) -> float:
  return 0.7 + 0.15 * max(1, min(5, importance))


class SqliteMemoryStore(MemoryStore):
  """4-layer memory store via SQLAlchemy 2.0 Async ORM + SQLite WAL + FTS5 triggers."""

  def __init__(
    self,
    db_path: str | Path | None = None,
    embedder: MemoryEmbedder | None = None,
  ) -> None:
    self._override_db_path = Path(db_path) if db_path is not None else None
    self._embedder = embedder or MemoryEmbedder()
    self._engines: dict[str, tuple[AsyncEngine, async_sessionmaker[AsyncSession]]] = {}
    self._locks: dict[str, asyncio.Lock] = {}

  def _resolve_db_path(self, context: StreamContext) -> Path:
    if self._override_db_path is not None:
      return self._override_db_path
    cfg = self._get_sqlite_cfg(context)
    configured = getattr(cfg, "db_path", None)
    return Path(configured.strip()) if isinstance(configured, str) and configured.strip() else Path("storage/memory.sqlite")

  def _resolve_scope(self, context: StreamContext) -> str:
    twitch_sub = getattr(getattr(getattr(context.config, "providers", None), "twitch", None), "sub", None)
    raw = twitch_sub if isinstance(twitch_sub, str) and twitch_sub.strip() else getattr(context.config, "channel", None)
    return normalize_alias(raw) if isinstance(raw, str) and raw.strip() else "default"

  def _get_sqlite_cfg(self, context: StreamContext) -> Any:
    return getattr(getattr(getattr(context.config, "modules", None), "memory", None), "sqlite", None)

  def _get_lock(self, db_path: Path) -> asyncio.Lock:
    return self._locks.setdefault(str(db_path.resolve()), asyncio.Lock())

  async def _get_sessionmaker(self, db_path: Path) -> async_sessionmaker[AsyncSession]:
    resolved = str(db_path.resolve())
    if resolved in self._engines:
      return self._engines[resolved][1]
    async with self._get_lock(db_path):
      if resolved in self._engines:
        return self._engines[resolved][1]
      db_path.parent.mkdir(parents=True, exist_ok=True)
      engine = create_async_engine(f"sqlite+aiosqlite:///{resolved}")

      @event.listens_for(engine.sync_engine, "connect")
      def _on_connect(dbapi_conn, _rec):
        dbapi_conn.isolation_level = None
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA foreign_keys=ON")
        cur.execute("PRAGMA busy_timeout=5000")
        cur.close()

      @event.listens_for(engine.sync_engine, "begin")
      def _on_begin(conn):
        conn.exec_driver_sql("BEGIN")

      try:
        async with engine.begin() as conn:
          await conn.run_sync(MemoryBase.metadata.create_all)
          for ddl in _FTS_DDL:
            await conn.execute(text(ddl))
      except BaseException:
        await engine.dispose()
        raise

      maker = async_sessionmaker(engine, expire_on_commit=False)
      self._engines[resolved] = (engine, maker)
      return maker

  async def close(self) -> None:
    for engine, _ in list(self._engines.values()):
      await engine.dispose()
    self._engines.clear()
    self._locks.clear()
    await self._embedder.close()

  @asynccontextmanager
  async def _session(
    self, context: StreamContext, *, write: bool = False
  ) -> AsyncIterator[tuple[AsyncSession, str]]:
    db_path = self._resolve_db_path(context)
    scope = self._resolve_scope(context)
    maker = await self._get_sessionmaker(db_path)
    if write:
      async with self._get_lock(db_path):
        async with maker.begin() as session:
          yield session, scope
    else:
      async with maker.begin() as session:
        yield session, scope

  async def _get_or_create_entity(
    self,
    session: AsyncSession,
    scope: str,
    name: str,
    entity_type: EntityType = "user",
    now: datetime | None = None,
    increment_interaction: bool = False,
  ) -> EntityRow:
    ts = now or datetime.now()
    alias = normalize_alias(name)
    display_name = name.strip().lstrip("@") or alias
    resolved_type: EntityType = (
      "channel" if alias == "channel"
      else "streamer" if alias == scope and entity_type == "user"
      else entity_type
    )

    row = await session.scalar(
      select(EntityRow)
      .join(EntityAliasRow, EntityAliasRow.entity_id == EntityRow.id)
      .where(EntityAliasRow.scope == scope, EntityAliasRow.alias_lower == alias)
    )
    if row is not None:
      if alias == scope and row.entity_type == "user" and resolved_type in ("streamer", "channel"):
        row.entity_type = resolved_type
        row.canonical_key = f"{resolved_type}:{alias}"
        row.updated_at = ts
      if increment_interaction:
        row.interaction_count += 1
        row.last_seen_at = ts
      await session.flush()
      return row

    canonical_key = f"{resolved_type}:{alias}"
    row = await session.scalar(
      select(EntityRow).where(EntityRow.scope == scope, EntityRow.canonical_key == canonical_key)
    )
    if row is None:
      row = EntityRow(
        id=uuid.uuid4().hex[:12],
        scope=scope,
        entity_type=resolved_type,
        canonical_key=canonical_key,
        display_name=display_name,
        summary="",
        interaction_count=1 if increment_interaction else 0,
        first_seen_at=ts,
        last_seen_at=ts,
        updated_at=ts,
      )
      session.add(row)
      await session.flush()

    await session.execute(
      sqlite_insert(EntityAliasRow)
      .values(scope=scope, alias_lower=alias, entity_id=row.id)
      .on_conflict_do_nothing(index_elements=["scope", "alias_lower"])
    )
    return row

  async def _precompute_fact_embeddings(
    self, context: StreamContext, candidates: list[FactCandidate]
  ) -> list[np.ndarray | None]:
    vecs: list[np.ndarray | None] = []
    for c in candidates:
      content = re.sub(r"\s+", " ", c.content).strip()
      if len(content) < 4:
        vecs.append(None)
        continue
      ent = c.entity_name.strip().lstrip("@")
      vecs.append(await self._embedder.embed(context, f"{ent}: {content}" if ent else content, purpose="document"))
    return vecs

  async def _insert_fact(
    self,
    session: AsyncSession,
    context: StreamContext,
    scope: str,
    candidate: FactCandidate,
    observed_at: datetime,
    ingested_at: datetime,
    vec: np.ndarray | None,
    source_episode_id: str | None = None,
  ) -> tuple[FactRow | None, bool]:
    content = re.sub(r"\s+", " ", candidate.content).strip()
    content_norm = normalize_text(content)
    if len(content) < 4 or not content_norm:
      return None, False

    quote = candidate.quote.strip()[:140] if candidate.quote and len(candidate.quote.strip()) >= 4 else None
    ent_clean = candidate.entity_name.strip().lstrip("@")
    entity = (
      await self._get_or_create_entity(session, scope, ent_clean, candidate.entity_type, now=observed_at)
      if normalize_alias(ent_clean)
      else None
    )
    entity_id = entity.id if entity else None
    emb_blob = pack_embedding(vec) if vec is not None else None

    # 1. Exact dedup (scope + entity + kind + punctuation-preserving norm; never overwrites valid_from or quote)
    ent_cond = FactRow.entity_id == entity_id if entity_id is not None else FactRow.entity_id.is_(None)
    existing = await session.scalar(
      select(FactRow).where(
        FactRow.scope == scope,
        ent_cond,
        FactRow.kind == candidate.kind,
        FactRow.content_norm == content_norm,
        FactRow.invalidated_at.is_(None),
      )
    )
    if existing is not None:
      existing.importance = max(existing.importance, candidate.importance)
      existing.confidence = max(existing.confidence, candidate.confidence)
      if existing.quote is None and quote is not None:
        existing.quote = quote
      if emb_blob is not None and existing.embedding is None:
        existing.embedding = emb_blob
      await session.flush()
      return existing, False

    # 2. Semantic dedup (preserves existing content, quote, valid_from, and provenance)
    dedup_threshold = getattr(self._get_sqlite_cfg(context), "dedup_cosine_threshold", 0.90)
    if vec is not None and entity_id is not None:
      peers = await session.scalars(
        select(FactRow).where(
          FactRow.scope == scope,
          FactRow.entity_id == entity_id,
          FactRow.kind == candidate.kind,
          FactRow.invalidated_at.is_(None),
          FactRow.embedding.is_not(None),
        )
      )
      for peer in peers:
        other = unpack_embedding(peer.embedding)
        if other is not None and cosine_similarity_normalized(vec, other) >= dedup_threshold:
          peer.importance = max(peer.importance, candidate.importance)
          peer.confidence = max(peer.confidence, candidate.confidence)
          await session.flush()
          return peer, False

    row = FactRow(
      id=uuid.uuid4().hex[:10],
      scope=scope,
      entity_id=entity_id,
      entity_name=entity.display_name if entity else (ent_clean or None),
      kind=candidate.kind,
      content=content,
      content_norm=content_norm,
      quote=quote,
      importance=candidate.importance,
      confidence=candidate.confidence,
      valid_from=observed_at,
      source_episode_id=source_episode_id,
      created_at=ingested_at,
      embedding=emb_blob,
    )
    session.add(row)
    await session.flush()
    return row, True

  async def _apply_patch(
    self,
    session: AsyncSession,
    context: StreamContext,
    scope: str,
    invalidations: list[FactInvalidation],
    candidates: list[FactCandidate],
    candidate_vecs: list[np.ndarray | None],
    profile_updates: list[ProfileUpdate],
    observed_at: datetime,
    ingested_at: datetime,
    source_episode_id: str | None = None,
  ) -> dict[str, int]:
    stats = {"facts_added": 0, "facts_invalidated": 0, "profiles_updated": 0}
    inv_ent_ids: set[str] = set()
    upd_ent_ids: set[str] = set()

    for inv in invalidations:
      row = await session.scalar(
        select(FactRow).where(
          FactRow.id == inv.fact_id.strip(),
          FactRow.scope == scope,
          FactRow.invalidated_at.is_(None),
        )
      )
      if row is not None:
        row.invalidated_at = observed_at
        row.invalidation_reason = inv.reason.strip()[:200]
        await session.flush()
        stats["facts_invalidated"] += 1
        if row.entity_id is not None:
          inv_ent_ids.add(row.entity_id)

    for candidate, vec in zip(candidates, candidate_vecs):
      _, created = await self._insert_fact(
        session, context, scope, candidate, observed_at, ingested_at, vec, source_episode_id
      )
      if created:
        stats["facts_added"] += 1

    for upd in profile_updates:
      summary = re.sub(r"\s+", " ", upd.summary).strip()[:600]
      if not normalize_alias(upd.entity_name) or len(summary) < 4:
        continue
      ent = await self._get_or_create_entity(
        session, scope, upd.entity_name, upd.entity_type, now=observed_at
      )
      ent.summary = summary
      ent.updated_at = observed_at
      await session.flush()
      stats["profiles_updated"] += 1
      upd_ent_ids.add(ent.id)

    stale_ids = inv_ent_ids - upd_ent_ids
    if stale_ids:
      await session.execute(
        update(EntityRow).where(EntityRow.id.in_(stale_ids)).values(summary="", updated_at=observed_at)
      )
    return stats

  @override
  async def add_from_messages(self, context: StreamContext, data: list[dict[str, str]] | str):
    summary = data.strip() if isinstance(data, str) else "\n".join(str(x) for x in data if x).strip()
    if len(summary) >= 4:
      await self.apply_consolidation_patch(context, ConsolidationPatch(episode_summary=summary[:600]))

  @override
  async def add_direct(
    self,
    context: StreamContext,
    data: str,
    entity_name: str | None = None,
    entity_type: EntityType = "user",
    kind: FactKind = "user_fact",
    quote: str | None = None,
    importance: int = 3,
  ) -> FactRow | None:
    scope = self._resolve_scope(context)
    clean_name = entity_name.strip().lstrip("@") if entity_name else ""
    has_ent = bool(normalize_alias(clean_name))
    candidate = FactCandidate(
      entity_name=clean_name if has_ent else scope,
      entity_type=entity_type if has_ent else "channel",
      kind=kind if (has_ent or kind != "user_fact") else "channel_lore",
      content=data,
      quote=quote,
      importance=importance,
      confidence=0.9,
    )
    vecs = await self._precompute_fact_embeddings(context, [candidate])
    now = datetime.now()
    async with self._session(context, write=True) as (session, scope):
      fact, _ = await self._insert_fact(session, context, scope, candidate, now, now, vecs[0])
      return fact

  async def apply_consolidation_patch(
    self,
    context: StreamContext,
    patch: ConsolidationPatch,
    participants: list[str] | None = None,
    started_at: datetime | None = None,
    ended_at: datetime | None = None,
  ) -> dict[str, int]:
    now = datetime.now()
    start_ts, end_ts = started_at or now, ended_at or now

    clean_summary = re.sub(r"\s+", " ", patch.episode_summary or "").strip()
    clean_parts = list(dict.fromkeys(p.strip().lstrip("@") for p in (participants or []) if p and normalize_alias(p)))
    clean_topics = list(dict.fromkeys(t.strip() for t in patch.topics if t and t.strip()))[:8]
    ep_blob: bytes | None = None
    if len(clean_summary) >= 4:
      ep_embed_in = f"{clean_summary} | {', '.join(clean_topics)}" if clean_topics else clean_summary
      ep_vec = await self._embedder.embed(context, ep_embed_in, purpose="document")
      ep_blob = pack_embedding(ep_vec) if ep_vec is not None else None
    candidate_vecs = await self._precompute_fact_embeddings(context, patch.facts_to_add)

    async with self._session(context, write=True) as (session, scope):
      episode_id: str | None = None
      if len(clean_summary) >= 4:
        for p in clean_parts:
          p_type: EntityType = "streamer" if normalize_alias(p) == scope else "user"
          await self._get_or_create_entity(session, scope, p, p_type, now=end_ts, increment_interaction=True)
        ep_row = EpisodeRow(
          id=uuid.uuid4().hex[:10],
          scope=scope,
          summary=clean_summary,
          participants_json=json.dumps(clean_parts, ensure_ascii=False),
          topics_json=json.dumps(clean_topics, ensure_ascii=False),
          started_at=start_ts,
          ended_at=end_ts,
          created_at=now,
          embedding=ep_blob,
        )
        session.add(ep_row)
        await session.flush()
        episode_id = ep_row.id

      patch_stats = await self._apply_patch(
        session, context, scope,
        patch.facts_to_invalidate, patch.facts_to_add, candidate_vecs,
        patch.profile_updates, observed_at=end_ts, ingested_at=now, source_episode_id=episode_id,
      )

    stats = {"episode_recorded": 1 if episode_id else 0, **patch_stats}
    logger.info(f"Applied memory consolidation patch for scope={scope}: {stats}")
    return stats

  async def apply_reflection_patch(
    self, context: StreamContext, patch: ReflectionPatch
  ) -> dict[str, int]:
    now = datetime.now()
    candidate_vecs = await self._precompute_fact_embeddings(context, patch.facts_to_add)
    async with self._session(context, write=True) as (session, scope):
      stats = await self._apply_patch(
        session, context, scope,
        patch.facts_to_invalidate, patch.facts_to_add, candidate_vecs,
        patch.profile_updates, observed_at=now, ingested_at=now,
      )
    logger.info(f"Applied memory reflection patch for scope={scope}: {stats}")
    return stats

  async def _load_entity_with_facts(
    self, session: AsyncSession, entity_id: str, max_facts: int = 10
  ) -> tuple[EntityRow, list[FactRow]] | None:
    ent = await session.get(EntityRow, entity_id)
    if ent is None:
      return None
    facts = list(
      await session.scalars(
        select(FactRow)
        .where(FactRow.entity_id == entity_id, FactRow.invalidated_at.is_(None))
        .order_by(FactRow.importance.desc(), FactRow.valid_from.desc())
        .limit(max_facts)
      )
    )
    return ent, facts

  async def get_entities_with_facts(
    self, context: StreamContext, names: list[str], include_channel: bool = True
  ) -> list[tuple[EntityRow, list[FactRow]]]:
    aliases = list(dict.fromkeys(normalize_alias(n) for n in names if n and normalize_alias(n)))
    async with self._session(context) as (session, scope):
      ids: list[str] = []
      if include_channel:
        ids.extend(
          await session.scalars(
            select(EntityRow.id)
            .where(EntityRow.scope == scope, EntityRow.entity_type.in_(["channel", "streamer"]))
            .order_by(EntityRow.entity_type)
          )
        )
      if aliases:
        for eid in await session.scalars(
          select(EntityAliasRow.entity_id)
          .where(EntityAliasRow.scope == scope, EntityAliasRow.alias_lower.in_(aliases))
          .distinct()
        ):
          if eid not in ids:
            ids.append(eid)
      loaded = [await self._load_entity_with_facts(session, eid, max_facts=25) for eid in ids]
      return [item for item in loaded if item is not None]

  async def get_entities_for_reflection(
    self, context: StreamContext, max_facts: int = 12, limit: int = 5
  ) -> list[tuple[EntityRow, list[FactRow]]]:
    async with self._session(context) as (session, scope):
      eids = await session.scalars(
        select(FactRow.entity_id)
        .where(FactRow.scope == scope, FactRow.invalidated_at.is_(None), FactRow.entity_id.is_not(None))
        .group_by(FactRow.entity_id)
        .having(func.count(FactRow.id) > max_facts)
        .order_by(func.count(FactRow.id).desc())
        .limit(limit)
      )
      loaded = [await self._load_entity_with_facts(session, eid, max_facts=40) for eid in eids if eid]
      return [item for item in loaded if item is not None]

  async def _search_on_session(
    self,
    session: AsyncSession,
    context: StreamContext,
    scope: str,
    query_vec: np.ndarray | None,
    fts_query: str | None,
    limit: int,
    now: datetime,
    entity_name: str | None = None,
  ) -> list[Memory]:
    rrf_k = getattr(self._get_sqlite_cfg(context), "rrf_k", 60)

    target_id: str | None = None
    if entity_name and entity_name.strip():
      target_id = await session.scalar(
        select(EntityAliasRow.entity_id).where(
          EntityAliasRow.scope == scope, EntityAliasRow.alias_lower == normalize_alias(entity_name)
        )
      )
      if target_id is None:
        return []

    bm25_ranks: dict[tuple[str, str], int] = {}
    if fts_query:
      try:
        res = await session.execute(
          text(
            "SELECT item_type, item_id FROM memory_fts "
            "WHERE memory_fts MATCH :q AND scope = :scope ORDER BY bm25(memory_fts) LIMIT 40"
          ),
          {"q": fts_query, "scope": scope},
        )
        bm25_ranks = {(r[0], r[1]): i for i, r in enumerate(res.fetchall(), start=1)}
      except Exception as exc:
        logger.warning(f"FTS5 query failed ({fts_query!r}): {exc}")

    bm25_fact_ids = [iid for typ, iid in bm25_ranks if typ == "fact"]
    bm25_ep_ids = [iid for typ, iid in bm25_ranks if typ == "episode"]

    fact_stmt = select(FactRow).where(FactRow.scope == scope, FactRow.invalidated_at.is_(None))
    if target_id is not None:
      fact_rows = list(await session.scalars(fact_stmt.where(FactRow.entity_id == target_id)))
    elif query_vec is not None:
      fact_rows = list(await session.scalars(fact_stmt))
    elif bm25_fact_ids:
      fact_rows = list(await session.scalars(fact_stmt.where(FactRow.id.in_(bm25_fact_ids))))
    else:
      fact_rows = []

    ep_by_id: dict[str, EpisodeRow] = {}
    if target_id is None:
      if bm25_ep_ids:
        for ep in await session.scalars(
          select(EpisodeRow).where(EpisodeRow.scope == scope, EpisodeRow.id.in_(bm25_ep_ids))
        ):
          ep_by_id[ep.id] = ep
      if query_vec is not None:
        for ep in await session.scalars(
          select(EpisodeRow).where(EpisodeRow.scope == scope).order_by(EpisodeRow.ended_at.desc()).limit(200)
        ):
          ep_by_id.setdefault(ep.id, ep)
    ep_rows = list(ep_by_id.values())

    vec_ranks: dict[tuple[str, str], int] = {}
    if query_vec is not None:
      vec_scores = [
        (sim, (typ, row.id))
        for typ, rows in (("fact", fact_rows), ("episode", ep_rows))
        for row in rows
        if (v := unpack_embedding(row.embedding)) is not None
        and (sim := cosine_similarity_normalized(query_vec, v)) > 0.20
      ]
      vec_scores.sort(key=lambda x: x[0], reverse=True)
      vec_ranks = {key: i for i, (_, key) in enumerate(vec_scores[:40], start=1)}

    def _rrf(key: tuple[str, str], default: float | None = None) -> float | None:
      b, v = bm25_ranks.get(key), vec_ranks.get(key)
      if b is None and v is None:
        return default
      return (1.0 / (rrf_k + b) if b else 0.0) + (1.0 / (rrf_k + v) if v else 0.0)

    scored: list[tuple[float, Memory]] = []
    for fr in fact_rows:
      rrf = _rrf(("fact", fr.id), default=0.002 if target_id is not None else None)
      if rrf is not None:
        score = rrf * _time_decay(fr.kind, fr.valid_from, now) * _importance_boost(fr.importance)
        scored.append((score, Memory(
          id=fr.id, memory=fr.content, created_at=fr.valid_from,
          entity_name=fr.entity_name, kind=fr.kind, quote=fr.quote, score=round(score, 6),
        )))
    for ep in ep_rows:
      rrf = _rrf(("episode", ep.id))
      if rrf is not None:
        score = rrf * _time_decay("episode", ep.ended_at, now)
        scored.append((score, Memory(
          id=ep.id, memory=ep.summary, created_at=ep.ended_at,
          entity_name="episode", kind="episode", score=round(score, 6),
        )))
    scored.sort(key=lambda pair: pair[0], reverse=True)
    return [mem for _, mem in scored[:limit]]

  @override
  async def search(
    self, context: StreamContext, query: str, limit: int, entity_name: str | None = None
  ) -> list[Memory]:
    query_vec = await self._embedder.embed(context, query, purpose="query")
    async with self._session(context) as (session, scope):
      return await self._search_on_session(
        session, context, scope, query_vec, build_fts_query(query), limit, datetime.now(), entity_name
      )

  @override
  async def build_context_packet(
    self,
    context: StreamContext,
    author: str | None = None,
    mentioned_names: list[str] | None = None,
    query: str | None = None,
    recall_limit: int = 5,
  ) -> MemoryContextPacket:
    cfg = self._get_sqlite_cfg(context)
    ep_limit = getattr(cfg, "recent_episodes_limit", 2)
    max_facts = getattr(cfg, "max_facts_in_profile", 5)

    clean_query = query.strip() if query else ""
    query_vec = (
      await self._embedder.embed(context, clean_query, purpose="query")
      if clean_query and recall_limit > 0
      else None
    )
    now = datetime.now()
    included_ids: set[str] = set()

    async with self._session(context) as (session, scope):
      # 1. Stable prefix: channel/streamer lore + recent episodes
      stable: list[str] = []
      lore_ids = list(
        await session.scalars(
          select(EntityRow.id)
          .where(EntityRow.scope == scope, EntityRow.canonical_key.in_([f"channel:{scope}", f"streamer:{scope}", "channel:channel"]))
          .order_by(EntityRow.entity_type)
        )
      )
      for eid in lore_ids:
        loaded = await self._load_entity_with_facts(session, eid, max_facts=max_facts)
        if not loaded or (not loaded[0].summary and not loaded[1]):
          continue
        ent, facts = loaded
        stable.append(f"Channel/Streamer lore ({ent.display_name}):")
        if ent.summary:
          stable.append(f"  Summary: {ent.summary}")
        for f in facts:
          included_ids.add(f.id)
          q = f' (quote: "{f.quote}")' if f.quote else ""
          stable.append(f"  - [{f.kind}] {f.content}{q}")

      ep_rows = list(
        await session.scalars(
          select(EpisodeRow).where(EpisodeRow.scope == scope).order_by(EpisodeRow.ended_at.desc()).limit(ep_limit)
        )
      )
      if ep_rows:
        stable.append("Recent episodes:")
        for ep in reversed(ep_rows):
          included_ids.add(ep.id)
          stable.append(f"  - [{ep.ended_at.strftime('%Y-%m-%d %H:%M')}] {ep.summary}")

      # 2. Active profiles in strict author-first priority order
      lookup = list(
        dict.fromkeys(
          norm
          for name in [author, *(mentioned_names or [])]
          if name and (norm := normalize_alias(name)) and norm != "isskkra"
        )
      )
      profiles: list[str] = []
      if lookup:
        res = await session.execute(
          select(EntityAliasRow.alias_lower, EntityAliasRow.entity_id).where(
            EntityAliasRow.scope == scope, EntityAliasRow.alias_lower.in_(lookup)
          )
        )
        alias_map = dict(res.fetchall())
        user_ids = list(dict.fromkeys(eid for a in lookup if (eid := alias_map.get(a)) and eid not in lore_ids))
        for uid in user_ids[:4]:
          loaded = await self._load_entity_with_facts(session, uid, max_facts=max_facts)
          if not loaded or (not loaded[0].summary and not loaded[1]):
            continue
          if not profiles:
            profiles.append("Known people in current conversation:")
          ent, facts = loaded
          profiles.append(f"- {ent.display_name} (seen {ent.interaction_count}x): {ent.summary or 'no summary yet'}")
          for f in facts:
            included_ids.add(f.id)
            q = f' ("{f.quote}")' if f.quote else ""
            profiles.append(f"    * {f.content}{q}")

      # 3. Hybrid recall on the same SQLite read snapshot
      recalled: list[Memory] = []
      if clean_query and recall_limit > 0:
        candidates = await self._search_on_session(
          session, context, scope, query_vec, build_fts_query(clean_query),
          recall_limit + len(included_ids), now,
        )
        recalled = [m for m in candidates if m.id not in included_ids][:recall_limit]

    return MemoryContextPacket(
      stable_prefix="\n".join(stable),
      active_profiles="\n".join(profiles),
      recalled_items=recalled,
    )

  async def archive_event(self, context: StreamContext, event: StreamEvent) -> bool:
    msg = event.as_message()
    platform = event.__metadata__.platform or "twitch"
    channel_id: str | None = getattr(event, "channel_id", None)
    fields: dict[str, Any] | None = None

    if msg is not None and not event.options.ai_generated and (content := msg.message.strip()):
      replies_to = getattr(event, "replies_to", None)
      fields = dict(
        platform=msg.platform or platform, event_type="chat", message_id=msg.id,
        author=msg.author, content=content, replies_to_id=msg.replies_to_id,
        replies_to_author=getattr(replies_to, "author", None),
        is_bot=0, is_tts=int(content.startswith("!!!")),
      )
    elif isinstance(event, TwitchEvent.SendMessage) and (content := event.message.strip()):
      fields = dict(
        platform=platform, event_type="bot", author="isskkra", content=content,
        replies_to_id=event.replies_to_id, is_bot=1, is_tts=int(content.startswith("!!!")),
      )
    elif isinstance(event, TranscriptionEvents.Turn) and (content := event.text.strip()):
      fields = dict(platform=platform, event_type="stt", author=event.speaker, content=content)
    elif isinstance(event, TwitchEvent.StreamInfo):
      fields = dict(
        platform=platform, event_type="stream_info",
        content=f"title={event.title!r}, category={event.category!r}",
      )
    if fields is None:
      return False

    async with self._session(context, write=True) as (session, scope):
      session.add(RawMessageRow(scope=scope, channel_id=channel_id, timestamp=event.timestamp, **fields))
    return True
