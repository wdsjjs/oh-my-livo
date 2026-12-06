"""Account isolation and session lifecycle tests using a temporary database."""

from contextlib import closing
from dataclasses import asdict
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from social_store import SESSION_TTL_SECONDS, SocialError, SocialStore


class TestSocialAccounts(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "social.sqlite3"
        self.store = SocialStore(self.path)
        self.addCleanup(self.store.close)

    def test_registration_authentication_and_identity(self):
        alice = self.store.create_account(" Alice ", " 林雨 ", "a-strong-password")
        self.assertEqual(alice.username, "alice")
        self.assertEqual(alice.display_name, "林雨")
        self.assertEqual(len(alice.id), 32)
        self.assertEqual(self.store.authenticate("ＡＬＩＣＥ", "a-strong-password"), alice)
        self.assertIsNone(self.store.authenticate("alice", "another-password"))
        self.assertIsNone(self.store.authenticate("nobody", "a-strong-password"))
        self.assertIsNone(self.store.authenticate("alice", "x"))
        self.assertEqual(set(asdict(alice)), {"id", "username", "display_name", "created_at"})
        self.assertEqual(self.store.get_account(alice.id), alice)
        self.assertEqual(self.store.list_account_ids(), [alice.id])

    def test_invalid_and_duplicate_registration(self):
        invalid = (
            ("ab", "林雨", "a-strong-password"),
            ("alice bob", "林雨", "a-strong-password"),
            ("alice", "", "a-strong-password"),
            ("alice", "line\nbreak", "a-strong-password"),
            ("alice", "林雨", "short"),
        )
        for username, display_name, password in invalid:
            with self.subTest(username=username, display_name=display_name):
                with self.assertRaises(SocialError):
                    self.store.create_account(username, display_name, password)
        self.store.create_account("Alice", "林雨", "a-strong-password")
        with self.assertRaises(SocialError):
            self.store.create_account("alice", "另一个人", "different-password")
        self.assertEqual(len(self.store.list_account_ids()), 1)

    def test_password_and_session_secrets_are_not_stored_in_plaintext(self):
        alice = self.store.create_account("alice", "林雨", "same-secret")
        bob = self.store.create_account("bob", "阿宁", "same-secret")
        session = self.store.create_session(alice.id)
        with closing(sqlite3.connect(self.path)) as db:
            rows = db.execute("SELECT password_hash, password_salt FROM social_accounts ORDER BY username").fetchall()
            self.assertNotEqual(rows[0][0], rows[1][0])
            self.assertNotEqual(rows[0][1], rows[1][1])
            self.assertNotIn(b"same-secret", (rows[0][0], rows[1][0]))
            stored_digest = db.execute("SELECT token_digest FROM social_sessions").fetchone()[0]
            self.assertNotEqual(session.encode(), stored_digest)
        self.assertNotEqual(alice.id, bob.id)

    def test_session_isolation_revoke_expiry_and_persistence(self):
        alice = self.store.create_account("alice", "林雨", "a-strong-password")
        bob = self.store.create_account("bob", "阿宁", "another-password")
        with patch("social_store.time.time", return_value=1000):
            token_a = self.store.create_session(alice.id)
            token_a2 = self.store.create_session(alice.id)
            token_b = self.store.create_session(bob.id)
            self.assertNotEqual(token_a, token_a2)
            self.assertEqual(self.store.session_account(token_a), alice)
            self.assertEqual(self.store.session_account(token_b), bob)
            self.assertIsNone(self.store.session_account("missing-token"))
            with SocialStore(self.path) as reopened:
                self.assertEqual(reopened.get_account(bob.id), bob)
                self.assertEqual(reopened.session_account(token_a2), alice)
                reopened.revoke_session(token_a)
            self.assertIsNone(self.store.session_account(token_a))
            self.assertEqual(self.store.session_account(token_a2), alice)
        with patch("social_store.time.time", return_value=1000 + SESSION_TTL_SECONDS):
            self.assertIsNone(self.store.session_account(token_b))
            self.assertIsNone(self.store.session_account(token_a2))
        with self.assertRaises(SocialError):
            self.store.create_session("missing-account")


if __name__ == "__main__":
    unittest.main()
