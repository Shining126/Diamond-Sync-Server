"""Middleware ASGI/HTTP: X-HTTP-Method-Override (obbligatorio per Android), Rate Limiter (429), Logging e Metriche."""

from __future__ import annotations

import logging
import threading
import time
from collections import defaultdict, deque

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.types import ASGIApp, Receive, Scope, Send

from app.config import AppConfig
from app.errors import error_response
from app.logging_setup import redact_text
from app.metrics import ServerMetrics


class MethodOverrideASGI:
    """
    Middleware ASGI puro che intercetta l'header X-HTTP-Method-Override.
    Obbligatorio da specifica Diamond Sync v2.0.0:
    POST /api/v1/stock/diff + header 'X-HTTP-Method-Override: PATCH' -> PATCH /api/v1/stock/diff.
    """

    ALLOWED_OVERRIDES = {"PATCH", "PUT", "DELETE"}

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope.get("method", "").upper() == "POST":
            for header_key, header_val in scope.get("headers", []):
                if header_key.lower() == b"x-http-method-override":
                    override = header_val.decode("latin-1").strip().upper()
                    if override in self.ALLOWED_OVERRIDES:
                        scope = dict(scope)
                        scope["method"] = override
                    break
        await self.app(scope, receive, send)


class RateLimiter:
    """Rate limiter sliding-window in memoria per IP client."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._buckets: dict[str, deque[float]] = defaultdict(deque)

    def check(self, key: str, max_requests: int, window_seconds: int) -> bool:
        now = time.monotonic()
        cutoff = now - window_seconds
        with self._lock:
            q = self._buckets[key]
            while q and q[0] < cutoff:
                q.popleft()
            if len(q) >= max_requests:
                return False
            q.append(now)
            return True


class RequestObservabilityMiddleware(BaseHTTPMiddleware):
    """Combina raccolta metriche di carico, rate limiting (429 RATE_LIMITED) e logging HTTP (prod/debug)."""

    def __init__(
        self,
        app: ASGIApp,
        cfg: AppConfig,
        metrics: ServerMetrics,
        logger: logging.Logger,
    ) -> None:
        super().__init__(app)
        self.cfg = cfg
        self.metrics = metrics
        self.logger = logger
        self.rate_limiter = RateLimiter()

    async def dispatch(self, request: Request, call_next):
        start = time.perf_counter()
        self.metrics.request_started()
        client_ip = request.client.host if request.client else "unknown"
        path = request.url.path
        method = request.method
        status_code = 500

        try:
            # Rate Limiting solo su /api/v1/* (escluso /health)
            if (
                self.cfg.security.rate_limit_enabled
                and path.startswith("/api/v1/")
                and path != "/api/v1/health"
            ):
                if path in {"/api/v1/auth/login", "/api/v1/auth/register"}:
                    allowed = self.rate_limiter.check(
                        f"login:{client_ip}",
                        self.cfg.security.login_rate_limit_requests,
                        self.cfg.security.login_rate_limit_window_seconds,
                    )
                else:
                    allowed = self.rate_limiter.check(
                        f"api:{client_ip}",
                        self.cfg.security.rate_limit_requests,
                        self.cfg.security.rate_limit_window_seconds,
                    )
                if not allowed:
                    status_code = 429
                    self.logger.warning("RATE_LIMITED | ip=%s | %s %s", client_ip, method, path)
                    return error_response(
                        429,
                        "RATE_LIMITED",
                        "Troppe richieste. Attendi 60 secondi prima di riprovare.",
                    )

            # In modalita DEBUG logga anche il payload della richiesta (con segreti oscurati)
            if (
                self.cfg.server.is_debug
                and self.cfg.logging.enabled
                and self.cfg.logging.log_http_bodies_in_debug
                and path.startswith("/api/v1/")
                and method in {"POST", "PUT", "PATCH"}
            ):
                body_bytes = await request.body()
                if body_bytes:
                    content_type = request.headers.get("content-type", "").lower()
                    if path == "/api/v1/profile/avatar" or content_type.startswith("image/"):
                        self.logger.debug(
                            "HTTP REQ BODY | %s %s | <binary %s, %d bytes>",
                            method,
                            path,
                            content_type or "octet-stream",
                            len(body_bytes),
                        )
                    else:
                        safe_body = redact_text(body_bytes.decode("utf-8", errors="replace"))
                        self.logger.debug("HTTP REQ BODY | %s %s | %s", method, path, safe_body)

            response = await call_next(request)
            status_code = response.status_code
            # Evita caching browser/WebView su API e pagine dinamiche per dati sempre in tempo reale
            if not path.startswith("/static/") and "cache-control" not in response.headers:
                response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
                response.headers["Pragma"] = "no-cache"
            return response
        finally:
            duration_ms = round((time.perf_counter() - start) * 1000.0, 2)
            self.metrics.request_finished(duration_ms, status_code)

            if (
                self.cfg.logging.enabled
                and self.cfg.logging.log_http_requests
                and not path.startswith("/static/")
                and path != "/favicon.ico"
            ):
                is_polling = (
                    path.startswith("/admin/api/metrics")
                    or path.startswith("/admin/api/logs")
                    or path.startswith("/portal/api/summary")
                )
                # In produzione salta il log del polling automatico UI senza mai fare `return` nel finally!
                if not (is_polling and not self.cfg.server.is_debug):
                    log_fn = self.logger.warning if status_code >= 400 else self.logger.info
                    if is_polling:
                        log_fn = self.logger.debug
                    log_fn(
                        "HTTP | %s %s -> %s (%.2f ms) | ip=%s",
                        method,
                        path,
                        status_code,
                        duration_ms,
                        client_ip,
                    )
