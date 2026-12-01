import json
from hashlib import sha256

import redis
from redis.backoff import NoBackoff
from redis.retry import Retry


RANKING = """
WITH views AS (
    SELECT item_id,
           SUM(CASE WHEN created_at >= unixepoch()-86400 THEN 2 ELSE 1 END) AS points
    FROM activity_logs
    WHERE action='view' AND created_at >= unixepoch()-604800
    GROUP BY item_id
), saves AS (
    SELECT item_id, count(*) AS total, sum(CASE WHEN created_at >= unixepoch()-604800 THEN 4 ELSE 2 END) AS points
    FROM favorites GROUP BY item_id
), discussion AS (
    SELECT item_id, count(*) AS total,
           count(DISTINCT CASE WHEN created_at >= unixepoch()-604800 THEN user_id END)*3 AS points
    FROM comments GROUP BY item_id
)
SELECT items.*, coalesce(views.points,0)+coalesce(saves.points,0)+coalesce(discussion.points,0) AS heat,
       coalesce(saves.total,0) AS favorite_count, coalesce(discussion.total,0) AS comment_count
FROM items LEFT JOIN views ON views.item_id=items.id
LEFT JOIN saves ON saves.item_id=items.id LEFT JOIN discussion ON discussion.item_id=items.id
WHERE deleted_at IS NULL AND is_public=1 AND (views.points>0 OR saves.points>0 OR discussion.points>0)
ORDER BY heat DESC, view_count DESC, id ASC
"""


def client(config):
    return redis.Redis.from_url(
        config["REDIS_URL"], decode_responses=True, socket_timeout=0.25, socket_connect_timeout=0.25,
        retry=Retry(NoBackoff(), 0)
    )


def key_for(config):
    database = sha256(str(config["DB_PATH"]).encode()).hexdigest()[:16]
    return f"cybershelf:{database}:community-hot:v2"


def leaderboard(db):
    return [dict(row, rank=index) for index, row in enumerate(db.execute(RANKING), start=1)]


def rebuild(db, config, _owner=None):
    from backend.database import transaction

    key = key_for(config)
    with transaction(db):
        rows = leaderboard(db)
        with client(config).pipeline() as batch:
            batch.delete(key, key + ":stats")
            if rows:
                batch.zadd(key, {str(row["id"]): row["rank"] for row in rows})
                batch.hset(key+":stats", mapping={str(row["id"]): json.dumps(
                    {name: row[name] for name in ("rank", "heat", "favorite_count", "comment_count")}
                ) for row in rows})
                batch.expire(key, 30)
            else:
                batch.hset(key + ":stats", "_empty", "1")
            batch.expire(key + ":stats", 30)
            batch.execute()
    return rows


def invalidate(config, _owner=None):
    key = key_for(config)
    try:
        client(config).delete(key, key + ":stats")
    except redis.RedisError:
        pass


def top(db, config, _owner=None, limit=10):
    try:
        conn = client(config)
        key = key_for(config)
        ids = conn.zrange(key, 0, limit - 1)
        if not ids:
            if conn.hget(key + ":stats", "_empty") == "1":
                return [], "redis"
            return rebuild(db, config)[:limit], "redis"
        stats = conn.hmget(key + ":stats", ids)
        if any(value is None for value in stats):
            return rebuild(db, config)[:limit], "redis"
        items = {str(row["id"]): dict(row) for row in db.execute(
            """SELECT * FROM items WHERE is_public=1 AND deleted_at IS NULL
               AND id IN (SELECT value FROM json_each(?))""", (json.dumps(ids),)
        )}
        return [{**items[item_id], **json.loads(value)} for item_id, value in zip(ids, stats) if item_id in items], "redis"
    except redis.RedisError:
        return leaderboard(db)[:limit], "sqlite"
