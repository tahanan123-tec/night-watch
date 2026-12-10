"""Night Watch HTTP service: GET /health, POST /decide."""
import asyncio
import json
import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from .session import Session
from .validate import Invalid, validate_envelope, validate_body, check_accounts


def _load_dotenv():
    path = os.path.join(os.path.dirname(os.path.dirname(__file__)), ".env")
    if os.path.exists(path):
        for line in open(path, encoding="utf-8"):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_dotenv()
logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
log = logging.getLogger("nightwatch")

SESSIONS: dict[str, Session] = {}


async def _keep_awake():
    """Free hosts (Render) sleep after idle time, which would wipe night state and
    turn the next SESSION_START into a timeout. Ping our own public URL."""
    import httpx
    url = os.getenv("KEEPALIVE_URL") or os.getenv("RENDER_EXTERNAL_URL")
    if not url:
        return
    async with httpx.AsyncClient(timeout=10) as c:
        while True:
            await asyncio.sleep(240)
            try:
                await c.get(url.rstrip("/") + "/health")
            except Exception:  # noqa: BLE001
                pass


@asynccontextmanager
async def lifespan(_app):
    task = asyncio.create_task(_keep_awake())
    yield
    task.cancel()


app = FastAPI(title="Night Watch", lifespan=lifespan)


def _err(status, code):
    return JSONResponse(status_code=status, content={"error": code})


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.get("/")
async def root():
    return {"service": "Night Watch rule engine", "endpoints": ["GET /health", "POST /decide"]}


@app.post("/decide")
async def decide(request: Request):
    raw = await request.body()
    try:
        ev = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        return _err(400, "MALFORMED_JSON")
    try:
        validate_envelope(ev)
        sess = SESSIONS.get(ev["session_id"])
        if ev["type"] == "SESSION_START":
            validate_body(ev)
            if sess is None:
                sess = Session(ev["session_id"], ev["config"])
                SESSIONS[ev["session_id"]] = sess
        else:
            if sess is None:
                raise Invalid("UNKNOWN_SESSION")
            validate_body(ev)
            check_accounts(ev, sess.balance)
    except Invalid as e:
        return _err(400, e.code)
    status, body = await sess.submit(ev)
    return JSONResponse(status_code=status, content=body)
