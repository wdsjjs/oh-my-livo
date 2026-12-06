"""Replay synthetic MindMem histories with a configured model.

Run from the repository root:
    python3 tests/run_benchmark.py --output mindmem-results.json

Model calls are deliberate when executing this command. To use BGE-M3, add
--embedding. By default, the script only sends synthetic data to the
configured chat models. Results contain evidence diagnostics and an empty
human review field for DQA and SMR.
"""

import argparse
from collections import Counter
from dataclasses import asdict
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agent import Agent
from embedding import EmbeddingModel
from model import ChatModel, ModelError, component_model
from store import Store

CASES_FILE = Path(__file__).with_name("mindmem_cases.json")
CHARACTER_FILE = ROOT / "characters" / "frieren.json"


def replay_case(case, db, character, model, embedding, mind_model, consolidator):
    scope = (case["id"], character["id"])
    with Store(db) as store:
        agent = Agent(store, model, scope[0], character, embedding=embedding,
                      mind_model=mind_model, consolidator=consolidator)
        source_ids = []
        for history_turn in case["history"]:
            episode = store.append_turn(*scope, **history_turn)
            source_ids.append(episode.id)
            # Persist each completed historical turn as a distinct simulated session.
            result = agent.consolidate()
            if not result.committed:
                raise RuntimeError("历史会话未成功提交")
            if embedding:
                agent.index_pending()
        turn = agent.reply(case["query"], direct_qa=case["task"] == "DQA")
        expected_sources = [source_ids[index - 1] for index in case["support_turns"]]
        states = agent.states()
        expected_slot = case["expected_slot"]
        relevant_states = [asdict(entry) for entry in states if entry.slot == expected_slot]
        return {
            **case,
            "status": "completed",
            "reply": turn.text,
            "mind_intention": turn.intention,
            "candidate_ids": list(turn.candidate_ids),
            "selected_state_ids": list(turn.selected_state_ids),
            "actual_evidence": list(turn.evidence_ids),
            "expected_evidence_ids": expected_sources,
            "evidence_target_recalled": bool(set(turn.evidence_ids) & set(expected_sources))
                if expected_sources else None,
            "all_target_evidence_recalled": set(expected_sources).issubset(turn.evidence_ids)
                if expected_sources else None,
            "target_slot_present": bool(relevant_states) if expected_slot else None,
            "target_slot_states": relevant_states,
            "selected_states": [asdict(entry) for entry in states if entry.id in turn.selected_state_ids],
            "memory_selection_failed": turn.memory_selection_failed,
            "vector_search_failed": turn.vector_search_failed,
            "human_review": {"pass": None, "reason": ""},
        }


def main():
    parser = argparse.ArgumentParser(description="运行真实模型的固定合成历史评测")
    parser.add_argument("--output", type=Path, required=True, help="完整 JSON 评测记录的保存路径")
    parser.add_argument("--case", action="append", help="只运行指定用例，可多次传入")
    parser.add_argument("--embedding", action="store_true", help="使用已配置的实际向量 API")
    args = parser.parse_args()
    cases = json.loads(CASES_FILE.read_text(encoding="utf-8"))
    character = json.loads(CHARACTER_FILE.read_text(encoding="utf-8"))
    if args.case:
        unknown = set(args.case) - {case["id"] for case in cases}
        if unknown:
            parser.error(f"未知用例 {'、'.join(sorted(unknown))}")
        cases = [case for case in cases if case["id"] in args.case]

    model = ChatModel.from_env()
    mind_model = component_model("MIND", model)
    consolidator = component_model("CONSOLIDATOR", model)
    embedding = EmbeddingModel.configured() if args.embedding else None
    if args.embedding and embedding is None:
        parser.error("--embedding 需要先配置 Embedding API")
    results = []
    started_at = datetime.now(timezone.utc).isoformat()
    args.output.parent.mkdir(parents=True, exist_ok=True)

    def save_results():
        counts = {
            task: dict(Counter(result["status"] for result in results if result["task"] == task))
            for task in ("DQA", "SMR")
        }
        report = {
            "evaluation": "synthetic-long-term-memory",
            "response_protocol": "mindmem-dqa-smr",
            "started_at": started_at,
            "models": {
                "generator": model._model,
                "mind": mind_model._model,
                "consolidator": consolidator._model,
            },
            "embedding_enabled": bool(embedding),
            "planned_cases": len(cases),
            "completed_cases": len(results),
            "run_counts": counts,
            "judging": "pending_human_review",
            "results": results,
        }
        temporary_output = args.output.with_suffix(args.output.suffix + ".tmp")
        temporary_output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        temporary_output.replace(args.output)

    save_results()
    with TemporaryDirectory() as directory:
        for case in cases:
            try:
                result = replay_case(case, Path(directory) / f"{case['id']}.sqlite3",
                                     character, model, embedding, mind_model, consolidator)
            except (ModelError, ValueError, RuntimeError) as error:
                result = {**case, "status": "failed", "error": str(error)}
            results.append(result)
            save_results()
            print(f"{case['task']} {case['id']} {result['status']}", flush=True)


if __name__ == "__main__":
    main()
