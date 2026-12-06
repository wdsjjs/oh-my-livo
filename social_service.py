"""Authenticated social product lifecycle backed by the existing MindMem engine."""

from dataclasses import asdict
from pathlib import Path
from threading import Event, Lock, Thread

from agent import Agent
from embedding import EMBEDDING_INDEX, EmbeddingModel
from main import CONSOLIDATION_THRESHOLD
from memory_schema import SLOTS
from model import ChatModel, ModelError, component_model
from social_store import SocialStore
from social_graph import SocialGraph
from social_clone import CloneAccessError, CloneConversation
from store import Store

ASSISTANT_ID = "personal-assistant"

PERSONAL_CONSOLIDATE = """你负责从私人助手对话中提取真实用户的长期自我记忆。
阅读 new_turns 的 user_text，提取用户亲口说明的生活、经历、偏好和计划。
助手 reply 的提议不属于用户事实。忽略虚构剧情及他人隐私。
兴趣、爱好、饮食和习惯归 user.preference.life；明确要完成的目标归 user.goal。
例如“我喜欢读书”应生成生活偏好条目，不能省略这种明确的用户陈述。
使用 slots 中的槽位，旧记忆发生变化时沿用原 slot 和 key。
每条状态需要来源 ID、归属、时间范围和状态。来源必须包含当批支持此陈述的 ID。
text 必须是新用户原话中连续的一小段直接自我陈述，逐字保留，不应夹带别人的信息或助手说的话。
只有能直接引用用户陈述的信息才标为 explicit。其他归纳保持 inferred。
输出 JSON {"updates":[{"slot":"user.preference.life","key":"兴趣","text":"我喜欢读书","source_ids":[1],"attribution":"explicit","temporal_scope":"","status":"active"}]}。
没有长期信息时返回空 updates。"""


class PersonalAssistant(Agent):
    consolidation_prompt = PERSONAL_CONSOLIDATE
    consolidation_slots = {key: label for key, label in SLOTS.items() if key.startswith("user.")}

    def validate_consolidation(self, decision: dict, fresh_ids: set[int], known_ids: set[int]) -> list[dict]:
        updates = super().validate_consolidation(decision, fresh_ids, known_ids)
        sources = {turn.id: turn.user_text for turn in self.store.episodes(*self.scope, fresh_ids)}
        for update in updates:
            if update["slot"].startswith("user.") and update["attribution"] == "explicit":
                # Only verified user-originated text can become externally shareable.
                if not any(update["text"] in sources.get(source_id, "")
                           for source_id in update["source_ids"]):
                    update["attribution"] = "inferred"
        return updates


class SocialRequestError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


class SocialService:
    def __init__(self, db: Path, *, model=None, mind_model=None, consolidator=None,
                 embedding=None, load_environment: bool = True):
        self.db = Path(db)
        self.db.parent.mkdir(parents=True, exist_ok=True)
        with SocialStore(self.db), Store(self.db):
            pass
        self.model = model
        self.mind_model = mind_model
        self.consolidator = consolidator
        self.embedding = embedding
        if load_environment:
            if self.model is None:
                try:
                    self.model = ChatModel.from_env()
                except ModelError:
                    pass
            if self.embedding is None:
                self.embedding = EmbeddingModel.configured()
            if self.model is not None:
                self.mind_model = self.mind_model or component_model("mind", self.model)
                self.consolidator = self.consolidator or component_model("consolidator", self.model)
        self.mind_model = self.mind_model or self.model
        self.consolidator = self.consolidator or self.model
        self.clones = CloneConversation(self.db, model=self.model, mind_model=self.mind_model,
                                        embedding=self.embedding, consolidator=self.consolidator)
        self._stopped = Event()
        self._wake = Event()
        self._lock = Lock()
        self._chat_locks: dict[str, Lock] = {}
        self._forced: set[str] = set()
        self._statuses: dict[str, dict] = {}
        self._worker: Thread | None = None

    def register(self, username: str, display_name: str, password: str):
        with SocialStore(self.db) as store:
            account = store.create_account(username, display_name, password)
            return asdict(account), store.create_session(account.id)

    def login(self, username: str, password: str):
        with SocialStore(self.db) as store:
            account = store.authenticate(username, password)
            if account is None:
                raise SocialRequestError(401, "用户名或密码不正确。")
            return asdict(account), store.create_session(account.id)

    def account_for(self, token: str) -> dict | None:
        with SocialStore(self.db) as store:
            account = store.session_account(token)
        return asdict(account) if account else None

    def logout(self, token: str):
        with SocialStore(self.db) as store:
            store.revoke_session(token)

    def _account(self, account_id: str):
        with SocialStore(self.db) as store:
            account = store.get_account(account_id)
        if account is None:
            raise SocialRequestError(401, "请先登录。")
        return account

    def _assistant(self, store: Store, account) -> Agent:
        character = {
            "id": ASSISTANT_ID,
            "name": "我的助手",
            "identity": "用户的私人日常助手，陪伴用户交流真实生活经历，帮助记录、整理需求和计划。",
            "voice": "自然、简洁、坦诚，像熟悉用户的助手一样交流。",
            "principles": "尊重用户的真实陈述及隐私。不要把虚构角色故事当成用户的现实经历。",
        }
        return PersonalAssistant(store, self.model, account.id, character, embedding=self.embedding,
                     mind_model=self.mind_model, consolidator=self.consolidator)

    def assistant_state(self, account_id: str) -> dict:
        account = self._account(account_id)
        with Store(self.db) as store:
            agent = self._assistant(store, account)
            turns = [asdict(turn) for turn in store.recent(*agent.scope, limit=100)]
            memories = [asdict(state) for state in agent.states()]
            counts = store.pipeline_counts(*agent.scope, EMBEDDING_INDEX)
        with self._lock:
            status = self._statuses.get(account_id, {}).copy()
            requested = account_id in self._forced
        pending = counts["pending_count"]
        if status.get("status") != "working" and status.get("status") != "error":
            status["status"] = "waiting" if pending else "idle"
        status.update({"pending_count": pending, "threshold": CONSOLIDATION_THRESHOLD,
                       "requested": requested})
        return {
            "turns": turns, "memories": memories, "worker": status,
            "embedding": {"configured": self.embedding is not None,
                          "indexed_count": counts["indexed_count"], "total_count": counts["total_count"]},
            "model_configured": self.model is not None,
        }

    def assistant_chat(self, account_id: str, message: str) -> dict:
        account = self._account(account_id)
        if self.model is None:
            raise SocialRequestError(503, "请先为服务配置聊天模型。")
        if not isinstance(message, str) or not 1 <= len(message.strip()) <= 4000:
            raise SocialRequestError(400, "请输入 1 至 4000 个字符。")
        with self._lock:
            lock = self._chat_locks.setdefault(account_id, Lock())
        if not lock.acquire(blocking=False):
            raise SocialRequestError(409, "助手正在回复上一条消息。")
        try:
            with Store(self.db) as store:
                turn = self._assistant(store, account).reply(message.strip())
            self._wake.set()
            return asdict(turn)
        finally:
            lock.release()

    def request_consolidation(self, account_id: str) -> dict:
        self._account(account_id)
        if self.consolidator is None:
            raise SocialRequestError(503, "请先配置记忆整理模型。")
        with self._lock:
            self._forced.add(account_id)
        self._wake.set()
        return {"accepted": True}

    def sharing(self, account_id: str) -> dict:
        self._account(account_id)
        with SocialStore(self.db) as social, Store(self.db) as memory:
            rules = social.get_sharing(account_id)
            own_memories = [asdict(entry) for entry in memory.states(account_id, ASSISTANT_ID)
                            if entry.slot.startswith("user.")]
        return {"rules": rules, "memories": own_memories}

    def set_sharing(self, account_id: str, slot: str, visibility: str,
                    allowed_account_ids: list[str]) -> dict:
        self._account(account_id)
        with SocialStore(self.db) as store:
            return store.set_sharing(account_id, slot, visibility, allowed_account_ids)

    def friends(self, account_id: str) -> dict:
        with SocialGraph(self.db) as graph:
            return graph.friends(account_id)

    def request_friend(self, account_id: str, username: str) -> dict:
        with SocialGraph(self.db) as graph:
            return graph.request_friend(account_id, username)

    def respond_friend(self, account_id: str, requester_id: str, accept: bool) -> dict:
        with SocialGraph(self.db) as graph:
            return graph.respond_friend(account_id, requester_id, accept)

    def remove_friend(self, account_id: str, other_id: str) -> dict:
        with SocialGraph(self.db) as graph:
            return graph.remove_friend(account_id, other_id)

    def feed(self, account_id: str) -> dict:
        with SocialGraph(self.db) as graph:
            return {"updates": graph.feed(account_id)}

    def discover_settings(self, account_id: str) -> dict:
        with SocialGraph(self.db) as graph:
            return {"enabled": graph.get_discoverability(account_id)}

    def set_discover_settings(self, account_id: str, enabled: bool) -> dict:
        with SocialGraph(self.db) as graph:
            return {"enabled": graph.set_discoverability(account_id, enabled)}

    def recommendations(self, account_id: str) -> dict:
        with SocialGraph(self.db) as graph:
            return {"recommendations": graph.recommendations(account_id)}

    def clone_settings(self, account_id: str) -> dict:
        self._account(account_id)
        with SocialStore(self.db) as store:
            return {"enabled": store.clone_access(account_id)}

    def set_clone_settings(self, account_id: str, enabled: bool) -> dict:
        self._account(account_id)
        with SocialStore(self.db) as store:
            return {"enabled": store.set_clone_access(account_id, enabled)}

    def clone_state(self, account_id: str, owner_id: str) -> dict:
        try:
            return self.clones.state(account_id, owner_id)
        except CloneAccessError as error:
            raise SocialRequestError(error.status, str(error)) from None

    def clone_chat(self, account_id: str, owner_id: str, message: str) -> dict:
        try:
            result = self.clones.chat(account_id, owner_id, message)
            self._wake.set()
            return result
        except CloneAccessError as error:
            raise SocialRequestError(error.status, str(error)) from None

    def conversations(self, account_id: str) -> dict:
        self._account(account_id)
        return {"conversations": self.clones.conversations(account_id)}

    def visits(self, account_id: str) -> dict:
        self._account(account_id)
        with SocialStore(self.db) as store:
            return {"visits": store.visited(account_id)}

    def start(self):
        if self._worker is not None:
            return
        self._worker = Thread(target=self._work, name="social-memory", daemon=True)
        self._worker.start()

    def close(self):
        self._stopped.set()
        self._wake.set()
        if self._worker is not None:
            self._worker.join(timeout=2)

    def process_account(self, account_id: str, *, force: bool = False) -> bool:
        """Process one bounded batch for this account. Failures preserve cursors."""
        account = self._account(account_id)
        processed = False
        errors = []
        with Store(self.db) as store:
            agent = self._assistant(store, account)
            if self.embedding is not None:
                try:
                    processed = bool(agent.index_pending())
                except (ModelError, ValueError) as error:
                    errors.append(str(error))
            pending = store.pending_states(*agent.scope, limit=CONSOLIDATION_THRESHOLD)
            if self.consolidator is not None and pending and (force or len(pending) >= CONSOLIDATION_THRESHOLD):
                with self._lock:
                    self._statuses[account_id] = {"status": "working"}
                try:
                    processed = agent.consolidate().committed or processed
                except (ModelError, ValueError) as error:
                    errors.append(str(error))
        with self._lock:
            self._statuses[account_id] = {"status": "error", "error": "；".join(errors)} if errors else {"status": "idle"}
            if force and errors:
                self._forced.add(account_id)
        return processed

    def _work(self):
        while not self._stopped.is_set():
            self._wake.wait(timeout=5)
            self._wake.clear()
            with SocialStore(self.db) as store:
                account_ids = store.list_account_ids()
            for account_id in account_ids:
                if self._stopped.is_set():
                    return
                with self._lock:
                    force = account_id in self._forced
                    self._forced.discard(account_id)
                try:
                    self.process_account(account_id, force=force)
                    for conversation in self.clones.conversations(account_id):
                        try:
                            self.clones.process_pending(account_id, conversation["id"])
                        except (CloneAccessError, ModelError, ValueError):
                            continue
                except Exception:
                    with self._lock:
                        self._statuses[account_id] = {"status": "error", "error": "记忆处理暂时失败，稍后重试。"}
                        if force:
                            self._forced.add(account_id)
