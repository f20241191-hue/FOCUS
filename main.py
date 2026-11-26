"""FOCUS API — Phase 5 community foundation.

Local development backend. SQLite is intentionally retained for this milestone;
production global rankings require deployment with a shared PostgreSQL database.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
from typing import Any

from fastapi import FastAPI, Header, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "focus.db"
SECRET_PATH = BASE_DIR / ".focus_auth_secret"
IST = ZoneInfo("Asia/Kolkata")
TOKEN_TTL_HOURS = 24 * 7
PBKDF2_ITERATIONS = 310_000
app = FastAPI(title="FOCUS API", version="0.5.0")
AGENT_LAST_HEARTBEAT: dict[str, Any] | None = None


def load_secret() -> bytes:
    env_secret = os.environ.get("FOCUS_AUTH_SECRET")
    if env_secret:
        return env_secret.encode("utf-8")
    if not SECRET_PATH.exists():
        SECRET_PATH.write_bytes(secrets.token_bytes(48))
    return SECRET_PATH.read_bytes()


AUTH_SECRET = load_secret()


def connect():
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def now():
    return datetime.now(timezone.utc)


def iso(dt):
    return dt.isoformat() if dt else None


def init_db():
    with connect() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS session_state (
            id INTEGER PRIMARY KEY CHECK (id = 1), status TEXT NOT NULL,
            duration_seconds INTEGER NOT NULL, remaining_seconds INTEGER NOT NULL,
            deadline TEXT, started_at TEXT, updated_at TEXT NOT NULL)""")
        db.execute("""CREATE TABLE IF NOT EXISTS settings (
            id INTEGER PRIMARY KEY CHECK (id = 1), payload TEXT NOT NULL)""")
        db.execute("""CREATE TABLE IF NOT EXISTS history (
            id INTEGER PRIMARY KEY AUTOINCREMENT, started_at TEXT NOT NULL,
            completed_at TEXT NOT NULL, duration_seconds INTEGER NOT NULL)""")
        db.execute("INSERT OR IGNORE INTO session_state VALUES (1, 'idle', 3000, 3000, NULL, NULL, ?)", (iso(now()),))
        db.execute("INSERT OR IGNORE INTO settings VALUES (1, ?)", (json.dumps({
            "apps": {"Steam": True, "Discord": True, "Game clients": True, "Notepad": False},
            "sites": ["instagram.com", "reddit.com", "x.com"], "strict_mode": True
        }),))

        # Safe, additive migration for Phase 4 databases.
        history_cols = {r["name"] for r in db.execute("PRAGMA table_info(history)")}
        if "user_id" not in history_cols:
            db.execute("ALTER TABLE history ADD COLUMN user_id TEXT")

        db.executescript("""
        CREATE TABLE IF NOT EXISTS users (
            id TEXT PRIMARY KEY,
            username TEXT NOT NULL COLLATE NOCASE UNIQUE,
            password_salt TEXT NOT NULL,
            password_hash TEXT NOT NULL,
            created_at TEXT NOT NULL,
            is_active INTEGER NOT NULL DEFAULT 1
        );
        CREATE TABLE IF NOT EXISTS active_account (
            id INTEGER PRIMARY KEY CHECK (id=1), user_id TEXT,
            FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE SET NULL
        );
        INSERT OR IGNORE INTO active_account(id,user_id) VALUES (1,NULL);
        CREATE TABLE IF NOT EXISTS groups (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL COLLATE NOCASE UNIQUE,
            description TEXT NOT NULL DEFAULT '',
            visibility TEXT NOT NULL CHECK(visibility IN ('public','private')),
            owner_id TEXT NOT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY(owner_id) REFERENCES users(id) ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS group_members (
            group_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            role TEXT NOT NULL DEFAULT 'member' CHECK(role IN ('owner','member')),
            joined_at TEXT NOT NULL,
            PRIMARY KEY(group_id,user_id),
            FOREIGN KEY(group_id) REFERENCES groups(id) ON DELETE CASCADE,
            FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS group_invites (
            id TEXT PRIMARY KEY,
            group_id TEXT NOT NULL,
            token_hash TEXT NOT NULL UNIQUE,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            max_uses INTEGER NOT NULL DEFAULT 20,
            uses INTEGER NOT NULL DEFAULT 0,
            revoked INTEGER NOT NULL DEFAULT 0,
            FOREIGN KEY(group_id) REFERENCES groups(id) ON DELETE CASCADE,
            FOREIGN KEY(created_by) REFERENCES users(id) ON DELETE CASCADE
        );
        CREATE INDEX IF NOT EXISTS idx_history_user_completed ON history(user_id,completed_at);
        CREATE INDEX IF NOT EXISTS idx_groups_visibility_name ON groups(visibility,name);
        CREATE INDEX IF NOT EXISTS idx_members_user ON group_members(user_id);
        """)
        # Add the Notepad test rule to older settings without resetting preferences.
        row = db.execute("SELECT payload FROM settings WHERE id=1").fetchone()
        payload = json.loads(row["payload"])
        payload.setdefault("apps", {}).setdefault("Notepad", False)
        db.execute("UPDATE settings SET payload=? WHERE id=1", (json.dumps(payload),))


init_db()


# ---------- Authentication helpers ----------
def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def issue_token(user_id: str) -> str:
    exp = int((now() + timedelta(hours=TOKEN_TTL_HOURS)).timestamp())
    payload = b64url(json.dumps({"sub": user_id, "exp": exp}, separators=(",", ":")).encode())
    signature = b64url(hmac.new(AUTH_SECRET, payload.encode(), hashlib.sha256).digest())
    return payload + "." + signature


def current_user(authorization: str | None = Header(default=None)):
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "Sign in to continue")
    token = authorization[7:].strip()
    try:
        payload_part, signature_part = token.split(".", 1)
        expected = b64url(hmac.new(AUTH_SECRET, payload_part.encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(signature_part, expected):
            raise ValueError("bad signature")
        padded = payload_part + "=" * (-len(payload_part) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded.encode()))
        if int(payload["exp"]) < int(now().timestamp()):
            raise ValueError("expired")
        user_id = str(payload["sub"])
    except Exception:
        raise HTTPException(401, "Your session expired. Please sign in again.")
    with connect() as db:
        user = db.execute("SELECT id,username,is_active FROM users WHERE id=?", (user_id,)).fetchone()
    if not user or not user["is_active"]:
        raise HTTPException(401, "Account unavailable. Please sign in again.")
    return dict(user)


def require_user(authorization: str | None):
    return current_user(authorization)


def weekly_window():
    """Weekly window ends Sunday 12:59:00 PM India time; returns UTC ISO bounds."""
    local_now = now().astimezone(IST)
    days_until_sunday = (6 - local_now.weekday()) % 7
    cutoff = (local_now + timedelta(days=days_until_sunday)).replace(hour=12, minute=59, second=0, microsecond=0)
    if cutoff <= local_now:
        cutoff += timedelta(days=7)
    start = cutoff - timedelta(days=7)
    return start.astimezone(timezone.utc), cutoff.astimezone(timezone.utc)


def weekly_minutes_for_user(db, user_id: str, start: datetime, end: datetime) -> int:
    row = db.execute("""SELECT COALESCE(SUM(duration_seconds),0) AS seconds FROM history
        WHERE user_id=? AND completed_at>=? AND completed_at<?""",
        (user_id, iso(start), iso(end))).fetchone()
    return int(row["seconds"] // 60)


def membership(db, group_id: str, user_id: str):
    return db.execute("SELECT role FROM group_members WHERE group_id=? AND user_id=?", (group_id, user_id)).fetchone()


# ---------- Request models ----------
class StartRequest(BaseModel):
    duration_seconds: int = Field(ge=60, le=14400)

class PauseRequest(BaseModel):
    remaining_seconds: int = Field(ge=0, le=14400)

class SettingsRequest(BaseModel):
    apps: dict[str, bool]
    sites: list[str]
    strict_mode: bool

class AgentHeartbeat(BaseModel):
    version: str = Field(max_length=32)
    pid: int = Field(ge=1)
    process_count: int = Field(ge=0, le=5000)
    process_names: list[str] = Field(default_factory=list, max_length=500)
    session_status: str = Field(max_length=20)
    enabled_app_rules: int = Field(ge=0, le=500)
    enforcement_status: str = Field(default="monitoring", max_length=300)

class RegisterRequest(BaseModel):
    username: str = Field(min_length=3, max_length=20, pattern=r"^[A-Za-z0-9_]+$")
    password: str = Field(min_length=10, max_length=128)

class LoginRequest(BaseModel):
    username: str = Field(min_length=3, max_length=20)
    password: str = Field(min_length=1, max_length=128)

class GroupCreateRequest(BaseModel):
    name: str = Field(min_length=3, max_length=32)
    description: str = Field(default="", max_length=240)
    visibility: str = Field(pattern=r"^(public|private)$")

class InviteJoinRequest(BaseModel):
    invite_code: str = Field(min_length=16, max_length=128)


# ---------- Existing local focus/session API ----------
def active_local_user_id(db):
    row = db.execute("SELECT user_id FROM active_account WHERE id=1").fetchone()
    return row["user_id"] if row else None


def read_state(db):
    row = db.execute("SELECT * FROM session_state WHERE id=1").fetchone()
    status = row["status"]
    remaining = row["remaining_seconds"]
    deadline = datetime.fromisoformat(row["deadline"]) if row["deadline"] else None
    if status == "running" and deadline:
        remaining = max(0, int((deadline - now()).total_seconds()))
        if remaining == 0:
            status = "completed"
            db.execute("UPDATE session_state SET status='completed', remaining_seconds=0, deadline=NULL, updated_at=? WHERE id=1", (iso(now()),))
            if row["started_at"]:
                user_id = active_local_user_id(db)
                db.execute("INSERT INTO history(started_at, completed_at, duration_seconds, user_id) VALUES (?, ?, ?, ?)",
                           (row["started_at"], iso(now()), row["duration_seconds"], user_id))
    return {"status": status, "duration_seconds": row["duration_seconds"],
            "remaining_seconds": remaining, "deadline": iso(deadline) if status == "running" else None,
            "started_at": row["started_at"]}


@app.get("/api/state")
def get_state():
    with connect() as db:
        state = read_state(db)
        settings = json.loads(db.execute("SELECT payload FROM settings WHERE id=1").fetchone()[0])
        history = [dict(r) for r in db.execute("SELECT id, started_at, completed_at, duration_seconds FROM history ORDER BY id DESC LIMIT 20")]
        today = now().date().isoformat()
        today_rows = db.execute("SELECT COUNT(*) AS count, COALESCE(SUM(duration_seconds),0) AS seconds FROM history WHERE substr(completed_at,1,10)=?", (today,)).fetchone()
        return {"session": state, "settings": settings, "history": history,
                "today": {"sessions": today_rows["count"], "seconds": today_rows["seconds"]},
                "agent": agent_status()}

@app.post("/api/session/start")
def start_session(req: StartRequest):
    with connect() as db:
        state = read_state(db)
        if state["status"] == "running":
            raise HTTPException(409, "A focus session is already running")
        started = now(); deadline = started + timedelta(seconds=req.duration_seconds)
        db.execute("UPDATE session_state SET status='running', duration_seconds=?, remaining_seconds=?, deadline=?, started_at=?, updated_at=? WHERE id=1",
                   (req.duration_seconds, req.duration_seconds, iso(deadline), iso(started), iso(started)))
        return read_state(db)

@app.post("/api/session/resume")
def resume_session():
    with connect() as db:
        row = db.execute("SELECT status, remaining_seconds FROM session_state WHERE id=1").fetchone()
        if row["status"] != "paused": raise HTTPException(409, "No paused session to resume")
        started = now(); deadline = started + timedelta(seconds=row["remaining_seconds"])
        db.execute("UPDATE session_state SET status='running', deadline=?, updated_at=? WHERE id=1", (iso(deadline), iso(started)))
        return read_state(db)

@app.post("/api/session/pause")
def pause_session(req: PauseRequest):
    with connect() as db:
        row = db.execute("SELECT status FROM session_state WHERE id=1").fetchone()
        if row["status"] != "running": raise HTTPException(409, "No running session to pause")
        db.execute("UPDATE session_state SET status='paused', remaining_seconds=?, deadline=NULL, updated_at=? WHERE id=1", (req.remaining_seconds, iso(now())))
        return read_state(db)

@app.post("/api/session/emergency-stop")
@app.post("/api/session/reset")
def reset_session():
    with connect() as db:
        db.execute("UPDATE session_state SET status='idle', remaining_seconds=duration_seconds, deadline=NULL, started_at=NULL, updated_at=? WHERE id=1", (iso(now()),))
        return read_state(db)

@app.post("/api/session/configure")
def configure_session(req: StartRequest):
    with connect() as db:
        row = db.execute("SELECT status FROM session_state WHERE id=1").fetchone()
        if row["status"] == "running": raise HTTPException(409, "Pause or reset the running session first")
        db.execute("UPDATE session_state SET status='idle', duration_seconds=?, remaining_seconds=?, deadline=NULL, started_at=NULL, updated_at=? WHERE id=1", (req.duration_seconds, req.duration_seconds, iso(now())))
        return read_state(db)

@app.put("/api/settings")
def save_settings(req: SettingsRequest):
    clean_sites = []
    for site in req.sites:
        value = site.strip().lower().replace("https://", "").replace("http://", "").split("/")[0]
        if value and "." in value and " " not in value: clean_sites.append(value)
    payload = {"apps": req.apps, "sites": list(dict.fromkeys(clean_sites)), "strict_mode": req.strict_mode}
    with connect() as db: db.execute("UPDATE settings SET payload=? WHERE id=1", (json.dumps(payload),))
    return payload


def agent_status():
    if not AGENT_LAST_HEARTBEAT:
        return {"connected": False, "last_seen": None, "version": None, "pid": None,
                "process_count": 0, "session_status": None, "enforcement_status": "agent not connected"}
    last_seen = datetime.fromisoformat(AGENT_LAST_HEARTBEAT["last_seen"])
    connected = (now() - last_seen).total_seconds() <= 20
    return {"connected": connected, "last_seen": AGENT_LAST_HEARTBEAT["last_seen"],
            "version": AGENT_LAST_HEARTBEAT["version"], "pid": AGENT_LAST_HEARTBEAT["pid"],
            "process_count": AGENT_LAST_HEARTBEAT["process_count"],
            "session_status": AGENT_LAST_HEARTBEAT["session_status"],
            "enforcement_status": AGENT_LAST_HEARTBEAT.get("enforcement_status", "monitoring")}

@app.get("/api/agent/config")
def get_agent_config():
    with connect() as db:
        state = read_state(db); settings = json.loads(db.execute("SELECT payload FROM settings WHERE id=1").fetchone()[0])
        return {"session": state, "settings": settings}

@app.post("/api/agent/heartbeat")
def agent_heartbeat(req: AgentHeartbeat):
    global AGENT_LAST_HEARTBEAT
    AGENT_LAST_HEARTBEAT = {"version": req.version, "pid": req.pid, "process_count": req.process_count,
        "process_names": req.process_names, "session_status": req.session_status,
        "enabled_app_rules": req.enabled_app_rules, "enforcement_status": req.enforcement_status,
        "last_seen": iso(now())}
    return {"ok": True, "received_at": AGENT_LAST_HEARTBEAT["last_seen"]}

@app.get("/api/agent/status")
def get_agent_status(): return agent_status()


# ---------- Accounts ----------
def password_record(password: str):
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS)
    return salt.hex(), digest.hex()


def password_matches(password: str, salt_hex: str, expected_hex: str) -> bool:
    actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), PBKDF2_ITERATIONS).hex()
    return hmac.compare_digest(actual, expected_hex)


@app.post("/api/auth/register")
def register(req: RegisterRequest):
    username = req.username.strip()
    if len(username) < 3: raise HTTPException(422, "Username must contain at least 3 characters")
    salt, digest = password_record(req.password)
    user_id = secrets.token_hex(16)
    try:
        with connect() as db:
            active = active_local_user_id(db)
            session = db.execute("SELECT status FROM session_state WHERE id=1").fetchone()
            if session and session["status"] in ("running", "paused"):
                raise HTTPException(409, "Finish or emergency-stop the current focus session before creating or switching accounts")
            db.execute("INSERT INTO users(id,username,password_salt,password_hash,created_at) VALUES(?,?,?,?,?)",
                       (user_id, username, salt, digest, iso(now())))
            db.execute("UPDATE active_account SET user_id=? WHERE id=1", (user_id,))
    except sqlite3.IntegrityError:
        raise HTTPException(409, "That username is already taken")
    return {"access_token": issue_token(user_id), "token_type": "bearer", "username": username}

@app.post("/api/auth/login")
def login(req: LoginRequest):
    with connect() as db:
        user = db.execute("SELECT * FROM users WHERE username=? COLLATE NOCASE", (req.username.strip(),)).fetchone()
        if not user or not password_matches(req.password, user["password_salt"], user["password_hash"]):
            raise HTTPException(401, "Incorrect username or password")
        if not user["is_active"]: raise HTTPException(403, "This account is disabled")
        active = active_local_user_id(db)
        session = db.execute("SELECT status FROM session_state WHERE id=1").fetchone()
        if session and session["status"] in ("running", "paused") and active != user["id"]:
            raise HTTPException(409, "Finish or emergency-stop the current focus session before switching accounts")
        db.execute("UPDATE active_account SET user_id=? WHERE id=1", (user["id"],))
        return {"access_token": issue_token(user["id"]), "token_type": "bearer", "username": user["username"]}

@app.get("/api/auth/me")
def me(authorization: str | None = Header(default=None)):
    user = require_user(authorization)
    return {"username": user["username"]}

@app.post("/api/auth/logout")
def logout(authorization: str | None = Header(default=None)):
    user = require_user(authorization)
    with connect() as db:
        session = db.execute("SELECT status FROM session_state WHERE id=1").fetchone()
        active = active_local_user_id(db)
        if session and session["status"] in ("running", "paused") and active == user["id"]:
            raise HTTPException(409, "Stop or finish your focus session before signing out")
        if active == user["id"]:
            db.execute("UPDATE active_account SET user_id=NULL WHERE id=1")
    return {"logged_out": True}


# ---------- Global leaderboard ----------
@app.get("/api/leaderboard/global")
def global_leaderboard(limit: int = Query(default=100, ge=1, le=100), authorization: str | None = Header(default=None)):
    require_user(authorization)
    start, end = weekly_window()
    with connect() as db:
        rows = db.execute("""SELECT u.username, COALESCE(SUM(h.duration_seconds),0) AS seconds
            FROM users u LEFT JOIN history h ON h.user_id=u.id AND h.completed_at>=? AND h.completed_at<?
            WHERE u.is_active=1 GROUP BY u.id,u.username
            ORDER BY seconds DESC,u.username COLLATE NOCASE ASC LIMIT ?""", (iso(start), iso(end), limit)).fetchall()
    return {"period_start": iso(start), "period_end": iso(end), "reset_time": "Sunday 12:59 PM IST",
            "leaderboard": [{"rank": i, "username": r["username"], "hours": round(r["seconds"] / 3600, 2)} for i, r in enumerate(rows, 1)]}


# ---------- Groups ----------
@app.post("/api/groups")
def create_group(req: GroupCreateRequest, authorization: str | None = Header(default=None)):
    user = require_user(authorization)
    name = " ".join(req.name.strip().split())
    if len(name) < 3: raise HTTPException(422, "Group name must contain at least 3 characters")
    if not re.fullmatch(r"[\w .-]+", name, flags=re.UNICODE): raise HTTPException(422, "Use letters, numbers, spaces, dots or hyphens in group names")
    group_id = secrets.token_hex(12); created = iso(now())
    try:
        with connect() as db:
            db.execute("INSERT INTO groups(id,name,description,visibility,owner_id,created_at) VALUES(?,?,?,?,?,?)",
                       (group_id, name, req.description.strip(), req.visibility, user["id"], created))
            db.execute("INSERT INTO group_members(group_id,user_id,role,joined_at) VALUES(?,?, 'owner', ?)",
                       (group_id, user["id"], created))
    except sqlite3.IntegrityError:
        raise HTTPException(409, "A group with that name already exists")
    return {"id": group_id, "name": name, "description": req.description.strip(), "visibility": req.visibility, "role": "owner", "member_count": 1}

@app.get("/api/groups")
def discover_groups(search: str = Query(default="", max_length=40), limit: int = Query(default=50, ge=1, le=100), authorization: str | None = Header(default=None)):
    user = require_user(authorization)
    pattern = "%" + search.strip().replace("%", "") + "%"
    with connect() as db:
        rows = db.execute("""SELECT g.id,g.name,g.description,g.visibility,g.created_at,
            (SELECT COUNT(*) FROM group_members m WHERE m.group_id=g.id) AS member_count,
            (SELECT role FROM group_members m WHERE m.group_id=g.id AND m.user_id=?) AS my_role
            FROM groups g WHERE (g.visibility='public' OR g.owner_id=? OR EXISTS
            (SELECT 1 FROM group_members x WHERE x.group_id=g.id AND x.user_id=?))
            AND g.name LIKE ? COLLATE NOCASE ORDER BY member_count DESC,g.name COLLATE NOCASE LIMIT ?""",
            (user["id"], user["id"], user["id"], pattern, limit)).fetchall()
    return {"groups": [dict(r) for r in rows]}

@app.get("/api/groups/mine")
def my_groups(authorization: str | None = Header(default=None)):
    user = require_user(authorization)
    with connect() as db:
        rows = db.execute("""SELECT g.id,g.name,g.description,g.visibility,m.role,
            (SELECT COUNT(*) FROM group_members x WHERE x.group_id=g.id) AS member_count
            FROM group_members m JOIN groups g ON g.id=m.group_id WHERE m.user_id=?
            ORDER BY g.name COLLATE NOCASE""", (user["id"],)).fetchall()
    return {"groups": [dict(r) for r in rows]}

@app.post("/api/groups/{group_id}/join")
def join_public_group(group_id: str, authorization: str | None = Header(default=None)):
    user = require_user(authorization); stamp = iso(now())
    with connect() as db:
        group = db.execute("SELECT visibility FROM groups WHERE id=?", (group_id,)).fetchone()
        if not group: raise HTTPException(404, "Group not found")
        if group["visibility"] != "public": raise HTTPException(403, "Private groups require an invitation")
        db.execute("INSERT OR IGNORE INTO group_members(group_id,user_id,role,joined_at) VALUES(?,?, 'member', ?)", (group_id, user["id"], stamp))
    return {"joined": True}

@app.post("/api/groups/{group_id}/invites")
def create_invite(group_id: str, authorization: str | None = Header(default=None)):
    user = require_user(authorization); code = secrets.token_urlsafe(24); invite_id = secrets.token_hex(12)
    with connect() as db:
        group = db.execute("SELECT id FROM groups WHERE id=?", (group_id,)).fetchone()
        if not group: raise HTTPException(404, "Group not found")
        member = membership(db, group_id, user["id"])
        if not member or member["role"] != "owner": raise HTTPException(403, "Only the group owner can create invitations")
        created = now(); expires = created + timedelta(days=7)
        db.execute("INSERT INTO group_invites(id,group_id,token_hash,created_by,created_at,expires_at) VALUES(?,?,?,?,?,?)",
                   (invite_id, group_id, hashlib.sha256(code.encode()).hexdigest(), user["id"], iso(created), iso(expires)))
    return {"invite_code": code, "expires_at": iso(expires), "note": "Copy this code now; it is shown only once."}

@app.post("/api/groups/join-by-invite")
def join_by_invite(req: InviteJoinRequest, authorization: str | None = Header(default=None)):
    user = require_user(authorization); digest = hashlib.sha256(req.invite_code.encode()).hexdigest()
    with connect() as db:
        invite = db.execute("SELECT * FROM group_invites WHERE token_hash=? AND revoked=0", (digest,)).fetchone()
        if not invite: raise HTTPException(404, "Invitation not found or revoked")
        if datetime.fromisoformat(invite["expires_at"]) <= now(): raise HTTPException(410, "Invitation expired")
        if invite["uses"] >= invite["max_uses"]: raise HTTPException(410, "Invitation has reached its use limit")
        cur = db.execute("INSERT OR IGNORE INTO group_members(group_id,user_id,role,joined_at) VALUES(?,?, 'member', ?)",
                         (invite["group_id"], user["id"], iso(now())))
        if cur.rowcount:
            db.execute("UPDATE group_invites SET uses=uses+1 WHERE id=?", (invite["id"],))
    return {"joined": True, "group_id": invite["group_id"]}

@app.get("/api/groups/{group_id}/leaderboard")
def group_leaderboard(group_id: str, limit: int = Query(default=100, ge=1, le=100), authorization: str | None = Header(default=None)):
    user = require_user(authorization); start, end = weekly_window()
    with connect() as db:
        group = db.execute("SELECT id,name,visibility FROM groups WHERE id=?", (group_id,)).fetchone()
        if not group: raise HTTPException(404, "Group not found")
        if group["visibility"] == "private" and not membership(db, group_id, user["id"]):
            raise HTTPException(403, "This is a private group")
        rows = db.execute("""SELECT u.username,COALESCE(SUM(h.duration_seconds),0) AS seconds
            FROM group_members m JOIN users u ON u.id=m.user_id
            LEFT JOIN history h ON h.user_id=u.id AND h.completed_at>=? AND h.completed_at<?
            WHERE m.group_id=? AND u.is_active=1 GROUP BY u.id,u.username
            ORDER BY seconds DESC,u.username COLLATE NOCASE ASC LIMIT ?""",
            (iso(start), iso(end), group_id, limit)).fetchall()
    return {"group": group["name"], "period_start": iso(start), "period_end": iso(end),
            "leaderboard": [{"rank": i, "username": r["username"], "hours": round(r["seconds"] / 3600, 2)} for i, r in enumerate(rows, 1)]}

@app.delete("/api/groups/{group_id}/members/me")
def leave_group(group_id: str, authorization: str | None = Header(default=None)):
    user = require_user(authorization)
    with connect() as db:
        member = membership(db, group_id, user["id"])
        if not member: raise HTTPException(404, "You are not a member of this group")
        if member["role"] == "owner": raise HTTPException(409, "Group owner must transfer ownership or delete the group first")
        db.execute("DELETE FROM group_members WHERE group_id=? AND user_id=?", (group_id, user["id"]))
    return {"left": True}

@app.delete("/api/groups/{group_id}")
def delete_group(group_id: str, authorization: str | None = Header(default=None)):
    user = require_user(authorization)
    with connect() as db:
        group = db.execute("SELECT owner_id FROM groups WHERE id=?", (group_id,)).fetchone()
        if not group: raise HTTPException(404, "Group not found")
        if group["owner_id"] != user["id"]: raise HTTPException(403, "Only the group owner can delete it")
        db.execute("DELETE FROM groups WHERE id=?", (group_id,))
    return {"deleted": True}


@app.get("/community")
def community_page():
    return FileResponse(BASE_DIR / "community.html")

@app.get("/")
def home():
    return FileResponse(BASE_DIR / "index.html")

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="127.0.0.1", port=8000, reload=False)
