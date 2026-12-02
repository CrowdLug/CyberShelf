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


def item_tokens(item):
    if item["deleted_at"] is not None:
        return ""
    text = " ".join(item[key] for key in ("description", "creator", "release_year", "tags"))
    return tokens_for(item["title"], text, item["item_type"])


def record_change(db, item, operation, *, actor_id):
    item_id = item["id"]
    db.execute(
        """INSERT INTO item_revisions(item_id,version,title,description,item_type,operation,creator,release_year,tags,cover_url,source_url)
           VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
        (item_id, item["version"], item["title"], item["description"], item["item_type"], operation,
         item["creator"], item["release_year"], item["tags"], item["cover_url"], item["source_url"]),
    )
    # item_fts 由 items 上的触发器同步，这里只写索引载荷。
    db.execute(
        "UPDATE items SET search_tokens=? WHERE id=?",
        (item_tokens(item), item_id),
    )
    db.execute(
        "INSERT INTO sync_jobs(item_id,target_version,operation) VALUES(?,?,?)",
        (item_id, item["version"], "delete" if operation == "delete" else "upsert"),
    )
    audit(db, actor_id, operation, item_id, str(item["version"]))


def insert_item(db, owner, title, description, item_type, *, item_id=None, public=True, actor_id=None, details=("", "", "", "", "")):
    row = db.execute(
        """INSERT INTO items(id,owner_id,title,description,item_type,is_public,creator,release_year,tags,cover_url,source_url)
           VALUES(?,?,?,?,?,?,?,?,?,?,?) RETURNING *""",
        (item_id, owner, title, description, item_type, int(public), *details),
    ).fetchone()
    record_change(db, row, "create", actor_id=owner if actor_id is None else actor_id)
    return row
