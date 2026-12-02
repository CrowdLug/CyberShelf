import json
import re
import secrets
import sqlite3
from datetime import timedelta
from hashlib import sha256
from pathlib import Path
from threading import Lock

from flask import Flask, abort, g, jsonify, redirect, render_template, request, session, url_for
from werkzeug.exceptions import HTTPException

from backend.config import ROOT, settings
from backend.database import connect, initialize

# Status code per SQLite extended constraint error name.
CONSTRAINTS = {
    "SQLITE_CONSTRAINT_UNIQUE": (409, "唯一约束冲突"),
    "SQLITE_CONSTRAINT_PRIMARYKEY": (409, "唯一约束冲突"),
    "SQLITE_CONSTRAINT_FOREIGNKEY": (400, "外键约束失败"),
    "SQLITE_CONSTRAINT_CHECK": (400, "CHECK 约束失败"),
    "SQLITE_CONSTRAINT_NOTNULL": (400, "非空约束失败"),
}
CONSTRAINT_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}(?:\.[A-Za-z_][A-Za-z0-9_]{0,63})?")

# Covers may be external HTTPS URLs; styles and scripts are same-origin files only.
CSP = ("default-src 'self'; img-src 'self' https: data:; style-src 'self'; "
       "object-src 'none'; base-uri 'self'; frame-ancestors 'none'")


def secret_key(config):
    if not config["SECRET_KEY"]:
        raise RuntimeError("缺少会话密钥，请设置环境变量 CYBERSHELF_SECRET_KEY 后重启服务")
    return config["SECRET_KEY"]


def create_app(overrides=None):
    frontend = ROOT / "frontend"
    app = Flask(__name__, template_folder=str(frontend / "templates"),
                static_folder=str(frontend / "static"), static_url_path="/static")
    app.config.update(settings())
    app.config.update(overrides or {})
    initialize(app.config["DB_PATH"])
    app.secret_key = secret_key(app.config)
    app.extensions["cybershelf_checks"] = {"lock": Lock()}
    app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
                      SESSION_COOKIE_SECURE=bool(app.config["SESSION_COOKIE_SECURE"]),
                      SESSION_COOKIE_NAME="cybershelf_session", MAX_CONTENT_LENGTH=65536,
                      PERMANENT_SESSION_LIFETIME=timedelta(hours=12))

    assets = {
        file.relative_to(frontend / "static").as_posix(): sha256(file.read_bytes()).hexdigest()[:12]
        for directory in ("js", "css", "vendor")
        for file in (frontend / "static" / directory).glob("*")
        if file.suffix in {".js", ".css"}
    }

    @app.template_global()
    def static_asset(filename):
        return url_for("static", filename=filename, v=assets[filename])

    @app.after_request
    def cache_static(response):
        if request.endpoint == "static" and response.status_code in (200, 206, 304):
            filename = request.view_args["filename"]
            if filename in assets and request.args.get("v") == assets[filename]:
                response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
            elif filename.endswith(".webp"):
                response.content_type = "image/webp"
                response.headers["Cache-Control"] = "public, max-age=3600"
        return response

    @app.after_request
    def security_headers(response):
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Content-Security-Policy", CSP)
        return response

    @app.before_request
    def check_session():
        if not request.path.startswith("/api/"):
            return
        if request.endpoint in {"submission.save", "submission.resubmit"}:
            request.max_content_length = 22 * 1024 * 1024
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            token = request.headers.get("X-CSRF-Token", "")
            expected = session.get("csrf", "")
            if not expected or not secrets.compare_digest(token.encode(), expected.encode()):
                abort(403, "请求令牌已失效，请刷新页面")
        if request.endpoint in {"api.me", "api.register", "api.login"}:
            return
        if request.endpoint is None:
            return
        user_id = session.get("user_id")
        user = get_db().execute("SELECT id,username,is_admin FROM users WHERE id=?", (user_id,)).fetchone()
        if user is None:
            abort(401, "请先登录")
        g.user = dict(user)

    @app.teardown_appcontext
    def close_database(_error):
        db = g.pop("db", None)
        if db is not None:
            db.close()

    @app.errorhandler(HTTPException)
    def error_response(error):
        if request.path.startswith("/api/"):
            return jsonify(error=error.description), error.code
        return error

    @app.errorhandler(sqlite3.IntegrityError)
    def constraint_error(error):
        app.logger.info("Constraint prevented write: %s", error)
        status, label = CONSTRAINTS.get(getattr(error, "sqlite_errorname", ""), (409, "未知约束"))
        # Only schema identifiers are echoed; other text may quote statement content.
        tail = str(error).rpartition(" failed: ")[2]
        name = tail if CONSTRAINT_IDENTIFIER.fullmatch(tail) else ""
        return jsonify(error=f"数据已存在或违反完整性约束（{label}{'：' + name if name else ''}）"), status

    @app.get("/")
    @app.get("/<any(items,search,graph,performance,admin,auth,favorites,ask,submissions):page>")
    @app.get("/items/<int:item_id>")
    def page_view(page="home", item_id=None):
        if page in {"performance", "admin"}:
            user = get_db().execute("SELECT is_admin FROM users WHERE id=?", (session.get("user_id"),)).fetchone()
            if user is None:
                return redirect("/auth?next=/" + page)
            if not user["is_admin"]:
                return redirect("/")
        return render_template("app.html", page="detail" if item_id is not None else page, item_id=item_id,
                               graph_script=static_asset("vendor/cytoscape.min.js"),
                               performance_script=static_asset("vendor/echarts.min.js"))

    @app.get("/api/performance")
    def performance_api():
        if not g.user["is_admin"]:
            abort(403, "仅管理员可查看性能报告")
        folder = Path(app.config["EXPERIMENT_PATH"])

        def report(name, default):
            path = folder / name
            return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else default

        graph_report = report("graph.json", {})
        production = report("graph-production.json", {})
        retrieval = report("search-catalog.json", None) or report("search.json", None)
        return jsonify(results=graph_report.get("results", []), production=production.get("results", []),
                       retrieval=retrieval, search_scope=report("search-scope.json", None),
                       consistency=report("consistency-v6.json", None))

    from backend.api import api
    from backend.submissions import submission
    app.register_blueprint(api)
    app.register_blueprint(submission)
    return app


def get_db():
    from flask import current_app

    if "db" not in g:
        g.db = connect(current_app.config["DB_PATH"])
    return g.db


def main():
    from waitress import serve

    app = create_app()
    port = app.config["PORT"]
    print(f"CyberShelf http://127.0.0.1:{port}", flush=True)
    serve(app, host="127.0.0.1", port=port, threads=4)


if __name__ == "__main__":
    main()
