import argparse
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from backend import jobs, vector
from backend.app import create_app
from backend.config import ROOT, settings
from backend.database import contextmanager_connection


def _ms(start):
    return (time.perf_counter_ns() - start) / 1_000_000


def _expect(condition, message):
    if not condition:
        raise RuntimeError(message)


def _drain(config):
    count = 0
    while jobs.run_once(config):
        count += 1
    return count


def _versions(config, owner_id):
    with vector.collection(config) as collection:
        indexed = collection.get(where={"owner_id": owner_id}, limit=100, offset=0, include=["metadatas"])
    return {
        item_id: metadata["embedding_version"]
        for item_id, metadata in zip(indexed["ids"], indexed["metadatas"])
    }


def _claim_and_crash(path):
    with jobs._single_worker(path) as locked, contextmanager_connection(path) as db:
        _expect(locked, "实验 Worker 未取得锁")
        job = jobs._claim(db, lease_seconds=30)
        _expect(job is not None, "实验 Worker 未取得任务")
        print(job["id"], flush=True)
        os._exit(91)


def _scenario(config):
    application = create_app(dict(config, TESTING=True, SECRET_KEY=uuid4().hex))
    client = application.test_client()
    csrf = client.get("/api/me").json["csrf"]
    account = client.post(
        "/api/register", json={"username": "experiment", "password": uuid4().hex},
        headers={"X-CSRF-Token": csrf},
    )
    _expect(account.status_code == 201, "实验账户创建失败")
    owner_id = account.json["user"]["id"]
    with contextmanager_connection(config["DB_PATH"]) as db:
        db.execute("UPDATE users SET is_admin=1 WHERE id=?", (owner_id,))
    headers = {"X-CSRF-Token": account.json["csrf"]}
    rows = []

    def change(method, path, body, expected=200):
        start = time.perf_counter_ns()
        response = client.open(path, method=method, json=body, headers=headers)
        request_ms = _ms(start)
        _expect(response.status_code == expected, f"{method} {path}: {response.status_code}")
        return response.json["item"], request_ms

    def body(version, description):
        return {
            "version": version, "title": "赛博城市案例",
            "description": description, "item_type": "movie",
        }

    def lookup(mode):
        response = client.get("/api/search", query_string={"q": "赛博城市", "mode": mode})
        _expect(response.status_code == 200, "/api/search 返回错误")
        return response.json

    first, request_ms = change("POST", "/api/items", body(1, "初始的未来城市故事"), 201)
    sync_start = time.perf_counter_ns()
    item_id = first["id"]
    key = str(item_id)
    path = f"/api/items/{item_id}"
    _expect(_drain(config) == 1, "初始索引任务数量不正确")
    elapsed = _ms(sync_start)
    _expect(_versions(config, owner_id) == {key: 1}, "V1 没有被索引")
    rows.append({"scenario": "创建并同步 V1", "request_ms": request_ms,
                 "sync_ms": elapsed, "cold_model": True, "passed": True})

    _, v2_ms = change("PUT", path, body(1, "增加敏感记忆和黑客线索"))
    _, v3_ms = change("PUT", path, body(2, "追加仿生人的身份冲突"))
    sync_start = time.perf_counter_ns()
    _expect(_versions(config, owner_id) == {key: 1}, "预期 V1 在连续修改时仍在 Chroma")
    _expect(lookup("semantic")["items"] == [], "过期向量作为有效结果返回")
    _expect(_drain(config) == 2, "连续更新应有两个同步任务")
    elapsed = _ms(sync_start)
    with contextmanager_connection(config["DB_PATH"]) as db:
        v2_status = db.execute("SELECT status FROM sync_jobs WHERE target_version=2").fetchone()[0]
    _expect(v2_status == "skipped" and _versions(config, owner_id) == {key: 3}, "最终索引不是 V3")
    rows.append({"scenario": "连续更新 V2 → V3", "request_ms": v3_ms, "v2_request_ms": v2_ms,
                 "sync_ms": elapsed, "stale_hidden": True, "superseded_status": v2_status, "passed": True})

    with socket.socket() as offline_socket:
        offline_socket.bind(("127.0.0.1", 0))
        offline_port = offline_socket.getsockname()[1]
        offline = dict(config, CHROMA_PORT=offline_port)
        application.config["CHROMA_PORT"] = offline_port
        _, request_ms = change("PUT", path, body(3, "索引服务断线时仍能保存内容"))
        sync_start = time.perf_counter_ns()
        result = lookup("hybrid")
        _expect(result["effective_mode"] == "keyword" and result["items"], "离线时关键词降级失败")
        _expect(jobs.run_once(offline), "离线时没有领取到任务")
        with contextmanager_connection(config["DB_PATH"]) as db:
            retry = db.execute("SELECT status,attempts,next_run_at,last_error FROM sync_jobs "
                               "WHERE target_version=4").fetchone()
        _expect(retry["status"] == "pending" and retry["attempts"] == 1 and retry["last_error"],
                "离线任务未留下错误与重试记录")
    application.config["CHROMA_PORT"] = config["CHROMA_PORT"]
    time.sleep(max(0, retry["next_run_at"] - time.time()) + 0.05)
    _expect(_drain(config) == 1, "恢复后没有重试")
    elapsed = _ms(sync_start)
    _expect(_versions(config, owner_id) == {key: 4}, "恢复后仍缺少 V4")
    rows.append({"scenario": "Chroma 端口不可达及恢复", "request_ms": request_ms,
                 "sync_ms": elapsed, "fallback": "keyword", "failed_attempts": retry["attempts"],
                 "passed": True})

    _, request_ms = change("PUT", path, body(4, "验证进程异常退出后可找回同步任务"))
    sync_start = time.perf_counter_ns()
    child = subprocess.run(
        [sys.executable, "-m", "scripts.evaluate_consistency", "--claim-crash", str(config["DB_PATH"])],
        cwd=ROOT, capture_output=True, text=True, timeout=60,
    )
    _expect(child.returncode == 91 and child.stdout.strip().isdigit(), f"未复现实验进程退出：{child.stderr}")
    with contextmanager_connection(config["DB_PATH"]) as db:
        claimed = db.execute("SELECT * FROM sync_jobs WHERE id=?", (int(child.stdout.strip()),)).fetchone()
    _expect(claimed["status"] == "processing" and claimed["target_version"] == 5,
            "任务没有留在 processing 状态")
    recovery = dict(config, WORKER_LEASE_SECONDS=1)
    time.sleep(max(0, claimed["claimed_at"] + recovery["WORKER_LEASE_SECONDS"] - time.time()) + 0.05)
    _expect(_drain(recovery) == 1, "超时领取未恢复")
    elapsed = _ms(sync_start)
    with contextmanager_connection(config["DB_PATH"]) as db:
        recovered = db.execute("SELECT status,attempts FROM sync_jobs WHERE id=?", (claimed["id"],)).fetchone()
    _expect(tuple(recovered) == ("done", 2) and _versions(config, owner_id) == {key: 5},
            "恢复后的任务没有正常同步")
    rows.append({"scenario": "Worker 领取后强制退出并恢复", "request_ms": request_ms,
                 "sync_ms": elapsed, "worker_exit_code": child.returncode, "recovery_lease_sec": 1,
                 "attempts": recovered["attempts"], "passed": True})

    with contextmanager_connection(config["DB_PATH"]) as db:
        start = time.perf_counter_ns()
        _expect(jobs.enqueue(db, item_id, 5, "upsert", reopen=True) == 1, "已完成任务未重新打开")
        _expect(_drain(config) == 1, "重复任务未处理")
    elapsed = _ms(start)
    _expect(_versions(config, owner_id) == {key: 5}, "重复写入产生重复或不同版本")
    rows.append({"scenario": "同版本幂等重放", "sync_ms": elapsed, "vectors_after": 1, "passed": True})

    text = "实验中人为构造的旧文本"
    embedding = vector.embedding(text, config)
    with vector.collection(config) as collection:
        collection.upsert(
            ids=[key, "99999"], documents=[text, text], embeddings=[embedding, embedding],
            metadatas=[
                {"owner_id": owner_id, "item_id": item_id, "embedding_version": 4},
                {"owner_id": owner_id, "item_id": 99999, "embedding_version": 1},
            ],
        )
    with contextmanager_connection(config["DB_PATH"]) as db:
        before = jobs.reconcile(db, config, owner_id, dry_run=True)
        start = time.perf_counter_ns()
        patched = jobs.reconcile(db, config, owner_id)
        _expect(_drain(config) == 1, "核对后未运行修复任务")
        elapsed = _ms(start)
        after = jobs.reconcile(db, config, owner_id, dry_run=True)
    _expect(before["stale"] == 1 and before["orphan"] == 1 and patched["queued"] == 1
            and patched["removed"] == 1 and not any(after.values()), "索引核对后的差异未清除")
    rows.append({"scenario": "索引核对与修复", "sync_ms": elapsed,
                 "before": before, "repair": patched, "after": after, "passed": True})

    _, request_ms = change("DELETE", path, {"version": 5})
    sync_start = time.perf_counter_ns()
    _expect(lookup("semantic")["items"] == [] and _versions(config, owner_id) == {key: 5},
            "软删除后的过期结果未隐藏")
    _expect(_drain(config) == 1, "删除同步任务未处理")
    elapsed = _ms(sync_start)
    _expect(not _versions(config, owner_id), "删除后的向量仍存在")
    rows.append({"scenario": "软删除和向量清理", "request_ms": request_ms,
                 "sync_ms": elapsed, "stale_hidden": True, "passed": True})
    return rows


def main():
    config = settings()
    parser = argparse.ArgumentParser(description="实测 CyberShelf 的一致性与故障恢复")
    parser.add_argument("--output", type=Path, default=config["EXPERIMENT_PATH"] / "consistency.json")
    parser.add_argument("--claim-crash", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.claim_crash is not None:
        _claim_and_crash(args.claim_crash)
        return
    with TemporaryDirectory(prefix="cybershelf-consistency-") as directory:
        config["DB_PATH"] = Path(directory) / "experiment.db"
        config["CHROMA_COLLECTION"] = f"experiment_{uuid4().hex}"
        try:
            rows = _scenario(config)
        finally:
            vector.delete_collection(config)
    report = {
        "storage": "独立的临时 SQLite 数据库与真实 Chroma HTTP 集合",
        "model": Path(config["MODEL_PATH"]).name,
        "method": "Flask 测试客户端调用真实业务 API。T_request 从发请求至 HTTP 响应，T_sync 从响应后至 Worker 完成，包含故障等待和中途校验。补偿场景没有业务写请求，计时从触发补偿开始。",
        "results": rows,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    for row in rows:
        print(row["scenario"], f"T_sync = {row['sync_ms']:.2f} ms", flush=True)


if __name__ == "__main__":
    main()
