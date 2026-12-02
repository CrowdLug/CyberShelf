import json
import re
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from secrets import token_urlsafe
from threading import Lock
from urllib.parse import urlsplit

import redis
import httpx
from flask import Blueprint, abort, current_app, g, jsonify, request, session
from werkzeug.security import check_password_hash, generate_password_hash

from backend import graph, hot, jobs, vector
from backend.app import get_db
from backend.answers import PUBLIC_SOURCES, SOURCE_FIELDS, catalog_answer, generate_answer, generate_local_answer
from backend.database import transaction
from backend.items import ITEM_TYPES, audit, get_item, insert_item, record_change
from backend.search import search

api = Blueprint("api", __name__, url_prefix="/api")
MODES = {"exact", "keyword", "semantic", "hybrid"}
ITEM_COLUMNS = ("id,title,item_type,version,cover_url,creator,release_year,tags,updated_at,"
                "is_public,owner_id,view_count")


def owner():
    return g.user["id"]


def payload():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        abort(400, "请提供 JSON 对象")
    return data


def field(data, name, maximum, minimum=0):
    value = data.get(name, "" if minimum == 0 else None)
    if not isinstance(value, str) or not minimum <= len(value.strip()) <= maximum:
        abort(400, f"{name} 的长度应为 {minimum}–{maximum}")
    return value.strip()


def number(value, name, minimum=1, maximum=2**63-1):
    try:
        if type(value) not in (int, str):
            raise ValueError
        result = int(value)
    except (ValueError, OverflowError):
        abort(400, f"{name} 必须为整数")
    if not minimum <= result <= maximum:
        abort(400, f"{name} 超出范围")
    return result


def page_args():
    limit = number(request.args.get("limit", "100"), "limit", 1, 200)
    offset = number(request.args.get("offset", "0"), "offset", 0, 2**31-1)
    return limit, offset


def page_response(name, rows, limit, offset):
    rows = list(rows)
    return jsonify({name: [dict(row) for row in rows[:limit]],
                    "next_offset": offset + limit if len(rows) > limit else None})


def owned_item(db, item_id, deleted=False):
    item_id = number(item_id, "id")
    item = get_item(db, owner(), item_id, deleted)
    if item is None:
        abort(404, "找不到内容")
    return item


def any_item(db, item_id, deleted=False):
    item_id = number(item_id, "id")
    sql = "SELECT * FROM items WHERE id=?"
    if not deleted:
        sql += " AND deleted_at IS NULL"
    item = db.execute(sql, (item_id,)).fetchone()
    if item is None:
        abort(404, "找不到内容")
    return item


def readable_item(db, item_id):
    item = db.execute(
        "SELECT * FROM items WHERE id=? AND deleted_at IS NULL AND (is_public=1 OR owner_id=?)",
        (number(item_id, "id"), owner()),
    ).fetchone()
    if item is None:
        abort(404, "找不到这部作品")
    return item


def item_metadata(data, existing_cover=None):
    creator = field(data, "creator", 120)
    year = field(data, "release_year", 16)
    tags = field(data, "tags", 240)
    if year and (len(year) != 4 or not year.isascii() or not year.isdecimal()):
        abort(400, "发行年份请选择四位数字")
    urls = [field(data, name, 1800) for name in ("cover_url", "source_url")]
    for position, url in enumerate(urls):
        if not url or (position == 0 and url == existing_cover):
            continue
        try:
            parts = urlsplit(url)
            allowed = parts.scheme == "https" and parts.hostname and not (parts.username or parts.password)
        except ValueError:
            allowed = False
        if not allowed:
            abort(400, "封面和原文链接须使用 HTTPS 地址")
    return creator, year, tags, *urls


def content(data):
    item_type = field(data, "item_type", 20, 1)
    if item_type not in ITEM_TYPES:
        abort(400, "未知作品类别")
    return field(data, "title", 200, 1), field(data, "description", 5000), item_type


def identity(user):
    session.clear()
    session.permanent = True
    if user:
        session["user_id"] = user["id"]
    session["csrf"] = token_urlsafe(32)
    return {"user": dict(user) if user else None, "csrf": session["csrf"]}


@api.get("/me")
def me():
    if "csrf" not in session:
        session["csrf"] = token_urlsafe(32)
    user = get_db().execute("SELECT id,username,is_admin FROM users WHERE id=?",
                            (session.get("user_id"),)).fetchone()
    return jsonify(user=dict(user) if user else None, csrf=session["csrf"])


@api.post("/register")
def register():
    data = payload()
    username = field(data, "username", 40, 3)
    password = data.get("password")
    if not isinstance(password, str) or not 8 <= len(password) <= 128:
        abort(400, "密码须为 8–128 个字符")
    password_hash = generate_password_hash(password)
    db = get_db()
    with transaction(db):
        if db.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
            abort(409, "这个用户名已有人使用，请换一个")
        user = db.execute("INSERT INTO users(username,password_hash) VALUES(?,?) RETURNING id,username,is_admin",
                          (username, password_hash)).fetchone()
        audit(db, user["id"], "register")
    return jsonify(identity(user)), 201


@api.post("/login")
def login():
    data = payload()
    username = field(data, "username", 40, 3)
    password = data.get("password")
    if not isinstance(password, str) or not 8 <= len(password) <= 128:
        abort(401, "用户名或密码不正确")
    db = get_db()
    user = db.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
    if user is None or not check_password_hash(user["password_hash"], password):
        abort(401, "用户名或密码不正确")
    audit(db, user["id"], "login")
    return jsonify(identity({key: user[key] for key in ("id", "username", "is_admin")}))


@api.post("/logout")
def logout():
    audit(get_db(), owner(), "logout")
    return jsonify(identity(None))


def item_window(viewer, item_type, column, after, limit, offset, *, backwards=False):
    # Merge disjoint owner and public index scans in chronological order.
    direction = "ASC" if backwards else "DESC"
    comparison = ">" if backwards else "<"
    cursor = f" AND ({column},id){comparison}(?,?)" if after else ""
    head = (viewer, item_type, item_type, *(after or ()))
    sql = f"""SELECT {ITEM_COLUMNS},created_at FROM (
        SELECT {ITEM_COLUMNS},created_at FROM items
            WHERE owner_id=? AND deleted_at IS NULL AND (? IS NULL OR item_type=?){cursor}
        UNION ALL
        SELECT {ITEM_COLUMNS},created_at FROM items
            WHERE is_public=1 AND deleted_at IS NULL AND owner_id<>? AND (? IS NULL OR item_type=?){cursor}
        ) ORDER BY {column} {direction},id {direction} LIMIT ? OFFSET ?"""
    return sql, (*head, *head, limit, offset)


def keyset(value):
    # 可选游标 after=<排序时间>,<编号>：按 id 续页，提供时忽略 page。
    if not value:
        return None
    parts = value.split(",")
    if len(parts) != 2:
        abort(400, "游标格式应为 after=<时间戳>,<编号>")
    return number(parts[0], "时间戳"), number(parts[1], "作品编号")


@api.get("/items")
def list_items():
    db = get_db()
    item_type = request.args.get("type") or None
    limit = number(request.args.get("limit", "24"), "limit", 1, 1000)
    page = number(request.args.get("page", "1"), "页码", 1, 2**31-1)
    if item_type and item_type not in ITEM_TYPES:
        abort(400, "未知作品类别")
    order = request.args.get("sort", "updated")
    if order not in {"created", "updated"}:
        abort(400, "请选择有效的排序方式")
    column = "created_at" if order == "created" else "updated_at"
    after = keyset(request.args.get("after"))
    before = keyset(request.args.get("before"))
    if before and after:
        abort(400, "每次只接受一个翻页方向")
    scope = "(owner_id=? OR is_public=1) AND deleted_at IS NULL"
    counts = total = pages = None
    if request.args.get("counts") != "0":
        counts = dict(db.execute(f"SELECT item_type,count(*) FROM items WHERE {scope} GROUP BY item_type", (owner(),)))
        total = counts.get(item_type, 0) if item_type else sum(counts.values())
        pages = max(1, (total + limit - 1) // limit)
    if not (after or before) and pages:
        page = min(page, pages)
    offset = 0 if after or before else (page - 1) * limit
    rows = [dict(row) for row in db.execute(
        *item_window(owner(), item_type, column, after or before, limit + 1, offset, backwards=bool(before))
    )]
    items = rows[:limit]
    if before:
        items.reverse()
    def cursor(item):
        return f"{item[column]},{item['id']}"
    next_cursor = cursor(items[-1]) if items and (before or len(rows) > limit) else None
    has_previous = len(rows) > limit if before else bool(after or offset)
    prev_cursor = cursor(items[0]) if items and has_previous else None
    for item in items:
        item.pop("created_at", None)
    return jsonify(items=items, total=total, page=page, pages=pages, categories=counts,
                   next_cursor=next_cursor, prev_cursor=prev_cursor)


@api.get("/items/options")
def item_options():
    limit, offset = page_args()
    db = get_db()
    query = field(request.args, "q", 200)
    selected = request.args.get("selected")
    where = "deleted_at IS NULL AND (is_public=1 OR owner_id=?)"
    params = [owner()]
    if request.args.get("owned") == "1":
        where += " AND owner_id=?"
        params.append(owner())
    if request.args.get("public") == "1":
        where += " AND is_public=1"
    if request.args.get("favorited") == "1":
        where += " AND EXISTS (SELECT 1 FROM favorites f WHERE f.user_id=? AND f.item_id=items.id)"
        params.append(owner())
    collection = request.args.get("collection")
    if collection:
        where += " AND NOT EXISTS (SELECT 1 FROM collection_items c WHERE c.owner_id=? AND c.collection_id=? AND c.item_id=items.id)"
        params.extend((owner(), number(collection, "分组")))
    excluded = request.args.get("exclude")
    if excluded:
        where += " AND id<>?"
        params.append(number(excluded, "作品"))
    base = f"SELECT id,title,owner_id,item_type,release_year FROM items WHERE {where}"
    selection = db.execute(base + " AND id=?", (*params, number(selected, "作品"))).fetchone() if selected else None
    rows = db.execute(base + " AND instr(lower(title),lower(?))>0 ORDER BY title,id LIMIT ? OFFSET ?",
                      (*params, query, limit + 1, offset)).fetchall()
    return jsonify(items=[dict(row) for row in rows[:limit]], selected=dict(selection) if selection else None,
                   next_offset=offset + limit if len(rows) > limit else None)


@api.post("/items")
def create_item():
    require_admin()
    data = payload()
    values = content(data)
    details = item_metadata(data)
    db = get_db()
    with transaction(db):
        item = insert_item(db, owner(), *values, details=details)
    hot.invalidate(current_app.config, owner())
    return jsonify(item=dict(item)), 201


VIEW_LOCK = Lock()
VIEW_INVALIDATED_AT = {}


def invalidate_hot_after_view(config):
    # Comparing rank thresholds needs a full activity_logs scan, so throttle instead:
    # the leaderboard may stay stale for up to 30 seconds after a counted view.
    now = time.monotonic()
    with VIEW_LOCK:
        if now - VIEW_INVALIDATED_AT.get(config["DB_PATH"], 0.0) < 30:
            return
        VIEW_INVALIDATED_AT[config["DB_PATH"]] = now
    hot.invalidate(config)


@api.get("/items/<int:item_id>")
def item_details(item_id):
    db = get_db()
    item = readable_item(db, item_id)
    recent_view = """SELECT 1 FROM activity_logs WHERE item_id=? AND user_id=? AND action='view'
                     AND created_at>=unixepoch()-1800 LIMIT 1"""
    viewer = (item_id, owner())
    counted = False
    if not db.execute(recent_view, viewer).fetchone():
        with transaction(db):
            # Recheck under the write lock so concurrent requests only count once.
            if not db.execute(recent_view, viewer).fetchone():
                views = db.execute("UPDATE items SET view_count=view_count+1 WHERE id=? RETURNING view_count",
                                   (item_id,)).fetchone()[0]
                audit(db, owner(), "view", item_id)
                counted = True
    if counted:
        item = {**dict(item), "view_count": views}
        invalidate_hot_after_view(current_app.config)
    attachment = db.execute("""SELECT f.submission_id,f.filename FROM submission_files f JOIN submissions s
        ON s.id=f.submission_id WHERE s.item_id=? AND s.status='approved'""", (item_id,)).fetchone()
    return jsonify(item=dict(item), attachment=dict(attachment) if attachment else None, **engagement(db, item_id))


@api.put("/items/<int:item_id>")
@api.delete("/items/<int:item_id>")
def change_item(item_id):
    require_admin()
    deleting = request.method == "DELETE"
    if deleting:
        data = request.get_json(silent=True)
        data = data if isinstance(data, dict) else {}
        version = data.get("version", request.args.get("version"))
    else:
        data = payload()
        version = data.get("version")
    if version is None:
        abort(400, "请提供内容版本号 version：PUT 放在 JSON 里，DELETE 也可用 ?version=N")
    expected = number(version, "version")
    db = get_db()
    if not deleting:
        values = content(data)
    with transaction(db):
        current = any_item(db, item_id)
        if deleting:
            query = """UPDATE items SET deleted_at=unixepoch(),updated_at=unixepoch(),version=version+1
                       WHERE id=? AND version=? RETURNING *"""
            parameters = (item_id, expected)
        else:
            details = item_metadata({**dict(current), **data}, existing_cover=current["cover_url"])
            query = """UPDATE items SET title=?,description=?,item_type=?,creator=?,release_year=?,tags=?,
                       cover_url=?,source_url=?,updated_at=unixepoch(),version=version+1
                       WHERE id=? AND version=? RETURNING *"""
            parameters = (*values, *details, item_id, expected)
        row = db.execute(query, parameters).fetchone()
        if row is None:
            abort(409, "内容已被修改，请刷新后重试")
        record_change(db, row, "delete" if deleting else "update", actor_id=owner())
    if deleting:
        hot.invalidate(current_app.config, owner())
    return jsonify(item=dict(row))


@api.get("/items/<int:item_id>/revisions")
def revisions(item_id):
    require_admin()
    db = get_db()
    any_item(db, item_id, deleted=True)
    rows = db.execute("SELECT * FROM item_revisions WHERE item_id=? ORDER BY version DESC", (item_id,))
    return jsonify(revisions=list(map(dict, rows)))


@api.get("/collections")
def collections():
    db = get_db()
    limit, offset = page_args()
    groups = {row["id"]: {**dict(row), "items": []} for row in db.execute(
        "SELECT * FROM collections WHERE owner_id=? ORDER BY id LIMIT ? OFFSET ?", (owner(), limit + 1, offset)
    )}
    next_offset = offset + limit if len(groups) > limit else None
    if next_offset is not None:
        groups.popitem()
    for row in db.execute(
        """SELECT ci.collection_id,i.* FROM collection_items ci JOIN items i ON i.id=ci.item_id
           WHERE ci.owner_id=? AND ci.collection_id IN (SELECT value FROM json_each(?))
             AND i.deleted_at IS NULL AND (i.is_public=1 OR i.owner_id=ci.owner_id)
           ORDER BY ci.added_at,ci.item_id""", (owner(), json.dumps(list(groups)))
    ):
        item = dict(row)
        groups[item.pop("collection_id")]["items"].append(item)
    return jsonify(collections=list(groups.values()), next_offset=next_offset)


@api.post("/collections")
def create_collection():
    name = field(payload(), "name", 80, 1)
    db = get_db()
    with transaction(db):
        if db.execute("SELECT 1 FROM collections WHERE owner_id=? AND name=?", (owner(), name)).fetchone():
            abort(409, "你已经有同名分组了")
        row = db.execute("INSERT INTO collections(owner_id,name) VALUES(?,?) RETURNING *",
                         (owner(), name)).fetchone()
        audit(db, owner(), "collection_create", detail=name)
    return jsonify(collection={**dict(row), "items": []}), 201


@api.delete("/collections/<int:collection_id>")
def delete_collection(collection_id):
    db = get_db()
    with transaction(db):
        deleted = db.execute("DELETE FROM collections WHERE id=? AND owner_id=?",
                             (number(collection_id, "id"), owner()))
        if deleted.rowcount == 0:
            abort(404, "找不到收藏夹")
        audit(db, owner(), "collection_delete", detail=str(collection_id))
    return jsonify(message="已删除收藏夹")


@api.post("/collections/<int:collection_id>/items/<int:item_id>")
@api.delete("/collections/<int:collection_id>/items/<int:item_id>")
def membership(collection_id, item_id):
    db = get_db()
    with transaction(db):
        group = db.execute("SELECT id FROM collections WHERE id=? AND owner_id=?",
                           (number(collection_id, "id"), owner())).fetchone()
        if group is None:
            abort(404, "找不到收藏夹")
        readable_item(db, item_id)
        if request.method == "DELETE":
            db.execute("DELETE FROM collection_items WHERE owner_id=? AND collection_id=? AND item_id=?",
                       (owner(), collection_id, item_id))
        else:
            db.execute("INSERT OR IGNORE INTO collection_items(owner_id,collection_id,item_id) VALUES(?,?,?)",
                       (owner(), collection_id, item_id))
        audit(db, owner(), "collection_membership", item_id, str(collection_id))
    return jsonify(message="收藏夹已更新")


@api.get("/items/<int:item_id>/links")
def list_links(item_id):
    db = get_db()
    limit, offset = page_args()
    item = readable_item(db, item_id)
    relation = field(request.args, "relation_type", 40)
    rows = db.execute(
        """SELECT l.*,dest.title AS to_title FROM links l JOIN items dest ON dest.id=l.to_item_id
           WHERE l.owner_id=? AND l.from_item_id=? AND dest.deleted_at IS NULL
           AND (dest.is_public=1 OR dest.owner_id=?)
           AND (?='' OR l.relation_type=?) ORDER BY l.id LIMIT ? OFFSET ?""",
        (item["owner_id"], item_id, owner(), relation, relation, limit, offset)
    )
    return jsonify(links=list(map(dict, rows)))


@api.post("/links")
def add_link():
    require_admin()
    data = payload()
    origin = number(data.get("from_item_id"), "from_item_id")
    destination = number(data.get("to_item_id"), "to_item_id")
    kind = field(data, "relation_type", 40, 1)
    reason = field(data, "reason", 500)
    if origin == destination:
        abort(400, "不能关联到内容自身")
    db = get_db()
    with transaction(db):
        source = readable_item(db, origin)
        target = readable_item(db, destination)
        if source["owner_id"] != target["owner_id"] and not (source["is_public"] and target["is_public"]):
            abort(400, "跨作者关联需要两部公开作品")
        link = db.execute(
            """INSERT INTO links(owner_id,from_item_id,to_item_id,relation_type,reason)
               VALUES(?,?,?,?,?) RETURNING *""", (source["owner_id"], origin, destination, kind, reason)
        ).fetchone()
        audit(db, owner(), "link_create", origin, str(destination))
    return jsonify(link=dict(link)), 201


@api.delete("/links/<int:link_id>")
def delete_link(link_id):
    require_admin()
    db = get_db()
    with transaction(db):
        found = db.execute("SELECT from_item_id,to_item_id FROM links WHERE id=?", (link_id,)).fetchone()
        if found is None:
            abort(404, "找不到关联")
        readable_item(db, found["from_item_id"])
        readable_item(db, found["to_item_id"])
        db.execute("DELETE FROM links WHERE id=?", (link_id,))
        audit(db, owner(), "link_delete", found["from_item_id"], str(link_id))
    return jsonify(message="关联已删除")


@api.get("/items/<int:item_id>/graph")
def graph_paths(item_id):
    db = get_db()
    item = readable_item(db, item_id)
    depth = number(request.args.get("depth", "3"), "depth", 1, 3)
    relation = field(request.args, "relation_type", 40) or None
    start = time.perf_counter()
    limit = 500
    # The recursive CTE budget includes its seed. Keep one extra path to detect truncation.
    result = graph.paths(db, item["owner_id"], item_id, depth, relation, budget=limit + 2, viewer_id=owner())
    return jsonify(paths=result[:limit], elapsed_ms=round((time.perf_counter() - start)*1000, 3),
                   truncated=len(result) > limit)


@api.get("/search")
def query_items():
    q = field(request.args, "q", 240)
    mode = request.args.get("mode", "hybrid")
    if mode not in MODES:
        abort(400, "未知检索模式")
    db = get_db()
    ids = None
    if request.args.get("start"):
        start = number(request.args.get("start"), "start")
        item = readable_item(db, start)
        depth = number(request.args.get("depth") or "3", "depth", 1, 3)
        relation = field(request.args, "relation_type", 40) or None
        ids = graph.scope(db, item["owner_id"], start, depth, relation, viewer_id=owner())
    if not q:
        return jsonify(items=[], mode=mode, effective_mode=mode)
    result, effective = search(db, current_app.config, None, q, mode, allowed_ids=ids, viewer_id=owner())
    return jsonify(items=result, mode=mode, effective_mode=effective)


@api.get("/hot")
def hot_items():
    items, source = hot.top(get_db(), current_app.config, owner())
    return jsonify(items=items, source=source)


def item_rank(db, item_id):
    return hot.stat(db, current_app.config, item_id)


def engagement(db, item_id):
    stats = item_rank(db, item_id)
    favorited = db.execute("SELECT 1 FROM favorites WHERE user_id=? AND item_id=?", (owner(), item_id)).fetchone()
    if not stats:
        stats = dict(db.execute("""SELECT
            (SELECT count(*) FROM favorites WHERE item_id=?) AS favorite_count,
            (SELECT count(*) FROM comments WHERE item_id=?) AS comment_count""", (item_id, item_id)).fetchone())
    return dict(rank=stats.get("rank"), heat=stats.get("heat", 0), favorited=bool(favorited),
                favorite_count=stats["favorite_count"], comment_count=stats["comment_count"],
                **comment_page(db, item_id))


def comment_page(db, item_id, before=None):
    rows = list(db.execute("""
        SELECT comments.id,comments.body,comments.created_at,users.username,
               (comments.user_id=? OR ?) AS can_delete
        FROM comments JOIN users ON users.id=comments.user_id
        WHERE comments.item_id=? AND (? IS NULL OR comments.id<?)
        ORDER BY comments.id DESC LIMIT 21
    """, (owner(), int(g.user["is_admin"]), item_id, before, before)))
    return dict(comments=list(map(dict, rows[:20])), next_before=rows[19]["id"] if len(rows)>20 else None)


@api.get("/items/<int:item_id>/comments")
def older_comments(item_id):
    db = get_db()
    readable_item(db, item_id)
    before = request.args.get("before")
    return jsonify(**comment_page(db, item_id, number(before, "评论编号") if before is not None else None))


@api.get("/items/<int:item_id>/engagement")
def item_engagement(item_id):
    db = get_db()
    readable_item(db, item_id)
    if request.args.get("rank_only") == "1":
        stats = item_rank(db, item_id)
        return jsonify(rank=stats.get("rank"), heat=stats.get("heat", 0))
    return jsonify(**engagement(db, item_id))


@api.get("/favorites")
def favorites():
    limit, offset = page_args()
    rows = get_db().execute("""
        SELECT items.* FROM favorites JOIN items ON items.id=favorites.item_id
        WHERE favorites.user_id=? AND items.deleted_at IS NULL AND (items.is_public=1 OR items.owner_id=?)
        ORDER BY favorites.created_at DESC,items.id DESC LIMIT ? OFFSET ?
    """, (owner(), owner(), limit + 1, offset))
    return page_response("items", rows, limit, offset)


@api.put("/items/<int:item_id>/favorite")
@api.delete("/items/<int:item_id>/favorite")
def favorite(item_id):
    db = get_db()
    with transaction(db):
        readable_item(db, item_id)
        if request.method == "PUT":
            db.execute("INSERT OR IGNORE INTO favorites(user_id,item_id) VALUES(?,?)", (owner(), item_id))
        else:
            db.execute("DELETE FROM favorites WHERE user_id=? AND item_id=?", (owner(), item_id))
    hot.invalidate(current_app.config)
    return jsonify(**engagement(db, item_id))


@api.post("/items/<int:item_id>/comments")
def create_comment(item_id):
    body = field(payload(), "body", 1000, 1)
    db = get_db()
    with transaction(db):
        readable_item(db, item_id)
        db.execute("INSERT INTO comments(item_id,user_id,body) VALUES(?,?,?)", (item_id, owner(), body))
    hot.invalidate(current_app.config)
    return jsonify(**engagement(db, item_id)), 201


@api.delete("/items/<int:item_id>/comments/<int:comment_id>")
def delete_comment(item_id, comment_id):
    db = get_db()
    with transaction(db):
        readable_item(db, item_id)
        result = db.execute("DELETE FROM comments WHERE id=? AND item_id=? AND (user_id=? OR ?)",
                            (number(comment_id, "id"), item_id, owner(), int(g.user["is_admin"])))
        if not result.rowcount:
            abort(404, "找不到可删除的评论")
    hot.invalidate(current_app.config)
    return jsonify(**engagement(db, item_id))


@api.get("/ask")
def ask_status():
    config = current_app.config
    return jsonify(available=bool(config.get("GEMINI_API_KEY")),
                   local_model=config.get("OLLAMA_MODEL") or None)


ASK_LOCK = Lock()
ASK_ACTIVE = {"total": 0, "users": set()}


@contextmanager
def ask_slot(user_id):
    with ASK_LOCK:
        if user_id in ASK_ACTIVE["users"]:
            abort(429, "你已有一个提问正在处理，请等它结束后再试")
        if ASK_ACTIVE["total"] >= 2:
            abort(429, "问答服务正忙，请稍后再试")
        ASK_ACTIVE["users"].add(user_id)
        ASK_ACTIVE["total"] += 1
    try:
        yield
    finally:
        with ASK_LOCK:
            ASK_ACTIVE["users"].discard(user_id)
            ASK_ACTIVE["total"] -= 1


@api.post("/ask")
def ask():
    data = payload()
    question = field(data, "question", 240, 2)
    with ask_slot(owner()):
        return answer_question(data, question)


def answer_question(data, question):
    db = get_db()
    config = current_app.config
    documents = {}
    titles = re.findall(r"《([^》]+)》", question)[:4]
    facts = catalog_answer(db, question, titles)
    if facts is not None:
        answer, sources = facts
        return jsonify(answer=answer, sources=sources, mode="catalog")
    for title in titles:
        matches = db.execute(PUBLIC_SOURCES + " AND title=? COLLATE NOCASE ORDER BY id LIMIT 4",
                             (title.strip(),))
        documents.update((item["id"], item) for item in matches)
    if titles:
        results = list(documents.values())[:4]
    else:
        results, _ = search(db, config, None, question, "hybrid", limit=4)
    sources = [{name: item[name] for name in SOURCE_FIELDS}
               for item in results]
    key = config.get("GEMINI_API_KEY")
    if not sources:
        return jsonify(answer="馆藏里暂未找到相关作品。可以试试作品名或更短的关键词。",
                       sources=[], mode="local")
    unavailable = False
    if key and data.get("consent") is True:
        try:
            answer = generate_answer(question, sources, key)
            return jsonify(answer=answer, sources=sources, mode="gemini")
        except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError, AttributeError) as error:
            current_app.logger.warning("Gemini question failed (%s)", type(error).__name__)
            unavailable = True
    if config.get("OLLAMA_MODEL"):
        try:
            answer = generate_local_answer(question, sources, config)
            return jsonify(answer=answer, sources=sources, mode="ollama", model=config["OLLAMA_MODEL"],
                           fallback=unavailable)
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as error:
            current_app.logger.warning("Ollama question failed (%s)", type(error).__name__)
            unavailable = True
    summary = "\n".join(f"{item['title']}：{item['description'][:180]}" for item in sources)
    return jsonify(answer=summary, sources=sources, mode="local", fallback=unavailable)


def require_admin():
    if not g.user["is_admin"]:
        abort(403, "此操作需要管理员权限")


@api.get("/admin/catalog")
def admin_catalog():
    require_admin()
    db = get_db()
    query = field(request.args, "q", 200)
    page = number(request.args.get("page", "1"), "页码", 1, 2**31-1)
    total = db.execute("SELECT count(*) FROM items WHERE instr(lower(title),lower(?))>0", (query,)).fetchone()[0]
    pages = max(1, (total + 19) // 20)
    page = min(page, pages)
    rows = db.execute("""SELECT i.id,i.title,i.description,i.item_type,i.is_public,i.deleted_at,u.username AS maintainer
        FROM items i JOIN users u ON u.id=i.owner_id WHERE instr(lower(i.title),lower(?))>0
        ORDER BY i.id DESC LIMIT 20 OFFSET ?""", (query,(page-1)*20))
    return jsonify(items=list(map(dict, rows)), total=total, page=page, pages=pages)


def check_services(db, config):
    redis_status = "ok"
    chroma_status = "ok"
    consistency = None
    try:
        hot.client(config).ping()
    except redis.RedisError:
        redis_status = "offline"
    try:
        vector.heartbeat(config)
        consistency = jobs.reconcile(db, config, None, dry_run=True)
    except vector.VectorUnavailable:
        chroma_status = "offline"
    return dict(redis=redis_status, chroma=chroma_status, consistency=consistency)


@api.get("/admin/checks")
def admin_checks():
    require_admin()
    state = current_app.extensions["cybershelf_checks"]
    snapshot = state.get("snapshot")
    refresh = request.args.get("refresh") == "1"
    if snapshot and not refresh and time.monotonic() - snapshot[0] < 20:
        return jsonify(**snapshot[1])
    if not state["lock"].acquire(blocking=False):
        return jsonify(**snapshot[1]) if snapshot else (jsonify(checking=True), 202)
    try:
        result = check_services(get_db(), current_app.config)
        state["snapshot"] = (time.monotonic(), result)
        return jsonify(**result)
    finally:
        state["lock"].release()


@api.get("/admin/status")
def status():
    require_admin()
    config = current_app.config
    db = get_db()
    checks = {} if request.args.get("summary") == "1" else check_services(db, config)
    rows = list(map(dict, db.execute(
        """SELECT j.*,i.title FROM sync_jobs j JOIN items i ON i.id=j.item_id
           ORDER BY j.id DESC LIMIT 50"""
    )))
    counts = dict(db.execute(
        """SELECT j.status,count(*) FROM sync_jobs j JOIN items i ON i.id=j.item_id
           GROUP BY j.status"""
    ).fetchall())
    synced, stamp = db.execute(
        """SELECT count(*),max(j.finished_at) FROM items i JOIN sync_jobs j
           ON j.item_id=i.id AND j.target_version=i.version
           WHERE i.deleted_at IS NULL AND j.status='done' AND j.operation='upsert'""",
    ).fetchone()
    path = Path(config["DB_PATH"])
    bytes_used = sum(file.stat().st_size for file in (path, Path(str(path)+"-wal")) if file.is_file())
    overview = dict(db.execute("""SELECT
        (SELECT count(*) FROM users) AS users,
        (SELECT count(*) FROM users WHERE is_admin=1) AS admins,
        (SELECT count(*) FROM items WHERE is_public=1 AND deleted_at IS NULL) AS published,
        (SELECT count(*) FROM items WHERE is_public=0 AND deleted_at IS NULL) AS private,
        (SELECT count(*) FROM items WHERE deleted_at IS NOT NULL) AS removed,
        (SELECT count(*) FROM comments) AS comments, (SELECT count(*) FROM favorites) AS favorites,
        (SELECT count(*) FROM links) AS links,
        (SELECT count(*) FROM submissions WHERE status='pending') AS pending_reviews,
        (SELECT count(*) FROM submissions WHERE status='approved') AS approved,
        (SELECT count(*) FROM submissions WHERE status='returned') AS returned""").fetchone())
    return jsonify(overview=overview, sqlite="ok",
                   pending=counts.get("pending", 0)+counts.get("processing", 0),
                   failed=counts.get("failed", 0), synced=synced, db_bytes=bytes_used,
                   index_updated_at=stamp, jobs=rows, **checks)


@api.post("/admin/<any(retry,reconcile,rebuild):action>")
def repair(action):
    require_admin()
    db = get_db()
    config = current_app.config
    try:
        if action == "retry":
            count = jobs.retry_failed(db, None)
            message = f"已重新入队 {count} 个任务"
        elif action == "reconcile":
            counts = jobs.reconcile(db, config, None)
            message = f"已检查搜索目录，安排 {counts['queued']} 项更新，清理 {counts['removed']} 条无对应作品的记录"
        else:
            count = len(hot.rebuild(db, config, owner()))
            message = f"已从 SQLite 重建热榜，共 {count} 条"
    except (vector.VectorUnavailable, redis.RedisError):
        abort(503, "服务暂不可用，请恢复服务后重试")
    audit(db, owner(), "admin_"+action)
    return jsonify(message=message)
