"""Factory dell'applicazione FastAPI per Diamond Sync Server v2.0.0."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from app import APP_VERSION
from app.config import AppConfig, get_bundle_dir, load_config
from app.database import Database
from app.errors import ApiError, error_response
from app.logging_setup import setup_logging
from app.metrics import ServerMetrics
from app.middleware import MethodOverrideASGI, RequestObservabilityMiddleware
from app.routers import admin_web, api_v1, portal_web
from app.security import SecurityManager


APP_DIR = get_bundle_dir()


def create_app(cfg: AppConfig | None = None) -> FastAPI:
    """Crea e configura l'istanza FastAPI completa (usata sia da run.py sia dai test)."""
    cfg = cfg or load_config()
    logger = setup_logging(cfg)
    security = SecurityManager(cfg)
    db = Database(cfg, security, logger)
    metrics = ServerMetrics(cfg)

    show_docs = cfg.server.is_debug and cfg.server.enable_api_docs_in_debug

    fastapi_app = FastAPI(
        title="Diamond Sync Server",
        description=f"Backend Python v{APP_VERSION} per NamaStefano (Diamond Stock IA — API Spec v2.0.0)",
        version=APP_VERSION,
        debug=cfg.server.is_debug,
        docs_url="/docs" if show_docs else None,
        redoc_url="/redoc" if show_docs else None,
        openapi_url="/openapi.json" if show_docs else None,
    )

    # Stato condiviso accessibile dai router
    fastapi_app.state.cfg = cfg
    fastapi_app.state.logger = logger
    fastapi_app.state.security = security
    fastapi_app.state.db = db
    fastapi_app.state.metrics = metrics
    templates = Jinja2Templates(directory=str(APP_DIR / "templates"))
    # Rileva automaticamente l'icona dell'app (supporta SVG, PNG o WebP in app/static/)
    static_dir = APP_DIR / "static"
    app_icon_url = "/static/app-icon.svg"
    for candidate in ("app-icon.svg", "app-icon.png", "app-icon.webp"):
        if (static_dir / candidate).exists():
            app_icon_url = f"/static/{candidate}"
            break
    templates.env.globals["app_icon_url"] = app_icon_url
    fastapi_app.state.templates = templates

    # File statici (CSS + icona)
    fastapi_app.mount("/static", StaticFiles(directory=str(APP_DIR / "static")), name="static")

    @fastapi_app.get("/favicon.ico", include_in_schema=False)
    async def favicon_redirect():
        from fastapi.responses import RedirectResponse
        return RedirectResponse(url=app_icon_url, status_code=302)

    # Middleware: CORS -> Observability/RateLimit/Logging -> MethodOverride (piu esterno!)
    fastapi_app.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.server.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    fastapi_app.add_middleware(
        RequestObservabilityMiddleware,
        cfg=cfg,
        metrics=metrics,
        logger=logger,
    )
    # MethodOverride deve stare all'esterno di tutto cosi riscrive POST+X-HTTP-Method-Override: PATCH
    # prima ancora del routing FastAPI!
    fastapi_app.add_middleware(MethodOverrideASGI)

    # Gestione uniforme degli errori API
    @fastapi_app.exception_handler(ApiError)
    async def handle_api_error(_request: Request, exc: ApiError) -> JSONResponse:
        return exc.to_response()

    @fastapi_app.exception_handler(Exception)
    async def handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        logger.exception("Errore interno non gestito su %s %s", request.method, request.url.path)
        detail = f"Errore interno del server: {exc}" if cfg.server.is_debug else "Errore interno del server."
        return error_response(500, "INTERNAL_ERROR", detail)

    # Router
    fastapi_app.include_router(api_v1.router)
    fastapi_app.include_router(admin_web.router)
    fastapi_app.include_router(portal_web.router)

    logger.info(
        "Diamond Sync Server v%s pronto | mode=%s | host=%s:%s | docs=%s",
        APP_VERSION,
        cfg.server.mode,
        cfg.server.host,
        cfg.server.port,
        "attivi su /docs" if show_docs else "disabilitati",
    )
    return fastapi_app
