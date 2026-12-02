import pytest

from backend.app import create_app
from backend.database import contextmanager_connection
from backend.items import insert_item


@pytest.fixture
def ask(tmp_path):
    path = tmp_path / "ask.db"
    app = create_app(dict(DB_PATH=path, TESTING=True, SECRET_KEY="test",
                          CHROMA_PORT=1, OLLAMA_MODEL="", GEMINI_API_KEY=None))
    client = app.test_client()
    with contextmanager_connection(path) as db:
        db.execute("INSERT INTO users(id,username,password_hash) VALUES(1,'reader','x'),(2,'author','x')")
        for title, kind, creator, year, public in [
            ("记忆碎片", "movie", "克里斯托弗·诺兰", "2000", True),
            ("另一部电影", "movie", "另一位导演", "2000", True),
            ("导演笔记", "book", "克里斯托弗·诺兰", "2000", True),
            ("旧日故事", "movie", "某导演", "2021", True),
            ("私有作品", "movie", "克里斯托弗·诺兰", "2000", False),
        ]:
            insert_item(db, 2, title, "故事发生在2000年的海港。" if title == "旧日故事" else "作品资料。",
                        kind, public=public, details=(creator, year, "", "", ""))
    with client.session_transaction() as session:
        session.update(user_id=1, csrf="test-token")

    def post(question):
        response = client.post("/api/ask", json={"question": question},
                               headers={"X-CSRF-Token":"test-token"})
        assert response.status_code == 200
        return response.get_json()
    return post


@pytest.mark.parametrize("question,expected", [
    ("诺兰在2000年拍的是哪部电影？", {"记忆碎片"}),
    ("2000年上映的电影有哪些？", {"记忆碎片", "另一部电影"}),
    ("诺兰写过哪些书？", {"导演笔记"}),
    ("虚构导演在2000年拍过的电影", set()),
    ("虚构书名的作者是谁？", set()),
    ("《私有作品》的导演是谁？", set()),
    ("记忆碎片哪一年上映的？", {"记忆碎片"}),
    ("谁是记忆碎片的导演？", {"记忆碎片"}),
])
def test_structured_catalog_facts_require_matching_sources(ask, question, expected):
    result = ask(question)
    assert result["mode"] == "catalog"
    assert {r["title"] for r in result["sources"]} == expected


def test_story_year_is_not_used_as_release_year(ask):
    result = ask("有没有故事发生在2000年的海港的作品？")
    assert result["mode"] == "local"
    assert result["sources"][0]["title"] == "旧日故事"
    quoted = ask("《旧日故事》的剧情发生在哪一年？")
    assert quoted["mode"] == "local" and "2000" in quoted["answer"]
