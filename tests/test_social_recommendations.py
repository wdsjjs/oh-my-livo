"""Verify opt-in recommendations and the private friendship graph boundary."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from social_graph import SocialGraph
from social_store import SocialError


class TestSocialRecommendations(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "social.sqlite3"
        self.graph = SocialGraph(self.path)
        self.addCleanup(self.graph.close)

    def account(self, username, display_name=None):
        return self.graph.create_account(username, display_name or username, "test-password")

    def connect(self, first, second):
        self.graph.request_friend(first.id, second.username)
        self.graph.respond_friend(second.id, first.id, True)

    def recommended_ids(self, viewer, limit=12):
        return [item["id"] for item in self.graph.recommendations(viewer.id, limit)]

    def test_opt_in_default_persistence_and_revocation(self):
        alice = self.account("alice")
        bob = self.account("bob", "阿宁")
        self.assertFalse(self.graph.get_discoverability(bob.id))
        self.assertEqual(self.recommended_ids(alice), [])

        self.assertTrue(self.graph.set_discoverability(bob.id, True))
        self.assertEqual(self.graph.recommendations(alice.id), [{
            "id": bob.id, "username": "bob", "display_name": "阿宁",
        }])
        with SocialGraph(self.path) as reopened:
            self.assertTrue(reopened.get_discoverability(bob.id))
            self.assertEqual(reopened.recommendations(alice.id), self.graph.recommendations(alice.id))
            self.assertFalse(reopened.set_discoverability(bob.id, False))
        self.assertFalse(self.graph.get_discoverability(bob.id))
        self.assertEqual(self.recommended_ids(alice), [])

        # Discovery opt-in does not change the existing exact-username request path.
        request = self.graph.request_friend(alice.id, bob.username)
        self.assertEqual(request["account"]["id"], bob.id)

    def test_rank_by_accepted_mutuals_without_returning_graph_details(self):
        viewer = self.account("viewer")
        first = self.account("first")
        second = self.account("second")
        most = self.account("zeta")
        some = self.account("middle")
        fallback = self.account("alpha")
        tied = self.account("beta")

        self.connect(viewer, first)
        self.connect(second, viewer)
        self.connect(first, most)
        self.connect(most, second)
        self.connect(some, second)
        # Pending edges must not create a mutual friend score.
        self.graph.request_friend(first.id, fallback.username)
        for account in (most, some, fallback, tied):
            self.graph.set_discoverability(account.id, True)

        results = self.graph.recommendations(viewer.id)
        self.assertEqual([item["id"] for item in results], [
            most.id, some.id, fallback.id, tied.id,
        ])
        self.assertTrue(all(set(item) == {"id", "username", "display_name"} for item in results))
        self.assertEqual(self.recommended_ids(viewer, 2), [most.id, some.id])
        self.assertEqual(self.recommended_ids(viewer, 0), [])
        # Only the viewer's own accepted edges are available to the friendship list.
        self.assertEqual(
            {item["id"] for item in self.graph.friends(viewer.id)["friends"]},
            {first.id, second.id},
        )

    def test_exclude_self_current_neighbors_and_incoming_outgoing_requests(self):
        viewer = self.account("viewer")
        friend = self.account("friend")
        incoming = self.account("incoming")
        outgoing = self.account("outgoing")
        visible = self.account("visible")
        hidden = self.account("hidden")

        for account in (viewer, friend, incoming, outgoing, visible):
            self.graph.set_discoverability(account.id, True)
        self.connect(viewer, friend)
        self.graph.request_friend(incoming.id, viewer.username)
        self.graph.request_friend(viewer.id, outgoing.username)
        # A direct opt-in candidate without a friendship is eligible.
        self.assertEqual(self.recommended_ids(viewer), [visible.id])
        # Another viewer gets its own scope; no private graph fields are returned.
        self.assertEqual(self.recommended_ids(hidden), [
            friend.id, incoming.id, outgoing.id, viewer.id, visible.id,
        ])
        self.assertEqual(self.graph.friends(hidden.id),
                         {"friends": [], "incoming": [], "outgoing": []})
        self.assertEqual(self.graph.visited(hidden.id), [])

    def test_missing_accounts_and_invalid_arguments(self):
        viewer = self.account("viewer")
        with self.assertRaises(SocialError):
            self.graph.get_discoverability("missing")
        with self.assertRaises(SocialError):
            self.graph.set_discoverability("missing", True)
        with self.assertRaises(SocialError):
            self.graph.set_discoverability(viewer.id, 1)
        with self.assertRaises(SocialError):
            self.graph.recommendations("missing")
        with self.assertRaises(SocialError):
            self.graph.recommendations(viewer.id, -1)
        self.assertFalse(self.graph.get_discoverability(viewer.id))


if __name__ == "__main__":
    unittest.main()
