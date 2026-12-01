"""Add editorial metadata to the seeded demo catalog."""
from backend.config import ROOT, settings
from backend.database import contextmanager_connection, initialize, transaction
from backend.items import record_change
from backend.search import tokens_for


def catalog_details():
    details = {}
    for line in (ROOT / "datasets" / "details.tsv").read_text(encoding="utf-8").splitlines():
        title, creator, year, tags = line.split("\t")
        details[title] = (creator, year, tags)
    return details


def main():
    path = settings()["DB_PATH"]
    initialize(path)
    with contextmanager_connection(path) as db, transaction(db):
        for title, (creator, year, tags) in catalog_details().items():
            rows = db.execute("""
                UPDATE items SET creator=coalesce(nullif(creator,''),:creator),
                    release_year=coalesce(nullif(release_year,''),:year), tags=coalesce(nullif(tags,''),:tags),
                    version=version+1, updated_at=unixepoch()
                WHERE title=:title AND owner_id IN (SELECT id FROM users WHERE username='demo' AND is_admin=1)
                  AND is_public=1 AND deleted_at IS NULL
                  AND ((creator='' AND :creator<>'') OR (release_year='' AND :year<>'') OR (tags='' AND :tags<>''))
                RETURNING *
            """, dict(title=title, creator=creator, year=year, tags=tags)).fetchall()
            for row in rows:
                text = " ".join(row[key] for key in ("description", "creator", "release_year", "tags"))
                record_change(db, row, "update", tokens_for(title, text, row["item_type"]))


if __name__ == "__main__":
    main()
