"""Scope conversation history and memory to a user and character in SQLite."""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timezone
from heapq import heappush, heapreplace
import json
import math
from pathlib import Path
import sqlite3
import struct

from memory_schema import ATTRIBUTIONS, SLOTS, STATE_STATUSES


MEMORY_KINDS = frozenset({"character", "user", "relationship"})


@dataclass(frozen=True)
class Episode:
    id: int
    user_text: str
    reply: str
    created_at: str
    evidence_ids: tuple[int, ...] = ()
    trace: dict | None = None


@dataclass(frozen=True)
class Memory:
    id: int
    kind: str
    key: str
    text: str
    source_ids: tuple[int, ...]


@dataclass(frozen=True)
class StateEntry:
    id: int
    slot: str
    key: str
    text: str
    source_ids: tuple[int, ...]
    attribution: str
    temporal_scope: str
    status: str
    version: int
    source_refs: tuple[str, ...] = ()
    updated_through: int = 0

    @property
    def kind(self) -> str:
        return self.slot.split(".", 1)[0]


def read_episode(row: tuple) -> Episode:
    episode_id, user_text, reply, created_at, evidence_ids, trace = row
    return Episode(episode_id, user_text, reply, created_at, tuple(json.loads(evidence_ids)), json.loads(trace) if trace is not None else None)


def read_state(row: tuple) -> StateEntry:
    entry_id, slot, key, text, sources, attribution, temporal_scope, status, version, updated_through = row
    return StateEntry(
        entry_id, slot, key, text, tuple(json.loads(sources)), attribution, temporal_scope,
        status, version, updated_through=updated_through,
    )


def normalize_embedding(vector: list[float]) -> list[float]:
    """Validate and normalize a nonzero vector without over/underflow."""
    if not vector or any(type(value) not in (float, int) for value in vector):
        raise ValueError("Embedding must be a nonempty numeric vector")
    try:
        if not all(math.isfinite(value) for value in vector):
            raise ValueError("Embedding values must be finite")
        scale = max(abs(value) for value in vector)
        if scale == 0:
            raise ValueError("Embedding must have nonzero magnitude")
        scaled = [value / scale for value in vector]
    except OverflowError as error:
        raise ValueError("Embedding values must be finite floats") from error
    magnitude = math.sqrt(math.fsum(value * value for value in scaled))
    return [value / magnitude for value in scaled]


class Store:
    def __init__(self, path: str | Path):
        self._db = sqlite3.connect(path, timeout=10)
        try:
            self._db.executescript(
                """
                CREATE TABLE IF NOT EXISTS episodes (
                    id INTEGER PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    character_id TEXT NOT NULL,
                    user_text TEXT NOT NULL,
                    reply TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    evidence_ids TEXT NOT NULL DEFAULT '[]',
                    trace_json TEXT
                );
                CREATE INDEX IF NOT EXISTS episodes_scope
                    ON episodes (user_id, character_id, id);
                CREATE TABLE IF NOT EXISTS memories (
                    id INTEGER PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    character_id TEXT NOT NULL,
                    kind TEXT NOT NULL CHECK (kind IN ('character', 'user', 'relationship')),
                    key TEXT NOT NULL,
                    text TEXT NOT NULL,
                    source_ids TEXT NOT NULL,
                    updated_through INTEGER NOT NULL,
                    UNIQUE (user_id, character_id, kind, key)
                );
                CREATE INDEX IF NOT EXISTS memories_scope_recency
                    ON memories (user_id, character_id, updated_through DESC, id DESC);
                CREATE TABLE IF NOT EXISTS consolidation_checkpoints (
                    user_id TEXT NOT NULL,
                    character_id TEXT NOT NULL,
                    episode_id INTEGER NOT NULL,
                    PRIMARY KEY (user_id, character_id)
                );
                CREATE TABLE IF NOT EXISTS episode_embeddings (
                    index_key TEXT NOT NULL,
                    episode_id INTEGER NOT NULL REFERENCES episodes(id) ON DELETE CASCADE,
                    dimensions INTEGER NOT NULL CHECK (dimensions > 0),
                    vector BLOB NOT NULL,
                    PRIMARY KEY (index_key, episode_id)
                );
                CREATE TABLE IF NOT EXISTS state_entries (
                    id INTEGER PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    character_id TEXT NOT NULL,
                    slot TEXT NOT NULL,
                    key TEXT NOT NULL,
                    UNIQUE (user_id, character_id, slot, key)
                );
                CREATE TABLE IF NOT EXISTS state_revisions (
                    entry_id INTEGER NOT NULL REFERENCES state_entries(id),
                    version INTEGER NOT NULL CHECK (version > 0),
                    text TEXT NOT NULL,
                    source_ids TEXT NOT NULL,
                    attribution TEXT NOT NULL CHECK (attribution IN ('explicit', 'observed', 'inferred')),
                    temporal_scope TEXT NOT NULL,
                    status TEXT NOT NULL CHECK (status IN ('active', 'resolved', 'retracted')),
                    updated_through INTEGER NOT NULL REFERENCES episodes(id),
                    PRIMARY KEY (entry_id, version)
                );
                CREATE INDEX IF NOT EXISTS state_revisions_asof
                    ON state_revisions (entry_id, updated_through DESC, version DESC);
                CREATE TABLE IF NOT EXISTS state_checkpoints (
                    user_id TEXT NOT NULL,
                    character_id TEXT NOT NULL,
                    episode_id INTEGER NOT NULL,
                    PRIMARY KEY (user_id, character_id)
                );
                """
            )
            self._migrate_episode_columns()
        except sqlite3.Error:
            self.close()
            raise

    def _migrate_episode_columns(self):
        columns = {
            "evidence_ids": "TEXT NOT NULL DEFAULT '[]'",
            "trace_json": "TEXT",
        }
        existing = {row[1] for row in self._db.execute("PRAGMA table_info(episodes)")}
        if columns.keys() <= existing:
            return
        with self._db:
            self._db.execute("BEGIN IMMEDIATE")
            existing = {row[1] for row in self._db.execute("PRAGMA table_info(episodes)")}
            for name, definition in columns.items():
                if name not in existing:
                    self._db.execute(f"ALTER TABLE episodes ADD COLUMN {name} {definition}")

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        self._db.close()

    def append_turn(
        self, user_id: str, character_id: str, user_text: str, reply: str, *,
        evidence_ids: Iterable[int] = (), trace: dict | None = None,
    ) -> Episode:
        created_at = datetime.now(timezone.utc).isoformat()
        evidence_ids = tuple(evidence_ids)
        with self._db:
            cursor = self._db.execute(
                """
                INSERT INTO episodes (user_id, character_id, user_text, reply, created_at, evidence_ids, trace_json)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (user_id, character_id, user_text, reply, created_at, json.dumps(evidence_ids),
                 json.dumps(trace, ensure_ascii=False) if trace is not None else None),
            )
        return Episode(cursor.lastrowid, user_text, reply, created_at, evidence_ids, json.loads(json.dumps(trace)) if trace is not None else None)

    def recent(self, user_id: str, character_id: str, limit: int = 8) -> list[Episode]:
        return self.recent_before(user_id, character_id, 2**63 - 1, limit)

    def recent_before(
        self, user_id: str, character_id: str, cutoff: int, limit: int = 20
    ) -> list[Episode]:
        """Read the latest visible turns through an inclusive episode ID, in chronological order."""
        rows = self._db.execute(
            """
            SELECT id, user_text, reply, created_at, evidence_ids, trace_json FROM episodes
            WHERE user_id = ? AND character_id = ? AND id <= ?
            ORDER BY id DESC LIMIT ?
            """,
            (user_id, character_id, cutoff, max(0, limit)),
        ).fetchall()
        return [read_episode(row) for row in reversed(rows)]

    def find_episodes(
        self, user_id: str, character_id: str, terms: list[str], limit: int = 6,
        *, cutoff: int | None = None,
    ) -> list[Episode]:
        """Rank term hits in up to 200 recent turns, with a recency fallback."""
        if limit <= 0:
            return []

        cutoff = cutoff if cutoff is not None else 2**63 - 1
        history = self.recent_before(user_id, character_id, cutoff, 200)
        normalized_terms = {term.strip().casefold() for term in terms if term.strip()}
        hits = []
        for episode in history:
            content = f"{episode.user_text}\n{episode.reply}".casefold()
            score = sum(term in content for term in normalized_terms)
            if score:
                hits.append((score, episode.id, episode))

        if not hits:
            return history[-limit:][::-1]

        hits.sort(reverse=True)
        return [episode for _, _, episode in hits[:limit]]

    def unindexed_episodes(
        self, user_id: str, character_id: str, index_key: str, limit: int = 20
    ) -> list[Episode]:
        """Read oldest turns without an embedding in the requested index."""
        rows = self._db.execute(
            """
            SELECT e.id, e.user_text, e.reply, e.created_at, e.evidence_ids, e.trace_json
            FROM episodes AS e
            WHERE e.user_id = ? AND e.character_id = ?
                AND NOT EXISTS (
                    SELECT 1 FROM episode_embeddings AS v
                    WHERE v.index_key = ? AND v.episode_id = e.id
                )
            ORDER BY e.id LIMIT ?
            """,
            (user_id, character_id, index_key, max(0, limit)),
        )
        return [read_episode(row) for row in rows]

    def _embedding_dimensions(self, index_key: str) -> int | None:
        if not isinstance(index_key, str) or not index_key.strip():
            raise ValueError("Embedding index key must be nonempty")
        row = self._db.execute(
            "SELECT dimensions FROM episode_embeddings WHERE index_key = ? LIMIT 1", (index_key,)
        ).fetchone()
        return row[0] if row else None

    def save_embeddings(
        self, user_id: str, character_id: str, index_key: str, embeddings: dict[int, list[float]]
    ) -> None:
        """Atomically upsert normalized vectors belonging to this conversation scope."""
        if not embeddings:
            return
        prepared = []
        dimensions = None
        for episode_id, vector in embeddings.items():
            if type(episode_id) is not int or episode_id <= 0:
                raise ValueError("Embedding episode IDs must be positive integers")
            normalized = normalize_embedding(vector)
            dimensions = dimensions if dimensions is not None else len(normalized)
            if len(normalized) != dimensions:
                raise ValueError("All embeddings in an index must have the same dimensions")
            prepared.append((index_key, episode_id, dimensions, struct.pack(f"<{dimensions}d", *normalized)))

        with self._db:
            self._db.execute("BEGIN IMMEDIATE")
            existing_ids = {episode.id for episode in self.episodes(user_id, character_id, embeddings)}
            if existing_ids != set(embeddings):
                raise ValueError("Embedding episode IDs must belong to this user and character scope")
            existing_dimensions = self._embedding_dimensions(index_key)
            if existing_dimensions is not None and dimensions != existing_dimensions:
                raise ValueError(f"Embedding index expects {existing_dimensions} dimensions, got {dimensions}")
            self._db.executemany(
                """
                INSERT INTO episode_embeddings (index_key, episode_id, dimensions, vector)
                VALUES (?, ?, ?, ?)
                ON CONFLICT (index_key, episode_id) DO UPDATE SET vector = excluded.vector
                """,
                prepared,
            )

    def vector_candidates(
        self, user_id: str, character_id: str, index_key: str, query: list[float], limit: int = 6,
        *, cutoff: int | None = None,
    ) -> list[Episode]:
        """Find top cosine similarities across all indexed turns using a bounded heap."""
        if limit <= 0:
            return []
        normalized = normalize_embedding(query)
        dimensions = self._embedding_dimensions(index_key)
        if dimensions is None:
            return []
        if len(normalized) != dimensions:
            raise ValueError(f"Embedding index expects {dimensions} dimensions, got {len(normalized)}")

        cutoff = cutoff if cutoff is not None else 2**63 - 1
        rows = self._db.execute(
            """
            SELECT v.episode_id, v.vector
            FROM episodes AS e
            JOIN episode_embeddings AS v ON v.episode_id = e.id AND v.index_key = ?
            WHERE e.user_id = ? AND e.character_id = ? AND e.id <= ?
            """,
            (index_key, user_id, character_id, cutoff),
        )
        top = []
        for episode_id, packed in rows:
            vector = struct.unpack(f"<{dimensions}d", packed)
            score = math.fsum(a * b for a, b in zip(normalized, vector))
            hit = (score, episode_id)
            if len(top) < limit:
                heappush(top, hit)
            elif hit > top[0]:
                heapreplace(top, hit)

        ranked_ids = [episode_id for _, episode_id in sorted(top, reverse=True)]
        episodes = {episode.id: episode for episode in self.episodes(user_id, character_id, ranked_ids)}
        return [episodes[episode_id] for episode_id in ranked_ids if episode_id in episodes]

    def pending(self, user_id: str, character_id: str, limit: int = 20) -> list[Episode]:
        rows = self._db.execute(
            """
            SELECT id, user_text, reply, created_at, evidence_ids, trace_json FROM episodes
            WHERE user_id = ? AND character_id = ?
                AND id > COALESCE((
                    SELECT episode_id FROM consolidation_checkpoints
                    WHERE user_id = ? AND character_id = ?
                ), 0)
            ORDER BY id LIMIT ?
            """,
            (user_id, character_id, user_id, character_id, max(0, limit)),
        )
        return [read_episode(row) for row in rows]

    def memories(self, user_id: str, character_id: str, limit: int = 60) -> list[Memory]:
        """Read the most recently updated states within this scope."""
        rows = self._db.execute(
            """
            SELECT id, kind, key, text, source_ids FROM memories
            WHERE user_id = ? AND character_id = ?
            ORDER BY updated_through DESC, id DESC LIMIT ?
            """,
            (user_id, character_id, max(0, limit)),
        )
        return [
            Memory(id_, kind, key, text, tuple(json.loads(sources)))
            for id_, kind, key, text, sources in rows
        ]

    def pipeline_counts(self, user_id: str, character_id: str, index_key: str) -> dict:
        """Return exact, scoped index and pending consolidation counts."""
        total, indexed, pending = self._db.execute(
            """
            SELECT COUNT(*), COUNT(v.episode_id),
                COUNT(CASE WHEN e.id > COALESCE(c.episode_id, 0) THEN 1 END)
            FROM episodes e
            LEFT JOIN episode_embeddings v ON v.episode_id = e.id AND v.index_key = ?
            LEFT JOIN state_checkpoints c ON c.user_id = e.user_id AND c.character_id = e.character_id
            WHERE e.user_id = ? AND e.character_id = ?
            """,
            (index_key, user_id, character_id),
        ).fetchone()
        return {"total_count": total, "indexed_count": indexed, "pending_count": pending}

    def pending_states(self, user_id: str, character_id: str, limit: int = 20) -> list[Episode]:
        """Replay legacy turns through the new schema's independent cursor."""
        rows = self._db.execute(
            """
            SELECT id, user_text, reply, created_at, evidence_ids, trace_json FROM episodes
            WHERE user_id = ? AND character_id = ?
                AND id > COALESCE((
                    SELECT episode_id FROM state_checkpoints
                    WHERE user_id = ? AND character_id = ?
                ), 0)
            ORDER BY id LIMIT ?
            """,
            (user_id, character_id, user_id, character_id, max(0, limit)),
        )
        return [read_episode(row) for row in rows]

    state_pending = pending_states

    def states(self, user_id: str, character_id: str, cutoff: int | None = None) -> list[StateEntry]:
        """Read the latest non-retracted revision of each visible entry as of an inclusive turn ID."""
        cutoff = cutoff if cutoff is not None else 2**63 - 1
        rows = self._db.execute(
            """
            SELECT e.id, e.slot, e.key, r.text, r.source_ids, r.attribution,
                r.temporal_scope, r.status, r.version, r.updated_through
            FROM state_entries AS e
            JOIN state_revisions AS r ON r.entry_id = e.id AND r.version = (
                SELECT version FROM state_revisions
                WHERE entry_id = e.id AND updated_through <= ?
                ORDER BY updated_through DESC, version DESC LIMIT 1
            )
            WHERE e.user_id = ? AND e.character_id = ? AND r.status != 'retracted'
            ORDER BY e.slot, e.id
            """,
            (cutoff, user_id, character_id),
        )
        return [read_state(row) for row in rows]

    def state_history(self, user_id: str, character_id: str, entry_id: int) -> list[StateEntry]:
        rows = self._db.execute(
            """
            SELECT e.id, e.slot, e.key, r.text, r.source_ids, r.attribution,
                r.temporal_scope, r.status, r.version, r.updated_through
            FROM state_entries AS e JOIN state_revisions AS r ON r.entry_id = e.id
            WHERE e.user_id = ? AND e.character_id = ? AND e.id = ?
            ORDER BY r.version
            """,
            (user_id, character_id, entry_id),
        )
        return [read_state(row) for row in rows]

    def commit_states(
        self, user_id: str, character_id: str, batch: list[Episode], updates: list[dict]
    ) -> bool:
        """Append source-backed state revisions and advance the cursor as one transaction."""
        if not batch:
            return False

        with self._db:
            self._db.execute("BEGIN IMMEDIATE")
            if self.pending_states(user_id, character_id, len(batch)) != batch:
                return False

            fresh_ids = {episode.id for episode in batch}
            last_id = batch[-1].id
            referenced_ids = set()
            updated_keys = set()
            prepared = []
            for update in updates:
                slot = update["slot"]
                key = update["key"].strip()
                text = update["text"].strip()
                source_ids = tuple(update["source_ids"])
                attribution = update["attribution"]
                temporal_scope = update["temporal_scope"].strip()
                status = update["status"]
                if slot not in SLOTS or not key or not text:
                    raise ValueError("State updates need a canonical slot, key and text")
                if attribution not in ATTRIBUTIONS or status not in STATE_STATUSES:
                    raise ValueError("State updates need valid attribution and status")
                if (not source_ids or any(type(source) is not int or not 0 < source <= last_id
                                          for source in source_ids)
                        or fresh_ids.isdisjoint(source_ids)):
                    raise ValueError("State sources must include at least one episode from the current batch")
                if (slot, key) in updated_keys:
                    raise ValueError("A state key may be revised only once per batch")
                updated_keys.add((slot, key))
                referenced_ids.update(source_ids)
                sources = json.dumps(sorted(set(source_ids)))
                prepared.append((slot, key, text, sources, attribution, temporal_scope, status))

            existing_ids = {episode.id for episode in self.episodes(user_id, character_id, referenced_ids)}
            if existing_ids != referenced_ids:
                raise ValueError("State sources must belong to this user and character scope")

            # Preserve stable entry identity and append immutable revisions, including retractions.
            for slot, key, text, sources, attribution, temporal_scope, status in prepared:
                self._db.execute(
                    """
                    INSERT INTO state_entries (user_id, character_id, slot, key) VALUES (?, ?, ?, ?)
                    ON CONFLICT (user_id, character_id, slot, key) DO NOTHING
                    """,
                    (user_id, character_id, slot, key),
                )
                entry_id = self._db.execute(
                    """
                    SELECT id FROM state_entries
                    WHERE user_id = ? AND character_id = ? AND slot = ? AND key = ?
                    """,
                    (user_id, character_id, slot, key),
                ).fetchone()[0]
                self._db.execute(
                    """
                    INSERT INTO state_revisions
                        (entry_id, version, text, source_ids, attribution, temporal_scope, status, updated_through)
                    VALUES (?, (SELECT COALESCE(MAX(version), 0) + 1 FROM state_revisions WHERE entry_id = ?),
                        ?, ?, ?, ?, ?, ?)
                    """,
                    (entry_id, entry_id, text, sources, attribution, temporal_scope, status, last_id),
                )

            self._db.execute(
                """
                INSERT INTO state_checkpoints (user_id, character_id, episode_id) VALUES (?, ?, ?)
                ON CONFLICT (user_id, character_id) DO UPDATE SET episode_id = excluded.episode_id
                """,
                (user_id, character_id, last_id),
            )
        return True

    def episodes(self, user_id: str, character_id: str, ids: Iterable[int]) -> list[Episode]:
        episode_ids = sorted(set(ids))
        result = []
        for offset in range(0, len(episode_ids), 500):
            chunk = episode_ids[offset : offset + 500]
            parameters = ", ".join("?" for _ in chunk)
            rows = self._db.execute(
                f"""
                SELECT id, user_text, reply, created_at, evidence_ids, trace_json FROM episodes
                WHERE user_id = ? AND character_id = ? AND id IN ({parameters})
                ORDER BY id
                """,
                (user_id, character_id, *chunk),
            )
            result.extend(read_episode(row) for row in rows)
        return result

    def commit_consolidation(
        self, user_id: str, character_id: str, batch: list[Episode], updates: list[dict]
    ) -> bool:
        """Commit state updates and advance the cursor only while this batch is current."""
        if not batch:
            return False

        with self._db:
            self._db.execute("BEGIN IMMEDIATE")
            if self.pending(user_id, character_id, len(batch)) != batch:
                return False

            last_id = batch[-1].id
            prepared = []
            referenced_ids = set()
            updated_keys = set()
            for update in updates:
                kind = update["kind"]
                key = update["key"]
                text = update["text"]
                sources = tuple(update["source_ids"])
                if kind not in MEMORY_KINDS or not key.strip() or not text.strip():
                    raise ValueError("Memory updates need a valid kind, key and text")
                if not sources or any(type(source) is not int or not 0 < source <= last_id for source in sources):
                    raise ValueError("Memory sources must refer to existing turns through the batch end")
                if (kind, key) in updated_keys:
                    raise ValueError("A memory key may be updated only once per batch")
                updated_keys.add((kind, key))
                referenced_ids.update(sources)
                prepared.append((user_id, character_id, kind, key, text, json.dumps(sorted(set(sources))), last_id))

            existing_ids = {episode.id for episode in self.episodes(user_id, character_id, referenced_ids)}
            if existing_ids != referenced_ids:
                raise ValueError("Memory sources must refer to turns within this user and character scope")

            self._db.executemany(
                """
                INSERT INTO memories (user_id, character_id, kind, key, text, source_ids, updated_through)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (user_id, character_id, kind, key) DO UPDATE SET
                    text = excluded.text,
                    source_ids = excluded.source_ids,
                    updated_through = excluded.updated_through
                """,
                prepared,
            )
            self._db.execute(
                """
                INSERT INTO consolidation_checkpoints (user_id, character_id, episode_id)
                VALUES (?, ?, ?)
                ON CONFLICT (user_id, character_id) DO UPDATE SET episode_id = excluded.episode_id
                """,
                (user_id, character_id, last_id),
            )
        return True
