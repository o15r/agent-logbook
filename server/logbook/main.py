"""Agent Logbook server."""
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, Request, Response
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import auth, config, db, ingest, sources
from .api import router as api_router

VERSION = "0.7.1"
STATIC = Path(__file__).parent / "static"
CSP = ("default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; connect-src 'self'; "
       "object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'")


@asynccontextmanager
async def lifespan(_: FastAPI):
    config.check()
    db.open_pool()
    db.migrate()
    yield
    db.close_pool()


app = FastAPI(title="Agent Logbook", version=VERSION, docs_url=None, redoc_url=None, openapi_url=None,
              lifespan=lifespan)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Content-Security-Policy", CSP)
    if request.url.path.startswith("/api/"):
        response.headers.setdefault("Cache-Control", "no-store")
    return response


@app.get("/healthz")
def healthz():
    with db.conn() as c:
        c.execute("SELECT 1")
    return {"ok": True, "version": VERSION}


# ---------- Login ----------
class LoginIn(BaseModel):
    username: str = Field(max_length=100)
    password: str = Field(max_length=200)


class CodeIn(BaseModel):
    code: str = Field(max_length=20)


@app.post("/api/login")
def login(body: LoginIn, response: Response):
    return auth.login_password(response, body.username, body.password)


@app.post("/api/login/code")
def login_code(body: CodeIn, request: Request, response: Response):
    return auth.login_second_factor(request, response, body.code)


@app.post("/api/logout", status_code=204)
def logout(request: Request, response: Response):
    auth.logout(request, response)


@app.get("/api/me")
def me(u: dict = Depends(auth.require_user)):
    return auth.public_user(u)


# ---------- Ingest (upload token, no login) ----------
@app.post("/api/ingest", status_code=202)
async def ingest_endpoint(request: Request, source: dict = Depends(sources.require_source)):
    payload = await ingest.read_body(request)
    return ingest.ingest(source, payload)


@app.post("/api/usage", status_code=202)
async def usage_endpoint(request: Request, source: dict = Depends(sources.require_source)):
    payload = await ingest.read_body(request)
    return ingest.usage(source, payload)


app.include_router(api_router)


# ---------- Web UI (single page; the API decides what a visitor may see) ----------
def _asset_version() -> str:
    """Changes whenever a static file changes, so browsers load new JS/CSS after an update."""
    import hashlib
    h = hashlib.sha256()
    for f in sorted(STATIC.glob("*.*")):
        h.update(f.name.encode() + f.read_bytes())
    return h.hexdigest()[:10]


ASSET_V = _asset_version()


@app.get("/", response_class=HTMLResponse)
def index():
    html = (STATIC / "index.html").read_text(encoding="utf-8").replace("{{v}}", ASSET_V)
    return HTMLResponse(html, headers={"Cache-Control": "no-cache"})


app.mount("/static", StaticFiles(directory=STATIC), name="static")
