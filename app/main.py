"""IT-BLUE CCTV application factory; schema changes only via Alembic."""

import time
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.kernel import (
    admin,
    camera_preview,
    picture_api,
    probe_enrollment,
    probe_usage,
    probe_v2_api,
    recorders,
    test_settings_api,
    thumbnails,
    users,
)
from app.kernel.assets import PanelAssets
from app.kernel.config import LOOPBACK, AppEnvironment, get_settings
from app.kernel.database import make_engine, make_sessions
from app.kernel.health import operational_health
from app.kernel.live_load import CentralMeter, ProbeLoads
from app.kernel.probe_discovery import Discovery
from app.kernel.probe_screen import ProbeScreens
from app.kernel.probe_wait import ProbeWaits, watch_commits
from app.kernel.registry import Registry
from app.kernel.security import hash_password, require_member
from app.releases import VERSION, public_releases


def create_app(settings=None, engine=None):
    settings = settings or get_settings()
    app = FastAPI(
        title="IT-BLUE CCTV",
        version=VERSION,
        docs_url="/docs" if settings.app_env != AppEnvironment.PRODUCTION else None,
        redoc_url=None,
        openapi_url="/openapi.json" if settings.app_env != AppEnvironment.PRODUCTION else None,
    )
    app.state.settings = settings
    app.state.engine = engine or make_engine(settings)
    app.state.sessions = make_sessions(app.state.engine)
    app.state.probe_waits = ProbeWaits()
    watch_commits(app.state.sessions, app.state.probe_waits)
    app.state.probe_screens = ProbeScreens(app.state.probe_waits)
    app.state.probe_loads = ProbeLoads(app.state.probe_waits)
    # The server's own readings: only the production API (one worker) measures and stores them.
    app.state.central_load = CentralMeter(
        app.state.sessions, start=settings.app_env == AppEnvironment.PRODUCTION
    )
    app.state.login_attempts = {}
    app.state.probe_discovery = Discovery()
    app.state.dummy_hash = hash_password("dummy-password-never-used-for-login")
    app.state.modules = Registry(settings.enabled_modules)
    app.state.camera_previews = camera_preview.CameraPreviews()
    app.state.thumbnails = thumbnails.Thumbnails()
    app.include_router(recorders.router)
    app.include_router(admin.router)
    app.include_router(users.router)
    app.include_router(probe_usage.router)
    app.include_router(picture_api.router)
    app.include_router(test_settings_api.router)
    app.include_router(probe_enrollment.router)
    app.include_router(probe_v2_api.router)
    app.include_router(camera_preview.router)
    app.include_router(thumbnails.router)
    app.state.modules.mount(app)
    static = Path(__file__).parent / "static"
    assets = PanelAssets(
        static,
        [m.assets for m in app.state.modules.by_id.values() if m.assets is not None],
        trial=settings.trial,
    )
    app.state.assets = assets

    # The bundle replaces the old stylesheet address too, so a page cached before this
    # release still receives matching styles.
    @app.get("/static/styles.css", include_in_schema=False)
    @app.get("/static/app.css", include_in_schema=False)
    def stylesheet(request: Request):
        return assets.css(request)

    app.mount("/static", StaticFiles(directory=static), name="static")

    production = settings.app_env == AppEnvironment.PRODUCTION
    names = {*LOOPBACK, urlsplit(settings.public_base_url).hostname}

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        # Whatever address the server was told to listen on, production answers only its own
        # HTTPS proxies. A name of somebody else's means a foreign page is pointing here.
        if production and (
            (request.scope.get("server") or ("",))[0] not in LOOPBACK
            or request.url.hostname not in names
        ):
            return JSONResponse({"detail": "Wymagane połączenie HTTPS"}, status_code=421)
        length = request.headers.get("content-length")
        if length and (not length.isdigit() or int(length) > 1024 * 1024):
            return JSONResponse({"detail": "Zbyt duże żądanie"}, status_code=413)
        if request.method in {"POST", "PUT", "PATCH"}:
            body = bytearray()
            async for chunk in request.stream():
                if len(body) + len(chunk) > 1024 * 1024:
                    return JSONResponse({"detail": "Zbyt duże żądanie"}, status_code=413)
                body.extend(chunk)
            request._body = bytes(body)
        started = time.perf_counter()
        path = request.url.path
        # Held requests (a probe waiting for work, a live picture) would hide the real speed.
        timed = path.startswith("/api/") and not path.endswith(("/wait", "/frame"))
        try:
            response = await call_next(request)
        except Exception:
            if timed:
                request.app.state.central_load.request(time.perf_counter() - started, 500)
            raise
        if timed:
            request.app.state.central_load.request(
                time.perf_counter() - started, response.status_code
            )
        response.headers["X-Content-Type-Options"] = "nosniff"
        if request.url.path.startswith("/api/v2/probes/"):
            # Read by the agent, never by a browser; the rest would outweigh the answer itself.
            response.headers["Cache-Control"] = "no-store"
            return response
        if production:
            response.headers["Strict-Transport-Security"] = "max-age=31536000"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        if not request.url.path.startswith(("/docs", "/openapi")):
            response.headers["Content-Security-Policy"] = (
                "default-src 'self'; script-src 'self'; style-src 'self'; "
                "img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; "
                "base-uri 'self'; form-action 'self'"
            )
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        elif request.url.path.startswith(("/modules/", "/static/")):
            if request.url.path.endswith((".js", ".css", ".html", ".webmanifest")):
                response.headers["Cache-Control"] = assets.cache_control(request)
        return response

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        # Do not echo input/ctx: payloads may contain passwords.
        errors = [{"loc": e["loc"], "msg": e["msg"], "type": e["type"]} for e in exc.errors()]
        return JSONResponse(status_code=422, content={"detail": errors})

    @app.exception_handler(IntegrityError)
    async def conflict(request, exc):
        return JSONResponse(
            status_code=409, content={"detail": "Konflikt danych: duplikat lub naruszenie powiązań"}
        )

    @app.get("/", include_in_schema=False)
    def index():
        return assets.index()

    @app.get("/api/v1/modules")
    def modules(user=Depends(require_member)):
        return assets.module_urls(app.state.modules.public())

    @app.get("/api/v1/releases")
    def releases(user=Depends(require_member)):
        return public_releases()

    @app.get("/health/live")
    def live():
        try:
            with app.state.engine.connect() as conn:
                conn.execute(text("SELECT id FROM operators LIMIT 1"))
        except Exception:
            return JSONResponse({"status": "not_ready"}, status_code=503)
        return {"status": "ok", "version": VERSION}

    @app.get("/health")
    def health():
        try:
            state = operational_health(app.state.sessions, app.state.modules, settings)
        except Exception:
            return JSONResponse({"status": "not_ready"}, status_code=503)
        return JSONResponse(
            {"status": "ok" if state["ready"] else "degraded", "version": VERSION},
            status_code=200 if state["ready"] else 503,
        )

    @app.get("/sw.js", include_in_schema=False)
    def service_worker():
        return FileResponse(
            static / "sw.js",
            media_type="application/javascript",
            headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"},
        )

    @app.get("/manifest.webmanifest", include_in_schema=False)
    def manifest():
        return assets.manifest()

    return app
