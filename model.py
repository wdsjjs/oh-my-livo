"""Small client for an OpenAI-compatible chat completions endpoint."""

from __future__ import annotations

import http.client
import json
import os
import re
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


DEFAULT_API_BASE = "https://new-api.uda.cn/v1"


class ModelError(RuntimeError):
    """An error safe to display without exposing credentials or conversation text."""


def parse_object(text: str) -> dict:
    """Accept an object directly or wrapped in a single Markdown code fence."""
    text = text.strip()
    fence = re.fullmatch(r"```(?:json)?[^\S\r\n]*\r?\n(.*?)\r?\n```", text, re.I | re.S)
    if fence:
        text = fence.group(1)
    try:
        value = json.loads(text)
    except (ValueError, RecursionError):
        raise ModelError("模型返回的 JSON 无法解析。") from None
    if not isinstance(value, dict):
        raise ModelError("模型应返回一个 JSON 对象。")
    return value


class _RejectRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Keep the bearer token and any request body at the configured endpoint.
        return None


def _json_text(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _chat_messages(system: str, payload: dict) -> list[dict[str, str]]:
    """Encode dialogue using its actual roles and place the current request last."""
    current = payload.get("current")
    recent = payload.get("recent")
    if not isinstance(current, str) or not isinstance(recent, list):
        return [{"role": "system", "content": system}, {"role": "user", "content": _json_text(payload)}]
    context = {key: value for key, value in payload.items() if key not in {"current", "recent"}}
    messages = [{"role": "system", "content": system + "\n以下是回复所依据的参考数据：\n" + _json_text(context)
                 + "\n接下来是历史对话，最后一条用户消息是本轮需要回答的内容。"}]
    for turn in recent:
        messages.extend([
            {"role": "user", "content": turn["user_text"]},
            {"role": "assistant", "content": turn["reply"]},
        ])
    messages.append({"role": "user", "content": current})
    return messages


def _mind_payload(payload: dict) -> dict:
    """Only the numbered catalog references are selectable; omit internal storage metadata."""
    slots = []
    for slot in payload["available_slots"]:
        entries = []
        for entry in slot["entries"]:
            content = {key: entry[key] for key in ("index", "text", "user_text", "reply", "created_at") if key in entry}
            for field in ("key", "temporal_scope", "attribution", "status"):
                value = entry.get(field)
                if value and value not in (slot["label"], "explicit", "active"):
                    content[field] = value
            entries.append(content)
        slots.append({"id": slot["id"], "slot": slot["slot"], "label": slot["label"], "type": slot["type"],
                      "entries": entries})
    compact = {key: value for key, value in payload.items() if key not in {"available_slots", "current"}}
    compact["available_slots"] = slots
    compact["current"] = payload["current"]
    return compact


def _mind_response_format(payload: dict) -> dict:
    variants = []
    for slot in payload["available_slots"]:
        entries = slot["entries"]
        if not entries:
            continue
        props = {"id": {"type": "integer", "enum": [slot["id"]]}}
        required = ["id"]
        if slot["type"] == "structured":
            props["c"] = {"type": "array", "items": {"type": "integer", "enum": list(range(len(entries)))},
                          "minItems": 1, "maxItems": min(8, len(entries)), "uniqueItems": True}
            required.append("c")
        variants.append({"type": "object", "properties": props, "required": required, "additionalProperties": False})
    selected = {"type": "array", "maxItems": payload["selection_config"]["max_selected"]}
    if variants:
        selected["items"] = {"oneOf": variants}
    else:
        selected["maxItems"] = 0
        selected["items"] = {"type": "object"}
    schema = {"type": "object", "properties": {"thinking": {"type": "string", "maxLength": 400},
                                                "selected_slots": selected},
              "required": ["thinking", "selected_slots"], "additionalProperties": False}
    return {"type": "json_schema", "json_schema": {"name": "mind_decision", "schema": schema, "strict": True}}


class ChatModel:
    def __init__(self, api_base: str, api_key: str, model: str, *, timeout: float = 60):
        try:
            base = urlsplit(api_base)
            valid_base = (
                base.scheme in ("https", "http")
                and base.hostname
                and base.username is None
                and not base.query
                and not base.fragment
            )
            base.port  # Validate an explicitly configured port.
        except ValueError:
            valid_base = False
        if not valid_base or any(char.isspace() for char in api_base):
            raise ModelError("请将 LIVO_API_BASE 设置为有效的 HTTP 或 HTTPS API 根地址。")
        if not api_key and base.hostname not in {"localhost", "127.0.0.1", "::1"}:
            raise ModelError("使用远程模型时，请设置 LIVO_API_KEY。")
        self._endpoint = api_base.rstrip("/") + "/chat/completions"
        self._local = base.hostname in {"localhost", "127.0.0.1", "::1"}
        self._api_key = api_key
        self._model = model
        self._timeout = timeout
        self._opener = build_opener(_RejectRedirects())

    @classmethod
    def from_env(cls) -> ChatModel:
        api_key = os.environ.get("LIVO_API_KEY", "").strip()
        model = os.environ.get("LIVO_MODEL", "").strip()
        if not model:
            raise ModelError("请先设置 LIVO_MODEL。")
        api_base = os.environ.get("LIVO_API_BASE", DEFAULT_API_BASE).strip()
        return cls(api_base, api_key, model)

    def complete(self, system: str, payload: dict, *, as_json: bool = False) -> str:
        if as_json:
            system += "\n只输出一个有效的 JSON 对象。"
        try:
            is_mind_call = as_json and "available_slots" in payload and "selection_config" in payload
            model_payload = _mind_payload(payload) if is_mind_call else payload
            body = {
                "model": self._model,
                "messages": ([
                    {"role": "system", "content": system},
                    {"role": "user", "content": _json_text(model_payload)},
                ] if as_json else _chat_messages(system, model_payload)),
            }
            if as_json and self._local:
                body["response_format"] = _mind_response_format(model_payload) if is_mind_call else {"type": "json_object"}
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        except (TypeError, ValueError, RecursionError):
            raise ModelError("模型请求无法编码为 JSON。") from None
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        request = Request(self._endpoint, data=data, headers=headers, method="POST")
        try:
            with self._opener.open(request, timeout=self._timeout) as response:
                raw = response.read()
        except HTTPError as error:
            error.close()
            raise ModelError(f"模型接口返回 HTTP {error.code}。") from None
        except (URLError, OSError, http.client.HTTPException, ValueError):
            raise ModelError("连接模型接口失败。请检查网关地址与网络。") from None

        try:
            message = json.loads(raw)["choices"][0]["message"]["content"]
        except (ValueError, TypeError, KeyError, IndexError, RecursionError):
            raise ModelError("模型接口返回了无法读取的聊天结果。") from None
        if not isinstance(message, str) or not message.strip():
            raise ModelError("模型接口没有返回文本。")
        return message.strip()


def component_model(component: str, fallback: ChatModel) -> ChatModel:
    """Select a component's model and API independently, with a shared-model default."""
    prefix = "LIVO_" + component.upper() + "_"
    default_base = fallback._endpoint.removesuffix("/chat/completions")
    base = os.environ.get(prefix + "API_BASE", default_base).strip().rstrip("/")
    model = os.environ.get(prefix + "MODEL", fallback._model).strip()
    api_key = os.environ.get(prefix + "API_KEY")
    if api_key is None:
        api_key = fallback._api_key if base == default_base else ""
    if not model:
        raise ModelError(f"请检查 {prefix}MODEL。")
    if base == default_base and model == fallback._model and api_key.strip() == fallback._api_key:
        return fallback
    return ChatModel(base, api_key.strip(), model)
