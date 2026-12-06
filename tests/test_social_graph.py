"""Verify persistent friendship and authorized feed projections."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from social_graph import SocialGraph
from social_store import SocialError
from store import Store


class TestSocialGraph(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "social.sqlite3"
        self.graph = SocialGraph(self.path)
        self.addCleanup(self.graph.close)
        self.alice = self.graph.create_account("alice", "林雨", "a-strong-password")
        self.bob = self.graph.create_account("bob", "阿宁", "b-strong-password")
        self.charles = self.graph.create_account("charles", "夏屿", "c-strong-password")

    def connect(self, first, second):
        self.assertEqual(self.graph.request_friend(first.id, second.username)["status"], "outgoing")
        self.assertEqual(self.graph.respond_friend(second.id, first.id, True)["status"], "accepted")

    def add_memory(self, account, slot, key, content, *, attribution="explicit",
                   status="active", character_id="personal-assistant"):
        with Store(self.path) as memory:
            episode = memory.append_turn(account.id, character_id, content, "听起来不错。")
            batch = memory.pending_states(account.id, character_id)
            memory.commit_states(account.id, character_id, batch, [{
                "slot": slot,
                "key": key,
                "text": content,
                "source_ids": [episode.id],
                "attribution": attribution,
                "temporal_scope": "",
                "status": status,
            }])

    def test_friend_request_lifecycle_and_isolation(self):
        request = self.graph.request_friend(self.alice.id, " ＢＯＢ ")
        self.assertEqual(request["status"], "outgoing")
        self.assertEqual(request["account"]["id"], self.bob.id)
        self.assertEqual(self.graph.request_friend(self.alice.id, "bob"), request)
        self.assertEqual(self.graph.request_friend(self.bob.id, "alice")["status"], "incoming")
        self.assertFalse(self.graph.are_friends(self.alice.id, self.bob.id))
        self.assertEqual(self.graph.friends(self.alice.id)["outgoing"], [request["account"]])
        self.assertEqual(len(self.graph.friends(self.bob.id)["incoming"]), 1)
        self.assertEqual(self.graph.friends(self.charles.id), {"friends": [], "incoming": [], "outgoing": []})
        with self.assertRaises(SocialError):
            self.graph.respond_friend(self.alice.id, self.bob.id, True)
        with self.assertRaises(SocialError):
            self.graph.respond_friend(self.charles.id, self.alice.id, True)

        with SocialGraph(self.path) as reopened:
            self.assertEqual(reopened.respond_friend(self.bob.id, self.alice.id, True)["status"], "accepted")
            self.assertTrue(reopened.are_friends(self.alice.id, self.bob.id))
            self.assertTrue(reopened.are_friends(self.bob.id, self.alice.id))
            self.assertEqual(reopened.friends(self.alice.id)["friends"], [request["account"]])
            self.assertEqual(reopened.friends(self.alice.id)["outgoing"], [])
        self.assertEqual(self.graph.request_friend(self.alice.id, self.bob.username)["status"], "accepted")
        self.assertEqual(self.graph.remove_friend(self.bob.id, self.alice.id)["status"], "removed")
        self.assertFalse(self.graph.are_friends(self.alice.id, self.bob.id))

    def test_request_rejection_cancel_and_validation(self):
        with self.assertRaises(SocialError):
            self.graph.request_friend(self.alice.id, self.alice.username)
        with self.assertRaises(SocialError):
            self.graph.request_friend(self.alice.id, "nonexistent")
        self.graph.request_friend(self.alice.id, self.bob.username)
        with self.assertRaises(SocialError):
            self.graph.remove_friend(self.bob.id, self.alice.id)
        self.assertEqual(self.graph.respond_friend(self.bob.id, self.alice.id, False)["status"], "rejected")
        self.assertEqual(self.graph.friends(self.bob.id)["incoming"], [])
        self.graph.request_friend(self.alice.id, self.bob.username)
        self.assertEqual(self.graph.remove_friend(self.alice.id, self.bob.id)["status"], "removed")
        self.assertEqual(self.graph.friends(self.alice.id)["outgoing"], [])

    def test_feed_friend_and_sharing_boundaries(self):
        first_slot = "user.preference.life"
        second_slot = "user.goal"
        self.add_memory(self.alice, first_slot, "摄影", "最近喜欢胶片摄影。")
        self.add_memory(self.alice, second_slot, "工作", "正在申请新工作。")
        self.add_memory(self.alice, "relationship.state", "关系", "其他人的私密关系。")
        self.add_memory(self.alice, first_slot, "推测", "可能喜欢户外活动。", attribution="inferred")
        self.add_memory(self.alice, first_slot, "别的聊伴", "来自分身的互动记忆。", character_id="clone:bob")
        self.graph.set_sharing(self.alice.id, first_slot, "public", [])
        self.graph.set_sharing(self.alice.id, second_slot, "selected", [self.bob.id])
        self.assertEqual(self.graph.feed(self.bob.id), [])
        self.assertEqual(self.graph.feed(self.charles.id), [])

        self.connect(self.alice, self.bob)
        self.connect(self.alice, self.charles)
        feed_bob = self.graph.feed(self.bob.id)
        self.assertEqual([item["key"] for item in feed_bob], ["工作", "摄影"])
        self.assertEqual(set(feed_bob[0]), {
            "id", "author", "slot", "key", "text", "version", "created_at",
        })
        self.assertEqual(set(feed_bob[0]["author"]), {"id", "username", "display_name"})
        self.assertEqual(feed_bob[0]["author"]["id"], self.alice.id)
        self.assertEqual([item["key"] for item in self.graph.feed(self.charles.id)], ["摄影"])
        self.assertEqual(self.graph.feed(self.alice.id), [])

        self.graph.set_sharing(self.alice.id, first_slot, "private", [])
        self.assertEqual([item["key"] for item in self.graph.feed(self.bob.id)], ["工作"])
        self.assertEqual(self.graph.feed(self.charles.id), [])
        self.graph.remove_friend(self.alice.id, self.bob.id)
        self.assertEqual(self.graph.feed(self.bob.id), [])

    def test_feed_current_revision_and_stable_identity(self):
        slot = "user.goal"
        self.connect(self.alice, self.bob)
        self.graph.set_sharing(self.alice.id, slot, "public", [])
        self.add_memory(self.alice, slot, "摄影", "计划学习摄影。")
        first = self.graph.feed(self.bob.id)[0]
        self.assertEqual(self.graph.feed(self.bob.id), [first])

        self.add_memory(self.alice, slot, "摄影", "计划学习街头摄影。")
        second = self.graph.feed(self.bob.id)[0]
        self.assertEqual(second["version"], first["version"] + 1)
        self.assertNotEqual(second["id"], first["id"])
        self.assertEqual(second["text"], "计划学习街头摄影。")
        with SocialGraph(self.path) as reopened:
            self.assertEqual(reopened.feed(self.bob.id), [second])

        self.add_memory(self.alice, slot, "摄影", "撤回摄影计划。", status="retracted")
        self.assertEqual(self.graph.feed(self.bob.id), [])


if __name__ == "__main__":
    unittest.main()
