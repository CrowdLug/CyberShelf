import json
import re
from functools import lru_cache

import jieba

from . import vector


@lru_cache(maxsize=256)
def _terms(text):
    return tuple(
        word
        for segment in jieba.cut_for_search(text)
        for word in re.findall(r"[^\W_]+", segment.casefold())
    )


def tokenize(text):
    return list(_terms(text or ""))


def tokens_for(title, description, item_type=""):
    return " ".join(tokenize(f"{title or ''} {description or ''} {item_type or ''}"))


def _scope(owner_id, allowed_ids, viewer_id):
    sql = "i.deleted_at IS NULL AND " + ("i.is_public=1" if owner_id is None else "i.owner_id = ?")
    params = [] if owner_id is None else [owner_id]
    if viewer_id is not None:
        if owner_id is not None:
            raise ValueError("Specify only one search scope")
        sql = "i.deleted_at IS NULL AND (i.is_public=1 OR i.owner_id=?)"
        params = [viewer_id]
    if allowed_ids is not None:
        sql += " AND i.id IN (SELECT value FROM json_each(?))"
        params.append(json.dumps(sorted({int(item_id) for item_id in allowed_ids})))
    return sql, params


def _exact(db, query, scope, params, limit):
    literal = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    pattern = f"%{literal}%"
    return [
        dict(row)
        for row in db.execute(
            f"""
            SELECT i.* FROM items i
            WHERE {scope}
              AND (i.title LIKE ? ESCAPE '\\'
                   OR i.description LIKE ? ESCAPE '\\'
                   OR i.creator LIKE ? ESCAPE '\\'
                   OR i.tags LIKE ? ESCAPE '\\'
                   OR i.item_type LIKE ? ESCAPE '\\')
            ORDER BY (i.title LIKE ? ESCAPE '\\') DESC, i.updated_at DESC, i.id
            LIMIT ?
            """,
            (*params, pattern, pattern, pattern, pattern, pattern, pattern, limit),
        )
    ]


def _keyword(db, query, scope, params, limit):
    words = dict.fromkeys(tokenize(query))
    if not words:
        return []
    match = " OR ".join(f'"{word}"' for word in words)
    rows = db.execute(
        f"""
        SELECT i.* FROM item_fts
        JOIN items i ON i.id = item_fts.rowid
        WHERE item_fts MATCH ? AND {scope}
        ORDER BY bm25(item_fts), i.id
        LIMIT ?
        """,
        (match, *params, limit),
    )
    return [dict(row) for row in rows]


def _semantic(db, config, owner_id, query, scope, params, limit):
    ids = [str(row["id"]) for row in db.execute(f"SELECT i.id FROM items i WHERE {scope}", params)]
    if not ids:
        return []
    with vector.collection(config) as collection:
        query_vector = vector.query_embedding(query, config)
        batch_size = min(len(ids), limit)
        while True:
            result = collection.query(
                query_embeddings=[query_vector],
                where=None if owner_id is None else {"owner_id": owner_id},
                ids=ids,
                n_results=batch_size,
                include=["metadatas"],
            )
            found_ids = result["ids"][0]
            rows = db.execute(
                f"SELECT i.* FROM items i WHERE {scope} AND i.id IN (SELECT value FROM json_each(?))",
                (*params, json.dumps([int(item_id) for item_id in found_ids])),
            )
            by_id = {str(row["id"]): dict(row) for row in rows}
            ranked = []
            for item_id, metadata in zip(found_ids, result["metadatas"][0]):
                row = by_id.get(item_id)
                if row and vector.is_current(metadata, row):
                    ranked.append(row)
            if len(ranked) >= limit or len(found_ids) < batch_size or batch_size == len(ids):
                return ranked[:limit]
            batch_size = min(len(ids), batch_size * 2)


def reciprocal_rank_fusion(lexical, semantic, limit):
    scores = {}
    records = {}
    # Favor semantic matches while allowing strong FTS5 hits to lift a candidate.
    for ranking, weight in ((lexical, 1), (semantic, 2)):
        for rank, item in enumerate(ranking, start=1):
            item_id = item["id"]
            records[item_id] = item
            scores[item_id] = scores.get(item_id, 0) + weight / (10 + rank)
    ranked = sorted(scores, key=lambda item_id: (-scores[item_id], item_id))
    return [dict(records[item_id], score=scores[item_id]) for item_id in ranked[:limit]]


def search(db, config, owner_id, query, mode, allowed_ids=None, limit=10, *, viewer_id=None):
    """Search live items owned by one user, within a graph scope if supplied."""
    if mode not in {"exact", "keyword", "semantic", "hybrid"}:
        raise ValueError("未知的检索模式")
    query = query.strip()
    limit = max(1, min(int(limit), 100))
    if not query:
        return [], mode

    scope, params = _scope(owner_id, allowed_ids, viewer_id)
    if mode == "exact":
        return _exact(db, query, scope, params, limit), mode
    if mode == "keyword":
        return _keyword(db, query, scope, params, limit), mode
    try:
        candidates = limit if mode == "semantic" else max(limit * 3, 20)
        semantic = _semantic(db, config, owner_id, query, scope, params, candidates)
    except vector.VectorUnavailable:
        return _keyword(db, query, scope, params, limit), "keyword"
    if mode == "semantic":
        return semantic, mode

    lexical = _keyword(db, query, scope, params, candidates)
    return reciprocal_rank_fusion(lexical, semantic, limit), mode
