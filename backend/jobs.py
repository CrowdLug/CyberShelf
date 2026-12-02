import os
import time
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from . import vector
from .database import contextmanager_connection, transaction


def enqueue(db, item_id, version, operation, *, reopen=False):
    query = """
        INSERT INTO sync_jobs(item_id, target_version, operation)
        VALUES (?, ?, ?)
        ON CONFLICT(item_id, target_version, operation)
    """
    if reopen:
        query += """
            DO UPDATE SET status='pending', attempts=0, next_run_at=unixepoch(),
                claimed_at=NULL, claim_token=NULL, last_error=NULL, finished_at=NULL
            WHERE sync_jobs.status IN ('done', 'skipped', 'failed')
        """
    else:
        query += " DO NOTHING"
    return db.execute(query, (item_id, version, operation)).rowcount


@contextmanager
def _single_worker(db_path):
    path = Path(db_path).with_suffix(".worker.lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as handle:
        if os.name == "nt":
            import msvcrt

            if handle.tell() == 0:
                handle.write(b"\0")
                handle.flush()
            handle.seek(0)
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                yield False
                return
            try:
                yield True
            finally:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                yield False
                return
            try:
                yield True
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)


def _claim(db, lease_seconds, max_attempts=6):
    now = int(time.time())
    with transaction(db):
        db.execute(
            """
            UPDATE sync_jobs
            SET status='pending', next_run_at=?, claimed_at=NULL, claim_token=NULL
            WHERE status='processing' AND claimed_at <= ?
            """,
            (now, now - lease_seconds),
        )
        db.execute(
            """
            UPDATE sync_jobs
            SET status='failed', claimed_at=NULL, claim_token=NULL,
                last_error='超过最大尝试次数', finished_at=?
            WHERE status='pending' AND attempts>=?
            """,
            (now, max_attempts),
        )
        return db.execute(
            """
            UPDATE sync_jobs
            SET status='processing', attempts=attempts+1, claimed_at=?, claim_token=?
            WHERE id=(
                SELECT id FROM sync_jobs WHERE status='pending' AND next_run_at<=?
                ORDER BY next_run_at, id LIMIT 1
            )
            RETURNING *
            """,
            (now, uuid4().hex, now),
        ).fetchone()


def _finish(db, job, status, error=None, delay=0):
    now = int(time.time())
    db.execute(
        """
        UPDATE sync_jobs SET status=?, next_run_at=?, claimed_at=NULL,
            claim_token=NULL, last_error=?, finished_at=?
        WHERE id=? AND status='processing' AND claim_token=?
        """,
        (
            status, now + delay, error, None if status == "pending" else now,
            job["id"], job["claim_token"],
        ),
    )


def _current_item(db, job):
    item = db.execute("SELECT * FROM items WHERE id=?", (job["item_id"],)).fetchone()
    if item is None or item["version"] != job["target_version"]:
        return None
    expected_operation = "delete" if item["deleted_at"] is not None else "upsert"
    return item if expected_operation == job["operation"] else None


def _apply(db, config, job):
    item = _current_item(db, job)
    if item is None:
        return "skipped"
    if job["operation"] == "upsert":
        document = vector.document(item)
        values = vector.embedding(document, config)
    with vector.collection(config) as collection:
        if _current_item(db, job) is None:
            return "skipped"
        if job["operation"] == "delete":
            collection.delete(ids=[str(item["id"])], where={"owner_id": item["owner_id"]})
        else:
            collection.upsert(
                ids=[str(item["id"])],
                embeddings=[values],
                documents=[document],
                metadatas=[{
                    "item_id": item["id"],
                    "owner_id": item["owner_id"],
                    "embedding_version": item["version"],
                    "document_format": vector.DOCUMENT_FORMAT,
                }],
            )
    return "done"


def run_once(config):
    """Claim and process one due job. Return False if nothing can be claimed."""
    with _single_worker(config["DB_PATH"]) as acquired:
        if not acquired:
            return False
        with contextmanager_connection(config["DB_PATH"]) as db:
            max_attempts = int(config.get("WORKER_MAX_ATTEMPTS", 6))
            job = _claim(db, int(config.get("WORKER_LEASE_SECONDS", 30)), max_attempts)
            if job is None:
                return False
            try:
                outcome = _apply(db, config, job)
            except vector.VectorUnavailable as error:
                failed = job["attempts"] >= max_attempts
                delay = min(60, 2 ** min(job["attempts"], 6))
                _finish(db, job, "failed" if failed else "pending", str(error)[:1000], delay)
            except Exception as error:
                # A poisoned job must not keep the worker in a crash loop.
                _finish(db, job, "failed", f"{type(error).__name__}: {error}"[:1000])
            else:
                _finish(db, job, outcome)
            return True


def retry_failed(db, owner_id):
    result = db.execute(
        """
        UPDATE sync_jobs SET status='pending', attempts=0, next_run_at=unixepoch(),
            claimed_at=NULL, claim_token=NULL, last_error=NULL, finished_at=NULL
        WHERE status='failed' AND (? IS NULL OR item_id IN (SELECT id FROM items WHERE owner_id=?))
        """,
        (owner_id,owner_id),
    )
    return result.rowcount


def _indexed_metadata(collection, owner_id):
    offset = 0
    while True:
        page = collection.get(
            where={"owner_id": owner_id} if owner_id is not None else None, limit=500, offset=offset, include=["metadatas"]
        )
        yield from zip(page["ids"], page["metadatas"])
        if len(page["ids"]) < 500:
            return
        offset += len(page["ids"])


def reconcile(db, config, owner_id, dry_run=False):
    """Find missing, stale, and orphaned vectors for a single owner's items."""
    counts = dict.fromkeys(("missing", "stale", "orphan", "queued", "removed"), 0)
    with vector.collection(config, create=not dry_run) as collection:
        indexed = dict(_indexed_metadata(collection, owner_id)) if collection is not None else {}
        rows = db.execute("SELECT id, version, deleted_at FROM items WHERE (? IS NULL OR owner_id=?)", (owner_id,owner_id))
        work = []
        for item in rows:
            item_id = str(item["id"])
            metadata = indexed.pop(item_id, None)
            if item["deleted_at"] is not None:
                if metadata is not None:
                    counts["orphan"] += 1
                    work.append((item["id"], item["version"], "delete"))
            elif metadata is None:
                counts["missing"] += 1
                work.append((item["id"], item["version"], "upsert"))
            elif not vector.is_current(metadata, item):
                counts["stale"] += 1
                work.append((item["id"], item["version"], "upsert"))

        counts["orphan"] += len(indexed)
        if dry_run:
            return counts
        with transaction(db):
            for item_id, version, operation in work:
                counts["queued"] += enqueue(db, item_id, version, operation, reopen=True)
        orphan_ids = [
            item_id for item_id in indexed
            if not db.execute("SELECT 1 FROM items WHERE CAST(id AS TEXT)=?", (item_id,)).fetchone()
        ]
        if orphan_ids:
            # A hard-deleted row cannot be referenced by the job table. IDs are never reused.
            for start in range(0, len(orphan_ids), 500):
                batch = orphan_ids[start:start + 500]
                collection.delete(ids=batch, where={"owner_id": owner_id} if owner_id is not None else None)
                counts["removed"] += len(batch)
    return counts
