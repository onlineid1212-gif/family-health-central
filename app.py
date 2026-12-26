"""Family Health Central - Flask + SQLite backend for ZimaOS.

Auth: session cookie + werkzeug password hashing. Admin sees everything;
a member login sees only its own member profile plus family pets.
Telegram reminders run in background threads (disable with
FHC_DISABLE_THREADS=1, used by tests).
"""

import calendar
import csv
import io
import json
import os
import re
import secrets
import sqlite3
import subprocess
import threading
import time
import urllib.error
import urllib.request
import zipfile
from datetime import date, datetime, timedelta
from pathlib import Path

from flask import (Flask, g, jsonify, request, send_file,
                   send_from_directory, session)
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None

from lab_params import LAB_PARAMS, PARAMS_BY_KEY
from seed_catalog import CATALOG as SEED_CATALOG
from seed_catalog import CATEGORIES

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("DATA_DIR") or (BASE_DIR / "data"))
DB_PATH = DATA_DIR / "family_health.db"
UPLOADS_DIR = DATA_DIR / "uploads"
REPORTS_DIR = UPLOADS_DIR / "reports"
DOCUMENTS_DIR = UPLOADS_DIR / "documents"
TMP_DIR = DATA_DIR / "tmp"
BACKUPS_DIR = DATA_DIR / "backups"
PORT = int(os.environ.get("PORT", "8090"))
TZ_NAME = os.environ.get("TZ", "Asia/Kolkata")
ALLOWED_EXT = {"pdf", "jpg", "jpeg", "png", "webp"}
MAX_UPLOAD = 25 * 1024 * 1024
SLOTS = ["morning", "afternoon", "evening", "night"]
DEFAULT_SLOT_TIMES = {"morning": "08:00", "afternoon": "13:00",
                      "evening": "19:00", "night": "21:30"}

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = MAX_UPLOAD
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=7)
app.config["SESSION_COOKIE_SECURE"] = False  # per-request, see below


from flask.sessions import SecureCookieSessionInterface


class _SecureAwareSessionInterface(SecureCookieSessionInterface):
    """Secure cookie only when actually on HTTPS (direct or proxied),
    so plain-HTTP LAN login keeps working."""

    def get_cookie_secure(self, app):
        forwarded = request.headers.get("X-Forwarded-Proto", "")
        return bool(request.is_secure
                    or forwarded.split(",")[0].strip() == "https")


app.session_interface = _SecureAwareSessionInterface()


def tz():
    if ZoneInfo is not None:
        try:
            return ZoneInfo(TZ_NAME)
        except Exception:
            pass
    return None


def now_local():
    z = tz()
    return datetime.now(z) if z else datetime.now()


def today_local():
    return now_local().date()


def now_iso():
    return now_local().strftime("%Y-%m-%d %H:%M:%S")


# --------------------------------------------------------------------------
# Database
# --------------------------------------------------------------------------

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL,
  password_hash TEXT NOT NULL, role TEXT NOT NULL DEFAULT 'member',
  member_id INTEGER, active INTEGER DEFAULT 1,
  session_version INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS members(
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, dob TEXT, sex TEXT,
  blood_group TEXT, allergies TEXT, conditions TEXT, emergency_contact TEXT,
  archived INTEGER DEFAULT 0, telegram_chat_id TEXT,
  telegram_connect_code TEXT, telegram_connect_code_expires INTEGER,
  created_at TEXT);
CREATE TABLE IF NOT EXISTS pets(
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, species TEXT, breed TEXT,
  sex TEXT, dob TEXT, weight REAL, colour TEXT, microchip TEXT,
  neutered INTEGER DEFAULT 0, allergies TEXT, conditions TEXT, food TEXT,
  vet_name TEXT, vet_phone TEXT, emergency_vet TEXT,
  archived INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS reports(
  id INTEGER PRIMARY KEY, member_id INTEGER NOT NULL, report_date TEXT,
  lab_name TEXT, source_type TEXT, file_path TEXT, original_name TEXT,
  created_at TEXT, edited_at TEXT);
CREATE TABLE IF NOT EXISTS lab_values(
  id INTEGER PRIMARY KEY, report_id INTEGER NOT NULL, parameter TEXT,
  display_name TEXT, value REAL, value_text TEXT, unit TEXT,
  ref_low REAL, ref_high REAL, flag TEXT, confidence TEXT,
  result_type TEXT DEFAULT 'numeric');
CREATE TABLE IF NOT EXISTS custom_parameters(
  id INTEGER PRIMARY KEY, key TEXT UNIQUE NOT NULL, display TEXT NOT NULL,
  unit TEXT, ref_low REAL, ref_high REAL,
  result_type TEXT DEFAULT 'numeric', normal_text TEXT,
  created_by INTEGER, created_at TEXT);
CREATE TABLE IF NOT EXISTS parameter_aliases(
  id INTEGER PRIMARY KEY, alias_norm TEXT UNIQUE NOT NULL,
  alias_text TEXT, parameter_key TEXT NOT NULL,
  created_by INTEGER, created_at TEXT);
CREATE TABLE IF NOT EXISTS vitals(
  id INTEGER PRIMARY KEY, member_id INTEGER NOT NULL, type TEXT,
  bp_sys REAL, bp_dia REAL, pulse REAL, sugar REAL, sugar_type TEXT,
  weight REAL, spo2 REAL, temp REAL, note TEXT, recorded_at TEXT);
CREATE TABLE IF NOT EXISTS medicine_catalog(
  id INTEGER PRIMARY KEY, brand TEXT, generic TEXT, strength TEXT,
  form TEXT, category TEXT, custom INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS medicines(
  id INTEGER PRIMARY KEY, member_id INTEGER NOT NULL, catalog_id INTEGER,
  name TEXT, generic TEXT, strength TEXT, form TEXT, qty_per_dose REAL,
  timings TEXT, food TEXT, doctor TEXT, start_date TEXT, stop_date TEXT,
  stock REAL DEFAULT 0, reminder_on INTEGER DEFAULT 1,
  active INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS documents(
  id INTEGER PRIMARY KEY, member_id INTEGER, pet_id INTEGER,
  doc_type TEXT, title TEXT, file_path TEXT, original_name TEXT,
  doc_date TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS doctor_visits(
  id INTEGER PRIMARY KEY, member_id INTEGER NOT NULL, visit_date TEXT,
  doctor TEXT, speciality TEXT, problem TEXT, advice TEXT,
  next_visit TEXT, document_id INTEGER, cost REAL);
CREATE TABLE IF NOT EXISTS test_dues(
  id INTEGER PRIMARY KEY, member_id INTEGER NOT NULL, test_name TEXT,
  interval_months INTEGER, last_done TEXT, next_due TEXT,
  active INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS pet_logs(
  id INTEGER PRIMARY KEY, pet_id INTEGER NOT NULL, log_type TEXT,
  title TEXT, log_date TEXT, next_due TEXT, details TEXT,
  document_id INTEGER);
CREATE TABLE IF NOT EXISTS custom_reminders(
  id INTEGER PRIMARY KEY, member_id INTEGER, pet_id INTEGER, title TEXT,
  remind_at TEXT, repeat TEXT DEFAULT 'none', active INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS dose_logs(
  id INTEGER PRIMARY KEY, medicine_id INTEGER NOT NULL,
  member_id INTEGER NOT NULL, slot TEXT, dose_date TEXT, action TEXT,
  snoozed_until TEXT, created_at TEXT,
  UNIQUE(medicine_id, slot, dose_date));
CREATE TABLE IF NOT EXISTS vaccinations(
  id INTEGER PRIMARY KEY, member_id INTEGER NOT NULL,
  vaccine_name TEXT NOT NULL, dose_label TEXT, date_given TEXT NOT NULL,
  next_due_date TEXT, hospital TEXT, batch_no TEXT, notes TEXT,
  document_id INTEGER, created_at TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS reminder_settings(
  member_id INTEGER PRIMARY KEY, morning TEXT, afternoon TEXT,
  evening TEXT, night TEXT, quiet_start TEXT, quiet_end TEXT,
  remind_admin INTEGER DEFAULT 0, missed_copy_admin INTEGER DEFAULT 0,
  bp_sugar_reminder INTEGER DEFAULT 0, bp_sugar_time TEXT);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS login_attempts(
  ip TEXT NOT NULL, username TEXT NOT NULL, failures INTEGER DEFAULT 0,
  locked_until INTEGER DEFAULT 0, updated_at INTEGER DEFAULT 0,
  PRIMARY KEY(ip, username));
CREATE TABLE IF NOT EXISTS tmp_uploads(
  token TEXT PRIMARY KEY, user_id INTEGER NOT NULL,
  member_id INTEGER NOT NULL, filename TEXT, created_at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS telegram_code_attempts(
  chat_id TEXT PRIMARY KEY, failures INTEGER DEFAULT 0,
  window_start INTEGER DEFAULT 0);
"""


def connect():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def get_db():
    if "db" not in g:
        g.db = connect()
    return g.db


@app.teardown_appcontext
def close_db(_exc):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db():
    for d in (DATA_DIR, UPLOADS_DIR, REPORTS_DIR, DOCUMENTS_DIR, TMP_DIR,
              BACKUPS_DIR):
        d.mkdir(parents=True, exist_ok=True)
    conn = connect()
    try:
        conn.executescript(SCHEMA)
        # Migration for databases created before edited_at existed.
        cols = [r[1] for r in conn.execute("PRAGMA table_info(reports)")]
        if "edited_at" not in cols:
            conn.execute("ALTER TABLE reports ADD COLUMN edited_at TEXT")
        lv_cols = [r[1] for r in conn.execute(
            "PRAGMA table_info(lab_values)")]
        if "value_text" not in lv_cols:
            conn.execute(
                "ALTER TABLE lab_values ADD COLUMN value_text TEXT")
        if "result_type" not in lv_cols:
            conn.execute(
                "ALTER TABLE lab_values ADD COLUMN result_type TEXT"
                " DEFAULT 'numeric'")
        user_cols = [r[1] for r in conn.execute("PRAGMA table_info(users)")]
        if "active" not in user_cols:
            conn.execute(
                "ALTER TABLE users ADD COLUMN active INTEGER DEFAULT 1")
        conn.execute("UPDATE users SET active=1 WHERE active IS NULL")
        if "session_version" not in user_cols:
            conn.execute(
                "ALTER TABLE users ADD COLUMN session_version"
                " INTEGER DEFAULT 1")
        conn.execute(
            "UPDATE users SET session_version=1"
            " WHERE session_version IS NULL")
        member_cols = [r[1] for r in conn.execute(
            "PRAGMA table_info(members)")]
        if "telegram_connect_code_expires" not in member_cols:
            conn.execute(
                "ALTER TABLE members ADD COLUMN"
                " telegram_connect_code_expires INTEGER")
        visit_cols = [r[1] for r in conn.execute(
            "PRAGMA table_info(doctor_visits)")]
        if "cost" not in visit_cols:
            conn.execute("ALTER TABLE doctor_visits ADD COLUMN cost REAL")
        conn.execute(
            "UPDATE lab_values SET result_type='text'"
            " WHERE value IS NULL AND value_text IS NOT NULL"
            " AND TRIM(value_text)<>''")
        count = conn.execute(
            "SELECT COUNT(*) FROM medicine_catalog").fetchone()[0]
        if count == 0:
            conn.executemany(
                "INSERT INTO medicine_catalog"
                "(brand,generic,strength,form,category,custom)"
                " VALUES(?,?,?,?,?,0)",
                [(c["brand"], c["generic"], c["strength"], c["form"],
                  c["category"]) for c in SEED_CATALOG])
        conn.commit()
    finally:
        conn.close()


def setting_get(key, default=None, conn=None):
    own = conn is None
    conn = conn or connect()
    try:
        row = conn.execute("SELECT value FROM settings WHERE key=?",
                           (key,)).fetchone()
        return row[0] if row else default
    finally:
        if own:
            conn.close()


def setting_set(key, value, conn=None):
    own = conn is None
    conn = conn or connect()
    try:
        conn.execute(
            "INSERT INTO settings(key,value) VALUES(?,?)"
            " ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value))
        conn.commit()
    finally:
        if own:
            conn.close()


def setting_delete(key, conn=None):
    own = conn is None
    conn = conn or connect()
    try:
        conn.execute("DELETE FROM settings WHERE key=?", (key,))
        conn.commit()
    finally:
        if own:
            conn.close()


init_db()

_secret = os.environ.get("SECRET_KEY", "").strip()
if not _secret or _secret == "change-me-long-random":
    _secret = setting_get("secret_key")
    if not _secret:
        _secret = secrets.token_hex(32)
        setting_set("secret_key", _secret)
app.secret_key = _secret


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------

def rows_to_dicts(rows):
    return [dict(r) for r in rows]


def body():
    return request.get_json(silent=True) or {}


def err(message, status=400):
    return jsonify({"error": message}), status


def to_float(v, default=None):
    if v is None or v == "":
        return default
    try:
        return float(str(v).replace(",", ""))
    except (TypeError, ValueError):
        return default


def to_int(v, default=None):
    f = to_float(v)
    return int(f) if f is not None else default


def truthy(v, default=0):
    if v is None:
        return default
    if isinstance(v, bool):
        return 1 if v else 0
    if isinstance(v, (int, float)):
        return 1 if v else 0
    return 1 if str(v).strip().lower() in ("1", "true", "yes", "on") else 0


def parse_date(s):
    if not s:
        return None
    s = str(s).strip()[:10]
    try:
        return date.fromisoformat(s)
    except ValueError:
        return None


def add_months(d, months):
    month = d.month - 1 + int(months)
    year = d.year + month // 12
    month = month % 12 + 1
    day = min(d.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def current_user(conn=None):
    uid = session.get("user_id")
    if not uid:
        return None
    conn = conn or get_db()
    row = conn.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
    if not row or not row["active"]:
        return None
    # Password change / login disable bumps session_version, revoking
    # every existing session. Pre-upgrade sessions have no version and
    # are accepted only while the user is still on version 1.
    version = row["session_version"] or 1
    if session.get("session_version", 1) != version:
        return None
    if row["member_id"] is not None:
        member = conn.execute(
            "SELECT archived FROM members WHERE id=?",
            (row["member_id"],)).fetchone()
        if not member or member["archived"]:
            return None
    return dict(row)


def public_user(u):
    if not u:
        return None
    return {"id": u["id"], "username": u["username"], "role": u["role"],
            "member_id": u["member_id"],
            "active": bool(u.get("active", 1))}


def is_admin(u):
    return bool(u) and u["role"] == "admin"


def can_access_member(u, member_id):
    if not u:
        return False
    if is_admin(u):
        return True
    return u["member_id"] is not None and int(u["member_id"]) == int(member_id)


def require_user():
    """Return (user, error_response)."""
    u = current_user()
    if not u:
        return None, err("Login required", 401)
    return u, None


def require_member_access(member_id):
    u, e = require_user()
    if e:
        return None, e
    if member_id is None:
        return None, err("member_id required", 400)
    if not can_access_member(u, member_id):
        return None, err("Forbidden", 403)
    return u, None


def require_admin():
    u, e = require_user()
    if e:
        return None, e
    if not is_admin(u):
        return None, err("Admin only", 403)
    return u, None


def visible_member_ids(conn, u):
    if is_admin(u):
        return [r[0] for r in conn.execute(
            "SELECT id FROM members WHERE COALESCE(archived,0)=0")]
    return [u["member_id"]] if u["member_id"] else []


def member_obj(conn, row):
    m = dict(row)
    m.pop("telegram_chat_id", None)
    m.pop("telegram_connect_code", None)
    m.pop("telegram_connect_code_expires", None)
    m["telegram_connected"] = bool(row["telegram_chat_id"])
    urow = conn.execute(
        "SELECT username, active FROM users WHERE member_id=?",
        (m["id"],)).fetchone()
    m["username"] = urow[0] if urow else None
    m["has_login"] = bool(urow)
    m["login_active"] = bool(urow[1]) if urow else None
    m["archived"] = bool(m.get("archived"))
    return m


def pet_obj(row):
    p = dict(row)
    p["archived"] = bool(p.get("archived"))
    p["neutered"] = bool(p.get("neutered"))
    return p


def medicine_obj(row):
    m = dict(row)
    try:
        m["timings"] = json.loads(m.get("timings") or "[]")
    except (ValueError, TypeError):
        m["timings"] = []
    m["reminder_on"] = bool(m.get("reminder_on"))
    m["active"] = bool(m.get("active"))
    return m


def normalize_timings(v):
    if v is None:
        return []
    if isinstance(v, str):
        try:
            v = json.loads(v)
        except ValueError:
            v = [t.strip() for t in v.split(",") if t.strip()]
    out = []
    for t in v or []:
        t = str(t).strip().lower()
        if t and t not in out:
            out.append(t)
    return out


def reminder_settings_obj(conn, member_id):
    row = conn.execute("SELECT * FROM reminder_settings WHERE member_id=?",
                       (member_id,)).fetchone()
    s = dict(row) if row else {"member_id": member_id}
    for slot in SLOTS:
        s[slot] = s.get(slot) or DEFAULT_SLOT_TIMES[slot]
    s.setdefault("quiet_start", None)
    s.setdefault("quiet_end", None)
    for k in ("remind_admin", "missed_copy_admin", "bp_sugar_reminder"):
        s[k] = bool(s.get(k))
    s["bp_sugar_time"] = s.get("bp_sugar_time") or "08:00"
    s["dose_times"] = {slot: s[slot] for slot in SLOTS}
    s["missed_to_admin"] = s["missed_copy_admin"]
    s["enabled"] = True
    s["test_due"] = True
    return s


def slot_time(conn, member_id, slot):
    if re.fullmatch(r"\d{1,2}:\d{2}", slot or ""):
        h, m = slot.split(":")
        return "%02d:%s" % (int(h), m)
    return reminder_settings_obj(conn, member_id).get(
        slot, DEFAULT_SLOT_TIMES.get(slot, "08:00"))


def allowed_file(filename):
    return ("." in filename
            and filename.rsplit(".", 1)[1].lower() in ALLOWED_EXT)


def valid_file_content(file_storage, ext=None):
    """Magic-byte check: content must match the claimed extension.

    Extension alone is attacker-controlled; a renamed executable/script
    must never reach the parsers or stored documents. CSV is text, so it
    is checked for NUL/binary content instead. Stream is rewound.
    """
    name = file_storage.filename or ""
    ext = (ext or (name.rsplit(".", 1)[1] if "." in name else "")).lower()
    try:
        head = file_storage.stream.read(8192)
        file_storage.stream.seek(0)
    except Exception:
        return False
    if not head:
        return False
    if ext == "pdf":
        return head.startswith(b"%PDF-")
    if ext == "png":
        return head.startswith(b"\x89PNG\r\n\x1a\n")
    if ext in ("jpg", "jpeg"):
        return head.startswith(b"\xff\xd8\xff")
    if ext == "webp":
        return len(head) >= 12 and head[:4] == b"RIFF" \
            and head[8:12] == b"WEBP"
    if ext == "xlsx":
        return head.startswith((b"PK\x03\x04", b"PK\x05\x06",
                                b"PK\x07\x08"))
    if ext == "csv":
        if b"\x00" in head:
            return False
        try:
            head.decode("utf-8")
        except UnicodeDecodeError:
            try:
                head.decode("cp1252")
            except UnicodeDecodeError:
                return False
        return not head.startswith((b"%PDF-", b"PK\x03\x04",
                                    b"\x89PNG", b"\xff\xd8\xff"))
    return False


def valid_spreadsheet_content(data, ext):
    """Magic-byte check for in-memory Excel/CSV uploads."""
    if ext == "xlsx":
        return data.startswith((b"PK\x03\x04", b"PK\x05\x06",
                                b"PK\x07\x08"))
    if ext == "csv":
        head = data[:8192]
        if not head or b"\x00" in head:
            return False
        return not head.startswith((b"%PDF-", b"PK\x03\x04",
                                    b"\x89PNG", b"\xff\xd8\xff"))
    return False


def save_upload(file_storage, dest_dir):
    original = secure_filename(file_storage.filename or "file")
    ext = original.rsplit(".", 1)[1].lower() if "." in original else "bin"
    stored = "%s.%s" % (secrets.token_hex(16), ext)
    file_storage.save(str(dest_dir / stored))
    return stored, original


def register_tmp_upload(conn, token, user_id, member_id, filename):
    conn.execute(
        "INSERT OR REPLACE INTO tmp_uploads(token,user_id,member_id,"
        "filename,created_at) VALUES(?,?,?,?,?)",
        (token, user_id, member_id, filename, int(time.time())))
    conn.commit()


def claim_tmp_upload(conn, token, user, member_id):
    """Return (path, error_response). Token is bound to the uploading
    user + member; another user (even admin) cannot claim it, and it
    expires after 1 hour."""
    if not re.fullmatch(r"[0-9a-f]{32}", token or ""):
        return None, err("Invalid temp_token")
    row = conn.execute("SELECT * FROM tmp_uploads WHERE token=?",
                       (token,)).fetchone()
    if not row:
        return None, err("Uploaded file expired, please upload again", 410)
    if row["user_id"] != user["id"] or row["member_id"] != member_id:
        return None, err("This upload belongs to another user", 403)
    if int(time.time()) - row["created_at"] > 3600:
        conn.execute("DELETE FROM tmp_uploads WHERE token=?", (token,))
        conn.commit()
        for stale in TMP_DIR.glob(token + "_*"):
            try:
                stale.unlink()
            except OSError:
                pass
        return None, err("Uploaded file expired, please upload again", 410)
    matches = sorted(TMP_DIR.glob(token + "_*"))
    if not matches:
        conn.execute("DELETE FROM tmp_uploads WHERE token=?", (token,))
        conn.commit()
        return None, err("Uploaded file expired, please upload again", 410)
    return matches[0], None


def finish_tmp_upload(conn, token):
    conn.execute("DELETE FROM tmp_uploads WHERE token=?", (token,))
    conn.commit()


def cleanup_tmp_uploads(max_age_seconds=3600):
    """Delete expired temp uploads (DB-bound and orphan files)."""
    cutoff = int(time.time()) - max_age_seconds
    removed = 0
    try:
        conn = connect()
        try:
            stale = [r[0] for r in conn.execute(
                "SELECT token FROM tmp_uploads WHERE created_at<?",
                (cutoff,))]
            for token in stale:
                for path in TMP_DIR.glob(token + "_*"):
                    try:
                        path.unlink()
                        removed += 1
                    except OSError:
                        pass
            conn.execute("DELETE FROM tmp_uploads WHERE created_at<?",
                         (cutoff,))
            conn.commit()
        finally:
            conn.close()
    except Exception:
        pass
    try:
        for path in TMP_DIR.iterdir():
            if path.is_file() and path.stat().st_mtime < cutoff:
                try:
                    path.unlink()
                    removed += 1
                except OSError:
                    pass
    except OSError:
        pass
    return removed


def safe_data_path(rel):
    """Resolve a stored relative path inside DATA_DIR, or None."""
    if not rel:
        return None
    p = (DATA_DIR / rel).resolve()
    if DATA_DIR.resolve() not in p.parents and p != DATA_DIR.resolve():
        return None
    return p


@app.errorhandler(413)
def too_large(_e):
    return err("File too large (max 25MB)", 413)


@app.errorhandler(404)
def not_found(_e):
    if request.path.startswith("/api/"):
        return err("Not found", 404)
    return _e


@app.errorhandler(405)
def method_not_allowed(_e):
    if request.path.startswith("/api/"):
        return err("Method not allowed", 405)
    return _e


@app.before_request
def csrf_origin_check():
    """Block cross-site state-changing requests.

    Browsers send Origin on POST/PUT/PATCH/DELETE; a mismatched Origin
    (or Referer, when no Origin) means another site is driving the
    logged-in browser. Requests with neither header (curl, tests, API
    clients) are allowed - they cannot be CSRF, having no ambient
    browser session to abuse beyond what the caller already holds.
    """
    if request.method not in ("POST", "PUT", "PATCH", "DELETE"):
        return None
    from urllib.parse import urlparse
    for header in ("Origin", "Referer"):
        value = request.headers.get(header)
        if value:
            host = urlparse(value).netloc
            if host and host != request.host:
                return err("Cross-site request blocked", 403)
            return None
    return None


@app.after_request
def security_headers(response):
    # Single-file UI uses inline <script>/<style>, hence 'unsafe-inline'
    # for those two only; everything else is same-origin or denied.
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; script-src 'self' 'unsafe-inline'; "
        "style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
        "connect-src 'self'; font-src 'self'; object-src 'none'; "
        "base-uri 'self'; form-action 'self'; frame-ancestors 'none'")
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "same-origin"
    response.headers["Permissions-Policy"] = (
        "camera=(), microphone=(), geolocation=()")
    return response


# --------------------------------------------------------------------------
# Lab report parsing
# --------------------------------------------------------------------------

def _build_alias_index(params, extra_aliases=None):
    """(alias_len, compiled pattern, param), longest alias first so that
    e.g. "HDL Cholesterol" wins over "Cholesterol" and "Free T3" over "T3".
    extra_aliases: {alias_text: parameter_key} learned from user corrections.
    """
    by_key = {p["key"]: p for p in params}
    index = []
    for param in params:
        for alias in param.get("aliases") or []:
            index.append((len(alias), re.compile(
                r"(?<![A-Za-z0-9])" + re.escape(alias)
                + r"(?![A-Za-z0-9])", re.IGNORECASE), param))
    for alias, key in (extra_aliases or {}).items():
        param = by_key.get(key)
        if param and alias:
            # Learned aliases get priority at equal length via +0.5 weight.
            index.append((len(alias) + 0.5, re.compile(
                r"(?<![A-Za-z0-9])" + re.escape(alias)
                + r"(?![A-Za-z0-9])", re.IGNORECASE), param))
    index.sort(key=lambda x: -x[0])
    return index


_ALIAS_INDEX = _build_alias_index(LAB_PARAMS)

_NUM_RE = re.compile(r"[-+]?\d{1,3}(?:,\d{3})+(?:\.\d+)?|[-+]?\d+(?:\.\d+)?")
_RANGE_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*[-–—]\s*(\d+(?:\.\d+)?)"
    r"|(?:<|≤|up\s*to)\s*(\d+(?:\.\d+)?)"
    r"|(?:>|≥)\s*(\d+(?:\.\d+)?)", re.IGNORECASE)
_UNIT_RE = re.compile(
    r"^\s*([A-Za-zµμ%][A-Za-zµμ0-9%./^]*)"
    r"(?:\s*(?:x\s*10\^?\d+|10\^?\d+))?")


def _flag_for(value, ref_low, ref_high):
    if value is None:
        return ""
    if ref_high is not None and value > ref_high:
        return "H"
    if ref_low is not None and value < ref_low:
        return "L"
    return ""


# --- Text results (Negative / Positive / Trace ...) ---
_TEXT_NORMAL = {
    "negative", "non reactive", "nonreactive", "not detected", "nil",
    "absent", "no growth", "clear", "pale yellow", "yellow", "straw",
    "straw coloured", "straw colored", "normal", "none", "not seen",
    "no organism seen", "sterile",
}
_TEXT_ABNORMAL = {
    "positive", "reactive", "present", "trace", "traces", "detected",
    "seen", "growth", "turbid", "cloudy", "red", "brown", "orange",
    "dark yellow", "amber", "hazy", "slightly turbid", "1+", "2+", "3+",
    "4+", "+", "++", "+++", "++++",
}
# Longest phrases first when scanning report text after a test name.
_TEXT_RESULT_PHRASES = sorted(
    _TEXT_NORMAL | _TEXT_ABNORMAL, key=len, reverse=True)


def _norm_text_result(value):
    return re.sub(r"[^a-z0-9+]+", " ",
                  str(value or "").strip().lower()).strip()


def _flag_for_text(value_text, normal_text=None):
    """'H' = abnormal wording, '' = normal/unknown (conservative)."""
    v = _norm_text_result(value_text)
    if not v:
        return ""
    if v in _TEXT_NORMAL:
        return ""
    if normal_text and v == _norm_text_result(normal_text):
        return ""
    if v in _TEXT_ABNORMAL:
        return "H"
    if re.fullmatch(r"[1-4]\+", v) or set(v) == {"+"}:
        return "H"
    return ""


def all_lab_params(conn=None):
    """Built-in parameters merged with DB custom parameters.

    Built-in wins on key conflict. Custom entries carry custom=True.
    """
    params = [dict(p) for p in LAB_PARAMS]
    if conn is not None:
        try:
            known = {p["key"] for p in params}
            for r in conn.execute(
                    "SELECT * FROM custom_parameters ORDER BY display"):
                if r["key"] in known:
                    continue
                params.append({
                    "key": r["key"], "display": r["display"],
                    "aliases": [r["display"]], "unit": r["unit"] or "",
                    "ref_low": r["ref_low"], "ref_high": r["ref_high"],
                    "plausible_max": None,
                    "type": r["result_type"] or "numeric",
                    "normal_text": r["normal_text"], "custom": True,
                })
        except Exception:
            pass
    return params


def learned_aliases(conn=None):
    """{alias_text: parameter_key} saved from user corrections."""
    if conn is None:
        return {}
    try:
        return {r["alias_text"]: r["parameter_key"] for r in conn.execute(
            "SELECT alias_text, parameter_key FROM parameter_aliases")
            if r["alias_text"]}
    except Exception:
        return {}


def learn_from_rows(conn, rows, user_id=None):
    """Remember alias mappings + custom parameter definitions from a save.

    Called on report create/edit/Excel import. Any authorized user saving
    their own (or, for admin, any) report can teach the system; definitions
    are family-wide, deletion is admin-only. Built-in keys are never
    redefined as custom.
    """
    builtin = {p["key"] for p in LAB_PARAMS}
    for r in rows or []:
        key = r.get("parameter")
        display = (r.get("display_name") or "").strip()
        if not key or not display:
            continue
        if key not in builtin:
            conn.execute(
                "INSERT INTO custom_parameters(key,display,unit,ref_low,"
                "ref_high,result_type,normal_text,created_by,created_at)"
                " VALUES(?,?,?,?,?,?,?,?,?)"
                " ON CONFLICT(key) DO UPDATE SET display=excluded.display,"
                " unit=excluded.unit, ref_low=excluded.ref_low,"
                " ref_high=excluded.ref_high,"
                " result_type=excluded.result_type",
                (key, display, r.get("unit"), r.get("ref_low"),
                 r.get("ref_high"), r.get("result_type") or "numeric",
                 r.get("normal_text"), user_id, now_iso()))
        original = (r.get("original_label") or "").strip()
        if original and _norm_name(original) not in (
                _norm_name(display), _norm_name(key.replace("_", " "))):
            # Don't learn an alias that is already a built-in alias for a
            # different parameter (would hijack correct parsing).
            existing = match_lab_param(original)
            if existing and existing["key"] != key:
                continue
            conn.execute(
                "INSERT INTO parameter_aliases(alias_norm,alias_text,"
                "parameter_key,created_by,created_at) VALUES(?,?,?,?,?)"
                " ON CONFLICT(alias_norm) DO UPDATE SET"
                " alias_text=excluded.alias_text,"
                " parameter_key=excluded.parameter_key",
                (_norm_name(original), original, key, user_id, now_iso()))


def parse_report_text(text, conn=None):
    """Parse lab report text into rows. First occurrence of a parameter wins.

    Numeric parameters extract value/unit/range; text parameters extract
    wording such as Negative/Positive/Trace. Learned aliases and custom
    parameters from the DB are honoured when conn is given.
    """
    rows = []
    seen = set()
    if not text:
        return rows
    params = all_lab_params(conn)
    index = (_ALIAS_INDEX if conn is None
             else _build_alias_index(params, learned_aliases(conn)))
    for line in text.splitlines():
        if not line.strip():
            continue
        consumed = []  # (start, end) spans already claimed on this line
        for _alen, pattern, param in index:
            if param["key"] in seen:
                continue
            m = pattern.search(line)
            if not m:
                continue
            if any(m.start() < end and m.end() > start
                   for start, end in consumed):
                continue
            rest = line[m.end():]
            if param.get("type") == "text":
                found = None
                low_rest = rest.lower()
                for phrase in _TEXT_RESULT_PHRASES:
                    pm = re.search(
                        r"(?<![A-Za-z0-9])" + re.escape(phrase).replace("\\ ", r"[-\s]+")
                        + r"(?![A-Za-z0-9])", low_rest)
                    if pm and pm.start() <= 40:
                        found = (pm.start(), phrase)
                        break
                if not found:
                    continue
                # Present the result title-cased as printed conventions go.
                value_text = found[1].title()
                if value_text.lower() == "no growth":
                    value_text = "No growth"
                rows.append({
                    "parameter": param["key"],
                    "display_name": param["display"],
                    "original_label": m.group(0),
                    "value": None,
                    "value_text": value_text,
                    "result_type": "text",
                    "normal_text": param.get("normal_text"),
                    "unit": "",
                    "ref_low": None,
                    "ref_high": None,
                    "flag": _flag_for_text(
                        value_text, param.get("normal_text")),
                    "confidence": "high",
                })
                seen.add(param["key"])
                consumed.append((m.start(), m.end()))
                continue
            # Skip leading separators / flag letters, then take first number.
            vm = _NUM_RE.search(rest)
            if not vm or vm.start() > 40:
                # Qualitative wording for a numeric parameter (e.g.
                # "Urine Protein Trace", "Urine Sugar Nil").
                low_rest = rest.lower()
                phrase_hit = None
                for phrase in _TEXT_RESULT_PHRASES:
                    pm = re.search(
                        r"(?<![A-Za-z0-9])" + re.escape(phrase).replace("\\ ", r"[-\s]+")
                        + r"(?![A-Za-z0-9])", low_rest)
                    if pm and pm.start() <= 25:
                        phrase_hit = phrase
                        break
                if phrase_hit and param["key"].startswith("urine_"):
                    value_text = phrase_hit.title()
                    rows.append({
                        "parameter": param["key"],
                        "display_name": param["display"],
                        "original_label": m.group(0),
                        "value": None,
                        "value_text": value_text,
                        "result_type": "text",
                        "normal_text": "Negative",
                        "unit": "",
                        "ref_low": None,
                        "ref_high": None,
                        "flag": _flag_for_text(value_text, "Negative"),
                        "confidence": "medium",
                    })
                    seen.add(param["key"])
                    consumed.append((m.start(), m.end()))
                continue
            try:
                value = float(vm.group(0).replace(",", ""))
            except ValueError:
                continue
            after = rest[vm.end():]
            unit = param["unit"]
            um = _UNIT_RE.match(after)
            if um and um.group(1).lower() not in (
                    "h", "l", "high", "low", "normal"):
                unit = um.group(1)
            ref_low = ref_high = None
            confidence = "medium"
            rm = _RANGE_RE.search(after)
            if rm:
                if rm.group(1) is not None:
                    ref_low, ref_high = float(rm.group(1)), float(rm.group(2))
                elif rm.group(3) is not None:
                    ref_high = float(rm.group(3))
                elif rm.group(4) is not None:
                    ref_low = float(rm.group(4))
                confidence = "high"
            else:
                ref_low, ref_high = param["ref_low"], param["ref_high"]
            plausible_max = param.get("plausible_max")
            if value <= 0 or (plausible_max and value > plausible_max):
                confidence = "low"
            rows.append({
                "parameter": param["key"],
                "display_name": param["display"],
                "original_label": m.group(0),
                "value": value,
                "value_text": None,
                "result_type": "numeric",
                "unit": unit,
                "ref_low": ref_low,
                "ref_high": ref_high,
                "flag": _flag_for(value, ref_low, ref_high),
                "confidence": confidence,
            })
            seen.add(param["key"])
            consumed.append((m.start(), m.end()))
    return rows

_MONTHS = {m.lower(): i for i, m in enumerate(calendar.month_abbr) if m}
_MONTHS.update({m.lower(): i for i, m in enumerate(calendar.month_name) if m})


def extract_report_date(text):
    if not text:
        return None
    patterns = [
        r"(\d{1,2})[/\-.](\d{1,2})[/\-.](\d{4})",          # dd/mm/yyyy
        r"(\d{4})[/\-.](\d{1,2})[/\-.](\d{1,2})",          # yyyy-mm-dd
        r"(\d{1,2})[\s\-]([A-Za-z]{3,9})[\s\-,]+(\d{4})",  # dd-Mon-yyyy
        r"([A-Za-z]{3,9})\s+(\d{1,2}),?\s+(\d{4})",         # Mon dd, yyyy
    ]
    labelled = []
    plain = []
    for line in text.splitlines():
        target = labelled if re.search(
            r"(report|collection|collected|sample|test|date)",
            line, re.IGNORECASE) else plain
        target.append(line)
    for lines in (labelled, plain):
        for line in lines:
            for i, pat in enumerate(patterns):
                m = re.search(pat, line)
                if not m:
                    continue
                try:
                    if i == 0:
                        d = date(int(m.group(3)), int(m.group(2)),
                                 int(m.group(1)))
                    elif i == 1:
                        d = date(int(m.group(1)), int(m.group(2)),
                                 int(m.group(3)))
                    elif i == 2:
                        mon = _MONTHS.get(m.group(2).lower()[:3])
                        if not mon:
                            continue
                        d = date(int(m.group(3)), mon, int(m.group(1)))
                    else:
                        mon = _MONTHS.get(m.group(1).lower()[:3])
                        if not mon:
                            continue
                        d = date(int(m.group(3)), mon, int(m.group(2)))
                except ValueError:
                    continue
                if 2000 <= d.year <= today_local().year + 1:
                    return d.isoformat()
    return None


def extract_lab_name(text):
    if not text:
        return None
    for line in text.splitlines()[:25]:
        clean = re.sub(r"\s+", " ", line).strip(" :-|")
        if 3 <= len(clean) <= 90 and re.search(
                r"\b(lab|labs|laborator\w*|diagnostics?|pathology|"
                r"path\s*labs?|healthcare|hospital|clinic)\b",
                clean, re.IGNORECASE):
            if not re.search(r"(patient|name|age|sex|date|ref|doctor)",
                             clean, re.IGNORECASE):
                return clean
    return None


MAX_IMAGE_PIXELS = 40_000_000


def _ocr_image_bytes(png_bytes):
    """OCR one image (bytes). Returns text; raises RuntimeError if no tesseract."""
    from PIL import Image, ImageOps
    # Decompression-bomb guard: reject absurd pixel counts outright.
    Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS
    img = Image.open(io.BytesIO(png_bytes))
    if img.width * img.height > MAX_IMAGE_PIXELS:
        raise RuntimeError("Image is too large to process safely")
    img = img.convert("L")
    if max(img.width, img.height) > 4000:
        img.thumbnail((4000, 4000))
    if img.width < 1500 and img.width * img.height * 4 <= MAX_IMAGE_PIXELS:
        img = img.resize((img.width * 2, img.height * 2))
    img = ImageOps.autocontrast(img)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    try:
        proc = subprocess.run(
            ["tesseract", "stdin", "stdout", "-l", "eng", "--psm", "6"],
            input=buf.getvalue(), capture_output=True, timeout=120)
    except FileNotFoundError:
        raise RuntimeError("tesseract is not installed on the server")
    if proc.returncode != 0:
        # Never surface subprocess stderr to the client.
        raise RuntimeError("OCR failed on this file")
    return proc.stdout.decode("utf-8", "replace")


def extract_text_from_file(path, ext):
    """Return (text, source_type, error_or_None). Never raises."""
    ext = ext.lower().lstrip(".")
    try:
        if ext == "pdf":
            try:
                import pymupdf as fitz
            except ImportError:  # older PyMuPDF
                import fitz
            doc = fitz.open(str(path))
            # Cap pages parsed: a crafted many-page PDF must not exhaust
            # memory/CPU. Lab reports are a few pages.
            total_pages = len(doc)
            text = "\n".join(page.get_text()
                              for page in list(doc)[:30])
            if total_pages > 30:
                text += ("\n[Note: only the first 30 of %d pages were "
                         "read.]" % total_pages)
            if len(text.strip()) >= 200:
                return text, "pdf_text", None
            try:
                parts = []
                for page in list(doc)[:10]:
                    # Cap render size for oversized page boxes.
                    rect = page.rect
                    dpi = 300
                    if rect.width * rect.height > 0:
                        scale = (MAX_IMAGE_PIXELS ** 0.5) / max(
                            rect.width, rect.height, 1)
                        dpi = max(72, min(300, int(72 * scale)))
                    pix = page.get_pixmap(dpi=dpi)
                    parts.append(_ocr_image_bytes(pix.tobytes("png")))
                ocr_text = "\n".join(parts)
                # Short printed PDFs (e.g. prescriptions) may have a
                # complete text layer under the 200-char lab threshold.
                if len(ocr_text.strip()) < len(text.strip()):
                    return text, "pdf_text", None
                return ocr_text, "pdf_ocr", None
            except RuntimeError:
                if text.strip():
                    return text, "pdf_text", None
                raise
        return _ocr_image_bytes(Path(path).read_bytes()), "image_ocr", None
    except RuntimeError as e:
        source = "pdf_ocr" if ext == "pdf" else "image_ocr"
        return "", source, str(e)
    except Exception:  # corrupt file, missing lib, etc.
        source = "pdf_text" if ext == "pdf" else "image_ocr"
        return "", source, "Could not read this file. Check it is a " \
            "valid PDF or photo and try again."


# --------------------------------------------------------------------------
# Auth / status / setup
# --------------------------------------------------------------------------

_DUMMY_HASH = generate_password_hash("dummy-password-for-timing")


def _login_locked(conn, ip, username):
    row = conn.execute(
        "SELECT locked_until FROM login_attempts"
        " WHERE ip=? AND username=?", (ip, username)).fetchone()
    return bool(row and row[0] and row[0] > int(time.time()))


def _login_failed(conn, ip, username):
    now = int(time.time())
    row = conn.execute(
        "SELECT failures, locked_until FROM login_attempts"
        " WHERE ip=? AND username=?", (ip, username)).fetchone()
    failures = (row[0] if row else 0) + 1
    locked_until = now + 15 * 60 if failures >= 5 else 0
    conn.execute(
        "INSERT INTO login_attempts(ip,username,failures,locked_until,"
        "updated_at) VALUES(?,?,?,?,?)"
        " ON CONFLICT(ip,username) DO UPDATE SET"
        " failures=excluded.failures,"
        " locked_until=excluded.locked_until,"
        " updated_at=excluded.updated_at",
        (ip, username, failures, locked_until, now))
    conn.commit()


def _login_succeeded(conn, ip, username):
    conn.execute("DELETE FROM login_attempts WHERE ip=? AND username=?",
                 (ip, username))
    conn.commit()


@app.route("/health")
def health():
    return jsonify({"ok": True})


@app.route("/")
def index():
    return send_from_directory(str(BASE_DIR / "templates"), "index.html")


@app.route("/api/status")
def api_status():
    conn = get_db()
    count = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    return jsonify({"setup_needed": count == 0,
                    "user": public_user(current_user(conn))})


@app.route("/api/setup", methods=["POST"])
def api_setup():
    conn = get_db()
    d = body()
    username = (d.get("username") or "").strip()
    password = d.get("password") or ""
    admin_name = (d.get("admin_name") or "").strip() or username
    if not username or len(password) < 10:
        return err("Username and a password of at least 10 characters "
                   "required")
    # BEGIN IMMEDIATE: two simultaneous first-run requests cannot both
    # create an admin; the loser re-checks inside the write lock.
    conn.execute("BEGIN IMMEDIATE")
    try:
        if conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] > 0:
            conn.rollback()
            return err("Setup already done", 403)
        cur = conn.execute(
            "INSERT INTO members(name,created_at) VALUES(?,?)",
            (admin_name, now_iso()))
        member_id = cur.lastrowid
        cur = conn.execute(
            "INSERT INTO users(username,password_hash,role,member_id)"
            " VALUES(?,?,?,?)",
            (username, generate_password_hash(password), "admin",
             member_id))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    session.clear()
    session.permanent = True
    session["user_id"] = cur.lastrowid
    session["session_version"] = 1
    return jsonify({"user": {"id": cur.lastrowid, "username": username,
                             "role": "admin", "member_id": member_id}})


@app.route("/api/login", methods=["POST"])
def api_login():
    d = body()
    conn = get_db()
    username = (d.get("username") or "").strip()
    ip = request.remote_addr or "unknown"
    if _login_locked(conn, ip, username.lower()):
        return err("Too many failed attempts. Try again in 15 minutes.",
                   429)
    row = conn.execute("SELECT * FROM users WHERE username=?",
                       (username,)).fetchone()
    # Always verify a hash (dummy for unknown users) so response timing
    # does not reveal whether the username exists.
    password_ok = check_password_hash(
        row["password_hash"] if row else _DUMMY_HASH,
        d.get("password") or "")
    if not row or not password_ok:
        _login_failed(conn, ip, username.lower())
        return err("Wrong username or password", 401)
    if not row["active"]:
        return err("Login disabled. Ask admin to re-enable it.", 403)
    if row["member_id"] is not None:
        member = conn.execute(
            "SELECT archived FROM members WHERE id=?",
            (row["member_id"],)).fetchone()
        if not member or member["archived"]:
            return err("Login disabled. Ask admin to re-enable it.", 403)
    _login_succeeded(conn, ip, username.lower())
    session.clear()
    session.permanent = True
    session["user_id"] = row["id"]
    session["session_version"] = row["session_version"] or 1
    return jsonify({"user": public_user(dict(row))})


@app.route("/api/logout", methods=["POST"])
def api_logout():
    session.clear()
    return jsonify({"ok": True})


@app.route("/api/me")
def api_me():
    u, e = require_user()
    if e:
        return e
    return jsonify({"user": public_user(u)})


# --------------------------------------------------------------------------
# Members
# --------------------------------------------------------------------------

MEMBER_FIELDS = ["name", "dob", "sex", "blood_group", "allergies",
                 "conditions", "emergency_contact", "archived"]


@app.route("/api/members", methods=["GET"])
def api_members_list():
    u, e = require_user()
    if e:
        return e
    conn = get_db()
    if is_admin(u):
        rows = conn.execute(
            "SELECT * FROM members ORDER BY archived, name").fetchall()
    else:
        rows = conn.execute("SELECT * FROM members WHERE id=?",
                            (u["member_id"],)).fetchall()
    return jsonify({"members": [member_obj(conn, r) for r in rows]})


@app.route("/api/members", methods=["POST"])
def api_members_create():
    _u, e = require_admin()
    if e:
        return e
    d = body()
    if not (d.get("name") or "").strip():
        return err("Name required")
    conn = get_db()
    cur = conn.execute(
        "INSERT INTO members(name,dob,sex,blood_group,allergies,conditions,"
        "emergency_contact,archived,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
        (d["name"].strip(), d.get("dob"), d.get("sex"),
         d.get("blood_group"), d.get("allergies"), d.get("conditions"),
         d.get("emergency_contact"), truthy(d.get("archived")), now_iso()))
    conn.commit()
    row = conn.execute("SELECT * FROM members WHERE id=?",
                       (cur.lastrowid,)).fetchone()
    return jsonify(member_obj(conn, row)), 201


@app.route("/api/members/<int:member_id>", methods=["PUT"])
def api_members_update(member_id):
    u, e = require_member_access(member_id)
    if e:
        return e
    d = body()
    if "archived" in d and not is_admin(u):
        return err("Admin only", 403)
    conn = get_db()
    row = conn.execute("SELECT * FROM members WHERE id=?",
                       (member_id,)).fetchone()
    if not row:
        return err("Member not found", 404)
    updates = {}
    for f in MEMBER_FIELDS:
        if f in d:
            updates[f] = truthy(d[f]) if f == "archived" else d[f]
    if updates:
        sql = ", ".join("%s=?" % f for f in updates)
        conn.execute("UPDATE members SET %s WHERE id=?" % sql,
                     list(updates.values()) + [member_id])
        conn.commit()
    row = conn.execute("SELECT * FROM members WHERE id=?",
                       (member_id,)).fetchone()
    return jsonify(member_obj(conn, row))


@app.route("/api/members/<int:member_id>", methods=["DELETE"])
def api_members_delete(member_id):
    u, e = require_admin()
    if e:
        return e
    conn = get_db()
    row = conn.execute("SELECT * FROM members WHERE id=?",
                       (member_id,)).fetchone()
    if not row:
        return err("Member not found", 404)
    # Lockout guards: never delete your own member record or the last
    # admin's, and require typing the member's exact name.
    if u["member_id"] is not None and int(u["member_id"]) == member_id:
        return err("You cannot delete your own member record", 403)
    target_user = conn.execute(
        "SELECT id, role FROM users WHERE member_id=?",
        (member_id,)).fetchone()
    if target_user and target_user["role"] == "admin":
        admins = conn.execute(
            "SELECT COUNT(*) FROM users WHERE role='admin'").fetchone()[0]
        if admins <= 1:
            return err("Cannot delete the last admin member", 403)
    confirm = str(body().get("confirm_name") or "").strip()
    if confirm != (row["name"] or "").strip():
        return err("Type the member's exact name to confirm deletion")
    # Best-effort file removal, then cascade rows.
    for table in ("reports", "documents"):
        for r in conn.execute(
                "SELECT file_path FROM %s WHERE member_id=?" % table,
                (member_id,)).fetchall():
            p = safe_data_path(r[0])
            try:
                if p and p.is_file():
                    p.unlink()
            except OSError:
                pass
    conn.execute(
        "DELETE FROM lab_values WHERE report_id IN"
        " (SELECT id FROM reports WHERE member_id=?)", (member_id,))
    conn.execute(
        "DELETE FROM dose_logs WHERE member_id=? OR medicine_id IN"
        " (SELECT id FROM medicines WHERE member_id=?)",
        (member_id, member_id))
    for table in ("vaccinations", "reports", "vitals", "medicines",
                  "documents", "doctor_visits", "test_dues",
                  "custom_reminders"):
        conn.execute("DELETE FROM %s WHERE member_id=?" % table, (member_id,))
    conn.execute("DELETE FROM reminder_settings WHERE member_id=?",
                 (member_id,))
    conn.execute("DELETE FROM tmp_uploads WHERE member_id=?",
                 (member_id,))
    conn.execute("DELETE FROM users WHERE member_id=?", (member_id,))
    conn.execute("DELETE FROM members WHERE id=?", (member_id,))
    conn.commit()
    return jsonify({"ok": True})


@app.route("/api/members/<int:member_id>/login", methods=["POST"])
def api_member_login(member_id):
    _u, e = require_admin()
    if e:
        return e
    d = body()
    username = (d.get("username") or "").strip()
    password = d.get("password") or ""
    if not username or len(password) < 10:
        return err("Username and a password of at least 10 characters "
                   "required")
    conn = get_db()
    if not conn.execute("SELECT id FROM members WHERE id=?",
                        (member_id,)).fetchone():
        return err("Member not found", 404)
    clash = conn.execute(
        "SELECT id, member_id FROM users WHERE username=?",
        (username,)).fetchone()
    if clash and clash["member_id"] != member_id:
        return err("Username already taken", 409)
    existing = conn.execute("SELECT id, role FROM users WHERE member_id=?",
                            (member_id,)).fetchone()
    if existing:
        conn.execute(
            "UPDATE users SET username=?, password_hash=?, active=1,"
            " session_version=COALESCE(session_version,1)+1 WHERE id=?",
            (username, generate_password_hash(password), existing["id"]))
        user_id, role = existing["id"], existing["role"]
    else:
        cur = conn.execute(
            "INSERT INTO users(username,password_hash,role,member_id)"
            " VALUES(?,?,?,?)",
            (username, generate_password_hash(password), "member", member_id))
        user_id, role = cur.lastrowid, "member"
    conn.commit()
    if session.get("user_id") == user_id:
        fresh = conn.execute(
            "SELECT session_version FROM users WHERE id=?",
            (user_id,)).fetchone()
        session["session_version"] = fresh[0] or 1
    return jsonify({"user": {"id": user_id, "username": username,
                             "role": role, "member_id": member_id,
                             "active": True}})


@app.route("/api/members/<int:member_id>/login", methods=["DELETE"])
def api_member_login_delete(member_id):
    u, e = require_admin()
    if e:
        return e
    conn = get_db()
    if not conn.execute("SELECT id FROM members WHERE id=?",
                        (member_id,)).fetchone():
        return err("Member not found", 404)
    row = conn.execute("SELECT * FROM users WHERE member_id=?",
                       (member_id,)).fetchone()
    if not row:
        return err("No login for this member", 404)
    if row["id"] == u["id"]:
        return err("You cannot disable your own admin login", 403)
    if row["role"] == "admin" and row["active"]:
        active_admins = conn.execute(
            "SELECT COUNT(*) FROM users WHERE role='admin'"
            " AND COALESCE(active,1)=1").fetchone()[0]
        if active_admins <= 1:
            return err("Cannot disable the last active admin login", 403)
    conn.execute(
        "UPDATE users SET active=0,"
        " session_version=COALESCE(session_version,1)+1 WHERE id=?",
        (row["id"],))
    conn.commit()
    return jsonify({"ok": True, "member_id": member_id,
                    "username": row["username"], "login_active": False})


# --------------------------------------------------------------------------
# Dashboard
# --------------------------------------------------------------------------

def _latest_vital(conn, member_id, vtype, extra=""):
    return conn.execute(
        "SELECT * FROM vitals WHERE member_id=? AND type=? %s"
        " ORDER BY recorded_at DESC, id DESC LIMIT 1" % extra,
        (member_id, vtype)).fetchone()


# Only the latest entry per vaccine drives due alerts: once a booster
# is recorded, the previous entry's next-due no longer alerts.
_VACCINATION_LATEST = (
    " AND NOT EXISTS (SELECT 1 FROM vaccinations newer"
    " WHERE newer.member_id=vaccinations.member_id"
    " AND LOWER(newer.vaccine_name)"
    "=LOWER(vaccinations.vaccine_name)"
    " AND (newer.date_given>vaccinations.date_given"
    " OR (newer.date_given=vaccinations.date_given"
    " AND newer.id>vaccinations.id)))")


def build_alerts(conn, member_ids, include_pets=True):
    alerts = []
    today = today_local().isoformat()
    names = {r[0]: r[1] for r in conn.execute("SELECT id,name FROM members")}
    if member_ids:
        marks = ",".join("?" * len(member_ids))
        for r in conn.execute(
                "SELECT * FROM test_dues WHERE active=1 AND next_due<?"
                " AND member_id IN (%s)" % marks,
                [today] + list(member_ids)).fetchall():
            alerts.append({
                "level": "high", "kind": "test_due",
                "member_id": r["member_id"], "pet_id": None,
                "text": "%s: %s test overdue (due %s)"
                        % (names.get(r["member_id"], ""), r["test_name"],
                           r["next_due"])})
        soon = (today_local() + timedelta(days=7)).isoformat()
        for r in conn.execute(
                "SELECT * FROM vaccinations WHERE next_due_date IS NOT NULL"
                + (" AND next_due_date<=? AND member_id IN (%s)"
                 + _VACCINATION_LATEST) % marks,
                [soon] + list(member_ids)).fetchall():
            overdue = r["next_due_date"] < today
            alerts.append({
                "level": "high" if overdue else "medium",
                "kind": "vaccination",
                "member_id": r["member_id"], "pet_id": None,
                "tab": "vaccinations",
                "text": "%s: %s vaccination %s (due %s)"
                        % (names.get(r["member_id"], ""),
                           r["vaccine_name"],
                           "overdue" if overdue else "due soon",
                           r["next_due_date"])})
        for r in conn.execute(
                "SELECT * FROM medicines WHERE active=1"
                " AND member_id IN (%s)" % marks, list(member_ids)).fetchall():
            med = medicine_obj(r)
            daily = (med["qty_per_dose"] or 1) * max(len(med["timings"]), 1)
            stock = med["stock"] or 0
            if stock <= 7 * daily:
                alerts.append({
                    "level": "high" if stock <= 0 else "medium",
                    "kind": "refill", "member_id": med["member_id"],
                    "pet_id": None,
                    "text": "%s: %s stock low (%s left) - refill soon"
                            % (names.get(med["member_id"], ""), med["name"],
                               _fmt_num(stock))})
        for r in conn.execute(
                "SELECT * FROM doctor_visits WHERE next_visit IS NOT NULL"
                " AND next_visit<? AND member_id IN (%s)" % marks,
                [today] + list(member_ids)).fetchall():
            alerts.append({
                "level": "medium", "kind": "visit",
                "member_id": r["member_id"], "pet_id": None,
                "text": "%s: doctor follow-up was due %s"
                        % (names.get(r["member_id"], ""), r["next_visit"])})
    if include_pets:
        pet_names = {r[0]: r[1] for r in conn.execute(
            "SELECT id,name FROM pets")}
        for r in conn.execute(
                "SELECT * FROM pet_logs WHERE next_due IS NOT NULL"
                " AND next_due<?", (today,)).fetchall():
            alerts.append({
                "level": "high", "kind": "pet_due", "member_id": None,
                "pet_id": r["pet_id"],
                "text": "%s: %s overdue (due %s)"
                        % (pet_names.get(r["pet_id"], ""), r["title"],
                           r["next_due"])})
    order = {"high": 0, "medium": 1, "info": 2}
    alerts.sort(key=lambda a: order.get(a["level"], 3))
    return alerts


def _fmt_num(v):
    if v is None:
        return "0"
    return str(int(v)) if float(v) == int(float(v)) else str(v)


def today_doses(conn, member_ids):
    """All of today's scheduled doses for the given members."""
    today = today_local().isoformat()
    out = []
    if not member_ids:
        return out
    marks = ",".join("?" * len(member_ids))
    names = {r[0]: r[1] for r in conn.execute("SELECT id,name FROM members")}
    logs = {(r["medicine_id"], r["slot"]): dict(r) for r in conn.execute(
        "SELECT * FROM dose_logs WHERE dose_date=?", (today,)).fetchall()}
    for r in conn.execute(
            "SELECT * FROM medicines WHERE active=1 AND member_id IN (%s)"
            " ORDER BY member_id, name" % marks, list(member_ids)).fetchall():
        med = medicine_obj(r)
        if med["start_date"] and med["start_date"] > today:
            continue
        if med["stop_date"] and med["stop_date"] < today:
            continue
        for slot in med["timings"]:
            log = logs.get((med["id"], slot))
            status = "pending"
            if log:
                status = {"taken": "taken", "skip": "skip",
                          "snooze": "snoozed"}.get(log["action"], "pending")
            out.append({
                "medicine_id": med["id"], "member_id": med["member_id"],
                "member_name": names.get(med["member_id"], ""),
                "medicine": med["name"], "strength": med["strength"],
                "qty": med["qty_per_dose"], "food": med["food"],
                "slot": slot, "time": slot_time(conn, med["member_id"], slot),
                "status": status, "stock": med["stock"],
                "snoozed_until": log["snoozed_until"] if log else None,
            })
    out.sort(key=lambda d: (d["time"], d["member_name"], d["medicine"] or ""))
    return out


@app.route("/api/dashboard")
def api_dashboard():
    u, e = require_user()
    if e:
        return e
    conn = get_db()
    member_ids = visible_member_ids(conn, u)
    today = today_local().isoformat()
    members_out = []
    for mid in member_ids:
        row = conn.execute("SELECT * FROM members WHERE id=?",
                           (mid,)).fetchone()
        if not row:
            continue
        m = member_obj(conn, row)
        bp = _latest_vital(conn, mid, "bp")
        m["latest_bp"] = ({"sys": bp["bp_sys"], "dia": bp["bp_dia"],
                           "pulse": bp["pulse"], "at": bp["recorded_at"]}
                          if bp else None)
        sugar = _latest_vital(conn, mid, "sugar")
        m["latest_sugar"] = ({"value": sugar["sugar"],
                              "type": sugar["sugar_type"],
                              "at": sugar["recorded_at"]} if sugar else None)
        weight = _latest_vital(conn, mid, "weight")
        m["latest_weight"] = weight["weight"] if weight else None
        last_report = conn.execute(
            "SELECT * FROM reports WHERE member_id=?"
            " ORDER BY report_date DESC, id DESC LIMIT 1", (mid,)).fetchone()
        m["last_report_date"] = (last_report["report_date"]
                                 if last_report else None)
        m["abnormal_count"] = 0
        if last_report:
            m["abnormal_count"] = conn.execute(
                "SELECT COUNT(*) FROM lab_values WHERE report_id=?"
                " AND flag IN ('H','L')", (last_report["id"],)).fetchone()[0]
        m["medicine_count"] = conn.execute(
            "SELECT COUNT(*) FROM medicines WHERE member_id=? AND active=1",
            (mid,)).fetchone()[0]
        m["vaccination_overdue"] = conn.execute(
            "SELECT COUNT(*) FROM vaccinations WHERE member_id=?"
            " AND next_due_date IS NOT NULL AND next_due_date<?"
            + _VACCINATION_LATEST,
            (mid, today)).fetchone()[0]
        nxt_vax = conn.execute(
            "SELECT vaccine_name, next_due_date FROM vaccinations"
            " WHERE member_id=? AND next_due_date IS NOT NULL"
            + _VACCINATION_LATEST
            + " ORDER BY next_due_date LIMIT 1", (mid,)).fetchone()
        m["next_vaccination"] = (
            {"vaccine_name": nxt_vax[0], "next_due_date": nxt_vax[1],
             "overdue": nxt_vax[1] < today} if nxt_vax else None)
        m["test_due_overdue"] = conn.execute(
            "SELECT COUNT(*) FROM test_dues WHERE member_id=? AND active=1"
            " AND next_due<?", (mid, today)).fetchone()[0]
        members_out.append(m)
    pets_out = []
    for r in conn.execute(
            "SELECT * FROM pets WHERE COALESCE(archived,0)=0 ORDER BY name"
    ).fetchall():
        p = pet_obj(r)
        due = conn.execute(
            "SELECT * FROM pet_logs WHERE pet_id=? AND next_due IS NOT NULL"
            " ORDER BY next_due LIMIT 1", (p["id"],)).fetchone()
        p["next_due"] = ({"title": due["title"], "date": due["next_due"],
                          "overdue": due["next_due"] < today}
                         if due else None)
        pets_out.append(p)
    alerts = build_alerts(conn, member_ids)
    doses = today_doses(conn, member_ids)
    now_hm = now_local().strftime("%H:%M")
    next_dose = None
    for d in doses:
        if d["status"] == "pending" and d["time"] >= now_hm:
            next_dose = {"member_name": d["member_name"],
                         "medicine": d["medicine"], "slot": d["slot"],
                         "time": d["time"]}
            break
    return jsonify({
        "members": members_out,
        "pets": pets_out,
        "alerts": alerts,
        "today": {"taken": sum(1 for d in doses if d["status"] == "taken"),
                  "total": len(doses), "next_dose": next_dose},
        "bell": len(alerts),
    })


# --------------------------------------------------------------------------
# Reports
# --------------------------------------------------------------------------

@app.route("/api/lab-parameters")
def api_lab_parameters():
    u, e = require_user()
    if e:
        return e
    conn = get_db()
    aliases = learned_aliases(conn)
    params = all_lab_params(conn)
    by_key = {p["key"]: p for p in params}
    for alias, key in aliases.items():
        if key in by_key and alias not in by_key[key]["aliases"]:
            by_key[key]["aliases"] = list(by_key[key]["aliases"]) + [alias]
    return jsonify({"parameters": [
        {"key": p["key"], "display": p["display"],
         "aliases": p["aliases"], "unit": p["unit"],
         "ref_low": p["ref_low"], "ref_high": p["ref_high"],
         "type": p.get("type") or "numeric",
         "normal_text": p.get("normal_text"),
         "custom": bool(p.get("custom"))}
        for p in params]})


@app.route("/api/learned-tests")
def api_learned_tests():
    _u, e = require_user()
    if e:
        return e
    conn = get_db()
    customs = rows_to_dicts(conn.execute(
        "SELECT * FROM custom_parameters ORDER BY display"))
    aliases = rows_to_dicts(conn.execute(
        "SELECT * FROM parameter_aliases ORDER BY alias_text"))
    displays = {p["key"]: p["display"] for p in all_lab_params(conn)}
    for a in aliases:
        a["parameter_display"] = displays.get(
            a["parameter_key"], a["parameter_key"])
    return jsonify({"custom_parameters": customs, "aliases": aliases})


@app.route("/api/learned-tests/alias/<int:alias_id>", methods=["DELETE"])
def api_learned_alias_delete(alias_id):
    _u, e = require_admin()
    if e:
        return e
    conn = get_db()
    conn.execute("DELETE FROM parameter_aliases WHERE id=?", (alias_id,))
    conn.commit()
    return jsonify({"ok": True})


@app.route("/api/learned-tests/alias/<int:alias_id>", methods=["PUT"])
def api_learned_alias_update(alias_id):
    _u, e = require_admin()
    if e:
        return e
    conn = get_db()
    row = conn.execute("SELECT * FROM parameter_aliases WHERE id=?",
                       (alias_id,)).fetchone()
    if not row:
        return err("Alias not found", 404)
    d = body()
    alias_text = (d.get("alias_text", row["alias_text"]) or "").strip()
    parameter_key = (d.get("parameter_key", row["parameter_key"])
                     or "").strip()
    if not alias_text or not parameter_key:
        return err("alias_text and parameter_key required")
    keys = {p["key"] for p in all_lab_params(conn)}
    if parameter_key not in keys:
        return err("Unknown parameter_key: %s" % parameter_key)
    alias_norm = _norm_name(alias_text)
    clash = conn.execute(
        "SELECT id FROM parameter_aliases WHERE alias_norm=? AND id<>?",
        (alias_norm, alias_id)).fetchone()
    if clash:
        return err("That alias already exists", 409)
    conn.execute(
        "UPDATE parameter_aliases SET alias_norm=?, alias_text=?,"
        " parameter_key=? WHERE id=?",
        (alias_norm, alias_text, parameter_key, alias_id))
    conn.commit()
    out = dict(conn.execute("SELECT * FROM parameter_aliases WHERE id=?",
                            (alias_id,)).fetchone())
    displays = {p["key"]: p["display"] for p in all_lab_params(conn)}
    out["parameter_display"] = displays.get(parameter_key, parameter_key)
    return jsonify(out)


@app.route("/api/learned-tests/custom/<int:custom_id>", methods=["PUT"])
def api_learned_custom_update(custom_id):
    _u, e = require_admin()
    if e:
        return e
    conn = get_db()
    row = conn.execute("SELECT * FROM custom_parameters WHERE id=?",
                       (custom_id,)).fetchone()
    if not row:
        return err("Custom parameter not found", 404)
    d = body()
    display = (d.get("display", row["display"]) or "").strip()
    if not display:
        return err("Display name required")
    result_type = (d.get("result_type", row["result_type"])
                   or "numeric").strip().lower()
    if result_type not in ("numeric", "text"):
        return err("result_type must be numeric or text")
    ref_low = to_float(d["ref_low"]) if "ref_low" in d else row["ref_low"]
    ref_high = (to_float(d["ref_high"]) if "ref_high" in d
                else row["ref_high"])
    if "ref_low" in d and d["ref_low"] not in (None, "") \
            and ref_low is None:
        return err("ref_low must be numeric")
    if "ref_high" in d and d["ref_high"] not in (None, "") \
            and ref_high is None:
        return err("ref_high must be numeric")
    if ref_low is not None and ref_high is not None and ref_low > ref_high:
        return err("Normal low cannot be greater than normal high")
    # Key never changes: saved lab values reference it.
    conn.execute(
        "UPDATE custom_parameters SET display=?, unit=?, ref_low=?,"
        " ref_high=?, result_type=?, normal_text=? WHERE id=?",
        (display, d.get("unit", row["unit"]), ref_low, ref_high,
         result_type, d.get("normal_text", row["normal_text"]), custom_id))
    conn.commit()
    return jsonify(dict(conn.execute(
        "SELECT * FROM custom_parameters WHERE id=?",
        (custom_id,)).fetchone()))


@app.route("/api/learned-tests/custom/<int:custom_id>", methods=["DELETE"])
def api_learned_custom_delete(custom_id):
    _u, e = require_admin()
    if e:
        return e
    conn = get_db()
    # Saved lab values keep their display name; only the definition goes.
    conn.execute("DELETE FROM custom_parameters WHERE id=?", (custom_id,))
    conn.commit()
    return jsonify({"ok": True})



# --- Shared lab-row validation / alias matching (edit + Excel import) ---

def _slugify(text):
    return re.sub(r"[^a-z0-9]+", "_", str(text or "").strip().lower()).strip("_")


def _norm_name(text):
    return re.sub(r"[^a-z0-9]+", " ", str(text or "").strip().lower()).strip()


_PARAM_NAME_INDEX = {}
for _p in LAB_PARAMS:
    for _n in [_p["key"], _p["display"]] + list(_p["aliases"]):
        _PARAM_NAME_INDEX.setdefault(_norm_name(_n), _p)
        _PARAM_NAME_INDEX.setdefault(_norm_name(_n.replace("_", " ")), _p)


def match_lab_param(name, conn=None):
    """Exact alias/display/key match (normalized), with light variants.

    Learned aliases and custom parameters are honoured when conn is given;
    a learned alias wins over a generic built-in name match.
    """
    q = _norm_name(name)
    if not q:
        return None
    if conn is not None:
        params = all_lab_params(conn)
        by_key = {p["key"]: p for p in params}
        for alias, key in learned_aliases(conn).items():
            if _norm_name(alias) == q and key in by_key:
                return by_key[key]
        for param in params:
            if param.get("custom") and q in (
                    _norm_name(param["display"]),
                    _norm_name(param["key"].replace("_", " "))):
                return param
    if q in _PARAM_NAME_INDEX:
        return _PARAM_NAME_INDEX[q]
    variants = [
        re.sub(r"\s*\([^)]*\)\s*$", "", str(name or "")).strip(),
        re.sub(r"^(serum|blood|plasma)\s+", "", q),
        q + " count",
    ]
    for v in variants:
        hit = _PARAM_NAME_INDEX.get(_norm_name(v))
        if hit:
            return hit
    return None


def _valid_report_date(value):
    d = parse_date(value)
    if not d or not (1900 <= d.year <= today_local().year + 1):
        return None
    return d.isoformat()


def _clean_lab_rows(rows, conn=None):
    """Validate lab rows (numeric or text). Returns (clean, error)."""
    if not isinstance(rows, list) or not rows:
        return None, "Add at least one test value"
    clean = []
    for i, r in enumerate(rows, 1):
        if not isinstance(r, dict):
            return None, "Row %d is invalid" % i
        name = str(r.get("display_name") or r.get("test") or "").strip()
        if not name:
            return None, "Row %d: test name is required" % i
        param = match_lab_param(name, conn)
        raw_value = r.get("value")
        value = to_float(raw_value)
        value_text = str(r.get("value_text") or "").strip() or None
        if value is None and raw_value not in (None, ""):
            # Non-numeric value wording, e.g. "Negative", "Trace", "1+".
            value_text = value_text or str(raw_value).strip()
        if value is None and not value_text:
            return None, "Row %d (%s): value is required" % (i, name)
        if value is None and param and param.get("type") != "text" \
                and not param.get("custom") \
                and _norm_text_result(value_text) not in (
                    _TEXT_NORMAL | _TEXT_ABNORMAL):
            return None, ("Row %d (%s): value must be a number "
                          "(or a text result like Negative/Positive)"
                          % (i, name))
        result_type = "text" if value is None else "numeric"
        if param and param.get("type") == "text" and value is not None:
            # Numeric entry for a text test: keep as printed text.
            value_text = value_text or (
                str(int(value)) if float(value).is_integer() else str(value))
            value = None
            result_type = "text"
        ref_low = to_float(r.get("ref_low"))
        ref_high = to_float(r.get("ref_high"))
        if r.get("ref_low") not in (None, "") and ref_low is None:
            return None, "Row %d (%s): normal low must be a number" % (i, name)
        if r.get("ref_high") not in (None, "") and ref_high is None:
            return None, "Row %d (%s): normal high must be a number" % (i, name)
        if ref_low is not None and ref_high is not None and ref_low > ref_high:
            return None, ("Row %d (%s): normal low cannot be higher than "
                          "normal high" % (i, name))
        if param:
            parameter, display = param["key"], param["display"]
        else:
            parameter = _slugify(r.get("parameter") or name) or _slugify(name)
            display = name
        normal_text = (param.get("normal_text") if param
                       else r.get("normal_text"))
        flag = (_flag_for_text(value_text, normal_text)
                if result_type == "text"
                else _flag_for(value, ref_low, ref_high))
        clean.append({
            "parameter": parameter,
            "display_name": display,
            "original_label": (str(r.get("original_label")).strip()
                               if r.get("original_label") else None),
            "value": value,
            "value_text": value_text if result_type == "text" else None,
            "result_type": result_type,
            "normal_text": normal_text,
            "unit": str(r.get("unit") or "").strip() or None,
            "ref_low": ref_low,
            "ref_high": ref_high,
            "flag": flag,
            "confidence": r.get("confidence"),
        })
    return clean, None

def _insert_lab_values(conn, report_id, rows):
    for r in rows:
        conn.execute(
            "INSERT INTO lab_values(report_id,parameter,display_name,value,"
            "value_text,unit,ref_low,ref_high,flag,confidence,result_type)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (report_id, r["parameter"], r["display_name"], r["value"],
             r.get("value_text"), r.get("unit"), r.get("ref_low"),
             r.get("ref_high"), r.get("flag"), r.get("confidence"),
             r.get("result_type") or "numeric"))


def _duplicate_report_warning(conn, member_id, report_date, lab_name,
                              parameters):
    if not member_id or not report_date:
        return None
    for rep in conn.execute(
            "SELECT * FROM reports WHERE member_id=? AND report_date=?",
            (member_id, report_date)).fetchall():
        same_lab = bool(lab_name and rep["lab_name"] and
                        _norm_name(lab_name) == _norm_name(rep["lab_name"]))
        existing = {r[0] for r in conn.execute(
            "SELECT parameter FROM lab_values WHERE report_id=?",
            (rep["id"],))}
        overlap = sorted(set(parameters or []) & existing)
        if same_lab or overlap:
            return ("Possible duplicate: a report for this member on %s "
                    "already exists (report #%s%s)." % (
                        report_date, rep["id"],
                        ", same lab" if same_lab else
                        ", overlapping tests: " + ", ".join(overlap[:4])))
    return None


# --- Excel / CSV import ---

EXCEL_MAX_BYTES = 5 * 1024 * 1024
EXCEL_MAX_ROWS = 2000

_HEADER_SYNONYMS = {
    "member": ["member", "membername", "patient", "patientname", "person",
               "family member"],
    "date": ["date", "reportdate", "testdate", "collectiondate",
             "sampledate", "report date", "dateofreport"],
    "lab": ["lab", "labname", "laboratory", "laboratoryname", "clinic",
            "hospital", "diagnostics", "diagnosticcentre", "centre",
            "center"],
    "test": ["test", "testname", "parameter", "parametername",
             "investigation", "investigationname", "analyte"],
    "value": ["value", "result", "resultvalue", "observed",
              "observedvalue", "reading", "testvalue", "testresult"],
    "unit": ["unit", "units", "uom"],
    "ref_low": ["normallow", "reflow", "referencelow", "refmin",
                "normalmin", "min", "minimum", "low", "lowerlimit",
                "referencerangelow", "normalrangelow", "range low"],
    "ref_high": ["normalhigh", "refhigh", "referencehigh", "refmax",
                 "normalmax", "max", "maximum", "high", "upperlimit",
                 "referencerangehigh", "normalrangehigh", "range high"],
    "range": ["referencerange", "normalrange", "refrange", "range",
              "biologicalreferenceinterval", "referenceinterval"],
}


def _header_key(cell):
    return re.sub(r"[^a-z0-9]+", "", str(cell or "").strip().lower())


def _map_headers(cells):
    """Map column index -> field name, or None if not a header row."""
    keys = [_header_key(c) for c in cells]
    mapping = {}
    used = set()
    for field, synonyms in _HEADER_SYNONYMS.items():
        wanted = {_header_key(s) for s in synonyms}
        for idx, key in enumerate(keys):
            if idx not in used and key in wanted:
                mapping[idx] = field
                used.add(idx)
                break
    # Ambiguous bare "Name": member if a test column exists, else test.
    if "name" in keys:
        idx = keys.index("name")
        if idx not in used:
            if "test" in mapping.values() and "member" not in mapping.values():
                mapping[idx] = "member"
            elif "test" not in mapping.values():
                mapping[idx] = "test"
    if "test" not in mapping.values() or "value" not in mapping.values():
        return None
    return mapping


def _parse_import_date(value):
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return _valid_report_date(value.date().isoformat())
    if isinstance(value, date):
        return _valid_report_date(value.isoformat())
    if isinstance(value, (int, float)) and 20000 < value < 80000:
        # Excel serial date (days since 1899-12-30).
        d = date(1899, 12, 30) + timedelta(days=int(value))
        return _valid_report_date(d.isoformat())
    s = str(value).strip()
    iso = _valid_report_date(s[:10])
    if iso:
        return iso
    for fmt in ("%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%d/%m/%y",
                "%d-%b-%Y", "%d %b %Y", "%d %B %Y", "%b %d, %Y",
                "%B %d, %Y", "%m/%d/%Y"):
        try:
            return _valid_report_date(
                datetime.strptime(s, fmt).date().isoformat())
        except ValueError:
            continue
    return None


def _cell_text(v):
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v).strip()


def _rows_from_grid(grid):
    """grid: list of (row_number, [cells]). Find header, return raw dicts."""
    for pos, (_num, cells) in enumerate(grid[:15]):
        mapping = _map_headers(cells)
        if not mapping:
            continue
        out = []
        for row_num, row_cells in grid[pos + 1:]:
            if all(c is None or str(c).strip() == "" for c in row_cells):
                continue
            raw = {"_row": row_num}
            for idx, field in mapping.items():
                raw[field] = row_cells[idx] if idx < len(row_cells) else None
            out.append(raw)
            if len(out) > EXCEL_MAX_ROWS:
                raise ValueError(
                    "Too many rows (max %d). Split the file and upload "
                    "in parts." % EXCEL_MAX_ROWS)
        return out
    raise ValueError(
        "Could not find header row. The file needs at least Test and "
        "Value columns (see Download template).")


def _parse_spreadsheet(data, filename):
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if ext == "csv":
        text = None
        for enc in ("utf-8-sig", "utf-8", "latin-1"):
            try:
                text = data.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        if text is None:
            raise ValueError("Could not read CSV file encoding")
        sample = "\n".join(text.splitlines()[:5])
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
            delimiter = dialect.delimiter
        except csv.Error:
            delimiter = ","
        grid = [(i + 1, row) for i, row in enumerate(
            csv.reader(io.StringIO(text), delimiter=delimiter))]
        return _rows_from_grid(grid)
    if ext == "xlsx":
        try:
            from openpyxl import load_workbook
        except ImportError:
            raise ValueError("Excel support not installed on server "
                             "(openpyxl missing)")
        try:
            wb = load_workbook(io.BytesIO(data), read_only=True,
                               data_only=True)
        except Exception:
            raise ValueError("Could not open Excel file. Is it a valid "
                             ".xlsx file?")
        last_err = None
        for ws in wb.worksheets:
            if _norm_name(ws.title) in ("instructions", "instruction",
                                        "help", "readme"):
                continue
            grid = []
            for i, row in enumerate(ws.iter_rows(values_only=True)):
                grid.append((i + 1, list(row)))
                if len(grid) > EXCEL_MAX_ROWS + 20:
                    break
            try:
                return _rows_from_grid(grid)
            except ValueError as exc:
                last_err = exc
        raise last_err or ValueError("No data sheet found in Excel file")
    raise ValueError("Only .xlsx or .csv files allowed")


def _match_member(conn, name):
    """Return (member_row_or_None, error_or_None)."""
    q = _norm_name(name)
    if not q:
        return None, "Member missing — choose a member"
    members = conn.execute(
        "SELECT * FROM members WHERE COALESCE(archived,0)=0").fetchall()
    exact = [m for m in members if _norm_name(m["name"]) == q]
    if len(exact) == 1:
        return exact[0], None
    partial = [m for m in members
               if q in _norm_name(m["name"])
               or _norm_name(m["name"]) in q
               or _norm_name(m["name"]).split(" ")[0] == q]
    if len(partial) == 1:
        return partial[0], None
    if len(partial) > 1:
        return None, "Member '%s' matches more than one person" % name
    return None, "Unknown member '%s'" % name


def _build_import_preview(conn, u, raw_rows):
    groups = {}
    order = []
    for raw in raw_rows:
        member_raw = _cell_text(raw.get("member"))
        date_raw = raw.get("date")
        report_date = _parse_import_date(date_raw)
        lab_name = _cell_text(raw.get("lab")) or None
        member, member_err = (None, None)
        if member_raw:
            member, member_err = _match_member(conn, member_raw)
        elif not is_admin(u) and u["member_id"]:
            member = conn.execute("SELECT * FROM members WHERE id=?",
                                  (u["member_id"],)).fetchone()
            member_raw = member["name"] if member else ""
        else:
            member_err = "Member missing — choose a member"
        if member and not can_access_member(u, member["id"]):
            member_err = "You can only import your own reports"
        key = (member["id"] if member else "raw:" + _norm_name(member_raw),
               report_date or "raw:" + _cell_text(date_raw),
               _norm_name(lab_name))
        if key not in groups:
            groups[key] = {
                "member_id": member["id"] if member else None,
                "member_name": member["name"] if member else member_raw,
                "member_error": member_err,
                "report_date": report_date,
                "date_raw": _cell_text(date_raw),
                "lab_name": lab_name,
                "rows": [],
            }
            order.append(key)
        group = groups[key]
        errors, warnings = [], []
        test_name = _cell_text(raw.get("test"))
        if not test_name:
            errors.append("Test name missing")
        value_raw = raw.get("value")
        value = None
        value_text = None
        if isinstance(value_raw, bool):
            value_text = str(value_raw)
        elif isinstance(value_raw, (int, float)):
            value = float(value_raw)
        elif _cell_text(value_raw):
            value = to_float(_cell_text(value_raw).lstrip("<>="))
            if value is None:
                # Text result, e.g. Negative / Positive / Trace.
                value_text = _cell_text(value_raw)
        else:
            errors.append("Value missing")
        ref_low = to_float(raw.get("ref_low"))
        ref_high = to_float(raw.get("ref_high"))
        if _cell_text(raw.get("ref_low")) and ref_low is None:
            errors.append("Normal low is not a number")
        if _cell_text(raw.get("ref_high")) and ref_high is None:
            errors.append("Normal high is not a number")
        if ref_low is None and ref_high is None and _cell_text(raw.get("range")):
            rm = _RANGE_RE.search(_cell_text(raw.get("range")))
            if rm:
                if rm.group(1) is not None:
                    ref_low, ref_high = float(rm.group(1)), float(rm.group(2))
                elif rm.group(3) is not None:
                    ref_high = float(rm.group(3))
                elif rm.group(4) is not None:
                    ref_low = float(rm.group(4))
        if ref_low is not None and ref_high is not None and ref_low > ref_high:
            errors.append("Normal low is higher than normal high")
        param = match_lab_param(test_name, conn) if test_name else None
        if value is None and value_text and param \
                and param.get("type") != "text" \
                and not param.get("custom") \
                and _norm_text_result(value_text) not in (
                    _TEXT_NORMAL | _TEXT_ABNORMAL):
            errors.append("Value '%s' is not a number" % value_text)
        unit = _cell_text(raw.get("unit"))
        if param:
            parameter, display = param["key"], param["display"]
            unit = unit or param["unit"]
            if ref_low is None:
                ref_low = param["ref_low"]
            if ref_high is None:
                ref_high = param["ref_high"]
        else:
            parameter, display = _slugify(test_name), test_name
            if test_name:
                warnings.append("Unknown test — will save as custom; "
                                "rename above if it should match a known test")
        group["rows"].append({
            "row_number": raw.get("_row"),
            "parameter": parameter,
            "display_name": display,
            "original_label": test_name if test_name != display else None,
            "value": value,
            "value_text": value_text,
            "result_type": "text" if value is None else "numeric",
            "normal_text": param.get("normal_text") if param else None,
            "unit": unit or None,
            "ref_low": ref_low,
            "ref_high": ref_high,
            "flag": (_flag_for_text(value_text,
                                    param.get("normal_text") if param
                                    else None)
                     if value is None
                     else _flag_for(value, ref_low, ref_high)),
            "confidence": "high",
            "errors": errors,
            "warnings": warnings,
        })
    out = []
    for key in order:
        g = groups[key]
        g["error_count"] = sum(1 for r in g["rows"] if r["errors"])
        if g["member_error"]:
            g["error_count"] += 1
        if not g["report_date"]:
            g["date_error"] = ("Date missing or not understood ('%s') — "
                               "pick the report date" % g["date_raw"]
                               if g["date_raw"] else
                               "Date missing — pick the report date")
            g["error_count"] += 1
        else:
            g["date_error"] = None
        g["duplicate_warning"] = _duplicate_report_warning(
            conn, g["member_id"], g["report_date"], g["lab_name"],
            [r["parameter"] for r in g["rows"]])
        out.append(g)
    return out



@app.route("/api/reports/extract", methods=["POST"])
def api_reports_extract():
    u, e = require_user()
    if e:
        return e
    member_id = to_int(request.form.get("member_id"))
    if member_id is None:
        return err("member_id required")
    if not can_access_member(u, member_id):
        return err("Forbidden", 403)
    f = request.files.get("file")
    if not f or not f.filename:
        return err("File required")
    if not allowed_file(f.filename):
        return err("Only PDF, JPG, PNG or WEBP files allowed")
    if not valid_file_content(f):
        return err("File content does not match its type. Upload a real "
                   "PDF, JPG, PNG or WEBP file.")
    conn = get_db()
    if not conn.execute("SELECT id FROM members WHERE id=?",
                        (member_id,)).fetchone():
        return err("Member not found", 404)
    original = secure_filename(f.filename)
    token = secrets.token_hex(16)
    tmp_path = TMP_DIR / ("%s_%s" % (token, original))
    f.save(str(tmp_path))
    register_tmp_upload(conn, token, u["id"], member_id, original)
    ext = original.rsplit(".", 1)[1].lower()
    text, source_type, error = extract_text_from_file(tmp_path, ext)
    rows = parse_report_text(text, conn)
    report_date = extract_report_date(text)
    lab_name = extract_lab_name(text)
    duplicate_warning = None
    if report_date and rows:
        new_vals = {r["parameter"]: r["value"] for r in rows}
        for rep in conn.execute(
                "SELECT * FROM reports WHERE member_id=? AND report_date=?",
                (member_id, report_date)).fetchall():
            old = {r["parameter"]: r["value"] for r in conn.execute(
                "SELECT parameter, value FROM lab_values WHERE report_id=?",
                (rep["id"],)).fetchall()}
            common = [k for k in new_vals if k in old
                      and old[k] is not None and new_vals[k] is not None
                      and abs(old[k] - new_vals[k]) < 0.001]
            if len(common) >= 3 or (common and
                                    len(common) >= len(new_vals) / 2):
                duplicate_warning = (
                    "A report for this member on %s with similar values "
                    "already exists (report #%s)." % (report_date, rep["id"]))
                break
    return jsonify({
        "temp_token": token,
        "original_name": original,
        "source_type": source_type,
        "report_date": report_date,
        "lab_name": lab_name,
        "rows": rows,
        "duplicate_warning": duplicate_warning,
        "raw_text": (text or "")[:4000],
        "error": error,
    })


@app.route("/api/reports", methods=["POST"])
def api_reports_create():
    u, e = require_user()
    if e:
        return e
    d = body()
    member_id = to_int(d.get("member_id"))
    if member_id is None:
        return err("member_id required")
    if not can_access_member(u, member_id):
        return err("Forbidden", 403)
    conn = get_db()
    if not conn.execute("SELECT id FROM members WHERE id=?",
                        (member_id,)).fetchone():
        return err("Member not found", 404)
    report_date = _valid_report_date(
        d.get("report_date") or today_local().isoformat())
    if not report_date:
        return err("Report date is required and must be a valid date")
    clean_rows, row_err = _clean_lab_rows(d.get("rows"), conn)
    if row_err:
        return err(row_err)
    token = (d.get("temp_token") or "").strip()
    file_path = None
    original_name = d.get("original_name")
    source_type = d.get("source_type")
    if token:
        src, e = claim_tmp_upload(conn, token, u, member_id)
        if e:
            return e
        original_name = original_name or src.name[len(token) + 1:]
        ext = src.suffix.lstrip(".").lower() or "bin"
        stored = "%s.%s" % (secrets.token_hex(16), ext)
        src.replace(REPORTS_DIR / stored)
        finish_tmp_upload(conn, token)
        file_path = "uploads/reports/" + stored
        if not source_type:
            source_type = "pdf_text" if ext == "pdf" else "image_ocr"
    cur = conn.execute(
        "INSERT INTO reports(member_id,report_date,lab_name,source_type,"
        "file_path,original_name,created_at) VALUES(?,?,?,?,?,?,?)",
        (member_id, report_date,
         (str(d.get("lab_name")).strip() or None) if d.get("lab_name")
         else None,
         source_type, file_path, original_name, now_iso()))
    report_id = cur.lastrowid
    _insert_lab_values(conn, report_id, clean_rows)
    learn_from_rows(conn, clean_rows, u["id"])
    conn.commit()
    return jsonify(_report_obj(conn, report_id)), 201


def _report_obj(conn, report_id):
    row = conn.execute("SELECT * FROM reports WHERE id=?",
                       (report_id,)).fetchone()
    if not row:
        return None
    rep = dict(row)
    rep.pop("file_path", None)
    rep["has_file"] = bool(row["file_path"])
    values = rows_to_dicts(conn.execute(
        "SELECT * FROM lab_values WHERE report_id=? ORDER BY id",
        (report_id,)).fetchall())
    rep["values"] = values
    rep["value_count"] = len(values)
    rep["abnormal_count"] = sum(1 for v in values if v["flag"] in ("H", "L"))
    return rep


def _report_access(report_id):
    u, e = require_user()
    if e:
        return None, None, e
    conn = get_db()
    row = conn.execute("SELECT * FROM reports WHERE id=?",
                       (report_id,)).fetchone()
    if not row:
        return None, None, err("Report not found", 404)
    if not can_access_member(u, row["member_id"]):
        return None, None, err("Forbidden", 403)
    return u, row, None


@app.route("/api/members/<int:member_id>/reports")
def api_member_reports(member_id):
    _u, e = require_member_access(member_id)
    if e:
        return e
    conn = get_db()
    out = []
    for r in conn.execute(
            "SELECT * FROM reports WHERE member_id=?"
            " ORDER BY report_date DESC, id DESC", (member_id,)).fetchall():
        rep = dict(r)
        rep.pop("file_path", None)
        rep["has_file"] = bool(r["file_path"])
        rep["value_count"] = conn.execute(
            "SELECT COUNT(*) FROM lab_values WHERE report_id=?",
            (r["id"],)).fetchone()[0]
        rep["abnormal_count"] = conn.execute(
            "SELECT COUNT(*) FROM lab_values WHERE report_id=?"
            " AND flag IN ('H','L')", (r["id"],)).fetchone()[0]
        out.append(rep)
    return jsonify({"reports": out})


@app.route("/api/reports/<int:report_id>")
def api_report_get(report_id):
    _u, _row, e = _report_access(report_id)
    if e:
        return e
    return jsonify(_report_obj(get_db(), report_id))


@app.route("/api/reports/<int:report_id>", methods=["DELETE"])
def api_report_delete(report_id):
    _u, row, e = _report_access(report_id)
    if e:
        return e
    conn = get_db()
    p = safe_data_path(row["file_path"])
    try:
        if p and p.is_file():
            p.unlink()
    except OSError:
        pass
    conn.execute("DELETE FROM lab_values WHERE report_id=?", (report_id,))
    conn.execute("DELETE FROM reports WHERE id=?", (report_id,))
    conn.commit()
    return jsonify({"ok": True})


@app.route("/api/reports/<int:report_id>/file")
def api_report_file(report_id):
    _u, row, e = _report_access(report_id)
    if e:
        return e
    p = safe_data_path(row["file_path"])
    if not p or not p.is_file():
        return err("File not found", 404)
    return send_file(str(p), as_attachment=True,
                     download_name=row["original_name"] or p.name)


@app.route("/api/reports/<int:report_id>", methods=["PUT", "PATCH"])
def api_report_update(report_id):
    u, row, e = _report_access(report_id)
    if e:
        return e
    d = body()
    conn = get_db()
    member_id = to_int(d.get("member_id"), row["member_id"])
    if member_id != row["member_id"]:
        if not is_admin(u):
            return err("Only admin can move a report to another member", 403)
        if not conn.execute("SELECT id FROM members WHERE id=?",
                            (member_id,)).fetchone():
            return err("Member not found", 404)
    report_date = _valid_report_date(d.get("report_date"))
    if not report_date:
        return err("Report date is required and must be a valid date")
    clean_rows, row_err = _clean_lab_rows(d.get("rows"), conn)
    if row_err:
        return err(row_err)
    lab_name = d.get("lab_name", row["lab_name"])
    lab_name = str(lab_name).strip() or None if lab_name else None
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "UPDATE reports SET member_id=?, report_date=?, lab_name=?,"
            " edited_at=? WHERE id=?",
            (member_id, report_date, lab_name, now_iso(), report_id))
        conn.execute("DELETE FROM lab_values WHERE report_id=?",
                     (report_id,))
        _insert_lab_values(conn, report_id, clean_rows)
        learn_from_rows(conn, clean_rows, u["id"])
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return jsonify(_report_obj(conn, report_id))


@app.route("/api/reports/excel-template")
def api_reports_excel_template():
    _u, e = require_user()
    if e:
        return e
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Font, PatternFill
    except ImportError:
        return err("Excel support not installed on server (openpyxl missing)",
                   500)
    wb = Workbook()
    ws = wb.active
    ws.title = "Lab Reports"
    headers = ["Member", "Date", "Lab", "Test", "Value", "Unit",
               "Normal Low", "Normal High"]
    ws.append(headers)
    for cell in ws[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="0F766E")
    ws.append(["Father", "2026-12-15", "City Diagnostics", "HbA1c",
               7.8, "%", 4.0, 5.6])
    ws.append(["Father", "2026-12-15", "City Diagnostics",
               "Serum Creatinine", 1.15, "mg/dL", 0.7, 1.3])
    ws.append(["Mother", "15/12/2026", "City Diagnostics", "TSH",
               6.4, "uIU/mL", 0.4, 4.2])
    for col, width in zip("ABCDEFGH", (16, 14, 24, 26, 12, 12, 14, 14)):
        ws.column_dimensions[col].width = width
    ws.freeze_panes = "A2"
    info = wb.create_sheet("Instructions")
    info.column_dimensions["A"].width = 110
    for line in [
        "Family Health Central - lab report Excel import",
        "",
        "1. One row per test value. Rows with the same Member + Date + Lab",
        "   are grouped into one report automatically.",
        "2. Member must match a family member name in the app.",
        "3. Date formats accepted: 2026-12-15, 15/12/2026, 15-12-2026,",
        "   or a real Excel date cell.",
        "4. Test names like SGPT, Serum Creatinine, Fasting Blood Sugar",
        "   are matched automatically. Unknown tests save as custom.",
        "5. Value can be a number or text (Negative, Positive, Trace).",
        "   be left blank - typical values are filled in the preview.",
        "6. Delete the 3 example rows before uploading your data.",
        "7. Nothing is saved until you check the preview in the app and",
        "   tap Save. Error rows are highlighted there.",
        "8. Max 2000 rows / 5MB per file. CSV files also work.",
    ]:
        info.append([line])
    info["A1"].font = Font(bold=True, size=14)
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return send_file(
        buf, as_attachment=True,
        download_name="family-health-lab-template.xlsx",
        mimetype="application/vnd.openxmlformats-officedocument"
                 ".spreadsheetml.sheet")


@app.route("/api/reports/excel-preview", methods=["POST"])
def api_reports_excel_preview():
    u, e = require_user()
    if e:
        return e
    f = request.files.get("file")
    if not f or not f.filename:
        return err("File required")
    filename = secure_filename(f.filename)
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if ext not in ("xlsx", "csv"):
        return err("Only .xlsx or .csv files allowed")
    data = f.read(EXCEL_MAX_BYTES + 1)
    if len(data) > EXCEL_MAX_BYTES:
        return err("File too large (max 5MB for Excel import)", 413)
    if not data:
        return err("File is empty")
    if not valid_spreadsheet_content(data, ext):
        return err("File content does not match its type. Upload a real "
                   ".xlsx or .csv file.")
    try:
        raw_rows = _parse_spreadsheet(data, filename)
    except ValueError as exc:
        return err(str(exc))
    if not raw_rows:
        return err("No data rows found under the header row")
    groups = _build_import_preview(get_db(), u, raw_rows)
    return jsonify({
        "filename": filename,
        "groups": groups,
        "total_rows": len(raw_rows),
        "error_rows": sum(1 for g in groups for r in g["rows"]
                          if r["errors"]),
    })


@app.route("/api/reports/excel-import", methods=["POST"])
def api_reports_excel_import():
    u, e = require_user()
    if e:
        return e
    d = body()
    groups = d.get("groups")
    if not isinstance(groups, list) or not groups:
        return err("No report groups to import")
    if sum(len(g.get("rows") or []) for g in groups
           if isinstance(g, dict)) > EXCEL_MAX_ROWS:
        return err("Too many rows (max %d)" % EXCEL_MAX_ROWS)
    conn = get_db()
    original_name = secure_filename(d.get("filename") or "excel-import")
    created, values_saved, skipped = 0, 0, 0
    report_ids, errors = [], []
    for gi, g in enumerate(groups, 1):
        if not isinstance(g, dict):
            errors.append("Group %d: invalid" % gi)
            continue
        rows = g.get("rows") or []
        member_id = to_int(g.get("member_id"))
        report_date = _valid_report_date(g.get("report_date"))
        label = "Group %d (%s %s)" % (
            gi, g.get("member_name") or "?", g.get("report_date") or "?")
        if member_id is None or not conn.execute(
                "SELECT id FROM members WHERE id=?",
                (member_id,)).fetchone():
            skipped += len(rows)
            errors.append(label + ": member missing/unknown, skipped")
            continue
        if not can_access_member(u, member_id):
            skipped += len(rows)
            errors.append(label + ": you can only import your own "
                          "reports, skipped")
            continue
        if not report_date:
            skipped += len(rows)
            errors.append(label + ": valid report date required, skipped")
            continue
        valid_rows = []
        for r in rows:
            clean, row_err = _clean_lab_rows([r], conn)
            if row_err:
                skipped += 1
                errors.append("%s: %s (skipped)" % (label, row_err))
            else:
                valid_rows.extend(clean)
        if not valid_rows:
            errors.append(label + ": no valid values, skipped")
            continue
        lab_name = str(g.get("lab_name")).strip() or None \
            if g.get("lab_name") else None
        try:
            conn.execute("SAVEPOINT excel_report")
            cur = conn.execute(
                "INSERT INTO reports(member_id,report_date,lab_name,"
                "source_type,file_path,original_name,created_at)"
                " VALUES(?,?,?,?,?,?,?)",
                (member_id, report_date, lab_name, "excel", None,
                 original_name, now_iso()))
            _insert_lab_values(conn, cur.lastrowid, valid_rows)
            learn_from_rows(conn, valid_rows, u["id"])
            conn.execute("RELEASE excel_report")
            conn.commit()
        except Exception as exc:
            conn.execute("ROLLBACK TO excel_report")
            conn.execute("RELEASE excel_report")
            conn.commit()
            skipped += len(valid_rows)
            errors.append(label + ": save failed, skipped")
            continue
        created += 1
        values_saved += len(valid_rows)
        report_ids.append(cur.lastrowid)
    return jsonify({
        "ok": True,
        "reports_created": created,
        "values_saved": values_saved,
        "skipped_rows": skipped,
        "report_ids": report_ids,
        "errors": errors,
    }), 201 if created else 200



@app.route("/api/members/<int:member_id>/parameters")
def api_member_parameters(member_id):
    _u, e = require_member_access(member_id)
    if e:
        return e
    conn = get_db()
    out = []
    for r in conn.execute(
            "SELECT lv.parameter, COUNT(*) AS c FROM lab_values lv"
            " JOIN reports rp ON rp.id=lv.report_id"
            " WHERE rp.member_id=?"
            " GROUP BY lv.parameter", (member_id,)).fetchall():
        latest = conn.execute(
            "SELECT lv.*, rp.report_date FROM lab_values lv"
            " JOIN reports rp ON rp.id=lv.report_id"
            " WHERE rp.member_id=? AND lv.parameter=?"
            " ORDER BY rp.report_date DESC, lv.id DESC LIMIT 1",
            (member_id, r["parameter"])).fetchone()
        out.append({
            "parameter": r["parameter"],
            "display_name": latest["display_name"],
            "count": r["c"],
            "latest_value": latest["value"],
            "latest_value_text": latest["value_text"],
            "result_type": latest["result_type"] or "numeric",
            "latest_date": latest["report_date"],
            "unit": latest["unit"],
            "flag": latest["flag"],
        })
    out.sort(key=lambda x: (x["display_name"] or "").lower())
    return jsonify(out)


@app.route("/api/members/<int:member_id>/trends")
def api_member_trends(member_id):
    _u, e = require_member_access(member_id)
    if e:
        return e
    parameter = request.args.get("parameter")
    if not parameter:
        return err("parameter required")
    conn = get_db()
    rows = conn.execute(
        "SELECT lv.*, rp.report_date FROM lab_values lv"
        " JOIN reports rp ON rp.id=lv.report_id"
        " WHERE rp.member_id=? AND lv.parameter=?"
        " ORDER BY rp.report_date, lv.id", (member_id, parameter)).fetchall()
    param = next((p for p in all_lab_params(conn)
                  if p["key"] == parameter), {})
    latest = rows[-1] if rows else None
    return jsonify({
        "parameter": parameter,
        "display_name": (latest["display_name"] if latest
                         else param.get("display", parameter)),
        "unit": latest["unit"] if latest else param.get("unit"),
        "ref_low": latest["ref_low"] if latest else param.get("ref_low"),
        "ref_high": latest["ref_high"] if latest else param.get("ref_high"),
        "result_type": (latest["result_type"] if latest else None)
                       or param.get("type") or "numeric",
        "normal_text": param.get("normal_text"),
        "points": [{"date": r["report_date"], "value": r["value"],
                    "value_text": r["value_text"],
                    "result_type": r["result_type"] or "numeric",
                    "flag": r["flag"]} for r in rows],
    })


# --------------------------------------------------------------------------
# Vitals
# --------------------------------------------------------------------------

def _vitals_averages(conn, member_id):
    def avg(sql, args):
        row = conn.execute(sql, args).fetchone()
        return row

    def since(days):
        return (now_local() - timedelta(days=days)).strftime(
            "%Y-%m-%d %H:%M:%S")

    out = {}
    for label, days in (("7", 7), ("30", 30)):
        r = avg("SELECT AVG(bp_sys) s, AVG(bp_dia) d, COUNT(*) c FROM vitals"
                " WHERE member_id=? AND type='bp' AND recorded_at>=?",
                (member_id, since(days)))
        out["bp_" + label] = {
            "sys": round(r["s"], 1) if r["s"] is not None else None,
            "dia": round(r["d"], 1) if r["d"] is not None else None,
            "count": r["c"]}
        for stype, key in (("fasting", "sugar_fasting"),
                           ("pp", "sugar_pp"), ("random", "sugar_random")):
            r = avg("SELECT AVG(sugar) s, COUNT(*) c FROM vitals"
                    " WHERE member_id=? AND type='sugar' AND sugar_type=?"
                    " AND recorded_at>=?", (member_id, stype, since(days)))
            out["%s_%s" % (key, label)] = {
                "value": round(r["s"], 1) if r["s"] is not None else None,
                "count": r["c"]}
    for vtype, col in (("weight", "weight"), ("spo2", "spo2"),
                       ("temp", "temp")):
        r = _latest_vital(conn, member_id, vtype)
        out[vtype + "_latest"] = r[col] if r else None
    return out


@app.route("/api/members/<int:member_id>/vitals", methods=["GET", "POST"])
def api_vitals(member_id):
    _u, e = require_member_access(member_id)
    if e:
        return e
    conn = get_db()
    if request.method == "POST":
        vals, problem = _vital_values(body())
        if problem:
            return err(problem)
        cols = ["member_id"] + list(vals.keys())
        cur = conn.execute(
            "INSERT INTO vitals(%s) VALUES(%s)"
            % (",".join(cols), ",".join("?" * len(cols))),
            [member_id] + list(vals.values()))
        conn.commit()
        row = conn.execute("SELECT * FROM vitals WHERE id=?",
                           (cur.lastrowid,)).fetchone()
        return jsonify(dict(row)), 201
    q = "SELECT * FROM vitals WHERE member_id=?"
    args = [member_id]
    if request.args.get("type"):
        q += " AND type=?"
        args.append(request.args["type"])
    q += " ORDER BY recorded_at DESC, id DESC LIMIT 500"
    rows = rows_to_dicts(conn.execute(q, args).fetchall())
    return jsonify({"vitals": rows,
                    "averages": _vitals_averages(conn, member_id)})


def _vital_values(d, existing=None):
    """Merge+validate a vital payload. Returns (vals, error)."""
    base = dict(existing) if existing else {}
    vtype = (d.get("type", base.get("type")) or "").strip().lower()
    if vtype not in ("bp", "sugar", "weight", "spo2", "temp"):
        return None, "type must be bp, sugar, weight, spo2 or temp"
    vals = {"type": vtype}
    for f in ("bp_sys", "bp_dia", "pulse", "sugar", "weight", "spo2",
              "temp"):
        raw = d[f] if f in d else base.get(f)
        vals[f] = to_float(raw)
        if f in d and d[f] not in (None, "") and vals[f] is None:
            return None, "%s must be numeric" % f
    required = {"bp": ("bp_sys", "bp_dia"), "sugar": ("sugar",),
                "weight": ("weight",), "spo2": ("spo2",),
                "temp": ("temp",)}[vtype]
    for f in required:
        if vals[f] is None or vals[f] <= 0:
            return None, "%s is required and must be above 0" % f
    if vtype == "bp" and vals["bp_sys"] <= vals["bp_dia"]:
        return None, "Systolic BP must be higher than diastolic BP"
    if vtype == "spo2" and vals["spo2"] > 100:
        return None, "SpO2 cannot be above 100"
    vals["sugar_type"] = d.get("sugar_type", base.get("sugar_type"))
    if vtype == "sugar" and vals["sugar_type"] not in (
            None, "", "fasting", "after_food", "random"):
        return None, "sugar_type must be fasting, after_food or random"
    vals["note"] = d.get("note", base.get("note"))
    recorded = d.get("recorded_at", base.get("recorded_at")) or now_iso()
    recorded = str(recorded).replace("T", " ")[:19]
    if len(recorded) == 10:
        recorded += " " + now_local().strftime("%H:%M:%S")
    try:
        datetime.strptime(recorded, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None, "recorded_at must be a valid date/time"
    vals["recorded_at"] = recorded
    return vals, None


@app.route("/api/vitals/<int:vital_id>", methods=["PUT", "DELETE"])
def api_vital_item(vital_id):
    u, e = require_user()
    if e:
        return e
    conn = get_db()
    row = conn.execute("SELECT * FROM vitals WHERE id=?",
                       (vital_id,)).fetchone()
    if not row:
        return err("Not found", 404)
    if not can_access_member(u, row["member_id"]):
        return err("Forbidden", 403)
    if request.method == "DELETE":
        conn.execute("DELETE FROM vitals WHERE id=?", (vital_id,))
        conn.commit()
        return jsonify({"ok": True})
    vals, problem = _vital_values(body(), existing=row)
    if problem:
        return err(problem)
    sql = ", ".join("%s=?" % f for f in vals)
    conn.execute("UPDATE vitals SET %s WHERE id=?" % sql,
                 list(vals.values()) + [vital_id])
    conn.commit()
    return jsonify(dict(conn.execute(
        "SELECT * FROM vitals WHERE id=?", (vital_id,)).fetchone()))


# --------------------------------------------------------------------------
# Medicines + catalog
# --------------------------------------------------------------------------

def medicine_warnings(conn, member_id, name, generic, exclude_id=None):
    warnings = []
    member = conn.execute("SELECT allergies FROM members WHERE id=?",
                          (member_id,)).fetchone()
    allergies = (member["allergies"] or "") if member else ""
    for allergy in re.split(r"[,;/]", allergies):
        allergy = allergy.strip().lower()
        if len(allergy) >= 3 and (
                allergy in (generic or "").lower()
                or allergy in (name or "").lower()
                or (generic and generic.lower() in allergy)):
            warnings.append(
                "Allergy warning: member lists allergy to '%s'"
                % allergy)
    if generic:
        q = ("SELECT name FROM medicines WHERE member_id=? AND active=1"
             " AND LOWER(TRIM(generic))=LOWER(TRIM(?))")
        args = [member_id, generic]
        if exclude_id:
            q += " AND id<>?"
            args.append(exclude_id)
        for r in conn.execute(q, args).fetchall():
            warnings.append(
                "Duplicate generic: already taking %s (%s)"
                % (r["name"], generic))
    return warnings


def _medicine_from_body(conn, d, member_id, existing=None):
    """Merge request body over existing row; fill from catalog if given."""
    base = dict(existing) if existing else {}
    catalog_id = to_int(d.get("catalog_id"), base.get("catalog_id"))
    cat = None
    if catalog_id:
        cat = conn.execute("SELECT * FROM medicine_catalog WHERE id=?",
                           (catalog_id,)).fetchone()
    def pick(field, cat_field=None, default=None):
        if d.get(field) is not None:
            return d[field]
        if base.get(field) is not None:
            return base[field]
        if cat is not None and cat_field:
            return cat[cat_field]
        return default
    timings = normalize_timings(
        d["timings"] if "timings" in d else base.get("timings"))
    return {
        "member_id": member_id,
        "catalog_id": catalog_id,
        "name": pick("name", "brand"),
        "generic": pick("generic", "generic"),
        "strength": pick("strength", "strength"),
        "form": pick("form", "form"),
        "qty_per_dose": to_float(d.get("qty_per_dose",
                                       base.get("qty_per_dose")), 1),
        "timings": json.dumps(timings),
        "food": pick("food"),
        "doctor": pick("doctor"),
        "start_date": pick("start_date") or today_local().isoformat(),
        "stop_date": d["stop_date"] if "stop_date" in d
                     else base.get("stop_date"),
        "stock": to_float(d.get("stock", base.get("stock")), 0),
        "reminder_on": truthy(d.get("reminder_on",
                                    base.get("reminder_on")), 1),
        "active": truthy(d.get("active", base.get("active")), 1),
    }


@app.route("/api/members/<int:member_id>/medicines",
           methods=["GET", "POST"])
def api_medicines(member_id):
    _u, e = require_member_access(member_id)
    if e:
        return e
    conn = get_db()
    if request.method == "POST":
        d = body()
        vals = _medicine_from_body(conn, d, member_id)
        if not (vals["name"] or "").strip():
            return err("Medicine name required")
        warnings = medicine_warnings(conn, member_id, vals["name"],
                                     vals["generic"])
        if d.get("save_to_database") and (vals["name"] or "").strip():
            exists = conn.execute(
                "SELECT id FROM medicine_catalog WHERE lower(brand)=?"
                " AND coalesce(strength,'')=?",
                (vals["name"].strip().lower(), vals.get("strength") or "")).fetchone()
            if not exists:
                conn.execute(
                    "INSERT INTO medicine_catalog(brand,generic,strength,form,category,custom)"
                    " VALUES(?,?,?,?,?,1)",
                    (vals["name"].strip(), vals.get("generic"), vals.get("strength"),
                     vals.get("form") or "Tablet", d.get("category") or "Other"))
        cols = list(vals.keys())
        cur = conn.execute(
            "INSERT INTO medicines(%s) VALUES(%s)"
            % (",".join(cols), ",".join("?" * len(cols))),
            [vals[c] for c in cols])
        conn.commit()
        row = conn.execute("SELECT * FROM medicines WHERE id=?",
                           (cur.lastrowid,)).fetchone()
        out = medicine_obj(row)
        out["warnings"] = warnings
        return jsonify(out), 201
    rows = conn.execute(
        "SELECT * FROM medicines WHERE member_id=?"
        " ORDER BY active DESC, name", (member_id,)).fetchall()
    return jsonify({"medicines": [medicine_obj(r) for r in rows]})


def _medicine_access(medicine_id):
    u, e = require_user()
    if e:
        return None, None, e
    conn = get_db()
    row = conn.execute("SELECT * FROM medicines WHERE id=?",
                       (medicine_id,)).fetchone()
    if not row:
        return None, None, err("Medicine not found", 404)
    if not can_access_member(u, row["member_id"]):
        return None, None, err("Forbidden", 403)
    return u, row, None


@app.route("/api/medicines/<int:medicine_id>", methods=["PUT", "DELETE"])
def api_medicine_item(medicine_id):
    _u, row, e = _medicine_access(medicine_id)
    if e:
        return e
    conn = get_db()
    if request.method == "DELETE":
        conn.execute("DELETE FROM dose_logs WHERE medicine_id=?",
                     (medicine_id,))
        conn.execute("DELETE FROM medicines WHERE id=?", (medicine_id,))
        conn.commit()
        return jsonify({"ok": True})
    d = body()
    vals = _medicine_from_body(conn, d, row["member_id"], existing=row)
    warnings = medicine_warnings(conn, row["member_id"], vals["name"],
                                 vals["generic"], exclude_id=medicine_id)
    sql = ", ".join("%s=?" % c for c in vals)
    conn.execute("UPDATE medicines SET %s WHERE id=?" % sql,
                 list(vals.values()) + [medicine_id])
    conn.commit()
    out = medicine_obj(conn.execute(
        "SELECT * FROM medicines WHERE id=?", (medicine_id,)).fetchone())
    out["warnings"] = warnings
    return jsonify(out)


@app.route("/api/medicines/<int:medicine_id>/stop", methods=["POST"])
def api_medicine_stop(medicine_id):
    _u, row, e = _medicine_access(medicine_id)
    if e:
        return e
    conn = get_db()
    stop_date = body().get("stop_date") or today_local().isoformat()
    conn.execute("UPDATE medicines SET active=0, stop_date=? WHERE id=?",
                 (stop_date, medicine_id))
    conn.commit()
    return jsonify(medicine_obj(conn.execute(
        "SELECT * FROM medicines WHERE id=?", (medicine_id,)).fetchone()))


@app.route("/api/medicines/<int:medicine_id>/stock", methods=["POST"])
def api_medicine_stock(medicine_id):
    _u, row, e = _medicine_access(medicine_id)
    if e:
        return e
    d = body()
    conn = get_db()
    if d.get("stock") is not None:
        new_stock = max(to_float(d["stock"], 0), 0)
    else:
        new_stock = max((row["stock"] or 0) + to_float(d.get("delta"), 0), 0)
    conn.execute("UPDATE medicines SET stock=? WHERE id=?",
                 (new_stock, medicine_id))
    conn.commit()
    return jsonify(medicine_obj(conn.execute(
        "SELECT * FROM medicines WHERE id=?", (medicine_id,)).fetchone()))


@app.route("/api/catalog", methods=["GET", "POST"])
def api_catalog():
    u, e = require_user()
    if e:
        return e
    conn = get_db()
    if request.method == "POST":
        d = body()
        brand = (d.get("brand") or d.get("name") or "").strip()
        if not brand:
            return err("Brand name required")
        existing = conn.execute(
            "SELECT * FROM medicine_catalog WHERE LOWER(brand)=LOWER(?)"
            " AND COALESCE(strength,'')=COALESCE(?,'')"
            " AND COALESCE(generic,'')=COALESCE(?,'')",
            (brand, d.get("strength"), d.get("generic"))).fetchone()
        if existing:
            return jsonify(dict(existing))
        cur = conn.execute(
            "INSERT INTO medicine_catalog(brand,generic,strength,form,"
            "category,custom) VALUES(?,?,?,?,?,1)",
            (brand, d.get("generic"), d.get("strength"), d.get("form"),
             d.get("category") or "Other"))
        conn.commit()
        row = conn.execute("SELECT * FROM medicine_catalog WHERE id=?",
                           (cur.lastrowid,)).fetchone()
        return jsonify(dict(row)), 201
    q = (request.args.get("q") or "").strip()
    category = (request.args.get("category") or "").strip()
    member_ids = visible_member_ids(conn, u)
    taken_by = {}
    family_ids = []
    if member_ids:
        marks = ",".join("?" * len(member_ids))
        for r in conn.execute(
                "SELECT md.catalog_id, mb.name FROM medicines md"
                " JOIN members mb ON mb.id=md.member_id"
                " WHERE md.active=1 AND md.catalog_id IS NOT NULL"
                " AND md.member_id IN (%s)" % marks, member_ids).fetchall():
            taken_by.setdefault(r["catalog_id"], [])
            if r["name"] not in taken_by[r["catalog_id"]]:
                taken_by[r["catalog_id"]].append(r["name"])
            if r["catalog_id"] not in family_ids:
                family_ids.append(r["catalog_id"])

    def decorate(row):
        item = dict(row)
        item["custom"] = bool(item.get("custom"))
        item["taken_by"] = taken_by.get(item["id"], [])
        return item

    total = conn.execute(
        "SELECT COUNT(*) FROM medicine_catalog").fetchone()[0]
    sql = "SELECT * FROM medicine_catalog WHERE 1=1"
    args = []
    if category:
        sql += " AND category=?"
        args.append(category)
    if q:
        sql += " AND (LOWER(brand) LIKE ? OR LOWER(generic) LIKE ?)"
        like = "%" + q.lower() + "%"
        args += [like, like]
    count = conn.execute(sql.replace("SELECT *", "SELECT COUNT(*)"),
                         args).fetchone()[0]
    if q:
        sql += (" ORDER BY CASE WHEN LOWER(brand) LIKE ? THEN 0"
                " WHEN LOWER(generic) LIKE ? THEN 1 ELSE 2 END,"
                " brand, strength")
        args += [q.lower() + "%", q.lower() + "%"]
    else:
        sql += " ORDER BY brand, strength"
    sql += " LIMIT 60"
    results = [decorate(r) for r in conn.execute(sql, args).fetchall()]
    family = []
    if family_ids:
        marks = ",".join("?" * len(family_ids))
        fam_rows = {r["id"]: r for r in conn.execute(
            "SELECT * FROM medicine_catalog WHERE id IN (%s)" % marks,
            family_ids).fetchall()}
        family = [decorate(fam_rows[i]) for i in family_ids if i in fam_rows]
    frequent = sorted(family, key=lambda x: -len(x["taken_by"]))[:20]
    return jsonify({"count": count, "total": total,
                    "categories": CATEGORIES, "results": results,
                    "family": family, "frequent": frequent})


@app.route("/api/catalog/<int:catalog_id>", methods=["PUT", "DELETE"])
def api_catalog_item(catalog_id):
    _u, e = require_user()
    if e:
        return e
    conn = get_db()
    row = conn.execute("SELECT * FROM medicine_catalog WHERE id=?",
                       (catalog_id,)).fetchone()
    if not row:
        return err("Not found", 404)
    if not row["custom"]:
        return err("Seeded catalog entries cannot be edited or deleted; "
                   "add a custom entry instead", 403)
    if request.method == "DELETE" and not is_admin(_u):
        return err("Admin only", 403)
    if request.method == "PUT":
        d = body()
        brand = (d.get("brand", d.get("name", row["brand"])) or "").strip()
        if not brand:
            return err("Brand name required")
        vals = {"brand": brand,
                "generic": d.get("generic", row["generic"]),
                "strength": d.get("strength", row["strength"]),
                "form": d.get("form", row["form"]),
                "category": d.get("category", row["category"]) or "Other"}
        clash = conn.execute(
            "SELECT id FROM medicine_catalog WHERE id<>?"
            " AND LOWER(brand)=LOWER(?)"
            " AND COALESCE(strength,'')=COALESCE(?,'')"
            " AND COALESCE(generic,'')=COALESCE(?,'')",
            (catalog_id, brand, vals["strength"],
             vals["generic"])).fetchone()
        if clash:
            return err("Another catalog entry with same brand, strength "
                       "and generic already exists", 409)
        sql = ", ".join("%s=?" % f for f in vals)
        conn.execute("UPDATE medicine_catalog SET %s WHERE id=?" % sql,
                     list(vals.values()) + [catalog_id])
        conn.commit()
        out = dict(conn.execute(
            "SELECT * FROM medicine_catalog WHERE id=?",
            (catalog_id,)).fetchone())
        out["custom"] = bool(out.get("custom"))
        return jsonify(out)
    conn.execute("UPDATE medicines SET catalog_id=NULL WHERE catalog_id=?",
                 (catalog_id,))
    conn.execute("DELETE FROM medicine_catalog WHERE id=?", (catalog_id,))
    conn.commit()
    return jsonify({"ok": True})


# --------------------------------------------------------------------------
# Doctor visits + test dues
# --------------------------------------------------------------------------

@app.route("/api/members/<int:member_id>/visits", methods=["GET", "POST"])
def api_visits(member_id):
    _u, e = require_member_access(member_id)
    if e:
        return e
    conn = get_db()
    if request.method == "POST":
        d = body()
        cur = conn.execute(
            "INSERT INTO doctor_visits(member_id,visit_date,doctor,"
            "speciality,problem,advice,next_visit,document_id,cost)"
            " VALUES(?,?,?,?,?,?,?,?,?)",
            (member_id, d.get("visit_date") or today_local().isoformat(),
             d.get("doctor"), d.get("speciality") or d.get("hospital"),
             d.get("problem") or d.get("reason") or d.get("diagnosis"),
             d.get("advice") or d.get("prescription") or d.get("notes"),
             d.get("next_visit"),
             to_int(d.get("document_id")), to_float(d.get("cost"))))
        conn.commit()
        row = conn.execute("SELECT * FROM doctor_visits WHERE id=?",
                           (cur.lastrowid,)).fetchone()
        return jsonify(dict(row)), 201
    rows = rows_to_dicts(conn.execute(
        "SELECT * FROM doctor_visits WHERE member_id=?"
        " ORDER BY visit_date DESC, id DESC", (member_id,)).fetchall())
    for r in rows:
        r["hospital"] = r.get("speciality")
        r["reason"] = r.get("problem")
        r["diagnosis"] = ""
        r["prescription"] = r.get("advice")
        r["notes"] = ""
    return jsonify({"visits": rows})


@app.route("/api/visits/<int:visit_id>", methods=["PUT", "DELETE"])
def api_visit_item(visit_id):
    u, e = require_user()
    if e:
        return e
    conn = get_db()
    row = conn.execute("SELECT * FROM doctor_visits WHERE id=?",
                       (visit_id,)).fetchone()
    if not row:
        return err("Not found", 404)
    if not can_access_member(u, row["member_id"]):
        return err("Forbidden", 403)
    if request.method == "DELETE":
        conn.execute("DELETE FROM doctor_visits WHERE id=?", (visit_id,))
        conn.commit()
        return jsonify({"ok": True})
    d = body()
    vals = {
        "visit_date": d.get("visit_date", d.get("date", row["visit_date"])),
        "doctor": d.get("doctor", row["doctor"]),
        "speciality": d.get("speciality",
                            d.get("hospital", row["speciality"])),
        "problem": d.get("problem",
                         d.get("reason",
                               d.get("diagnosis", row["problem"]))),
        "advice": d.get("advice",
                        d.get("prescription",
                              d.get("notes", row["advice"]))),
        "next_visit": d["next_visit"] if "next_visit" in d
                      else row["next_visit"],
        "document_id": to_int(d["document_id"]) if "document_id" in d
                       else row["document_id"],
        "cost": to_float(d["cost"]) if "cost" in d else row["cost"],
    }
    if not parse_date(vals["visit_date"]):
        return err("visit_date must be a valid date")
    if vals["next_visit"] and not parse_date(vals["next_visit"]):
        return err("next_visit must be a valid date")
    if "cost" in d and d["cost"] not in (None, "") \
            and vals["cost"] is None:
        return err("cost must be numeric")
    if vals["cost"] is not None and vals["cost"] < 0:
        return err("cost cannot be negative")
    sql = ", ".join("%s=?" % f for f in vals)
    conn.execute("UPDATE doctor_visits SET %s WHERE id=?" % sql,
                 list(vals.values()) + [visit_id])
    conn.commit()
    out = dict(conn.execute("SELECT * FROM doctor_visits WHERE id=?",
                            (visit_id,)).fetchone())
    out["hospital"] = out.get("speciality")
    out["reason"] = out.get("problem")
    out["prescription"] = out.get("advice")
    return jsonify(out)


@app.route("/api/members/<int:member_id>/test-dues",
           methods=["GET", "POST"])
def api_test_dues(member_id):
    _u, e = require_member_access(member_id)
    if e:
        return e
    conn = get_db()
    if request.method == "POST":
        d = body()
        if not ((d.get("test_name") or d.get("title") or "")).strip():
            return err("Test name required")
        repeat_map = {"monthly": 1, "3_months": 3, "6_months": 6, "yearly": 12, "": 0}
        interval = to_int(d.get("interval_months"), repeat_map.get(d.get("repeat") or "", 12))
        last_done = d.get("last_done")
        next_due = d.get("next_due") or d.get("due_date")
        if not next_due and last_done and parse_date(last_done):
            next_due = add_months(parse_date(last_done),
                                  interval).isoformat()
        cur = conn.execute(
            "INSERT INTO test_dues(member_id,test_name,interval_months,"
            "last_done,next_due,active) VALUES(?,?,?,?,?,?)",
            (member_id, (d.get("test_name") or d.get("title")).strip(), interval, last_done,
             next_due, truthy(d.get("active"), 1)))
        conn.commit()
        row = conn.execute("SELECT * FROM test_dues WHERE id=?",
                           (cur.lastrowid,)).fetchone()
        return jsonify(dict(row)), 201
    rows = rows_to_dicts(conn.execute(
        "SELECT * FROM test_dues WHERE member_id=?"
        " ORDER BY active DESC, next_due", (member_id,)).fetchall())
    for r in rows:
        r["title"] = r.get("test_name")
        r["due_date"] = r.get("next_due")
        r["done"] = not r.get("active")
        r["note"] = ""
    return jsonify({"test_dues": rows})


def _test_due_access(test_due_id):
    u, e = require_user()
    if e:
        return None, None, e
    conn = get_db()
    row = conn.execute("SELECT * FROM test_dues WHERE id=?",
                       (test_due_id,)).fetchone()
    if not row:
        return None, None, err("Not found", 404)
    if not can_access_member(u, row["member_id"]):
        return None, None, err("Forbidden", 403)
    return u, row, None


@app.route("/api/test-dues/<int:test_due_id>", methods=["PUT", "DELETE"])
def api_test_due_item(test_due_id):
    _u, row, e = _test_due_access(test_due_id)
    if e:
        return e
    conn = get_db()
    if request.method == "DELETE":
        conn.execute("DELETE FROM test_dues WHERE id=?", (test_due_id,))
        conn.commit()
        return jsonify({"ok": True})
    d = body()
    updates = {}
    for f in ("test_name", "interval_months", "last_done", "next_due",
              "active"):
        if f in d:
            updates[f] = (truthy(d[f]) if f == "active"
                          else to_int(d[f]) if f == "interval_months"
                          else d[f])
    if updates:
        sql = ", ".join("%s=?" % f for f in updates)
        conn.execute("UPDATE test_dues SET %s WHERE id=?" % sql,
                     list(updates.values()) + [test_due_id])
        conn.commit()
    return jsonify(dict(conn.execute(
        "SELECT * FROM test_dues WHERE id=?", (test_due_id,)).fetchone()))


@app.route("/api/test-dues/<int:test_due_id>/done", methods=["POST"])
def api_test_due_done(test_due_id):
    _u, row, e = _test_due_access(test_due_id)
    if e:
        return e
    conn = get_db()
    done_date = parse_date(body().get("date")) or today_local()
    interval = row["interval_months"]
    if interval:
        conn.execute(
            "UPDATE test_dues SET last_done=?, next_due=? WHERE id=?",
            (done_date.isoformat(), add_months(done_date, interval).isoformat(), test_due_id))
    else:
        conn.execute(
            "UPDATE test_dues SET last_done=?, active=0 WHERE id=?",
            (done_date.isoformat(), test_due_id))
    conn.commit()
    return jsonify(dict(conn.execute(
        "SELECT * FROM test_dues WHERE id=?", (test_due_id,)).fetchone()))



# --------------------------------------------------------------------------
# Human vaccinations
# --------------------------------------------------------------------------

VACCINATION_FIELDS = ("vaccine_name", "dose_label", "date_given",
                      "next_due_date", "hospital", "batch_no", "notes")


def vaccination_obj(conn, row):
    v = dict(row)
    today = today_local()
    due = parse_date(v.get("next_due_date") or "")
    v["days_until_due"] = (due - today).days if due else None
    if not due:
        v["status"] = "no_due"
    elif due < today:
        v["status"] = "overdue"
    elif (due - today).days <= 30:
        v["status"] = "due_soon"
    else:
        v["status"] = "upcoming"
    v["document_title"] = None
    if v.get("document_id"):
        doc = conn.execute("SELECT title, original_name FROM documents"
                           " WHERE id=?", (v["document_id"],)).fetchone()
        if doc:
            v["document_title"] = doc[0] or doc[1]
    return v


def _vaccination_payload():
    if request.files.get("file") or request.form:
        return dict(request.form)
    return body()


def _vaccination_values(d, base=None):
    """Validate + normalise; returns (values, error_response)."""
    base = dict(base) if base else {}
    vals = {}
    for f in VACCINATION_FIELDS:
        if f in d:
            v = d[f]
            vals[f] = v.strip() if isinstance(v, str) else v
            if vals[f] == "":
                vals[f] = None
        elif base:
            vals[f] = base.get(f)
    name = vals.get("vaccine_name")
    if not name:
        return None, err("Vaccine name required")
    given = parse_date(vals.get("date_given") or "")
    if not given:
        return None, err("Date given required (valid date)")
    vals["date_given"] = given.isoformat()
    if vals.get("next_due_date"):
        due = parse_date(vals["next_due_date"])
        if not due:
            return None, err("Next due date must be a valid date")
        if due < given:
            return None, err(
                "Next due date cannot be before the date given")
        vals["next_due_date"] = due.isoformat()
    else:
        vals["next_due_date"] = None
    return vals, None


def _vaccination_document(conn, member_id, d, base_document_id,
                          vaccine_name, date_given):
    """Resolve certificate link: uploaded file > document_id > keep base.

    Returns (document_id, error_response). Upload creates a document
    record for the member; linking requires the document to belong to
    the same member. remove_document=1 unlinks (document kept)."""
    f = request.files.get("file")
    if f and f.filename:
        if not allowed_file(f.filename) or not valid_file_content(f):
            return None, err("Only real PDF, JPG, PNG or WEBP files "
                             "allowed (content must match the type)")
        stored, original = save_upload(f, DOCUMENTS_DIR)
        cur = conn.execute(
            "INSERT INTO documents(member_id,pet_id,doc_type,title,"
            "file_path,original_name,doc_date,created_at)"
            " VALUES(?,NULL,?,?,?,?,?,?)",
            (member_id, "Vaccination certificate",
             "%s vaccination certificate" % vaccine_name,
             "uploads/documents/" + stored, original,
             date_given, now_iso()))
        return cur.lastrowid, None
    if str(d.get("remove_document") or "") in ("1", "true", "True"):
        return None, None
    if "document_id" in d and d.get("document_id") not in (None, ""):
        doc_id = to_int(d.get("document_id"))
        doc = conn.execute("SELECT member_id FROM documents WHERE id=?",
                           (doc_id,)).fetchone() if doc_id else None
        if not doc:
            return None, err("Certificate document not found", 404)
        if doc[0] != member_id:
            return None, err(
                "Certificate document belongs to another member", 403)
        return doc_id, None
    if "document_id" in d:
        return None, None
    return base_document_id, None


@app.route("/api/members/<int:member_id>/vaccinations",
           methods=["GET", "POST"])
def api_vaccinations(member_id):
    _u, e = require_member_access(member_id)
    if e:
        return e
    conn = get_db()
    if not conn.execute("SELECT id FROM members WHERE id=?",
                        (member_id,)).fetchone():
        return err("Member not found", 404)
    if request.method == "POST":
        d = _vaccination_payload()
        vals, e = _vaccination_values(d)
        if e:
            return e
        doc_id, e = _vaccination_document(
            conn, member_id, d, None, vals["vaccine_name"],
            vals["date_given"])
        if e:
            return e
        vals["document_id"] = doc_id
        vals["member_id"] = member_id
        vals["created_at"] = now_iso()
        vals["updated_at"] = vals["created_at"]
        cols = list(vals.keys())
        cur = conn.execute(
            "INSERT INTO vaccinations(%s) VALUES(%s)"
            % (",".join(cols), ",".join("?" * len(cols))),
            [vals[c] for c in cols])
        conn.commit()
        row = conn.execute("SELECT * FROM vaccinations WHERE id=?",
                           (cur.lastrowid,)).fetchone()
        return jsonify(vaccination_obj(conn, row)), 201
    rows = conn.execute(
        "SELECT * FROM vaccinations WHERE member_id=?"
        " ORDER BY (next_due_date IS NULL), next_due_date,"
        " date_given DESC, id DESC", (member_id,)).fetchall()
    return jsonify({"vaccinations": [vaccination_obj(conn, r)
                                     for r in rows]})


def _vaccination_access(vaccination_id):
    u, e = require_user()
    if e:
        return None, None, e
    conn = get_db()
    row = conn.execute("SELECT * FROM vaccinations WHERE id=?",
                       (vaccination_id,)).fetchone()
    if not row:
        return None, None, err("Vaccination not found", 404)
    if not can_access_member(u, row["member_id"]):
        return None, None, err("Forbidden", 403)
    return u, row, None


@app.route("/api/vaccinations/<int:vaccination_id>",
           methods=["PUT", "DELETE"])
def api_vaccination_item(vaccination_id):
    _u, row, e = _vaccination_access(vaccination_id)
    if e:
        return e
    conn = get_db()
    if request.method == "DELETE":
        conn.execute("DELETE FROM vaccinations WHERE id=?",
                     (vaccination_id,))
        conn.commit()
        return jsonify({"ok": True})
    d = _vaccination_payload()
    vals, e = _vaccination_values(d, base=row)
    if e:
        return e
    doc_id, e = _vaccination_document(
        conn, row["member_id"], d, row["document_id"],
        vals["vaccine_name"], vals["date_given"])
    if e:
        return e
    vals["document_id"] = doc_id
    vals["updated_at"] = now_iso()
    sql = ", ".join("%s=?" % k for k in vals)
    conn.execute("UPDATE vaccinations SET %s WHERE id=?" % sql,
                 list(vals.values()) + [vaccination_id])
    conn.commit()
    out = conn.execute("SELECT * FROM vaccinations WHERE id=?",
                       (vaccination_id,)).fetchone()
    return jsonify(vaccination_obj(conn, out))


# --------------------------------------------------------------------------
# Documents
# --------------------------------------------------------------------------

@app.route("/api/documents", methods=["GET", "POST"])
def api_documents():
    u, e = require_user()
    if e:
        return e
    conn = get_db()
    if request.method == "POST":
        member_id = to_int(request.form.get("member_id"))
        pet_id = to_int(request.form.get("pet_id"))
        if member_id is None and pet_id is None:
            return err("member_id or pet_id required")
        if member_id is not None and not can_access_member(u, member_id):
            return err("Forbidden", 403)
        f = request.files.get("file")
        if not f or not f.filename:
            return err("File required")
        if not allowed_file(f.filename) or not valid_file_content(f):
            return err("Only real PDF, JPG, PNG or WEBP files allowed "
                       "(content must match the type)")
        stored, original = save_upload(f, DOCUMENTS_DIR)
        cur = conn.execute(
            "INSERT INTO documents(member_id,pet_id,doc_type,title,"
            "file_path,original_name,doc_date,created_at)"
            " VALUES(?,?,?,?,?,?,?,?)",
            (member_id, pet_id, request.form.get("doc_type"),
             request.form.get("title") or original,
             "uploads/documents/" + stored, original,
             request.form.get("doc_date"), now_iso()))
        conn.commit()
        row = dict(conn.execute("SELECT * FROM documents WHERE id=?",
                                (cur.lastrowid,)).fetchone())
        row.pop("file_path", None)
        return jsonify(row), 201
    member_id = to_int(request.args.get("member_id"))
    pet_id = to_int(request.args.get("pet_id"))
    if member_id is not None:
        if not can_access_member(u, member_id):
            return err("Forbidden", 403)
        rows = conn.execute(
            "SELECT * FROM documents WHERE member_id=?"
            " ORDER BY doc_date DESC, id DESC", (member_id,)).fetchall()
    elif pet_id is not None:
        rows = conn.execute(
            "SELECT * FROM documents WHERE pet_id=?"
            " ORDER BY doc_date DESC, id DESC", (pet_id,)).fetchall()
    elif is_admin(u):
        rows = conn.execute(
            "SELECT * FROM documents ORDER BY id DESC LIMIT 500").fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM documents WHERE member_id=? OR pet_id IS NOT NULL"
            " ORDER BY id DESC LIMIT 500", (u["member_id"],)).fetchall()
    out = []
    for r in rows:
        doc = dict(r)
        doc.pop("file_path", None)
        out.append(doc)
    return jsonify({"documents": out})


def _document_access(document_id):
    u, e = require_user()
    if e:
        return None, None, e
    conn = get_db()
    row = conn.execute("SELECT * FROM documents WHERE id=?",
                       (document_id,)).fetchone()
    if not row:
        return None, None, err("Document not found", 404)
    if row["member_id"] is not None and not can_access_member(
            u, row["member_id"]):
        return None, None, err("Forbidden", 403)
    return u, row, None


@app.route("/api/documents/<int:document_id>/file")
def api_document_file(document_id):
    _u, row, e = _document_access(document_id)
    if e:
        return e
    p = safe_data_path(row["file_path"])
    if not p or not p.is_file():
        return err("File not found", 404)
    return send_file(str(p), as_attachment=True,
                     download_name=row["original_name"] or p.name)


@app.route("/api/documents/<int:document_id>", methods=["PUT", "DELETE"])
def api_document_item(document_id):
    u, row, e = _document_access(document_id)
    if e:
        return e
    conn = get_db()
    if request.method == "DELETE":
        p = safe_data_path(row["file_path"])
        try:
            if p and p.is_file():
                p.unlink()
        except OSError:
            pass
        conn.execute(
            "UPDATE vaccinations SET document_id=NULL WHERE document_id=?",
            (document_id,))
        conn.execute("DELETE FROM documents WHERE id=?", (document_id,))
        conn.commit()
        return jsonify({"ok": True})
    # JSON metadata edit, or multipart when replacing the file.
    if request.files.get("file") or request.form:
        d = dict(request.form)
    else:
        d = body()
    member_id = (to_int(d["member_id"]) if d.get("member_id") not in
                 (None, "") else None if "member_id" in d
                 else row["member_id"])
    pet_id = (to_int(d["pet_id"]) if d.get("pet_id") not in (None, "")
              else None if "pet_id" in d else row["pet_id"])
    # Reassigning to a member: admin any, member only self. Pet docs are
    # family-visible, so member may move own doc to a pet and back to self.
    if member_id is not None and not can_access_member(u, member_id):
        return err("Forbidden", 403)
    if member_id is None and pet_id is None:
        return err("member_id or pet_id required")
    if member_id is not None and not conn.execute(
            "SELECT id FROM members WHERE id=?", (member_id,)).fetchone():
        return err("Member not found", 404)
    if pet_id is not None and not conn.execute(
            "SELECT id FROM pets WHERE id=?", (pet_id,)).fetchone():
        return err("Pet not found", 404)
    title = (d.get("title", row["title"]) or "").strip()
    if not title:
        return err("Title required")
    doc_date = d["doc_date"] if "doc_date" in d else row["doc_date"]
    if doc_date and not parse_date(doc_date):
        return err("doc_date must be a valid date")
    vals = {"member_id": member_id, "pet_id": pet_id,
            "doc_type": d.get("doc_type", row["doc_type"]),
            "title": title, "doc_date": doc_date or None}
    f = request.files.get("file")
    old_path = row["file_path"]
    if f and f.filename:
        if not allowed_file(f.filename) or not valid_file_content(f):
            return err("Only real PDF, JPG, PNG or WEBP files allowed "
                       "(content must match the type)")
        stored, original = save_upload(f, DOCUMENTS_DIR)
        vals["file_path"] = "uploads/documents/" + stored
        vals["original_name"] = original
    sql = ", ".join("%s=?" % k for k in vals)
    conn.execute("UPDATE documents SET %s WHERE id=?" % sql,
                 list(vals.values()) + [document_id])
    conn.commit()
    if "file_path" in vals and old_path != vals["file_path"]:
        p_old = safe_data_path(old_path)
        try:
            if p_old and p_old.is_file():
                p_old.unlink()
        except OSError:
            pass
    out = dict(conn.execute("SELECT * FROM documents WHERE id=?",
                            (document_id,)).fetchone())
    out.pop("file_path", None)
    return jsonify(out)


# --------------------------------------------------------------------------
# Pets
# --------------------------------------------------------------------------

PET_FIELDS = ["name", "species", "breed", "sex", "dob", "weight", "colour",
              "microchip", "neutered", "allergies", "conditions", "food",
              "vet_name", "vet_phone", "emergency_vet", "archived"]


@app.route("/api/pets", methods=["GET", "POST"])
def api_pets():
    u, e = require_user()
    if e:
        return e
    conn = get_db()
    if request.method == "POST":
        d = body()
        if not (d.get("name") or "").strip():
            return err("Pet name required")
        vals = {f: d.get(f) for f in PET_FIELDS}
        vals["name"] = d["name"].strip()
        vals["weight"] = to_float(d.get("weight"))
        vals["neutered"] = truthy(d.get("neutered"))
        vals["archived"] = truthy(d.get("archived"))
        cols = list(vals.keys())
        cur = conn.execute(
            "INSERT INTO pets(%s) VALUES(%s)"
            % (",".join(cols), ",".join("?" * len(cols))),
            [vals[c] for c in cols])
        conn.commit()
        row = conn.execute("SELECT * FROM pets WHERE id=?",
                           (cur.lastrowid,)).fetchone()
        return jsonify(pet_obj(row)), 201
    rows = conn.execute(
        "SELECT * FROM pets ORDER BY archived, name").fetchall()
    return jsonify({"pets": [pet_obj(r) for r in rows]})


@app.route("/api/pets/<int:pet_id>", methods=["PUT", "DELETE"])
def api_pet_item(pet_id):
    u, e = require_user()
    if e:
        return e
    conn = get_db()
    row = conn.execute("SELECT * FROM pets WHERE id=?",
                       (pet_id,)).fetchone()
    if not row:
        return err("Pet not found", 404)
    if request.method == "DELETE":
        if not is_admin(u):
            return err("Admin only", 403)
        for r in conn.execute(
                "SELECT file_path FROM documents WHERE pet_id=?",
                (pet_id,)).fetchall():
            p = safe_data_path(r[0])
            try:
                if p and p.is_file():
                    p.unlink()
            except OSError:
                pass
        conn.execute("DELETE FROM documents WHERE pet_id=?", (pet_id,))
        conn.execute("DELETE FROM pet_logs WHERE pet_id=?", (pet_id,))
        conn.execute("DELETE FROM custom_reminders WHERE pet_id=?", (pet_id,))
        conn.execute("DELETE FROM pets WHERE id=?", (pet_id,))
        conn.commit()
        return jsonify({"ok": True})
    d = body()
    if "archived" in d and not is_admin(u):
        return err("Admin only", 403)
    updates = {}
    for f in PET_FIELDS:
        if f in d:
            if f in ("neutered", "archived"):
                updates[f] = truthy(d[f])
            elif f == "weight":
                updates[f] = to_float(d[f])
            else:
                updates[f] = d[f]
    if updates:
        sql = ", ".join("%s=?" % f for f in updates)
        conn.execute("UPDATE pets SET %s WHERE id=?" % sql,
                     list(updates.values()) + [pet_id])
        conn.commit()
    return jsonify(pet_obj(conn.execute(
        "SELECT * FROM pets WHERE id=?", (pet_id,)).fetchone()))


@app.route("/api/pets/<int:pet_id>/logs", methods=["GET", "POST"])
def api_pet_logs(pet_id):
    _u, e = require_user()
    if e:
        return e
    conn = get_db()
    if not conn.execute("SELECT id FROM pets WHERE id=?",
                        (pet_id,)).fetchone():
        return err("Pet not found", 404)
    if request.method == "POST":
        d = body()
        log_type = (d.get("log_type") or d.get("type") or "note").strip()
        if log_type == "vet_visit":
            log_type = "vet"
        if log_type not in ("vaccination", "deworming", "tick", "vet",
                            "medicine", "weight", "note"):
            return err("Invalid log_type")
        details = d.get("details")
        if details is not None and not isinstance(details, str):
            details = json.dumps(details)
        cur = conn.execute(
            "INSERT INTO pet_logs(pet_id,log_type,title,log_date,next_due,"
            "details,document_id) VALUES(?,?,?,?,?,?,?)",
            (pet_id, log_type, d.get("title"),
             d.get("log_date") or today_local().isoformat(),
             d.get("next_due"), details, to_int(d.get("document_id"))))
        conn.commit()
        row = dict(conn.execute("SELECT * FROM pet_logs WHERE id=?",
                                (cur.lastrowid,)).fetchone())
        return jsonify(_pet_log_obj(row)), 201
    q = "SELECT * FROM pet_logs WHERE pet_id=?"
    args = [pet_id]
    if request.args.get("type"):
        q += " AND log_type=?"
        args.append(request.args["type"])
    q += " ORDER BY log_date DESC, id DESC"
    rows = [dict(r) for r in conn.execute(q, args).fetchall()]
    return jsonify({"logs": [_pet_log_obj(r) for r in rows]})


def _pet_log_obj(row):
    if row.get("details"):
        try:
            row["details"] = json.loads(row["details"])
        except (ValueError, TypeError):
            pass
    return row


@app.route("/api/pet-logs/<int:log_id>", methods=["PUT", "DELETE"])
def api_pet_log_item(log_id):
    _u, e = require_user()
    if e:
        return e
    conn = get_db()
    row = conn.execute("SELECT * FROM pet_logs WHERE id=?",
                       (log_id,)).fetchone()
    if not row:
        return err("Not found", 404)
    if request.method == "DELETE":
        conn.execute("DELETE FROM pet_logs WHERE id=?", (log_id,))
        conn.commit()
        return jsonify({"ok": True})
    d = body()
    log_type = (d.get("log_type", d.get("type", row["log_type"]))
                or "").strip()
    if log_type == "vet_visit":
        log_type = "vet"
    if log_type not in ("vaccination", "deworming", "tick", "vet",
                        "medicine", "weight", "note"):
        return err("Invalid log_type")
    log_date = d.get("log_date", d.get("date", row["log_date"]))
    if not parse_date(log_date):
        return err("log_date must be a valid date")
    next_due = d["next_due"] if "next_due" in d else row["next_due"]
    if next_due and not parse_date(next_due):
        return err("next_due must be a valid date")
    details = d["details"] if "details" in d else row["details"]
    if details is not None and not isinstance(details, str):
        details = json.dumps(details)
    pet_id = to_int(d["pet_id"]) if d.get("pet_id") not in (None, "") \
        else row["pet_id"]
    if not conn.execute("SELECT id FROM pets WHERE id=?",
                        (pet_id,)).fetchone():
        return err("Pet not found", 404)
    vals = {"pet_id": pet_id, "log_type": log_type,
            "title": d.get("title", row["title"]),
            "log_date": log_date, "next_due": next_due or None,
            "details": details,
            "document_id": to_int(d["document_id"])
                           if "document_id" in d else row["document_id"]}
    sql = ", ".join("%s=?" % k for k in vals)
    conn.execute("UPDATE pet_logs SET %s WHERE id=?" % sql,
                 list(vals.values()) + [log_id])
    conn.commit()
    return jsonify(_pet_log_obj(dict(conn.execute(
        "SELECT * FROM pet_logs WHERE id=?", (log_id,)).fetchone())))


# --------------------------------------------------------------------------
# Reminders / doses
# --------------------------------------------------------------------------

def record_dose(conn, medicine_id, slot, dose_date, action):
    """Upsert a dose log; stock deducted once for taken. Returns med dict."""
    med = conn.execute("SELECT * FROM medicines WHERE id=?",
                       (medicine_id,)).fetchone()
    if not med:
        return None
    existing = conn.execute(
        "SELECT * FROM dose_logs WHERE medicine_id=? AND slot=?"
        " AND dose_date=?", (medicine_id, slot, dose_date)).fetchone()
    qty = med["qty_per_dose"] or 1
    stock = med["stock"] or 0
    was_taken = bool(existing) and existing["action"] == "taken"
    if action == "taken" and not was_taken:
        stock = max(stock - qty, 0)
    elif action != "taken" and was_taken:
        stock = stock + qty
    snoozed_until = None
    if action == "snooze":
        snoozed_until = (now_local() + timedelta(minutes=30)).strftime(
            "%Y-%m-%d %H:%M:%S")
    conn.execute(
        "INSERT INTO dose_logs(medicine_id,member_id,slot,dose_date,action,"
        "snoozed_until,created_at) VALUES(?,?,?,?,?,?,?)"
        " ON CONFLICT(medicine_id,slot,dose_date) DO UPDATE SET"
        " action=excluded.action, snoozed_until=excluded.snoozed_until,"
        " created_at=excluded.created_at",
        (medicine_id, med["member_id"], slot, dose_date, action,
         snoozed_until, now_iso()))
    conn.execute("UPDATE medicines SET stock=? WHERE id=?",
                 (stock, medicine_id))
    conn.commit()
    out = medicine_obj(conn.execute(
        "SELECT * FROM medicines WHERE id=?", (medicine_id,)).fetchone())
    out["dose"] = {"medicine_id": medicine_id, "slot": slot,
                   "date": dose_date, "action": action,
                   "snoozed_until": snoozed_until}
    return out


@app.route("/api/reminders/dose", methods=["POST"])
def api_reminders_dose():
    u, e = require_user()
    if e:
        return e
    d = body()
    medicine_id = to_int(d.get("medicine_id"))
    slot = (d.get("slot") or "").strip().lower()
    action = (d.get("action") or "").strip().lower()
    dose_date = d.get("date") or today_local().isoformat()
    if medicine_id is None or not slot:
        return err("medicine_id and slot required")
    if action not in ("taken", "skip", "snooze"):
        return err("action must be taken, skip or snooze")
    conn = get_db()
    med = conn.execute("SELECT * FROM medicines WHERE id=?",
                       (medicine_id,)).fetchone()
    if not med:
        return err("Medicine not found", 404)
    if not can_access_member(u, med["member_id"]):
        return err("Forbidden", 403)
    return jsonify(record_dose(conn, medicine_id, slot, dose_date, action))


@app.route("/api/reminders/dose-history")
def api_dose_history():
    u, e = require_user()
    if e:
        return e
    conn = get_db()
    member_id = to_int(request.args.get("member_id"))
    if member_id is not None:
        if not can_access_member(u, member_id):
            return err("Forbidden", 403)
        member_ids = [member_id]
    else:
        member_ids = visible_member_ids(conn, u)
    if not member_ids:
        return jsonify({"dose_logs": []})
    marks = ",".join("?" * len(member_ids))
    rows = conn.execute(
        "SELECT dl.*, md.name AS medicine, md.strength,"
        " md.qty_per_dose AS qty, mb.name AS member_name"
        " FROM dose_logs dl"
        " LEFT JOIN medicines md ON md.id=dl.medicine_id"
        " LEFT JOIN members mb ON mb.id=dl.member_id"
        " WHERE dl.member_id IN (%s)"
        " ORDER BY dl.dose_date DESC, dl.id DESC LIMIT 100" % marks,
        member_ids).fetchall()
    return jsonify({"dose_logs": rows_to_dicts(rows)})


@app.route("/api/reminders/dose/<int:log_id>", methods=["DELETE"])
def api_dose_undo(log_id):
    """Undo a dose log; undoing Taken restores stock exactly once."""
    u, e = require_user()
    if e:
        return e
    conn = get_db()
    conn.execute("BEGIN IMMEDIATE")
    try:
        row = conn.execute("SELECT * FROM dose_logs WHERE id=?",
                           (log_id,)).fetchone()
        if not row:
            conn.rollback()
            return err("Dose log not found", 404)
        if not can_access_member(u, row["member_id"]):
            conn.rollback()
            return err("Forbidden", 403)
        restored = 0
        if row["action"] == "taken":
            med = conn.execute("SELECT * FROM medicines WHERE id=?",
                               (row["medicine_id"],)).fetchone()
            if med:
                restored = med["qty_per_dose"] or 1
                conn.execute(
                    "UPDATE medicines SET stock=? WHERE id=?",
                    ((med["stock"] or 0) + restored, med["id"]))
        conn.execute("DELETE FROM dose_logs WHERE id=?", (log_id,))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return jsonify({"ok": True, "undone_action": row["action"],
                    "stock_restored": restored})


def _next_custom_occurrence(remind_at, repeat):
    """Next occurrence datetime (naive local) for a custom reminder."""
    try:
        dt = datetime.fromisoformat(str(remind_at).replace("T", " ")[:19])
    except (ValueError, TypeError):
        return None
    if repeat in ("daily", "weekly", "monthly", "yearly"):
        today_start = datetime.combine(today_local(), datetime.min.time())
        guard = 0
        while dt < today_start and guard < 1000:
            if repeat == "daily":
                dt += timedelta(days=1)
            elif repeat == "weekly":
                dt += timedelta(weeks=1)
            elif repeat == "yearly":
                dt = datetime.combine(add_months(dt.date(), 12), dt.time())
            else:
                dt = datetime.combine(add_months(dt.date(), 1), dt.time())
            guard += 1
    return dt


@app.route("/api/reminders")
def api_reminders():
    u, e = require_user()
    if e:
        return e
    conn = get_db()
    member_ids = visible_member_ids(conn, u)
    today = today_local()
    today_s = today.isoformat()
    horizon = (today + timedelta(days=7)).isoformat()
    names = {r[0]: r[1] for r in conn.execute("SELECT id,name FROM members")}
    pet_names = {r[0]: r[1] for r in conn.execute("SELECT id,name FROM pets")}
    overdue, upcoming = [], []

    def bucket(kind, text, when, member_id=None, pet_id=None):
        if not when:
            return
        item = {"kind": kind, "text": text, "date": str(when)[:10],
                "member_id": member_id, "pet_id": pet_id}
        if str(when)[:10] < today_s:
            overdue.append(item)
        elif str(when)[:10] <= horizon:
            upcoming.append(item)

    if member_ids:
        marks = ",".join("?" * len(member_ids))
        for r in conn.execute(
                "SELECT * FROM test_dues WHERE active=1 AND next_due IS NOT"
                " NULL AND member_id IN (%s)" % marks, member_ids).fetchall():
            bucket("test_due",
                   "%s: %s test due" % (names.get(r["member_id"], ""),
                                         r["test_name"]),
                   r["next_due"], member_id=r["member_id"])
        for r in conn.execute(
                "SELECT * FROM vaccinations"
                " WHERE next_due_date IS NOT NULL"
                + (" AND member_id IN (%s)" + _VACCINATION_LATEST) % marks,
                member_ids).fetchall():
            bucket("vaccination",
                   "%s: %s vaccination due"
                   % (names.get(r["member_id"], ""), r["vaccine_name"]),
                   r["next_due_date"], member_id=r["member_id"])
        for r in conn.execute(
                "SELECT * FROM doctor_visits WHERE next_visit IS NOT NULL"
                " AND member_id IN (%s)" % marks, member_ids).fetchall():
            bucket("visit",
                   "%s: doctor follow-up%s"
                   % (names.get(r["member_id"], ""),
                      (" with " + r["doctor"]) if r["doctor"] else ""),
                   r["next_visit"], member_id=r["member_id"])
        for r in conn.execute(
                "SELECT * FROM medicines WHERE active=1"
                " AND member_id IN (%s)" % marks, member_ids).fetchall():
            med = medicine_obj(r)
            daily = (med["qty_per_dose"] or 1) * max(len(med["timings"]), 1)
            stock = med["stock"] or 0
            if stock <= 7 * daily:
                days_left = int(stock // daily) if daily else 0
                refill_date = (today + timedelta(days=days_left)).isoformat()
                item = {"kind": "refill",
                        "text": "%s: refill %s (%s left)"
                                % (names.get(med["member_id"], ""),
                                   med["name"], _fmt_num(stock)),
                        "date": refill_date, "member_id": med["member_id"],
                        "pet_id": None}
                (overdue if stock <= 0 else upcoming).append(item)
    for r in conn.execute(
            "SELECT * FROM pet_logs WHERE next_due IS NOT NULL").fetchall():
        bucket("pet_due",
               "%s: %s due" % (pet_names.get(r["pet_id"], ""), r["title"]),
               r["next_due"], pet_id=r["pet_id"])
    custom = _custom_reminders_for(conn, u)
    for c in custom:
        if not c["active"]:
            continue
        nxt = _next_custom_occurrence(c["remind_at"], c["repeat"])
        if nxt:
            bucket("custom", c["title"], nxt.strftime("%Y-%m-%d"),
                   member_id=c["member_id"], pet_id=c["pet_id"])
    overdue.sort(key=lambda x: x["date"])
    upcoming.sort(key=lambda x: x["date"])

    adherence = {}
    for mid in member_ids:
        slots_per_day = 0
        for r in conn.execute(
                "SELECT timings FROM medicines WHERE member_id=?"
                " AND active=1", (mid,)).fetchall():
            slots_per_day += len(normalize_timings(r[0]))
        entry = {"name": names.get(mid, "")}
        for label, days in (("d7", 7), ("d30", 30)):
            start = (today - timedelta(days=days - 1)).isoformat()
            taken = conn.execute(
                "SELECT COUNT(*) FROM dose_logs WHERE member_id=?"
                " AND action='taken' AND dose_date>=? AND dose_date<=?",
                (mid, start, today_s)).fetchone()[0]
            expected = slots_per_day * days
            entry[label] = (round(min(taken, expected) * 100 / expected)
                            if expected else None)
        adherence[str(mid)] = entry

    return jsonify({
        "today": today_doses(conn, member_ids),
        "overdue": overdue,
        "upcoming": upcoming,
        "adherence": adherence,
        "custom": custom,
    })


def _custom_reminders_for(conn, u):
    if is_admin(u):
        rows = conn.execute(
            "SELECT * FROM custom_reminders ORDER BY remind_at").fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM custom_reminders WHERE member_id=? OR pet_id"
            " IS NOT NULL ORDER BY remind_at", (u["member_id"],)).fetchall()
    out = []
    for r in rows:
        item = dict(r)
        item["active"] = bool(item.get("active"))
        out.append(item)
    return out


@app.route("/api/custom-reminders", methods=["GET", "POST"])
def api_custom_reminders():
    u, e = require_user()
    if e:
        return e
    conn = get_db()
    if request.method == "POST":
        d = body()
        member_id = to_int(d.get("member_id"))
        pet_id = to_int(d.get("pet_id"))
        if member_id is None and pet_id is None:
            member_id = u["member_id"]
        if member_id is not None and not can_access_member(u, member_id):
            return err("Forbidden", 403)
        if not (d.get("title") or "").strip() or not d.get("remind_at"):
            return err("Title and remind_at required")
        repeat = (d.get("repeat") or "none").strip().lower()
        if repeat not in ("none", "daily", "weekly", "monthly"):
            return err("Invalid repeat")
        cur = conn.execute(
            "INSERT INTO custom_reminders(member_id,pet_id,title,remind_at,"
            "repeat,active) VALUES(?,?,?,?,?,?)",
            (member_id, pet_id, d["title"].strip(),
             str(d["remind_at"]).replace("T", " "), repeat,
             truthy(d.get("active"), 1)))
        conn.commit()
        row = dict(conn.execute(
            "SELECT * FROM custom_reminders WHERE id=?",
            (cur.lastrowid,)).fetchone())
        row["active"] = bool(row.get("active"))
        return jsonify(row), 201
    return jsonify({"custom_reminders": _custom_reminders_for(conn, u)})


@app.route("/api/custom-reminders/<int:reminder_id>",
           methods=["PUT", "DELETE"])
def api_custom_reminder_item(reminder_id):
    u, e = require_user()
    if e:
        return e
    conn = get_db()
    row = conn.execute("SELECT * FROM custom_reminders WHERE id=?",
                       (reminder_id,)).fetchone()
    if not row:
        return err("Not found", 404)
    if row["member_id"] is not None and not can_access_member(
            u, row["member_id"]):
        return err("Forbidden", 403)
    if request.method == "DELETE":
        conn.execute("DELETE FROM custom_reminders WHERE id=?",
                     (reminder_id,))
        conn.commit()
        return jsonify({"ok": True})
    d = body()
    member_id = (to_int(d["member_id"]) if d.get("member_id") not in
                 (None, "") else None if "member_id" in d
                 else row["member_id"])
    pet_id = (to_int(d["pet_id"]) if d.get("pet_id") not in (None, "")
              else None if "pet_id" in d else row["pet_id"])
    if member_id is not None and not can_access_member(u, member_id):
        return err("Forbidden", 403)
    if member_id is None and pet_id is None:
        return err("member_id or pet_id required")
    if member_id is not None and not conn.execute(
            "SELECT id FROM members WHERE id=?", (member_id,)).fetchone():
        return err("Member not found", 404)
    if pet_id is not None and not conn.execute(
            "SELECT id FROM pets WHERE id=?", (pet_id,)).fetchone():
        return err("Pet not found", 404)
    title = (d.get("title", row["title"]) or "").strip()
    remind_at = str(d.get("remind_at", row["remind_at"]) or "") \
        .replace("T", " ")
    if not title or not remind_at:
        return err("Title and remind_at required")
    try:
        datetime.strptime(remind_at[:19], "%Y-%m-%d %H:%M:%S") \
            if len(remind_at) >= 19 else \
            datetime.strptime(remind_at[:16], "%Y-%m-%d %H:%M")
    except ValueError:
        return err("remind_at must be a valid date/time")
    repeat = (d.get("repeat", row["repeat"]) or "none").strip().lower()
    if repeat not in ("none", "daily", "weekly", "monthly"):
        return err("Invalid repeat")
    vals = {"member_id": member_id, "pet_id": pet_id, "title": title,
            "remind_at": remind_at, "repeat": repeat,
            "active": truthy(d["active"]) if "active" in d
                      else row["active"]}
    sql = ", ".join("%s=?" % k for k in vals)
    conn.execute("UPDATE custom_reminders SET %s WHERE id=?" % sql,
                 list(vals.values()) + [reminder_id])
    conn.commit()
    out = dict(conn.execute("SELECT * FROM custom_reminders WHERE id=?",
                            (reminder_id,)).fetchone())
    out["active"] = bool(out.get("active"))
    return jsonify(out)


@app.route("/api/reminders/settings", methods=["GET", "PUT"])
def api_reminder_settings():
    u, e = require_user()
    if e:
        return e
    conn = get_db()
    if request.method == "GET":
        member_id = to_int(request.args.get("member_id")) or u["member_id"]
        if member_id is None:
            return err("member_id required")
        if not can_access_member(u, member_id):
            return err("Forbidden", 403)
        return jsonify(reminder_settings_obj(conn, member_id))
    d = body()
    member_id = to_int(d.get("member_id")) or u["member_id"]
    if member_id is None:
        return err("member_id required")
    if not can_access_member(u, member_id):
        return err("Forbidden", 403)
    current = reminder_settings_obj(conn, member_id)
    vals = {"member_id": member_id}
    dose_times = d.get("dose_times") or {}
    for slot in SLOTS:
        vals[slot] = d.get(slot) or dose_times.get(slot) or current[slot]
    vals["quiet_start"] = d["quiet_start"] if "quiet_start" in d \
        else current.get("quiet_start")
    vals["quiet_end"] = d["quiet_end"] if "quiet_end" in d \
        else current.get("quiet_end")
    if "missed_to_admin" in d and "missed_copy_admin" not in d:
        d["missed_copy_admin"] = d["missed_to_admin"]
    for k in ("remind_admin", "missed_copy_admin", "bp_sugar_reminder"):
        vals[k] = truthy(d[k]) if k in d else truthy(current.get(k))
    vals["bp_sugar_time"] = d.get("bp_sugar_time") or current["bp_sugar_time"]
    cols = list(vals.keys())
    conn.execute(
        "INSERT INTO reminder_settings(%s) VALUES(%s)"
        " ON CONFLICT(member_id) DO UPDATE SET %s"
        % (",".join(cols), ",".join("?" * len(cols)),
           ", ".join("%s=excluded.%s" % (c, c) for c in cols[1:])),
        [vals[c] for c in cols])
    conn.commit()
    return jsonify(reminder_settings_obj(conn, member_id))


# --------------------------------------------------------------------------
# Telegram
# --------------------------------------------------------------------------

def telegram_token(conn=None):
    env = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    if env:
        return env
    return setting_get("telegram_bot_token", conn=conn)


def telegram_api(method, payload, token=None, timeout=30):
    token = token or telegram_token()
    if not token:
        return None
    req = urllib.request.Request(
        "https://api.telegram.org/bot%s/%s" % (token, method),
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", "replace"))
    except (urllib.error.URLError, OSError, ValueError):
        return None


def telegram_send(chat_id, text, buttons=None):
    """buttons: list of rows, each row list of (label, callback_data)."""
    if not chat_id:
        return None
    payload = {"chat_id": chat_id, "text": text}
    if buttons:
        payload["reply_markup"] = {"inline_keyboard": [
            [{"text": label, "callback_data": data} for label, data in row]
            for row in buttons]}
    return telegram_api("sendMessage", payload)


def _central_telegram_state(conn):
    """Central Telegram: one chat that receives every family reminder.

    Stored in the settings table (no schema migration needed). The chat id
    itself is never exposed through the API - only enabled/connected.
    """
    chat_id = setting_get("central_telegram_chat_id", conn=conn)
    return {
        "enabled": setting_get("central_telegram_enabled", "0",
                               conn=conn) == "1",
        "connected": bool(chat_id),
        "chat_id": chat_id or None,
    }


def _central_chat_id(conn):
    state = _central_telegram_state(conn)
    if state["enabled"] and state["chat_id"]:
        return str(state["chat_id"])
    return None


def _dedupe_chats(chats):
    out, seen = [], set()
    for chat in chats:
        if not chat:
            continue
        key = str(chat)
        if key not in seen:
            seen.add(key)
            out.append(key)
    return out


def _send_to_chats(chats, text, buttons=None):
    for chat in _dedupe_chats(chats):
        telegram_send(chat, text, buttons)


@app.route("/api/telegram/status")
def api_telegram_status():
    u, e = require_user()
    if e:
        return e
    conn = get_db()
    if is_admin(u):
        rows = conn.execute(
            "SELECT id, name, telegram_chat_id FROM members"
            " WHERE COALESCE(archived,0)=0 ORDER BY name").fetchall()
    else:
        rows = conn.execute(
            "SELECT id, name, telegram_chat_id FROM members WHERE id=?",
            (u["member_id"],)).fetchall()
    central = _central_telegram_state(conn)
    return jsonify({
        "configured": bool(telegram_token(conn)),
        "central": {"enabled": central["enabled"],
                    "connected": central["connected"]},
        "members": [{"member_id": r["id"], "name": r["name"],
                     "connected": bool(r["telegram_chat_id"])}
                    for r in rows],
    })


@app.route("/api/telegram/central", methods=["PUT", "DELETE"])
def api_telegram_central():
    """Admin-only: enable/disable or disconnect Central Telegram."""
    _u, e = require_admin()
    if e:
        return e
    conn = get_db()
    if request.method == "DELETE":
        setting_delete("central_telegram_chat_id", conn=conn)
        setting_delete("central_telegram_connect_code", conn=conn)
        setting_delete("central_telegram_connect_code_expires", conn=conn)
        setting_set("central_telegram_enabled", "0", conn=conn)
    else:
        enabled = body().get("enabled")
        if enabled is None:
            return err("enabled required")
        # Strict parse: a JSON string "false" must never switch it on.
        on = enabled is True or enabled == 1 or (
            isinstance(enabled, str)
            and enabled.strip().lower() in ("1", "true", "yes", "on"))
        setting_set("central_telegram_enabled",
                    "1" if on else "0", conn=conn)
    central = _central_telegram_state(conn)
    return jsonify({"central": {"enabled": central["enabled"],
                                "connected": central["connected"]}})


def _new_connect_code(taken):
    """~43-bit one-time code: FHC-XXXXXX-XXXXXX (hex + digits)."""
    while True:
        code = "FHC-%s-%06d" % (secrets.token_hex(3).upper(),
                                secrets.randbelow(1000000))
        if code not in taken:
            return code


@app.route("/api/telegram/central/connect-code", methods=["POST"])
def api_telegram_central_connect_code():
    _u, e = require_admin()
    if e:
        return e
    conn = get_db()
    # Never collide with a member connect code (handler checks central
    # first, so a collision would hijack that member's connect).
    member_codes = {str(r[0]).upper() for r in conn.execute(
        "SELECT telegram_connect_code FROM members"
        " WHERE telegram_connect_code IS NOT NULL")}
    code = _new_connect_code(member_codes)
    setting_set("central_telegram_connect_code", code, conn=conn)
    # One-time and short-lived: central chat can act on any dose, so the
    # code expires 30 minutes after generation.
    setting_set("central_telegram_connect_code_expires",
                str(int(time.time()) + 30 * 60), conn=conn)
    # Generating a code is clear intent to use it: switch central on so the
    # chat starts receiving reminders as soon as it connects.
    setting_set("central_telegram_enabled", "1", conn=conn)
    return jsonify({
        "code": code,
        "instructions": "Open your Family Health Central bot in Telegram "
                        "on the phone that should receive ALL family "
                        "reminders, tap Start, then send this code: %s"
                        % code,
    })


@app.route("/api/telegram/central/test", methods=["POST"])
def api_telegram_central_test():
    _u, e = require_admin()
    if e:
        return e
    conn = get_db()
    if not telegram_token(conn):
        return err("Telegram bot token is not configured")
    chat_id = _central_telegram_state(conn)["chat_id"]
    if not chat_id:
        return err("Central Telegram is not connected yet")
    result = telegram_send(
        chat_id,
        "Test message from Family Health Central. This chat is set up to "
        "receive all family reminders (medicines, test dues, vaccines, "
        "pet dues and custom reminders).")
    if not result:
        return err("Telegram did not accept the test message", 502)
    return jsonify({"ok": True})


@app.route("/api/telegram/token", methods=["POST", "DELETE"])
def api_telegram_token():
    _u, e = require_admin()
    if e:
        return e
    conn = get_db()
    if request.method == "DELETE":
        setting_delete("telegram_bot_token", conn=conn)
        return jsonify({"configured": bool(telegram_token(conn))})
    token = (body().get("token") or "").strip()
    if not token:
        return err("Token required")
    setting_set("telegram_bot_token", token, conn=conn)
    return jsonify({"configured": True})


@app.route("/api/telegram/connect-code", methods=["POST"])
def api_telegram_connect_code():
    u, e = require_user()
    if e:
        return e
    member_id = to_int(body().get("member_id")) or u["member_id"]
    if member_id is None:
        return err("member_id required")
    if not can_access_member(u, member_id):
        return err("Forbidden", 403)
    conn = get_db()
    if not conn.execute("SELECT id FROM members WHERE id=?",
                        (member_id,)).fetchone():
        return err("Member not found", 404)
    taken = {(setting_get("central_telegram_connect_code",
                          conn=conn) or "").upper()}
    taken |= {str(r[0]).upper() for r in conn.execute(
        "SELECT telegram_connect_code FROM members"
        " WHERE telegram_connect_code IS NOT NULL AND id<>?",
        (member_id,))}
    code = _new_connect_code(taken)
    # One-time, 30-minute expiry like the central code.
    conn.execute(
        "UPDATE members SET telegram_connect_code=?,"
        " telegram_connect_code_expires=? WHERE id=?",
        (code, int(time.time()) + 30 * 60, member_id))
    conn.commit()
    return jsonify({
        "code": code,
        "instructions": "Open your Family Health Central bot in Telegram, "
                        "tap Start, then send this code: %s" % code,
    })


def _admin_chat_id(conn):
    row = conn.execute(
        "SELECT m.telegram_chat_id FROM users u"
        " JOIN members m ON m.id=u.member_id"
        " WHERE u.role='admin' AND m.telegram_chat_id IS NOT NULL"
        " LIMIT 1").fetchone()
    return row[0] if row else None


def _in_quiet_hours(settings, hm):
    start, end = settings.get("quiet_start"), settings.get("quiet_end")
    if not start or not end:
        return False
    if start <= end:
        return start <= hm < end
    return hm >= start or hm < end


def _dose_buttons(meds, slot, dose_date):
    buttons = []
    for med in meds:
        label = med["name"] or "Medicine"
        buttons.append([
            ("Taken: %s" % label,
             "dose:taken:%s:%s:%s" % (med["id"], slot, dose_date)),
            ("Skip", "dose:skip:%s:%s:%s" % (med["id"], slot, dose_date)),
            ("Snooze 30m",
             "dose:snooze:%s:%s:%s" % (med["id"], slot, dose_date)),
        ])
    return buttons


def _maybe_auto_backup(conn):
    """Daily automatic backup (default 02:00 local, keep last 7 auto)."""
    try:
        if setting_get("backup_enabled", "1", conn=conn) == "0":
            return
        backup_time = setting_get("backup_time", "02:00", conn=conn) or "02:00"
        now = now_local()
        if now.strftime("%H:%M") < backup_time:
            return
        today_s = now.date().isoformat()
        if setting_get("last_auto_backup_date", conn=conn) == today_s:
            return
        setting_set("last_auto_backup_date", today_s, conn=conn)
        create_backup("auto")
    except Exception:
        pass


def _scheduler_tick():
    cleanup_tmp_uploads()
    conn = connect()
    try:
        _maybe_auto_backup(conn)
        if not telegram_token(conn):
            return
        now = now_local()
        hm = now.strftime("%H:%M")
        today_s = now.date().isoformat()
        admin_chat = _admin_chat_id(conn)
        central_chat = _central_chat_id(conn)
        members = conn.execute(
            "SELECT * FROM members WHERE COALESCE(archived,0)=0").fetchall()
        for member in members:
            settings = reminder_settings_obj(conn, member["id"])
            for slot in SLOTS:
                slot_hm = settings[slot]
                meds = [medicine_obj(r) for r in conn.execute(
                    "SELECT * FROM medicines WHERE member_id=? AND active=1"
                    " AND reminder_on=1", (member["id"],)).fetchall()
                    if slot in medicine_obj(r)["timings"]]
                if not meds:
                    continue
                # Dose reminder at slot time.
                if hm == slot_hm and not _in_quiet_hours(settings, hm):
                    key = "sent:dose:%s:%s:%s" % (member["id"], slot, today_s)
                    if not setting_get(key, conn=conn):
                        setting_set(key, "1", conn=conn)
                        lines = ["Medicine time (%s) for %s:"
                                 % (slot, member["name"])]
                        for med in meds:
                            lines.append("- %s %s x%s%s" % (
                                med["name"], med["strength"] or "",
                                _fmt_num(med["qty_per_dose"] or 1),
                                (" (%s)" % med["food"]) if med["food"]
                                else ""))
                        text = "\n".join(lines)
                        buttons = _dose_buttons(meds, slot, today_s)
                        # Member's own chat + central chat (all family
                        # reminders) + optional admin copy, deduped so
                        # one chat never gets the same dose twice.
                        _send_to_chats(
                            [member["telegram_chat_id"], central_chat,
                             admin_chat if settings["remind_admin"]
                             else None],
                            text, buttons)
                # Missed-dose copy to admin, 60 min after slot time.
                try:
                    slot_dt = datetime.combine(
                        now.date(),
                        datetime.strptime(slot_hm, "%H:%M").time())
                except ValueError:
                    continue
                missed_at = (slot_dt + timedelta(minutes=60)).strftime(
                    "%H:%M")
                if hm == missed_at and (central_chat
                                        or (settings["missed_copy_admin"]
                                            and admin_chat)):
                    key = "sent:missed:%s:%s:%s" % (member["id"], slot,
                                                    today_s)
                    if not setting_get(key, conn=conn):
                        pending = []
                        for med in meds:
                            log = conn.execute(
                                "SELECT action FROM dose_logs"
                                " WHERE medicine_id=? AND slot=?"
                                " AND dose_date=?",
                                (med["id"], slot, today_s)).fetchone()
                            if not log or log[0] not in ("taken", "skip"):
                                pending.append(med["name"])
                        if pending:
                            setting_set(key, "1", conn=conn)
                            if central_chat:
                                recipients = [
                                    central_chat,
                                    member["telegram_chat_id"],
                                    admin_chat
                                    if settings["missed_copy_admin"]
                                    else None]
                            else:
                                recipients = [admin_chat]
                            _send_to_chats(
                                recipients,
                                "Missed dose: %s has not marked %s (%s) "
                                "as taken." % (member["name"],
                                               ", ".join(pending), slot))
            # BP / sugar reminder.
            if settings["bp_sugar_reminder"] \
                    and hm == settings["bp_sugar_time"] \
                    and (member["telegram_chat_id"] or central_chat) \
                    and not _in_quiet_hours(settings, hm):
                key = "sent:bpsugar:%s:%s" % (member["id"], today_s)
                if not setting_get(key, conn=conn):
                    setting_set(key, "1", conn=conn)
                    _send_to_chats(
                        [member["telegram_chat_id"], central_chat],
                        "Reminder for %s: please check and record "
                        "BP / sugar." % member["name"])
        # Daily 08:00 digest of dues (today / overdue).
        if hm == "08:00":
            key = "sent:digest:%s" % today_s
            if not setting_get(key, conn=conn):
                setting_set(key, "1", conn=conn)
                all_ids = [m["id"] for m in members]
                family_lines = _digest_lines(conn, all_ids,
                                             include_pets=True)
                if central_chat:
                    # Central on: one digest per chat, widest scope wins
                    # (family digest beats a member's own digest for the
                    # same chat, so nobody gets two digests).
                    sends = {}

                    def queue(chat, header, lines, priority):
                        if not chat or not lines:
                            return
                        chat = str(chat)
                        if chat not in sends or priority > sends[chat][0]:
                            sends[chat] = (priority, header, lines)

                    for member in members:
                        queue(member["telegram_chat_id"],
                              "Today's health reminders:",
                              _digest_lines(conn, [member["id"]],
                                            include_pets=False), 1)
                    queue(admin_chat, "Family health digest:",
                          family_lines, 2)
                    queue(central_chat, "Family health digest:",
                          family_lines, 2)
                    for chat, (_prio, header, lines) in sends.items():
                        telegram_send(chat, header + "\n"
                                      + "\n".join(lines))
                else:
                    for member in members:
                        if not member["telegram_chat_id"]:
                            continue
                        lines = _digest_lines(conn, [member["id"]],
                                              include_pets=False)
                        if lines:
                            telegram_send(member["telegram_chat_id"],
                                          "Today's health reminders:\n"
                                          + "\n".join(lines))
                    if admin_chat and family_lines:
                        telegram_send(admin_chat,
                                      "Family health digest:\n"
                                      + "\n".join(family_lines))
    finally:
        conn.close()


def _digest_lines(conn, member_ids, include_pets):
    today_s = today_local().isoformat()
    names = {r[0]: r[1] for r in conn.execute("SELECT id,name FROM members")}
    lines = []
    if member_ids:
        marks = ",".join("?" * len(member_ids))
        for r in conn.execute(
                "SELECT * FROM test_dues WHERE active=1 AND next_due<=?"
                " AND member_id IN (%s)" % marks,
                [today_s] + list(member_ids)).fetchall():
            lines.append("- %s: %s test due %s"
                         % (names.get(r["member_id"], ""), r["test_name"],
                            r["next_due"]))
        for r in conn.execute(
                "SELECT * FROM vaccinations"
                " WHERE next_due_date IS NOT NULL"
                + (" AND member_id IN (%s)" + _VACCINATION_LATEST) % marks,
                list(member_ids)).fetchall():
            due = parse_date(r["next_due_date"])
            if not due:
                continue
            days = (due - today_local()).days
            if days < 0:
                when = "overdue (due %s)" % r["next_due_date"]
            elif days == 0:
                when = "due today"
            elif days in (1, 7):
                when = "due in %d day%s (%s)" % (
                    days, "" if days == 1 else "s", r["next_due_date"])
            else:
                continue
            lines.append("- %s: %s vaccination %s"
                         % (names.get(r["member_id"], ""),
                            r["vaccine_name"], when))
        for r in conn.execute(
                "SELECT * FROM doctor_visits WHERE next_visit IS NOT NULL"
                " AND next_visit<=? AND member_id IN (%s)" % marks,
                [today_s] + list(member_ids)).fetchall():
            lines.append("- %s: doctor follow-up due %s"
                         % (names.get(r["member_id"], ""), r["next_visit"]))
    if include_pets:
        pet_names = {r[0]: r[1] for r in conn.execute(
            "SELECT id,name FROM pets")}
        for r in conn.execute(
                "SELECT * FROM pet_logs WHERE next_due IS NOT NULL"
                " AND next_due<=?", (today_s,)).fetchall():
            lines.append("- %s: %s due %s"
                         % (pet_names.get(r["pet_id"], ""), r["title"],
                            r["next_due"]))
    # Custom reminders due today / overdue. A member's own digest carries
    # only their reminders; the family digest (include_pets) carries all,
    # including pet and whole-family reminders with no member owner.
    pet_names = {r[0]: r[1] for r in conn.execute("SELECT id,name FROM pets")}
    for r in conn.execute(
            "SELECT * FROM custom_reminders WHERE active=1").fetchall():
        if not include_pets and r["member_id"] not in member_ids:
            continue
        nxt = _next_custom_occurrence(r["remind_at"], r["repeat"])
        if not nxt or nxt.date().isoformat() > today_s:
            continue
        if r["member_id"] is not None:
            who = names.get(r["member_id"], "Family")
        elif r["pet_id"] is not None:
            who = pet_names.get(r["pet_id"], "Pet")
        else:
            who = "Family"
        when = nxt.strftime("%Y-%m-%d %H:%M")
        lines.append("- %s: %s (reminder %s)" % (who, r["title"], when))
    return lines


def _handle_telegram_message(conn, message):
    chat_id = str((message.get("chat") or {}).get("id") or "")
    text = (message.get("text") or "").strip()
    if not chat_id or not text:
        return
    m = re.search(r"FHC-[A-Za-z0-9]{4,6}-\d{4,6}", text, re.IGNORECASE)
    if m:
        code = m.group(0).upper()
        # Brute-force limit: 10 failed code attempts per chat per hour.
        now = int(time.time())
        attempt = conn.execute(
            "SELECT failures, window_start FROM telegram_code_attempts"
            " WHERE chat_id=?", (chat_id,)).fetchone()
        if attempt and now - attempt[1] < 3600 and attempt[0] >= 10:
            telegram_send(chat_id,
                          "Too many incorrect codes. Wait an hour, then "
                          "generate a fresh code in Family Health "
                          "Central and send it here.")
            return
        member = conn.execute(
            "SELECT * FROM members WHERE UPPER(telegram_connect_code)=?",
            (code,)).fetchone()
        central_code = setting_get("central_telegram_connect_code",
                                   conn=conn)
        central_expires = to_int(setting_get(
            "central_telegram_connect_code_expires", conn=conn), 0)
        if central_code and code == central_code.upper() \
                and central_expires and time.time() > central_expires:
            setting_delete("central_telegram_connect_code", conn=conn)
            setting_delete("central_telegram_connect_code_expires",
                           conn=conn)
            telegram_send(chat_id,
                          "That central connect code has expired. "
                          "Generate a new one in Family Health Central "
                          "(Reminders -> Telegram) and send it here.")
        elif central_code and code == central_code.upper():
            setting_set("central_telegram_chat_id", chat_id, conn=conn)
            setting_delete("central_telegram_connect_code", conn=conn)
            setting_delete("central_telegram_connect_code_expires",
                           conn=conn)
            setting_set("central_telegram_enabled", "1", conn=conn)
            conn.execute(
                "DELETE FROM telegram_code_attempts WHERE chat_id=?",
                (chat_id,))
            conn.commit()
            telegram_send(chat_id,
                          "Connected as Central Telegram. ALL family "
                          "reminders - every member's medicines, test "
                          "dues, vaccines, pet dues and custom reminders "
                          "- will come here, with Taken / Snooze / Skip "
                          "buttons for any member.")
        elif member and member["telegram_connect_code_expires"] \
                and time.time() <= member["telegram_connect_code_expires"]:
            conn.execute(
                "UPDATE members SET telegram_chat_id=?,"
                " telegram_connect_code=NULL,"
                " telegram_connect_code_expires=NULL WHERE id=?",
                (chat_id, member["id"]))
            conn.execute(
                "DELETE FROM telegram_code_attempts WHERE chat_id=?",
                (chat_id,))
            conn.commit()
            telegram_send(chat_id,
                          "Connected. Medicine reminders for %s will come "
                          "here." % member["name"])
        else:
            if member:  # expired member code: clear it
                conn.execute(
                    "UPDATE members SET telegram_connect_code=NULL,"
                    " telegram_connect_code_expires=NULL WHERE id=?",
                    (member["id"],))
            now = int(time.time())
            attempt = conn.execute(
                "SELECT failures, window_start"
                " FROM telegram_code_attempts WHERE chat_id=?",
                (chat_id,)).fetchone()
            if attempt and now - attempt[1] < 3600:
                conn.execute(
                    "UPDATE telegram_code_attempts"
                    " SET failures=failures+1 WHERE chat_id=?",
                    (chat_id,))
            else:
                conn.execute(
                    "INSERT OR REPLACE INTO telegram_code_attempts"
                    "(chat_id,failures,window_start) VALUES(?,1,?)",
                    (chat_id, now))
            conn.commit()
            telegram_send(chat_id,
                          "That code is not valid or has expired. "
                          "Generate a new connect code in Family Health "
                          "Central and send it here.")
    elif text.startswith("/start"):
        telegram_send(chat_id,
                      "Welcome to Family Health Central. Send your connect "
                      "code (looks like FHC-XXXXXX-123456) to link "
                      "reminders. Codes expire in 30 minutes.")


def _handle_telegram_callback(conn, callback):
    data = callback.get("data") or ""
    message = callback.get("message") or {}
    chat_id = str((message.get("chat") or {}).get("id") or "")
    parts = data.split(":")
    answer = "Done"
    if len(parts) == 5 and parts[0] == "dose":
        _tag, action, medicine_id, slot, dose_date = parts
        # Only the medicine owner's linked chat (or an admin's) may act.
        med_row = conn.execute(
            "SELECT m.member_id, mb.telegram_chat_id AS owner_chat"
            " FROM medicines m JOIN members mb ON mb.id=m.member_id"
            " WHERE m.id=?", (to_int(medicine_id) or -1,)).fetchone()
        admin_chats = {str(r[0]) for r in conn.execute(
            "SELECT mb.telegram_chat_id FROM users u"
            " JOIN members mb ON mb.id=u.member_id"
            " WHERE u.role='admin' AND mb.telegram_chat_id IS NOT NULL")}
        allowed = admin_chats | ({str(med_row["owner_chat"])}
                                 if med_row and med_row["owner_chat"]
                                 else set())
        # Central chat may act on ANY member's dose.
        central_chat = _central_chat_id(conn)
        if central_chat:
            allowed.add(central_chat)
        if not med_row or chat_id not in allowed:
            telegram_api("answerCallbackQuery",
                         {"callback_query_id": callback.get("id"),
                          "text": "Not authorized for this reminder."})
            return
        if action in ("taken", "skip", "snooze"):
            med = record_dose(conn, int(medicine_id), slot, dose_date,
                              action)
            if med:
                answer = {"taken": "Marked taken: %s" % med["name"],
                          "skip": "Skipped: %s" % med["name"],
                          "snooze": "Snoozed 30 min: %s" % med["name"]
                          }[action]
    telegram_api("answerCallbackQuery",
                 {"callback_query_id": callback.get("id"), "text": answer})
    if chat_id and message.get("message_id"):
        telegram_api("editMessageText", {
            "chat_id": chat_id, "message_id": message["message_id"],
            "text": (message.get("text") or "") + "\n\n" + answer})


def _polling_loop():
    while True:
        try:
            token = telegram_token()
            if not token:
                time.sleep(30)
                continue
            offset = to_int(setting_get("telegram_offset"), 0)
            result = telegram_api(
                "getUpdates",
                {"offset": offset, "timeout": 25,
                 "allowed_updates": ["message", "callback_query"]},
                token=token, timeout=40)
            if not result or not result.get("ok"):
                time.sleep(10)
                continue
            conn = connect()
            try:
                for update in result.get("result") or []:
                    setting_set("telegram_offset",
                                str(update["update_id"] + 1), conn=conn)
                    if update.get("message"):
                        _handle_telegram_message(conn, update["message"])
                    elif update.get("callback_query"):
                        _handle_telegram_callback(conn,
                                                  update["callback_query"])
            finally:
                conn.close()
        except Exception:
            time.sleep(10)


def _scheduler_loop():
    while True:
        try:
            _scheduler_tick()
        except Exception:
            pass
        time.sleep(60)


_threads_started = False
_threads_lock = threading.Lock()


def start_background_threads():
    global _threads_started
    with _threads_lock:
        if _threads_started:
            return
        _threads_started = True
    threading.Thread(target=_scheduler_loop, daemon=True,
                     name="fhc-scheduler").start()
    threading.Thread(target=_polling_loop, daemon=True,
                     name="fhc-telegram-poll").start()


if os.environ.get("FHC_DISABLE_THREADS") != "1":
    start_background_threads()


# --------------------------------------------------------------------------
# Prescription -> medicines
# --------------------------------------------------------------------------

def _prescription_timing(line):
    low = " " + line.lower() + " "
    m = re.search(r"([0-9½¼.]+)\s*[-–]\s*([0-9½¼.]+)\s*[-–]\s*([0-9½¼.]+)"
                  r"(?:\s*[-–]\s*([0-9½¼.]+))?", line)
    if m:
        parts = [m.group(i) for i in range(1, 5)]
        slot_names = ["morning", "afternoon", "evening", "night"] \
            if parts[3] is not None else ["morning", "afternoon", "night"]
        # 1-0-1 convention is morning-afternoon-night in India; a zero
        # afternoon with morning+night set stays morning+night.
        timings, qty = [], 1
        for slot, part in zip(slot_names, parts):
            if part is None:
                continue
            val = {"½": 0.5, "¼": 0.25}.get(part)
            if val is None:
                try:
                    val = float(part)
                except ValueError:
                    val = 0
            if val > 0:
                timings.append(slot)
                qty = val
        if timings:
            return timings, qty
    if re.search(r"\b(qid|four times|4 times)\b", low):
        return ["morning", "afternoon", "evening", "night"], 1
    if re.search(r"\b(tds|tid|thrice|three times|3 times)\b", low):
        return ["morning", "afternoon", "night"], 1
    if re.search(r"\b(bd|bid|twice|two times|2 times)\b", low):
        return ["morning", "night"], 1
    if re.search(r"\b(hs|at bedtime|bed time|night)\b", low):
        return ["night"], 1
    if re.search(r"\b(od|once|daily|morning)\b", low):
        return ["morning"], 1
    if "evening" in low:
        return ["evening"], 1
    if "afternoon" in low:
        return ["afternoon"], 1
    return [], 1


def parse_prescription_text(conn, text):
    """Match prescription lines to the medicine catalog.

    Returns (matched, unmatched_lines, doctor_guess).
    """
    catalog = conn.execute(
        "SELECT * FROM medicine_catalog ORDER BY LENGTH(brand) DESC"
    ).fetchall()
    matched, unmatched, seen = [], [], set()
    doctor = None
    for raw in (text or "").splitlines():
        line = re.sub(r"\s+", " ", raw).strip(" |-•·")
        if len(line) < 3:
            continue
        if doctor is None:
            dm = re.search(r"\bDr\.?\s+([A-Z][A-Za-z.]+(?:\s+[A-Z][A-Za-z.]+){0,2})",
                           line)
            if dm:
                doctor = "Dr " + dm.group(1).strip()
        low = line.lower()
        hit = None
        for cat in catalog:
            for phrase in (cat["brand"], cat["generic"]):
                if not phrase or len(phrase) < 4:
                    continue
                if re.search(r"(?<![A-Za-z0-9])" + re.escape(phrase.lower())
                             + r"(?![A-Za-z0-9])", low):
                    hit = cat
                    break
            if hit:
                break
        if not hit:
            # Keep plausible medicine lines for manual review.
            if re.search(r"\b(tab|tablet|cap|capsule|syp|syrup|inj|injection|"
                         r"cream|drops|inhaler|mg|ml)\b", low) \
                    and len(line) <= 140:
                unmatched.append(line)
            continue
        if hit["id"] in seen:
            continue
        seen.add(hit["id"])
        timings, qty = _prescription_timing(line)
        food = None
        if re.search(r"\b(before food|before meal|empty stomach|bf)\b", low):
            food = "before"
        elif re.search(r"\b(after food|after meal|af)\b", low):
            food = "after"
        strength = hit["strength"]
        sm = re.search(r"(\d+(?:\.\d+)?\s*(?:mg|mcg|g|ml|iu))", low)
        if sm:
            strength = sm.group(1).replace(" ", " ").strip()
        stock = 0
        dm2 = re.search(r"(?:x|for)?\s*(\d+)\s*(?:days?|d)\b", low)
        if dm2 and timings:
            stock = int(dm2.group(1)) * len(timings) * qty
        matched.append({
            "catalog_id": hit["id"], "name": hit["brand"],
            "generic": hit["generic"], "strength": strength,
            "form": hit["form"], "qty_per_dose": qty,
            "timings": timings, "food": food, "stock": stock,
            "doctor": doctor, "original_line": line,
            "warnings": [],
        })
    return matched, unmatched[:20], doctor


@app.route("/api/members/<int:member_id>/prescription/extract",
           methods=["POST"])
def api_prescription_extract(member_id):
    u, e = require_member_access(member_id)
    if e:
        return e
    f = request.files.get("file")
    if not f or not f.filename:
        return err("File required")
    if not allowed_file(f.filename):
        return err("Only PDF, JPG, PNG or WEBP files allowed")
    if not valid_file_content(f):
        return err("File content does not match its type. Upload a real "
                   "PDF, JPG, PNG or WEBP file.")
    conn = get_db()
    original = secure_filename(f.filename)
    token = secrets.token_hex(16)
    tmp_path = TMP_DIR / ("%s_%s" % (token, original))
    f.save(str(tmp_path))
    register_tmp_upload(conn, token, u["id"], member_id, original)
    ext = original.rsplit(".", 1)[1].lower()
    text, source_type, error = extract_text_from_file(tmp_path, ext)
    matched, unmatched, doctor = parse_prescription_text(conn, text)
    for med in matched:
        med["warnings"] = medicine_warnings(
            conn, member_id, med["name"], med["generic"])
        med["doctor"] = med["doctor"] or doctor
    return jsonify({
        "temp_token": token, "original_name": original,
        "source_type": source_type, "doctor": doctor,
        "visit_date": extract_report_date(text),
        "medicines": matched, "unmatched_lines": unmatched,
        "raw_text": (text or "")[:4000], "error": error,
    })


@app.route("/api/members/<int:member_id>/prescription/save",
           methods=["POST"])
def api_prescription_save(member_id):
    u, e = require_member_access(member_id)
    if e:
        return e
    d = body()
    meds_in = d.get("medicines")
    if not isinstance(meds_in, list) or not meds_in:
        return err("Add at least one medicine")
    conn = get_db()
    # Store original prescription as a document first.
    document_id = None
    token = (d.get("temp_token") or "").strip()
    if token:
        src, e = claim_tmp_upload(conn, token, u, member_id)
        if e:
            return e
        original = d.get("original_name") or src.name[len(token) + 1:]
        ext = src.suffix.lstrip(".").lower() or "bin"
        stored = "%s.%s" % (secrets.token_hex(16), ext)
        src.replace(DOCUMENTS_DIR / stored)
        finish_tmp_upload(conn, token)
        visit = d.get("visit") or {}
        cur = conn.execute(
            "INSERT INTO documents(member_id,pet_id,doc_type,title,"
            "file_path,original_name,doc_date,created_at)"
            " VALUES(?,?,?,?,?,?,?,?)",
            (member_id, None, "prescription",
             "Prescription" + ((" - " + visit["doctor"])
                                if visit.get("doctor") else ""),
             "uploads/documents/" + stored, original,
             visit.get("visit_date") or today_local().isoformat(),
             now_iso()))
        document_id = cur.lastrowid
    created, all_warnings = [], []
    for med_in in meds_in:
        if not isinstance(med_in, dict):
            continue
        vals = _medicine_from_body(conn, med_in, member_id)
        if not (vals["name"] or "").strip():
            continue
        warnings = medicine_warnings(conn, member_id, vals["name"],
                                     vals["generic"])
        all_warnings.extend(
            "%s: %s" % (vals["name"], w) for w in warnings)
        if med_in.get("save_to_database"):
            exists = conn.execute(
                "SELECT id FROM medicine_catalog WHERE lower(brand)=?"
                " AND coalesce(strength,'')=?",
                (vals["name"].strip().lower(),
                 vals.get("strength") or "")).fetchone()
            if not exists:
                conn.execute(
                    "INSERT INTO medicine_catalog(brand,generic,strength,"
                    "form,category,custom) VALUES(?,?,?,?,?,1)",
                    (vals["name"].strip(), vals.get("generic"),
                     vals.get("strength"), vals.get("form") or "Tablet",
                     med_in.get("category") or "Other"))
        cols = list(vals.keys())
        cur = conn.execute(
            "INSERT INTO medicines(%s) VALUES(%s)"
            % (",".join(cols), ",".join("?" * len(cols))),
            [vals[c] for c in cols])
        created.append(cur.lastrowid)
    if not created:
        conn.rollback()
        return err("Add at least one medicine with a name")
    visit_id = None
    if d.get("create_visit"):
        visit = d.get("visit") or {}
        cur = conn.execute(
            "INSERT INTO doctor_visits(member_id,visit_date,doctor,"
            "speciality,problem,advice,next_visit,document_id)"
            " VALUES(?,?,?,?,?,?,?,?)",
            (member_id,
             visit.get("visit_date") or today_local().isoformat(),
             visit.get("doctor"), visit.get("speciality"),
             visit.get("problem"),
             visit.get("advice") or "Prescription uploaded",
             visit.get("next_visit"), document_id))
        visit_id = cur.lastrowid
    conn.commit()
    return jsonify({"ok": True, "medicines_created": len(created),
                    "medicine_ids": created, "visit_id": visit_id,
                    "document_id": document_id,
                    "warnings": all_warnings}), 201


# --------------------------------------------------------------------------
# Global search
# --------------------------------------------------------------------------

@app.route("/api/search")
def api_search():
    u, e = require_user()
    if e:
        return e
    q = (request.args.get("q") or "").strip()
    if len(q) < 2:
        return jsonify({"query": q, "groups": {}})
    conn = get_db()
    member_ids = visible_member_ids(conn, u)
    like = "%" + q.replace("\\", "\\\\").replace("%", "\\%") \
        .replace("_", "\\_") + "%"
    groups = {}

    def add(group, items):
        if items:
            groups[group] = items[:10]

    if member_ids:
        marks = ",".join("?" * len(member_ids))
        add("members", [{
            "title": r["name"], "subtitle": "Family member",
            "member_id": r["id"], "tab": "overview",
        } for r in conn.execute(
            "SELECT * FROM members WHERE id IN (%s) AND (name LIKE ?"
            " ESCAPE '\\' OR conditions LIKE ? ESCAPE '\\'"
            " OR allergies LIKE ? ESCAPE '\\') LIMIT 10" % marks,
            member_ids + [like, like, like])])
        add("lab", [{
            "title": "%s: %s" % (r["display_name"],
                                 r["value_text"] if r["value"] is None
                                 else _fmt_num(r["value"])),
            "subtitle": "%s · report %s" % (r["member_name"],
                                            r["report_date"]),
            "date": r["report_date"], "member_id": r["member_id"],
            "tab": "reports", "report_id": r["report_id"],
        } for r in conn.execute(
            "SELECT lv.*, rp.report_date, rp.member_id,"
            " mb.name AS member_name FROM lab_values lv"
            " JOIN reports rp ON rp.id=lv.report_id"
            " JOIN members mb ON mb.id=rp.member_id"
            " WHERE rp.member_id IN (%s) AND (lv.display_name LIKE ?"
            " ESCAPE '\\' OR lv.value_text LIKE ? ESCAPE '\\'"
            " OR rp.lab_name LIKE ? ESCAPE '\\')"
            " ORDER BY rp.report_date DESC LIMIT 10" % marks,
            member_ids + [like, like, like])])
        add("medicines", [{
            "title": "%s %s" % (r["name"], r["strength"] or ""),
            "subtitle": "%s · %s" % (r["member_name"],
                                     "current" if r["active"] else "past"),
            "member_id": r["member_id"], "tab": "medicines",
        } for r in conn.execute(
            "SELECT md.*, mb.name AS member_name FROM medicines md"
            " JOIN members mb ON mb.id=md.member_id"
            " WHERE md.member_id IN (%s) AND (md.name LIKE ? ESCAPE '\\'"
            " OR md.generic LIKE ? ESCAPE '\\' OR md.doctor LIKE ?"
            " ESCAPE '\\') ORDER BY md.active DESC LIMIT 10" % marks,
            member_ids + [like, like, like])])
        add("visits", [{
            "title": r["doctor"] or "Doctor visit",
            "subtitle": "%s · %s" % (r["member_name"],
                                     r["problem"] or r["speciality"] or ""),
            "date": r["visit_date"], "member_id": r["member_id"],
            "tab": "visits",
        } for r in conn.execute(
            "SELECT dv.*, mb.name AS member_name FROM doctor_visits dv"
            " JOIN members mb ON mb.id=dv.member_id"
            " WHERE dv.member_id IN (%s) AND (dv.doctor LIKE ?"
            " ESCAPE '\\' OR dv.problem LIKE ? ESCAPE '\\'"
            " OR dv.advice LIKE ? ESCAPE '\\'"
            " OR dv.speciality LIKE ? ESCAPE '\\')"
            " ORDER BY dv.visit_date DESC LIMIT 10" % marks,
            member_ids + [like, like, like, like])])
        add("vaccinations", [{
            "title": "%s vaccination" % r["vaccine_name"],
            "subtitle": "%s · %s%s" % (
                r["member_name"], r["dose_label"] or "dose",
                (" · next due " + r["next_due_date"])
                if r["next_due_date"] else ""),
            "date": r["date_given"], "member_id": r["member_id"],
            "tab": "vaccinations",
        } for r in conn.execute(
            "SELECT vc.*, mb.name AS member_name FROM vaccinations vc"
            " JOIN members mb ON mb.id=vc.member_id"
            " WHERE vc.member_id IN (%s) AND (vc.vaccine_name LIKE ?"
            " ESCAPE '\\' OR vc.hospital LIKE ? ESCAPE '\\'"
            " OR vc.batch_no LIKE ? ESCAPE '\\'"
            " OR vc.notes LIKE ? ESCAPE '\\')"
            " ORDER BY vc.date_given DESC LIMIT 10" % marks,
            member_ids + [like, like, like, like])])
        add("documents", [{
            "title": r["title"] or r["original_name"] or "Document",
            "subtitle": "%s · %s" % (r["member_name"] or "Pet",
                                     r["doc_type"] or ""),
            "date": r["doc_date"], "member_id": r["member_id"],
            "pet_id": r["pet_id"], "tab": "documents",
        } for r in conn.execute(
            "SELECT dc.*, mb.name AS member_name FROM documents dc"
            " LEFT JOIN members mb ON mb.id=dc.member_id"
            " WHERE (dc.member_id IN (%s) OR dc.pet_id IS NOT NULL)"
            " AND (dc.title LIKE ? ESCAPE '\\' OR dc.doc_type LIKE ?"
            " ESCAPE '\\' OR dc.original_name LIKE ? ESCAPE '\\')"
            " ORDER BY dc.id DESC LIMIT 10" % marks,
            member_ids + [like, like, like])])
        add("vitals", [{
            "title": r["note"], "subtitle": "%s · %s note"
            % (r["member_name"], r["type"]),
            "date": r["recorded_at"], "member_id": r["member_id"],
            "tab": "vitals",
        } for r in conn.execute(
            "SELECT vt.*, mb.name AS member_name FROM vitals vt"
            " JOIN members mb ON mb.id=vt.member_id"
            " WHERE vt.member_id IN (%s) AND vt.note LIKE ? ESCAPE '\\'"
            " ORDER BY vt.recorded_at DESC LIMIT 10" % marks,
            member_ids + [like])])
    add("catalog", [{
        "title": "%s %s" % (r["brand"], r["strength"] or ""),
        "subtitle": "Medicine database · %s" % (r["generic"] or ""),
        "tab": "catalog",
    } for r in conn.execute(
        "SELECT * FROM medicine_catalog WHERE brand LIKE ? ESCAPE '\\'"
        " OR generic LIKE ? ESCAPE '\\' ORDER BY brand LIMIT 10",
        [like, like])])
    add("pets", [{
        "title": r["title"], "subtitle": "%s · %s" % (r["pet_name"],
                                                      r["log_type"]),
        "date": r["log_date"], "pet_id": r["pet_id"], "tab": "pet",
    } for r in conn.execute(
        "SELECT pl.*, pt.name AS pet_name FROM pet_logs pl"
        " JOIN pets pt ON pt.id=pl.pet_id"
        " WHERE pl.title LIKE ? ESCAPE '\\' OR pl.details LIKE ?"
        " ESCAPE '\\' OR pt.name LIKE ? ESCAPE '\\'"
        " ORDER BY pl.log_date DESC LIMIT 10", [like, like, like])])
    return jsonify({"query": q, "groups": groups})


# --------------------------------------------------------------------------
# Backup + restore
# --------------------------------------------------------------------------

_BACKUP_NAME_RE = re.compile(
    r"^fhc-backup-(auto|manual|pre-restore)-\d{8}-\d{6}(-\d+)?\.zip$")


def _backup_files():
    BACKUPS_DIR.mkdir(parents=True, exist_ok=True)
    out = []
    # Newest first by mtime (same-second suffix names do not sort well).
    paths = sorted(BACKUPS_DIR.glob("fhc-backup-*.zip"),
                   key=lambda q: q.stat().st_mtime, reverse=True)
    for path in paths:
        m = _BACKUP_NAME_RE.match(path.name)
        if not m:
            continue
        st = path.stat()
        out.append({
            "name": path.name, "kind": m.group(1),
            "size": st.st_size,
            "created_at": datetime.fromtimestamp(
                st.st_mtime, tz()).strftime("%Y-%m-%d %H:%M:%S"),
        })
    return out


def create_backup(kind="manual"):
    """Create a backup zip in DATA_DIR/backups; returns file info dict.

    Zip holds manifest.json, family_health.db (consistent snapshot via
    sqlite backup API) and uploads/. Auto backups prune to last 7;
    manual/pre-restore backups are never auto-deleted.
    """
    if kind not in ("auto", "manual", "pre-restore"):
        kind = "manual"
    BACKUPS_DIR.mkdir(parents=True, exist_ok=True)
    stamp = now_local().strftime("%Y%m%d-%H%M%S")
    name = "fhc-backup-%s-%s.zip" % (kind, stamp)
    dest = BACKUPS_DIR / name
    suffix = 1
    while dest.exists():
        suffix += 1
        name = "fhc-backup-%s-%s-%d.zip" % (kind, stamp, suffix)
        dest = BACKUPS_DIR / name
    snapshot = TMP_DIR / ("backup-%s.db" % secrets.token_hex(6))
    src = connect()
    dst = sqlite3.connect(str(snapshot))
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    # Strip live secrets from the snapshot before zipping: a downloaded
    # backup must never carry the Telegram bot token, the session
    # signing key, or pending connect codes. Restore merges the
    # current token/secret back in. VACUUM purges deleted pages so the
    # secret bytes do not linger in free space inside the file.
    snap = sqlite3.connect(str(snapshot))
    try:
        snap.execute("PRAGMA secure_delete=ON")
        snap.execute(
            "DELETE FROM settings WHERE key IN"
            " ('telegram_bot_token','secret_key',"
            "  'central_telegram_connect_code',"
            "  'central_telegram_connect_code_expires',"
            "  'telegram_offset')")
        snap.execute(
            "UPDATE members SET telegram_connect_code=NULL,"
            " telegram_connect_code_expires=NULL")
        for table in ("login_attempts", "tmp_uploads",
                      "telegram_code_attempts"):
            try:
                snap.execute("DELETE FROM %s" % table)
            except sqlite3.OperationalError:
                pass
        snap.commit()
        snap.execute("VACUUM")
        snap.commit()
    finally:
        snap.close()
    try:
        with zipfile.ZipFile(str(dest), "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("manifest.json", json.dumps({
                "app": "family-health-central", "kind": kind,
                "created_at": now_iso(), "version": 2,
                "secrets_removed": True,
                "warning": "Contains full family health data. Store "
                           "safely. Telegram token and session key "
                           "were removed from this backup."}))
            zf.write(str(snapshot), "family_health.db")
            if UPLOADS_DIR.is_dir():
                for path in sorted(UPLOADS_DIR.rglob("*")):
                    if path.is_file():
                        zf.write(str(path),
                                 str(path.relative_to(DATA_DIR)))
    finally:
        try:
            snapshot.unlink()
        except OSError:
            pass
    if kind == "auto":
        autos = [b for b in _backup_files() if b["kind"] == "auto"]
        for old in autos[7:]:
            try:
                (BACKUPS_DIR / old["name"]).unlink()
            except OSError:
                pass
    info = [b for b in _backup_files() if b["name"] == name]
    return info[0] if info else {"name": name, "kind": kind,
                                  "size": dest.stat().st_size,
                                  "created_at": now_iso()}


def _backup_path_or_404(name):
    if not _BACKUP_NAME_RE.match(name or ""):
        return None
    path = BACKUPS_DIR / name
    return path if path.is_file() else None


@app.route("/api/backups")
def api_backups_list():
    _u, e = require_admin()
    if e:
        return e
    conn = get_db()
    backups = _backup_files()
    return jsonify({
        "backups": backups,
        "settings": {
            "enabled": setting_get("backup_enabled", "1", conn=conn) != "0",
            "time": setting_get("backup_time", "02:00", conn=conn),
            "keep_auto": 7,
            "last_auto_backup_date": setting_get(
                "last_auto_backup_date", conn=conn),
        },
        "last_backup": backups[0] if backups else None,
    })


@app.route("/api/backups/settings", methods=["PUT"])
def api_backups_settings():
    _u, e = require_admin()
    if e:
        return e
    d = body()
    conn = get_db()
    if "enabled" in d:
        setting_set("backup_enabled", "1" if d["enabled"] else "0",
                    conn=conn)
    if "time" in d:
        tm = str(d["time"] or "").strip()
        if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", tm):
            return err("Backup time must be HH:MM (24-hour)")
        setting_set("backup_time", tm, conn=conn)
    return jsonify({"ok": True,
                    "enabled": setting_get("backup_enabled", "1",
                                           conn=conn) != "0",
                    "time": setting_get("backup_time", "02:00", conn=conn)})


@app.route("/api/backups", methods=["POST"])
def api_backups_create():
    _u, e = require_admin()
    if e:
        return e
    info = create_backup("manual")
    return jsonify({"ok": True, "backup": info}), 201


@app.route("/api/backups/<name>/download")
def api_backups_download(name):
    _u, e = require_admin()
    if e:
        return e
    path = _backup_path_or_404(name)
    if not path:
        return err("Backup not found", 404)
    return send_file(str(path), as_attachment=True, download_name=name,
                     mimetype="application/zip")


@app.route("/api/backups/<name>", methods=["DELETE"])
def api_backups_delete(name):
    _u, e = require_admin()
    if e:
        return e
    path = _backup_path_or_404(name)
    if not path:
        return err("Backup not found", 404)
    path.unlink()
    return jsonify({"ok": True})


@app.route("/api/backups/<name>/restore", methods=["POST"])
def api_backups_restore(name):
    _u, e = require_admin()
    if e:
        return e
    if str(body().get("confirm") or "").strip() != "RESTORE":
        return err("Type RESTORE to confirm restore")
    path = _backup_path_or_404(name)
    if not path:
        return err("Backup not found", 404)
    # Validate zip structure + DB integrity before touching live data.
    try:
        zf = zipfile.ZipFile(str(path))
        names = zf.namelist()
    except Exception:
        return err("Backup file is not a valid zip")
    if "family_health.db" not in names:
        return err("Backup is missing family_health.db")
    for entry in names:
        if entry.startswith("/") or ".." in Path(entry).parts:
            return err("Backup contains unsafe paths")
        if not (entry in ("family_health.db", "manifest.json")
                or entry.startswith("uploads/")):
            return err("Backup contains unexpected files")
    check_db = TMP_DIR / ("restore-check-%s.db" % secrets.token_hex(6))
    try:
        check_db.write_bytes(zf.read("family_health.db"))
        probe = sqlite3.connect(str(check_db))
        try:
            integrity = probe.execute(
                "PRAGMA integrity_check").fetchone()[0]
            tables = {r[0] for r in probe.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
        finally:
            probe.close()
    except Exception:
        return err("Backup database could not be read")
    finally:
        try:
            check_db.unlink()
        except OSError:
            pass
    if integrity != "ok":
        return err("Backup database failed integrity check")
    if not {"users", "members", "reports"}.issubset(tables):
        return err("Backup database is missing required tables")
    # Capture current secrets: stripped backups (new) get them merged
    # back so Telegram + sessions keep working; old backups that still
    # contain their own token/secret keep theirs.
    current_token = setting_get("telegram_bot_token")
    current_secret = setting_get("secret_key")
    # Safety backup of current state first.
    safety = create_backup("pre-restore")
    # Close this request's DB connection before replacing the file.
    db = g.pop("db", None)
    if db is not None:
        db.close()
    for suffix in ("", "-wal", "-shm"):
        try:
            Path(str(DB_PATH) + suffix).unlink()
        except OSError:
            pass
    DB_PATH.write_bytes(zf.read("family_health.db"))
    # Replace uploads: move current aside, extract, drop the old copy.
    old_uploads = DATA_DIR / ("uploads-old-%s" % secrets.token_hex(4))
    if UPLOADS_DIR.is_dir():
        UPLOADS_DIR.rename(old_uploads)
    UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
    for entry in names:
        if entry.startswith("uploads/") and not entry.endswith("/"):
            dest = DATA_DIR / entry
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(zf.read(entry))
    for sub in (REPORTS_DIR, DOCUMENTS_DIR):
        sub.mkdir(parents=True, exist_ok=True)
    if old_uploads.is_dir():
        import shutil
        shutil.rmtree(old_uploads, ignore_errors=True)
    zf.close()
    init_db()
    if current_token and not setting_get("telegram_bot_token"):
        setting_set("telegram_bot_token", current_token)
    if current_secret and not setting_get("secret_key"):
        setting_set("secret_key", current_secret)
    session.clear()
    return jsonify({"ok": True, "restored": name,
                    "pre_restore_backup": safety["name"],
                    "relogin_required": True})


@app.route("/api/backup")
def api_backup():
    """Legacy endpoint: create a manual backup and download it."""
    _u, e = require_admin()
    if e:
        return e
    info = create_backup("manual")
    return send_file(str(BACKUPS_DIR / info["name"]), as_attachment=True,
                     download_name=info["name"],
                     mimetype="application/zip")

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=PORT)
