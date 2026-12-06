"""Friendship lifecycle, opt-in recommendations and authorized self-memory feeds."""

from datetime import datetime, timezone
from pathlib import Path

from social_store import Account, SocialError, SocialStore, normalize_username


def public_account(account: Account) -> dict:
    return {
        "id": account.id,
        "username": account.username,
        "display_name": account.display_name,
    }


class SocialGraph(SocialStore):
    def __init__(self, path: str | Path):
        super().__init__(path)
        try:
            self._db.executescript(
                """
                CREATE TABLE IF NOT EXISTS social_friendships (
                    account_low TEXT NOT NULL REFERENCES social_accounts(id) ON DELETE CASCADE,
                    account_high TEXT NOT NULL REFERENCES social_accounts(id) ON DELETE CASCADE,
                    requester_id TEXT NOT NULL REFERENCES social_accounts(id) ON DELETE CASCADE,
                    status TEXT NOT NULL CHECK (status IN ('pending', 'accepted')),
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (account_low, account_high),
                    CHECK (account_low < account_high),
                    CHECK (requester_id IN (account_low, account_high))
                );
                CREATE INDEX IF NOT EXISTS social_friendships_high
                    ON social_friendships(account_high);
                CREATE TABLE IF NOT EXISTS social_discovery_settings (
                    account_id TEXT PRIMARY KEY NOT NULL REFERENCES social_accounts(id) ON DELETE CASCADE,
                    enabled INTEGER NOT NULL CHECK (enabled IN (0, 1))
                );
                """
            )
        except Exception:
            self.close()
            raise

    def _require_account(self, account_id: str) -> Account:
        account = self.get_account(account_id)
        if account is None:
            raise SocialError("账户不存在。")
        return account

    def _friendship(self, first_id: str, second_id: str):
        low, high = sorted((first_id, second_id))
        return self._db.execute(
            """SELECT status, requester_id FROM social_friendships
               WHERE account_low = ? AND account_high = ?""",
            (low, high),
        ).fetchone()

    def request_friend(self, requester_id: str, username: str) -> dict:
        username = normalize_username(username)
        with self._db:
            self._db.execute("BEGIN IMMEDIATE")
            self._require_account(requester_id)
            target = self._account(self._db.execute(
                """SELECT id, username, display_name, created_at
                   FROM social_accounts WHERE username = ?""",
                (username,),
            ).fetchone())
            if target is None:
                raise SocialError("找不到该用户。")
            if target.id == requester_id:
                raise SocialError("不能添加自己为好友。")
            existing = self._friendship(requester_id, target.id)
            if existing is None:
                low, high = sorted((requester_id, target.id))
                now = datetime.now(timezone.utc).isoformat()
                self._db.execute(
                    """INSERT INTO social_friendships
                       (account_low, account_high, requester_id, status, created_at, updated_at)
                       VALUES (?, ?, ?, 'pending', ?, ?)""",
                    (low, high, requester_id, now, now),
                )
                status = "outgoing"
            elif existing["status"] == "accepted":
                status = "accepted"
            else:
                status = "outgoing" if existing["requester_id"] == requester_id else "incoming"
        return {"account": public_account(target), "status": status}

    def respond_friend(self, account_id: str, requester_id: str, accept: bool) -> dict:
        if type(accept) is not bool:
            raise SocialError("请选择接受或拒绝。")
        with self._db:
            self._db.execute("BEGIN IMMEDIATE")
            self._require_account(account_id)
            requester = self._require_account(requester_id)
            existing = self._friendship(account_id, requester_id)
            if account_id == requester_id or existing is None or existing["requester_id"] != requester_id:
                raise SocialError("未找到发给你的好友请求。")
            if existing["status"] == "accepted":
                if not accept:
                    raise SocialError("好友请求已经接受，请使用移除好友。")
                status = "accepted"
            else:
                low, high = sorted((account_id, requester_id))
                if accept:
                    self._db.execute(
                        """UPDATE social_friendships SET status = 'accepted', updated_at = ?
                           WHERE account_low = ? AND account_high = ?""",
                        (datetime.now(timezone.utc).isoformat(), low, high),
                    )
                    status = "accepted"
                else:
                    self._db.execute(
                        """DELETE FROM social_friendships WHERE account_low = ? AND account_high = ?""",
                        (low, high),
                    )
                    status = "rejected"
        return {"account": public_account(requester), "status": status}

    def remove_friend(self, account_id: str, other_id: str) -> dict:
        with self._db:
            self._db.execute("BEGIN IMMEDIATE")
            self._require_account(account_id)
            other = self._require_account(other_id)
            existing = self._friendship(account_id, other_id)
            if account_id == other_id or existing is None:
                raise SocialError("未找到好友关系。")
            if existing["status"] == "pending" and existing["requester_id"] != account_id:
                raise SocialError("请通过好友请求接受或拒绝操作处理。")
            low, high = sorted((account_id, other_id))
            self._db.execute(
                """DELETE FROM social_friendships WHERE account_low = ? AND account_high = ?""",
                (low, high),
            )
        return {"account": public_account(other), "status": "removed"}

    def are_friends(self, first_id: str, second_id: str) -> bool:
        if first_id == second_id:
            return False
        row = self._friendship(first_id, second_id)
        return row is not None and row["status"] == "accepted"

    def friends(self, account_id: str) -> dict:
        self._require_account(account_id)
        result = {"friends": [], "incoming": [], "outgoing": []}
        rows = self._db.execute(
            """SELECT a.id, a.username, a.display_name, a.created_at, f.status, f.requester_id
               FROM social_friendships f
               JOIN social_accounts a ON a.id = CASE
                   WHEN f.account_low = ? THEN f.account_high ELSE f.account_low END
               WHERE f.account_low = ? OR f.account_high = ?
               ORDER BY f.updated_at DESC, a.id""",
            (account_id, account_id, account_id),
        )
        for row in rows:
            if row["status"] == "accepted":
                bucket = "friends"
            else:
                bucket = "outgoing" if row["requester_id"] == account_id else "incoming"
            result[bucket].append(public_account(self._account(row)))
        return result

    def get_discoverability(self, account_id: str) -> bool:
        self._require_account(account_id)
        row = self._db.execute(
            "SELECT enabled FROM social_discovery_settings WHERE account_id = ?",
            (account_id,),
        ).fetchone()
        return bool(row["enabled"]) if row is not None else False

    def set_discoverability(self, account_id: str, enabled: bool) -> bool:
        if type(enabled) is not bool:
            raise SocialError("发现设置需为开启或关闭。")
        with self._db:
            self._db.execute("BEGIN IMMEDIATE")
            self._require_account(account_id)
            self._db.execute(
                """INSERT INTO social_discovery_settings (account_id, enabled) VALUES (?, ?)
                   ON CONFLICT (account_id) DO UPDATE SET enabled = excluded.enabled""",
                (account_id, int(enabled)),
            )
        return enabled

    def recommendations(self, account_id: str, limit: int = 12) -> list[dict]:
        """Rank discoverable accounts using accepted edges, returning identities only."""
        if type(limit) is not int or limit < 0:
            raise SocialError("推荐人数需为非负整数。")
        self._require_account(account_id)
        rows = self._db.execute(
            """WITH own_friends(id) AS (
                   SELECT account_high FROM social_friendships
                   WHERE account_low = :viewer AND status = 'accepted'
                   UNION ALL
                   SELECT account_low FROM social_friendships
                   WHERE account_high = :viewer AND status = 'accepted'
               ), two_hop(id) AS (
                   SELECT f.account_high FROM own_friends o
                   JOIN social_friendships f ON f.account_low = o.id AND f.status = 'accepted'
                   UNION ALL
                   SELECT f.account_low FROM own_friends o
                   JOIN social_friendships f ON f.account_high = o.id AND f.status = 'accepted'
               ), mutual(id, score) AS (
                   SELECT id, COUNT(*) FROM two_hop GROUP BY id
               )
               SELECT a.id, a.username, a.display_name
               FROM social_discovery_settings d
               JOIN social_accounts a ON a.id = d.account_id
               LEFT JOIN mutual m ON m.id = a.id
               WHERE d.enabled = 1 AND a.id != :viewer
                 AND NOT EXISTS (
                     SELECT 1 FROM social_friendships f
                     WHERE f.account_low = MIN(:viewer, a.id) AND f.account_high = MAX(:viewer, a.id)
                 )
               ORDER BY COALESCE(m.score, 0) DESC, a.username, a.id
               LIMIT :limit""",
            {"viewer": account_id, "limit": limit},
        )
        return [dict(row) for row in rows]

    def feed(self, viewer_id: str) -> list[dict]:
        """Project current revisions from friends' self memories using one read snapshot."""
        with self._db:
            self._db.execute("BEGIN")
            friends = self.friends(viewer_id)["friends"]
            updates = []
            for author in friends:
                for entry in self.shareable_states(author["id"], viewer_id):
                    updates.append({
                        "id": f'{author["id"]}:{entry["id"]}:{entry["version"]}',
                        "author": author,
                        "slot": entry["slot"],
                        "key": entry["key"],
                        "text": entry["text"],
                        "version": entry["version"],
                        "created_at": entry["updated_at"],
                    })
        return sorted(updates, key=lambda item: (item["created_at"], item["id"]), reverse=True)
