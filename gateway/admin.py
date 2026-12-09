"""User and key portal. Local use only: never tunnel or expose this port.

Run from the repo root:
    uvicorn gateway.admin:app --host 127.0.0.1 --port 8002
"""
import asyncio
import os
import secrets
import time
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from gateway import keys

LOCAL = {"127.0.0.1:8002", "localhost:8002"}
PAGE = Path(__file__).with_name("admin.html")
LOGIN_PAGE = Path(__file__).with_name("login.html")
ENV_FILE = Path(__file__).parent.parent / ".env"
SESSION_SECONDS = 8 * 3600
OPEN_PATHS = ("/", "/api/login")


def load_env():
    """Read KEY=value lines from .env. Real environment variables take priority."""
    if not ENV_FILE.exists():
        return
    for line in ENV_FILE.read_text(encoding="utf-8-sig").splitlines():
        name, found, value = line.partition("=")
        if found and not name.strip().startswith("#"):
            os.environ.setdefault(name.strip(), value.strip().strip("\"'"))


load_env()
USER = os.environ.get("PORTAL_USER", "")
PASSWORD = os.environ.get("PORTAL_PASSWORD", "")
if not USER or len(PASSWORD) < 8:
    raise SystemExit("Set PORTAL_USER and PORTAL_PASSWORD (8+ characters) in .env")

sessions = {}  # token -> expiry; restarting the portal signs everyone out
login_lock = asyncio.Lock()

keys.init()
app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, telemetry={"logs": False})


class NewUser(BaseModel):
    name: str = Field(min_length=1, max_length=60)


class NewKey(BaseModel):
    user_id: int
    label: str = Field(min_length=1, max_length=60)
    days: int = Field(ge=1, le=365)
    per_minute: int = Field(ge=1, le=120)
    daily_tokens: int = Field(ge=100, le=10_000_000)


@app.middleware("http")
async def local_only(request: Request, call_next):
    # Blocks other websites in your browser, DNS rebinding and accidental tunnelling.
    origin = request.headers.get("origin")
    if (request.headers.get("host") not in LOCAL
            or (origin and origin.removeprefix("http://") not in LOCAL)
            or "x-forwarded-for" in request.headers):
        return JSONResponse({"error": "forbidden"}, status_code=403)
    if request.url.path not in OPEN_PATHS and not signed_in(request):
        return JSONResponse({"error": "not signed in"}, status_code=401)
    return await call_next(request)


def signed_in(request: Request):
    return sessions.get(request.cookies.get("portal_session"), 0) > time.time()


class Login(BaseModel):
    username: str = Field(max_length=100)
    password: str = Field(max_length=200)


@app.get("/")
def page(request: Request):
    return FileResponse(PAGE if signed_in(request) else LOGIN_PAGE,
                        headers={"Cache-Control": "no-store"})


@app.post("/api/login")
async def login(form: Login):
    async with login_lock:  # one attempt at a time, so guessing is slow
        user_ok = secrets.compare_digest(form.username.encode(), USER.encode())
        password_ok = secrets.compare_digest(form.password.encode(), PASSWORD.encode())
        if not (user_ok and password_ok):
            await asyncio.sleep(2)
            return JSONResponse({"error": "wrong username or password"}, status_code=401)
    token = secrets.token_urlsafe(32)
    sessions[token] = time.time() + SESSION_SECONDS
    response = JSONResponse({"ok": True})
    response.set_cookie("portal_session", token, max_age=SESSION_SECONDS,
                        httponly=True, samesite="strict")
    return response


@app.post("/api/logout")
def logout(request: Request):
    sessions.pop(request.cookies.get("portal_session"), None)
    response = JSONResponse({"ok": True})
    response.delete_cookie("portal_session")
    return response


@app.get("/api/users")
def list_users():
    return keys.users()


@app.post("/api/users")
def create_user(new: NewUser):
    name = new.name.strip()
    if not name:
        return JSONResponse({"error": "Name is required"}, status_code=400)
    if keys.find_user(name) is not None:
        return JSONResponse({"error": f"There is already a user called {name}"}, status_code=409)
    return {"id": keys.create_user(name)}


@app.post("/api/users/{user_id}/{action}")
def set_user_state(user_id: int, action: str):
    if action not in ("disable", "enable") or not keys.get_user(user_id):
        return JSONResponse({"error": "not found"}, status_code=404)
    keys.set_disabled(user_id, action == "disable")
    return {"ok": True}


@app.get("/api/keys")
def list_keys():
    return keys.listing()


@app.get("/api/usage")
def usage(key_id: int | None = None, user_id: int | None = None):
    return keys.report(key_id, user_id=user_id)


@app.post("/api/keys")
def create_key(new: NewKey):
    user = keys.get_user(new.user_id)
    if not user or user["disabled"]:
        return JSONResponse({"error": "Pick an active user"}, status_code=400)
    return {"key": keys.create(new.user_id, new.label.strip(), new.days, new.per_minute,
                               new.daily_tokens)}


@app.post("/api/keys/{key_id}/revoke")
def revoke_key(key_id: int):
    keys.revoke(key_id)
    return {"ok": True}
