"""Persistent accounts and sessions for the social application."""

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import hmac
from pathlib import Path
import secrets
import sqlite3
import time
import unicodedata
from uuid import uuid4

from memory_schema import SLOTS


PASSWORD_ITERATIONS = 600_000
SESSION_TTL_SECONDS = 30 * 24 * 60 * 60
SELF_MEMORY_SLOTS = tuple(slot for slot in SLOTS if slot.startswith("user."))
SHARING_VISIBILITIES = frozenset({"public", "selected", "private"})


class SocialError(ValueError):
    """An invalid operation or invalid user input."""


@dataclass(frozen=True)
class Account:
    id: str
    username: str
    display_name: str
    created_at: str


def normalize_username(username: str) -> str:
    if not isinstance(username, str):
        raise SocialError("用户名格式无效。")
    value = unicodedata.normalize("NFKC", username.strip()).casefold()
    if not 3 <= len(value) <= 32 or not value[0].isalnum() or any(
        not (char.isalnum() or char in "_.-") for char in value
    ):
        raise SocialError("用户名需为 3–32 个字符，允许字母、数字、下划线、点和连字符。")
    return value


def normalize_display_name(display_name: str) -> str:
    if not isinstance(display_name, str):
        raise SocialError("昵称格式无效。")
    value = display_name.strip()
    if not 1 <= len(value) <= 60 or any(unicodedata.category(char).startswith("C") for char in value):
        raise SocialError("昵称需为 1–60 个有效字符。")
    return value


def password_bytes(password: str) -> bytes:
    if not isinstance(password, str) or not 8 <= len(password) <= 256:
        raise SocialError("密码长度需为 8–256 个字符。")
    try:
        return password.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise SocialError("密码包含无效字符。") from exc


def password_hash(password: bytes, salt: bytes, iterations: int) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", password, salt, iterations)


def session_digest(token: str) -> bytes | None:
    if not isinstance(token, str) or not token or len(token) > 128:
        return None
    try:
        return hashlib.sha256(token.encode("ascii")).digest()
    except UnicodeEncodeError:
        return None


class SocialStore:
    def __init__(self, path: str | Path):
        self._db = sqlite3.connect(path, timeout=10)
        self._db.row_factory = sqlite3.Row
        try:
            self._db.execute("PRAGMA foreign_keys = ON")
            self._db.executescript(
                """
                CREATE TABLE IF NOT EXISTS social_accounts (
                    id TEXT PRIMARY KEY NOT NULL,
                    username TEXT NOT NULL UNIQUE,
                    display_name TEXT NOT NULL,
                    password_salt BLOB NOT NULL,
                    password_hash BLOB NOT NULL,
                    password_iterations INTEGER NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS social_sessions (
                    token_digest BLOB PRIMARY KEY NOT NULL,
                    account_id TEXT NOT NULL REFERENCES social_accounts(id) ON DELETE CASCADE,
                    expires_at INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS social_sessions_expires_at
                    ON social_sessions(expires_at);
                CREATE TABLE IF NOT EXISTS social_sharing (
                    owner_id TEXT NOT NULL REFERENCES social_accounts(id) ON DELETE CASCADE,
                    slot TEXT NOT NULL,
                    visibility TEXT NOT NULL CHECK (visibility IN ('public', 'selected', 'private')),
                    PRIMARY KEY (owner_id, slot)
                );
                CREATE TABLE IF NOT EXISTS social_sharing_allow (
                    owner_id TEXT NOT NULL,
                    slot TEXT NOT NULL,
                    viewer_id TEXT NOT NULL REFERENCES social_accounts(id) ON DELETE CASCADE,
                    CHECK (owner_id != viewer_id),
                    PRIMARY KEY (owner_id, slot, viewer_id),
                    FOREIGN KEY (owner_id, slot) REFERENCES social_sharing(owner_id, slot) ON DELETE CASCADE
                );
                CREATE TABLE IF NOT EXISTS social_clone_settings (
                    owner_id TEXT PRIMARY KEY NOT NULL REFERENCES social_accounts(id) ON DELETE CASCADE,
                    enabled INTEGER NOT NULL CHECK (enabled IN (0, 1))
                );
                CREATE TABLE IF NOT EXISTS social_visits (
                    visitor_id TEXT NOT NULL REFERENCES social_accounts(id) ON DELETE CASCADE,
                    owner_id TEXT NOT NULL REFERENCES social_accounts(id) ON DELETE CASCADE,
                    visit_count INTEGER NOT NULL CHECK (visit_count > 0),
                    last_visit_at TEXT NOT NULL,
                    PRIMARY KEY (visitor_id, owner_id),
                    CHECK (visitor_id != owner_id)
                );
                CREATE INDEX IF NOT EXISTS social_visits_owner ON social_visits(owner_id);
                """
            )
        except Exception:
            self._db.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        self.close()

    def close(self):
        self._db.close()

    @staticmethod
    def _account(row: sqlite3.Row | None) -> Account | None:
        if row is None:
            return None
        return Account(row["id"], row["username"], row["display_name"], row["created_at"])

    def create_account(self, username: str, display_name: str, password: str) -> Account:
        username = normalize_username(username)
        display_name = normalize_display_name(display_name)
        encoded_password = password_bytes(password)
        account = Account(uuid4().hex, username, display_name, datetime.now(timezone.utc).isoformat())
        salt = secrets.token_bytes(16)
        digest = password_hash(encoded_password, salt, PASSWORD_ITERATIONS)
        try:
            with self._db:
                self._db.execute(
                    """INSERT INTO social_accounts (
                       id, username, display_name, password_salt, password_hash, password_iterations, created_at
                       ) VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (account.id, account.username, account.display_name, salt, digest,
                     PASSWORD_ITERATIONS, account.created_at),
                )
        except sqlite3.IntegrityError as exc:
            if self._db.execute("SELECT 1 FROM social_accounts WHERE username = ?", (username,)).fetchone():
                raise SocialError("该用户名已注册。") from exc
            raise
        return account

    def authenticate(self, username: str, password: str) -> Account | None:
        try:
            username = normalize_username(username)
            encoded_password = password_bytes(password)
        except SocialError:
            return None
        row = self._db.execute(
            """SELECT id, username, display_name, created_at, password_salt, password_hash, password_iterations
               FROM social_accounts WHERE username = ?""",
            (username,),
        ).fetchone()
        if row is None:
            # Perform the same derivation even when the account does not exist.
            hmac.compare_digest(password_hash(encoded_password, b"\x00" * 16, PASSWORD_ITERATIONS), b"\x00" * 32)
            return None
        digest = password_hash(encoded_password, row["password_salt"], row["password_iterations"])
        if not hmac.compare_digest(digest, row["password_hash"]):
            return None
        return self._account(row)

    def get_account(self, account_id: str) -> Account | None:
        return self._account(self._db.execute(
            "SELECT id, username, display_name, created_at FROM social_accounts WHERE id = ?",
            (account_id,),
        ).fetchone())

    def list_account_ids(self) -> list[str]:
        return [row["id"] for row in self._db.execute("SELECT id FROM social_accounts ORDER BY created_at, id")]

    def create_session(self, account_id: str) -> str:
        if self.get_account(account_id) is None:
            raise SocialError("账户不存在。")
        token = secrets.token_urlsafe(32)
        digest = session_digest(token)
        now = int(time.time())
        with self._db:
            self._db.execute("DELETE FROM social_sessions WHERE expires_at <= ?", (now,))
            self._db.execute(
                "INSERT INTO social_sessions(token_digest, account_id, expires_at) VALUES (?, ?, ?)",
                (digest, account_id, now + SESSION_TTL_SECONDS),
            )
        return token

    def session_account(self, token: str) -> Account | None:
        digest = session_digest(token)
        if digest is None:
            return None
        return self._account(self._db.execute(
            """SELECT a.id, a.username, a.display_name, a.created_at
               FROM social_sessions s JOIN social_accounts a ON a.id = s.account_id
               WHERE s.token_digest = ? AND s.expires_at > ?""",
            (digest, int(time.time())),
        ).fetchone())

    def revoke_session(self, token: str):
        digest = session_digest(token)
        if digest is not None:
            with self._db:
                self._db.execute("DELETE FROM social_sessions WHERE token_digest = ?", (digest,))

    def get_sharing(self, owner_id: str) -> dict[str, dict]:
        """Return the owner's category rules, treating all unset rules as private."""
        if self.get_account(owner_id) is None:
            raise SocialError("账户不存在。")
        rules = {
            slot: {"slot": slot, "visibility": "private", "allowed_account_ids": []}
            for slot in SELF_MEMORY_SLOTS
        }
        rows = self._db.execute(
            """SELECT s.slot, s.visibility, a.viewer_id
               FROM social_sharing s LEFT JOIN social_sharing_allow a
                 ON s.owner_id = a.owner_id AND s.slot = a.slot
               WHERE s.owner_id = ? ORDER BY s.slot, a.viewer_id""",
            (owner_id,),
        )
        for row in rows:
            rule = rules.get(row["slot"])
            if rule is None:
                continue
            rule["visibility"] = row["visibility"]
            if row["visibility"] == "selected" and row["viewer_id"] is not None:
                rule["allowed_account_ids"].append(row["viewer_id"])
        return rules

    def set_sharing(
        self, owner_id: str, slot: str, visibility: str, allowed_account_ids: list[str]
    ) -> dict:
        """Replace a category's sharing rule and allowed viewers in a single transaction."""
        if slot not in SELF_MEMORY_SLOTS:
            raise SocialError("仅自我记忆分类可以授权共享。")
        if not isinstance(visibility, str) or visibility not in SHARING_VISIBILITIES:
            raise SocialError("可见范围无效。")
        if not isinstance(allowed_account_ids, list) or any(
            not isinstance(account_id, str) or not account_id or account_id == owner_id
            for account_id in allowed_account_ids
        ):
            raise SocialError("指定对象名单无效。")
        allowed = sorted(set(allowed_account_ids))
        if visibility == "selected" and not allowed:
            raise SocialError("请至少选择一个授权对象。")
        if visibility != "selected" and allowed:
            raise SocialError("仅指定对象可见时可以设置授权名单。")

        with self._db:
            self._db.execute("BEGIN IMMEDIATE")
            if self.get_account(owner_id) is None:
                raise SocialError("账户不存在。")
            for account_id in allowed:
                if self.get_account(account_id) is None:
                    raise SocialError("指定授权对象不存在。")
            self._db.execute(
                """INSERT INTO social_sharing (owner_id, slot, visibility) VALUES (?, ?, ?)
                   ON CONFLICT (owner_id, slot) DO UPDATE SET visibility = excluded.visibility""",
                (owner_id, slot, visibility),
            )
            self._db.execute("DELETE FROM social_sharing_allow WHERE owner_id = ? AND slot = ?", (owner_id, slot))
            self._db.executemany(
                "INSERT INTO social_sharing_allow (owner_id, slot, viewer_id) VALUES (?, ?, ?)",
                ((owner_id, slot, account_id) for account_id in allowed),
            )
        return {"slot": slot, "visibility": visibility, "allowed_account_ids": allowed}

    def shareable_states(self, owner_id: str, viewer_id: str) -> list[dict]:
        """Return a visitor's authorized projection of the owner's current self memory."""
        if owner_id == viewer_id or self.get_account(viewer_id) is None:
            return []
        if self._db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'state_entries'").fetchone() is None:
            # A new account database may not have received its first assistant turn yet.
            return []
        rows = self._db.execute(
            """SELECT e.id, e.slot, e.key, r.text, r.version, p.created_at AS updated_at
               FROM state_entries AS e
               JOIN social_sharing AS s ON s.owner_id = e.user_id AND s.slot = e.slot
               JOIN state_revisions AS r ON r.entry_id = e.id AND r.version = (
                   SELECT MAX(version) FROM state_revisions WHERE entry_id = e.id
               )
               JOIN episodes AS p ON p.id = r.updated_through
                   AND p.user_id = e.user_id AND p.character_id = e.character_id
               WHERE e.user_id = ? AND e.character_id = 'personal-assistant'
                   AND r.status = 'active' AND r.attribution = 'explicit'
                   AND (s.visibility = 'public' OR (
                       s.visibility = 'selected' AND EXISTS (
                           SELECT 1 FROM social_sharing_allow a
                           WHERE a.owner_id = s.owner_id AND a.slot = s.slot AND a.viewer_id = ?
                       )
                   ))
               ORDER BY r.updated_through DESC, e.id DESC""",
            (owner_id, viewer_id),
        )
        return [dict(row) for row in rows if row["slot"] in SELF_MEMORY_SLOTS]

    def clone_access(self, owner_id: str) -> bool:
        """Read the owner's opt-in to digital clone conversations."""
        row = self._db.execute("SELECT enabled FROM social_clone_settings WHERE owner_id = ?", (owner_id,)).fetchone()
        return bool(row["enabled"]) if row is not None else False

    def set_clone_access(self, owner_id: str, enabled: bool) -> bool:
        if type(enabled) is not bool:
            raise SocialError("分身聊天设置需为开启或关闭。")
        with self._db:
            if self.get_account(owner_id) is None:
                raise SocialError("账户不存在。")
            self._db.execute(
                """INSERT INTO social_clone_settings (owner_id, enabled) VALUES (?, ?)
                   ON CONFLICT (owner_id) DO UPDATE SET enabled = excluded.enabled""",
                (owner_id, int(enabled)),
            )
        return enabled

    def record_visit(self, visitor_id: str, owner_id: str):
        """Record an accepted friend's visit to an account as a directed edge."""
        if visitor_id == owner_id:
            raise SocialError("不能记录对自己的分身访问。")
        with self._db:
            self._db.execute("BEGIN IMMEDIATE")
            if self.get_account(visitor_id) is None or self.get_account(owner_id) is None:
                raise SocialError("账户不存在。")
            has_friendships = self._db.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'social_friendships'"
            ).fetchone()
            low, high = sorted((visitor_id, owner_id))
            friendship = self._db.execute(
                """SELECT 1 FROM social_friendships
                   WHERE account_low = ? AND account_high = ? AND status = 'accepted'""",
                (low, high),
            ).fetchone() if has_friendships else None
            if friendship is None:
                raise SocialError("仅已互相添加的好友可进行分身访问。")
            now = datetime.now(timezone.utc).isoformat()
            self._db.execute(
                """INSERT INTO social_visits (visitor_id, owner_id, visit_count, last_visit_at)
                   VALUES (?, ?, 1, ?)
                   ON CONFLICT (visitor_id, owner_id) DO UPDATE SET
                       visit_count = social_visits.visit_count + 1,
                       last_visit_at = excluded.last_visit_at""",
                (visitor_id, owner_id, now),
            )

    def visited(self, account_id: str) -> list[dict]:
        """List the directed visits in which this user is a participant."""
        if self.get_account(account_id) is None:
            raise SocialError("账户不存在。")
        rows = self._db.execute(
            """SELECT a.id, a.username, a.display_name,
                   CASE WHEN v.visitor_id = ? THEN 'outgoing' ELSE 'incoming' END AS direction,
                   v.visit_count AS count, v.last_visit_at
               FROM social_visits v
               JOIN social_accounts a ON a.id = CASE
                   WHEN v.visitor_id = ? THEN v.owner_id ELSE v.visitor_id END
               WHERE v.visitor_id = ? OR v.owner_id = ?
               ORDER BY v.last_visit_at DESC, a.id, direction""",
            (account_id, account_id, account_id, account_id),
        )
        return [dict(row) for row in rows]
