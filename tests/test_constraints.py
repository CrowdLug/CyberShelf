"""约束矩阵：schema.sql 里每条 CHECK、唯一键与外键都配一条应当被拒绝的写入。"""

import sqlite3

import pytest

from backend.database import connect, initialize

SEED = (
    "INSERT INTO users(id,username,password_hash,is_admin) VALUES (1,'alice','x',1),(2,'bobby','y',0)",
    """INSERT INTO items(id,owner_id,title,description,item_type,view_count,search_tokens) VALUES
        (1,1,'银河帝国','科幻小说','book',3,'银河 帝国 科幻 小说 book'),
        (2,1,'深海','纪录片','movie',1,'深海 纪录片 movie'),
        (3,2,'星际穿越','科幻电影','movie',0,'星际 穿越 科幻 电影 movie')""",
    "INSERT INTO collections(id,owner_id,name) VALUES (1,1,'SciFi'),(2,2,'SciFi')",
    "INSERT INTO collection_items(owner_id,collection_id,item_id) VALUES (1,1,2)",
    "INSERT INTO links(owner_id,from_item_id,to_item_id,relation_type) VALUES (1,1,2,'LINK')",
    """INSERT INTO item_revisions(item_id,version,title,description,item_type,operation)
        VALUES (1,1,'银河帝国','科幻小说','book','create')""",
    "INSERT INTO comments(item_id,user_id,body) VALUES (1,2,'好看')",
    "INSERT INTO favorites(user_id,item_id) VALUES (2,1)",
    """INSERT INTO submissions(id,author_id,title,description,item_type,creator,release_year,tags,status,item_id)
        VALUES (1,2,'投稿','描述','book','作者','2020','标签','pending',NULL),
               (2,2,'投稿二','描述','book','作者','2020','标签','approved',3)""",
    "INSERT INTO submission_files(submission_id,filename,mime,content) VALUES (1,'稿件.txt','text/plain',x'00')",
)

ITEM_INSERT = """INSERT INTO items(owner_id,title,description,item_type,view_count,version,is_public)
    VALUES (1,?,?,?,?,?,?)"""

SUBMISSION_INSERT = """INSERT INTO submissions(author_id,title,description,item_type,creator,release_year,tags,status,item_id,round)
    VALUES (2,'标题','描述',?,'作者','2020','标签',?,?,?)"""


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "app.db"
    initialize(path)
    connection = connect(path)
    for statement in SEED:
        connection.execute(statement)
    try:
        yield connection
    finally:
        connection.close()


@pytest.mark.parametrize("username,is_admin", [
    pytest.param("ab", 0, id="username-two-chars"),
    pytest.param("x" * 41, 0, id="username-forty-one-chars"),
    pytest.param("ALICE", 0, id="username-case-duplicate"),
    pytest.param("carol", 2, id="is-admin-not-boolean"),
])
def test_users_constraints(db, username, is_admin):
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("INSERT INTO users(username,password_hash,is_admin) VALUES(?,?,?)",
                   (username, "x", is_admin))


@pytest.mark.parametrize("title,description,item_type,view_count,version,is_public", [
    pytest.param("", "描述", "book", 0, 1, 0, id="title-empty"),
    pytest.param("   ", "描述", "book", 0, 1, 0, id="title-blank"),
    pytest.param("x" * 201, "描述", "book", 0, 1, 0, id="title-two-hundred-one-chars"),
    pytest.param("合法标题", "x" * 5001, "book", 0, 1, 0, id="description-over-limit"),
    pytest.param("合法标题", "描述", "podcast", 0, 1, 0, id="item-type-not-in-enum"),
    pytest.param("合法标题", "描述", "book", -1, 1, 0, id="view-count-negative"),
    pytest.param("合法标题", "描述", "book", 0, 0, 0, id="version-below-one"),
    pytest.param("合法标题", "描述", "book", 0, 1, 2, id="is-public-not-boolean"),
])
def test_items_constraints(db, title, description, item_type, view_count, version, is_public):
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(ITEM_INSERT, (title, description, item_type, view_count, version, is_public))


@pytest.mark.parametrize("owner_id,name", [
    pytest.param(1, "scifi", id="name-case-duplicate"),
    pytest.param(1, "   ", id="name-blank"),
])
def test_collections_constraints(db, owner_id, name):
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("INSERT INTO collections(owner_id,name) VALUES(?,?)", (owner_id, name))


@pytest.mark.parametrize("owner_id,from_item_id,to_item_id,relation_type", [
    pytest.param(1, 1, 1, "LINK", id="self-loop"),
    pytest.param(1, 1, 2, "LINK", id="duplicate-link"),
    pytest.param(1, 1, 3, "LINK", id="endpoint-owned-by-someone-else"),
    pytest.param(1, 1, 99, "LINK", id="endpoint-does-not-exist"),
])
def test_links_constraints(db, owner_id, from_item_id, to_item_id, relation_type):
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("INSERT INTO links(owner_id,from_item_id,to_item_id,relation_type) VALUES(?,?,?,?)",
                   (owner_id, from_item_id, to_item_id, relation_type))


@pytest.mark.parametrize("item_id,version", [
    pytest.param(1, 1, id="duplicate-item-version"),
    pytest.param(1, 0, id="version-below-one"),
])
def test_item_revisions_constraints(db, item_id, version):
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("""INSERT INTO item_revisions(item_id,version,title,description,item_type,operation)
            VALUES(?,?,?,?,?,?)""", (item_id, version, "标题", "描述", "book", "update"))


@pytest.mark.parametrize("body", [
    pytest.param("x" * 1001, id="body-over-limit"),
    pytest.param("   ", id="body-blank"),
])
def test_comments_constraints(db, body):
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("INSERT INTO comments(item_id,user_id,body) VALUES(1,2,?)", (body,))


@pytest.mark.parametrize("item_type,status,item_id,round_number", [
    pytest.param("book", "rejected", None, 1, id="status-not-in-enum"),
    pytest.param("book", "approved", None, 1, id="approved-without-item"),
    pytest.param("book", "pending", 1, 1, id="pending-with-item"),
    pytest.param("book", "pending", None, 1.5, id="round-not-integer"),
    pytest.param("book", "pending", None, 0, id="round-below-one"),
    pytest.param("podcast", "pending", None, 1, id="item-type-not-in-enum"),
])
def test_submissions_constraints(db, item_type, status, item_id, round_number):
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(SUBMISSION_INSERT, (item_type, status, item_id, round_number))


def test_submission_files_require_existing_submission(db):
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("""INSERT INTO submission_files(submission_id,filename,mime,content)
            VALUES(999,'a.txt','text/plain',x'00')""")


def test_submission_files_are_deleted_with_submission(db):
    assert db.execute("SELECT count(*) FROM submission_files").fetchone()[0] == 1
    db.execute("DELETE FROM submissions WHERE id=1")
    assert db.execute("SELECT count(*) FROM submission_files").fetchone()[0] == 0


def test_favorites_primary_key_deduplicates(db):
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("INSERT INTO favorites(user_id,item_id) VALUES(2,1)")


def test_collection_items_rejects_group_owned_by_another_user(db):
    assert db.execute("SELECT owner_id FROM collections WHERE id=1").fetchone()[0] == 1
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("INSERT INTO collection_items(owner_id,collection_id,item_id) VALUES(2,1,1)")


def test_boundary_values_are_accepted(db):
    db.execute("INSERT INTO users(username,password_hash) VALUES(?, 'x')", ("a" * 3,))
    db.execute("INSERT INTO users(username,password_hash) VALUES(?, 'x')", ("b" * 40,))
    db.execute("INSERT INTO users(username,password_hash) VALUES(?, 'x')", ("Carol",))
    item_id = db.execute(
        "INSERT INTO items(owner_id,title,description,item_type,view_count,version) "
        "VALUES(1,?,?,'book',0,1) RETURNING id", ("z" * 200, "d" * 5000)
    ).fetchone()[0]
    for item_type in ("movie", "book", "music", "article", "game", "other"):
        db.execute("INSERT INTO items(owner_id,title,description,item_type) VALUES(1,'标题','描述',?)",
                   (item_type,))
    assert db.execute("SELECT count(*) FROM collections WHERE name='SciFi'").fetchone()[0] == 2
    db.execute("INSERT INTO collections(owner_id,name) VALUES(2,?)", ("c" * 80,))
    db.execute("INSERT INTO comments(item_id,user_id,body) VALUES(1,2,?)", ("b" * 1000,))
    db.execute("""INSERT INTO submissions(author_id,title,description,item_type,creator,release_year,tags,status,item_id)
        VALUES(2,'标题','描述','book','作者','2020','标签','approved',?)""", (item_id,))
    assert db.execute("SELECT count(*) FROM items WHERE item_type='other'").fetchone()[0] == 1
    assert db.execute("SELECT count(*) FROM users WHERE length(username) IN (3,40)").fetchone()[0] == 2
    assert db.execute("SELECT count(*) FROM collections WHERE name=?", ("c" * 80,)).fetchone()[0] == 1
    assert db.execute("SELECT count(*) FROM comments WHERE length(body)=1000").fetchone()[0] == 1
    assert db.execute("SELECT status FROM submissions WHERE item_id=?", (item_id,)).fetchone()[0] == "approved"
