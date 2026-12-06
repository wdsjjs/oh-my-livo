"""Exercise the social HTTP application with independent account sessions."""

from http.cookiejar import CookieJar
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic, sleep
import unittest
from urllib.error import HTTPError
from urllib.request import HTTPCookieProcessor, ProxyHandler, Request, build_opener

from social_server import SocialServer
from social_service import SocialService


PUBLIC_MEMORY = "正在学习摄影"
PRIVATE_MEMORY = "私人茶饮偏好"
RELATIONSHIP_MEMORY = "私人关系约定"
PASSWORD = "synthetic-password"


class SyntheticSocialModel:
    def __init__(self):
        self.clone_calls = []

    def complete(self, system, payload, *, as_json=False):
        is_clone = payload["character"]["id"].startswith("clone:")
        if is_clone:
            self.clone_calls.append(payload)
        if as_json and "available_slots" in payload:
            selections = []
            if is_clone:
                for slot in payload["available_slots"]:
                    indices = [entry["index"] for entry in slot["entries"]
                               if entry.get("text") == PUBLIC_MEMORY]
                    if indices:
                        selection = {"id": slot["id"]}
                        if slot["type"] == "structured":
                            selection["c"] = indices
                        selections.append(selection)
            return json.dumps({"thinking": "", "selected_slots": selections})
        if as_json and "new_turns" in payload:
            turn = payload["new_turns"][0]
            updates = []
            for slot, text in (
                ("user.goal", PUBLIC_MEMORY),
                ("user.preference.life", PRIVATE_MEMORY),
                ("relationship.framework", RELATIONSHIP_MEMORY),
            ):
                updates.append({
                    "slot": slot, "key": text, "text": text,
                    "source_ids": [turn["id"]], "attribution": "explicit",
                    "temporal_scope": "当前", "status": "active",
                })
            return json.dumps({"updates": updates})
        if is_clone:
            if any(memory["text"] == PUBLIC_MEMORY for memory in payload["selected_memories"]):
                return "主人正在学习摄影。"
            return "这次没有相关的主人授权信息。"
        return "已经记下。"


class TestSocialAPI(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.model = SyntheticSocialModel()
        self.service = SocialService(
            Path(self.temp.name) / "social.sqlite3",
            model=self.model,
            load_environment=False,
        )
        self.server = SocialServer(0, self.service)
        self.addCleanup(self.server.server_close)
        self.thread = Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.thread.join, 2)
        self.addCleanup(self.server.shutdown)
        self.service.start()
        self.addCleanup(self.service.close)
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    @staticmethod
    def client():
        return build_opener(ProxyHandler({}), HTTPCookieProcessor(CookieJar()))

    def request(self, client, path, payload=None, *, code=200):
        data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request = Request(
            self.base + path, data=data,
            headers={} if payload is None else {"Content-Type": "application/json"},
        )
        try:
            response = client.open(request, timeout=5)
        except HTTPError as error:
            response = error
        with response:
            body = json.loads(response.read())
            self.assertEqual(response.status, code, body)
            return body, response.headers

    def register(self, client, username):
        response, headers = self.request(client, "/api/register", {
            "username": username, "display_name": username, "password": PASSWORD,
        }, code=201)
        self.assertIn("HttpOnly", headers["Set-Cookie"])
        self.assertIn("SameSite=Strict", headers["Set-Cookie"])
        self.assertNotIn("password", response["account"])
        return response["account"]["id"]

    def test_account_assistant_session_and_isolation(self):
        alice, bob = self.client(), self.client()
        self.assertEqual(self.request(alice, "/api/session")[0], {"account": None})
        self.request(alice, "/api/assistant", code=401)
        alice_id = self.register(alice, "alice")
        bob_id = self.register(bob, "bob")
        self.assertNotEqual(alice_id, bob_id)
        self.request(alice, "/api/assistant/chat", {"message": "Alice 的私人对话"})
        self.request(bob, "/api/assistant/chat", {"message": "Bob 的私人对话"})
        alice_turns = self.request(alice, "/api/assistant")[0]["turns"]
        bob_turns = self.request(bob, "/api/assistant")[0]["turns"]
        self.assertEqual([turn["user_text"] for turn in alice_turns], ["Alice 的私人对话"])
        self.assertEqual([turn["user_text"] for turn in bob_turns], ["Bob 的私人对话"])
        self.request(alice, "/api/logout", {})
        self.assertEqual(self.request(alice, "/api/session")[0], {"account": None})
        self.request(alice, "/api/assistant", code=401)
        login = self.request(alice, "/api/login", {"username": "alice", "password": PASSWORD})[0]
        self.assertEqual(login["account"]["id"], alice_id)
        self.assertEqual(self.request(alice, "/api/assistant")[0]["turns"], alice_turns)

    def test_authorized_feed_clone_and_revocation(self):
        alice, bob, carol = self.client(), self.client(), self.client()
        self.request(alice, "/api/feed", code=401)
        alice_id = self.register(alice, "alice")
        bob_id = self.register(bob, "bob")
        self.register(carol, "carol")

        self.request(alice, "/api/assistant/chat", {
            "message": f"{PUBLIC_MEMORY}；{PRIVATE_MEMORY}；{RELATIONSHIP_MEMORY}",
        })
        self.request(alice, "/api/assistant/consolidate", {}, code=202)
        deadline = monotonic() + 5
        while True:
            own_memory = self.request(alice, "/api/sharing")[0]
            if any(memory["text"] == PUBLIC_MEMORY for memory in own_memory["memories"]):
                break
            self.assertLess(monotonic(), deadline, "后台整理未在预期时间内完成")
            sleep(0.05)
        self.assertEqual(own_memory["rules"]["user.goal"]["visibility"], "private")
        self.assertEqual(self.request(bob, "/api/sharing")[0]["memories"], [])
        self.request(alice, "/api/sharing", {
            "slot": "user.goal", "visibility": "selected",
            "allowed_account_ids": [bob_id],
        })
        self.request(alice, "/api/sharing", {
            "slot": "relationship.framework", "visibility": "public",
        }, code=400)

        self.assertEqual(self.request(bob, "/api/feed")[0]["updates"], [])
        self.request(bob, "/api/friends/request", {"username": "alice"})
        self.assertEqual(self.request(alice, "/api/friends")[0]["incoming"][0]["id"], bob_id)
        self.assertEqual(self.request(bob, "/api/feed")[0]["updates"], [])
        self.request(alice, "/api/friends/respond", {"requester_id": bob_id, "accept": True})
        self.assertEqual(self.request(bob, "/api/friends")[0]["friends"][0]["id"], alice_id)
        feed = self.request(bob, "/api/feed")[0]["updates"]
        self.assertEqual([entry["text"] for entry in feed], [PUBLIC_MEMORY])
        self.assertEqual(self.request(carol, "/api/feed")[0]["updates"], [])

        clone_path = f"/api/clone?owner_id={alice_id}"
        self.request(bob, clone_path, code=403)
        self.request(alice, "/api/clone-settings", {"enabled": True})
        self.request(carol, clone_path, code=403)
        self.request(bob, "/api/clone", code=400)
        profile = self.request(bob, clone_path)[0]["profile"]
        self.assertEqual([entry["text"] for entry in profile], [PUBLIC_MEMORY])
        response = self.request(bob, "/api/clone/chat", {
            "owner_id": alice_id, "message": "最近在忙什么？",
        })[0]
        self.assertEqual(response["text"], "主人正在学习摄影。")
        self.assertTrue(self.model.clone_calls)
        for payload in self.model.clone_calls:
            context = json.dumps(payload, ensure_ascii=False)
            self.assertNotIn(PRIVATE_MEMORY, context)
            self.assertNotIn(RELATIONSHIP_MEMORY, context)
        self.assertEqual(self.request(bob, "/api/conversations")[0]["conversations"][0]["id"], alice_id)
        self.assertEqual(self.request(alice, "/api/visits")[0]["visits"][0]["id"], bob_id)
        self.assertEqual(self.request(carol, "/api/visits")[0]["visits"], [])
        self.assertEqual(self.request(bob, clone_path)[0]["turns"][0]["user_text"], "最近在忙什么？")

        self.request(alice, "/api/sharing", {"slot": "user.goal", "visibility": "private"})
        self.assertEqual(self.request(bob, "/api/feed")[0]["updates"], [])
        self.assertEqual(self.request(bob, clone_path)[0]["profile"], [])
        calls_before = len(self.model.clone_calls)
        response = self.request(bob, "/api/clone/chat", {
            "owner_id": alice_id, "message": "现在还有什么近况？",
        })[0]
        self.assertEqual(response["text"], "这次没有相关的主人授权信息。")
        for payload in self.model.clone_calls[calls_before:]:
            self.assertNotIn(PUBLIC_MEMORY, json.dumps(payload, ensure_ascii=False))
        self.request(alice, "/api/clone-settings", {"enabled": False})
        self.request(bob, clone_path, code=403)
        self.request(bob, "/api/clone/chat", {"owner_id": alice_id, "message": "你好"}, code=403)
        self.assertEqual(self.request(bob, "/api/conversations")[0]["conversations"], [])

    def test_discovery_opt_in_and_identity_only_recommendations(self):
        alice, bob, carol, zara = (self.client() for _ in range(4))
        self.request(alice, "/api/discover-settings", code=401)
        self.request(alice, "/api/recommendations", code=401)
        alice_id = self.register(alice, "alice")
        bob_id = self.register(bob, "bob")
        self.register(carol, "carol")
        zara_id = self.register(zara, "zara")
        self.assertEqual(self.request(alice, "/api/discover-settings")[0], {"enabled": False})
        self.assertEqual(self.request(alice, "/api/recommendations")[0], {"recommendations": []})

        self.request(alice, "/api/friends/request", {"username": "bob"})
        self.request(bob, "/api/friends/respond", {"requester_id": alice_id, "accept": True})
        self.request(bob, "/api/friends/request", {"username": "zara"})
        self.request(zara, "/api/friends/respond", {"requester_id": bob_id, "accept": True})
        for client in (bob, carol, zara):
            self.assertEqual(self.request(client, "/api/discover-settings", {"enabled": True})[0],
                             {"enabled": True})
        self.request(zara, "/api/discover-settings", {"enabled": "yes"}, code=400)
        recommendations = self.request(alice, "/api/recommendations")[0]["recommendations"]
        self.assertEqual([entry["username"] for entry in recommendations], ["zara", "carol"])
        self.assertTrue(all(set(entry) == {"id", "username", "display_name"}
                            for entry in recommendations))
        self.assertEqual(self.request(alice, "/api/friends")[0]["friends"][0]["id"], bob_id)
        self.request(alice, f"/api/clone?owner_id={zara_id}", code=403)

        self.request(zara, "/api/discover-settings", {"enabled": False})
        recommendations = self.request(alice, "/api/recommendations")[0]["recommendations"]
        self.assertEqual([entry["username"] for entry in recommendations], ["carol"])
        self.request(alice, "/api/friends/request", {"username": "carol"})
        self.assertEqual(self.request(alice, "/api/recommendations")[0]["recommendations"], [])


if __name__ == "__main__":
    unittest.main()
