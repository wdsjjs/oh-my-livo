"""Local HTTP transport for the livo social application."""

from argparse import ArgumentParser
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sqlite3
import sys
from urllib.parse import parse_qs, urlsplit

from model import ModelError
from social_service import SocialRequestError, SocialService
from social_store import SocialError


ROOT = Path(__file__).resolve().parent
WEB_ROOT = ROOT / "social_web"
SESSION_COOKIE = "livo_session"
SESSION_MAX_AGE = 30 * 24 * 60 * 60
STATIC_FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/social.css": ("social.css", "text/css; charset=utf-8"),
    "/social.js": ("social.js", "text/javascript; charset=utf-8"),
}


class SocialServer(ThreadingHTTPServer):
    def __init__(self, port: int, service: SocialService):
        super().__init__(("127.0.0.1", port), SocialHandler)
        self.service = service
        self.allowed_hosts = {f"127.0.0.1:{self.server_port}", f"localhost:{self.server_port}"}
        if self.server_port == 80:
            self.allowed_hosts.update({"127.0.0.1", "localhost"})


class SocialHandler(BaseHTTPRequestHandler):
    timeout = 30

    def do_GET(self):
        self._handle_request()

    def do_POST(self):
        self._handle_request()

    def _handle_request(self):
        try:
            self._check_request()
            target = urlsplit(self.path)
            if target.scheme or target.netloc:
                raise SocialRequestError(HTTPStatus.BAD_REQUEST, "请求地址无效。")
            if self.command == "GET":
                self._get(target.path, target.query)
            else:
                self._post(target.path)
        except SocialRequestError as error:
            self._send_json(error.status, {"error": str(error)})
        except SocialError as error:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(error)})
        except ModelError as error:
            self._send_json(HTTPStatus.BAD_GATEWAY, {"error": str(error)})
        except (ValueError, OverflowError):
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "请求参数无效。"})
        except sqlite3.Error:
            self._send_json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "本地服务暂时不可用。"})

    def _check_request(self):
        hosts = self.headers.get_all("Host", [])
        origins = self.headers.get_all("Origin", [])
        if len(hosts) != 1 or hosts[0] not in self.server.allowed_hosts:
            raise SocialRequestError(HTTPStatus.FORBIDDEN, "请从本机地址打开此页面。")
        if origins and origins != [f"http://{hosts[0]}"]:
            raise SocialRequestError(HTTPStatus.FORBIDDEN, "请求来源与页面地址不一致。")
        if self.headers.get("Sec-Fetch-Site") == "cross-site":
            raise SocialRequestError(HTTPStatus.FORBIDDEN, "不允许跨站请求。")

    def _session_token(self) -> str | None:
        values = self.headers.get_all("Cookie", [])
        if len(values) != 1:
            return None
        cookie = SimpleCookie()
        try:
            cookie.load(values[0])
        except CookieError:
            return None
        morsel = cookie.get(SESSION_COOKIE)
        return morsel.value if morsel else None

    def _session_account(self) -> dict | None:
        token = self._session_token()
        return self.server.service.account_for(token) if token else None

    def _authenticated_account_id(self) -> str:
        account = self._session_account()
        if not account:
            raise SocialRequestError(HTTPStatus.UNAUTHORIZED, "请先登录。")
        return account["id"]

    def _get(self, path: str, query: str):
        if path == "/api/session":
            self._send_json(HTTPStatus.OK, {"account": self._session_account()})
        elif path == "/api/assistant":
            account_id = self._authenticated_account_id()
            self._send_json(HTTPStatus.OK, self.server.service.assistant_state(account_id))
        elif path == "/api/sharing":
            account_id = self._authenticated_account_id()
            self._send_json(HTTPStatus.OK, self.server.service.sharing(account_id))
        elif path == "/api/friends":
            account_id = self._authenticated_account_id()
            self._send_json(HTTPStatus.OK, self.server.service.friends(account_id))
        elif path == "/api/feed":
            account_id = self._authenticated_account_id()
            self._send_json(HTTPStatus.OK, self.server.service.feed(account_id))
        elif path == "/api/discover-settings":
            account_id = self._authenticated_account_id()
            self._send_json(HTTPStatus.OK, self.server.service.discover_settings(account_id))
        elif path == "/api/recommendations":
            account_id = self._authenticated_account_id()
            self._send_json(HTTPStatus.OK, self.server.service.recommendations(account_id))
        elif path == "/api/clone-settings":
            account_id = self._authenticated_account_id()
            self._send_json(HTTPStatus.OK, self.server.service.clone_settings(account_id))
        elif path == "/api/clone":
            account_id = self._authenticated_account_id()
            values = parse_qs(query, keep_blank_values=True, strict_parsing=True, max_num_fields=16)
            owners = values.get("owner_id", [])
            if len(owners) != 1:
                raise SocialRequestError(HTTPStatus.BAD_REQUEST, "请提供有效的分身所有者。")
            owner_id = self._required_text({"owner_id": owners[0]}, "owner_id", 128)
            self._send_json(HTTPStatus.OK, self.server.service.clone_state(account_id, owner_id))
        elif path == "/api/conversations":
            account_id = self._authenticated_account_id()
            self._send_json(HTTPStatus.OK, self.server.service.conversations(account_id))
        elif path == "/api/visits":
            account_id = self._authenticated_account_id()
            self._send_json(HTTPStatus.OK, self.server.service.visits(account_id))
        elif path in STATIC_FILES:
            self._static_file(path)
        else:
            raise SocialRequestError(HTTPStatus.NOT_FOUND, "找不到这个页面。")

    def _post(self, path: str):
        if path not in {
            "/api/register", "/api/login", "/api/logout",
            "/api/assistant/chat", "/api/assistant/consolidate", "/api/sharing",
            "/api/friends/request", "/api/friends/respond", "/api/friends/remove",
            "/api/clone-settings", "/api/clone/chat",
            "/api/discover-settings",
        }:
            raise SocialRequestError(HTTPStatus.NOT_FOUND, "找不到这个接口。")
        payload = self._read_json()
        service = self.server.service
        if path in {"/api/register", "/api/login"}:
            username = self._required_text(payload, "username", 128)
            password = self._required_text(payload, "password", 1024, trim=False)
            if path == "/api/register":
                display_name = self._required_text(payload, "display_name", 128)
                account, token = service.register(username, display_name, password)
            else:
                account, token = service.login(username, password)
            previous = self._session_token()
            if previous:
                service.logout(previous)
            status = HTTPStatus.CREATED if path == "/api/register" else HTTPStatus.OK
            self._send_json(status, {"account": account}, cookie=self._session_cookie(token))
        elif path == "/api/logout":
            token = self._session_token()
            if token:
                service.logout(token)
            self._send_json(HTTPStatus.OK, {"account": None}, cookie=self._session_cookie(""))
        else:
            account_id = self._authenticated_account_id()
            if path == "/api/assistant/chat":
                message = self._required_text(payload, "message", 4000)
                self._send_json(HTTPStatus.OK, service.assistant_chat(account_id, message))
            elif path == "/api/sharing":
                slot = self._required_text(payload, "slot", 128)
                visibility = self._required_text(payload, "visibility", 32)
                allowed = payload.get("allowed_account_ids", [])
                if not isinstance(allowed, list) or any(
                    not isinstance(item, str) or not 1 <= len(item) <= 128 for item in allowed
                ):
                    raise SocialRequestError(HTTPStatus.BAD_REQUEST, "请填写有效的授权账户。")
                self._send_json(
                    HTTPStatus.OK, service.set_sharing(account_id, slot, visibility, allowed)
                )
            elif path == "/api/friends/request":
                username = self._required_text(payload, "username", 128)
                self._send_json(HTTPStatus.OK, service.request_friend(account_id, username))
            elif path == "/api/friends/respond":
                requester_id = self._required_text(payload, "requester_id", 128)
                accept = payload.get("accept")
                if not isinstance(accept, bool):
                    raise SocialRequestError(HTTPStatus.BAD_REQUEST, "请明确是否接受好友申请。")
                self._send_json(HTTPStatus.OK, service.respond_friend(account_id, requester_id, accept))
            elif path == "/api/friends/remove":
                other_id = self._required_text(payload, "other_id", 128)
                self._send_json(HTTPStatus.OK, service.remove_friend(account_id, other_id))
            elif path == "/api/clone-settings":
                enabled = payload.get("enabled")
                if not isinstance(enabled, bool):
                    raise SocialRequestError(HTTPStatus.BAD_REQUEST, "请明确是否启用数字分身。")
                self._send_json(HTTPStatus.OK, service.set_clone_settings(account_id, enabled))
            elif path == "/api/discover-settings":
                enabled = payload.get("enabled")
                if not isinstance(enabled, bool):
                    raise SocialRequestError(HTTPStatus.BAD_REQUEST, "请明确是否启用好友发现。")
                self._send_json(HTTPStatus.OK, service.set_discover_settings(account_id, enabled))
            elif path == "/api/clone/chat":
                owner_id = self._required_text(payload, "owner_id", 128)
                message = self._required_text(payload, "message", 4000)
                self._send_json(HTTPStatus.OK, service.clone_chat(account_id, owner_id, message))
            else:
                self._send_json(HTTPStatus.ACCEPTED, service.request_consolidation(account_id))

    @staticmethod
    def _session_cookie(token: str) -> str:
        cookie = SimpleCookie()
        cookie[SESSION_COOKIE] = token
        morsel = cookie[SESSION_COOKIE]
        morsel["path"] = "/"
        morsel["httponly"] = True
        morsel["samesite"] = "Strict"
        morsel["max-age"] = SESSION_MAX_AGE if token else 0
        return morsel.OutputString()

    @staticmethod
    def _required_text(payload: dict, key: str, maximum: int, *, trim: bool = True) -> str:
        value = payload.get(key)
        if not isinstance(value, str):
            raise SocialRequestError(HTTPStatus.BAD_REQUEST, "请填写有效的请求参数。")
        if trim:
            value = value.strip()
        if not 1 <= len(value) <= maximum:
            raise SocialRequestError(HTTPStatus.BAD_REQUEST, "输入内容长度无效。")
        return value

    def _read_json(self) -> dict:
        if self.headers.get_content_type() != "application/json" or self.headers.get("Transfer-Encoding"):
            raise SocialRequestError(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "此接口只接收 JSON。")
        lengths = self.headers.get_all("Content-Length", [])
        if len(lengths) != 1 or not lengths[0].isascii() or not lengths[0].isdecimal():
            raise SocialRequestError(HTTPStatus.BAD_REQUEST, "请求长度无效。")
        if len(lengths[0]) > 10:
            raise SocialRequestError(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "请求内容过长。")
        size = int(lengths[0])
        if not 1 <= size <= 32768:
            raise SocialRequestError(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "请求内容过长。")
        try:
            data = self.rfile.read(size)
            if len(data) != size:
                raise ValueError("Incomplete body")
            payload = json.loads(data.decode("utf-8"))
        except (ValueError, RecursionError, TimeoutError):
            raise SocialRequestError(HTTPStatus.BAD_REQUEST, "请求需要有效的 UTF-8 JSON。") from None
        if not isinstance(payload, dict):
            raise SocialRequestError(HTTPStatus.BAD_REQUEST, "请求需要一个 JSON 对象。")
        return payload

    def _static_file(self, path: str):
        filename, content_type = STATIC_FILES[path]
        try:
            body = (WEB_ROOT / filename).read_bytes()
        except FileNotFoundError:
            if filename == "index.html":
                self._send(
                    HTTPStatus.OK, "Livo 社交服务已启动。".encode("utf-8"), "text/plain; charset=utf-8"
                )
                return
            raise SocialRequestError(HTTPStatus.NOT_FOUND, "找不到这个页面。") from None
        self._send(HTTPStatus.OK, body, content_type)

    def _send_json(self, status: HTTPStatus, payload: dict, *, cookie: str | None = None):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8", cookie=cookie)

    def _send(self, status: HTTPStatus, body: bytes, content_type: str, *, cookie: str | None = None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def log_message(self, *_):
        pass


def main() -> int:
    parser = ArgumentParser(description="Livo 本地社交服务")
    parser.add_argument("--port", type=int, default=8780)
    parser.add_argument("--db", type=Path, default=ROOT / "data" / "social.sqlite3")
    args = parser.parse_args()
    if not 0 <= args.port <= 65535:
        parser.error("请提供有效端口。")

    try:
        args.db.parent.mkdir(parents=True, exist_ok=True)
        service = SocialService(args.db)
        with SocialServer(args.port, service) as server:
            service.start()
            try:
                print(f"Livo 在 http://127.0.0.1:{server.server_port}", flush=True)
                server.serve_forever()
            finally:
                service.close()
    except KeyboardInterrupt:
        return 0
    except (OSError, ValueError, sqlite3.Error) as error:
        print(f"启动失败 · {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
