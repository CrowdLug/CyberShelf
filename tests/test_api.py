import json
import re
import sqlite3
from pathlib import Path

import pytest

from backend import hot
from backend.app import create_app
from backend.database import contextmanager_connection, transaction
from backend.models import TABLES
from scripts.backup import copy_database


@pytest.fixture
def system(tmp_path):
    path = tmp_path / "app.db"
    app = create_app({"DB_PATH": path, "TESTING": True, "SECRET_KEY": "test",
                      "REDIS_URL": "redis://127.0.0.1:1/0", "CHROMA_PORT": 1,
                      "GEMINI_API_KEY": None, "OLLAMA_MODEL": ""})
    return app, path


def account(app, username, admin=True):
    client = app.test_client()
    token = client.get("/api/me").json["csrf"]
    response = client.post("/api/register", json={"username": username, "password": "test-password"},
                           headers={"X-CSRF-Token": token})
    assert response.status_code == 201
    assert response.json["user"]["is_admin"] == 0
    if admin:
        with contextmanager_connection(app.config["DB_PATH"]) as db:
            db.execute("UPDATE users SET is_admin=1 WHERE username=?", (username,))
    return client, {"X-CSRF-Token": response.json["csrf"]}


def add(client, headers, title="月球探险"):
    result = client.post("/api/items", headers=headers,
                         json={"title": title, "description": "科幻宇宙航行", "item_type": "movie"})
    assert result.status_code == 201
    return result.json["item"]


def test_schema_and_api_access(system):
    app, path = system
    with contextmanager_connection(path) as db:
        names = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert {*TABLES, "item_fts"} <= names
        assert db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert db.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    guest = app.test_client()
    assert guest.get("/api/items").status_code == 401
    assert guest.post("/api/register", json={}).status_code == 403
    alice, ah = account(app, "alice")
    bob, bh = account(app, "bobby", admin=False)
    item = add(alice, ah)
    path = f"/api/items/{item['id']}"
    assert bob.get(path).status_code == 200
    assert bob.post("/api/items", headers=bh, json=item).status_code == 403
    assert bob.put(path, headers=bh, json={**item, "title": "Forbidden"}).status_code == 403
    assert bob.delete(path, headers=bh, json={"version":1}).status_code == 403
    assert bob.get("/api/search?q=宇宙&mode=keyword").json["items"][0]["id"] == item["id"]
    assert bob.get("/api/admin/status").status_code == 403
    assert bob.get("/api/performance").status_code == 403
    assert alice.get(path).json["item"]["view_count"] == 2
    assert alice.get("/api/hot").json["source"] == "sqlite"


def test_admin_overview_skips_remote_checks_and_reuses_recent_snapshot(system, monkeypatch):
    app, _ = system
    admin, _ = account(app, "check-admin")
    reader, _ = account(app, "check-reader", admin=False)
    calls = []

    def check_services(db, config):
        calls.append(1)
        return dict(redis="ok", chroma="ok", consistency=None)

    monkeypatch.setattr("backend.api.check_services", check_services)
    assert admin.get("/api/admin/status?summary=1").json["sqlite"] == "ok"
    assert reader.get("/api/admin/checks").status_code == 403
    assert not calls
    assert admin.get("/api/admin/checks").json["redis"] == "ok"
    assert admin.get("/api/admin/checks").json["chroma"] == "ok"
    assert len(calls) == 1
    assert admin.get("/api/admin/checks?refresh=1").status_code == 200
    assert len(calls) == 2


def test_social_ranking_and_grounded_answers(system, monkeypatch):
    app, _ = system
    admin, ah = account(app, "editor")
    user, uh = account(app, "reader", admin=False)
    first = add(admin, ah)
    second = add(admin, ah, "深空航行")
    target = f"/api/items/{second['id']}"
    initial = user.get(target).json
    assert user.get(target).json["item"]["view_count"] == 1
    assert initial["heat"] == 2
    assert user.get(target + "/engagement?rank_only=1").json == {
        "rank": initial["rank"], "heat": initial["heat"],
    }
    for _i in range(2):
        saved = user.put(target+"/favorite", headers=uh).json
        assert saved["favorite_count"] == 1 and saved["heat"] == 6
    assert user.get("/api/favorites").json["items"][0]["id"] == second["id"]
    assert not admin.get("/api/favorites").json["items"]
    for text in ("我喜欢这部。", "值得再看。"):
        posted = user.post(target+"/comments", headers=uh, json={"body":text})
        assert posted.status_code == 201 and posted.json["heat"] == 9
    assert user.get("/api/hot").json["items"][0]["id"] == second["id"] != first["id"]
    assert user.delete(target+"/favorite", headers=uh).json["heat"] == 5
    question = {"question":"深空航行"}
    assert user.post("/api/ask", headers=uh, json=question).json["mode"] == "local"
    app.config["GEMINI_API_KEY"] = "fake-for-test"
    monkeypatch.setattr("backend.api.generate_answer", lambda query, items, key: f"{items[0]['title']} [1]")
    assert user.post("/api/ask", headers=uh, json=question).json["mode"] == "local"
    assert user.post("/api/ask", headers=uh, json={**question,"consent":True}).json["mode"] == "gemini"
    assert not user.get("/api/ask").json.get("key")


def test_answer_provider_fallback_keeps_catalog_sources(system, monkeypatch):
    import httpx

    app, _ = system
    admin, ah = account(app, "catalog-admin")
    reader, rh = account(app, "catalog-reader", admin=False)
    item = add(admin, ah, "深空探测")
    add(admin, ah, "深空探测续集")
    app.config.update(OLLAMA_MODEL="qwen3:1.7b", GEMINI_API_KEY="mock-key")

    def offline(*_args):
        raise httpx.ConnectError("unavailable")

    monkeypatch.setattr("backend.api.generate_answer", offline)
    monkeypatch.setattr("backend.api.generate_local_answer", lambda question, sources, config: "推荐《深空探测》[1]。")
    response = reader.post("/api/ask", headers=rh, json={"question": "深空探测"})
    assert response.json["mode"] == "ollama"
    assert not response.json["fallback"]
    quoted = reader.post("/api/ask", headers=rh, json={"question": "《深空探测》有何看点？"})
    assert [source["id"] for source in quoted.json["sources"]] == [item["id"]]

    response = reader.post("/api/ask", headers=rh, json={"question": "深空探测", "consent": True})
    assert response.json["mode"] == "ollama" and response.json["fallback"]

    monkeypatch.setattr("backend.api.generate_local_answer", offline)
    response = reader.post("/api/ask", headers=rh, json={"question": "深空探测"})
    assert response.json["mode"] == "local" and response.json["fallback"]

    response = reader.post("/api/ask", headers=rh, json={"question": "AbracadabraUnavailable"})
    assert response.json["sources"] == [] and not response.json.get("fallback")


def test_local_answer_discards_unsupported_quotes():
    from backend.answers import render_evidence

    items = [{"title": "攻壳机动队", "description": "探讨意识和身体关系的科幻动画"}]
    mismatch = '{"matches":[{"source":1,"quote":"主角叫阿三"},{"source":2,"quote":"科幻动画"}]}'
    assert "资料不足" in render_evidence(mismatch, items)
    match = '{"matches":[{"source":1,"quote":"《攻壳机动队》：探讨意识和身体关系"}]}'
    assert render_evidence(match, items) == "《攻壳机动队》 [1]\n探讨意识和身体关系"


def test_versions_optimistic_lock_fts_and_atomic_rollback(system):
    app, path = system
    client, headers = account(app, "alice")
    row = add(client, headers)
    uri = f"/api/items/{row['id']}"
    assert client.put(uri, headers=headers, json={**row, "title": "太阳系"}).json["item"]["version"] == 2
    assert client.put(uri, headers=headers, json=row).status_code == 409
    with contextmanager_connection(path) as db:
        db.execute("""CREATE TRIGGER force_error BEFORE INSERT ON sync_jobs
                      BEGIN SELECT RAISE(ABORT,'forced experiment'); END""")
    revision = {**row, "version": 2, "title": "断线实验"}
    assert client.put(uri, headers=headers, json=revision).status_code == 409
    with contextmanager_connection(path) as db:
        assert db.execute("SELECT title,version FROM items").fetchone()[:] == ("太阳系", 2)
        assert db.execute("SELECT count(*) FROM item_revisions").fetchone()[0] == 2
        assert db.execute("SELECT i.title FROM item_fts JOIN items i ON i.id=item_fts.rowid").fetchone()[0] == "太阳系"
        assert db.execute("SELECT count(*) FROM sync_jobs").fetchone()[0] == 2
        db.execute("DROP TRIGGER force_error")
    assert client.delete(uri, headers=headers, json={"version": 2}).status_code == 200
    assert client.get(uri).status_code == 404
    assert client.get("/api/search?q=太阳系&mode=keyword").json["items"] == []
    assert [r["operation"] for r in client.get(uri+"/revisions").json["revisions"]] == ["delete", "update", "create"]


def test_graph_cycles_parallel_paths_scoped_search_and_foreign_keys(system):
    app, path = system
    client, headers = account(app, "alice")
    another, other_headers = account(app, "bobby")
    a,b,c,d = [add(client, headers, name)["id"] for name in ("起点", "线索甲", "线索乙", "银河结局")]
    outsider = add(another, other_headers, "银河私稿")
    for src, dst in ((a,b),(a,c),(b,c),(b,d),(c,a),(c,d)):
        assert client.post("/api/links", headers=headers,
                           json={"from_item_id":src,"to_item_id":dst,"relation_type":"LINK"}).status_code == 201
    uri = f"/api/items/{a}/graph"
    assert client.get(uri+"?depth=4").status_code == 400
    paths = client.get(uri+"?depth=3").json["paths"]
    assert sum(p["ids"][-1] == d for p in paths) == 3
    assert all(len(set(p["ids"])) == len(p["ids"]) for p in paths)
    assert client.get(uri+"?depth=1").json["paths"][-1]["depth"] == 1
    assert [x["id"] for x in client.get(f"/api/search?q=银河&mode=exact&start={a}&depth=3").json["items"]] == [d]
    owner = client.get("/api/me").json["user"]["id"]
    with contextmanager_connection(path) as db:
        db.execute("UPDATE items SET is_public=0 WHERE id=?", (outsider["id"],))
        with pytest.raises(sqlite3.IntegrityError):
            with transaction(db):
                db.execute("INSERT INTO links(owner_id,from_item_id,to_item_id,relation_type) VALUES(?,?,?,?)",
                           (owner, a, outsider["id"], "LINK"))
    assert client.post("/api/links", headers=headers,
                       json={"from_item_id":a,"to_item_id":a,"relation_type":"LINK"}).status_code == 400
    assert client.delete(f"/api/items/{c}", headers=headers, json={"version":1}).status_code == 200
    assert all(c not in p["ids"] for p in client.get(uri).json["paths"])


def test_published_submission_cross_author_graph(system):
    app, path = system
    admin, ah = account(app, "curator")
    writer, wh = account(app, "contributor", admin=False)
    reader, _ = account(app, "visitor", admin=False)
    target = add(admin, ah, "编辑作品")["id"]
    end = add(admin, ah, "终点")["id"]
    submission = writer.post("/api/submissions", headers=wh, json={
        "title":"投稿作品","description":"测试跨作者关联","item_type":"book"}).json["id"]
    origin = admin.post(f"/api/admin/submissions/{submission}/review", headers=ah,
                        json={"round":1,"decision":"approve"}).json["item_id"]
    for a,b in [(origin,target),(target,end)]:
        link = admin.post("/api/links", headers=ah, json={
            "from_item_id":a,"to_item_id":b,"relation_type":"LINK"})
        assert link.status_code == 201
    graph_url = f"/api/items/{origin}/graph"
    assert reader.get(graph_url).json["paths"][-1]["ids"] == [origin,target,end]
    assert reader.get(f"/api/search?mode=exact&q=终点&start={origin}").json["items"][0]["id"] == end
    with contextmanager_connection(path) as db:
        db.execute("UPDATE items SET is_public=0 WHERE id=?", (target,))
        assert db.execute("SELECT user_id FROM activity_logs WHERE action='link_create' AND item_id=?",
                          (origin,)).fetchone()[0] == admin.get("/api/me").json["user"]["id"]
    for client in [reader,writer]:
        assert client.get(graph_url).json["paths"] == []
        assert client.get(f"/api/items/{origin}/links").json["links"] == []
        assert client.get(f"/api/search?mode=exact&q=终点&start={origin}").json["items"] == []


def test_cursor_navigation_after_insert_and_catalog_answer(system):
    app, _ = system
    editor, headers = account(app, "editor")
    for title in ("一","二","三","四"):
        add(editor, headers, title)
    url = "/api/items?sort=created&limit=2&type=movie"
    first = editor.get(url).json
    added = editor.post("/api/items",headers=headers,json=dict(title="记忆碎片", description="倒叙电影",
        item_type="movie",creator="克里斯托弗·诺兰",release_year="2000")).json["item"]
    second = editor.get(url + "&counts=0&after=" + first["next_cursor"]).json
    assert [i["title"] for i in second["items"]] == ["二","一"] and second["total"] is None
    assert editor.get(url + "&before=" + second["prev_cursor"]).json["items"] == first["items"]
    answer = editor.post("/api/ask",headers=headers,json={"question":"诺兰在2000年拍的是哪部电影"}).json
    assert answer["mode"] == "catalog" and answer["sources"][0]["id"] == added["id"]
    assert "诺兰" in answer["answer"] and "2000" in answer["answer"]


def test_graph_reports_truncation_only_when_an_extra_path_exists(system):
    app, path = system
    reader, _ = account(app, "path-reader", admin=False)
    with contextmanager_connection(path) as db, transaction(db):
        db.executemany("INSERT INTO items(id,owner_id,title,item_type,is_public) VALUES(?,1,?,'article',1)",
                       [(i, f"作品{i}") for i in range(1, 503)])
        db.executemany("INSERT INTO links(owner_id,from_item_id,to_item_id,relation_type) VALUES(1,1,?,'NEXT')",
                       [(i,) for i in range(2, 502)])
    full = reader.get("/api/items/1/graph?depth=1").get_json()
    assert len(full["paths"]) == 500 and full["truncated"] is False
    with contextmanager_connection(path) as db:
        db.execute("INSERT INTO links(owner_id,from_item_id,to_item_id,relation_type) VALUES(1,1,502,'NEXT')")
    overflow = reader.get("/api/items/1/graph?depth=1").get_json()
    assert len(overflow["paths"]) == 500 and overflow["truncated"] is True


def test_collections_and_snapshot_restore(system, tmp_path):
    app, source = system
    client, headers = account(app, "alice")
    item = add(client, headers)
    group = client.post("/api/collections", headers=headers, json={"name":"科幻"}).json["collection"]
    membership = f"/api/collections/{group['id']}/items/{item['id']}"
    assert client.post(membership, headers=headers).status_code == 200
    assert client.get("/api/collections").json["collections"][0]["items"][0]["id"] == item["id"]
    second = client.post("/api/collections", headers=headers, json={"name": "想看"}).json["collection"]
    page = client.get("/api/collections?limit=1&offset=1").json["collections"]
    assert [row["id"] for row in page] == [second["id"]]
    assert page[0]["items"] == []
    assert client.get("/api/collections?offset=2").json["collections"] == []
    snapshot = copy_database(source, tmp_path / "backup.db")
    restored = copy_database(snapshot, tmp_path / "restored.db")
    assert client.delete(membership, headers=headers).status_code == 200
    with contextmanager_connection(restored) as db:
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert db.execute("SELECT count(*) FROM collection_items").fetchone()[0] == 1
    with pytest.raises(FileExistsError):
        copy_database(source, snapshot)



def test_readers_group_public_favorites_and_preserve_privacy(system):
    app, path = system
    admin, ah = account(app, "editor")
    reader, rh = account(app, "reader", admin=False)
    work = add(admin, ah)
    group = reader.post("/api/collections", headers=rh, json={"name":"想看"}).json["collection"]["id"]
    uri = f"/api/collections/{group}/items/{work['id']}"
    reader.put(f"/api/items/{work['id']}/favorite", headers=rh)
    for _ in range(2):
        assert reader.post(uri, headers=rh).status_code == 200
    assert [r["id"] for r in reader.get("/api/collections").json["collections"][0]["items"]] == [work["id"]]
    assert admin.delete(uri, headers=ah).status_code == 404
    assert admin.get("/api/collections").json["collections"] == []
    with contextmanager_connection(path) as db:
        db.execute("UPDATE items SET is_public=0 WHERE id=?", (work["id"],))
    assert reader.get("/api/collections").json["collections"][0]["items"] == []
    assert reader.post(uri, headers=rh).status_code == 404
    assert reader.get("/api/favorites").json["items"] == []
    assert admin.get(f"/api/items/{work['id']}/engagement").json["favorite_count"] == 1


def test_catalog_paging_search_visibility_and_graph(system):
    app, path = system
    editor, eh = account(app, "editor")
    reader, _ = account(app, "reader", admin=False)
    first, middle, last = [add(editor, eh, title)["id"] for title in ("起点", "私藏银幕", "银幕终点")]
    for src, dst in ((first,middle), (middle,last)):
        assert editor.post("/api/links", headers=eh, json={"from_item_id":src,"to_item_id":dst,
                                                          "relation_type":"RELATED_TO"}).status_code == 201
    with contextmanager_connection(path) as db:
        db.execute("UPDATE items SET is_public=0 WHERE id=?", (middle,))
        db.execute("UPDATE items SET updated_at=updated_at+100 WHERE id=?", (first,))
    items = reader.get("/api/items?limit=1&sort=created").json
    assert items["total"] == 2 and items["pages"] == 2 and items["items"][0]["id"] == last
    assert reader.get("/api/items?limit=1&sort=created&page=2").json["items"][0]["id"] == first
    assert reader.get("/api/items?limit=1&sort=updated").json["items"][0]["id"] == first
    assert items["categories"] == {"movie":2}
    assert reader.get("/api/items?type=invalid").status_code == 400
    assert {r["id"] for r in reader.get("/api/items/options").json["items"]} == {first,last}
    assert not reader.get("/api/search?q=私藏&mode=exact").json["items"]
    assert editor.get("/api/search?q=私藏&mode=exact").json["items"][0]["id"] == middle
    assert not reader.get(f"/api/search?q=银幕&mode=exact&start={first}").json["items"]
    assert not reader.get(f"/api/items/{first}/graph").json["paths"]
    assert reader.get("/api/hot").json["items"] == []


def test_comments_pagination_and_moderation(system):
    app, path = system
    editor, eh = account(app, "editor")
    reader, rh = account(app, "reader", admin=False)
    other, oh = account(app, "other", admin=False)
    target = "/api/items/" + str(add(editor, eh)["id"])
    rid = reader.get("/api/me").json["user"]["id"]
    with contextmanager_connection(path) as db:
        db.executemany("INSERT INTO comments(item_id,user_id,body) VALUES(?,?,?)",
                       [(int(target.split("/")[-1]),rid,str(n)) for n in range(26)])
    first = reader.get(target+"/engagement").json
    assert first["comment_count"] == 26 and len(first["comments"]) == 20
    older = reader.get(target+f"/comments?before={first['next_before']}").json
    assert len(older["comments"]) == 6 and older["next_before"] is None
    assert [int(row["body"]) for row in first["comments"]+older["comments"]] == list(reversed(range(26)))
    url = target + "/comments/" + str(older["comments"][0]["id"])
    assert other.delete(url, headers=oh).status_code == 404
    assert reader.delete(url, headers=rh).json["comment_count"] == 25
    assert editor.delete(target+"/comments/"+str(first["comments"][0]["id"]),headers=eh).json["comment_count"] == 24


def test_submission_review_and_image_visibility(system):
    from io import BytesIO
    from PIL import Image

    app, db_path = system
    admin, ah = account(app, "editor")
    writer, wh = account(app, "writer", admin=False)
    reader, rh = account(app, "reader", admin=False)
    body = dict(title="月光速写",description="一份城市素描。",item_type="article",creator="小林")
    buf = BytesIO()
    Image.new("RGB",(90,120),"green").save(buf,"PNG")
    buf.seek(0)
    created = writer.post("/api/submissions",headers=wh,data={**body,"cover_file":(buf,"cover.png"),
                         "work_file":(BytesIO("作品正文".encode()),"我的稿件.txt")})
    assert created.status_code == 201,created.json
    sid = created.json["id"]
    uri = f"/api/submissions/{sid}"
    review = f"/api/admin/submissions/{sid}/review"
    assert not reader.get("/api/submissions").json["submissions"]
    assert not reader.get("/api/items").json["items"]
    assert not reader.get("/api/search?q=月光&mode=exact").json["items"]
    assert reader.get(uri+"/cover").status_code == 404
    assert reader.get(uri+"/file").status_code == 404
    assert admin.get(uri+"/file").data == "作品正文".encode()
    assert admin.get(uri+"/cover").mimetype == "image/webp"
    assert writer.get(uri+"/cover").status_code == 200
    assert reader.get("/api/admin/submissions").status_code == 403
    assert reader.get("/api/admin/catalog").status_code == 403
    assert writer.post(review,headers=wh,json=dict(decision="approve",round=1)).status_code == 403
    assert admin.post(review,headers=ah,json=dict(decision="return",round=1)).status_code == 400
    assert admin.post(review,headers=ah,json=dict(decision="return",round=1,note="请补上来源")).status_code == 200
    assert writer.get("/api/submissions").json["submissions"][0]["note"] == "请补上来源"
    assert reader.post(uri,headers=rh,json={**body,"round":1}).status_code == 404
    assert writer.post(uri,headers=wh,json={**body,"round":1,"source_url":"https://example.org/work"}).status_code == 201
    assert admin.post(review,headers=ah,json=dict(decision="approve",round=1)).status_code == 409
    assert admin.post(review,headers=ah,json=dict(decision="return",round=2,note="补充年份")).status_code == 200
    assert writer.post(uri,headers=wh,json={**body,"round":2,"release_year":"2026"}).status_code == 201
    approved = admin.post(review,headers=ah,json=dict(decision="approve",round=3))
    assert approved.status_code == 200
    history = writer.get("/api/submissions").json["submissions"][0]["reviews"]
    assert [(r["round"],r["decision"],r["note"]) for r in history] == [
        (1,"returned","请补上来源"), (2,"returned","补充年份"), (3,"approved","")]
    assert admin.post(review,headers=ah,json=dict(decision="approve",round=2)).status_code == 409
    downloaded = reader.get(uri+"/file")
    assert downloaded.data == "作品正文".encode() and "attachment" in downloaded.headers["Content-Disposition"]
    assert reader.get("/api/items/"+str(approved.json["item_id"])).json["attachment"]["filename"] == "我的稿件.txt"
    assert reader.get(uri+"/cover").status_code == 200
    row = reader.get("/api/search?q=月光&mode=exact").json["items"][0]
    assert row["id"] == approved.json["item_id"] and row["cover_url"] == uri+"/cover"
    assert admin.put(f"/api/items/{row['id']}",headers=ah,json=row).status_code == 200
    with contextmanager_connection(db_path) as db:
        assert db.execute("SELECT count(*) FROM items").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM sync_jobs WHERE target_version=1").fetchone()[0] == 1
    admin.delete(f"/api/items/{row['id']}",headers=ah,json={"version":2})
    with contextmanager_connection(db_path) as db:
        assert db.execute("SELECT owner_id FROM items WHERE id=?", (row["id"],)).fetchone()[0] == writer.get("/api/me").json["user"]["id"]
        actions = db.execute("""SELECT action,user_id FROM activity_logs WHERE item_id=?
                                AND action IN ('create','update','delete') ORDER BY id""", (row["id"],))
        admin_id = admin.get("/api/me").json["user"]["id"]
        assert [tuple(action) for action in actions] == [(name, admin_id) for name in ("create", "update", "delete")]
    assert reader.get(uri+"/cover").status_code == 404
    assert reader.get(uri+"/file").status_code == 404


def test_invalid_submission_and_global_admin_overview(system, monkeypatch):
    from io import BytesIO
    from backend import vector
    app, db_path = system
    admin, ah = account(app, "editor1")
    other, oh = account(app, "editor2")
    author, wh = account(app, "author",admin=False)
    row = add(other, oh,"别人的馆藏")
    body=dict(title="稿件",description="有内容",item_type="article")
    for file in ((BytesIO(b"not an image"),"fake.jpg"),(BytesIO(b"x"*(5*1024*1024+1)),"big.jpg")):
        assert author.post("/api/submissions",headers=wh,data={**body,"cover_file":file}).status_code in (400,413)
    assert author.post("/api/submissions",headers=wh,data={**body,"work_file":(BytesIO(b"broken"),"test.pdf")}).status_code == 400
    assert not author.get("/api/submissions").json["submissions"]
    assert author.post("/api/submissions",headers=wh,json=body).status_code == 201
    with contextmanager_connection(db_path) as db:
        db.execute("UPDATE items SET is_public=0 WHERE id=?", (row["id"],))
    def offline(config):
        raise vector.VectorUnavailable("offline")
    monkeypatch.setattr(vector,"heartbeat",offline)
    status=admin.get("/api/admin/status").json
    assert status["overview"]["users"] == 3 and status["overview"]["admins"] == 2
    assert status["overview"]["private"] == 1 and status["overview"]["pending_reviews"] == 1
    assert status["pending"] == 1 and status["jobs"][0]["item_id"] == row["id"]
    assert admin.get("/api/admin/catalog?q=别人").json["items"][0]["maintainer"]=="editor2"


def test_item_list_plan_uses_recent_indexes(system, monkeypatch):
    from backend.database import connect as database_connect

    app, path = system
    editor, _ = account(app, "editor")
    account(app, "outside", admin=False)
    with contextmanager_connection(path) as db:
        owner_id = db.execute("SELECT id FROM users WHERE username='editor'").fetchone()[0]
        stranger = db.execute("SELECT id FROM users WHERE username='outside'").fetchone()[0]
        db.executemany("""INSERT INTO items(owner_id,title,description,item_type,is_public,created_at,updated_at)
                          VALUES(?,?,?,?,?,?,?)""",
                       [(owner_id if n % 10 == 0 else stranger, f"计划作品{n}", "科幻宇宙航行",
                         "movie" if n % 2 else "book", 0 if n % 7 == 0 else 1,
                         1700000000 + n, 1700000000 + n) for n in range(400)])
        db.execute("ANALYZE")
    statements = []

    def traced(db_path):
        connection = database_connect(db_path)
        connection.set_trace_callback(statements.append)
        return connection

    monkeypatch.setattr("backend.app.connect", traced)

    def list_plan(url):
        statements.clear()
        assert editor.get(url).status_code == 200
        sql = next(row for row in statements if "UNION ALL" in row and "FROM items" in row)
        with contextmanager_connection(path) as db:
            return " | ".join(row[3] for row in db.execute("EXPLAIN QUERY PLAN " + sql))

    plan = list_plan("/api/items?limit=3&page=2")
    assert "idx_items_recent" in plan and "idx_items_public_recent" in plan, plan
    assert not re.search(r"SCAN items(?! USING INDEX)", plan), plan
    cursor_plan = list_plan("/api/items?limit=3&after=1700000300,5")
    assert "SEARCH items USING INDEX idx_items_recent" in cursor_plan, cursor_plan
    assert "idx_items_public_recent" in cursor_plan, cursor_plan
    assert not re.search(r"SCAN items(?! USING INDEX)", cursor_plan), cursor_plan


def test_item_cursor_pagination_matches_page_mode(system):
    app, path = system
    editor, eh = account(app, "editor")
    reader, _ = account(app, "reader", admin=False)
    ids = [add(editor, eh, f"续页作品{n}")["id"] for n in range(7)]
    with contextmanager_connection(path) as db:
        db.execute("UPDATE items SET created_at=1700000000,updated_at=1700000000 "
                   "WHERE id BETWEEN ? AND ?", (ids[0], ids[-1]))
        db.execute("UPDATE items SET is_public=0 WHERE id=?", (ids[3],))
    fields = {"id", "title", "item_type", "version", "cover_url", "creator", "release_year",
              "tags", "updated_at", "is_public", "owner_id", "view_count"}
    paged = [row for page in (1, 2, 3) for row in reader.get(f"/api/items?limit=2&page={page}").json["items"]]
    assert paged and all(set(row) == fields for row in paged)
    assert ids[3] not in {row["id"] for row in paged}
    for order in ("created", "updated"):
        walked, cursor = [], None
        for _ in range(4):
            url = f"/api/items?limit=2&sort={order}" + (f"&after={cursor}" if cursor else "")
            page = reader.get(url).json
            walked += page["items"]
            cursor = page["next_cursor"]
            if not cursor:
                break
        assert [row["id"] for row in walked] == [row["id"] for row in paged]
        assert len({row["id"] for row in walked}) == len(walked) == 6
    after = f"{walked[1]['updated_at']},{walked[1]['id']}"
    continued = reader.get(f"/api/items?limit=2&after={after}").json["items"]
    assert reader.get(f"/api/items?limit=2&after={after}&page=3").json["items"] == continued
    typed = reader.get(f"/api/items?limit=2&after={after}&type=movie").json
    assert typed["items"] and all(row["item_type"] == "movie" for row in typed["items"])
    assert editor.get("/api/items?limit=20").json["total"] == 7
    assert reader.get("/api/items?after=1").status_code == 400
    assert reader.get("/api/items?after=1,b").status_code == 400
    assert reader.get("/api/items?after=-1,2").status_code == 400


def test_item_rank_reads_single_cached_stat(system, monkeypatch):
    app, path = system
    editor, eh = account(app, "editor")
    reader, rh = account(app, "reader", admin=False)
    item = add(editor, eh)
    hits = []

    class Cache:
        def __init__(self, stats):
            self.stats = stats

        def hget(self, key, field):
            hits.append(field)
            return self.stats.get(field)

        def delete(self, *keys):
            return 1

    monkeypatch.setattr("backend.hot.invalidate", lambda *_args: None)
    cached = json.dumps({"rank": 4, "heat": 88, "favorite_count": 6, "comment_count": 2})
    monkeypatch.setattr("backend.hot.client", lambda config: Cache({str(item["id"]): cached}))

    def forbidden(_db):
        raise AssertionError("详情页不应再跑全量热榜聚合")

    monkeypatch.setattr("backend.hot.leaderboard", forbidden)
    detail = reader.get(f"/api/items/{item['id']}").json
    assert (detail["rank"], detail["heat"]) == (4, 88)
    assert (detail["favorite_count"], detail["comment_count"]) == (6, 2)
    assert hits == [str(item["id"])]
    assert reader.get(f"/api/items/{item['id']}/engagement?rank_only=1").json == {"rank": 4, "heat": 88}

    rebuilt = []

    def counted(db):
        rebuilt.append(1)
        return [{"id": item["id"], "rank": 2, "heat": 42, "favorite_count": 3, "comment_count": 1}]

    monkeypatch.setattr("backend.hot.leaderboard", counted)
    monkeypatch.setattr("backend.hot.client", lambda config: Cache({}))
    assert reader.get(f"/api/items/{item['id']}/engagement?rank_only=1").json == {"rank": 2, "heat": 42}
    assert rebuilt

    monkeypatch.undo()
    with contextmanager_connection(path) as db:
        expected = next(row for row in hot.leaderboard(db) if row["id"] == item["id"])
    live = reader.get(f"/api/items/{item['id']}/engagement?rank_only=1").json
    assert live == {"rank": expected["rank"], "heat": expected["heat"]}
    assert {"rank", "heat", "favorite_count", "comment_count"} <= set(expected)

def test_item_rank_skips_aggregate_for_items_without_activity(system, monkeypatch):
    app, path = system
    editor, eh = account(app, "editor")
    quiet = add(editor, eh, "没有任何互动的作品")
    busy = add(editor, eh, "有收藏的作品")
    reader, _ = account(app, "reader", admin=False)
    with contextmanager_connection(path) as db:
        reader_id = db.execute("SELECT id FROM users WHERE username='reader'").fetchone()[0]
        db.execute("INSERT INTO favorites(user_id,item_id) VALUES(?,?)", (reader_id, busy["id"]))

    class Cache:
        def hget(self, key, field):
            return None

        def delete(self, *keys):
            return 1

    monkeypatch.setattr("backend.hot.client", lambda config: Cache())
    aggregated = []

    def counting(db):
        aggregated.append(1)
        return []

    monkeypatch.setattr("backend.hot.leaderboard", counting)
    # 详情页的轮询接口不写浏览日志，最能体现"没有互动就不该聚合"。
    quiet_rank = reader.get(f"/api/items/{quiet['id']}/engagement?rank_only=1").json
    assert quiet_rank == {"rank": None, "heat": 0}
    assert aggregated == [], "没有任何互动的作品不该触发全量热榜聚合"
    reader.get(f"/api/items/{busy['id']}/engagement?rank_only=1")
    assert aggregated == [1], "有互动的作品仍需回落到全量聚合取真实名次"
