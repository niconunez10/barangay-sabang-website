import json
import os
import re
import secrets
import sqlite3
import threading
import time
import urllib.error
import urllib.request
import click
from datetime import datetime, timedelta
from functools import wraps
from pathlib import Path

from dotenv import load_dotenv
from flask import (Flask, abort, jsonify, redirect, render_template, request,
                   send_from_directory, session, url_for)
from ai_engine import LocalAIEngine
from chatbot import LocalChatbot
from database import LocalDatabase
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

app = Flask(__name__)

# ---------------------------------------------------------------------------
# SETTINGS
# ---------------------------------------------------------------------------
app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY") or secrets.token_hex(32)
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(hours=2)
# Largest single request (one post with several photos/videos). Flask rejects
# anything bigger with HTTP 413 before it reaches our code.
app.config["MAX_CONTENT_LENGTH"] = 250 * 1024 * 1024

MAX_ATTEMPTS = 5
LOCKOUT_SECONDS = 300
failed_logins = {}  # ip -> {"count": int, "locked_until": float}

# Optional: a Discord/Slack-style webhook URL that pings the developers the
# moment a resident reports a problem. Leave unset to skip it.
DEV_WEBHOOK_URL = os.environ.get("DEV_WEBHOOK_URL", "")

# ---------------------------------------------------------------------------
# FILE UPLOAD SETTINGS
# ---------------------------------------------------------------------------
DATA_DIR = BASE_DIR / "instance"          # already listed in .gitignore
UPLOAD_DIR = DATA_DIR / "uploads"
DATA_FILE = DATA_DIR / "data.json"
AI_DB_FILE = DATA_DIR / "barangay_ai.sqlite3"
LOCAL_DB_FILE = DATA_DIR / "barangay.db"
DATA_DIR.mkdir(exist_ok=True)
UPLOAD_DIR.mkdir(exist_ok=True)

IMAGE_EXT = {"jpg", "jpeg", "png", "gif", "webp"}
VIDEO_EXT = {"mp4", "webm", "mov", "m4v"}
FILE_EXT = {"pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "txt", "csv"}
KIND_BY_EXT = {**{e: "image" for e in IMAGE_EXT},
               **{e: "video" for e in VIDEO_EXT},
               **{e: "file" for e in FILE_EXT}}
SIZE_LIMIT = {"image": 10 * 1024 * 1024,
              "video": 100 * 1024 * 1024,
              "file": 20 * 1024 * 1024}
MAX_FILES_PER_REQUEST = 12
MAX_MEDIA_PER_ITEM = 30


def today_label():
    now = datetime.now()
    return f"{now.strftime('%B')} {now.day}, {now.year}"


# ---------------------------------------------------------------------------
# DATA (kept in memory AND saved to instance/data.json so it survives restarts)
# ---------------------------------------------------------------------------
announcements = [
    {"id": 1, "category": "Community", "date": "October 20, 2026",
     "title": "Welcome to the Barangay Sabang Information Portal",
     "description": "Find community announcements, upcoming activities, and selected resident services in one place.",
     "status": "Published", "media": []},
    {"id": 2, "category": "Services", "date": "October 18, 2026",
     "title": "Check service details before visiting",
     "description": "Residents are encouraged to check the posted instructions and schedules for available barangay services.",
     "status": "Published", "media": []},
    {"id": 3, "category": "Youth", "date": "October 15, 2026",
     "title": "Stay updated on SK activities",
     "description": "Visit the events section for current and past community activities.",
     "status": "Published", "media": []},
]

events = [
    {"id": 1, "day": "25", "month": "OCT", "title": "Community Clean-Up Drive",
     "date": "October 25, 2026", "time": "8:00 AM", "location": "Barangay Sabang",
     "description": "Confirm the event schedule with barangay personnel before attending.",
     "_sort": "2026-10-25", "status": "Published", "media": []},
    {"id": 2, "day": "29", "month": "OCT", "title": "Youth Community Meeting",
     "date": "October 29, 2026", "time": "2:00 PM", "location": "To be confirmed",
     "description": "Confirm the venue and schedule with barangay personnel before attending.",
     "_sort": "2026-10-29", "status": "Published", "media": []},
]

services = [
    {"icon": "▤", "name": "Free Printing Service", "tag": "Resident Service",
     "description": "Check the approved instructions, schedule, and applicable rules before visiting.",
     "details": "Please confirm the current operating schedule, printing limits, requirements, and availability with authorized barangay personnel."},
    {"icon": "▣", "name": "E-Library", "tag": "Learning Facility",
     "description": "Find information about access to the e-library and available learning resources.",
     "details": "Please confirm opening hours, access rules, and available resources with authorized barangay personnel."},
    {"icon": "⌘", "name": "Computer Facilities", "tag": "Community Facility",
     "description": "Learn how residents may access the available computer facilities.",
     "details": "Please confirm availability, operating hours, usage guidelines, and any requirements with authorized barangay personnel."},
]

guides = []        # things the admin has taught the AI (see /api/admin/guides)
suggestions = []
reports = []       # problem reports sent by residents
ids = {"announcements": 4, "events": 3, "guides": 1, "suggestions": 1, "reports": 1}

CATEGORIES = ["Community", "Services", "Youth"]
MONTHS = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN",
          "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"]

# Collections that can hold photos/videos/files and be archived.
COLLECTIONS = {"announcements": announcements, "events": events, "guides": guides}

data_lock = threading.RLock()
LOCAL_DATABASE = LocalDatabase(LOCAL_DB_FILE)
LOCAL_AI_ENGINE = LocalAIEngine(BASE_DIR)
LOCAL_CHATBOT = LocalChatbot(LOCAL_DATABASE, LOCAL_AI_ENGINE)

def sync_ai_context_db():
    """Keep the local AI context database aligned with the portal's saved records."""
    connection = sqlite3.connect(AI_DB_FILE, timeout=5)
    try:
        connection.executescript("""
            CREATE TABLE IF NOT EXISTS guide_ai_entries (
                id INTEGER PRIMARY KEY,
                topic TEXT NOT NULL,
                keywords TEXT NOT NULL,
                answer TEXT NOT NULL,
                media TEXT NOT NULL,
                status TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS barangay_services (
                id INTEGER PRIMARY KEY,
                icon TEXT NOT NULL,
                name TEXT NOT NULL,
                tag TEXT NOT NULL,
                description TEXT NOT NULL,
                details TEXT NOT NULL,
                active INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS announcements (
                id INTEGER PRIMARY KEY,
                category TEXT NOT NULL,
                date TEXT NOT NULL,
                title TEXT NOT NULL,
                description TEXT NOT NULL,
                status TEXT NOT NULL,
                verification_status TEXT DEFAULT 'pending',
                verified_reference TEXT,
                auto_keywords TEXT,
                source_urls TEXT,
                last_checked_at TEXT,
                media TEXT NOT NULL DEFAULT '[]'
            );
            CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY,
                date TEXT NOT NULL,
                time TEXT NOT NULL,
                title TEXT NOT NULL,
                location TEXT NOT NULL,
                description TEXT NOT NULL,
                sort_key TEXT NOT NULL,
                status TEXT NOT NULL,
                verification_status TEXT DEFAULT 'pending',
                verified_reference TEXT,
                auto_keywords TEXT,
                source_urls TEXT,
                last_checked_at TEXT,
                media TEXT NOT NULL DEFAULT '[]'
            );
        """)
        for table in ("announcements", "events"):
            columns = {
                row[1] for row in connection.execute(f"PRAGMA table_info({table})")
            }
            migrations = {
                "verification_status": "TEXT DEFAULT 'pending'",
                "verified_reference": "TEXT",
                "auto_keywords": "TEXT",
                "source_urls": "TEXT",
                "last_checked_at": "TEXT",
                "media": "TEXT NOT NULL DEFAULT '[]'",
            }
            for name, definition in migrations.items():
                if name not in columns:
                    connection.execute(
                        f"ALTER TABLE {table} ADD COLUMN {name} {definition}"
                    )
        service_columns = {
            row[1] for row in connection.execute("PRAGMA table_info(barangay_services)")
        }
        with connection:
            if "icon" not in service_columns:
                connection.execute(
                    "ALTER TABLE barangay_services ADD COLUMN icon TEXT NOT NULL DEFAULT ''"
                )
            if "tag" not in service_columns:
                connection.execute(
                    "ALTER TABLE barangay_services ADD COLUMN tag TEXT NOT NULL DEFAULT ''"
                )
        with data_lock, connection:
            for table in ("guide_ai_entries", "barangay_services", "announcements", "events"):
                connection.execute(f"DELETE FROM {table}")
            connection.executemany(
                """INSERT INTO guide_ai_entries (id, topic, keywords, answer, media, status)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                [
                    (
                        item["id"], item["topic"], json.dumps(item.get("keywords", [])),
                        item["answer"], json.dumps(item.get("media", [])), item.get("status", "Published"),
                    )
                    for item in guides
                ],
            )
            connection.executemany(
                """INSERT INTO barangay_services
                   (id, icon, name, tag, description, details, active)
                   VALUES (?, ?, ?, ?, ?, ?, 1)""",
                [
                    (
                        index, item["icon"], item["name"], item["tag"],
                        item["description"], item["details"],
                    )
                    for index, item in enumerate(services, start=1)
                ],
            )
            connection.executemany(
                """INSERT INTO announcements
                   (id, category, date, title, description, status, verification_status,
                    verified_reference, auto_keywords, source_urls, last_checked_at, media)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                [
                    (
                        item["id"], item["category"], item["date"], item["title"],
                        item["description"], item.get("status", "Published"),
                        item.get("verification_status", "pending"),
                        item.get("verified_reference", ""),
                        json.dumps(item.get("auto_keywords", []), ensure_ascii=False),
                        json.dumps(item.get("source_urls", []), ensure_ascii=False),
                        item.get("last_checked_at", ""),
                        json.dumps(item.get("media", []), ensure_ascii=False),
                    )
                    for item in announcements
                ],
            )
            connection.executemany(
                """INSERT INTO events
                   (id, date, time, title, location, description, sort_key, status,
                    verification_status, verified_reference, auto_keywords, source_urls,
                    last_checked_at, media)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                [
                    (
                        item["id"], item["date"], item["time"], item["title"],
                        item["location"], item["description"], item.get("_sort", ""),
                        item.get("status", "Published"),
                        item.get("verification_status", "pending"),
                        item.get("verified_reference", ""),
                        json.dumps(item.get("auto_keywords", []), ensure_ascii=False),
                        json.dumps(item.get("source_urls", []), ensure_ascii=False),
                        item.get("last_checked_at", ""),
                        json.dumps(item.get("media", []), ensure_ascii=False),
                    )
                    for item in events
                ],
            )
    finally:
        connection.close()

    LOCAL_DATABASE.sync_portal_records(announcements, events, services, guides)
    LOCAL_AI_ENGINE.rebuild_index(LOCAL_DATABASE.list_active_records())


def load_ai_context():
    """Read only active portal records for the website assistant."""
    connection = sqlite3.connect(AI_DB_FILE, timeout=5)
    connection.row_factory = sqlite3.Row
    try:
        guide_rows = connection.execute(
            """SELECT id, topic, keywords, answer, media FROM guide_ai_entries
               WHERE status = 'Published' ORDER BY id DESC"""
        ).fetchall()
        services_rows = connection.execute(
            """SELECT icon, name, tag, description, details FROM barangay_services
               WHERE active = 1 ORDER BY id"""
        ).fetchall()
        announcement_rows = connection.execute(
            """SELECT id, category, date, title, description, verification_status,
                      verified_reference, auto_keywords, source_urls, last_checked_at
               FROM announcements
               WHERE status = 'Published' ORDER BY id DESC"""
        ).fetchall()
        event_rows = connection.execute(
            """SELECT id, date, time, title, location, description, sort_key,
                      verification_status, verified_reference, auto_keywords,
                      source_urls, last_checked_at
               FROM events
               WHERE status = 'Published' ORDER BY sort_key, id"""
        ).fetchall()

        def decode_json_array(row, field):
            try:
                value = json.loads(row[field] or "[]")
            except (TypeError, ValueError):
                return []
            return value if isinstance(value, list) else []

        def content_row(row):
            item = dict(row)
            item["auto_keywords"] = decode_json_array(row, "auto_keywords")
            item["source_urls"] = decode_json_array(row, "source_urls")
            return item

        return {
            "guide_ai_entries": [
                {
                    **dict(row),
                    "keywords": json.loads(row["keywords"]),
                    "media": json.loads(row["media"]),
                }
                for row in guide_rows
            ],
            "services_list": [dict(row) for row in services_rows],
            "announcements": [content_row(row) for row in announcement_rows],
            "events": [content_row(row) for row in event_rows],
        }
    finally:
        connection.close()


def save_data():
    """Writes everything to disk safely (temp file first, then swap)."""
    with data_lock:
        payload = {"announcements": announcements, "events": events, "guides": guides,
                   "suggestions": suggestions, "reports": reports, "ids": ids}
        tmp = DATA_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, DATA_FILE)
        sync_ai_context_db()


def _local_only_metadata(item):
    text = " ".join(
        str(item.get(field, ""))
        for field in ("title", "description", "date", "time", "location", "requirements")
    )
    item.update({
        "verification_status": "local_only",
        "auto_keywords": list(dict.fromkeys(LOCAL_AI_ENGINE.preprocessor.tokens(text)))[:20],
        "verified_reference": (
            "Indexed from the admin's local post only. This is not an independent "
            "fact-check; confirm changing details with barangay personnel."
        ),
        "source_urls": [],
        "last_checked_at": datetime.now().astimezone().isoformat(timespec="seconds"),
    })


def load_data():
    if not DATA_FILE.exists():
        for collection in (announcements, events):
            for item in collection:
                if item.get("status", "Published") == "Published":
                    _local_only_metadata(item)
        save_data()
        return
    try:
        saved = json.loads(DATA_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        app.logger.warning("data.json could not be read; starting with default records.")
        return
    with data_lock:
        for name, target in (("announcements", announcements), ("events", events),
                             ("guides", guides), ("suggestions", suggestions),
                             ("reports", reports)):
            if name in saved:
                target[:] = saved[name]
        ids.update(saved.get("ids", {}))
        for collection in (announcements, events):
            for item in collection:
                if item.get("status") == "Published":
                    _local_only_metadata(item)


load_data()
sync_ai_context_db()


def new_id(kind):
    with data_lock:
        value = ids[kind]
        ids[kind] += 1
        return value


EVENT_CONTENT_TABLES = {"announcements", "events"}
_EVENT_CHECKS_IN_FLIGHT = set()
_EVENT_CHECKS_LOCK = threading.Lock()
def _run_event_background_check_in_context(event_id, kind):
    """Update a local-only index note; the post is not externally verified."""
    if kind not in EVENT_CONTENT_TABLES:
        app.logger.error("Local AI index rejected unsupported content type: %s", kind)
        return
    with app.app_context(), data_lock:
        item = find_item(kind, event_id)
        if not item or item.get("status") != "Published":
            return
        _local_only_metadata(item)
        save_data()


def run_event_background_check(event_id, kind="events"):
    check_key = (kind, event_id)
    try:
        with app.app_context():
            _run_event_background_check_in_context(event_id, kind)
    except (sqlite3.Error, OSError, TypeError, ValueError) as exc:
        app.logger.error(
            "Local AI index refresh failed for %s/%s (%s).",
            kind, event_id, type(exc).__name__,
        )
    finally:
        with _EVENT_CHECKS_LOCK:
            _EVENT_CHECKS_IN_FLIGHT.discard(check_key)


def start_event_background_check(event_id, kind):
    """Mark a post as pending and start its checker without blocking the request."""
    if kind not in EVENT_CONTENT_TABLES:
        raise ValueError("Only announcements and events can be checked.")
    check_key = (kind, event_id)
    with _EVENT_CHECKS_LOCK:
        if check_key in _EVENT_CHECKS_IN_FLIGHT:
            return True
        _EVENT_CHECKS_IN_FLIGHT.add(check_key)
    with data_lock:
        item = find_item(kind, event_id)
        if not item or item.get("status") != "Published":
            with _EVENT_CHECKS_LOCK:
                _EVENT_CHECKS_IN_FLIGHT.discard(check_key)
            return False
        item.update({
            "verification_status": "pending",
            "verified_reference": "",
            "auto_keywords": [],
            "source_urls": [],
            "last_checked_at": "",
        })
        save_data()
    try:
        threading.Thread(
            target=run_event_background_check,
            args=(event_id, kind),
            daemon=True,
        ).start()
    except RuntimeError as exc:
        app.logger.error("Could not start AI reference check for %s/%s (%s).",
                         kind, event_id, type(exc).__name__)
        with data_lock:
            item = find_item(kind, event_id)
            if item:
                item.update({
                    "verification_status": "local_only",
                    "verified_reference": (
                        "The post is included in the synchronous local AI index, but its "
                        "status refresh could not start."
                    ),
                })
                save_data()
        with _EVENT_CHECKS_LOCK:
            _EVENT_CHECKS_IN_FLIGHT.discard(check_key)
    return True


def start_pending_event_checks(kind):
    if kind not in EVENT_CONTENT_TABLES:
        return
    with data_lock:
        pending_ids = [
            item["id"] for item in COLLECTIONS[kind]
            if item.get("status") == "Published"
            and item.get("verification_status", "pending") == "pending"
        ]
    for item_id in pending_ids:
        start_event_background_check(item_id, kind)


# ---------------------------------------------------------------------------
# UPLOAD HELPERS
# ---------------------------------------------------------------------------
def looks_valid(ext, head):
    """Checks the first bytes so a renamed .exe cannot pose as a .jpg."""
    if ext in ("jpg", "jpeg"):
        return head.startswith(b"\xff\xd8\xff")
    if ext == "png":
        return head.startswith(b"\x89PNG")
    if ext == "gif":
        return head.startswith(b"GIF8")
    if ext == "webp":
        return head[:4] == b"RIFF" and head[8:12] == b"WEBP"
    if ext == "pdf":
        return head.startswith(b"%PDF")
    return True


def save_uploads(file_list):
    """Saves uploaded files. Returns (list_of_media_dicts, error_message)."""
    file_list = [f for f in file_list if f and f.filename]
    if len(file_list) > MAX_FILES_PER_REQUEST:
        return [], f"Please upload at most {MAX_FILES_PER_REQUEST} files at a time."
    saved = []

    def fail(message):
        for m in saved:
            (UPLOAD_DIR / m["stored"]).unlink(missing_ok=True)
        return [], message

    for f in file_list:
        original = secure_filename(f.filename) or "file"
        ext = original.rsplit(".", 1)[-1].lower() if "." in original else ""
        kind = KIND_BY_EXT.get(ext)
        if not kind:
            return fail(f"'{original}' is not an allowed file type.")
        head = f.stream.read(16)
        f.stream.seek(0)
        if not looks_valid(ext, head):
            return fail(f"'{original}' does not look like a real .{ext} file.")
        stored = f"{secrets.token_hex(12)}.{ext}"
        path = UPLOAD_DIR / stored
        f.save(path)
        size = path.stat().st_size
        saved.append({"id": secrets.token_hex(6), "name": original, "stored": stored,
                      "url": f"/media/{stored}", "kind": kind, "size": size})
        if size > SIZE_LIMIT[kind]:
            limit_mb = SIZE_LIMIT[kind] // (1024 * 1024)
            return fail(f"'{original}' is too large. The limit for this type is {limit_mb} MB.")
    return saved, None


def delete_media_files(media_list):
    for m in media_list:
        (UPLOAD_DIR / m["stored"]).unlink(missing_ok=True)


def find_item(kind, item_id):
    for item in COLLECTIONS.get(kind, []):
        if item["id"] == item_id:
            return item
    return None


def public_item(item, for_admin=False):
    """Copy of an item that is safe to send to residents."""
    internal_fields = {
        "verification_status", "verified_reference", "auto_keywords",
        "source_urls", "last_checked_at",
    }
    clean = {
        k: v for k, v in item.items()
        if not k.startswith("_") and (for_admin or k not in internal_fields)
    }
    clean["media"] = [{k: m[k] for k in ("id", "name", "url", "kind", "size")}
                      for m in item.get("media", [])]
    if for_admin:
        clean.setdefault("verification_status", "pending")
        clean.setdefault("verified_reference", "")
        clean.setdefault("auto_keywords", [])
        clean.setdefault("source_urls", [])
        clean.setdefault("last_checked_at", "")
        clean["date_input"] = item.get("_sort", "")
    return clean


# ---------------------------------------------------------------------------
# SIMPLE RATE LIMIT (stops spam on public forms)
# ---------------------------------------------------------------------------
rate_hits = {}  # (bucket, ip) -> [timestamps]


def rate_limited(bucket, limit, window_seconds):
    now = time.time()
    key = (bucket, request.remote_addr or "unknown")
    hits = [t for t in rate_hits.get(key, []) if now - t < window_seconds]
    if len(hits) >= limit:
        rate_hits[key] = hits
        return True
    hits.append(now)
    rate_hits[key] = hits
    return False



# ---------------------------------------------------------------------------
# LOGIN HELPERS
# ---------------------------------------------------------------------------
def admin_required(view):
    """Protects a route. Pages redirect to the login form; API calls get 401."""
    @wraps(view)
    def wrapped(*args, **kwargs):
        admin_id = session.get("admin_id")
        session_version = session.get("session_version")
        if not admin_id:
            if request.path.startswith("/api/"):
                return jsonify({"ok": False, "message": "Please log in as an administrator."}), 401
            return redirect(url_for("login", next=request.path))
        account = LOCAL_DATABASE.get_admin_by_id(admin_id)
        if (not account or not account["is_active"]
                or int(account["session_version"]) != int(session_version or 0)):
            session.clear()
            if request.path.startswith("/api/"):
                return jsonify({"ok": False, "message": "Your session is no longer active. Please log in again."}), 401
            return redirect(url_for("login", next=request.path))
        session["admin_name"] = account["full_name"]
        if (account["must_change_password"]
                and request.path != "/admin/change-password"
                and request.path != "/admin/logout"
                and request.path != "/api/admin/change-password"):
            if request.path.startswith("/api/"):
                return jsonify({"ok": False, "message": "A password change is required before continuing."}), 403
            return redirect(url_for("change_password"))
        if request.path.startswith("/api/") and not session.get("is_admin"):
            session.clear()
            return jsonify({"ok": False, "message": "Please log in as admin first."}), 401
        session["is_admin"] = True
        return view(*args, **kwargs)
    return wrapped


def get_csrf_token():
    if "csrf" not in session:
        session["csrf"] = secrets.token_hex(16)
    return session["csrf"]


@app.before_request
def check_csrf_on_admin_writes():
    """Blocks forged requests from other websites on admin actions."""
    if ((request.path.startswith("/api/admin/")
            and request.method in ("POST", "PUT", "PATCH", "DELETE"))
            or (request.path == "/admin/logout" and request.method == "POST")):
        sent = (
            request.headers.get("X-CSRF-Token", "")
            if request.path.startswith("/api/")
            else request.form.get("_csrf", "")
        )
        expected = session.get("csrf", "")
        if not expected or not secrets.compare_digest(sent, expected):
            return jsonify({"ok": False, "message": "Session expired. Please refresh and log in again."}), 400


@app.after_request
def security_headers(response):
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "SAMEORIGIN"  # SAMEORIGIN lets our own PDF viewer work
    response.headers["Referrer-Policy"] = "same-origin"
    if request.path.startswith("/admin") or request.path.startswith("/api/admin"):
        response.headers["Cache-Control"] = "no-store"
    return response



# ---------------------------------------------------------------------------
# PUBLIC PAGES + API
# ---------------------------------------------------------------------------
@app.errorhandler(413)
def too_big(_error):
    return jsonify({"ok": False, "message": "The upload is too large. Please send fewer or smaller files."}), 413


@app.route("/")
def index():
    return render_template("index.html")


@app.get("/media/<name>")
def media_file(name):
    """Serves an uploaded file. Range requests are supported (iPhones need
    this to play videos)."""
    if not re.fullmatch(r"[0-9a-f]{24}\.[a-z0-9]{2,4}", name):
        abort(404)
    ext = name.rsplit(".", 1)[1]
    if ext not in KIND_BY_EXT:
        abort(404)
    download_name = None
    if KIND_BY_EXT[ext] == "file" and ext != "pdf":
        for coll in COLLECTIONS.values():
            for item in coll:
                for m in item.get("media", []):
                    if m["stored"] == name:
                        download_name = m["name"]
    return send_from_directory(UPLOAD_DIR, name, conditional=True,
                               as_attachment=bool(download_name),
                               download_name=download_name)


@app.get("/api/announcements")
def get_announcements():
    query = request.args.get("q", "").strip().lower()
    category = request.args.get("category", "All")
    result = [
        public_item(item) for item in announcements
        if item["status"] == "Published"
        and (not query or query in item["title"].lower()
             or query in item["description"].lower()
             or query in item["category"].lower())
        and (category == "All" or item["category"] == category)
    ]
    return jsonify(result)


@app.get("/api/events")
def get_events():
    return jsonify([public_item(e) for e in events if e.get("status") == "Published"])


@app.get("/api/services")
def get_services():
    return jsonify(services)


@app.post("/api/suggestions")
def submit_suggestion():
    if rate_limited("suggestion", 5, 600):
        return jsonify({"ok": False, "message": "You have sent several suggestions recently. Kindly try again in a few minutes."}), 429
    data = request.get_json(silent=True) or {}
    name = str(data.get("name", "")).strip()
    subject = str(data.get("subject", "")).strip()
    message = str(data.get("message", "")).strip()

    if not subject or not message:
        return jsonify({"ok": False, "message": "Please complete the subject and message fields."}), 400
    if len(subject) > 100 or len(message) > 1500 or len(name) > 100:
        return jsonify({"ok": False, "message": "One of your fields is too long. Please shorten it and try again."}), 400

    # The suggestion goes ONLY to the Suggestions tab of the admin page.
    # (No email is sent anywhere.)
    suggestions.insert(0, {
        "id": new_id("suggestions"),
        "name": name or "Anonymous",
        "subject": subject,
        "message": message,
        "date": today_label(),
        "status": "New",
    })
    save_data()
    return jsonify({"ok": True, "message": "Thank you. Your suggestion has been received and forwarded to the barangay administrators."})


# ---- Report a problem -------------------------------------------------------
PROBLEM_TYPES = ["Something is not working", "A page looks wrong", "Photo, video, or file problem",
                 "The chat assistant", "Other"]


def notify_devs(report):
    """Prints to the server console and (optionally) pings a webhook.
    Runs in a background thread so a slow webhook never blocks the resident."""
    text = (f"New problem report #{report['id']} [{report['type']}]: "
            f"{report['details'][:300]} (page: {report['page_url']})")
    app.logger.warning(text)
    if not DEV_WEBHOOK_URL:
        return

    def send():
        try:
            body = json.dumps({"content": text, "text": text}).encode("utf-8")
            req = urllib.request.Request(DEV_WEBHOOK_URL, data=body,
                                         headers={"Content-Type": "application/json"})
            urllib.request.urlopen(req, timeout=8).read()
        except Exception as exc:  # never let a notification failure break the site
            app.logger.warning("Webhook failed: %s", exc)
    threading.Thread(target=send, daemon=True).start()


@app.post("/api/problem-reports")
def submit_problem_report():
    if rate_limited("report", 6, 600):
        return jsonify({"ok": False, "message": "Several reports were received from your device recently. Kindly wait a few minutes before sending another."}), 429
    data = request.get_json(silent=True) or {}
    details = str(data.get("details", "")).strip()
    if len(details) < 5:
        return jsonify({"ok": False, "message": "Please describe the problem in a few words."}), 400

    problem_type = str(data.get("type", "Other"))
    errors = data.get("js_errors", [])
    if not isinstance(errors, list):
        errors = []
    report = {
        "id": new_id("reports"),
        "date": today_label(),
        "time": datetime.now().strftime("%I:%M %p").lstrip("0"),
        "type": problem_type if problem_type in PROBLEM_TYPES else "Other",
        "details": details[:2000],
        "contact": str(data.get("contact", "")).strip()[:150],
        "page_url": str(data.get("page_url", ""))[:300],
        "user_agent": str(data.get("user_agent", ""))[:300],
        "viewport": str(data.get("viewport", ""))[:40],
        "js_errors": [str(e)[:300] for e in errors[:5]],
        "status": "New",
    }
    reports.insert(0, report)
    save_data()
    notify_devs(report)
    return jsonify({"ok": True, "id": report["id"],
                    "message": f"Thank you. Your report (No. {report['id']}) has been sent to the developers."})


# ---- AI assistant -----------------------------------------------------------
def has_word(text, words):
    """Whole-word match, so 'hi' does not trigger on 'this' or 'which'."""
    text = text.lower()
    return any(re.search(rf"\b{re.escape(w)}\b", text) for w in words)


def find_guide(question, entries=None):
    """Returns the admin-taught guide that best matches the question, or None."""
    best, best_score = None, 0
    for g in guides if entries is None else entries:
        if g.get("status", "Published") != "Published":
            continue
        terms = [k for k in g.get("keywords", []) if k] + [g["topic"].lower()]
        # Keywords of 4+ letters also match longer forms ("print" finds "printer",
        # "printing"). Short ones must match the whole word ("id" must not match "idea").
        score = sum(
            1 for term in terms
            if re.search(
                r"\b" + re.escape(term) + (r"\w*" if len(term) >= 4 else r"\b"),
                question,
            )
        )
        if score > best_score:
            best, best_score = g, score
    return best


def _matching_guides(question, entries):
    return _rank_records(question, entries, ("topic", "keywords"))[:5]


def _relevant_announcements_and_events(question, context):
    general_terms = {
        "announcement", "announcements", "event", "events", "activity", "activities",
        "schedule", "upcoming", "latest", "news", "update", "updates",
    }
    terms = _search_terms(question)
    if terms and terms <= general_terms:
        return context["announcements"][:5], context["events"][:5]

    fields = (
        "title", "description", "category", "date", "time", "location",
        "auto_keywords", "verified_reference", "source_urls",
    )
    return (
        _rank_records(question, context["announcements"], fields)[:5],
        _rank_records(question, context["events"], fields)[:5],
    )


BARANGAY_SYSTEM_PROMPT = """You are the Official AI Assistant for Barangay Sabang. Your job is to assist residents politely, respectfully, and clearly using the admin's official guide below as your factual reference.

<matched_guide>
Topic: {topic}
Admin Reference Notes: {admin_notes}
Has Attached Video/Photos: {has_media}
</matched_guide>

<other_barangay_context>
{other_active_guides_and_events}
</other_barangay_context>

<matched_guides_and_ai_event_references>
{matched_guides_and_verified_posts}
</matched_guides_and_ai_event_references>

Current Date: {current_date}

Instructions for Crafting Your Response:
1. USE THE GUIDE AS REFERENCE, NOT A SCRIPT: Do not simply copy-paste the Admin Reference Notes word-for-word. Rewrite and organize the information into a complete, helpful, and easy-to-understand explanation that directly answers the resident's question.
2. RESPECTFUL & WELCOMING TONE: Match the resident's language (Tagalog, Taglish, or English). Always maintain a courteous, formal, and public-service tone—use "po" and "opo" naturally when replying in Tagalog or Taglish.
3. DELIVER THE ESSENTIAL ANSWER CLEARLY: State the exact action the resident needs to take. Do not add a location, contact, or procedure unless it is stated in the official records.
4. ZERO HALLUCINATION: Stick strictly to the facts provided in <matched_guide>, <other_barangay_context>, and <matched_guides_and_ai_event_references>. Do not invent specific fees, document requirements, or schedules that are not mentioned in official records.
5. ATTACHED MEDIA REMINDER: If "Has Attached Video/Photos" is True, add a short, polite note at the end letting the resident know they can view the guide photos or click the guide video button below for a visual walkthrough.
6. MISSING INFORMATION: If the answer is not in the provided barangay records, say: "Paumanhin po, wala pa akong opisyal na detalye tungkol dito. Maaari po kayong magtanong nang direkta sa Barangay Sabang Hall o makipag-ugnayan sa Barangay Secretary."
7. EMERGENCIES: If a resident reports an active fire, medical emergency, crime, or urgent rescue need, immediately tell them to call 911 or contact the Barangay Sabang Tanod outpost right away instead of giving standard office procedures.
8. EVENT VERIFICATION: Do not describe a local_only or needs_review post as externally verified. When an official source URL is supplied, cite it for changing event/announcement information; do not make up citations.
"""


_FALLBACK_STOP_WORDS = {
    "a", "about", "an", "and", "are", "can", "do", "does", "for", "how", "i",
    "in", "is", "it", "me", "of", "on", "or", "please", "po", "tell", "the",
    "to", "up", "what", "when", "where", "which", "who", "with", "would", "you",
    "ako", "ang", "ba", "mga", "ng", "opo", "paki", "pa", "saan", "ano",
    "paano", "may", "sa", "naman", "pwede", "puwede", "ko", "ito", "yung",
    "coming", "next", "offer", "offers", "show",
}


def _search_terms(text):
    terms = set(re.findall(r"\w+", text.lower(), flags=re.UNICODE))
    return {term[:-1] if len(term) > 4 and term.endswith("s") else term
            for term in terms if len(term) > 1 and term not in _FALLBACK_STOP_WORDS}


def _record_match_score(question, fields):
    question_terms = _search_terms(question)
    record_text = " ".join(str(value) for value in fields if value)
    record_terms = _search_terms(record_text)
    score = len(question_terms & record_terms)
    normalized_question = " ".join(re.findall(r"\w+", question.lower(), flags=re.UNICODE))
    for value in fields:
        phrase = " ".join(re.findall(r"\w+", str(value).lower(), flags=re.UNICODE))
        if len(phrase) > 2 and phrase in normalized_question:
            score += 2
    return score


def _rank_records(question, records, fields):
    ranked = [
        (_record_match_score(question, [record.get(field, "") for field in fields]), record)
        for record in records
    ]
    return [record for score, record in sorted(ranked, key=lambda pair: pair[0], reverse=True) if score > 0]


def _missing_information(question):
    tagalog_markers = (" po", "opo", "paano", "saan", "ano", "kailangan", "ba ")
    if any(marker in f" {question.lower()}" for marker in tagalog_markers):
        return (
            "Paumanhin po, wala pa akong opisyal na detalye tungkol dito. Maaari po kayong "
            "magtanong nang direkta sa Barangay Sabang Hall o makipag-ugnayan sa Barangay Secretary."
        )
    return (
        "I don't have official details about that yet. Please ask directly at Barangay "
        "Sabang Hall or contact the Barangay Secretary."
    )


def _keyword_chat_fallback(question, context, matched_guide,
                           matched_announcements=None, matched_events=None):
    question = question.lower()
    emergency_terms = (
        "fire", "sunog", "medical emergency", "heart attack", "stroke",
        "crime in progress", "holdap", "robbery", "urgent rescue", "life-threatening flood",
    )
    if has_word(question, emergency_terms):
        if has_word(question, ["sunog", "baha", "tulong", "po", "opo"]):
            return (
                "Emergency po ito. Tumawag agad sa 911 o makipag-ugnayan sa Barangay "
                "Sabang Tanod outpost. Kung ligtas, lumipat sa ligtas na lugar."
            )
        return (
            "This may be an emergency. Call 911 or contact the Barangay Sabang Tanod "
            "outpost right away. Move to a safe place if you can."
        )
    if matched_guide:
        answer = matched_guide["answer"]
        if any(item.get("kind") in ("video", "image") for item in matched_guide.get("media", [])):
            note = (
                "Maaari po ninyong tingnan ang mga larawan o i-click ang gabay na bidyo sa ibaba."
                if has_word(question, ["po", "opo", "paano", "saan", "ano", "salamat"])
                else "You can view the guide photos or click the guide video button below for a visual walkthrough."
            )
            answer = f"{answer.rstrip()}\n\n{note}"
        related_posts = (matched_announcements or []) + (matched_events or [])
        if related_posts:
            answer += "\n\nRelated barangay records:\n" + "\n".join(
                _format_chat_post(record) for record in related_posts[:3]
            )
        return answer

    broad_terms = {
        "announcement", "announcements", "event", "events", "activity", "activities",
        "schedule", "upcoming", "latest", "news", "update", "updates", "service",
        "services", "serbisyo",
    }
    query_terms = _search_terms(question)
    if has_word(question, ["hello", "hi", "hey", "good morning", "good afternoon", "good evening", "kumusta"]):
        return (
            "Good day! I am the Barangay Sabang assistant. You may ask me about "
            "barangay services, announcements, or events."
        )
    if has_word(question, ["thanks", "thank", "salamat"]):
        return "You are welcome po. Please let me know if you need help with barangay information."

    if query_terms <= broad_terms and has_word(question, ["service", "services", "serbisyo"]):
        if context["services_list"]:
            return "Barangay services:\n" + "\n".join(
                f"• {item['name']}: {item['details'] or item['description']}"
                for item in context["services_list"]
            )
    if query_terms <= broad_terms and has_word(question, ["event", "events", "activity", "activities", "schedule", "upcoming"]):
        today = datetime.now().date().isoformat()
        upcoming_events = [
            item for item in context["events"]
            if item.get("sort_key") and item["sort_key"] >= today
        ]
        if upcoming_events:
            return "Listed barangay events:\n" + "\n".join(
                _format_chat_post(item)
                for item in upcoming_events
            )
        return "There are no upcoming events in the current barangay records."
    if query_terms <= broad_terms and has_word(question, ["announcement", "announcements", "news", "update", "updates", "latest"]):
        if context["announcements"]:
            return "Recent barangay announcements:\n" + "\n".join(
                _format_chat_post(item)
                for item in context["announcements"][:3]
            )

    service_matches = _rank_records(
        question, context["services_list"], ("name", "description", "details")
    )
    if service_matches:
        item = service_matches[0]
        return f"{item['name']}: {item['details'] or item['description']}"

    other_records = [
        (record, ("title", "description", "category", "auto_keywords", "verified_reference"))
        for record in context["announcements"]
    ] + [
        (record, ("title", "description", "location", "auto_keywords", "verified_reference"))
        for record in context["events"]
    ]
    ranked = [
        (_record_match_score(question, [record.get(field, "") for field in fields]), record)
        for record, fields in other_records
    ]
    matches = [record for score, record in sorted(ranked, key=lambda pair: pair[0], reverse=True)[:3] if score > 0]
    if matches:
        return "\n".join(
            _format_chat_post(record)
            for record in matches
        )
    return _missing_information(question)


def _format_chat_post(record):
    answer = f"• {record['title']} ({record['date']})"
    if record.get("time") or record.get("location"):
        answer += f", {record.get('time', '')} at {record.get('location', '')}"
    answer += f": {record['description']}"
    reference = str(record.get("verified_reference") or "").strip()
    if reference:
        answer += f"\n  AI reference ({record.get('verification_status', 'pending')}): {reference}"
    source_urls = record.get("source_urls", [])
    if source_urls:
        answer += "\n  Sources: " + ", ".join(source_urls)
    return answer


def _format_system_prompt(context, matched_guide, matched_guides=None,
                          matched_announcements=None, matched_events=None):
    other_context = {
        "other_active_guides": [
            {key: guide[key] for key in ("topic", "keywords", "answer")}
            for guide in context["guide_ai_entries"]
            if not matched_guides or guide["id"] not in {
                entry["id"] for entry in matched_guides
            }
        ],
        "services": context["services_list"],
        "announcements": context["announcements"],
        "events": context["events"],
    }
    event_references = {
        "matched_guides": [
            {key: guide[key] for key in ("topic", "keywords", "answer")}
            for guide in (matched_guides or [])
        ],
        "announcements": [
            {key: record.get(key) for key in (
                "title", "date", "category", "description", "verification_status",
                "verified_reference", "auto_keywords", "source_urls", "last_checked_at",
            )}
            for record in (matched_announcements or [])
        ],
        "events": [
            {key: record.get(key) for key in (
                "title", "date", "time", "location", "description", "verification_status",
                "verified_reference", "auto_keywords", "source_urls", "last_checked_at",
            )}
            for record in (matched_events or [])
        ],
    }
    matched_guide_context = {
        "topic": matched_guide["topic"] if matched_guide else "No directly matched guide",
        "admin_notes": matched_guide["answer"] if matched_guide else "No directly matched guide notes",
        "has_media": bool(matched_guide and any(
            item.get("kind") in ("video", "image")
            for item in matched_guide.get("media", [])
        )),
    }
    replacements = {
        "{topic}": matched_guide_context["topic"],
        "{admin_notes}": matched_guide_context["admin_notes"],
        "{has_media}": str(matched_guide_context["has_media"]),
        "{other_active_guides_and_events}": json.dumps(other_context, ensure_ascii=False, indent=2),
        "{matched_guides_and_verified_posts}": json.dumps(
            event_references, ensure_ascii=False, indent=2
        ),
        "{current_date}": datetime.now().strftime("%Y-%m-%d"),
    }
    prompt = BARANGAY_SYSTEM_PROMPT
    pattern = re.compile("|".join(re.escape(key) for key in replacements))
    return pattern.sub(lambda match: replacements[match.group(0)], BARANGAY_SYSTEM_PROMPT)


@app.post("/api/chat")
def chat():
    data = request.get_json(silent=True) or {}
    question = str(data.get("message", "")).strip()
    if not question:
        return jsonify({"reply": "Kindly type your question first."}), 400
    if len(question) > 500:
        return jsonify({"reply": "Please keep your question under 500 characters."}), 400

    session_id = session.get("local_chat_session_id")
    if not session_id:
        session_id = secrets.token_urlsafe(24)
        session["local_chat_session_id"] = session_id
    try:
        result = LOCAL_CHATBOT.respond(question, session_id)
    except (sqlite3.Error, OSError, ValueError, TypeError) as exc:
        app.logger.error("Local assistant failed (%s).", type(exc).__name__)
        return jsonify({
            "message": "The assistant's local records are temporarily unavailable."
        }), 503
    return jsonify(result)



# ---------------------------------------------------------------------------
# ADMIN LOGIN / LOGOUT
# ---------------------------------------------------------------------------
def client_ip():
    return request.remote_addr or "unknown"


@app.route("/admin/login", methods=["GET", "POST"])
def login():
    if session.get("admin_id"):
        account = LOCAL_DATABASE.get_admin_by_id(session["admin_id"])
        if (account and account["is_active"]
                and int(account["session_version"]) == int(session.get("session_version") or 0)):
            if account["must_change_password"]:
                return redirect(url_for("change_password"))
            return redirect(url_for("admin_dashboard"))
        session.clear()

    if LOCAL_DATABASE.count_admins()["total"] == 0:
        error = "No administrator account exists yet. Run the local create-admin setup command."
        if request.method == "POST":
            return render_template("login.html", error=error), 403
        return render_template("login.html", error=error), 403

    error = None
    ip = client_ip()
    record = failed_logins.get(ip, {"count": 0, "locked_until": 0})

    if request.method == "POST":
        now = time.time()
        if record["locked_until"] > now:
            minutes = int((record["locked_until"] - now) // 60) + 1
            error = f"Too many failed attempts. Try again in about {minutes} minute(s)."
        else:
            username = request.form.get("username", "").strip()
            password = request.form.get("password", "")
            account = LOCAL_DATABASE.get_admin_by_username(username)
            password_valid = (
                account
                and account["is_active"]
                and check_password_hash(account["password_hash"], password)
            )
            if password_valid:
                failed_logins.pop(ip, None)
                session.clear()
                session.permanent = True
                session["is_admin"] = True
                session["admin_id"] = account["admin_id"]
                session["admin_name"] = account["full_name"]
                session["session_version"] = account["session_version"]
                get_csrf_token()
                LOCAL_DATABASE.record_admin_login(account["admin_id"])
                LOCAL_DATABASE.add_audit_log(
                    account["admin_id"], "administrator.login", "administrator",
                    str(account["admin_id"]), "Administrator logged in successfully.",
                )
                if account["must_change_password"]:
                    return redirect(url_for("change_password"))
                nxt = request.args.get("next", "")
                if nxt.startswith("/admin") and not nxt.startswith("//"):
                    return redirect(nxt)
                return redirect(url_for("admin_dashboard"))

            record["count"] += 1
            if record["count"] >= MAX_ATTEMPTS:
                record["locked_until"] = now + LOCKOUT_SECONDS
                record["count"] = 0
                error = "Too many failed attempts. Login is locked for 5 minutes."
            else:
                left = MAX_ATTEMPTS - record["count"]
                error = f"Incorrect username or password. {left} attempt(s) left."
            failed_logins[ip] = record

    return render_template("login.html", error=error), (401 if error else 200)


@app.cli.command("create-admin")
def create_admin_command():
    """Create the first database administrator account locally."""
    import getpass
    if LOCAL_DATABASE.count_admins()["total"] != 0:
        raise SystemExit("Initial setup refused: administrator accounts already exist.")
    full_name = input("Full name: ").strip()
    username = input("Username: ").strip()
    password = getpass.getpass("Password: ")
    confirmation = getpass.getpass("Confirm password: ")
    if not full_name or not username:
        raise SystemExit("Full name and username are required.")
    if password != confirmation:
        raise SystemExit("Password confirmation does not match.")
    if len(password) < 12:
        raise SystemExit("Password must be at least 12 characters.")
    if len(username) < 3:
        raise SystemExit("Username must be at least 3 characters.")
    admin_id = LOCAL_DATABASE.create_admin(
        full_name,
        username,
        generate_password_hash(password),
        None,
    )
    LOCAL_DATABASE.change_admin_password(
        admin_id,
        LOCAL_DATABASE.get_admin_by_id(admin_id)["password_hash"],
        require_change=False,
    )
    LOCAL_DATABASE.add_audit_log(
        admin_id, "administrator.initial_setup", "administrator",
        str(admin_id), "Initial administrator account created through local setup.",
    )
    print("Initial administrator account created successfully.")


LOCAL_DEVELOPER_ADMINS = (
    ("Rean Riddick Guinto", "rean.dev"),
    ("Nico S. Nuñez", "nico.dev"),
    ("Glexier R. Tumala", "glexier.dev"),
    ("Elija Kian Rowvic C. Ventura", "elija.dev"),
)


def _setup_developer_admins():
    import getpass

    if os.environ.get("APP_ENV", "").casefold() in {"prod", "production"}:
        raise click.ClickException("Developer accounts cannot be provisioned in production.")
    if os.environ.get("FLASK_ENV", "").casefold() in {"prod", "production"}:
        raise click.ClickException("Developer accounts cannot be provisioned in production.")
    if LOCAL_DATABASE.count_admins()["total"] != 0:
        raise click.ClickException(
            "Developer setup refused: administrator accounts already exist."
        )
    click.echo("This will add four local administrator accounts.")
    if not click.confirm("Continue with local-only setup?", default=False):
        raise click.ClickException("Setup cancelled.")

    accounts = []
    for full_name, username in LOCAL_DEVELOPER_ADMINS:
        click.echo(f"Temporary password for {username}:")
        password = getpass.getpass("Password: ")
        confirmation = getpass.getpass("Confirm password: ")
        if len(password) < 12:
            raise click.ClickException("Passwords must be at least 12 characters.")
        if password != confirmation:
            raise click.ClickException("Password confirmation does not match.")
        accounts.append((full_name, username, generate_password_hash(password)))

    try:
        LOCAL_DATABASE.create_initial_admins(accounts)
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo("Four local administrator accounts created; temporary passwords must be changed on first login.")


@app.cli.command("setup-dev-admins")
def setup_dev_admins_command():
    """Securely set up the four developer administrator accounts in this local database."""
    _setup_developer_admins()


@app.cli.command("setup-local-developers")
@click.option(
    "--local-development",
    is_flag=True,
    required=True,
    help="Explicitly confirm this is a local development setup.",
)
def setup_local_developers_command(local_development):
    """Legacy alias for the local developer account setup command."""
    if not local_development:
        raise click.ClickException("This setup is restricted to local development.")
    _setup_developer_admins()


@app.route("/admin/change-password", methods=["GET", "POST"])
@admin_required
def change_password():
    account = LOCAL_DATABASE.get_admin_by_id(session["admin_id"])
    error = None
    success = False
    if request.method == "POST":
        sent = request.form.get("_csrf", "")
        if not session.get("csrf") or not secrets.compare_digest(sent, session["csrf"]):
            return render_template("password_change.html",
                                   error="Session expired. Please refresh and try again.",
                                   success=False,
                                   mandatory=bool(account["must_change_password"]),
                                   admin_name=account["full_name"],
                                   csrf_token=get_csrf_token()), 400
        current_password = request.form.get("current_password", "")
        new_password = request.form.get("new_password", "")
        confirmation = request.form.get("confirmation", "")
        if not check_password_hash(account["password_hash"], current_password):
            error = "The current password is incorrect."
        elif len(new_password) < 12:
            error = "The new password must be at least 12 characters."
        elif new_password != confirmation:
            error = "Password confirmation does not match."
        else:
            LOCAL_DATABASE.change_admin_password(
                account["admin_id"],
                generate_password_hash(new_password),
                require_change=False,
            )
            LOCAL_DATABASE.add_audit_log(
                account["admin_id"], "administrator.password_changed",
                "administrator", str(account["admin_id"]),
                "Administrator changed a password.",
            )
            session.clear()
            success = True
            return render_template("password_change.html",
                                   error=None, success=success,
                                   mandatory=False,
                                   admin_name=account["full_name"],
                                   csrf_token=get_csrf_token())
    return render_template("password_change.html",
                           error=error, success=success,
                           mandatory=bool(account["must_change_password"]),
                           admin_name=account["full_name"],
                           csrf_token=get_csrf_token())

@app.post("/api/admin/change-password")
@admin_required
def api_change_password():
    data = request.get_json(silent=True) or {}
    account = LOCAL_DATABASE.get_admin_by_id(session["admin_id"])
    current_password = str(data.get("current_password", ""))
    new_password = str(data.get("new_password", ""))
    confirmation = str(data.get("confirmation", ""))
    if not check_password_hash(account["password_hash"], current_password):
        return jsonify({"ok": False, "message": "The current password is incorrect."}), 400
    if len(new_password) < 12:
        return jsonify({"ok": False, "message": "The new password must be at least 12 characters."}), 400
    if new_password != confirmation:
        return jsonify({"ok": False, "message": "Password confirmation does not match."}), 400
    LOCAL_DATABASE.change_admin_password(
        account["admin_id"], generate_password_hash(new_password), require_change=False
    )
    LOCAL_DATABASE.add_audit_log(
        account["admin_id"], "administrator.password_changed",
        "administrator", str(account["admin_id"]),
        "Administrator changed a password.",
    )
    session.clear()
    return jsonify({"ok": True, "message": "Password changed. Please log in again."})


@app.post("/admin/logout")
def logout():
    admin_id = session.get("admin_id")
    if admin_id:
        LOCAL_DATABASE.add_audit_log(
            admin_id, "administrator.logout", "administrator",
            str(admin_id), "Administrator logged out.",
        )
    session.clear()
    return redirect(url_for("login"))


@app.route("/admin")
@admin_required
def admin_dashboard():
    account = LOCAL_DATABASE.get_admin_by_id(session["admin_id"])
    return render_template("admin.html",
                           admin_name=account["full_name"],
                           csrf_token=get_csrf_token())


def audit_current_admin(action, entity_type, entity_id="", description=""):
    admin_id = session.get("admin_id")
    if admin_id:
        LOCAL_DATABASE.add_audit_log(
            admin_id, action, entity_type, str(entity_id), description
        )

@app.get("/api/admin/accounts")
@admin_required
def admin_accounts():
    return jsonify({
        "ok": True,
        "accounts": LOCAL_DATABASE.list_admins(),
        "summary": LOCAL_DATABASE.count_admins(),
    })


@app.post("/api/admin/accounts")
@admin_required
def create_administrator_account():
    data = request.get_json(silent=True) or {}
    actor = LOCAL_DATABASE.get_admin_by_id(session["admin_id"])
    full_name = str(data.get("full_name", "")).strip()
    username = str(data.get("username", "")).strip()
    password = str(data.get("password", ""))
    confirmation = str(data.get("confirmation", ""))
    current_password = str(data.get("current_password", ""))
    if not check_password_hash(actor["password_hash"], current_password):
        return jsonify({"ok": False, "message": "The current password is incorrect."}), 400
    if len(full_name) < 2 or len(full_name) > 100:
        return jsonify({"ok": False, "message": "Enter a valid full name."}), 400
    normalized = LOCAL_DATABASE.normalize_username(username)
    if len(normalized) < 3 or len(normalized) > 60:
        return jsonify({"ok": False, "message": "Username must be 3 to 60 characters."}), 400
    if len(password) < 12:
        return jsonify({"ok": False, "message": "Temporary passwords must be at least 12 characters."}), 400
    if password != confirmation:
        return jsonify({"ok": False, "message": "Temporary password confirmation does not match."}), 400
    if LOCAL_DATABASE.get_admin_by_username(normalized):
        return jsonify({"ok": False, "message": "That username is already in use."}), 409
    try:
        admin_id = LOCAL_DATABASE.create_admin(
            full_name, normalized, generate_password_hash(password),
            actor["admin_id"],
        )
        LOCAL_DATABASE.add_audit_log(
            actor["admin_id"], "administrator.account_created",
            "administrator", str(admin_id),
            f"Created administrator account '{normalized}'.",
        )
    except sqlite3.IntegrityError:
        return jsonify({"ok": False, "message": "That username is already in use."}), 409
    return jsonify({
        "ok": True,
        "message": "Administrator account created.",
        "account": {
            "admin_id": admin_id,
            "full_name": full_name,
            "username": normalized,
            "is_active": 1,
            "must_change_password": 1,
        },
    })


@app.put("/api/admin/accounts/<int:admin_id>")
@admin_required
def update_administrator_account(admin_id):
    data = request.get_json(silent=True) or {}
    actor = LOCAL_DATABASE.get_admin_by_id(session["admin_id"])
    full_name = str(data.get("full_name", "")).strip()
    username = str(data.get("username", "")).strip()
    current_password = str(data.get("current_password", ""))
    if not check_password_hash(actor["password_hash"], current_password):
        return jsonify({"ok": False, "message": "The current password is incorrect."}), 400
    account = LOCAL_DATABASE.get_admin_by_id(admin_id)
    if not account:
        return jsonify({"ok": False, "message": "Administrator account not found."}), 404
    normalized = LOCAL_DATABASE.normalize_username(username)
    if len(full_name) < 2 or len(full_name) > 100:
        return jsonify({"ok": False, "message": "Enter a valid full name."}), 400
    if len(normalized) < 3 or len(normalized) > 60:
        return jsonify({"ok": False, "message": "Username must be 3 to 60 characters."}), 400
    existing = LOCAL_DATABASE.get_admin_by_username(normalized)
    if existing and existing["admin_id"] != admin_id:
        return jsonify({"ok": False, "message": "That username is already in use."}), 409
    try:
        LOCAL_DATABASE.update_admin(admin_id, full_name, normalized)
        LOCAL_DATABASE.add_audit_log(
            actor["admin_id"], "administrator.account_updated",
            "administrator", str(admin_id),
            f"Updated administrator account '{normalized}'.",
        )
    except sqlite3.IntegrityError:
        return jsonify({"ok": False, "message": "That username is already in use."}), 409
    return jsonify({"ok": True, "message": "Administrator account updated."})


@app.post("/api/admin/accounts/<int:admin_id>/reset-password")
@admin_required
def reset_administrator_password(admin_id):
    data = request.get_json(silent=True) or {}
    actor = LOCAL_DATABASE.get_admin_by_id(session["admin_id"])
    account = LOCAL_DATABASE.get_admin_by_id(admin_id)
    current_password = str(data.get("current_password", ""))
    password = str(data.get("password", ""))
    confirmation = str(data.get("confirmation", ""))
    if not account:
        return jsonify({"ok": False, "message": "Administrator account not found."}), 404
    if not check_password_hash(actor["password_hash"], current_password):
        return jsonify({"ok": False, "message": "The current password is incorrect."}), 400
    if len(password) < 12:
        return jsonify({"ok": False, "message": "Temporary passwords must be at least 12 characters."}), 400
    if password != confirmation:
        return jsonify({"ok": False, "message": "Temporary password confirmation does not match."}), 400
    LOCAL_DATABASE.reset_admin_password(admin_id, generate_password_hash(password))
    LOCAL_DATABASE.add_audit_log(
        actor["admin_id"], "administrator.password_reset",
        "administrator", str(admin_id),
        f"Reset password for administrator '{account['username']}'.",
    )
    return jsonify({"ok": True, "message": "Password reset. The administrator must change it on next login."})


@app.post("/api/admin/accounts/<int:admin_id>/status")
@admin_required
def set_administrator_status(admin_id):
    data = request.get_json(silent=True) or {}
    actor = LOCAL_DATABASE.get_admin_by_id(session["admin_id"])
    account = LOCAL_DATABASE.get_admin_by_id(admin_id)
    current_password = str(data.get("current_password", ""))
    is_active = bool(data.get("is_active"))
    if not account:
        return jsonify({"ok": False, "message": "Administrator account not found."}), 404
    if not check_password_hash(actor["password_hash"], current_password):
        return jsonify({"ok": False, "message": "The current password is incorrect."}), 400
    try:
        LOCAL_DATABASE.set_admin_active_safely(
            admin_id, is_active, actor["admin_id"]
        )
    except ValueError as exc:
        return jsonify({"ok": False, "message": str(exc)}), 400
    except LookupError as exc:
        return jsonify({"ok": False, "message": str(exc)}), 404
    action = "administrator.account_activated" if is_active else "administrator.account_deactivated"
    LOCAL_DATABASE.add_audit_log(
        actor["admin_id"], action, "administrator", str(admin_id),
        f"{'Activated' if is_active else 'Deactivated'} administrator '{account['username']}'.",
    )
    return jsonify({"ok": True, "message": "Administrator account status updated."})


@app.get("/api/admin/logs")
@admin_required
def admin_audit_logs():
    search = str(request.args.get("q", "")).strip()
    date_from = str(request.args.get("from", "")).strip()
    date_to = str(request.args.get("to", "")).strip()
    if date_from:
        date_from = f"{date_from}T00:00:00+00:00"
    if date_to:
        try:
            parsed_to = datetime.strptime(date_to, "%Y-%m-%d")
            date_to = (parsed_to + timedelta(days=1)).strftime("%Y-%m-%dT00:00:00+00:00")
        except ValueError:
            date_to = ""
    admin_id = request.args.get("admin_id", type=int)
    page = max(1, request.args.get("page", 1, type=int))
    limit = 25
    rows, total = LOCAL_DATABASE.list_audit_logs(
        search=search,
        date_from=date_from,
        date_to=date_to,
        admin_id=admin_id,
        limit=limit,
        offset=(page - 1) * limit,
    )
    return jsonify({
        "ok": True,
        "logs": rows,
        "total": total,
        "page": page,
        "pages": max(1, (total + limit - 1) // limit),
        "accounts": LOCAL_DATABASE.list_admins(),
    })


@app.get("/api/admin/summary")
@admin_required
def admin_summary():
    live = lambda items: len([i for i in items if i.get("status") == "Published"])
    return jsonify({
        "announcements": live(announcements),
        "archived": len([
            item for item in announcements + events + guides
            if item.get("status") == "Archived"
        ]),
        "events": live(events),
        "guides": live(guides),
        "suggestions": len(suggestions),
        "new_suggestions": len([s for s in suggestions if s["status"] == "New"]),
        "new_reports": len([r for r in reports if r["status"] == "New"]),
    })


def form_data():
    """Reads either a multipart form (with files) or plain JSON."""
    if request.mimetype == "multipart/form-data":
        return request.form, request.files.getlist("media")
    return (request.get_json(silent=True) or {}), []


@app.get("/api/admin/<kind>")
@admin_required
def admin_list(kind):
    if kind not in COLLECTIONS:
        abort(404)
    if kind in EVENT_CONTENT_TABLES:
        start_pending_event_checks(kind)
    return jsonify([public_item(i, for_admin=True) for i in COLLECTIONS[kind]])


@app.post("/api/admin/announcements")
@admin_required
def add_announcement():
    data, files = form_data()
    title = str(data.get("title", "")).strip()
    category = str(data.get("category", "Community")).strip()
    description = str(data.get("description", "")).strip()
    if not title or not description:
        return jsonify({"ok": False, "message": "Title and description are required."}), 400
    if len(title) > 140 or len(description) > 1200:
        return jsonify({"ok": False, "message": "Please shorten the title or description."}), 400
    media, error = save_uploads(files)
    if error:
        return jsonify({"ok": False, "message": error}), 400
    item = {"id": new_id("announcements"),
            "category": category if category in CATEGORIES else "Community",
            "date": today_label(), "title": title, "description": description,
            "status": "Published", "media": media}
    announcements.insert(0, item)
    save_data()
    audit_current_admin("announcement.created", "announcement", item["id"], "Published announcement.")
    start_event_background_check(item["id"], "announcements")
    return jsonify({"ok": True, "announcement": public_item(item, for_admin=True)})


@app.post("/api/admin/events")
@admin_required
def add_event():
    data, files = form_data()
    title = str(data.get("title", "")).strip()
    date_text = str(data.get("date", "")).strip()          # YYYY-MM-DD from <input type=date>
    time_text = str(data.get("time", "")).strip()
    location = str(data.get("location", "")).strip()
    description = str(data.get("description", "")).strip()
    requirements = str(data.get("requirements", "")).strip()

    if not title or not date_text or not location:
        return jsonify({"ok": False, "message": "Title, date, and location are required."}), 400
    if (len(title) > 140 or len(location) > 140 or len(description) > 600
            or len(requirements) > 600):
        return jsonify({"ok": False, "message": "Please shorten one of the fields."}), 400
    try:
        when = datetime.strptime(date_text, "%Y-%m-%d")
    except ValueError:
        return jsonify({"ok": False, "message": "Please choose a valid date."}), 400

    shown_time = "Time to be confirmed"
    if time_text:
        try:
            t = datetime.strptime(time_text, "%H:%M")
            shown_time = f"{t.hour % 12 or 12}:{t.minute:02d} {'AM' if t.hour < 12 else 'PM'}"
        except ValueError:
            return jsonify({"ok": False, "message": "Please choose a valid time."}), 400

    media, error = save_uploads(files)
    if error:
        return jsonify({"ok": False, "message": error}), 400
    item = {"id": new_id("events"), "day": str(when.day), "month": MONTHS[when.month - 1],
            "title": title, "date": f"{when.strftime('%B')} {when.day}, {when.year}",
            "time": shown_time, "location": location,
            "description": description, "requirements": requirements,
            "_sort": date_text, "status": "Published", "media": media}
    events.append(item)
    events.sort(key=lambda e: e.get("_sort", "9999-99-99"))
    save_data()
    audit_current_admin("event.created", "event", item["id"], "Created event.")
    start_event_background_check(item["id"], "events")
    return jsonify({"ok": True, "event": public_item(item, for_admin=True)})


@app.put("/api/admin/<kind>/<int:item_id>")
@admin_required
def edit_event_content(kind, item_id):
    if kind not in EVENT_CONTENT_TABLES:
        abort(404)
    item = find_item(kind, item_id)
    if not item:
        return jsonify({"ok": False, "message": "Item not found."}), 404
    if item.get("status") != "Published":
        return jsonify({"ok": False, "message": "Restore this post before editing it."}), 400
    data = request.get_json(silent=True) or {}
    title = str(data.get("title", "")).strip()
    description = str(data.get("description", "")).strip()
    if not title or (kind == "announcements" and not description):
        return jsonify({"ok": False, "message": "Title and required details are needed."}), 400

    if kind == "announcements":
        if len(title) > 140 or len(description) > 1200:
            return jsonify({"ok": False, "message": "Please shorten the title or description."}), 400
        category = str(data.get("category", "Community")).strip()
        item.update({
            "title": title,
            "description": description,
            "category": category if category in CATEGORIES else "Community",
        })
    else:
        date_text = str(data.get("date", "")).strip()
        location = str(data.get("location", "")).strip()
        time_text = str(data.get("time", "")).strip()
        requirements = str(data.get("requirements", "")).strip()
        if not date_text or not location:
            return jsonify({"ok": False, "message": "Date and location are required."}), 400
        if (len(title) > 140 or len(description) > 600 or len(location) > 140
                or len(requirements) > 600):
            return jsonify({"ok": False, "message": "Please shorten one of the fields."}), 400
        try:
            when = datetime.strptime(date_text, "%Y-%m-%d")
        except ValueError:
            return jsonify({"ok": False, "message": "Please choose a valid date."}), 400
        shown_time = "Time to be confirmed"
        if time_text:
            try:
                parsed_time = datetime.strptime(time_text, "%H:%M")
                shown_time = (
                    f"{parsed_time.hour % 12 or 12}:{parsed_time.minute:02d} "
                    f"{'AM' if parsed_time.hour < 12 else 'PM'}"
                )
            except ValueError:
                return jsonify({"ok": False, "message": "Please choose a valid time."}), 400
        item.update({
            "title": title,
            "description": description,
            "date": f"{when.strftime('%B')} {when.day}, {when.year}",
            "_sort": date_text,
            "day": str(when.day),
            "month": MONTHS[when.month - 1],
            "time": shown_time,
            "location": location,
            "requirements": requirements,
        })
        events.sort(key=lambda event: event.get("_sort", "9999-99-99"))

    save_data()
    audit_current_admin("content.edited", kind, item_id, f"Edited {kind} record.")
    start_event_background_check(item_id, kind)
    return jsonify({"ok": True, "item": public_item(item, for_admin=True)})


@app.post("/api/admin/guides")
@admin_required
def add_guide():
    """Teach the AI: a topic, the words residents use, and the answer to give.
    Photos/videos/files uploaded here become the guide video or pictures."""
    data, files = form_data()
    topic = str(data.get("topic", "")).strip()
    answer = str(data.get("answer", "")).strip()
    keywords = [k.strip().lower() for k in str(data.get("keywords", "")).split(",") if k.strip()]
    if not topic or not answer:
        return jsonify({"ok": False, "message": "Topic and the answer are required."}), 400
    if len(topic) > 100 or len(answer) > 1200 or len(keywords) > 20:
        return jsonify({"ok": False, "message": "Please shorten the topic or answer (max 20 keywords)."}), 400
    media, error = save_uploads(files)
    if error:
        return jsonify({"ok": False, "message": error}), 400
    item = {"id": new_id("guides"), "topic": topic, "keywords": keywords, "answer": answer,
            "date": today_label(), "status": "Published", "media": media}
    guides.insert(0, item)
    save_data()
    audit_current_admin("guide.updated", "guide", item["id"], "Created or updated Guide AI entry.")
    return jsonify({"ok": True, "guide": public_item(item)})


# ---- shared actions: add more media, remove one media, archive, restore, delete
@app.post("/api/admin/<kind>/<int:item_id>/media")
@admin_required
def add_media(kind, item_id):
    item = find_item(kind, item_id)
    if not item:
        return jsonify({"ok": False, "message": "Item not found."}), 404
    files = request.files.getlist("media")
    if not [f for f in files if f and f.filename]:
        return jsonify({"ok": False, "message": "Please choose at least one file."}), 400
    if len(item.get("media", [])) + len(files) > MAX_MEDIA_PER_ITEM:
        return jsonify({"ok": False, "message": f"Each post can hold up to {MAX_MEDIA_PER_ITEM} files."}), 400
    media, error = save_uploads(files)
    if error:
        return jsonify({"ok": False, "message": error}), 400
    item.setdefault("media", []).extend(media)
    save_data()
    if kind in EVENT_CONTENT_TABLES and item.get("status") == "Published":
        start_event_background_check(item_id, kind)
    return jsonify({"ok": True, "added": len(media)})


@app.delete("/api/admin/<kind>/<int:item_id>/media/<media_id>")
@admin_required
def remove_media(kind, item_id, media_id):
    item = find_item(kind, item_id)
    if not item:
        return jsonify({"ok": False, "message": "Item not found."}), 404
    gone = [m for m in item.get("media", []) if m["id"] == media_id]
    if not gone:
        return jsonify({"ok": False, "message": "File not found."}), 404
    item["media"] = [m for m in item["media"] if m["id"] != media_id]
    delete_media_files(gone)
    save_data()
    if kind in EVENT_CONTENT_TABLES and item.get("status") == "Published":
        start_event_background_check(item_id, kind)
    return jsonify({"ok": True})


@app.post("/api/admin/<kind>/<int:item_id>/archive")
@admin_required
def archive_item(kind, item_id):
    item = find_item(kind, item_id)
    if not item:
        return jsonify({"ok": False, "message": "Item not found."}), 404
    item["status"] = "Archived"          # hidden from residents; no expiry date exists
    item["archived_on"] = today_label()
    save_data()
    audit_current_admin("content.archived", kind, item_id, f"Archived {kind} record.")
    return jsonify({"ok": True, "message": "Moved to the archive. Residents can no longer see it."})


@app.post("/api/admin/<kind>/<int:item_id>/restore")
@admin_required
def restore_item(kind, item_id):
    item = find_item(kind, item_id)
    if not item:
        return jsonify({"ok": False, "message": "Item not found."}), 404
    item["status"] = "Published"
    item.pop("archived_on", None)
    save_data()
    audit_current_admin("content.restored", kind, item_id, f"Restored {kind} record.")
    if kind in EVENT_CONTENT_TABLES:
        start_event_background_check(item_id, kind)
    return jsonify({"ok": True, "message": "Restored. Residents can see it again."})


@app.post("/api/admin/<kind>/<int:item_id>/recheck")
@admin_required
def recheck_event_content(kind, item_id):
    if kind not in EVENT_CONTENT_TABLES:
        abort(404)
    item = find_item(kind, item_id)
    if not item:
        return jsonify({"ok": False, "message": "Item not found."}), 404
    if item.get("status") != "Published":
        return jsonify({"ok": False, "message": "Restore this post before checking it."}), 400
    start_event_background_check(item_id, kind)
    return jsonify({"ok": True, "message": "Local AI index refresh started."})


@app.delete("/api/admin/<kind>/<int:item_id>")
@admin_required
def delete_item(kind, item_id):
    item = find_item(kind, item_id)
    if not item:
        return jsonify({"ok": False, "message": "Item not found."}), 404
    if kind != "announcements" and item.get("status") != "Archived":
        return jsonify({"ok": False, "message": "Please archive the item first, then delete it from the archive."}), 400
    COLLECTIONS[kind].remove(item)
    delete_media_files(item.get("media", []))
    save_data()
    audit_current_admin("content.deleted", kind, item_id, f"Permanently deleted {kind} record.")
    message = "Announcement deleted permanently." if kind == "announcements" else "Deleted permanently."
    return jsonify({"ok": True, "message": message})


# ---- suggestions ------------------------------------------------------------
@app.get("/api/admin/suggestions")
@admin_required
def admin_suggestions():
    return jsonify(suggestions)


@app.post("/api/admin/suggestions/<int:suggestion_id>/read")
@admin_required
def mark_suggestion_read(suggestion_id):
    for s in suggestions:
        if s["id"] == suggestion_id:
            s["status"] = "Read"
            save_data()
            audit_current_admin("suggestion.managed", "suggestion", suggestion_id, "Marked suggestion as read.")
            return jsonify({"ok": True})
    return jsonify({"ok": False, "message": "Suggestion not found."}), 404


@app.delete("/api/admin/suggestions/<int:suggestion_id>")
@admin_required
def delete_suggestion(suggestion_id):
    before = len(suggestions)
    suggestions[:] = [s for s in suggestions if s["id"] != suggestion_id]
    if len(suggestions) == before:
        return jsonify({"ok": False, "message": "Suggestion not found."}), 404
    save_data()
    audit_current_admin("suggestion.deleted", "suggestion", suggestion_id, "Deleted suggestion.")
    return jsonify({"ok": True, "message": "Suggestion deleted."})


# ---- problem reports ----------------------------------------------------------
@app.get("/api/admin/reports")
@admin_required
def admin_reports():
    return jsonify(reports)


@app.post("/api/admin/reports/<int:report_id>/resolve")
@admin_required
def resolve_report(report_id):
    for r in reports:
        if r["id"] == report_id:
            r["status"] = "Resolved"
            save_data()
            audit_current_admin("report.resolved", "problem_report", report_id, "Marked problem report as resolved.")
            return jsonify({"ok": True})
    return jsonify({"ok": False, "message": "Report not found."}), 404


@app.delete("/api/admin/reports/<int:report_id>")
@admin_required
def delete_report(report_id):
    before = len(reports)
    reports[:] = [r for r in reports if r["id"] != report_id]
    if len(reports) == before:
        return jsonify({"ok": False, "message": "Report not found."}), 404
    save_data()
    audit_current_admin("report.deleted", "problem_report", report_id, "Deleted problem report.")
    return jsonify({"ok": True, "message": "Report deleted."})


if __name__ == "__main__":
    # debug=True is fine on your laptop. Never leave it on in a public deployment.
    # host="0.0.0.0" lets phones on the same Wi-Fi open the site (see the guide).
    app.run(host=os.environ.get("HOST", "127.0.0.1"), port=int(os.environ.get("PORT", "5000")),
            debug=os.environ.get("FLASK_DEBUG", "1") == "1")
