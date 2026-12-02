import json
from io import BytesIO
from pathlib import PurePath
import re

from flask import Blueprint, Response, abort, current_app, g, jsonify, request, send_file
from PIL import Image, ImageOps, UnidentifiedImageError

from backend import hot
from backend.api import content, field, item_metadata, number, owner, page_args, page_response, payload, require_admin
from backend.app import get_db
from backend.database import transaction
from backend.items import audit, insert_item

submission = Blueprint("submission", __name__, url_prefix="/api")
FIELDS = ("title", "description", "item_type", "creator", "release_year", "tags", "cover_url", "source_url")
LIST_SQL = """SELECT s.id,s.status,s.round,s.note,s.updated_at,s.item_id,s.author_id,
    s.title,s.description,s.item_type,s.creator,s.release_year,s.tags,s.cover_url,s.source_url,
    s.cover_image IS NOT NULL AS has_image,u.username AS author,r.username AS reviewer,
    (SELECT filename FROM submission_files f WHERE f.submission_id=s.id) AS filename
    FROM submissions s JOIN users u ON u.id=s.author_id LEFT JOIN users r ON r.id=s.reviewer_id"""


def image_bytes(file):
    if not file or not file.filename:
        return None
    raw = file.read(5 * 1024 * 1024 + 1)
    if len(raw) > 5 * 1024 * 1024:
        abort(413, "封面图片最大为 5 MB")
    try:
        with Image.open(BytesIO(raw), formats=("JPEG", "PNG", "WEBP")) as img:
            if img.width * img.height > 16_000_000:
                abort(400, "封面分辨率过大，请缩小后再上传")
            img.thumbnail((1000, 1400))
            frame = ImageOps.exif_transpose(img).convert("RGBA")
            cover = Image.new("RGB", frame.size, "white")
            cover.paste(frame, mask=frame.getchannel("A"))
            result = BytesIO()
            cover.save(result, "WEBP", quality=86)
            return result.getvalue()
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError):
        abort(400, "请选择能正常打开的 JPG、PNG 或 WebP 图片")


def work_file(file):
    if not file or not file.filename:
        return None
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", PurePath(file.filename).name)[:150].strip(". ")
    suffix = PurePath(name).suffix.lower()
    formats = {".txt":"text/plain", ".pdf":"application/pdf", ".mp3":"audio/mpeg",
               ".mp4":"video/mp4", ".jpg":"image/jpeg", ".jpeg":"image/jpeg", ".png":"image/png"}
    if suffix not in formats:
        abort(400, "作品文件支持 PDF、TXT、JPG、PNG、MP3 或 MP4")
    raw = file.read(16 * 1024 * 1024 + 1)
    if len(raw) > 16 * 1024 * 1024:
        abort(413, "作品文件最大为 16 MB，大文件可以填写作品来源链接")
    if suffix == ".txt":
        try:
            valid = bool(raw.decode("utf-8-sig").strip()) and b"\x00" not in raw
        except UnicodeDecodeError:
            valid = False
    else:
        valid = {".pdf":raw.startswith(b"%PDF-"), ".jpg":raw.startswith(b"\xff\xd8\xff"),
                 ".jpeg":raw.startswith(b"\xff\xd8\xff"), ".png":raw.startswith(b"\x89PNG\r\n\x1a\n"),
                 ".mp4":raw[4:8]==b"ftyp",
                 ".mp3":raw.startswith(b"ID3") or (len(raw)>1 and raw[0]==255 and raw[1]&224==224)}[suffix]
    if not valid:
        abort(400, "作品文件的内容与格式不一致，TXT 请保存为 UTF-8")
    return name, formats[suffix], raw


@submission.get("/submissions")
def mine():
    limit, offset = page_args()
    rows = get_db().execute(LIST_SQL + " WHERE s.author_id=? ORDER BY s.updated_at DESC,s.id DESC LIMIT ? OFFSET ?",
                            (owner(), limit + 1, offset))
    return submission_page(rows, limit, offset)


@submission.get("/admin/submissions")
def queue():
    require_admin()
    limit, offset = page_args()
    status = request.args.get("status", "pending")
    if status not in {"pending", "returned", "approved"}:
        abort(400, "未知审核状态")
    rows = get_db().execute(LIST_SQL + " WHERE s.status=? ORDER BY s.updated_at,s.id LIMIT ? OFFSET ?",
                            (status, limit + 1, offset))
    return submission_page(rows, limit, offset)


def submission_page(rows, limit, offset):
    rows = [dict(row) for row in rows]
    visible = {row["id"]: row for row in rows[:limit]}
    for row in visible.values():
        row["reviews"] = []
    history = get_db().execute("""SELECT h.*,u.username AS reviewer FROM submission_reviews h
        JOIN users u ON u.id=h.reviewer_id WHERE submission_id IN (SELECT value FROM json_each(?))
        ORDER BY submission_id,round""", (json.dumps(list(visible)),))
    for review in history:
        visible[review["submission_id"]]["reviews"].append(dict(review))
    return page_response("submissions", rows, limit, offset)


@submission.post("/submissions")
def save():
    return save_submission(None)


@submission.post("/submissions/<int:submission_id>")
def resubmit(submission_id):
    return save_submission(submission_id)


def save_submission(submission_id):
    data = request.form if request.mimetype == "multipart/form-data" else payload()
    values = (*content(data), *item_metadata(data))
    if not values[1]:
        abort(400, "请写下作品简介或正文，供管理员审核")
    blob = image_bytes(request.files.get("cover_file"))
    attachment = work_file(request.files.get("work_file"))
    if blob and values[6]:
        abort(400, "请在上传封面和填写封面链接中选择一种")
    db = get_db()
    with transaction(db):
        if submission_id is None:
            submission_id = db.execute(f"""INSERT INTO submissions
                (author_id,{','.join(FIELDS)},cover_image) VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (owner(), *values, blob)).lastrowid
        else:
            previous = db.execute("SELECT status,round FROM submissions WHERE id=? AND author_id=?",
                                  (submission_id, owner())).fetchone()
            if not previous:
                abort(404, "找不到投稿")
            if previous["status"] != "returned" or previous["round"] != number(data.get("round"), "投稿版本"):
                abort(409, "这篇投稿的状态已改变，请刷新")
            clear = bool(values[6]) or data.get("remove_cover") == "on"
            db.execute(f"""UPDATE submissions SET {','.join(k+'=?' for k in FIELDS)},
                cover_image=CASE WHEN ? THEN NULL ELSE coalesce(?,cover_image) END,
                round=round+1,status='pending',reviewer_id=NULL,note='',updated_at=unixepoch() WHERE id=?""",
                (*values, clear and blob is None, blob, submission_id))
        if attachment:
            db.execute("""INSERT INTO submission_files(submission_id,filename,mime,content) VALUES(?,?,?,?)
                ON CONFLICT(submission_id) DO UPDATE SET filename=excluded.filename,mime=excluded.mime,content=excluded.content""",
                (submission_id, *attachment))
        elif data.get("remove_file") == "on":
            db.execute("DELETE FROM submission_files WHERE submission_id=?", (submission_id,))
        audit(db, owner(), "submit_work", detail=str(submission_id))
    return jsonify(id=submission_id, status="pending"), 201


@submission.get("/submissions/<int:submission_id>/file")
def download(submission_id):
    row = get_db().execute("""SELECT f.filename,f.mime,f.content FROM submission_files f
        JOIN submissions s ON s.id=f.submission_id LEFT JOIN items i ON i.id=s.item_id
        WHERE s.id=? AND (s.author_id=? OR ? OR
        (s.status='approved' AND i.deleted_at IS NULL AND i.is_public=1))""",
        (submission_id,owner(),g.user["is_admin"])).fetchone()
    if not row:
        abort(404, "找不到作品文件")
    response = send_file(BytesIO(row["content"]), mimetype=row["mime"], as_attachment=True, download_name=row["filename"])
    response.headers.update({"Cache-Control":"private, no-store","X-Content-Type-Options":"nosniff"})
    return response


@submission.get("/submissions/<int:submission_id>/cover")
def cover(submission_id):
    row = get_db().execute("""SELECT s.cover_image FROM submissions s LEFT JOIN items i ON i.id=s.item_id
        WHERE s.id=? AND (s.author_id=? OR ? OR
        (s.status='approved' AND i.is_public=1 AND i.deleted_at IS NULL AND i.cover_url=?))""",
        (submission_id, owner(), g.user["is_admin"], request.path)).fetchone()
    if not row or not row[0]:
        abort(404, "找不到封面")
    return Response(row[0], mimetype="image/webp", headers={"Cache-Control":"private, no-store"})


@submission.post("/admin/submissions/<int:submission_id>/review")
def review(submission_id):
    require_admin()
    data = payload()
    action = data.get("decision")
    if action not in ("approve", "return"):
        abort(400, "请选择审核结果")
    note = field(data, "note", 500, 1 if action == "return" else 0)
    expected = number(data.get("round"), "投稿版本")
    db = get_db()
    with transaction(db):
        row = db.execute(LIST_SQL + " WHERE s.id=?", (submission_id,)).fetchone()
        if not row:
            abort(404, "找不到投稿")
        if row["status"] != "pending" or row["round"] != expected:
            abort(409, "投稿已处理或有更新，请刷新审核列表")
        status, item_id = "returned", None
        if action == "approve":
            cover_url = f"/api/submissions/{submission_id}/cover" if row["has_image"] else row["cover_url"]
            item = insert_item(db, row["author_id"], row["title"], row["description"], row["item_type"], actor_id=owner(),
                               details=(row["creator"], row["release_year"], row["tags"], cover_url, row["source_url"]))
            status, item_id = "approved", item["id"]
        db.execute("""UPDATE submissions SET status=?,item_id=?,reviewer_id=?,note=?,updated_at=unixepoch()
                      WHERE id=?""", (status, item_id, owner(), note, submission_id))
        audit(db, owner(), "review_"+status, item_id, str(submission_id))
        db.execute("""INSERT INTO submission_reviews(submission_id,round,decision,reviewer_id,note)
                      VALUES(?,?,?,?,?)""", (submission_id, expected, status, owner(), note))
    if item_id:
        hot.invalidate(current_app.config)
    return jsonify(status=status, item_id=item_id)
