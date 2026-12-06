"""Local entry point for the character chat and its separate memory worker."""

import argparse
import json
from pathlib import Path
import sqlite3
import sys
import time

from agent import Agent
from embedding import EmbeddingModel
from model import ChatModel, ModelError, component_model
from memory_schema import SLOTS
from store import Store


ROOT = Path(__file__).resolve().parent
DEFAULT_CHARACTER = ROOT / "characters" / "frieren.json"
CONSOLIDATION_THRESHOLD = 10


def load_character(path: Path) -> dict:
    character = json.loads(path.read_text(encoding="utf-8"))
    fields = ("id", "name", "identity", "voice", "principles")
    if not isinstance(character, dict) or any(
        not isinstance(character.get(field), str) or not character[field].strip() for field in fields
    ):
        raise ValueError("角色配置需要 id、name、identity、voice 和 principles")
    return {**character, **{field: character[field].strip() for field in fields}}


def show_memories(agent: Agent):
    by_slot = {slot: [] for slot in SLOTS}
    for entry in agent.states():
        by_slot[entry.slot].append(entry)
    print(f"已填充 {sum(bool(entries) for entries in by_slot.values())}/{len(SLOTS)} 个记忆维度")
    for slot, label in SLOTS.items():
        print(f"［{label} · {slot}］{len(by_slot[slot])} 条")
        for item in by_slot[slot]:
            sources = "、".join(f"#{source}" for source in item.source_ids)
            refs = "、".join(item.source_refs)
            provenance = " · ".join(part for part in (sources, refs) if part)
            print(f"  {item.key} · {item.text}（{item.status} / {item.attribution} / v{item.version} · {item.temporal_scope} + {provenance}）")
    if agent.store.pending_states(*agent.scope, limit=1):
        print("有对话等待后台整理。输入 consolidate 命令可立即整理。")


def chat(agent: Agent, *, trace: bool):
    name = agent.character["name"]
    print(f"正在和{name}聊天。输入 /memory 查看长期记忆，输入 /exit 退出。")
    while True:
        try:
            message = input("你 › ").strip()
        except EOFError:
            print()
            return
        if message == "/exit":
            return
        if message == "/memory":
            show_memories(agent)
            continue
        if not message:
            continue
        if len(message) > 4000:
            print("每轮最多输入 4000 个字符。")
            continue
        try:
            turn = agent.reply(message)
        except ModelError as error:
            print(f"回复生成失败 · {error}", file=sys.stderr)
            continue
        print(f"{name} › {turn.text}")
        if turn.memory_selection_failed:
            print("本轮记忆选择失败，已根据近期对话回复。", file=sys.stderr)
        if turn.vector_search_failed:
            print("本轮向量检索失败，已使用关键词候选。", file=sys.stderr)
        if trace:
            ids = "、".join(map(str, turn.evidence_ids))
            print(f"［历史证据］{ids or '无'}")


def run_worker(agent: Agent, *, once: bool):
    if not once:
        print("记忆整理进程已启动。按 Ctrl+C 退出。", flush=True)
    while True:
        indexed = 0
        try:
            indexed = agent.index_pending()
        except ModelError as error:
            print(f"向量索引失败 · {error}", file=sys.stderr)
        try:
            if not once and len(agent.store.pending_states(*agent.scope, limit=CONSOLIDATION_THRESHOLD)) < CONSOLIDATION_THRESHOLD:
                if not indexed:
                    time.sleep(3)
                continue
            result = agent.consolidate()
        except (ModelError, sqlite3.OperationalError) as error:
            if once:
                raise
            print(f"整理失败，稍后重试 · {error}", file=sys.stderr)
            time.sleep(15)
            continue
        if result.committed:
            print(f"已整理 {result.turns} 轮对话，更新 {result.updates} 条记忆。", flush=True)
            if not once:
                continue
        if once:
            if not result.turns:
                print("没有待整理的对话。")
            elif not result.committed:
                print("这一批对话已由另一个整理进程处理。")
            return
        if not indexed:
            time.sleep(3)


def main() -> int:
    parser = argparse.ArgumentParser(description="带有长期记忆的虚构角色对话原型")
    parser.add_argument("command", choices=("chat", "worker", "consolidate", "memory", "demo"))
    parser.add_argument("--db", type=Path, default=ROOT / "data" / "livo.sqlite3", help="本地 SQLite 路径")
    parser.add_argument("--character", type=Path, default=None, help="角色配置 JSON")
    parser.add_argument("--user", default="local", help="本地用户标识")
    parser.add_argument("--trace", action="store_true", help="聊天时显示提供给回复模型的历史证据 ID")
    args = parser.parse_args()

    try:
        character = load_character(args.character or (ROOT / "character.json" if args.command == "demo" else DEFAULT_CHARACTER))
        if args.command == "demo":
            from demo import run_demo

            run_demo(character)
            return 0

        user = args.user.strip()
        if not user:
            parser.error("--user 不能为空")
        model = None if args.command == "memory" else ChatModel.from_env()
        args.db.parent.mkdir(parents=True, exist_ok=True)
        with Store(args.db) as store:
            agent = Agent(
                store, model, user, character, embedding=EmbeddingModel.configured(),
                mind_model=component_model("mind", model) if model else None,
                consolidator=component_model("consolidator", model) if model else None,
            )
            if args.command == "memory":
                show_memories(agent)
                return 0
            if args.command == "chat":
                chat(agent, trace=args.trace)
            else:
                run_worker(agent, once=args.command == "consolidate")
    except KeyboardInterrupt:
        print()
    except (ModelError, OSError, ValueError, sqlite3.Error) as error:
        print(f"运行失败 · {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
