"""Exercise actual Redis shutdown/restart and SQLite snapshot recovery."""
import argparse
import json
import os
import socket
import subprocess
import time
from pathlib import Path
from tempfile import TemporaryDirectory

import redis

from backend.app import create_app
from backend.config import settings
from backend.database import contextmanager_connection
from backend.models import TABLES
from scripts.backup import copy_database


def start_redis(executable, port, directory):
    process = subprocess.Popen(
        [str(executable), "--bind", "127.0.0.1", "--protected-mode", "yes", "--port", str(port),
         "--dir", str(directory)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
    connection = redis.Redis(port=port, socket_timeout=.5, socket_connect_timeout=.5)
    try:
        for _ in range(40):
            if process.poll() is not None:
                raise RuntimeError("Redis failed to start")
            try:
                if connection.ping():
                    return process, connection
            except redis.RedisError:
                time.sleep(.1)
        raise RuntimeError("Redis did not respond")
    except BaseException:
        if process.poll() is None:
            process.terminate()
        process.wait(timeout=5)
        raise


def stop_redis(process, connection):
    if process.poll() is None:
        try:
            connection.shutdown(nosave=True)
        except redis.ConnectionError:
            pass
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.terminate()
            process.wait(timeout=5)


def evaluate_redis(executable, directory):
    with socket.socket() as socket_probe:
        socket_probe.bind(("127.0.0.1", 0))
        port = socket_probe.getsockname()[1]
    app = create_app({"DB_PATH": directory / "redis-test.db", "TESTING": True,
                      "REDIS_URL": f"redis://127.0.0.1:{port}/0", "SECRET_KEY": "experiment"})
    client = app.test_client()
    token = client.get("/api/me").json["csrf"]
    response = client.post("/api/register", json={"username": "redis-experiment", "password": "local-test-only"},
                           headers={"X-CSRF-Token": token})
    with contextmanager_connection(app.config["DB_PATH"]) as db:
        db.execute("UPDATE users SET is_admin=1 WHERE id=?", (response.json["user"]["id"],))
    headers = {"X-CSRF-Token": response.json["csrf"]}
    rows = []
    for title in ("太阳风", "月球轨迹"):
        response = client.post("/api/items", headers=headers, json={"title": title, "item_type": "movie"})
        rows.append(response.json["item"]["id"])
    process, connection = start_redis(executable, port, directory)
    try:
        version = connection.info("server")["redis_version"]
        assert client.get("/api/hot").json["source"] == "redis"
        for item_id in rows:
            assert client.get(f"/api/items/{item_id}").status_code == 200
        assert client.put(f"/api/items/{rows[1]}/favorite", headers=headers).status_code == 200
        before = client.get("/api/hot").json
        assert before["source"] == "redis" and before["items"][0]["id"] == rows[1]
    finally:
        stop_redis(process, connection)

    started = time.perf_counter()
    assert client.put(f"/api/items/{rows[0]}/favorite", headers=headers).status_code == 200
    assert client.post(f"/api/items/{rows[0]}/comments", headers=headers, json={"body":"期待再看"}).status_code == 201
    degraded = client.get("/api/hot").json
    fallback_ms = (time.perf_counter()-started)*1000
    assert degraded["source"] == "sqlite" and degraded["items"][0]["id"] == rows[0]
    process, connection = start_redis(executable, port, directory)
    try:
        recovered = client.get("/api/hot").json
        assert recovered["source"] == "redis" and recovered["items"] == degraded["items"]
    finally:
        stop_redis(process, connection)
    return {"redis_version": version, "states": [before["source"], degraded["source"], recovered["source"]],
            "ranks": [[(item["title"], item["heat"]) for item in step["items"]]
                      for step in (before, degraded, recovered)], "offline_experiment_ms": fallback_ms}


def evaluate_backup(database, directory):
    backup = copy_database(database, directory / "snapshot.db")
    restored = copy_database(backup, directory / "restored.db")
    with contextmanager_connection(backup) as snapshot, contextmanager_connection(restored) as restored_db:
        counts = {}
        for name in (*TABLES, "item_fts"):
            counts[name] = restored_db.execute(f"SELECT count(*) FROM {name}").fetchone()[0]
            assert counts[name] == snapshot.execute(f"SELECT count(*) FROM {name}").fetchone()[0]
        integrity = restored_db.execute("PRAGMA integrity_check").fetchone()[0]
        assert integrity == "ok"
        assert not restored_db.execute("PRAGMA foreign_key_check").fetchall()
    return {"restored_counts": counts, "integrity_check": integrity, "backup_bytes": backup.stat().st_size}


def main():
    config = settings()
    parser = argparse.ArgumentParser()
    parser.add_argument("--redis-executable", required=True, type=Path)
    parser.add_argument("--output", type=Path, default=config["EXPERIMENT_PATH"] / "operations.json")
    args = parser.parse_args()
    with TemporaryDirectory() as temporary:
        directory = Path(temporary)
        report = dict(redis=evaluate_redis(args.redis_executable, directory),
                      backup=evaluate_backup(config["DB_PATH"], directory))
    text = json.dumps(report, ensure_ascii=False, indent=2)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
