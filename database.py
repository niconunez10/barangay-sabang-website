"""Local SQLite storage for the website's from-scratch assistant."""

import json
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from werkzeug.security import generate_password_hash


SAMPLE_RECORDS = (
    {
        "record_type": "event",
        "title": "Sample: Libreng Anti-Rabies Vaccination",
        "category": "Health",
        "details": "Demo sample only. Replace with an approved barangay announcement before publishing.",
    },
    {
        "record_type": "announcement",
        "title": "Sample: Senior Citizen Pension Payout",
        "category": "Services",
        "details": "Demo sample only. Add the official payout date, venue, and requirements before publishing.",
    },
    {
        "record_type": "event",
        "title": "Sample: Barangay Assembly",
        "category": "Community",
        "details": "Demo sample only. Replace with the assembly details approved by barangay officials.",
    },
    {
        "record_type": "event",
        "title": "Sample: Community Medical Mission",
        "category": "Health",
        "details": "Demo sample only. Add the confirmed schedule, location, and requirements before publishing.",
    },
)


class LocalDatabase:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.initialize()

    def connect(self):
        connection = sqlite3.connect(self.path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    def initialize(self):
        with closing(self.connect()) as connection:
            connection.executescript("""
                CREATE TABLE IF NOT EXISTS admin_users (
                    admin_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    full_name TEXT NOT NULL,
                    username TEXT NOT NULL UNIQUE,
                    password_hash TEXT NOT NULL,
                    is_active INTEGER NOT NULL DEFAULT 1
                        CHECK (is_active IN (0, 1)),
                    must_change_password INTEGER NOT NULL DEFAULT 0
                        CHECK (must_change_password IN (0, 1)),
                    created_by INTEGER,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    last_login TEXT,
                    session_version INTEGER NOT NULL DEFAULT 1,
                    FOREIGN KEY (created_by) REFERENCES admin_users(admin_id)
                );
                CREATE UNIQUE INDEX IF NOT EXISTS idx_admin_username_normalized
                    ON admin_users(username COLLATE NOCASE);
                CREATE TABLE IF NOT EXISTS audit_logs (
                    log_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    admin_id INTEGER,
                    action TEXT NOT NULL,
                    entity_type TEXT NOT NULL DEFAULT '',
                    entity_id TEXT NOT NULL DEFAULT '',
                    description TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (admin_id) REFERENCES admin_users(admin_id)
                );
                CREATE TABLE IF NOT EXISTS content_records (
                    record_type TEXT NOT NULL CHECK(
                        record_type IN ('announcement', 'event', 'guide')
                    ),
                    record_id INTEGER NOT NULL,
                    title TEXT NOT NULL,
                    category TEXT NOT NULL DEFAULT '',
                    date_posted TEXT NOT NULL DEFAULT '',
                    event_date TEXT NOT NULL DEFAULT '',
                    event_time TEXT NOT NULL DEFAULT '',
                    location TEXT NOT NULL DEFAULT '',
                    requirements TEXT NOT NULL DEFAULT '',
                    details TEXT NOT NULL DEFAULT '',
                    keywords TEXT NOT NULL DEFAULT '[]',
                    media TEXT NOT NULL DEFAULT '[]',
                    status TEXT NOT NULL DEFAULT 'Draft',
                    is_sample INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (record_type, record_id)
                );
                CREATE INDEX IF NOT EXISTS idx_content_status_type
                    ON content_records(status, record_type, is_sample);
                CREATE TABLE IF NOT EXISTS services (
                    id INTEGER PRIMARY KEY,
                    name TEXT NOT NULL,
                    category TEXT NOT NULL DEFAULT '',
                    description TEXT NOT NULL DEFAULT '',
                    requirements TEXT NOT NULL DEFAULT '',
                    details TEXT NOT NULL DEFAULT '',
                    active INTEGER NOT NULL DEFAULT 1
                );
                CREATE TABLE IF NOT EXISTS chat_context (
                    session_id TEXT PRIMARY KEY,
                    record_type TEXT NOT NULL,
                    record_id INTEGER NOT NULL,
                    updated_at TEXT NOT NULL
                );
            """)
            connection.commit()
        self._seed_samples_if_empty()

    def _seed_samples_if_empty(self):
        with closing(self.connect()) as connection:
            count = connection.execute(
                "SELECT COUNT(*) FROM content_records WHERE is_sample = 1"
            ).fetchone()[0]
            if count:
                return
            with connection:
                connection.executemany(
                    """INSERT INTO content_records
                       (record_type, record_id, title, category, details, status, is_sample)
                       VALUES (?, ?, ?, ?, ?, 'Draft', 1)""",
                    [
                        (
                            record["record_type"], -index, record["title"],
                            record["category"], record["details"],
                        )
                        for index, record in enumerate(SAMPLE_RECORDS, start=1)
                    ],
                )

    def sync_portal_records(self, announcements, events, services, guides):
        """Replace the live local index from the portal's saved admin records."""
        content_rows = []
        for item in announcements:
            content_rows.append((
                "announcement", item["id"], item.get("title", ""),
                item.get("category", ""), item.get("date", ""),
                "", "", item.get("location", ""), item.get("requirements", ""),
                item.get("description", ""), json.dumps(item.get("keywords", [])),
                json.dumps(item.get("media", [])), item.get("status", "Published"),
            ))
        for item in events:
            content_rows.append((
                "event", item["id"], item.get("title", ""),
                item.get("category", "Events"), item.get("date_posted", ""),
                item.get("_sort", item.get("date", "")), item.get("time", ""),
                item.get("location", ""), item.get("requirements", ""),
                item.get("description", ""), json.dumps(item.get("keywords", [])),
                json.dumps(item.get("media", [])), item.get("status", "Published"),
            ))
        for item in guides:
            content_rows.append((
                "guide", item["id"], item.get("topic", ""), "Guide AI",
                item.get("date", ""), "", "", "", "",
                item.get("answer", ""), json.dumps(item.get("keywords", [])),
                json.dumps(item.get("media", [])), item.get("status", "Published"),
            ))

        with closing(self.connect()) as connection:
            with connection:
                connection.execute(
                    """UPDATE content_records SET record_id = -ABS(record_id)
                       WHERE is_sample = 1 AND record_id > 0"""
                )
                connection.execute("DELETE FROM content_records WHERE is_sample = 0")
                connection.executemany(
                    """INSERT INTO content_records
                       (record_type, record_id, title, category, date_posted, event_date,
                        event_time, location, requirements, details, keywords, media, status)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    content_rows,
                )
                connection.execute("DELETE FROM services")
                connection.executemany(
                    """INSERT INTO services
                       (id, name, category, description, requirements, details, active)
                       VALUES (?, ?, ?, ?, ?, ?, 1)""",
                    [
                        (
                            index, item.get("name", ""), item.get("tag", ""),
                            item.get("description", ""), item.get("requirements", ""),
                            item.get("details", ""),
                        )
                        for index, item in enumerate(services, start=1)
                    ],
                )

    @staticmethod
    def _content_record(row):
        record = dict(row)
        for field in ("keywords", "media"):
            try:
                value = json.loads(record.get(field) or "[]")
            except (TypeError, ValueError):
                value = []
            record[field] = value if isinstance(value, list) else []
        return record

    def list_active_records(self, record_type=None):
        with closing(self.connect()) as connection:
            if record_type == "service":
                rows = connection.execute(
                    "SELECT * FROM services WHERE active = 1 ORDER BY id"
                ).fetchall()
                return [
                    {
                        "record_type": "service",
                        "record_id": row["id"],
                        "title": row["name"],
                        "category": row["category"],
                        "details": row["details"] or row["description"],
                        "requirements": row["requirements"],
                        "status": "Published",
                        "keywords": [],
                        "media": [],
                    }
                    for row in rows
                ]

            sql = """SELECT * FROM content_records
                     WHERE status = 'Published' AND is_sample = 0"""
            values = []
            if record_type:
                sql += " AND record_type = ?"
                values.append(record_type)
            sql += " ORDER BY record_id DESC"
            content_rows = connection.execute(sql, values).fetchall()
            service_rows = connection.execute(
                "SELECT * FROM services WHERE active = 1 ORDER BY id"
            ).fetchall() if record_type is None else []
            records = [self._content_record(row) for row in content_rows]
            records.extend(
                {
                    "record_type": "service",
                    "record_id": row["id"],
                    "title": row["name"],
                    "category": row["category"],
                    "details": row["details"] or row["description"],
                    "requirements": row["requirements"],
                    "status": "Published",
                    "keywords": [],
                    "media": [],
                }
                for row in service_rows
            )
            return records

    def list_recent_announcements(self, limit=5):
        with closing(self.connect()) as connection:
            rows = connection.execute(
                """SELECT * FROM content_records
                   WHERE record_type = 'announcement' AND status = 'Published'
                     AND is_sample = 0
                   ORDER BY record_id DESC LIMIT ?""",
                (limit,),
            ).fetchall()
            return [self._content_record(row) for row in rows]

    def list_upcoming_events(self, today_iso, limit=10):
        with closing(self.connect()) as connection:
            rows = connection.execute(
                """SELECT * FROM content_records
                   WHERE record_type = 'event' AND status = 'Published'
                     AND is_sample = 0 AND event_date >= ?
                   ORDER BY event_date, event_time, record_id LIMIT ?""",
                (today_iso, limit),
            ).fetchall()
            return [self._content_record(row) for row in rows]

    def get_active_record(self, record_type, record_id):
        if record_type == "service":
            records = self.list_active_records("service")
            return next((record for record in records
                         if record["record_id"] == record_id), None)
        with closing(self.connect()) as connection:
            row = connection.execute(
                """SELECT * FROM content_records
                   WHERE record_type = ? AND record_id = ? AND status = 'Published'
                     AND is_sample = 0""",
                (record_type, record_id),
            ).fetchone()
            return self._content_record(row) if row else None

    def set_chat_record(self, session_id, record_type, record_id):
        with closing(self.connect()) as connection:
            with connection:
                cutoff = (
                    datetime.now(timezone.utc) - timedelta(hours=2)
                ).isoformat(timespec="seconds")
                connection.execute(
                    "DELETE FROM chat_context WHERE updated_at < ?", (cutoff,)
                )
                connection.execute(
                    """INSERT INTO chat_context (session_id, record_type, record_id, updated_at)
                       VALUES (?, ?, ?, ?)
                       ON CONFLICT(session_id) DO UPDATE SET
                         record_type = excluded.record_type,
                         record_id = excluded.record_id,
                         updated_at = excluded.updated_at""",
                    (
                        session_id, record_type, record_id,
                        datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    ),
                )

    def get_chat_record(self, session_id):
        with closing(self.connect()) as connection:
            cutoff = (
                datetime.now(timezone.utc) - timedelta(hours=2)
            ).isoformat(timespec="seconds")
            with connection:
                connection.execute(
                    "DELETE FROM chat_context WHERE updated_at < ?", (cutoff,)
                )
                row = connection.execute(
                    "SELECT record_type, record_id FROM chat_context WHERE session_id = ?",
                    (session_id,),
                ).fetchone()
        if not row:
            return None
        return self.get_active_record(row["record_type"], row["record_id"])

    @staticmethod
    def normalize_username(username):
        return str(username or "").strip().casefold()

    @staticmethod
    def utc_now():
        return datetime.now(timezone.utc).isoformat(timespec="seconds")

    def list_admins(self):
        with closing(self.connect()) as connection:
            rows = connection.execute(
                """SELECT admin_id, full_name, username, is_active,
                          must_change_password, created_at, last_login
                   FROM admin_users ORDER BY full_name COLLATE NOCASE, username"""
            ).fetchall()
        return [dict(row) for row in rows]

    def get_admin_by_id(self, admin_id):
        with closing(self.connect()) as connection:
            row = connection.execute(
                """SELECT admin_id, full_name, username, password_hash, is_active,
                          must_change_password, created_by, created_at,
                          updated_at, last_login, session_version
                   FROM admin_users WHERE admin_id = ?""",
                (admin_id,),
            ).fetchone()
        return dict(row) if row else None

    def get_admin_by_username(self, username):
        with closing(self.connect()) as connection:
            row = connection.execute(
                """SELECT admin_id, full_name, username, password_hash, is_active,
                          must_change_password, created_by, created_at,
                          updated_at, last_login, session_version
                   FROM admin_users WHERE username = ?""",
                (self.normalize_username(username),),
            ).fetchone()
        return dict(row) if row else None

    def count_admins(self):
        with closing(self.connect()) as connection:
            row = connection.execute(
                """SELECT COUNT(*) AS total,
                          SUM(CASE WHEN is_active = 1 THEN 1 ELSE 0 END) AS active,
                          SUM(CASE WHEN is_active = 0 THEN 1 ELSE 0 END) AS inactive
                   FROM admin_users"""
            ).fetchone()
        return dict(row)

    def create_admin(self, full_name, username, password_hash, created_by):
        normalized = self.normalize_username(username)
        now = self.utc_now()
        with closing(self.connect()) as connection:
            with connection:
                cursor = connection.execute(
                    """INSERT INTO admin_users
                       (full_name, username, password_hash, is_active,
                        must_change_password, created_by, created_at,
                        updated_at, last_login, session_version)
                       VALUES (?, ?, ?, 1, 1, ?, ?, ?, NULL, 1)""",
                    (str(full_name).strip(), normalized, password_hash,
                     created_by, now, now),
                )
                admin_id = cursor.lastrowid
        return admin_id

    def create_initial_admins(self, accounts):
        now = self.utc_now()
        created_ids = []
        with closing(self.connect()) as connection:
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                total = connection.execute(
                    "SELECT COUNT(*) FROM admin_users"
                ).fetchone()[0]
                if total:
                    raise ValueError(
                        "Developer setup refused: administrator accounts already exist."
                    )
                for full_name, username, password_hash in accounts:
                    cursor = connection.execute(
                        """INSERT INTO admin_users
                           (full_name, username, password_hash, is_active,
                            must_change_password, created_by, created_at,
                            updated_at, last_login, session_version)
                           VALUES (?, ?, ?, 1, 1, NULL, ?, ?, NULL, 1)""",
                        (str(full_name).strip(), self.normalize_username(username),
                         password_hash, now, now),
                    )
                    admin_id = cursor.lastrowid
                    created_ids.append(admin_id)
                    connection.execute(
                        """INSERT INTO audit_logs
                           (admin_id, action, entity_type, entity_id, description, created_at)
                           VALUES (?, ?, ?, ?, ?, ?)""",
                        (admin_id, "administrator.initial_setup", "administrator",
                         str(admin_id), "Initial local developer administrator account created.",
                         now),
                    )
        return created_ids

    def update_admin(self, admin_id, full_name, username):
        normalized = self.normalize_username(username)
        now = self.utc_now()
        with closing(self.connect()) as connection:
            with connection:
                connection.execute(
                    """UPDATE admin_users
                       SET full_name = ?, username = ?, updated_at = ?
                       WHERE admin_id = ?""",
                    (str(full_name).strip(), normalized, now, admin_id),
                )

    def change_admin_password(self, admin_id, password_hash, require_change=False):
        now = self.utc_now()
        with closing(self.connect()) as connection:
            with connection:
                connection.execute(
                    """UPDATE admin_users
                       SET password_hash = ?, must_change_password = ?,
                           session_version = session_version + 1, updated_at = ?
                       WHERE admin_id = ?""",
                    (password_hash, 1 if require_change else 0, now, admin_id),
                )

    def reset_admin_password(self, admin_id, password_hash):
        self.change_admin_password(admin_id, password_hash, require_change=True)

    def set_admin_active(self, admin_id, is_active):
        now = self.utc_now()
        with closing(self.connect()) as connection:
            with connection:
                connection.execute(
                    """UPDATE admin_users
                       SET is_active = ?, session_version = session_version + 1,
                           updated_at = ?
                       WHERE admin_id = ?""",
                    (1 if is_active else 0, now, admin_id),
                )

    def set_admin_active_safely(self, admin_id, is_active, actor_id):
        now = self.utc_now()
        with closing(self.connect()) as connection:
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                target = connection.execute(
                    "SELECT is_active FROM admin_users WHERE admin_id = ?",
                    (admin_id,),
                ).fetchone()
                if not target:
                    raise LookupError("Administrator account not found.")
                if not is_active:
                    if admin_id == actor_id:
                        raise ValueError("You cannot deactivate your own account.")
                    active_count = connection.execute(
                        "SELECT COUNT(*) FROM admin_users WHERE is_active = 1"
                    ).fetchone()[0]
                    if target["is_active"] == 1 and active_count <= 1:
                        raise ValueError("At least one administrator account must remain active.")
                    if target["is_active"] == 0:
                        raise ValueError("The administrator account is already inactive.")
                connection.execute(
                    """UPDATE admin_users
                       SET is_active = ?, session_version = session_version + 1,
                           updated_at = ?
                       WHERE admin_id = ?""",
                    (1 if is_active else 0, now, admin_id),
                )

    def record_admin_login(self, admin_id):
        now = self.utc_now()
        with closing(self.connect()) as connection:
            with connection:
                connection.execute(
                    "UPDATE admin_users SET last_login = ?, updated_at = ? WHERE admin_id = ?",
                    (now, now, admin_id),
                )

    def add_audit_log(self, admin_id, action, entity_type="", entity_id="", description=""):
        with closing(self.connect()) as connection:
            with connection:
                connection.execute(
                    """INSERT INTO audit_logs
                       (admin_id, action, entity_type, entity_id, description, created_at)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (admin_id, action, str(entity_type), str(entity_id),
                     str(description), self.utc_now()),
                )

    def list_audit_logs(self, search="", date_from="", date_to="", admin_id=None,
                        limit=50, offset=0):
        clauses = []
        values = []
        if search:
            clauses.append(
                "(a.action LIKE ? OR a.entity_type LIKE ? OR a.entity_id LIKE ? "
                "OR a.description LIKE ?)"
            )
            term = f"%{search}%"
            values.extend([term, term, term, term])
        if date_from:
            clauses.append("a.created_at >= ?")
            values.append(date_from)
        if date_to:
            clauses.append("a.created_at < ?")
            values.append(date_to)
        if admin_id:
            clauses.append("a.admin_id = ?")
            values.append(admin_id)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = """SELECT a.log_id, a.admin_id, a.action, a.entity_type,
                        a.entity_id, a.description, a.created_at,
                        u.full_name AS admin_name, u.username AS admin_username
                 FROM audit_logs a
                 LEFT JOIN admin_users u ON u.admin_id = a.admin_id
                 """ + where + """
                 ORDER BY a.created_at DESC, a.log_id DESC
                 LIMIT ? OFFSET ?"""
        values.extend([limit, offset])
        with closing(self.connect()) as connection:
            rows = connection.execute(sql, values).fetchall()
            count_row = connection.execute(
                "SELECT COUNT(*) AS total FROM audit_logs a " + where,
                values[:-2],
            ).fetchone()
        return [dict(row) for row in rows], count_row["total"]
