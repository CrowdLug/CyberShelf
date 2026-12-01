from backend.search import tokens_for

ITEM_TYPES = {"movie", "book", "music", "article", "game", "other"}


def get_item(db, owner, item_id, deleted=False):
    sql = "SELECT * FROM items WHERE id=? AND owner_id=?"
    if not deleted:
        sql += " AND deleted_at IS NULL"
    return db.execute(sql, (item_id, owner)).fetchone()


def audit(db, owner, action, item_id=None, detail=""):
    db.execute(
        "INSERT INTO activity_logs(user_id,item_id,action,detail) VALUES(?,?,?,?)",
        (owner, item_id, action, detail),
    )


def record_change(db, item, operation, tokens=""):
    item_id = item["id"]
    db.execute(
        """INSERT INTO item_revisions(item_id,version,title,description,item_type,operation,creator,release_year,tags,cover_url,source_url)
           VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
        (item_id, item["version"], item["title"], item["description"], item["item_type"], operation,
         item["creator"], item["release_year"], item["tags"], item["cover_url"], item["source_url"]),
    )
    db.execute("DELETE FROM item_fts WHERE rowid=?", (item_id,))
    if operation != "delete":
        db.execute(
            "INSERT INTO item_fts(rowid,title,description,tokens) VALUES(?,?,?,?)",
            (item_id, item["title"], item["description"], tokens),
        )
    db.execute(
        "INSERT INTO sync_jobs(item_id,target_version,operation) VALUES(?,?,?)",
        (item_id, item["version"], "delete" if operation == "delete" else "upsert"),
    )
    audit(db, item["owner_id"], operation, item_id, str(item["version"]))


def insert_item(db, owner, title, description, item_type, *, item_id=None, public=True, details=("", "", "", "", "")):
    tokens = tokens_for(title, " ".join((description, *details[:3])), item_type)
    row = db.execute(
        """INSERT INTO items(id,owner_id,title,description,item_type,is_public,creator,release_year,tags,cover_url,source_url)
           VALUES(?,?,?,?,?,?,?,?,?,?,?) RETURNING *""",
        (item_id, owner, title, description, item_type, int(public), *details),
    ).fetchone()
    record_change(db, row, "create", tokens)
    return row
