"""Add editorial metadata to the seeded demo catalog."""
from backend.config import ROOT, settings
from backend.database import contextmanager_connection, initialize, transaction
from backend.search import tokens_for


def main():
    path = settings()["DB_PATH"]
    initialize(path)
    source = ROOT / "datasets" / "details.tsv"
    with contextmanager_connection(path) as db, transaction(db):
        for line in source.read_text(encoding="utf-8").splitlines():
            title, creator, year, tags = line.split("\t")
            row = db.execute("""
                UPDATE items SET creator=coalesce(nullif(creator,''),?),
                    release_year=coalesce(nullif(release_year,''),?),tags=coalesce(nullif(tags,''),?)
                WHERE title=? AND owner_id IN (SELECT id FROM users WHERE username='demo' AND is_admin=1)
                  AND is_public=1 AND deleted_at IS NULL
                RETURNING *
            """, (creator, year, tags, title)).fetchone()
            if not row:
                continue
            db.execute("""
                UPDATE item_revisions SET creator=?,release_year=?,tags=? WHERE item_id=? AND version=?
            """, (row["creator"], row["release_year"], row["tags"], row["id"], row["version"]))
            terms = tokens_for(title, " ".join((row["description"], row["creator"], row["release_year"], row["tags"])), row["item_type"])
            db.execute("UPDATE item_fts SET tokens=? WHERE rowid=?", (terms, row["id"]))


if __name__ == "__main__":
    main()
