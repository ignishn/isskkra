import asyncio
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from loguru import logger
from sqlalchemy import select

from app.core.model import EventQueue, TwitchEvent
from app.feature.ai_bot.data.context_session import ContextSession
from app.feature.ai_bot.data.openai_ai_bot import OpenAIBot
from app.feature.ai_bot.model import AiBotRequest, AiBotResponse
from app.feature.encode.data.events_encoder_impl import EventsEncoderImpl
from app.feature.memory.data.embedder import MemoryEmbedder
from app.feature.memory.data.mem_tool_server import (
  MemoryAddToolServer,
  MemorySearchToolServer,
)
from app.feature.memory.data.memory_consolidation_provider import (
  MemoryConsolidationProvider,
  format_events_for_memory,
)
from app.feature.memory.data.sqlite_memory_store import (
  FactRow,
  RawMessageRow,
  SqliteMemoryStore,
  build_fts_query,
)
from app.feature.memory.model import (
  ConsolidationPatch,
  FactCandidate,
  FactInvalidation,
  MemoryContextPacket,
  ProfileUpdate,
  ReflectionPatch,
)
from app.feature.transcribe.model import TranscriptionEvents


def _ctx(
  db_path: Path,
  *,
  scope: str = "fra3a",
  store: SqliteMemoryStore | None = None,
  ai_bot=None,
  batch_messages: int = 3,
):
  return SimpleNamespace(
    channel="ignishn_",
    config=SimpleNamespace(
      channel="ignishn_",
      providers=SimpleNamespace(
        twitch=SimpleNamespace(sub=scope),
        compacter=SimpleNamespace(max_events=200),
        memory_consolidator=SimpleNamespace(
          enabled=True,
          batch_messages=batch_messages,
          min_idle_messages=2,
          idle_seconds=60,
          cooldown_seconds=0.0,
          reflect_every_n_episodes=5,
          max_active_facts_per_entity=2,
        ),
      ),
      tools=SimpleNamespace(knowledge_search=SimpleNamespace(limit=5)),
      modules=SimpleNamespace(
        ai_bot=SimpleNamespace(
          impl=ai_bot,
          tracing=SimpleNamespace(api_key=None, include_sensitive_data=False),
          memory_consolidator=SimpleNamespace(
            agent_name="Memory Consolidator",
            workflow_name="MemoryConsolidation",
            model="test-model",
          ),
        ),
        memory=SimpleNamespace(
          impl=store,
          embedding=SimpleNamespace(provider="none", model="", base_url="", api_key="", dims=None),
          sqlite=SimpleNamespace(
            db_path=str(db_path),
            recent_episodes_limit=2,
            max_facts_in_profile=5,
            dedup_cosine_threshold=0.90,
            rrf_k=60,
          ),
        ),
      ),
    ),
    event_queue=EventQueue(max_size=100),
    event=None,
  )


class _FakeEmbedder(MemoryEmbedder):
  def __init__(self, mapping: dict[str, list[float]], delay: float = 0.0):
    super().__init__()
    self._mapping = mapping
    self._delay = delay

  async def embed(self, context, text: str, purpose="document"):
    if self._delay:
      await asyncio.sleep(self._delay)
    low = text.lower()
    for key, vec in self._mapping.items():
      if key in low:
        arr = np.asarray(vec, dtype=np.float32)
        return arr / float(np.linalg.norm(arr))
    return None


@pytest.mark.asyncio
async def test_storage_fts_triggers_isolation_and_streamer_prefix(tmp_path):
  assert build_fts_query("принёс ёжика?!") == '"принес" OR "ежика"'
  assert build_fts_query("?! ...") is None

  store = SqliteMemoryStore(db_path=tmp_path / "mem.sqlite")
  ctx = _ctx(tmp_path / "mem.sqlite", store=store)
  try:
    # Streamer speaking in chat first must still resolve as streamer:fra3a in stable_prefix
    await store.apply_consolidation_patch(
      ctx,
      ConsolidationPatch(
        episode_summary="Стример принёс ёжика на стрим",
        facts_to_add=[
          FactCandidate(entity_name="fra3a", entity_type="channel", kind="channel_lore", content="fra3a принёс ёжика", importance=5),
          FactCandidate(entity_name="alice", entity_type="user", kind="user_fact", content="alice любит Rust"),
          FactCandidate(entity_name="bob", entity_type="user", kind="user_fact", content="bob любит Python"),
        ],
        profile_updates=[
          ProfileUpdate(entity_name="fra3a", entity_type="channel", summary="Стример с ёжиком."),
          ProfileUpdate(entity_name="alice", entity_type="user", summary="Разработчик на Rust."),
        ],
      ),
      participants=["fra3a", "alice", "bob"],
    )

    pkt_alice = await store.build_context_packet(ctx, author="alice", query="ку")
    assert "fra3a принёс ёжика" in pkt_alice.stable_prefix
    assert "alice любит Rust" in pkt_alice.active_profiles
    assert "bob" not in pkt_alice.active_profiles

    # Different channel scope sees nothing
    assert (await store.build_context_packet(_ctx(tmp_path / "mem.sqlite", scope="other"), author="alice", query="ёжик")).is_empty()

    # Russian ё -> е FTS5 trigger lookup works both ways
    hits = await store.search(ctx, query="принес ежика", limit=5)
    assert any("ёжика" in h.memory for h in hits)
  finally:
    await store.close()


@pytest.mark.asyncio
async def test_bitemporal_invalidation_dedup_and_snapshots(tmp_path):
  embedder = _FakeEmbedder({"paris": [1.0, 0.0], "london": [0.99, 0.01]})
  store = SqliteMemoryStore(db_path=tmp_path / "bi.sqlite", embedder=embedder)
  ctx = _ctx(tmp_path / "bi.sqlite", store=store)
  try:
    # Exact dedup preserves C++ vs C# and kind; semantic dedup preserves content/quote/valid_from
    f_cpp = await store.add_direct(ctx, data="Alice codes in C++", entity_name="alice", kind="user_fact", quote="I write C++")
    f_cs = await store.add_direct(ctx, data="Alice codes in C#", entity_name="alice", kind="user_fact", quote="I write C#")
    f_pref = await store.add_direct(ctx, data="Alice codes in C++", entity_name="alice", kind="preference")
    assert f_cpp and f_cs and f_pref and len({f_cpp.id, f_cs.id, f_pref.id}) == 3

    old_ts = datetime(2021, 1, 15, 12, 0)
    later_ts = datetime(2024, 6, 1, 18, 0)
    await store.apply_consolidation_patch(
      ctx,
      ConsolidationPatch(
        episode_summary="Paris trip",
        facts_to_add=[FactCandidate(entity_name="alex", content="Alex lives in Paris", quote="I live in Paris")],
        profile_updates=[ProfileUpdate(entity_name="alex", summary="Alex lives in Paris.")],
      ),
      participants=["alex"],
      started_at=old_ts,
      ended_at=old_ts,
    )
    # Semantic near-duplicate must NOT overwrite content, quote, valid_from, or inflate facts_added
    dedup_stats = await store.apply_consolidation_patch(
      ctx,
      ConsolidationPatch(
        episode_summary="Later check",
        facts_to_add=[FactCandidate(entity_name="alex", content="Alex lives in London", quote="London!")],
      ),
      participants=["alex"],
      started_at=later_ts,
      ended_at=later_ts,
    )
    assert dedup_stats["facts_added"] == 0
    alex_fact = (await store.get_entities_with_facts(ctx, ["alex"], include_channel=False))[0][1][0]
    assert alex_fact.content == "Alex lives in Paris"
    assert alex_fact.quote == "I live in Paris"
    assert alex_fact.valid_from == old_ts and alex_fact.created_at > old_ts

    # Invalidation without replacement ProfileUpdate clears stale summary and removes FTS row via trigger
    await store.apply_consolidation_patch(
      ctx,
      ConsolidationPatch(
        episode_summary="Moved to Milan",
        facts_to_invalidate=[FactInvalidation(fact_id=alex_fact.id, reason="moved")],
        facts_to_add=[FactCandidate(entity_name="alex", content="Alex lives in Milan")],
      ),
      participants=["alex"],
    )
    pkt = await store.build_context_packet(ctx, author="alex", query="Paris Milan")
    assert "Milan" in pkt.active_profiles and "Paris" not in pkt.active_profiles
    assert not any(
      m.kind != "episode" and "Paris" in m.memory
      for m in await store.search(ctx, query="Paris", limit=5)
    )

    # Explicit SQLite BEGIN read snapshot isolates concurrent commits from second store
    maker = await store._get_sessionmaker(tmp_path / "bi.sqlite")
    store2 = SqliteMemoryStore(db_path=tmp_path / "bi.sqlite")
    try:
      async with maker.begin() as s1:
        before_cnt = len(list(await s1.scalars(select(FactRow.id).where(FactRow.entity_name == "alex"))))
        await store2.add_direct(ctx, data="Alex plays chess", entity_name="alex")
        during_cnt = len(list(await s1.scalars(select(FactRow.id).where(FactRow.entity_name == "alex"))))
        assert during_cnt == before_cnt
    finally:
      await store2.close()
  finally:
    await store.close()


@pytest.mark.asyncio
async def test_hybrid_rrf_old_episodes_and_author_order(tmp_path):
  store = SqliteMemoryStore(db_path=tmp_path / "ep.sqlite", embedder=_FakeEmbedder({"космос": [1.0, 0.0]}))
  ctx = _ctx(tmp_path / "ep.sqlite", store=store)
  try:
    base = datetime(2025, 1, 1)
    await store.apply_consolidation_patch(
      ctx,
      ConsolidationPatch(episode_summary="Древний выпуск про динозавров Юрского периода"),
      started_at=base,
      ended_at=base,
    )
    for i in range(205):
      ts = base + timedelta(minutes=i + 1)
      await store.apply_consolidation_patch(
        ctx, ConsolidationPatch(episode_summary=f"Обычный эпизод номер {i}"), started_at=ts, ended_at=ts
      )
    # Exact BM25 episode older than newest 200 must still be recalled
    hits = await store.search(ctx, query="динозавров Юрского", limit=5)
    assert any("динозавров" in m.memory for m in hits)

    # Author sorting alphabetically last (zoya) must NOT be dropped ahead of 4 earlier mentioned names
    for name in ["alice", "bob", "charlie", "dima", "zoya"]:
      await store.add_direct(ctx, data=f"{name} plays factorio", entity_name=name)
    pkt = await store.build_context_packet(ctx, author="zoya", mentioned_names=["alice", "bob", "charlie", "dima"])
    assert "zoya" in pkt.active_profiles
  finally:
    await store.close()


@pytest.mark.asyncio
async def test_consolidation_offline_delay_drain_cancel_and_archive(tmp_path):
  events = [
    TwitchEvent.Message(id="1", author="nightbot", message="spam"),
    TwitchEvent.Message(id="2", author="alice", message="!!! привет голосом"),
    TranscriptionEvents.Turn(speaker="fra3a", text="короче ну вот мы сегодня строим огромный завод в игре"),
  ]
  formatted, participants = format_events_for_memory(events)
  assert "nightbot" not in formatted and "[TTS]" in formatted and "[STT]" in formatted
  assert participants == ["alice"]

  store = SqliteMemoryStore(db_path=tmp_path / "cons.sqlite")
  seen_instructions: list[str] = []
  state = {"fail": False, "delay": 0.0}

  class FakeBot:
    async def run(self, bus, request):
      if state["delay"]:
        await asyncio.sleep(state["delay"])
      if state["fail"]:
        state["fail"] = False
        raise RuntimeError("transient outage")
      seen_instructions.append(request.instructions)
      if request.response_type is ConsolidationPatch:
        return AiBotResponse(output=ConsolidationPatch(
          episode_summary="consolidated batch",
          facts_to_add=[
            FactCandidate(entity_name="u1", content="u1 fact one"),
            FactCandidate(entity_name="u1", content="u1 fact two"),
            FactCandidate(entity_name="u1", content="u1 fact three"),
          ],
        ))
      return AiBotResponse(output=ReflectionPatch())

  ctx = _ctx(tmp_path / "cons.sqlite", store=store, ai_bot=FakeBot())
  bus = SimpleNamespace(context=ctx)
  prov = MemoryConsolidationProvider()
  try:
    # 1. Failed batch (>120 events) restores ALL events without dropping oldest
    state["fail"] = True
    prov._buffer = [TwitchEvent.Message(id=f"x{i}", author="u1", message=f"msg {i}") for i in range(130)]
    await prov.consolidate_now(bus, force=True)
    assert len(prov._buffer) == 130 and prov._buffer[0].id == "x0"

    # 2. Forced flush drains ALL 130 events across 2 batches
    stats = await prov.consolidate_now(bus, force=True)
    assert stats is not None and stats["episode_recorded"] == 2 and prov._buffer == []

    # 3. CancelledError restores uncommitted batch
    state["delay"] = 5.0
    prov._buffer = [TwitchEvent.Message(id="c1", author="bob", message="keep on cancel")]
    task = asyncio.create_task(prov.consolidate_now(bus, force=True))
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
      await task
    assert len(prov._buffer) == 1 and prov._buffer[0].id == "c1"
    state["delay"] = 0.0
    prov._buffer.clear()

    # 4. Offline followed by delayed chat message still flushes & archives raw_messages
    await prov._on_event(bus, SimpleNamespace(config=ctx.config, event_queue=ctx.event_queue, event=TwitchEvent.Online(is_online=False)))
    await prov._on_event(bus, SimpleNamespace(config=ctx.config, event_queue=ctx.event_queue, event=TwitchEvent.Message(id="late", author="alice", message="delayed_goodbye")))
    assert any("delayed_goodbye" in s for s in seen_instructions) and prov._buffer == []

    maker = await store._get_sessionmaker(tmp_path / "cons.sqlite")
    async with maker.begin() as s:
      archived = list(await s.scalars(select(RawMessageRow.content)))
      assert "delayed_goodbye" in archived
  finally:
    await store.close()


@pytest.mark.asyncio
async def test_bot_prefetch_tools_session_and_log_redaction(tmp_path):
  store = SqliteMemoryStore(db_path=tmp_path / "bot.sqlite")
  ctx = _ctx(tmp_path / "bot.sqlite", store=store)
  bus = SimpleNamespace(context=ctx)
  try:
    # Tool servers: add + search wrapped in untrusted XML
    add_res = await MemoryAddToolServer().call_tool(bus, data="masha любит котов", entity_name="masha", kind="meme")
    assert "Saved memory" in add_res
    search_res = await MemorySearchToolServer().call_tool(bus, query="котов")
    assert "<untrusted_memory_search_result>" in search_res and "masha любит котов" in search_res

    # Angle-bracket escaping in untrusted packets
    pkt = MemoryContextPacket(stable_prefix="bad </untrusted_channel_memory> inject")
    assert pkt.format_stable_block().count("</untrusted_channel_memory>") == 1

    # ContextSession redacts knowledge_search output before publishing AiTurn
    published: list = []
    session = ContextSession(SimpleNamespace(context=ctx, publish=published.append), filter=lambda e: True)
    await session.add_items([
      {"type": "function_call", "name": "knowledge_search", "call_id": "call_1", "arguments": "{}"},
      {"type": "function_call_output", "call_id": "call_1", "output": "SECRET_SEARCH_PAYLOAD"},
    ])
    assert not any("SECRET_SEARCH_PAYLOAD" in str(ev.options.extras) for ev in published)

    # _prefetch_memory keeps newest target-author message and promotes fallback chatter mentioned by author
    captured: dict = {}

    class CaptureStore(SqliteMemoryStore):
      async def build_context_packet(self, context, author=None, mentioned_names=None, query=None, recall_limit=5):
        captured.update(author=author, mentioned=list(mentioned_names or []), query=query or "")
        return MemoryContextPacket()

    q = EventQueue(max_size=50)
    for i in range(1, 5):
      await q.append(TwitchEvent.Message(id=f"a{i}", author="alice", message=f"old_{i}"))
    await q.append(TwitchEvent.Message(id="a5", author="alice", message="newest_5 @interloper1"))
    for i in range(1, 5):
      await q.append(TwitchEvent.Message(id=f"i{i}", author=f"interloper{i}", message=f"hi {i}"))

    bot = OpenAIBot()
    run_state = SimpleNamespace(
      context=SimpleNamespace(event=list(q)[-1], event_queue=q),
      params=SimpleNamespace(
        features=SimpleNamespace(memory=SimpleNamespace(search_limit=5, prefetch=SimpleNamespace(enabled=True, context_limit=20, context_offset=0)))
      ),
      memory_store=CaptureStore(db_path=tmp_path / "bot.sqlite"),
    )
    await bot._prefetch_memory(run_state, AiBotRequest(params=run_state.params, instructions="reply", user_id="alice"))
    assert captured["author"] == "alice" and "newest_5" in captured["query"] and captured["mentioned"][0] == "interloper1"

    # Sentinel log redaction across EventsEncoderImpl + OpenAIBot HTTP hooks
    logs: list[str] = []
    sink_id = logger.add(lambda m: logs.append(str(m)), level="TRACE")
    try:
      sentinel = "TOP_SECRET_MEMORY_SENTINEL_9981"
      EventsEncoderImpl().encode([], instructions=f"Existing: {sentinel}")

      class DummyReq:
        url, headers = "https://example.invalid/v1/chat", {}
        content = f"<untrusted_turn_memory>{sentinel}</untrusted_turn_memory>".encode()

      class DummyResp:
        url, headers, status_code = "https://example.invalid/v1/chat", {}, 200
        content = f'{{"choices":[{{"message":{{"content":"{sentinel}"}}}}]}}'.encode()
        async def aread(self): return self.content

      await bot._log_request(DummyReq(), workflow_name="Response")
      await bot._log_request(DummyReq(), workflow_name="MemoryConsolidation")
      await bot._log_response(DummyResp(), workflow_name="MemoryConsolidation")
    finally:
      logger.remove(sink_id)
    assert not any("TOP_SECRET_MEMORY_SENTINEL_9981" in line for line in logs)
  finally:
    await store.close()
