"""Verify clone access settings and directional visit visibility."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from social_graph import SocialGraph
from social_store import SocialError, SocialStore


class TestSocialVisits(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "social.sqlite3"
        self.social = SocialGraph(self.path)
        self.addCleanup(self.social.close)
        self.alice = self.social.create_account("alice", "阿宁", "alice-password")
        self.bob = self.social.create_account("bob", "伯言", "bob-password")
        self.carol = self.social.create_account("carol", "小雨", "carol-password")

    def connect(self, first, second):
        self.social.request_friend(first.id, second.username)
        self.social.respond_friend(second.id, first.id, True)

    def test_clone_access_is_private_until_owner_enables(self):
        self.assertFalse(self.social.clone_access(self.alice.id))
        self.assertFalse(self.social.clone_access(self.bob.id))
        self.assertTrue(self.social.set_clone_access(self.alice.id, True))
        with SocialStore(self.path) as reopened:
            self.assertTrue(reopened.clone_access(self.alice.id))
            self.assertFalse(reopened.clone_access(self.bob.id))
            self.assertFalse(reopened.set_clone_access(self.alice.id, False))
        self.assertFalse(self.social.clone_access(self.alice.id))
        with self.assertRaises(SocialError):
            self.social.set_clone_access(self.bob.id, 1)
        with self.assertRaises(SocialError):
            self.social.set_clone_access("missing", True)

    def test_only_accepted_friends_can_record_new_visits(self):
        with self.assertRaises(SocialError):
            self.social.record_visit(self.alice.id, self.bob.id)
        with self.assertRaises(SocialError):
            self.social.record_visit(self.alice.id, self.alice.id)
        with self.assertRaises(SocialError):
            self.social.record_visit(self.alice.id, "missing")
        self.social.request_friend(self.alice.id, self.bob.username)
        with self.assertRaises(SocialError):
            self.social.record_visit(self.alice.id, self.bob.id)
        self.social.respond_friend(self.bob.id, self.alice.id, True)
        self.social.record_visit(self.alice.id, self.bob.id)
        self.social.remove_friend(self.bob.id, self.alice.id)
        with self.assertRaises(SocialError):
            self.social.record_visit(self.alice.id, self.bob.id)
        self.assertEqual(self.social.visited(self.alice.id)[0]["count"], 1)

    def test_direction_count_persistence_and_participant_visibility(self):
        self.connect(self.alice, self.bob)
        self.connect(self.bob, self.carol)
        self.social.record_visit(self.alice.id, self.bob.id)
        initial_visit = self.social.visited(self.alice.id)[0]
        self.social.record_visit(self.alice.id, self.bob.id)
        self.social.record_visit(self.bob.id, self.alice.id)
        self.social.record_visit(self.bob.id, self.carol.id)
        with SocialStore(self.path) as reopened:
            alice_visits = {(row["id"], row["direction"]): row for row in reopened.visited(self.alice.id)}
            self.assertEqual(set(alice_visits), {(self.bob.id, "outgoing"), (self.bob.id, "incoming")})
            self.assertEqual(alice_visits[(self.bob.id, "outgoing")]["count"], 2)
            self.assertEqual(alice_visits[(self.bob.id, "incoming")]["count"], 1)
            self.assertGreaterEqual(alice_visits[(self.bob.id, "outgoing")]["last_visit_at"], initial_visit["last_visit_at"])
            self.assertEqual(set(alice_visits[(self.bob.id, "outgoing")]), {
                "id", "username", "display_name", "direction", "count", "last_visit_at",
            })
            carol_visits = reopened.visited(self.carol.id)
            self.assertEqual(len(carol_visits), 1)
            self.assertEqual((carol_visits[0]["id"], carol_visits[0]["direction"]), (self.bob.id, "incoming"))
            with self.assertRaises(SocialError):
                reopened.visited("missing")


if __name__ == "__main__":
    unittest.main()
