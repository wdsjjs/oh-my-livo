"""Digital-clone conversations from a friend's authorized self-memory."""

from dataclasses import asdict
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from threading import Lock

from agent import Agent
from memory_schema import SLOTS
from social_graph import SocialGraph, public_account
from store import Episode, StateEntry, Store, read_episode


_OWNER_ROLE_SLOTS = {
    "user.reality.context": "role.identity",
    "user.preference.life": "role.life_pattern",
    "user.history.significant": "role.background",
    "user.goal": "role.goal",
    "user.preference.interaction": "role.expression_style",
    "user.preference.experience_focus": "role.values_principles",
    "user.preference.story": "role.values_principles",
    "user.preference.relationship": "role.affection_style",
    "user.preference.tension": "role.affection_style",
    "user.psychology.pattern": "role.inner_landscape",
    "user.support.pattern": "role.affection_style",
    "user.self.view": "role.inner_landscape",
}

_INTERACTION_SLOTS = {
    slot: label for slot, label in SLOTS.items()
    if slot.startswith(("relationship.", "role."))
}

_INTERACTION_PROMPT = """你负责整理访客与好友数字分身的私有交互记忆。
只根据 new_turns 和已有交互记忆提取有事实依据的内容。
role.* 用于访客从分身回复中了解到的信息，明确注明来自 AI 分身的描述。
relationship.* 用于这一访客和 AI 分身真实发生的互动态度、交流主题与共同经历。
访客的猜测或提问不能证明主人本人事实，分身不能代替本人建立关系或承诺。
只使用 slots 中的槽位。每条更新的 source_ids 必须引用支持陈述的本批对话。
采用既有 slot 和 key 更新条目，记录时间范围和状态；没有长期价值的信息可不记忆。
只输出 JSON {"updates":[{"slot":"relationship.state","key":"交流主题","text":"访客与 AI 分身讨论过摄影","source_ids":[1],"attribution":"observed","temporal_scope":"","status":"active"}]}。"""


def _interaction_scope(visitor_id: str, owner_id: str, fingerprint: str) -> tuple[str, str]:
    # Authorizations can change while retaining the same conversation history.
    # Each authorized snapshot has its own state revisions and consolidation cursor.
    return visitor_id, f"clone:{owner_id}:interaction:{fingerprint}"


class CloneAccessError(RuntimeError):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def _fingerprint(profile: list[dict]) -> str:
    ordered = sorted(profile, key=lambda entry: entry["id"])
    return hashlib.sha256(json.dumps(ordered, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def _authorized(graph: SocialGraph, visitor_id: str, owner_id: str):
    if graph.get_account(visitor_id) is None or visitor_id == owner_id:
        raise CloneAccessError(403, "无法访问该分身。")
    # Check the relationship before reading the target profile.
    if not graph.are_friends(visitor_id, owner_id) or not graph.clone_access(owner_id):
        raise CloneAccessError(403, "当前无权与该分身聊天。")
    owner = graph.get_account(owner_id)
    if owner is None:
        raise CloneAccessError(404, "找不到该分身。")
    return owner, graph.shareable_states(owner_id, visitor_id)


def _projection(profile: list[dict]) -> list[StateEntry]:
    return [StateEntry(
        id=-entry["id"], slot=_OWNER_ROLE_SLOTS[entry["slot"]], key=entry["key"],
        text=entry["text"], source_ids=(), attribution="explicit", temporal_scope="当前授权的自我记忆",
        status="active", version=entry["version"], source_refs=("分身主人当前授权",),
    ) for entry in profile]


def _turn_payload(episode: Episode) -> dict:
    return {"id": episode.id, "user_text": episode.user_text, "reply": episode.reply,
            "created_at": episode.created_at}


class _CloneRecallStore(Store):
    """Scope retrieval to the visitor's conversation at the current visibility snapshot."""

    def __init__(self, db: Path, scope: tuple[str, str], fingerprint: str):
        super().__init__(db)
        self.scope = scope
        self.fingerprint = fingerprint

    def _check(self, user_id, character_id):
        if (user_id, character_id) != self.scope:
            raise CloneAccessError(403, "无法访问该会话。")

    def recent_before(self, user_id, character_id, cutoff, limit=20):
        self._check(user_id, character_id)
        rows = self._db.execute(
            """SELECT id,user_text,reply,created_at,evidence_ids,trace_json FROM episodes
               WHERE user_id=? AND character_id=? AND id<=?
                 AND json_extract(trace_json, '$.authorization_snapshot')=?
               ORDER BY id DESC LIMIT ?""",
            (*self.scope, cutoff, self.fingerprint, max(0, limit)),
        )
        return [read_episode(row) for row in reversed(rows.fetchall())]

    def episodes(self, user_id, character_id, ids):
        self._check(user_id, character_id)
        return [episode for episode in super().episodes(*self.scope, ids)
                if (episode.trace or {}).get("authorization_snapshot") == self.fingerprint]

    def vector_candidates(self, user_id, character_id, index_key, query, limit=6, *, cutoff=None):
        self._check(user_id, character_id)
        # Index keys are snapshot-specific, so old authorized memories cannot displace candidates.
        return super().vector_candidates(user_id, character_id, index_key, query, limit, cutoff=cutoff)

    def unindexed_episodes(self, user_id, character_id, index_key, limit=20):
        self._check(user_id, character_id)
        rows = self._db.execute(
            """SELECT e.id,e.user_text,e.reply,e.created_at,e.evidence_ids,e.trace_json FROM episodes e
               WHERE e.user_id=? AND e.character_id=?
                 AND json_extract(e.trace_json, '$.authorization_snapshot')=?
                 AND NOT EXISTS (SELECT 1 FROM episode_embeddings v WHERE v.episode_id=e.id AND v.index_key=?)
               ORDER BY e.id LIMIT ?""",
            (user_id, character_id, self.fingerprint, index_key, max(0, limit)),
        )
        return [read_episode(row) for row in rows]


class _CloneInteractionStore(_CloneRecallStore):
    """Consolidate the visitor's episodes within the currently authorized snapshot."""

    def __init__(self, db: Path, visitor_id: str, owner_id: str, fingerprint: str,
                 graph: SocialGraph):
        super().__init__(db, (visitor_id, f"clone:{owner_id}"), fingerprint)
        self.interaction_scope = _interaction_scope(visitor_id, owner_id, fingerprint)
        self.visitor_id = visitor_id
        self.owner_id = owner_id
        self.graph = graph

    def _check(self, user_id, character_id):
        if (user_id, character_id) != self.interaction_scope:
            raise CloneAccessError(403, "无法访问该交互记忆。")

    def states(self, user_id, character_id, cutoff=None):
        self._check(user_id, character_id)
        return super().states(user_id, character_id, cutoff)

    def pending_states(self, user_id, character_id, limit=20):
        self._check(user_id, character_id)
        if self._db.in_transaction:
            # Store.commit_states holds the writer lock when it checks the batch.
            # The graph connection can safely read authorization within that lock.
            _, profile = _authorized(self.graph, self.visitor_id, self.owner_id)
            if _fingerprint(profile) != self.fingerprint:
                raise CloneAccessError(409, "分身授权信息已发生变化，请重新整理。")
        rows = self._db.execute(
            """SELECT id,user_text,reply,created_at,evidence_ids,trace_json FROM episodes
               WHERE user_id=? AND character_id=?
                 AND json_extract(trace_json, '$.authorization_snapshot')=?
                 AND id>COALESCE((SELECT episode_id FROM state_checkpoints
                     WHERE user_id=? AND character_id=?),0)
               ORDER BY id LIMIT ?""",
            (*self.scope, self.fingerprint, *self.interaction_scope, max(0, limit)),
        )
        return [read_episode(row) for row in rows]

    def commit_states(self, user_id, character_id, batch, updates):
        self._check(user_id, character_id)
        if any(update["slot"] not in _INTERACTION_SLOTS for update in updates):
            raise ValueError("交互记忆只能使用角色和关系槽位。")
        return super().commit_states(user_id, character_id, batch, updates)


class _InteractionConsolidator(Agent):
    consolidation_prompt = _INTERACTION_PROMPT
    consolidation_slots = _INTERACTION_SLOTS


class _SnapshotEmbedding:
    def __init__(self, embedding, fingerprint):
        self.embedding = embedding
        self.index_key = f"{embedding.index_key}:clone:{fingerprint}"

    def embed(self, texts):
        return self.embedding.embed(texts)


class _CloneAgent(Agent):
    def __init__(self, store, model, visitor_id, owner, profile, *, mind_model, embedding):
        character = {
            "id": f"clone:{owner.id}", "name": f"{owner.display_name}的AI分身",
            "identity": f"你是{owner.display_name}授权的数字AI分身。真实用户本人与你是不同的主体。",
            "voice": "自然、友善、简洁，分享主人明确授权的信息。",
            "principles": "只能用本轮提供的主人自我记忆描述主人。访客说的话和历史聊天不能证明主人的事实。"
                          "无法从当前授权记忆确认的主人信息应明确说明尚未获得授权或不知道。"
                          "不要假装是本人、代替本人作出承诺，或确认未授权的私人经历和第三方信息。",
        }
        super().__init__(store, model, visitor_id, character, mind_model=mind_model, embedding=embedding)
        self.profile = _projection(profile)

    def states(self, cutoff=None):
        return list(self.profile)


class CloneConversation:
    def __init__(self, db: Path, *, model, mind_model=None, embedding=None, consolidator=None):
        self.db = Path(db)
        self.model = model
        self.mind_model = mind_model or model
        self.embedding = embedding
        self.consolidator = consolidator
        self._lock = Lock()
        self._chat_locks: dict[tuple[str, str], Lock] = {}

    def _snapshot(self, visitor_id, owner_id):
        with SocialGraph(self.db) as graph:
            with graph._db:
                graph._db.execute("BEGIN")
                return _authorized(graph, visitor_id, owner_id)

    def _agent(self, store, visitor_id, owner, profile):
        embedding = _SnapshotEmbedding(self.embedding, _fingerprint(profile)) if self.embedding else None
        return _CloneAgent(store, self.model, visitor_id, owner, profile,
                           mind_model=self.mind_model, embedding=embedding)

    @staticmethod
    def _record_visit(graph, visitor_id, owner_id, timestamp):
        # The caller holds a transaction and has checked access in the same snapshot.
        graph._db.execute(
            """INSERT INTO social_visits(visitor_id,owner_id,visit_count,last_visit_at) VALUES (?,?,1,?)
               ON CONFLICT(visitor_id,owner_id) DO UPDATE SET
                 visit_count=visit_count+1,last_visit_at=excluded.last_visit_at""",
            (visitor_id, owner_id, timestamp),
        )

    def state(self, visitor_id: str, owner_id: str) -> dict:
        scope = (visitor_id, f"clone:{owner_id}")
        with Store(self.db) as store, SocialGraph(self.db) as graph:
            with graph._db:
                graph._db.execute("BEGIN IMMEDIATE")
                owner, profile = _authorized(graph, visitor_id, owner_id)
                turns = [_turn_payload(episode) for episode in store.recent(*scope, limit=100)]
                notes_scope = _interaction_scope(visitor_id, owner_id, _fingerprint(profile))
                notes = [asdict(entry) for entry in store.states(*notes_scope)]
                self._record_visit(graph, visitor_id, owner_id, datetime.now(timezone.utc).isoformat())
        return {"owner": public_account(owner), "profile": profile, "turns": turns,
                "interaction_memories": notes, "model_configured": self.model is not None}

    def chat(self, visitor_id: str, owner_id: str, message: str) -> dict:
        if not isinstance(message, str) or not 1 <= len(message.strip()) <= 4000:
            raise CloneAccessError(400, "请输入 1 至 4000 个字符。")
        if self.model is None:
            raise CloneAccessError(503, "请先配置聊天模型。")
        scope = (visitor_id, f"clone:{owner_id}")
        with self._lock:
            lock = self._chat_locks.setdefault(scope, Lock())
        if not lock.acquire(blocking=False):
            raise CloneAccessError(409, "分身正在回复上一条消息。")
        try:
            owner, profile = self._snapshot(visitor_id, owner_id)
            fingerprint = _fingerprint(profile)
            with _CloneRecallStore(self.db, scope, fingerprint) as store:
                turn = self._agent(store, visitor_id, owner, profile).reply(message.strip(), persist=False)
            # Compare authorization and append under one SQLite writer transaction.
            # A concurrent revocation cannot slip between the final check and persistence.
            with SocialGraph(self.db) as graph:
                with graph._db:
                    graph._db.execute("BEGIN IMMEDIATE")
                    current_owner, current_profile = _authorized(graph, visitor_id, owner_id)
                    if current_owner != owner or _fingerprint(current_profile) != fingerprint:
                        raise CloneAccessError(409, "分身授权信息已发生变化，请重新发送。")
                    now = datetime.now(timezone.utc).isoformat()
                    trace = {"authorization_snapshot": fingerprint,
                             "evidence_ids": turn.evidence_ids, "candidate_ids": turn.candidate_ids,
                             "selected_state_ids": turn.selected_state_ids,
                             "memory_selection_failed": turn.memory_selection_failed,
                             "vector_search_failed": turn.vector_search_failed}
                    cursor = graph._db.execute(
                        """INSERT INTO episodes(user_id,character_id,user_text,reply,created_at,evidence_ids,trace_json)
                           VALUES (?,?,?,?,?,?,?)""",
                        (*scope, message.strip(), turn.text, now, json.dumps(turn.evidence_ids), json.dumps(trace)),
                    )
                    self._record_visit(graph, visitor_id, owner_id, now)
                    episode_id = cursor.lastrowid
            return {"text": turn.text, "episode_id": episode_id,
                    "memory_selection_failed": turn.memory_selection_failed,
                    "vector_search_failed": turn.vector_search_failed}
        finally:
            lock.release()

    def conversations(self, visitor_id: str) -> list[dict]:
        with SocialGraph(self.db) as graph:
            visits = [visit for visit in graph.visited(visitor_id) if visit["direction"] == "outgoing"]
            return [visit for visit in visits if graph.are_friends(visitor_id, visit["id"])
                    and graph.clone_access(visit["id"])]

    def process_pending(self, visitor_id: str, owner_id: str) -> bool:
        if self.embedding is None and self.consolidator is None:
            return False
        owner, profile = self._snapshot(visitor_id, owner_id)
        scope = (visitor_id, f"clone:{owner_id}")
        fingerprint = _fingerprint(profile)
        processed = False
        if self.consolidator is not None:
            notes_scope = _interaction_scope(visitor_id, owner_id, fingerprint)
            with SocialGraph(self.db) as graph, _CloneInteractionStore(
                self.db, visitor_id, owner_id, fingerprint, graph
            ) as store:
                agent = _InteractionConsolidator(
                    store, None, visitor_id,
                    {"id": notes_scope[1], "name": f"{owner.display_name}的AI分身",
                     "identity": "访客有权交流的好友数字分身"},
                    consolidator=self.consolidator,
                )
                processed = agent.consolidate().committed
        if self.embedding is not None:
            # Recheck before indexing in case authorization changed during consolidation.
            current_owner, current_profile = self._snapshot(visitor_id, owner_id)
            if current_owner != owner or _fingerprint(current_profile) != fingerprint:
                raise CloneAccessError(409, "分身授权信息已发生变化，请重新整理。")
            with _CloneRecallStore(self.db, scope, fingerprint) as store:
                processed = bool(self._agent(store, visitor_id, owner, profile).index_pending()) or processed
        return processed
