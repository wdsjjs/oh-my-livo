"""SiliconFlow BGE-M3 text embeddings and local credential resolution."""

from __future__ import annotations

import http.client
import json
from math import isfinite
import os
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener

from model import ModelError, _RejectRedirects


EMBEDDING_MODEL = "BAAI/bge-m3"
EMBEDDING_ENDPOINT = "https://api.siliconflow.cn/v1/embeddings"
EMBEDDING_INDEX = "siliconflow/BAAI/bge-m3/episode-v1"
DIMENSION = 1024


class EmbeddingModel:
    index_key = EMBEDDING_INDEX

    def __init__(self, api_key: str, *, timeout: float = 20):
        self._api_key = api_key
        self._timeout = timeout
        self._opener = build_opener(_RejectRedirects())

    @classmethod
    def configured(cls) -> EmbeddingModel | None:
        key = os.environ.get("LIVO_EMBEDDING_API_KEY", "").strip()
        if not key:
            local = Path(__file__).resolve().parent / ".env"
            if local.is_file():
                for line in local.read_text(encoding="utf-8").splitlines():
                    name, separator, value = line.partition("=")
                    if separator and name.strip() == "LIVO_EMBEDDING_API_KEY":
                        key = value.strip()
                        break
        return cls(key) if key else None

    def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts or len(texts) > 20 or any(not text.strip() for text in texts):
            raise ModelError("向量输入需要 1 至 20 条非空文本。")
        request = Request(EMBEDDING_ENDPOINT, data=json.dumps({
            "model": EMBEDDING_MODEL,
            "input": texts,
            "encoding_format": "float",
        }, ensure_ascii=False).encode("utf-8"), headers={
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }, method="POST")
        try:
            with self._opener.open(request, timeout=self._timeout) as response:
                result = json.load(response)
        except HTTPError as error:
            error.close()
            raise ModelError(f"硅基流动 Embedding 接口返回 HTTP {error.code}。") from None
        except (URLError, OSError, http.client.HTTPException, ValueError):
            raise ModelError("硅基流动 Embedding 请求失败。") from None
        try:
            items = result["data"]
            if not isinstance(items, list) or len(items) != len(texts):
                raise ValueError
            vectors = [None] * len(texts)
            for item in items:
                index, vector = item["index"], item["embedding"]
                if type(index) is not int or not 0 <= index < len(texts) or vectors[index] is not None:
                    raise ValueError
                if not isinstance(vector, list) or len(vector) != DIMENSION:
                    raise ValueError
                if any(type(value) not in (int, float) or not isfinite(value) for value in vector):
                    raise ValueError
                if not any(vector):
                    raise ValueError
                vectors[index] = vector
        except (KeyError, TypeError, ValueError, OverflowError):
            raise ModelError("硅基流动 Embedding 返回的向量格式或维度无效。") from None
        return vectors
