import os
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path
from threading import Lock

import httpx


_model_lock = Lock()


_COLLECTIONS = "/api/v2/tenants/default_tenant/databases/default_database/collections"
# Increment when the text indexed for an unchanged SQLite item changes.
DOCUMENT_FORMAT = 2
QUERY_INSTRUCTION = "为这个句子生成表示以用于检索相关文章："
_TYPE_LABELS = {"movie": "电影", "book": "图书", "music": "音乐", "article": "文章",
                "game": "游戏", "other": "其他"}


class VectorUnavailable(RuntimeError):
    """The embedding model or Chroma service could not complete an operation."""


@lru_cache(maxsize=2)
def _load_model(path):
    from sentence_transformers import SentenceTransformer

    return SentenceTransformer(path, device="cpu", local_files_only=True)


def _encode(text, path):
    # lru_cache does not coalesce simultaneous misses during the first load.
    with _model_lock:
        model = _load_model(path)
    return model.encode(text, normalize_embeddings=True).tolist()


@lru_cache(maxsize=256)
def _query_embedding(text, path):
    return tuple(_encode(text, path))


def embedding(text, config, *, cache_query=False):
    if config.get("EMBED_TEXT") is not None:
        return config["EMBED_TEXT"](text)
    try:
        path = Path(config["MODEL_PATH"]).resolve()
        if not path.is_dir():
            raise FileNotFoundError(path)
        if cache_query:
            return list(_query_embedding(text, str(path)))
        return _encode(text, str(path))
    except (ImportError, OSError, RuntimeError, ValueError) as error:
        raise VectorUnavailable(f"BGE 编码失败：{error}") from error


def query_embedding(query, config):
    return embedding(QUERY_INSTRUCTION + query, config, cache_query=True)


def document(item):
    fields = (
        ("标题", item["title"]),
        ("类型", _TYPE_LABELS[item["item_type"]]),
        ("创作者", item["creator"]),
        ("年份", item["release_year"]),
        ("标签", item["tags"]),
        ("简介", item["description"]),
    )
    return "\n".join(f"{label}：{value.strip()}" for label, value in fields if value and value.strip())


def is_current(metadata, item):
    return bool(metadata and metadata.get("document_format") == DOCUMENT_FORMAT
                and metadata.get("embedding_version") == item["version"])


@contextmanager
def _client(config):
    base = httpx.URL(scheme="http", host=config["CHROMA_HOST"], port=int(config["CHROMA_PORT"]))
    timeout = float(config.get("VECTOR_TIMEOUT", os.getenv("CYBERSHELF_VECTOR_TIMEOUT", "3")))
    # The local service must work even when Windows has a system-wide HTTP proxy.
    with httpx.Client(base_url=base, timeout=timeout, trust_env=False) as client:
        yield client


def _request(client, method, path, *, missing_ok=False, **kwargs):
    try:
        response = client.request(method, path, **kwargs)
        if missing_ok and response.status_code == 404:
            return None
        response.raise_for_status()
        return response.json() if response.content else None
    except (httpx.HTTPError, ValueError) as error:
        raise VectorUnavailable(f"Chroma 操作失败：{error}") from error


class _Collection:
    def __init__(self, client, collection_id):
        self.client = client
        self.path = f"{_COLLECTIONS}/{collection_id}"

    def upsert(self, *, ids, embeddings, documents, metadatas):
        return _request(self.client, "POST", f"{self.path}/upsert", json={
            "ids": ids, "embeddings": embeddings, "documents": documents, "metadatas": metadatas,
        })

    def query(self, *, ids, where, query_embeddings, n_results, include):
        return _request(self.client, "POST", f"{self.path}/query", json={
            "ids": ids, "where": where, "query_embeddings": query_embeddings,
            "n_results": n_results, "include": include,
        })

    def get(self, *, where, limit, offset, include):
        return _request(self.client, "POST", f"{self.path}/get", json={
            "where": where, "limit": limit, "offset": offset, "include": include,
        })

    def delete(self, *, ids, where):
        return _request(self.client, "POST", f"{self.path}/delete", json={
            "ids": ids, "where": where,
        })


@contextmanager
def collection(config, *, create=True):
    if config.get("VECTOR_COLLECTION") is not None:
        yield config["VECTOR_COLLECTION"]
        return

    with _client(config) as client:
        if create:
            response = _request(client, "POST", _COLLECTIONS, json={
                "name": config["CHROMA_COLLECTION"],
                "get_or_create": True,
                "configuration": {"hnsw": {"space": "cosine"}},
            })
        else:
            response = _request(
                client, "GET", f"{_COLLECTIONS}/{config['CHROMA_COLLECTION']}", missing_ok=True
            )
        yield _Collection(client, response["id"]) if response else None


def delete_collection(config):
    with _client(config) as client:
        _request(client, "DELETE", f"{_COLLECTIONS}/{config['CHROMA_COLLECTION']}", missing_ok=True)


def heartbeat(config):
    if config.get("VECTOR_COLLECTION") is not None:
        return True
    with _client(config) as client:
        response = _request(client, "GET", "/api/v2/heartbeat")
        return bool(response["nanosecond heartbeat"])
