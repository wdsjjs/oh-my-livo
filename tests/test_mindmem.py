"""Deterministic regression tests for the MindMem architecture.

These tests exercise storage, model handoffs, retrieval and provenance using
scripted model responses. Run with python3 -m unittest discover -s tests -v.
"""

import json
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from agent import Agent
from memory_schema import FAMILIES, SLOTS
from model import ModelError
from recall import RecallCatalog
from store import Store


ROOT = Path(__file__).resolve().parents[1]
CHARACTER = json.loads((ROOT / "characters" / "frieren.json").read_text(encoding="utf-8"))
SCOPE = ("alice", CHARACTER["id"])


def update(slot, key, text, episode_id, *, status="active", attribution="explicit"):
    return {
        "slot": slot,
        "key": key,
        "text": text,
        "source_ids": [episode_id],
        "attribution": attribution,
        "temporal_scope": "当前",
        "status": status,
    }


class ScriptedModel:
    """A model stand-in that captures inputs and returns planned decisions."""

    def __init__(self, *outputs):
        self.outputs = list(outputs)
        self.calls = []

    def complete(self, system, payload, *, as_json=False):
        self.calls.append((system, payload, as_json))
        if not self.outputs:
            raise AssertionError("发生了意料之外的模型调用")
        value = self.outputs.pop(0)
        if callable(value):
            value = value(payload)
        if isinstance(value, Exception):
            raise value
        return json.dumps(value, ensure_ascii=False) if isinstance(value, dict) else value


def select_state(slots, state_id):
    for slot in slots:
        for entry in slot["entries"]:
            if entry.get("state_id") == state_id:
                selection = {"id": slot["id"]}
                if slot["type"] == "structured":
                    selection["c"] = [entry["index"]]
                return selection
    raise AssertionError(f"找不到状态 {state_id}")


class TestMindMem(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db = Path(self.temp.name) / "test.sqlite3"
        self.store = Store(self.db)
        self.addCleanup(self.store.close)

    def append(self, user_text, reply, scope=SCOPE):
        return self.store.append_turn(*scope, user_text, reply)

    def commit(self, *updates):
        batch = self.store.pending_states(*SCOPE)
        self.assertTrue(self.store.commit_states(*SCOPE, batch, list(updates)))
        return batch

    def test_canonical_schema_and_character_seed(self):
        self.assertEqual(len(SLOTS), 40)
        self.assertEqual(set(FAMILIES), set(name.split(".")[0] for name in SLOTS))
        self.assertEqual(Counter(name.split(".")[0] for name in SLOTS), {
            "user": 12, "avatar": 3, "role": 10, "relationship": 10,
            "memory": 1, "collective": 1, "storyworld": 3,
        })
        self.assertEqual(set(CHARACTER["memory_schema"]["slots"]), set(SLOTS))
        agent = Agent(self.store, ScriptedModel(), SCOPE[0], CHARACTER)
        seeds = agent.states()
        self.assertEqual(len(seeds), 15)
        self.assertTrue(all(state.id < 0 for state in seeds))
        self.assertEqual(len({state.id for state in seeds}), 15)
        self.assertTrue(all(state.slot.split(".")[0] in {"role", "memory", "collective", "storyworld"}
                            for state in seeds))
        self.assertTrue(any(state.source_refs for state in seeds))
        self.assertEqual([state.id for state in agent.states()], [state.id for state in seeds])

    def test_consolidation_separates_user_avatar_role(self):
        episode = self.append(
            "现实中我叫小林，正在学英语。故事里的我叫阿北，是一位新手炼金术士。",
            "我是芙莉莲，一位精灵魔法使。",
        )
        outputs = [
            update("user.goal", "学英语", "现实中的用户正在学英语。", episode.id),
            update("avatar.identity", "阿北", "用户的虚构化身是阿北。", episode.id),
            update("avatar.capability", "炼金", "阿北是一位新手炼金术士。", episode.id),
            update("role.expression_style", "对话身份", "角色以精灵魔法使的身份自我介绍。", episode.id),
        ]
        consolidator = ScriptedModel({"updates": outputs})
        mind = ScriptedModel()
        generator = ScriptedModel()
        agent = Agent(self.store, generator, SCOPE[0], CHARACTER,
                      mind_model=mind, consolidator=consolidator)
        result = agent.consolidate()
        self.assertTrue(result.committed)
        self.assertEqual((result.turns, result.updates), (1, 4))
        actual = self.store.states(*SCOPE)
        self.assertEqual({entry.slot for entry in actual}, {item["slot"] for item in outputs})
        self.assertTrue(all(entry.source_ids == (episode.id,) for entry in actual))
        self.assertEqual(len(consolidator.calls), 1)
        self.assertEqual(mind.calls, [])
        self.assertEqual(generator.calls, [])
        self.assertEqual(self.store.pending_states(*SCOPE), [])

    def test_memory_slot_resolves_source_outside_vector_candidates(self):
        origin = self.append(
            "这次工作面试前，我很紧张，你愿意陪我准备吗？",
            "愿意。如果你心情低落，我们先确认下是不是面试的事。",
        )
        self.commit(update("relationship.framework", "陪练约定", "工作面试前愿意陪用户准备。", origin.id))
        state = self.store.states(*SCOPE)[0]

        # Put the source turn outside the recent keyword window and vector shortlist.
        for index in range(205):
            distractor = self.append(f"旅途记事{index}，天气晴朗。", "嗯。")
        self.store.save_embeddings(*SCOPE, "synthetic", {origin.id: [0, 1], distractor.id: [1, 0]})

        class Embedding:
            index_key = "synthetic"

            def embed(self, texts):
                return [[1, 0] for _ in texts]

        # Make more than twenty slightly more relevant retrieval candidates.
        for item in self.store.recent(*SCOPE, 25):
            self.store.save_embeddings(*SCOPE, "synthetic", {item.id: [1, 0]})

        def pick(payload):
            slots = payload["available_slots"]
            self.assertEqual([slot["slot"] for slot in slots[:-1]], list(SLOTS))
            candidates = slots[-1]["entries"]
            self.assertNotIn(origin.id, [entry["episode_id"] for entry in candidates])
            self.assertEqual(len(candidates), 20)
            return {"thinking": "试探是否需要陪练", "selected_slots": [select_state(slots, state.id)]}

        def respond(payload):
            self.assertEqual([item["id"] for item in payload["evidence"]], [origin.id])
            return "需要我陪你准备吗？"

        mind = ScriptedModel(pick)
        generator = ScriptedModel(respond)
        turn = Agent(self.store, generator, SCOPE[0], CHARACTER,
                     embedding=Embedding(), mind_model=mind).reply("今天有点蔫。")
        self.assertEqual(turn.evidence_ids, (origin.id,))
        self.assertEqual(turn.text, "需要我陪你准备吗？")
        self.assertFalse(turn.memory_selection_failed)
        self.assertEqual(len(mind.calls), 1)
        self.assertEqual(len(generator.calls), 1)

    def test_state_revision_and_cutoff(self):
        initial = self.append("我偏好红茶。", "记下了。")
        self.commit(update("user.preference.life", "茶", "偏好红茶。", initial.id))
        first = self.store.states(*SCOPE)[0]

        correction = self.append("改一下，现在我更喜欢绿茶。", "好。")
        self.commit(update("user.preference.life", "茶", "现在偏好绿茶。", correction.id))
        current = self.store.states(*SCOPE)[0]
        historical = self.store.states(*SCOPE, cutoff=initial.id)[0]

        self.assertEqual(current.id, first.id)
        self.assertEqual(current.version, first.version + 1)
        self.assertEqual(current.source_ids, (correction.id,))
        self.assertEqual(historical.text, "偏好红茶。")
        self.assertEqual(historical.source_ids, (initial.id,))
        history = self.store.state_history(*SCOPE, first.id)
        self.assertEqual([item.text for item in history], ["偏好红茶。", "现在偏好绿茶。"])

        reopened = Store(self.db)
        try:
            self.assertEqual(reopened.states(*SCOPE)[0], current)
            self.assertEqual(reopened.state_history(*SCOPE, first.id), history)
        finally:
            reopened.close()

    def test_open_loop_resolution_and_retraction(self):
        initial = self.append("明晚一起画地图。", "约好了。")
        self.commit(update("relationship.open_loop", "地图", "约定一起画地图。", initial.id))
        target = self.store.states(*SCOPE)[0]
        completed = self.append("地图画好了。", "已经完成。")
        self.commit(update("relationship.open_loop", "地图", "地图已画完。", completed.id, status="resolved"))
        self.assertEqual(self.store.states(*SCOPE)[0].status, "resolved")
        retracted = self.append("刚才说的不对，其实根本没有这个计划，请撤掉它。", "明白。")
        self.commit(update("relationship.open_loop", "地图", "计划已撤销。", retracted.id, status="retracted"))
        self.assertEqual(self.store.states(*SCOPE), [])
        self.assertEqual([entry.status for entry in self.store.state_history(*SCOPE, target.id)],
                         ["active", "resolved", "retracted"])
        self.assertEqual(self.store.states(*SCOPE, cutoff=completed.id)[0].status, "resolved")

    def test_scope_isolation_and_cross_scope_source_rejected(self):
        own = self.append("自己的证据。", "知道了。")
        foreign = self.append("其他用户的证据。", "知道了。", ("bob", SCOPE[1]))
        batch = self.store.pending_states(*SCOPE)
        bad = update("user.preference.life", "偏好", "错误归属。", own.id)
        bad["source_ids"].append(foreign.id)
        with self.assertRaises((ValueError, ModelError)):
            self.store.commit_states(*SCOPE, batch, [bad])
        self.assertEqual(self.store.states(*SCOPE), [])
        self.assertEqual(self.store.pending_states(*SCOPE), batch)
        self.commit(update("user.preference.life", "偏好", "只属于本用户。", own.id))
        self.assertEqual(self.store.states("bob", SCOPE[1]), [])
        self.assertEqual(self.store.states(SCOPE[0], "another-role"), [])

    def test_empty_selection_is_valid_and_ephemeral(self):
        self.append("昨天我想看雨。", "好。")
        def respond(payload):
            self.assertEqual(payload["evidence"], [])
            self.assertEqual(payload["selected_memories"], [])
            return "你好。"
        mind = ScriptedModel({"thinking": "", "selected_slots": []})
        generator = ScriptedModel(respond)
        before = self.store.states(*SCOPE)
        agent = Agent(self.store, generator, SCOPE[0], CHARACTER, mind_model=mind)
        turn = agent.reply("你好。")
        self.assertFalse(turn.memory_selection_failed)
        self.assertEqual(turn.evidence_ids, ())
        self.assertEqual(self.store.states(*SCOPE), before)

    def test_invalid_selection_rejected_on_retry_and_cannot_leak(self):
        own = self.append("今天天气不错。", "嗯。")
        foreign = self.append("他人的私有对话。", "明白。", ("bob", SCOPE[1]))
        self.commit(update("user.goal", "散步", "想散步。", own.id))

        def respond(payload):
            self.assertEqual(payload["evidence"], [])
            self.assertNotIn("他人的私有对话。", json.dumps(payload, ensure_ascii=False))
            return "我在。"

        mind = ScriptedModel(
            "malformed",
            {"thinking": "错误选择", "selected_slots": [{"id": 999999999}]},
        )
        turn = Agent(self.store, ScriptedModel(respond), SCOPE[0], CHARACTER, mind_model=mind).reply("在吗？")
        self.assertTrue(turn.memory_selection_failed)
        self.assertEqual(turn.evidence_ids, ())
        self.assertEqual(len(mind.calls), 2)

    def test_recall_catalog_partial_selection_and_shared_budget(self):
        episodes = [self.append(f"目标 {index}", "好。") for index in range(10)]
        self.commit(*(update("user.goal", f"目标 {index}", "计划。", episode.id)
                      for index, episode in enumerate(episodes)))
        agent = Agent(self.store, ScriptedModel(), SCOPE[0], CHARACTER)
        catalog = RecallCatalog(agent.states(), episodes)
        goals = next(slot for slot in catalog.slots if slot["slot"] == "user.goal")
        vector = catalog.slots[-1]
        identity = next(slot for slot in catalog.slots if slot["slot"] == "role.identity")
        self.assertEqual(identity["type"], "text")
        selected = [
            {"id": goals["id"], "c": [1, 3]},
            {"id": vector["id"], "c": [0]},
            {"id": identity["id"]},
        ]
        state_ids, episode_ids, thinking = catalog.resolve({"thinking": "方向", "selected_slots": selected}, 4)
        self.assertEqual(state_ids, [goals["entries"][1]["state_id"], goals["entries"][3]["state_id"],
                                     identity["entries"][0]["state_id"]])
        self.assertEqual(episode_ids, [episodes[0].id])
        self.assertEqual(thinking, "方向")
        with self.assertRaises(ModelError):
            catalog.resolve({"thinking": "方向", "selected_slots": selected}, 3)
        for invalid in (
            {"id": goals["id"]},
            {"id": goals["id"], "c": list(range(9))},
            {"id": goals["id"], "c": [0, 0]},
            {"id": goals["id"], "c": [10]},
            {"id": identity["id"], "c": [0]},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ModelError):
                catalog.resolve({"thinking": "", "selected_slots": [invalid]})

    def test_dqa_does_not_append_evaluation_question(self):
        source = self.append("我决定去面试。", "好。")
        self.commit(update("user.goal", "面试", "用户决定面试。", source.id))
        goal = self.store.states(*SCOPE)[0]
        mind = ScriptedModel(lambda payload: {
            "thinking": "回答目标",
            "selected_slots": [select_state(payload["available_slots"], goal.id)],
        })

        def respond(payload):
            self.assertEqual([episode["id"] for episode in payload["evidence"]], [source.id])
            self.assertFalse(payload.get("recent"))
            return "面试。"

        generator = ScriptedModel(respond)
        agent = Agent(self.store, generator, SCOPE[0], CHARACTER, mind_model=mind)
        before = self.store.recent(*SCOPE)
        turn = agent.reply("我打算做什么？", direct_qa=True)
        self.assertEqual(turn.text, "面试。")
        self.assertEqual(turn.evidence_ids, (source.id,))
        self.assertEqual(self.store.recent(*SCOPE), before)

    def test_structured_selection_recovers_only_selected_provenance(self):
        interview = self.append("我准备面试。", "我们一起准备。")
        travel = self.append("我计划去旅行。", "祝你旅途愉快。")
        self.commit(
            update("user.goal", "面试", "用户准备面试。", interview.id),
            update("user.goal", "旅行", "用户计划旅行。", travel.id),
        )
        interview_state = next(state for state in self.store.states(*SCOPE) if state.key == "面试")
        mind = ScriptedModel(lambda payload: {
            "thinking": "只选择面试目标",
            "selected_slots": [select_state(payload["available_slots"], interview_state.id)],
        })

        def respond(payload):
            self.assertEqual([episode["id"] for episode in payload["evidence"]], [interview.id])
            self.assertEqual([state["id"] for state in payload["selected_memories"]], [interview_state.id])
            return "还在准备面试吗？"

        agent = Agent(self.store, ScriptedModel(respond), SCOPE[0], CHARACTER, mind_model=mind)
        turn = agent.reply("那个目标还记得吗？")
        self.assertEqual(turn.evidence_ids, (interview.id,))
        self.assertEqual(turn.selected_state_ids, (interview_state.id,))

    def test_invalid_consolidation_does_not_advance_checkpoint(self):
        episode = self.append("我偏好独处。", "好。")
        bad = update("user.preference.life", "互动", "内容无真实证据。", episode.id + 100)
        consolidator = ScriptedModel({"updates": [bad]}, {"updates": [bad]})
        model = ScriptedModel()
        with self.assertRaises((ValueError, ModelError)):
            Agent(self.store, model, SCOPE[0], CHARACTER, consolidator=consolidator).consolidate()
        self.assertEqual(self.store.states(*SCOPE), [])
        self.assertEqual(self.store.pending_states(*SCOPE), [episode])


if __name__ == "__main__":
    unittest.main()
