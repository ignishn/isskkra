"""Deterministic offline evaluation suite for Isskkra's 4-layer SQLite memory."""

import asyncio
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
  sys.path.insert(0, str(ROOT))

from app.core.model import EventQueue  # noqa: E402
from app.feature.memory.data.sqlite_memory_store import SqliteMemoryStore  # noqa: E402
from app.feature.memory.model import (  # noqa: E402
  ConsolidationPatch,
  FactCandidate,
  FactInvalidation,
  ProfileUpdate,
)


@dataclass
class EvalCase:
  name: str
  passed: bool
  details: str


def _ctx(db_path: Path, scope: str = "fra3a"):
  return SimpleNamespace(
    channel="ignishn_",
    config=SimpleNamespace(
      channel="ignishn_",
      providers=SimpleNamespace(twitch=SimpleNamespace(sub=scope)),
      modules=SimpleNamespace(
        memory=SimpleNamespace(
          embedding=SimpleNamespace(provider="none", model="", base_url="", api_key="", dims=None),
          sqlite=SimpleNamespace(
            db_path=str(db_path),
            recent_episodes_limit=2,
            max_facts_in_profile=5,
            dedup_cosine_threshold=0.90,
            rrf_k=60,
          ),
        )
      ),
    ),
    event_queue=EventQueue(max_size=100),
    event=None,
  )


async def run_evals() -> list[EvalCase]:
  results: list[EvalCase] = []
  with tempfile.TemporaryDirectory(prefix="isskkra_mem_eval_") as tmp:
    db_path = Path(tmp) / "memory.sqlite"
    store = SqliteMemoryStore(db_path=db_path)
    ctx = _ctx(db_path, scope="fra3a")
    try:
      await store.apply_consolidation_patch(
        ctx,
        ConsolidationPatch(
          episode_summary="На стриме fra3a обсуждали переезд Васи в Москву и мем про вокалоидов.",
          topics=["переезд", "вокалоиды", "стрим"],
          facts_to_add=[
            FactCandidate(
              entity_name="ignishn_",
              entity_type="user",
              kind="user_fact",
              content="ignishn_ — создатель Искры, разрабатывает бота и тестирует память",
              importance=5,
            ),
            FactCandidate(
              entity_name="vasya",
              entity_type="user",
              kind="user_fact",
              content="vasya живёт в Москве и пишет на Python",
              quote="живу в Москве, пишу на питоне",
              importance=4,
            ),
            FactCandidate(
              entity_name="fra3a",
              entity_type="channel",
              kind="meme",
              content="Главный мем чата — податься в вокалоиды как нейро-патриарх Ведал",
              quote="подаюсь в вокалоиды!",
              importance=5,
            ),
            FactCandidate(
              entity_name="petya",
              entity_type="user",
              kind="preference",
              content="petya обожает Factorio и строит гигантские базы",
              importance=3,
            ),
          ],
          profile_updates=[
            ProfileUpdate(entity_name="ignishn_", entity_type="user", summary="Создатель Искры, регулярно тестирует бота в чате."),
            ProfileUpdate(entity_name="vasya", entity_type="user", summary="Зритель из Москвы, программист на Python."),
            ProfileUpdate(entity_name="fra3a", entity_type="channel", summary="Чат стримера fra3a с мемами про вокалоидов."),
          ],
        ),
        participants=["ignishn_", "vasya", "petya"],
      )

      p1 = await store.build_context_packet(ctx, author="ignishn_", query="ку")
      results.append(EvalCase(
        "1. Regular recognition on 'ку'",
        "ignishn_" in p1.active_profiles and "создатель" in p1.active_profiles.lower(),
        p1.active_profiles[:120],
      ))

      p2 = await store.build_context_packet(ctx, author="newbie", query="привет")
      p_other = await store.build_context_packet(_ctx(db_path, scope="other"), author="ignishn_", query="вокалоиды")
      results.append(EvalCase(
        "2. No cross-user/channel bleeding",
        "vasya" not in p2.active_profiles and p_other.is_empty(),
        f"other_empty={p_other.is_empty()}",
      ))

      vasya_facts = (await store.get_entities_with_facts(ctx, ["vasya"], include_channel=False))[0][1]
      await store.apply_consolidation_patch(
        ctx,
        ConsolidationPatch(
          episode_summary="Вася переехал в Питер и перешёл на Go.",
          facts_to_invalidate=[FactInvalidation(fact_id=vasya_facts[0].id, reason="переехал в Питер")],
          facts_to_add=[FactCandidate(entity_name="vasya", entity_type="user", kind="user_fact", content="vasya переехал в Питер и пишет на Go", importance=4)],
        ),
        participants=["vasya"],
      )
      p3 = await store.build_context_packet(ctx, author="vasya", query="где ты живёшь")
      results.append(EvalCase(
        "3. Bi-temporal contradiction update",
        "питер" in p3.active_profiles.lower() and "москв" not in p3.active_profiles.lower(),
        p3.active_profiles[:120],
      ))

      hits = await store.search(ctx, query="вокалоиды Ведал", limit=5)
      results.append(EvalCase(
        "4. Russian BM25 + verbatim quote",
        any("вокалоиды" in m.memory.lower() and m.quote == "подаюсь в вокалоиды!" for m in hits),
        hits[0].memory if hits else "no hits",
      ))

      tiny = await store.add_direct(ctx, data="ok", entity_name="troll")
      results.append(EvalCase(
        "5. Trivial filter & untrusted memory delimiter",
        tiny is None and "<untrusted_turn_memory>" in p1.format_dynamic_block(),
        f"tiny={tiny}",
      ))

      for i in range(40):
        await store.add_direct(ctx, data=f"petya построил фабрику номер {i} в Factorio", entity_name="petya", importance=(i % 5) + 1)
      formatted = (await store.build_context_packet(ctx, author="petya", query="как база")).format_for_prompt()
      results.append(EvalCase("6. Prompt context budget bounded", len(formatted) < 3500, f"chars={len(formatted)}"))
    finally:
      await store.close()
  return results


def main() -> int:
  cases = asyncio.run(run_evals())
  passed = sum(c.passed for c in cases)
  for c in cases:
    print(f"[{'PASS' if c.passed else 'FAIL'}] {c.name} — {c.details}")
  print(f"\nScore: {passed}/{len(cases)}")
  return 0 if passed == len(cases) else 1


if __name__ == "__main__":
  raise SystemExit(main())
