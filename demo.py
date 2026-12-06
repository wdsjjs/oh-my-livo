"""Deterministic example that exercises the memory pipeline without a model key."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory

from agent import Agent, CONSOLIDATE, RESPOND, SELECT
from store import Store


HISTORY = "我最近在备面试，有点紧张。下次我状态不好，可以先问问我想聊聊还是自己待一会儿。"
HISTORY_REPLY = "好，我们说定了。想练的话，我用我的小本子记下你想练的题。"
MESSAGE = "心里提不起劲。"
REPLY = "是跟最近准备面试有关，还是今天有别的事？你想聊一小会儿，还是想自己待会儿？"


class DemoModel:
    def complete(self, system: str, payload: dict, *, as_json: bool = False) -> str:
        if system == CONSOLIDATE and as_json:
            source = payload["new_turns"][0]["id"]
            name = payload["character"]["name"]
            updates = [
                ("role.life_pattern", "小本子", f"{name}提议用自己的小本子记录用户想练的题。"),
                ("user.goal", "面试准备", "用户正在准备面试，提到自己有点紧张。"),
                ("relationship.framework", "低落时的相处方式", "双方约好，用户低落时先问想聊聊还是独处。"),
            ]
            return json.dumps({"updates": [
                {"slot": slot, "key": key, "text": text, "source_ids": [source], "attribution": "explicit", "temporal_scope": "", "status": "active"}
                for slot, key, text in updates
            ]}, ensure_ascii=False)
        if system == SELECT and as_json:
            assert payload["current"] == MESSAGE
            slots = payload["available_slots"]
            assert all(turn["user_text"] != HISTORY for turn in slots[-1]["entries"] + payload["recent"])
            return json.dumps({
                "thinking": "试探是否和面试有关，按约定让对方自己选要不要聊。",
                "selected_slots": [{"id": slot["id"]} for slot in slots
                                   if slot["slot"] in {"user.goal", "relationship.framework"}],
            }, ensure_ascii=False)
        if system == RESPOND:
            assert [turn["user_text"] for turn in payload["evidence"]] == [HISTORY]
            return REPLY
        raise AssertionError("收到意外的模型请求")


def run_demo(character: dict):
    model = DemoModel()
    scope = ("demo", character["id"])
    name = character["name"]
    with TemporaryDirectory() as directory:
        database = Path(directory) / "demo.sqlite3"
        with Store(database) as store:
            origin = store.append_turn(*scope, HISTORY, HISTORY_REPLY)
            for message in ("下雨了。", "泡了杯茶。", "刚看完电影。", "想听歌。", "楼下猫睡着了。",
                            "看到一片红叶。", "今天洗了衣服。", "路旁有只麻雀。", "刚开了窗。", "该关灯了。"):
                store.append_turn(*scope, message, "嗯嗯。")
        print(f"早先你说 › {HISTORY}")
        print(f"早先{name}说 › {HISTORY_REPLY}")
        with Store(database) as store:
            result = Agent(store, model, scope[0], character).consolidate()
            assert result.committed and result.updates == 3
            print(f"后台整理 › {result.turns} 轮对话，生成 {result.updates} 条长期记忆。")
        with Store(database) as store:
            memories = store.states(*scope)
            assert {memory.kind for memory in memories} == {"role", "user", "relationship"}
            assert all(memory.source_ids == (origin.id,) for memory in memories)
            turn = Agent(store, model, scope[0], character).reply(MESSAGE)
            assert turn.evidence_ids == (origin.id,)
            print(f"重新打开后你说 › {MESSAGE}")
            print(f"{name} › {turn.text}")
            print(f"历史证据 › #{origin.id}，由长期记忆反查原始对话。")
    print("演示使用预设模型输出。")
