"""Serve the local chat interface and run asynchronous memory consolidation."""

from argparse import ArgumentParser
from dataclasses import asdict, dataclass, field
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import ip_address
import json
import os
from pathlib import Path
import sqlite3
import sys
from threading import Condition, Lock, Thread
from time import monotonic
from urllib.parse import parse_qs, urlsplit

from agent import Agent
from embedding import EMBEDDING_INDEX, EMBEDDING_MODEL, EmbeddingModel
from main import ROOT, DEFAULT_CHARACTER, CONSOLIDATION_THRESHOLD, load_character
from model import ChatModel, DEFAULT_API_BASE, ModelError
from memory_schema import SLOTS
from store import Store


WEB_ROOT = ROOT / "web"
STATIC_FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/styles.css": ("styles.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/xiaoman.webp": ("xiaoman.webp", "image/webp"),
}


class RequestError(Exception):
    def __init__(self, status: HTTPStatus, message: str):
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class Settings:
    api_base: str = DEFAULT_API_BASE
    model: str = ""
    api_key: str = field(default="", repr=False)

    @property
    def configured(self) -> bool:
        if not self.model:
            return False
        if self.api_key:
            return True
        try:
            host = urlsplit(self.api_base).hostname
            return host == "localhost" or ip_address(host).is_loopback
        except (ValueError, TypeError):
            return False

    def public(self) -> dict:
        api_base = self.api_base
        try:
            parsed = urlsplit(api_base)
            if parsed.username is not None or parsed.query or parsed.fragment:
                api_base = ""
        except ValueError:
            api_base = ""
        return {"configured": self.configured, "api_base": api_base, "model": self.model}

    def component_has_env_override(self, component: str) -> bool:
        prefix = "LIVO_" + component.upper() + "_"
        return any(prefix + name in os.environ for name in ("API_BASE", "MODEL", "API_KEY"))

    def component(self, component: str) -> "Settings":
        """Resolve the same inherited configuration as the corresponding Agent model."""
        prefix = "LIVO_" + component.upper() + "_"
        base = os.environ.get(prefix + "API_BASE", self.api_base).strip().rstrip("/")
        model = os.environ.get(prefix + "MODEL", self.model).strip()
        key = os.environ.get(prefix + "API_KEY")
        if key is None:
            key = self.api_key if base == self.api_base else ""
        return Settings(base, model, key.strip())

    def client(self) -> ChatModel:
        if not self.model:
            raise ModelError("请先配置模型名称。")
        return ChatModel(self.api_base, self.api_key, self.model)

    def status(self) -> dict:
        public = self.public()
        try:
            self.client()
        except ModelError as error:
            return {**public, "configured": False, "error": str(error)}
        return public

    @classmethod
    def from_env(cls) -> "Settings":
        settings = cls(
            os.environ.get("LIVO_API_BASE", DEFAULT_API_BASE).strip().rstrip("/"),
            os.environ.get("LIVO_MODEL", "").strip(),
            os.environ.get("LIVO_API_KEY", "").strip(),
        )
        try:
            settings.client()
        except ModelError:
            return cls()
        return settings


class LivoApp:
    def __init__(self, db: Path, character: dict, user: str):
        self.db = db
        self.character = character
        self.scope = (user, character["id"])
        self.embedding = EmbeddingModel.configured()
        self._settings = Settings.from_env()
        self._component_overrides: dict[str, Settings | None] = {}
        self._chat_lock = Lock()
        self._condition = Condition()
        self._next_run = monotonic()
        self._closed = False
        self._working = False
        self._embedding_working = False
        self._worker_error = ""
        self._embedding_error = ""
        self._force_consolidate = False

    def start(self):
        Thread(target=self._work, name="livo-memory", daemon=True).start()

    def close(self):
        with self._condition:
            self._closed = True
            self._condition.notify()

    def _component_settings(
        self, settings: Settings, overrides: dict[str, Settings | None], component: str
    ) -> tuple[Settings, bool]:
        if component in overrides:
            override = overrides[component]
            return (settings, True) if override is None else (override, False)
        return settings.component(component), not settings.component_has_env_override(component)

    def _public_components(self, settings: Settings, overrides: dict[str, Settings | None]) -> dict:
        components = {"role": settings.status()}
        for component in ("mind", "consolidator"):
            current, inherit = self._component_settings(settings, overrides, component)
            components[component] = {**current.status(), "inherit": inherit}
        return components

    def _agent(
        self, store: Store, settings: Settings | None = None, *,
        overrides: dict[str, Settings | None] | None = None, consolidation: bool = False,
    ) -> Agent:
        overrides = overrides or {}
        model = settings.client() if settings and not consolidation else None
        mind = self._component_settings(settings, overrides, "mind")[0].client() if settings and not consolidation else None
        consolidator = self._component_settings(settings, overrides, "consolidator")[0].client() if settings and consolidation else None
        return Agent(
            store, model, self.scope[0], self.character, embedding=self.embedding,
            mind_model=mind, consolidator=consolidator,
        )

    def state(self) -> dict:
        with Store(self.db) as store:
            turns = [asdict(turn) for turn in store.recent(*self.scope, limit=100)]
            memories = [asdict(memory) for memory in self._agent(store).states()]
            counts = store.pipeline_counts(*self.scope, EMBEDDING_INDEX)
        pending_count = counts["pending_count"]
        unindexed = counts["total_count"] - counts["indexed_count"]
        with self._condition:
            settings = self._settings
            components = self._public_components(settings, self._component_overrides)
            status = "idle"
            if self._working:
                status = "working"
            elif pending_count:
                if not components["consolidator"]["configured"]:
                    status = "blocked"
                else:
                    status = "error" if self._worker_error else "waiting"
            worker = {
                "pending": bool(pending_count),
                "status": status,
                "pending_count": pending_count,
                "threshold": CONSOLIDATION_THRESHOLD,
            }
            if status == "blocked":
                worker["error"] = components["consolidator"].get("error", "请配置记忆整理模型。")
            elif status == "error":
                worker["error"] = self._worker_error
            embedding_status = "idle"
            if self.embedding is None:
                embedding_status = "blocked"
            elif self._embedding_working:
                embedding_status = "working"
            elif self._embedding_error and unindexed:
                embedding_status = "error"
            elif unindexed:
                embedding_status = "waiting"
            embedding = {
                "configured": self.embedding is not None,
                "model": EMBEDDING_MODEL,
                "indexed_count": counts["indexed_count"],
                "total_count": counts["total_count"],
                "pending_count": unindexed,
                "status": embedding_status,
            }
            if embedding_status == "blocked":
                embedding["error"] = "请配置硅基流动 Embedding API Key。"
            elif embedding_status == "error":
                embedding["error"] = self._embedding_error
        return {
            "character": {key: self.character.get(key) for key in ("id", "name", "identity", "voice", "principles", "sources")},
            "slots": SLOTS,
            "turns": turns,
            "memories": memories,
            "settings": settings.public(),
            "worker": worker,
            "embedding": embedding,
            "components": components,
        }

    def state_history(self, entry_id: int) -> dict:
        with Store(self.db) as store:
            revisions = store.state_history(*self.scope, entry_id)
        if not revisions:
            raise RequestError(HTTPStatus.NOT_FOUND, "找不到这条记忆的版本记录。")
        return {"id": entry_id, "revisions": [asdict(revision) for revision in revisions]}

    def source(self, episode_id: int) -> dict:
        with Store(self.db) as store:
            found = store.episodes(*self.scope, [episode_id])
        if not found:
            raise RequestError(HTTPStatus.NOT_FOUND, "找不到这条对话来源。")
        return asdict(found[0])

    def chat(self, message: str) -> dict:
        with self._condition:
            settings = self._settings
            overrides = self._component_overrides
        if not settings.configured:
            raise RequestError(HTTPStatus.CONFLICT, "请先在模型设置里配置聊天模型。")
        if not self._chat_lock.acquire(blocking=False):
            raise RequestError(HTTPStatus.CONFLICT, "还有一条消息正在回复。")
        try:
            with Store(self.db) as store:
                agent = self._agent(store, settings, overrides=overrides)
                turn = agent.reply(message)
            with self._condition:
                # Leave a short window for nearby turns to enter the same batch.
                if not self._worker_error:
                    self._next_run = monotonic() + 3
                    self._condition.notify()
            return asdict(turn)
        finally:
            self._chat_lock.release()

    def _validated_settings(self, payload: dict, previous: Settings) -> Settings:
        api_base = payload.get("api_base")
        model = payload.get("model")
        api_key = payload.get("api_key", "")
        if not all(isinstance(value, str) for value in (api_base, model, api_key)):
            raise RequestError(HTTPStatus.BAD_REQUEST, "请填写有效的接口地址、模型和 API Key。")
        api_base = api_base.strip().rstrip("/")
        model = model.strip()
        api_key = api_key.strip()
        if not 1 <= len(model) <= 200 or len(api_base) > 500 or len(api_key) > 4096:
            raise RequestError(HTTPStatus.BAD_REQUEST, "请检查接口地址、模型和 API Key 的长度。")
        if any(not 33 <= ord(char) <= 126 for char in api_key):
            raise RequestError(HTTPStatus.BAD_REQUEST, "API Key 包含无效字符。")
        if not api_key and previous.api_base == api_base:
            api_key = previous.api_key
        settings = Settings(api_base, model, api_key)
        try:
            settings.client()
        except ModelError as error:
            raise RequestError(HTTPStatus.BAD_REQUEST, str(error)) from None
        if not settings.configured:
            raise RequestError(HTTPStatus.BAD_REQUEST, "远程模型接口需要 API Key。")
        return settings

    def update_settings(self, payload: dict) -> dict:
        components = payload.get("components", {})
        if not isinstance(components, dict) or set(components) - {"mind", "consolidator"}:
            raise RequestError(HTTPStatus.BAD_REQUEST, "模型组件配置无效。")
        with self._condition:
            settings = self._validated_settings(payload, self._settings)
            overrides = self._component_overrides.copy()
            for component, config in components.items():
                if not isinstance(config, dict) or type(config.get("inherit")) is not bool:
                    raise RequestError(HTTPStatus.BAD_REQUEST, "请指定组件是否继承聊天模型。")
                if config["inherit"]:
                    overrides[component] = None
                    continue
                previous, _ = self._component_settings(self._settings, self._component_overrides, component)
                overrides[component] = self._validated_settings(config, previous)
            self._settings = settings
            self._component_overrides = overrides
            self._worker_error = ""
            self._next_run = monotonic()
            self._condition.notify()
            return {**settings.public(), "components": self._public_components(settings, overrides)}

    def trigger(self):
        with self._condition:
            if not self._component_settings(self._settings, self._component_overrides, "consolidator")[0].status()["configured"]:
                raise RequestError(HTTPStatus.CONFLICT, "请先配置记忆整理模型。")
            self._worker_error = ""
            self._force_consolidate = True
            self._next_run = monotonic()
            self._condition.notify()

    def _work(self):
        while True:
            with self._condition:
                while not self._closed:
                    remaining = self._next_run - monotonic()
                    can_work = self.embedding is not None or self._component_settings(
                        self._settings, self._component_overrides, "consolidator"
                    )[0].status()["configured"]
                    if can_work and remaining <= 0:
                        break
                    self._condition.wait(timeout=max(remaining, 0) if can_work else None)
                if self._closed:
                    return
                settings = self._settings
                overrides = self._component_overrides
                force = self._force_consolidate
                self._force_consolidate = False
                self._next_run = monotonic() + 5

            processed = False
            embedding_error = worker_error = ""
            try:
                with Store(self.db) as store:
                    if self.embedding and store.unindexed_episodes(*self.scope, self.embedding.index_key, limit=1):
                        with self._condition:
                            self._embedding_working = True
                        try:
                            processed = bool(self._agent(store).index_pending())
                        except (ModelError, ValueError) as failure:
                            embedding_error = str(failure) if isinstance(failure, ModelError) else "向量索引校验失败。"
                        finally:
                            with self._condition:
                                self._embedding_working = False
                    pending = store.pending_states(*self.scope, limit=CONSOLIDATION_THRESHOLD)
                    if pending and (force or len(pending) >= CONSOLIDATION_THRESHOLD):
                        if self._component_settings(settings, overrides, "consolidator")[0].status()["configured"]:
                            with self._condition:
                                self._working = True
                            try:
                                processed = bool(self._agent(store, settings, overrides=overrides, consolidation=True).consolidate().turns) or processed
                            except (ModelError, ValueError) as failure:
                                worker_error = str(failure) if isinstance(failure, ModelError) else "记忆整理结果校验失败。"
            except (OSError, sqlite3.Error):
                worker_error = embedding_error = "读取或写入本地记忆时发生错误。"
            finally:
                with self._condition:
                    self._working = False
                    self._embedding_working = False
                    self._embedding_error = embedding_error
                    if settings is self._settings:
                        self._worker_error = worker_error
                        if worker_error:
                            self._force_consolidate = self._force_consolidate or force
                        if worker_error or embedding_error:
                            self._next_run = monotonic() + 15
                        elif processed:
                            self._next_run = monotonic()


class LocalServer(ThreadingHTTPServer):
    def __init__(self, port: int, app: LivoApp):
        super().__init__(("127.0.0.1", port), Handler)
        self.app = app
        self.allowed_hosts = {f"127.0.0.1:{self.server_port}", f"localhost:{self.server_port}"}
        if self.server_port == 80:
            self.allowed_hosts.update({"127.0.0.1", "localhost"})


class Handler(BaseHTTPRequestHandler):
    timeout = 15

    def do_GET(self):
        self._handle()

    def do_POST(self):
        self._handle()

    def _handle(self):
        try:
            self._check_request()
            target = urlsplit(self.path)
            if target.scheme or target.netloc:
                raise RequestError(HTTPStatus.BAD_REQUEST, "请求地址无效。")
            if self.command == "GET":
                self._get(target.path, target.query)
            else:
                self._post(target.path)
        except RequestError as error:
            self._send_json(error.status, {"error": str(error)})
        except ModelError as error:
            self._send_json(HTTPStatus.BAD_GATEWAY, {"error": str(error)})
        except (ValueError, OverflowError):
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "请求参数无效。"})
        except sqlite3.Error:
            self._send_json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "本地记忆暂时不可用。"})

    def _check_request(self):
        hosts = self.headers.get_all("Host", [])
        origins = self.headers.get_all("Origin", [])
        if len(hosts) != 1 or hosts[0] not in self.server.allowed_hosts:
            raise RequestError(HTTPStatus.FORBIDDEN, "请从本机地址打开此页面。")
        if origins and origins != [f"http://{hosts[0]}"]:
            raise RequestError(HTTPStatus.FORBIDDEN, "请求来源与页面地址不一致。")

    def _get(self, path: str, query: str):
        if path == "/api/state":
            self._send_json(HTTPStatus.OK, self.server.app.state())
        elif path in ("/api/source", "/api/state-history", "/api/trace"):
            values = parse_qs(query).get("id", [])
            if len(values) != 1 or not values[0].isascii() or not values[0].isdecimal():
                raise RequestError(HTTPStatus.BAD_REQUEST, "请提供有效的记录 ID。")
            entry_id = int(values[0])
            if not 0 < entry_id < 2**63:
                raise RequestError(HTTPStatus.BAD_REQUEST, "记录 ID 无效。")
            if path == "/api/state-history":
                result = self.server.app.state_history(entry_id)
            else:
                result = self.server.app.source(entry_id)
                if path == "/api/trace":
                    result = {"id": entry_id, "trace": result["trace"]}
            self._send_json(HTTPStatus.OK, result)
        elif path in STATIC_FILES:
            filename, content_type = STATIC_FILES[path]
            try:
                body = (WEB_ROOT / filename).read_bytes()
            except FileNotFoundError:
                raise RequestError(HTTPStatus.NOT_FOUND, "页面文件缺失。") from None
            self._send(HTTPStatus.OK, body, content_type)
        else:
            raise RequestError(HTTPStatus.NOT_FOUND, "找不到这个页面。")

    def _post(self, path: str):
        if path not in ("/api/chat", "/api/settings", "/api/consolidate"):
            raise RequestError(HTTPStatus.NOT_FOUND, "找不到这个接口。")
        payload = self._read_json()
        if path == "/api/chat":
            message = payload.get("message")
            if not isinstance(message, str) or not 1 <= len(message.strip()) <= 4000:
                raise RequestError(HTTPStatus.BAD_REQUEST, "请输入 1 至 4000 个字符的消息。")
            self._send_json(HTTPStatus.OK, self.server.app.chat(message.strip()))
        elif path == "/api/settings":
            self._send_json(HTTPStatus.OK, self.server.app.update_settings(payload))
        else:
            self.server.app.trigger()
            self._send_json(HTTPStatus.ACCEPTED, {"accepted": True})

    def _read_json(self) -> dict:
        if self.headers.get_content_type() != "application/json" or self.headers.get("Transfer-Encoding"):
            raise RequestError(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "此接口只接收 JSON。")
        lengths = self.headers.get_all("Content-Length", [])
        if len(lengths) != 1 or not lengths[0].isascii() or not lengths[0].isdecimal():
            raise RequestError(HTTPStatus.BAD_REQUEST, "请求长度无效。")
        size = int(lengths[0])
        if not 1 <= size <= 32768:
            raise RequestError(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "请求内容过长。")
        try:
            body = self.rfile.read(size).decode("utf-8")
            payload = json.loads(body)
        except (ValueError, RecursionError, TimeoutError):
            raise RequestError(HTTPStatus.BAD_REQUEST, "请求需要有效的 UTF-8 JSON。") from None
        if not isinstance(payload, dict):
            raise RequestError(HTTPStatus.BAD_REQUEST, "请求需要一个 JSON 对象。")
        return payload

    def _send_json(self, status: HTTPStatus, payload: dict):
        body = json.dumps(payload, ensure_ascii=True).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8")

    def _send(self, status: HTTPStatus, body: bytes, content_type: str):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def log_message(self, *_):
        pass


def main() -> int:
    parser = ArgumentParser(description="MindMem 本地角色网页聊天")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--db", type=Path, default=ROOT / "data" / "livo.sqlite3")
    parser.add_argument("--character", type=Path, default=DEFAULT_CHARACTER)
    parser.add_argument("--user", default="local")
    args = parser.parse_args()
    user = args.user.strip()
    if not user or not 0 <= args.port <= 65535:
        parser.error("请提供有效的用户标识和端口。")

    try:
        character = load_character(args.character)
        args.db.parent.mkdir(parents=True, exist_ok=True)
        with Store(args.db):
            pass
        app = LivoApp(args.db, character, user)
        with LocalServer(args.port, app) as server:
            app.start()
            print(f"{character['name']}在 http://127.0.0.1:{server.server_port}", flush=True)
            try:
                server.serve_forever()
            finally:
                app.close()
    except KeyboardInterrupt:
        return 0
    except (OSError, ValueError, sqlite3.Error) as error:
        print(f"启动失败 · {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
