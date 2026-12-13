"""check_roulette.py - automatic checks for the Roulette API.

It does by machine what the README test checklist asks you to do by hand:
every endpoint's success, every error code, and both sides of every rule.
It also opens WebSocket connections to test the matchmaking (rule 8) and the
auto-ban (rule 6).

HOW TO RUN
    python -m pip install -r requirements.txt requests
    python -m uvicorn main:app          (in one terminal, from a CLEAN start)
    python check_roulette.py            (in a second terminal)

A CLEAN start means: stop the server, delete users.json, sessions.json and
reports.json, start the server again. The script refuses to run otherwise.
The restart test and the damaged-file test cannot be automated, so do those
two by hand (README rows 45 and 46).

Set BASE_URL if the server is not on http://127.0.0.1:8000.
"""
import json
import os
import sys
import time

import requests

try:                                           # installed together with uvicorn[standard]
    from websockets.sync.client import connect as ws_connect
except ImportError:
    ws_connect = None

BASE = os.environ.get("BASE_URL", "http://127.0.0.1:8000").rstrip("/")
WS_BASE = BASE.replace("https://", "wss://").replace("http://", "ws://")
U, M = "user", "moderator"                     # the two roles (X-Role header)

counts = {"pass": 0, "fail": 0}
number = 0


# ----------------------------------------------------------------- helpers
def check(label, ok, detail=""):
    global number
    number += 1
    counts["pass" if ok else "fail"] += 1
    line = f"{number:3}  {'PASS' if ok else 'FAIL'}  {label}"
    if not ok and detail:
        line += f"   -> {detail}"
    print(line)
    return ok


def section(title):
    print(f"\n--- {title} ---")


def api(method, path, role=None, body=None):
    headers = {"X-Role": role} if role else {}
    return requests.request(method, BASE + path, headers=headers, json=body, timeout=10)


def expect(label, resp, status, test=None):
    """PASS when the status matches and (if given) test(json_body) is true."""
    if resp.status_code != status:
        return check(label, False, f"expected {status}, got {resp.status_code}: {resp.text[:100]}")
    if test is not None:
        try:
            ok = bool(test(resp.json()))
        except Exception as err:               # a missing key etc. counts as a failed check
            return check(label, False, f"could not check the reply ({err!r}): {resp.text[:100]}")
        return check(label, ok, "" if ok else f"unexpected reply: {resp.text[:140]}")
    return check(label, True)


class Chat:
    """One WebSocket connection of one user."""

    def __init__(self, user_id):
        self._cm = ws_connect(f"{WS_BASE}/ws?user_id={user_id}", open_timeout=5)
        self.ws = self._cm.__enter__()

    def send(self, **msg):
        self.ws.send(json.dumps(msg))

    def wait(self, kind, timeout=3.0):
        """Return the next message of this type, or None if none arrives in time."""
        end = time.time() + timeout
        while time.time() < end:
            try:
                msg = json.loads(self.ws.recv(timeout=max(0.05, end - time.time())))
            except Exception:                  # timeout or closed connection
                return None
            if msg.get("type") == kind:
                return msg
        return None

    def silent(self, kind, wait=1.0):
        return self.wait(kind, wait) is None

    def drain(self):
        while True:
            try:
                self.ws.recv(timeout=0.2)
            except Exception:
                return

    def close(self):
        try:
            self._cm.__exit__(None, None, None)
        except Exception:
            pass


def pair(label, first, second):
    """`first` waits in the queue, `second` arrives; both must be matched. Returns the session id."""
    first.send(type="find")
    waiting = first.wait("waiting")
    second.send(type="find")
    m2 = second.wait("matched")
    m1 = first.wait("matched")
    ok = bool(waiting and m1 and m2 and m1["match_id"] == m2["match_id"])
    check(label, ok)
    return int(m1["match_id"]) if ok else 0


# ------------------------------------------------------- REST-only checks
def check_rest():
    section("Health and roles")
    expect("GET /health", api("GET", "/health"), 200, lambda j: j == {"status": "ok"})
    expect("GET /users with no role", api("GET", "/users"), 401)
    expect("GET /users with an unknown role", api("GET", "/users", "boss"), 401)
    expect("GET /users as user", api("GET", "/users", U), 403)
    expect("GET /users as moderator: 3 starter users, report_count 0", api("GET", "/users", M), 200,
           lambda j: len(j) == 3 and all(u["report_count"] == 0 for u in j))
    expect("GET /users?banned=true: empty", api("GET", "/users?banned=true", M), 200, lambda j: j == [])
    expect("GET /users?interest=music: Aarav and Diya", api("GET", "/users?interest=music", M), 200,
           lambda j: sorted(u["name"] for u in j) == ["Aarav", "Diya"])
    expect("GET /users?interest=MUSIC is not case sensitive", api("GET", "/users?interest=MUSIC", M), 200,
           lambda j: len(j) == 2)

    section("Register and log in (no role needed)")
    meera = {"name": "Meera", "email": "meera@example.com", "password": "secret123",
             "interests": [" Art ", ""]}
    expect("POST /users registers Meera: id 4, interests cleaned, no password in reply",
           api("POST", "/users", None, meera), 201,
           lambda j: j["id"] == 4 and j["interests"] == ["art"] and j["banned"] is False
           and j["report_count"] == 0 and "password" not in j)
    expect("POST /users with the same name in another case (rule 1)",
           api("POST", "/users", None, {**meera, "name": "meera", "email": "other@example.com"}), 409)
    expect("POST /users with the same email in another case",
           api("POST", "/users", None, {**meera, "name": "Meera Two", "email": "MEERA@Example.com"}), 409)
    expect("POST /users with an email that is not an email",
           api("POST", "/users", None, {**meera, "name": "Meera Three", "email": "nope"}), 409)
    expect("POST /users with a name of only spaces",
           api("POST", "/users", None, {**meera, "name": "   ", "email": "x1@example.com"}), 422)
    expect("POST /users with a 1-letter name", api("POST", "/users", None, {**meera, "name": "A"}), 422)
    expect("POST /users with 6 interests",
           api("POST", "/users", None, {**meera, "name": "Zed", "email": "z@example.com",
                                        "interests": list("abcdef")}), 422)
    expect("POST /users with a 5-character password",
           api("POST", "/users", None, {**meera, "name": "Zed", "email": "z@example.com", "password": "short"}), 422)
    expect("POST /users without a password",
           api("POST", "/users", None, {"name": "Zed", "email": "z@example.com"}), 422)
    expect("POST /users without an email",
           api("POST", "/users", None, {"name": "Zed", "password": "secret123"}), 422)
    expect("POST /login with the right password (email in another case)",
           api("POST", "/login", None, {"email": "MEERA@example.com", "password": "secret123"}), 200,
           lambda j: j == {"id": 4})
    expect("POST /login with a wrong password",
           api("POST", "/login", None, {"email": "meera@example.com", "password": "wrong-password"}), 401)
    expect("POST /login with an unknown email",
           api("POST", "/login", None, {"email": "ghost@example.com", "password": "secret123"}), 401)

    section("Delete a user")
    expect("POST /users registers a throw-away user (id 5)",
           api("POST", "/users", None, {"name": "Disposable", "email": "dis@example.com",
                                        "password": "secret123"}), 201, lambda j: j["id"] == 5)
    expect("DELETE /users/5 with no role", api("DELETE", "/users/5"), 401)
    expect("DELETE /users/5 as user", api("DELETE", "/users/5", U), 403)
    expect("DELETE /users/99 as moderator", api("DELETE", "/users/99", M), 404)
    expect("DELETE /users/5 as moderator", api("DELETE", "/users/5", M), 204)
    expect("GET /users/5 after the delete", api("GET", "/users/5", U), 404)
    expect("GET /users after the delete: 4 users",
           api("GET", "/users", M), 200, lambda j: len(j) == 4 and 5 not in [u["id"] for u in j])

    section("Read and update a user")
    expect("GET /users/1 with no role", api("GET", "/users/1"), 401)
    expect("GET /users/1 as user", api("GET", "/users/1", U), 200, lambda j: j["name"] == "Aarav")
    expect("GET /users/99", api("GET", "/users/99", U), 404)
    expect("GET /users/abc", api("GET", "/users/abc", U), 422)
    expect("PATCH /users/1 with no role", api("PATCH", "/users/1", None, {"name": "Aarav K"}), 401)
    expect("PATCH /users/1 changes the name", api("PATCH", "/users/1", U, {"name": "Aarav K"}), 200,
           lambda j: j["name"] == "Aarav K")
    expect("PATCH /users/1 to a taken name (rule 1)", api("PATCH", "/users/1", U, {"name": "diya"}), 409)
    expect("PATCH /users/1 to its own name in another case is allowed",
           api("PATCH", "/users/1", U, {"name": "aarav k"}), 200)
    expect("PATCH /users/1 with a 1-letter name", api("PATCH", "/users/1", U, {"name": "A"}), 422)
    expect("PATCH /users/1 interests are cleaned",
           api("PATCH", "/users/1", U, {"name": "Aarav", "interests": ["Music "]}), 200,
           lambda j: j["name"] == "Aarav" and j["interests"] == ["music"])
    expect("PATCH /users/99", api("PATCH", "/users/99", U, {"name": "Nobody"}), 404)

    section("Ban and unban (rule 4)")
    expect("POST /users/3/ban with no role", api("POST", "/users/3/ban"), 401)
    expect("POST /users/3/ban as user", api("POST", "/users/3/ban", U), 403)
    expect("POST /users/99/ban", api("POST", "/users/99/ban", M), 404)
    expect("POST /users/3/ban as moderator", api("POST", "/users/3/ban", M), 200, lambda j: j["banned"] is True)
    expect("GET /users?banned=true lists Kabir", api("GET", "/users?banned=true", M), 200,
           lambda j: [u["name"] for u in j] == ["Kabir"])
    expect("POST /users/3/ban twice", api("POST", "/users/3/ban", M), 409)
    expect("POST /users/3/unban as user", api("POST", "/users/3/unban", U), 403)
    expect("POST /users/3/unban as moderator", api("POST", "/users/3/unban", M), 200,
           lambda j: j["banned"] is False)
    expect("POST /users/3/unban when not banned", api("POST", "/users/3/unban", M), 409)

    section("Sessions and reports when nothing has happened yet")
    expect("GET /sessions as moderator: empty", api("GET", "/sessions", M), 200, lambda j: j == [])
    expect("GET /sessions as user", api("GET", "/sessions", U), 403)
    expect("GET /sessions with no role", api("GET", "/sessions"), 401)
    expect("GET /sessions?status=bogus", api("GET", "/sessions?status=bogus", M), 422)
    expect("GET /sessions/99", api("GET", "/sessions/99", U), 404)
    expect("GET /users/1/sessions: empty", api("GET", "/users/1/sessions", U), 200, lambda j: j == [])
    expect("GET /users/99/sessions", api("GET", "/users/99/sessions", U), 404)
    expect("POST /sessions/99/end", api("POST", "/sessions/99/end", U), 404)
    expect("GET /reports as moderator: empty", api("GET", "/reports", M), 200, lambda j: j == [])
    expect("GET /reports as user", api("GET", "/reports", U), 403)
    expect("GET /reports?status=bogus", api("GET", "/reports?status=bogus", M), 422)
    good = {"session_id": 1, "reporter_id": 1, "reported_id": 2, "reason": "rude"}
    expect("POST /reports with no role", api("POST", "/reports", None, good), 401)
    expect("POST /reports with session_id 0", api("POST", "/reports", U, {**good, "session_id": 0}), 422)
    expect("POST /reports with reported_id 0", api("POST", "/reports", U, {**good, "reported_id": 0}), 422)
    expect("POST /reports with a 2-letter reason", api("POST", "/reports", U, {**good, "reason": "ab"}), 422)
    expect("POST /reports with session_id 99", api("POST", "/reports", U, {**good, "session_id": 99}), 404)
    expect("PATCH /reports/99", api("PATCH", "/reports/99", M, {"status": "reviewed"}), 404)
    expect("PATCH /reports/1 with a bad status", api("PATCH", "/reports/1", M, {"status": "bogus"}), 422)
    expect("GET /stats with no role", api("GET", "/stats"), 401)
    expect("GET /stats as user", api("GET", "/stats", U), 403)
    expect("GET /stats at the start: everything zero", api("GET", "/stats", M), 200,
           lambda j: j["total_users"] == 4 and j["banned_users"] == 0 and j["total_sessions"] == 0
           and j["active_sessions"] == 0 and j["average_session_seconds"] == 0
           and j["open_reports"] == 0 and j["most_reported_user_id"] is None
           and j["online_now"] == 0 and j["waiting_in_queue"] == 0)


# ------------------------------------------- WebSocket + REST checks
def check_chat():
    """Users: 1 Aarav (music), 2 Diya (movies, music), 3 Kabir (coding), 4 Meera (art)."""
    c1 = c2 = c3 = c4 = None
    try:
        section("Connecting")
        bad = Chat(999)
        err = bad.wait("error")
        check("WebSocket for an unknown user gets a fatal error",
              bool(err and err.get("fatal") is True))
        bad.close()
        c1, c2, c3, c4 = Chat(1), Chat(2), Chat(3), Chat(4)
        twin = Chat(1)
        err = twin.wait("error")
        check("A second connection for the same user is refused",
              bool(err and "another tab" in err["detail"]))
        twin.close()

        # ---------------- one normal chat ----------------
        section("A chat between Aarav (1) and Diya (2)")
        sid = pair("Both users are matched into one session", c1, c2)
        expect("GET /sessions?status=active shows that one session", api("GET", "/sessions?status=active", M), 200,
               lambda j: len(j) == 1 and {j[0]["user_a"], j[0]["user_b"]} == {1, 2} and j[0]["id"] == sid)
        expect("GET /users/1/sessions (user) shows it", api("GET", "/users/1/sessions", U), 200, lambda j: len(j) == 1)
        expect("GET /sessions/{id} is active, not ended", api("GET", f"/sessions/{sid}", U), 200,
               lambda j: j["status"] == "active" and j["ended_at"] is None and j["end_reason"] is None)
        expect("GET /stats counts one active session and 4 connected users", api("GET", "/stats", M), 200,
               lambda j: j["active_sessions"] == 1 and j["total_sessions"] == 1 and j["online_now"] == 4)
        c1.send(type="chat", match_id=str(sid), data="hello")
        got = c2.wait("chat")
        check("A chat message reaches the partner", bool(got and got["data"] == "hello"))
        c2.send(type="signal", match_id=str(sid), data={"sdp": "x"})
        got = c1.wait("signal")
        check("A WebRTC signal reaches the partner", bool(got and got["data"] == {"sdp": "x"}))
        c1.send(type="chat", match_id="9999", data="wrong session")
        check("A message with the wrong match_id is not delivered", c2.silent("chat"))

        expect("DELETE /users/1 while in a chat (rule 3)", api("DELETE", "/users/1", M), 409)
        body = {"session_id": sid, "reporter_id": 1, "reported_id": 1, "reason": "rude"}
        expect("Report yourself (rule 5)", api("POST", "/reports", U, body), 400)
        body = {"session_id": sid, "reporter_id": 1, "reported_id": 3, "reason": "rude"}
        expect("Report someone who was not in that session (rule 5)", api("POST", "/reports", U, body), 400)
        body = {"session_id": sid, "reporter_id": 99, "reported_id": 2, "reason": "rude"}
        expect("Report from a user that does not exist", api("POST", "/reports", U, body), 404)
        body = {"session_id": sid, "reporter_id": 1, "reported_id": 2, "reason": "rude behaviour"}
        expect("Report the other person in the chat", api("POST", "/reports", U, body), 201,
               lambda j: j["id"] == 1 and j["status"] == "open")
        expect("Report the same person for the same session again (rule 5)", api("POST", "/reports", U, body), 409)
        expect("GET /reports?status=open shows one report", api("GET", "/reports?status=open", M), 200,
               lambda j: len(j) == 1)
        expect("GET /users/2: report_count is 1", api("GET", "/users/2", U), 200, lambda j: j["report_count"] == 1)
        expect("PATCH /reports/1 as user", api("PATCH", "/reports/1", U, {"status": "reviewed"}), 403)
        expect("PATCH /reports/1 as moderator", api("PATCH", "/reports/1", M, {"status": "reviewed"}), 200,
               lambda j: j["status"] == "reviewed")
        expect("PATCH /reports/1 again (rule 7)", api("PATCH", "/reports/1", M, {"status": "dismissed"}), 409)

        expect("POST /sessions/{id}/end", api("POST", f"/sessions/{sid}/end", U), 200,
               lambda j: j["status"] == "ended" and j["end_reason"] == "ended" and j["ended_at"])
        check("Both users are told 'partner_left'", bool(c1.wait("partner_left") and c2.wait("partner_left")))
        expect("POST /sessions/{id}/end twice (rule 7)", api("POST", f"/sessions/{sid}/end", U), 409)
        expect("GET /stats after the chat: 1 session, 0 active, 0 open reports, most reported is 2",
               api("GET", "/stats", M), 200,
               lambda j: j["total_sessions"] == 1 and j["active_sessions"] == 0 and j["open_reports"] == 0
               and j["most_reported_user_id"] == 2)

        # ---------------- skip + interests (rule 8) ----------------
        section("Skipping and shared interests (rule 8)")
        sid2 = pair("Kabir (3) and Aarav (1) are matched", c3, c1)
        c3.send(type="find")                           # Kabir skips Aarav
        check("Skipping tells the partner 'partner_left'", c1.wait("partner_left") is not None)
        check("The skipper goes back into the queue", c3.wait("waiting") is not None)
        expect("The skipped session ended with reason 'skip'", api("GET", f"/sessions/{sid2}", U), 200,
               lambda j: j["status"] == "ended" and j["end_reason"] == "skip")
        c1.send(type="find")                           # Aarav searches again: only Kabir is waiting
        check("Aarav is put in the queue", c1.wait("waiting") is not None)
        check("Nobody is re-matched with someone they skipped (Aarav and Kabir stay apart)",
              c1.silent("matched") and c3.silent("matched"))
        expect("GET /stats: two users waiting, no active session", api("GET", "/stats", M), 200,
               lambda j: j["waiting_in_queue"] == 2 and j["active_sessions"] == 0)
        c2.send(type="find")                           # Diya arrives: Kabir waited longest, Aarav shares 'music'
        m2 = c2.wait("matched")
        m1 = c1.wait("matched")
        check("Diya (2) is matched with Aarav, who shares an interest, not with Kabir who waited longer",
              bool(m1 and m2 and m1["match_id"] == m2["match_id"]))
        check("Kabir is still waiting", c3.silent("matched"))
        sid3 = int(m1["match_id"]) if m1 else 0
        c3.send(type="stop")
        time.sleep(0.3)
        expect("GET /stats after Kabir pressed Stop: nobody in the queue", api("GET", "/stats", M), 200,
               lambda j: j["waiting_in_queue"] == 0)

        # ---------------- ban during a chat (rule 2) ----------------
        section("Banning ends the chat and blocks the queue (rule 2)")
        expect("POST /users/1/ban while Aarav is in a chat", api("POST", "/users/1/ban", M), 200)
        err = c1.wait("error")
        check("The banned user sees a ban message", bool(err and "banned" in err["detail"]))
        check("The partner is told 'partner_left'", c2.wait("partner_left") is not None)
        expect("The session ended with reason 'banned'", api("GET", f"/sessions/{sid3}", U), 200,
               lambda j: j["status"] == "ended" and j["end_reason"] == "banned")
        c1.send(type="find")
        err = c1.wait("error")
        check("A banned user pressing Start gets 'You are banned and cannot chat.'",
              bool(err and err["detail"] == "You are banned and cannot chat."))
        expect("POST /users/1/unban", api("POST", "/users/1/unban", M), 200)
        c1.drain(); c2.drain(); c3.drain()

        # ---------------- three different reporters (rule 6) ----------------
        section("Three different people report Diya (rule 6)")
        sid4 = pair("Session: Diya (2) and Aarav (1)", c2, c1)
        r = {"session_id": sid4, "reporter_id": 1, "reported_id": 2, "reason": "rude again"}
        expect("Aarav reports Diya a second time, in a new session: allowed", api("POST", "/reports", U, r), 201)
        expect("Still only 1 different reporter: report_count 1, not banned", api("GET", "/users/2", U), 200,
               lambda j: j["report_count"] == 1 and j["banned"] is False)
        expect("End that session", api("POST", f"/sessions/{sid4}/end", U), 200)
        c1.drain(); c2.drain()

        sid5 = pair("Session: Diya (2) and Kabir (3)", c2, c3)
        r = {"session_id": sid5, "reporter_id": 3, "reported_id": 2, "reason": "rude to me"}
        expect("Kabir reports Diya", api("POST", "/reports", U, r), 201)
        expect("2 different reporters: report_count 2, not banned yet", api("GET", "/users/2", U), 200,
               lambda j: j["report_count"] == 2 and j["banned"] is False)
        expect("End that session", api("POST", f"/sessions/{sid5}/end", U), 200)
        c2.drain(); c3.drain()

        sid6 = pair("Session: Diya (2) and Meera (4)", c2, c4)
        r = {"session_id": sid6, "reporter_id": 4, "reported_id": 2, "reason": "very rude"}
        expect("Meera reports Diya: the 3rd different reporter", api("POST", "/reports", U, r), 201)
        expect("Diya is banned automatically with report_count 3", api("GET", "/users/2", U), 200,
               lambda j: j["banned"] is True and j["report_count"] == 3)
        err = c2.wait("error")
        check("Diya sees a ban message", bool(err and "banned" in err["detail"]))
        check("Meera is told 'partner_left'", c4.wait("partner_left") is not None)
        expect("The session ended with reason 'banned'", api("GET", f"/sessions/{sid6}", U), 200,
               lambda j: j["status"] == "ended" and j["end_reason"] == "banned")
        c2.send(type="find")
        err = c2.wait("error")
        check("Diya cannot join the queue", bool(err and "banned" in err["detail"]))

        # ---------------- dismissed reports do not count ----------------
        section("A dismissed report no longer counts")
        reps = api("GET", "/reports?status=open", M).json()
        kabir = [x for x in reps if x["reporter_id"] == 3 and x["reported_id"] == 2]
        if check("Kabir's report is in the open list", len(kabir) == 1):
            expect("PATCH the report to dismissed", api("PATCH", f"/reports/{kabir[0]['id']}", M,
                                                        {"status": "dismissed"}), 200)
            expect("Diya's report_count drops to 2 (she stays banned)", api("GET", "/users/2", U), 200,
                   lambda j: j["report_count"] == 2 and j["banned"] is True)
        expect("POST /users/2/unban", api("POST", "/users/2/unban", M), 200)
    finally:
        for c in (c1, c2, c3, c4):
            if c:
                c.close()
        time.sleep(0.3)


# ------------------------------------------------------ final cross-checks
def check_totals():
    section("The report matches the lists")
    sessions = api("GET", "/sessions", M).json()
    users = api("GET", "/users", M).json()
    reports = api("GET", "/reports", M).json()
    stats = api("GET", "/stats", M).json()
    ended = [s for s in sessions if s["status"] == "ended"]
    check("stats.total_users equals the number of users", stats["total_users"] == len(users))
    check("stats.banned_users equals the banned users in the list",
          stats["banned_users"] == sum(u["banned"] for u in users))
    check("stats.total_sessions equals the number of sessions", stats["total_sessions"] == len(sessions))
    check("stats.active_sessions equals the active sessions in the list",
          stats["active_sessions"] == len(sessions) - len(ended))
    check("stats.open_reports equals the open reports in the list",
          stats["open_reports"] == sum(r["status"] == "open" for r in reports))
    check("stats.most_reported_user_id is Diya (2)", stats["most_reported_user_id"] == 2)
    check("stats.average_session_seconds is not negative", stats["average_session_seconds"] >= 0)
    expect("GET /sessions?status=ended lists only ended sessions", api("GET", "/sessions?status=ended", M), 200,
           lambda j: len(j) == len(ended) and all(s["status"] == "ended" for s in j))
    expect("GET /sessions?user_id=2 lists only sessions of Diya", api("GET", "/sessions?user_id=2", M), 200,
           lambda j: len(j) > 0 and all(2 in (s["user_a"], s["user_b"]) for s in j))
    expect("GET /reports?status=dismissed shows the dismissed report", api("GET", "/reports?status=dismissed", M), 200,
           lambda j: len(j) == 1)


# --------------------------------------------------------------------- main
def main():
    try:
        requests.get(BASE + "/health", timeout=5)
    except requests.RequestException:
        print(f"Cannot reach the server at {BASE}. Start it first:  python -m uvicorn main:app")
        sys.exit(2)

    users = api("GET", "/users", M).json()
    clean = ([u["name"] for u in users] == ["Aarav", "Diya", "Kabir"]
             and api("GET", "/sessions", M).json() == [] and api("GET", "/reports", M).json() == [])
    if not clean:
        print("The server does not have a clean start. Stop it, delete users.json, sessions.json")
        print("and reports.json, start it again, and run this script again.")
        sys.exit(2)

    print(f"Checking {BASE}")
    check_rest()
    if ws_connect is None:
        print("\nSKIPPED the chat checks: the 'websockets' package is missing "
              "(python -m pip install websockets)")
    else:
        check_chat()
        check_totals()

    print(f"\n{counts['pass']} passed, {counts['fail']} failed")
    print("Do these two by hand (README rows 45 and 46): the restart test and the damaged-file test.")
    sys.exit(1 if counts["fail"] else 0)


if __name__ == "__main__":
    main()
