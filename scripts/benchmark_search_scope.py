"""Measure visible-ID filtering on a synthetic catalog using the local Chroma service."""
import argparse
import json
import math
import statistics
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import numpy as np

from backend import search, vector
from backend.config import settings
from backend.database import contextmanager_connection, initialize


def run(config, size, repetitions):
    rng = np.random.default_rng(20261201)
    dimensions = 1024
    # Different queries avoid benchmarking a single nearest-neighbor traversal.
    queries = rng.normal(size=(repetitions + 1, dimensions)).astype("float32").tolist()
    config = dict(config, CHROMA_COLLECTION="scope_benchmark_" + uuid4().hex, VECTOR_TIMEOUT=60)
    measurements = []
    with TemporaryDirectory() as directory:
        path = Path(directory) / "catalog.db"
        initialize(path)
        with contextmanager_connection(path) as db, vector.collection(config) as index:
            try:
                db.executemany("INSERT INTO users(id,username,password_hash) VALUES(?,?,'x')",
                               [(i, f"user{i}") for i in range(1, 11)])
                db.execute("BEGIN")
                db.executemany("""INSERT INTO items(id,owner_id,title,item_type) VALUES(?,?,?,'book')""",
                               ((i, i % 10 + 1, f"作品 {i}") for i in range(1, size + 1)))
                db.commit()
                for start in range(1, size + 1, 128):
                    ids = list(range(start, min(size + 1, start + 128)))
                    vectors = rng.normal(size=(len(ids), dimensions)).astype("float32")
                    vectors /= np.linalg.norm(vectors, axis=1, keepdims=True)
                    index.upsert(ids=list(map(str, ids)), embeddings=vectors.tolist(),
                                 documents=[f"作品 {i}" for i in ids],
                                 metadatas=[dict(owner_id=i % 10 + 1, embedding_version=1,
                                                 document_format=vector.DOCUMENT_FORMAT) for i in ids])

                sizes = []
                def record_size(request):
                    if request.url.path.endswith("/query"):
                        sizes.append(len(request.content))
                index.client.event_hooks["request"].append(record_size)
                config["VECTOR_COLLECTION"] = index
                scope, params = search._scope(None, None, 1)
                for percent in (10, 50, 90):
                    db.execute("UPDATE items SET is_public=(id % 100 < ?)", (percent,))
                    visible = db.execute(f"SELECT count(*) FROM items i WHERE {scope}", params).fetchone()[0]
                    samples = []
                    sizes.clear()
                    for n, query in enumerate(queries):
                        config["EMBED_TEXT"] = lambda _, values=query: values
                        start = time.perf_counter_ns()
                        hits = search._semantic(db, config, None, "馆藏", scope, params, 10)
                        elapsed = (time.perf_counter_ns() - start) / 1e6
                        assert len(hits) == 10 and all(r["is_public"] or r["owner_id"] == 1 for r in hits)
                        if n:
                            samples.append(elapsed)
                    measurements.append(dict(public_percent=percent, visible_items=visible,
                        median_request_bytes=int(statistics.median(sizes[1:])),
                        median_ms=round(statistics.median(samples), 3),
                        p95_ms=round(sorted(samples)[math.ceil(.95 * len(samples))-1], 3)))
            finally:
                vector.delete_collection(config)
    return dict(items=size, owners=10, dimensions=dimensions, repetitions=repetitions,
                method="真实 Chroma HTTP 和 SQLite 权限过滤，合成查询与文档向量，每组预热一次，计时含回表和本地 HTTP，不含模型推理。",
                measurements=measurements)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--items", type=int, default=10000)
    parser.add_argument("--repetitions", type=int, default=30)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.items < 100 or args.repetitions < 1:
        parser.error("至少需要 100 部作品和一次测量")
    result = json.dumps(run(settings(), args.items, args.repetitions), ensure_ascii=False, indent=2)
    if args.output:
        args.output.write_text(result + "\n", encoding="utf-8")
    print(result)
