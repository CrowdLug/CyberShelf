import csv

from backend.config import ROOT, settings
from backend.database import contextmanager_connection, transaction
from backend.items import record_change
from backend.search import tokens_for


def apply_covers(db, owner):
    count = 0
    with (ROOT / "datasets" / "cover-sources.tsv").open(encoding="utf-8", newline="") as source:
        for title, kind, filename, edition, page, image in csv.reader(source, delimiter="\t"):
            asset = ROOT / "frontend" / "static" / "images" / "originals" / filename
            if not asset.is_file():
                raise FileNotFoundError(asset)
            row = db.execute("""UPDATE items SET cover_url=?, source_url=coalesce(nullif(source_url,''),?),
                version=version+1,updated_at=unixepoch()
                WHERE id=(SELECT min(id) FROM items WHERE owner_id=? AND title=? AND item_type=?)
                AND is_public=1 AND deleted_at IS NULL AND cover_url='' RETURNING *""",
                ("/static/images/originals/"+filename,page,owner,title,kind)).fetchone()
            if row:
                text = " ".join(row[key] for key in ("description","creator","release_year","tags"))
                record_change(db,row,"update",tokens_for(row["title"],text,kind))
                count += 1
    return count


if __name__ == "__main__":
    with contextmanager_connection(settings()["DB_PATH"]) as db, transaction(db):
        owner = db.execute("SELECT id FROM users WHERE username='demo' AND is_admin=1").fetchone()
        if owner:
            print("已更新封面", apply_covers(db, owner[0]))
