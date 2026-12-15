from contextlib import asynccontextmanager
from pathlib import Path
import threading

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from backend.config import ADMIN_PASSWORD_GENERATED, ADMIN_USERNAME, DATA_DIR, FRONTEND_ORIGINS, IS_VERCEL, ROOT_DIR
from backend.database import engine, init_db
from backend.routers import admin, ats, auth, feedback, jobs, outreach, profile, resume
from backend.services.autopilot import autopilot_manager

_db_init_lock = threading.Lock()
_db_initialized = False


def _ensure_db_initialized() -> None:
    global _db_initialized
    if _db_initialized:
        return
    with _db_init_lock:
        if not _db_initialized:
            init_db()
            _db_initialized = True


@asynccontextmanager
async def lifespan(app: FastAPI):
    _ensure_db_initialized()
    if not IS_VERCEL:
        autopilot_manager.resume_enabled_workers()
    if ADMIN_PASSWORD_GENERATED:
        print(f"[PingHR] Separate Admin Panel at /admin (username: {ADMIN_USERNAME}; password written to {DATA_DIR / '.admin_password'})")
    yield
    if not IS_VERCEL:
        autopilot_manager.stop_all(persist_disable=False)


app = FastAPI(title="PingHR Multi-User API", version="2.0.0", lifespan=lifespan)


@app.middleware("http")
async def ensure_db_ready_middleware(request: Request, call_next):
    path = request.url.path or ""
    if path.startswith("/api/") and path != "/api/health":
        _ensure_db_initialized()
    return await call_next(request)


@app.exception_handler(OperationalError)
async def handle_db_operational_error(request: Request, exc: OperationalError):
    """Dispose broken DB pool sockets and return HTTP 503 so clients auto-retry cleanly."""
    try:
        engine.dispose()
    except Exception:
        pass
    return JSONResponse(
        status_code=503,
        content={"detail": "Database is waking up or reconnecting. Wait a few seconds and retry."},
    )

app.add_middleware(
    CORSMiddleware,
    allow_origins=FRONTEND_ORIGINS,
    allow_origin_regex=r"^(chrome-extension://.*|https://[a-z0-9-]+\.vercel\.app)$",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth.router)
app.include_router(profile.router)
app.include_router(jobs.router)
app.include_router(outreach.router)
app.include_router(ats.router)
app.include_router(resume.router)
app.include_router(feedback.router)
app.include_router(admin.router)


@app.get("/api/health")
def health(db: int = 0):
    if db:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return {"ok": True, "service": "pinghr", "db": True}
    return {"ok": True, "service": "pinghr"}


FRONTEND_DIST = ROOT_DIR / "frontend" / "dist"
if FRONTEND_DIST.exists():
    assets_dir = FRONTEND_DIST / "assets"
    if assets_dir.exists():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

    @app.get("/{full_path:path}")
    def serve_spa(full_path: str):
        if full_path.startswith("api/"):
            raise HTTPException(status_code=404, detail="API endpoint not found")
        candidate = FRONTEND_DIST / full_path
        if full_path and candidate.is_file():
            return FileResponse(str(candidate))
        return FileResponse(str(FRONTEND_DIST / "index.html"))
