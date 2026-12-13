# Roulette: random video chat API
 
FastAPI backend + WebSocket matchmaking + WebRTC video, with a REST API for users, chat sessions and reports.
 
## Run
```
python -m pip install -r requirements.txt
python -m uvicorn main:app --reload
```
Open `http://127.0.0.1:8000/docs` for the API and `http://127.0.0.1:8000` for the video chat.
First start creates `users.json`, `sessions.json`, `reports.json` (3 starter profiles). Delete them for a fresh start.
Create an account with an email and password on the home page, then log in with those credentials. Passwords are stored as salted PBKDF2 hashes.
 
## Roles (header `X-Role`)
| Role | May do |
|---|---|
| anyone | `GET /health`, `POST /users` (register with email and password), `POST /login` |
| user | read/update a user, read a session, end a session, report |
| moderator | everything a user may do, plus list/delete/ban/unban users, list sessions, list and review reports, `/stats` |
 
No header or an unknown role gives 401; a known role that is not allowed gives 403.
 
## Models
User (id, name, interests, banned) · Session (id, user_a, user_b, started_at, ended_at, status, end_reason) links two users · Report (id, session_id, reporter_id, reported_id, reason, status, created_at) links a session and two users.
 
## Rules
1. A name can be used only once, ignoring case (409).
2. A banned user cannot join the queue; banning ends the user's active chat.
3. A user in an active chat cannot be deleted (409).
4. A ban cannot be applied twice and an unban needs a banned user (409).
5. A report must be about the other person in that session, never yourself (400), and only once per session (409).
6. 3 different people reporting a user bans them automatically (`MAX_REPORTS`).
7. A session cannot be ended twice, and a handled report cannot be changed (409).
8. In the chat: one chat at a time, nobody is re-matched with someone they skipped, and users with shared interests are matched first.
 
## Test checklist
Start from a clean start (delete the 3 JSON files). Moderator = `X-Role: moderator`.
Rows 26 onwards need a session: open the app in two different browsers (or one normal and one private window), enter a name in each and press Start. They get Session 1.
 
| # | Request (role) | State | Status | Expected |
|---|---|---|---|---|
| 1 | GET /health | any | 200 | `{"status":"ok"}` |
| 2 | GET /users (no role) | any | 401 | |
| 3 | GET /users (user) | any | 403 | |
| 4 | GET /users (moderator) | clean | 200 | 3 users, report_count 0 |
| 5 | GET /users?banned=true (moderator) | clean | 200 | empty list |
| 6 | GET /users?interest=music (moderator) | clean | 200 | Aarav and Diya |
| 7 | POST /users `{"name":"Meera","interests":["Art"]}` (no role) | clean | 201 | id 4, interests `["art"]` |
| 8 | POST /users `{"name":"meera"}` | row 7 done | 409 | |
| 9 | POST /users `{"name":"A"}` | any | 422 | |
| 10 | POST /users with 6 interests | any | 422 | |
| 11 | GET /users/1 (user) | clean | 200 | Aarav |
| 12 | GET /users/99 (user) | any | 404 | |
| 13 | PATCH /users/1 `{"name":"Aarav K"}` (user) | clean | 200 | name changed |
| 14 | PATCH /users/1 `{"name":"Diya"}` (user) | clean | 409 | |
| 15 | POST /users/3/ban (user) | any | 403 | |
| 16 | POST /users/3/ban (moderator) | clean | 200 | banned true |
| 17 | POST /users/3/ban (moderator) | row 16 done | 409 | |
| 18 | POST /users/3/unban (moderator) | row 16 done | 200 | banned false |
| 19 | POST /users/3/unban (moderator) | row 18 done | 409 | |
| 20 | GET /sessions (moderator) | clean | 200 | empty list |
| 21 | GET /sessions (user) | any | 403 | |
| 22 | GET /sessions?status=bogus (moderator) | any | 422 | |
| 23 | GET /sessions/99 (user) | any | 404 | |
| 24 | POST /reports `{"session_id":0,"reporter_id":1,"reported_id":2,"reason":"rude"}` (user) | any | 422 | |
| 25 | POST /reports with session_id 99 (user) | any | 404 | |
| 26 | GET /sessions?status=active (moderator) | Session 1 active | 200 | one session |
| 27 | GET /users/{a}/sessions (user), a = a user in the chat | Session 1 active | 200 | one session |
| 28 | DELETE /users/{a} (moderator) | Session 1 active | 409 | |
| 29 | POST /reports session 1, reporter {a}, reported {a} (user) | Session 1 active | 400 | |
| 30 | POST /reports session 1, reporter {a}, reported = a user not in the chat | Session 1 active | 400 | |
| 31 | POST /reports session 1, reporter {a}, reported {b}, reason "rude" (user) | Session 1 active | 201 | status open |
| 32 | same request again | row 31 done | 409 | |
| 33 | GET /reports?status=open (moderator) | row 31 done | 200 | one report |
| 34 | PATCH /reports/1 `{"status":"reviewed"}` (user) | row 31 done | 403 | |
| 35 | PATCH /reports/1 `{"status":"reviewed"}` (moderator) | row 31 done | 200 | reviewed |
| 36 | PATCH /reports/1 again (moderator) | row 35 done | 409 | |
| 37 | POST /sessions/1/end (user) | Session 1 active | 200 | ended; both pages show "Stranger left" |
| 38 | POST /sessions/1/end (user) | row 37 done | 409 | |
| 39 | GET /stats (user) | any | 403 | |
| 40 | GET /stats (moderator) | rows 31 and 37 done | 200 | total_sessions 1, active_sessions 0, open_reports 0, most_reported_user_id {b} |
| 41 | DELETE /users/4 (moderator) | Meera exists, no chat | 204 | gone from GET /users |
| 42 | Auto-ban: 3 different users report the same user (3 sessions) | 3 sessions with user {b} | 201 on the 3rd | user {b} banned, chat ends, their app shows a ban message |
| 43 | Banned user presses Start or Skip | user banned | WebSocket error | "You are banned and cannot chat." |
| 44 | Skip a stranger, then keep skipping with only that person waiting | two users | n/a | you are not matched with them again |
| 45 | Stop the server and start it again (keep the files) | data exists | 200 | GET /users and GET /sessions show the same data |
| 46 | Put `abc` inside `users.json` and start the server | damaged file | server starts | `users.json.bad` created, 3 starter users back |
 
