"""Roulette: random video chat. REST API (FastAPI) + WebSocket matchmaking."""
import asyncio
import copy
import hashlib
import json
import logging
import secrets
from datetime import datetime
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, Header, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

log = logging.getLogger("roulette")
logging.basicConfig(level=logging.INFO)

# ======================= 1. SETTINGS =======================
MAX_REPORTS = 3                  # different people reporting a user -> automatic ban
ROLES = ("user", "moderator")

# ======================= 2. STORAGE ========================
BASE = Path(__file__).parent
STATIC = BASE / "static"
USERS_FILE = BASE / "users.json"
SESSIONS_FILE = BASE / "sessions.json"
REPORTS_FILE = BASE / "reports.json"

STARTER_USERS = [
    {"id": 1, "name": "Aarav", "interests": ["music", "cricket"], "banned": False},
    {"id": 2, "name": "Diya", "interests": ["movies", "music"], "banned": False},
    {"id": 3, "name": "Kabir", "interests": ["coding"], "banned": False},
]


def save_data(path: Path, data: list):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    tmp.replace(path)                       # replace only after a full, successful write


def load_data(path: Path, starter: list) -> list:
    if not path.exists():                   # first start: create the file with starter data
        save_data(path, starter)
        return copy.deepcopy(starter)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, list):
            raise ValueError("file must contain a list")
        return data
    except (ValueError, OSError) as err:    # damaged file: keep a copy, start fresh, never crash
        log.error("%s is damaged (%s). Saved as .bad and reset.", path.name, err)
        try:
            path.replace(path.with_suffix(".bad"))
        except OSError:
            pass
        save_data(path, starter)
        return copy.deepcopy(starter)


users = load_data(USERS_FILE, STARTER_USERS)
sessions = load_data(SESSIONS_FILE, [])
reports = load_data(REPORTS_FILE, [])


# ======================= 3. MODELS =========================
class UserIn(BaseModel):
    name: str = Field(min_length=2, max_length=30)
    email: str
    password: str = Field(min_length=8, max_length=128)
    interests: list[str] = Field(default_factory=list, max_length=5)


class LoginIn(BaseModel):
    email: str
    password: str


class UserPatch(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=30)
    interests: list[str] | None = Field(default=None, max_length=5)


class UserOut(BaseModel):
    id: int
    name: str
    interests: list[str]
    banned: bool
    report_count: int


class SessionOut(BaseModel):
    id: int
    user_a: int
    user_b: int
    started_at: str
    ended_at: str | None
    status: Literal["active", "ended"]
    end_reason: str | None


class ReportIn(BaseModel):
    session_id: int = Field(gt=0)
    reporter_id: int = Field(gt=0)
    reported_id: int = Field(gt=0)
    reason: str = Field(min_length=3, max_length=200)


class ReportPatch(BaseModel):
    status: Literal["reviewed", "dismissed"]


class ReportOut(BaseModel):
    id: int
    session_id: int
    reporter_id: int
    reported_id: int
    reason: str
    status: Literal["open", "reviewed", "dismissed"]
    created_at: str


# ======================= 4. HELPERS ========================
def check_role(x_role: str | None, allowed: tuple):
    if x_role not in ROLES:
        raise HTTPException(401, "Send the header X-Role with the value user or moderator")
    if x_role not in allowed:
        raise HTTPException(403, f"The role '{x_role}' is not allowed to do this")


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def next_id(items: list) -> int:
    return max((i["id"] for i in items), default=0) + 1


def find_user(user_id: int) -> dict:
    for u in users:
        if u["id"] == user_id:
            return u
    raise HTTPException(404, "User not found")


def find_session(session_id: int) -> dict:
    for s in sessions:
        if s["id"] == session_id:
            return s
    raise HTTPException(404, "Session not found")


def find_report(report_id: int) -> dict:
    for r in reports:
        if r["id"] == report_id:
            return r
    raise HTTPException(404, "Report not found")


def active_session_of(user_id: int):
    return next((s for s in sessions if s["status"] == "active"
                 and user_id in (s["user_a"], s["user_b"])), None)


def report_count(user_id: int) -> int:
    """How many different people have an (undismissed) report against this user."""
    return len({r["reporter_id"] for r in reports
                if r["reported_id"] == user_id and r["status"] != "dismissed"})


def user_out(u: dict) -> UserOut:
    return UserOut(**u, report_count=report_count(u["id"]))


def clean_interests(items: list[str]) -> list[str]:
    return [i.strip().lower() for i in items if i.strip()]


def clean_name(name: str, ignore_id: int | None = None) -> str:
    name = name.strip()
    if len(name) < 2:
        raise HTTPException(422, "Name must have at least 2 characters")
    if any(u["name"].lower() == name.lower() and u["id"] != ignore_id for u in users):
        raise HTTPException(409, "That name is already taken")
    return name


async def file_report(session_id: int, reporter_id: int, reported_id: int, reason: str) -> dict:
    """Shared by POST /reports and the Report button. Checks the rules, then saves."""
    session = find_session(session_id)
    find_user(reporter_id)
    reported = find_user(reported_id)
    if reporter_id == reported_id:
        raise HTTPException(400, "You cannot report yourself")
    if {reporter_id, reported_id} != {session["user_a"], session["user_b"]}:
        raise HTTPException(400, "Both users must have taken part in that session")
    if any(r["session_id"] == session_id and r["reporter_id"] == reporter_id
           and r["reported_id"] == reported_id for r in reports):
        raise HTTPException(409, "You already reported this user for this session")
    report = {"id": next_id(reports), "session_id": session_id, "reporter_id": reporter_id,
              "reported_id": reported_id, "reason": reason, "status": "open", "created_at": now()}
    reports.append(report)
    save_data(REPORTS_FILE, reports)
    if report_count(reported_id) >= MAX_REPORTS and not reported["banned"]:
        reported["banned"] = True
        save_data(USERS_FILE, users)
        await mm.kick(reported_id, "You were banned after too many reports.")
    return report


# ============== MATCHMAKING (WebSocket side) ==============
class Peer:
    def __init__(self, ws: WebSocket, user_id: int):
        self.ws = ws
        self.user_id = user_id
        self.session_id: int | None = None
        self.partner: "Peer | None" = None

    async def send(self, data: dict):
        try:
            await self.ws.send_json(data)
        except Exception:
            pass


class Matchmaker:
    """Queue of waiting users. The moment two free users exist they are paired and a
    Session record is saved. Rules: banned users cannot queue, one chat at a time,
    nobody is re-matched with someone they skipped, shared interests are preferred."""

    def __init__(self):
        self.online: dict[int, Peer] = {}
        self.queue: list[Peer] = []
        self.skipped: dict[int, set] = {}
        self.lock = asyncio.Lock()

    async def end(self, session: dict, reason: str, quiet: "Peer | None" = None):
        if session["status"] != "active":
            return
        session.update(status="ended", ended_at=now(), end_reason=reason)
        save_data(SESSIONS_FILE, sessions)
        for uid in (session["user_a"], session["user_b"]):
            p = self.online.get(uid)
            if p and p.session_id == session["id"]:
                p.session_id = p.partner = None
                if p is not quiet:
                    await p.send({"type": "partner_left", "match_id": str(session["id"])})

    async def _drop(self, peer: Peer, reason: str):
        if peer in self.queue:
            self.queue.remove(peer)
        if peer.session_id and peer.partner:
            if reason == "skip":
                self.skipped.setdefault(peer.user_id, set()).add(peer.partner.user_id)
            await self.end(find_session(peer.session_id), reason, quiet=peer)

    async def find(self, peer: Peer):
        async with self.lock:
            await self._drop(peer, "skip")
            user = find_user(peer.user_id)
            if user["banned"]:
                await peer.send({"type": "error", "detail": "You are banned and cannot chat."})
                return
            mine = self.skipped.get(peer.user_id, set())
            options = [p for p in self.queue if p is not peer and p.user_id not in mine
                       and peer.user_id not in self.skipped.get(p.user_id, set())]
            if not options:
                self.queue.append(peer)
                await peer.send({"type": "waiting"})
                return
            shared = lambda p: len(set(find_user(p.user_id)["interests"]) & set(user["interests"]))
            other = max(options, key=shared)          # ties: whoever waited longest
            self.queue.remove(other)
            session = {"id": next_id(sessions), "user_a": peer.user_id, "user_b": other.user_id,
                       "started_at": now(), "ended_at": None, "status": "active", "end_reason": None}
            sessions.append(session)
            save_data(SESSIONS_FILE, sessions)
            peer.session_id = other.session_id = session["id"]
            peer.partner, other.partner = other, peer
            mid = str(session["id"])
            await other.send({"type": "matched", "match_id": mid, "initiator": False})
            await peer.send({"type": "matched", "match_id": mid, "initiator": True})

    async def leave(self, peer: Peer, disconnect: bool = False):
        async with self.lock:
            await self._drop(peer, "disconnect" if disconnect else "ended")
            if disconnect and self.online.get(peer.user_id) is peer:
                del self.online[peer.user_id]

    async def kick(self, user_id: int, message: str, fatal: bool = False):
        peer = self.online.get(user_id)
        if peer:
            async with self.lock:
                await self._drop(peer, "banned")
            await peer.send({"type": "error", "detail": message, "fatal": fatal})


mm = Matchmaker()
app = FastAPI(title="Roulette")


@app.get("/")
async def index():
    return FileResponse(STATIC / "index.html")


@app.get("/moderator")
async def moderator_page():
    return FileResponse(STATIC / "moderator.html")


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket, user_id: int = 0):
    await ws.accept()
    if not any(u["id"] == user_id for u in users):
        await ws.send_json({"type": "error", "detail": "Unknown user. Please register again.", "fatal": True})
        await ws.close()
        return
    if user_id in mm.online:
        await ws.send_json({"type": "error", "detail": "This user is already connected in another tab."})
        await ws.close()
        return
    peer = Peer(ws, user_id)
    mm.online[user_id] = peer
    try:
        while True:
            msg = await ws.receive_json()
            kind = msg.get("type")
            try:
                if kind == "find":
                    await mm.find(peer)
                elif kind == "stop":
                    await mm.leave(peer)
                elif kind in ("signal", "chat"):
                    if peer.partner and str(msg.get("match_id")) == str(peer.session_id):
                        data = str(msg.get("data"))[:500] if kind == "chat" else msg.get("data")
                        await peer.partner.send({"type": kind, "match_id": str(peer.session_id), "data": data})
                elif kind == "report":
                    if not peer.partner:
                        raise HTTPException(400, "You are not in a chat")
                    reason = str(msg.get("reason") or "").strip()[:200]
                    if len(reason) < 3:
                        reason = "Reported during chat"
                    await file_report(peer.session_id, peer.user_id, peer.partner.user_id, reason)
            except HTTPException as err:
                await peer.send({"type": "error", "detail": err.detail})
    except (WebSocketDisconnect, RuntimeError, ValueError):
        pass
    finally:
        await mm.leave(peer, disconnect=True)


# ======================= 5. ENDPOINTS ======================
BOTH = ("user", "moderator")
MOD = ("moderator",)


@app.get("/health")
async def health():
    return {"status": "ok"}


# ---- users ----
@app.post("/users", response_model=UserOut, status_code=201)
async def create_user(body: UserIn):
    email = body.email.strip().lower()
    if "@" not in email or any(u.get("email") == email for u in users):
        raise HTTPException(409, "Enter a valid, unused email address")
    salt = secrets.token_hex(16)
    user = {"id": next_id(users), "name": clean_name(body.name),
            "email": email, "password": salt + "$" + hashlib.pbkdf2_hmac("sha256", body.password.encode(), bytes.fromhex(salt), 200_000).hex(),
            "interests": clean_interests(body.interests), "banned": False}
    users.append(user)
    save_data(USERS_FILE, users)
    return user_out(user)


@app.post("/login")
async def login(body: LoginIn):
    user = next((u for u in users if u.get("email") == body.email.strip().lower()), None)
    if user and user.get("password"):
        salt, _ = user["password"].split("$", 1)
        password = salt + "$" + hashlib.pbkdf2_hmac("sha256", body.password.encode(), bytes.fromhex(salt), 200_000).hex()
        if secrets.compare_digest(user["password"], password):
            return {"id": user["id"]}
    raise HTTPException(401, "Email or password is incorrect")


@app.get("/users", response_model=list[UserOut])
async def list_users(banned: bool | None = None, interest: str | None = None,
                     x_role: str | None = Header(default=None)):
    check_role(x_role, MOD)
    result = users
    if banned is not None:
        result = [u for u in result if u["banned"] == banned]
    if interest:
        result = [u for u in result if interest.strip().lower() in u["interests"]]
    return [user_out(u) for u in result]


@app.get("/users/{user_id}", response_model=UserOut)
async def get_user(user_id: int, x_role: str | None = Header(default=None)):
    check_role(x_role, BOTH)
    return user_out(find_user(user_id))


@app.patch("/users/{user_id}", response_model=UserOut)
async def update_user(user_id: int, body: UserPatch, x_role: str | None = Header(default=None)):
    check_role(x_role, BOTH)
    user = find_user(user_id)
    if body.name is not None:
        user["name"] = clean_name(body.name, ignore_id=user_id)
    if body.interests is not None:
        user["interests"] = clean_interests(body.interests)
    save_data(USERS_FILE, users)
    return user_out(user)


@app.delete("/users/{user_id}", status_code=204)
async def delete_user(user_id: int, x_role: str | None = Header(default=None)):
    check_role(x_role, MOD)
    user = find_user(user_id)
    if active_session_of(user_id):
        raise HTTPException(409, "This user is in an active chat")
    await mm.kick(user_id, "Your account was deleted.", fatal=True)
    users.remove(user)
    save_data(USERS_FILE, users)


@app.post("/users/{user_id}/ban", response_model=UserOut)
async def ban_user(user_id: int, x_role: str | None = Header(default=None)):
    check_role(x_role, MOD)
    user = find_user(user_id)
    if user["banned"]:
        raise HTTPException(409, "User is already banned")
    user["banned"] = True
    save_data(USERS_FILE, users)
    await mm.kick(user_id, "You were banned by a moderator.")
    return user_out(user)


@app.post("/users/{user_id}/unban", response_model=UserOut)
async def unban_user(user_id: int, x_role: str | None = Header(default=None)):
    check_role(x_role, MOD)
    user = find_user(user_id)
    if not user["banned"]:
        raise HTTPException(409, "User is not banned")
    user["banned"] = False
    save_data(USERS_FILE, users)
    return user_out(user)


@app.get("/users/{user_id}/sessions", response_model=list[SessionOut])
async def user_sessions(user_id: int, x_role: str | None = Header(default=None)):
    check_role(x_role, BOTH)
    find_user(user_id)
    return [s for s in sessions if user_id in (s["user_a"], s["user_b"])]


# ---- sessions (created by the matchmaker, never by hand) ----
@app.get("/sessions", response_model=list[SessionOut])
async def list_sessions(status: Literal["active", "ended"] | None = None, user_id: int | None = None,
                        x_role: str | None = Header(default=None)):
    check_role(x_role, MOD)
    result = sessions
    if status:
        result = [s for s in result if s["status"] == status]
    if user_id:
        result = [s for s in result if user_id in (s["user_a"], s["user_b"])]
    return result


@app.get("/sessions/{session_id}", response_model=SessionOut)
async def get_session(session_id: int, x_role: str | None = Header(default=None)):
    check_role(x_role, BOTH)
    return find_session(session_id)


@app.post("/sessions/{session_id}/end", response_model=SessionOut)
async def end_session(session_id: int, x_role: str | None = Header(default=None)):
    check_role(x_role, BOTH)
    session = find_session(session_id)
    if session["status"] != "active":
        raise HTTPException(409, "This session has already ended")
    await mm.end(session, "ended")
    return session


# ---- reports ----
@app.post("/reports", response_model=ReportOut, status_code=201)
async def create_report(body: ReportIn, x_role: str | None = Header(default=None)):
    check_role(x_role, BOTH)
    return await file_report(body.session_id, body.reporter_id, body.reported_id, body.reason.strip())


@app.get("/reports", response_model=list[ReportOut])
async def list_reports(status: Literal["open", "reviewed", "dismissed"] | None = None,
                       x_role: str | None = Header(default=None)):
    check_role(x_role, MOD)
    return [r for r in reports if status is None or r["status"] == status]


@app.patch("/reports/{report_id}", response_model=ReportOut)
async def review_report(report_id: int, body: ReportPatch, x_role: str | None = Header(default=None)):
    check_role(x_role, MOD)
    report = find_report(report_id)
    if report["status"] != "open":
        raise HTTPException(409, "This report was already handled")
    report["status"] = body.status
    save_data(REPORTS_FILE, reports)
    return report


# ---- report ----
@app.get("/stats")
async def stats(x_role: str | None = Header(default=None)):
    check_role(x_role, MOD)
    ended = [s for s in sessions if s["status"] == "ended"]
    secs = [(datetime.fromisoformat(s["ended_at"]) - datetime.fromisoformat(s["started_at"])).total_seconds()
            for s in ended]
    top = max(users, key=lambda u: report_count(u["id"]), default=None)
    return {
        "total_users": len(users),
        "banned_users": sum(u["banned"] for u in users),
        "online_now": len(mm.online),
        "waiting_in_queue": len(mm.queue),
        "total_sessions": len(sessions),
        "active_sessions": len(sessions) - len(ended),
        "average_session_seconds": round(sum(secs) / len(secs), 1) if secs else 0,
        "open_reports": sum(r["status"] == "open" for r in reports),
        "most_reported_user_id": top["id"] if top and report_count(top["id"]) > 0 else None,
    }
