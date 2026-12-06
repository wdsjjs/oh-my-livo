"""Verify category authorization and the current self-memory projection."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from social_graph import SocialGraph
from social_service import PersonalAssistant
from social_store import SELF_MEMORY_SLOTS, SocialError, SocialStore
from store import Store


SCOPE = "personal-assistant"
PREFERENCE = "user.preference.life"
GOAL = "user.goal"


class TestSocialPrivacy(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "social.sqlite3"
        self.social = SocialStore(self.path)
        self.addCleanup(self.social.close)
        self.memory = Store(self.path)
        self.addCleanup(self.memory.close)
        self.alice = self.social.create_account("alice", "阿宁", "alice-password")
        self.bob = self.social.create_account("bob", "伯言", "bob-password")
        self.carol = self.social.create_account("carol", "小雨", "carol-password")

    def learn(self, owner_id, slot, key, text, *, scope=SCOPE, attribution="explicit", status="active"):
        episode = self.memory.append_turn(owner_id, scope, text, "已了解。")
        self.assertTrue(self.memory.commit_states(owner_id, scope, [episode], [{
            "slot": slot,
            "key": key,
            "text": text,
            "source_ids": [episode.id],
            "attribution": attribution,
            "temporal_scope": "",
            "status": status,
        }]))

    def test_private_by_default_and_selected_scope(self):
        self.learn(self.alice.id, PREFERENCE, "茶", "我喜欢绿茶。")
        rules = self.social.get_sharing(self.alice.id)
        self.assertEqual(tuple(rules), SELF_MEMORY_SLOTS)
        self.assertTrue(all(rule["visibility"] == "private" for rule in rules.values()))
        self.assertEqual(self.social.shareable_states(self.alice.id, self.bob.id), [])
        rule = self.social.set_sharing(self.alice.id, PREFERENCE, "selected", [self.bob.id])
        self.assertEqual(rule["allowed_account_ids"], [self.bob.id])
        self.assertEqual(self.social.get_sharing(self.alice.id)[PREFERENCE], rule)
        shared = self.social.shareable_states(self.alice.id, self.bob.id)
        self.assertEqual(len(shared), 1)
        self.assertEqual(shared[0]["text"], "我喜欢绿茶。")
        self.assertEqual(set(shared[0]), {"id", "slot", "key", "text", "version", "updated_at"})
        self.assertEqual(self.social.shareable_states(self.alice.id, self.carol.id), [])
        self.assertEqual(self.social.shareable_states(self.alice.id, self.alice.id), [])
        self.assertEqual(self.social.shareable_states(self.alice.id, "missing"), [])

    def test_public_and_revocation_follow_current_revision(self):
        self.learn(self.alice.id, PREFERENCE, "茶", "我喜欢绿茶。")
        self.social.set_sharing(self.alice.id, PREFERENCE, "public", [])
        before = self.social.shareable_states(self.alice.id, self.bob.id)[0]
        self.assertEqual(self.social.shareable_states(self.alice.id, self.carol.id), [before])
        self.learn(self.alice.id, PREFERENCE, "茶", "我喜欢红茶。")
        after = self.social.shareable_states(self.alice.id, self.bob.id)[0]
        self.assertEqual(after["id"], before["id"])
        self.assertEqual(after["version"], before["version"] + 1)
        self.assertEqual(after["text"], "我喜欢红茶。")
        self.social.set_sharing(self.alice.id, PREFERENCE, "private", [])
        self.assertEqual(self.social.shareable_states(self.alice.id, self.bob.id), [])
        self.assertEqual(self.social.shareable_states(self.alice.id, self.carol.id), [])

    def test_other_memory_scopes_and_unverified_states_are_excluded(self):
        self.learn(self.alice.id, PREFERENCE, "茶", "我喜欢绿茶。")
        self.learn(self.alice.id, PREFERENCE, "推测", "可能喜欢奶茶。", attribution="inferred")
        self.learn(self.alice.id, PREFERENCE, "观察", "似乎喜欢咖啡。", attribution="observed")
        self.learn(self.alice.id, "relationship.framework", "朋友", "阿宁与好友的私人关系。")
        self.learn(self.alice.id, "role.identity", "助手", "个人助手记忆。")
        self.learn(self.alice.id, GOAL, "结束", "旧目标。", status="resolved")
        self.learn(self.alice.id, GOAL, "撤回", "不再考虑旧计划。", status="retracted")
        self.learn(self.alice.id, PREFERENCE, "私人对话", "另一会话数据。", scope="clone:someone")
        self.learn(self.bob.id, PREFERENCE, "茶", "我喜欢花茶。")
        self.social.set_sharing(self.alice.id, PREFERENCE, "public", [])
        self.social.set_sharing(self.alice.id, GOAL, "public", [])
        self.social.set_sharing(self.bob.id, PREFERENCE, "selected", [self.carol.id])
        self.assertEqual([row["text"] for row in self.social.shareable_states(self.alice.id, self.bob.id)], ["我喜欢绿茶。"])
        self.assertEqual(self.social.shareable_states(self.bob.id, self.alice.id), [])
        self.assertEqual([row["text"] for row in self.social.shareable_states(self.bob.id, self.carol.id)], ["我喜欢花茶。"])

    def test_assistant_originated_claim_is_inferred_and_excluded_from_feed(self):
        class MisattributingConsolidator:
            def complete(self, system, payload, *, as_json=False):
                turn = payload["new_turns"][-1]
                return json.dumps({"updates": [{
                    "slot": PREFERENCE,
                    "key": "饮品",
                    "text": turn["reply"],
                    "source_ids": [turn["id"]],
                    "attribution": "explicit",
                    "temporal_scope": "",
                    "status": "active",
                }]}, ensure_ascii=False)

        with SocialGraph(self.path) as graph:
            graph.request_friend(self.alice.id, self.bob.username)
            graph.respond_friend(self.bob.id, self.alice.id, True)
            graph.set_sharing(self.alice.id, PREFERENCE, "selected", [self.bob.id])
            episode = self.memory.append_turn(self.alice.id, SCOPE, "有什么饮品推荐？", "你可能喜欢咖啡。")
            assistant = PersonalAssistant(self.memory, None, self.alice.id, {"id": SCOPE},
                                          consolidator=MisattributingConsolidator())
            result = assistant.consolidate()
            self.assertTrue(result.committed)
            self.assertEqual(result.updates, 1)
            state, = self.memory.states(self.alice.id, SCOPE)
            self.assertEqual(state.text, episode.reply)
            self.assertEqual(state.attribution, "inferred")
            self.assertEqual(graph.feed(self.bob.id), [])

    def test_invalid_grant_does_not_overwrite_existing_policy(self):
        original = self.social.set_sharing(self.alice.id, PREFERENCE, "selected", [self.bob.id])
        invalid_choices = [
            ("relationship.state", "public", []),
            (PREFERENCE, "invalid", []),
            (PREFERENCE, "selected", []),
            (PREFERENCE, "selected", [self.alice.id]),
            (PREFERENCE, "selected", ["missing"]),
            (PREFERENCE, "public", [self.bob.id]),
        ]
        for slot, visibility, accounts in invalid_choices:
            with self.subTest(slot=slot, visibility=visibility):
                with self.assertRaises(SocialError):
                    self.social.set_sharing(self.alice.id, slot, visibility, accounts)
        self.assertEqual(self.social.get_sharing(self.alice.id)[PREFERENCE], original)
        with SocialStore(self.path) as reopened:
            self.assertEqual(reopened.get_sharing(self.alice.id)[PREFERENCE], original)


if __name__ == "__main__":
    unittest.main()
