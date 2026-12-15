"""Contratto REST API Completo (/api/v1/*) — Diamond Sync System v2.0.0."""

from __future__ import annotations

import hmac
from typing import Any

import jwt
from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse, Response

from app import APP_VERSION
from app.avatar import detect_image_mime
from app.database import EmailAlreadyExistsError, RevisionConflictError
from app.errors import ApiError
from app.updater import apply_git_update, check_github_release


router = APIRouter(prefix="/api/v1", tags=["Diamond Sync API v1"])


def utf8_json(content: Any, status_code: int = 200) -> JSONResponse:
    return JSONResponse(
        content=content,
        status_code=status_code,
        media_type="application/json; charset=UTF-8",
    )


async def _parse_json_body(request: Request, allow_empty: bool = False) -> dict[str, Any]:
    raw = await request.body()
    if not raw or not raw.strip():
        if allow_empty:
            return {}
        raise ApiError(400, "INVALID_JSON", "Corpo JSON obbligatorio.")
    try:
        data = await request.json()
    except Exception as exc:
        raise ApiError(400, "INVALID_JSON", "Payload JSON non valido.") from exc
    if not isinstance(data, dict):
        raise ApiError(400, "INVALID_JSON", "Il payload JSON deve essere un oggetto.")
    return data


def get_current_auth(request: Request) -> tuple[dict[str, Any], dict[str, Any]]:
    """Valida l'header Authorization: Bearer <token> e restituisce (user_row, token_claims)."""
    auth_header = request.headers.get("Authorization", "")
    if not auth_header.startswith("Bearer "):
        raise ApiError(401, "MISSING_TOKEN", "Header Authorization: Bearer <token> mancante.")

    token = auth_header[7:].strip()
    if not token:
        raise ApiError(401, "MISSING_TOKEN", "Token Bearer vuoto.")

    security = request.app.state.security
    db = request.app.state.db

    try:
        claims = security.decode_access_token(token)
    except jwt.PyJWTError as exc:
        raise ApiError(401, "INVALID_TOKEN", "Token non valido o scaduto.") from exc

    jti = str(claims.get("jti") or "")
    if not jti or db.is_token_revoked(jti):
        raise ApiError(401, "TOKEN_REVOKED", "Il token è stato revocato.")

    try:
        user_id = int(claims["sub"])
    except (KeyError, ValueError, TypeError) as exc:
        raise ApiError(401, "INVALID_TOKEN", "Subject del token non valido.") from exc

    user = db.get_user_by_id(user_id)
    if not user:
        raise ApiError(401, "INVALID_TOKEN", "Account non trovato.")

    if int(claims.get("ver", 1)) != int(user.get("token_version", 1)):
        raise ApiError(401, "TOKEN_REVOKED", "La sessione è stata revocata dall'amministratore.")

    if user["disabled"]:
        raise ApiError(
            403,
            "ACCOUNT_DISABLED",
            "Questo account è stato disabilitato dall'amministratore.",
        )

    return user, claims


# ------------------------------------------------------------------
# 4.1 Salute Server & Autenticazione (E-mail + JWT)
# ------------------------------------------------------------------
@router.get("/health")
async def health(request: Request) -> JSONResponse:
    cfg = request.app.state.cfg
    return utf8_json(
        {
            "status": "ok",
            "version": APP_VERSION,
            "env": cfg.server.mode,
        }
    )


@router.post("/auth/register")
async def auth_register(request: Request) -> JSONResponse:
    """Registrazione account via REST API dall'app Android (POST /api/v1/auth/register)."""
    cfg = request.app.state.cfg
    if not cfg.server.allow_public_registration:
        raise ApiError(
            403,
            "REGISTRATION_DISABLED",
            "La registrazione pubblica è attualmente disabilitata dall'amministratore.",
        )

    body = await _parse_json_body(request)
    email = str(body.get("email") or "").strip().lower()
    password = str(body.get("password") or "")
    first_name = str(body.get("first_name") or "").strip()
    last_name = str(body.get("last_name") or "").strip()

    if not email or "@" not in email or "." not in email.split("@")[-1]:
        raise ApiError(400, "VALIDATION_ERROR", "Inserisci un indirizzo e-mail valido.")

    min_len = cfg.security.min_password_length
    if len(password) < min_len:
        raise ApiError(
            400,
            "VALIDATION_ERROR",
            f"La password deve contenere almeno {min_len} caratteri.",
        )

    db = request.app.state.db
    security = request.app.state.security
    logger = request.app.state.logger

    try:
        user = db.create_user(
            email=email,
            password=password,
            first_name=first_name,
            last_name=last_name,
            is_admin=False,
            disabled=False,
        )
    except EmailAlreadyExistsError as exc:
        raise ApiError(
            409,
            "EMAIL_ALREADY_EXISTS",
            "Esiste già un account registrato con questa e-mail.",
        ) from exc

    db.touch_last_login(user["id"])
    token, expires_at_ms, _jti = security.create_access_token(
        user_id=user["id"],
        email=user["email"],
        token_version=int(user.get("token_version", 1)),
    )
    logger.info("Nuovo utente registrato via API /auth/register: %s (id=%s)", user["email"], user["id"])

    return utf8_json(
        {
            "ok": True,
            "token": token,
            "expires_at": expires_at_ms,
            "user": db.build_profile_dict(user),
        },
        status_code=201,
    )


@router.post("/auth/login")
async def auth_login(request: Request) -> JSONResponse:
    body = await _parse_json_body(request)
    email = str(body.get("email") or "").strip().lower()
    password = str(body.get("password") or "")

    if not email or not password:
        raise ApiError(401, "INVALID_CREDENTIALS", "E-mail o password errati.")

    db = request.app.state.db
    security = request.app.state.security
    logger = request.app.state.logger

    user = db.get_user_by_email(email)
    if not user or not security.verify_password(password, user["password_hash"]):
        logger.warning("Login fallito per email=%s", email)
        raise ApiError(401, "INVALID_CREDENTIALS", "E-mail o password errati.")

    if user["disabled"]:
        logger.warning("Tentativo di login su account disabilitato: %s", email)
        raise ApiError(
            403,
            "ACCOUNT_DISABLED",
            "Questo account è stato disabilitato dall'amministratore.",
        )

    db.touch_last_login(user["id"])
    token, expires_at_ms, _jti = security.create_access_token(
        user_id=user["id"],
        email=user["email"],
        token_version=int(user.get("token_version", 1)),
    )
    logger.info("Login API riuscito per %s (id=%s)", user["email"], user["id"])

    return utf8_json(
        {
            "token": token,
            "expires_at": expires_at_ms,
            "user": db.build_profile_dict(user),
        }
    )


@router.post("/auth/refresh")
async def auth_refresh(
    request: Request,
    auth: tuple[dict[str, Any], dict[str, Any]] = Depends(get_current_auth),
) -> JSONResponse:
    user, _claims = auth
    security = request.app.state.security
    new_token, new_expires_at_ms, _jti = security.create_access_token(
        user_id=user["id"],
        email=user["email"],
        token_version=int(user.get("token_version", 1)),
    )
    return utf8_json({"token": new_token, "expires_at": new_expires_at_ms})


@router.post("/auth/logout")
async def auth_logout(
    request: Request,
    auth: tuple[dict[str, Any], dict[str, Any]] = Depends(get_current_auth),
) -> JSONResponse:
    user, claims = auth
    db = request.app.state.db
    exp_ms = int(claims.get("exp", 0)) * 1000
    db.revoke_token(str(claims["jti"]), user["id"], exp_ms)
    request.app.state.logger.info("Logout API e revoca token per %s", user["email"])
    return utf8_json({"ok": True})


# ------------------------------------------------------------------
# 4.2 Account, Profilo e Configurazione Completa dell'App
# ------------------------------------------------------------------
@router.get("/profile")
async def get_profile(
    request: Request,
    auth: tuple[dict[str, Any], dict[str, Any]] = Depends(get_current_auth),
) -> JSONResponse:
    user, _claims = auth
    db = request.app.state.db
    return utf8_json(db.build_profile_dict(user))


@router.put("/profile")
async def put_profile(
    request: Request,
    auth: tuple[dict[str, Any], dict[str, Any]] = Depends(get_current_auth),
) -> JSONResponse:
    user, _claims = auth
    body = await _parse_json_body(request)
    db = request.app.state.db

    try:
        updated = db.update_user_profile(user["id"], body)
    except EmailAlreadyExistsError as exc:
        raise ApiError(
            409,
            "EMAIL_ALREADY_EXISTS",
            "L'indirizzo e-mail indicato è già associato a un altro account.",
        ) from exc

    return utf8_json(updated)


def _resolve_avatar_user(request: Request) -> dict[str, Any]:
    """Autentica via Bearer JWT (app Android) oppure via cookie di sessione Portale Web (<img src=...>)."""
    auth_header = request.headers.get("Authorization", "")
    if auth_header.startswith("Bearer "):
        user, _claims = get_current_auth(request)
        return user

    for cookie_name in ("diamond_user_session", "diamond_admin_session"):
        cookie = request.cookies.get(cookie_name)
        payload = request.app.state.security.verify_web_session(cookie)
        if payload and payload.get("user_id"):
            user = request.app.state.db.get_user_by_id(int(payload["user_id"]))
            if user and not user["disabled"]:
                return user

    raise ApiError(401, "MISSING_TOKEN", "Header Authorization: Bearer <token> mancante.")


@router.put("/profile/avatar")
async def put_profile_avatar(
    request: Request,
    auth: tuple[dict[str, Any], dict[str, Any]] = Depends(get_current_auth),
) -> JSONResponse:
    """Upload binario immagine profilo PNG/JPEG/WebP (max 2 MB, senza iniziali)."""
    user, _claims = auth
    raw_bytes = await request.body()
    mime = detect_image_mime(raw_bytes)
    if not mime:
        raise ApiError(
            400,
            "INVALID_IMAGE",
            "Immagine non valida o superiore a 2 MB (formati supportati: PNG, JPEG, WebP).",
        )

    avatar_seed: int | None = None
    raw_seed = request.headers.get("X-Avatar-Seed")
    if raw_seed is not None and raw_seed.strip():
        try:
            avatar_seed = int(raw_seed.strip())
        except ValueError:
            avatar_seed = None

    avatar_palette: list[str] | None = None
    raw_colors = request.headers.get("X-Avatar-Colors")
    if raw_colors:
        parts = [p.strip() for p in raw_colors.split(",") if p.strip()]
        if len(parts) >= 3:
            avatar_palette = parts[:3]

    result = request.app.state.db.save_user_avatar(
        user["id"],
        raw_bytes,
        mime,
        avatar_seed=avatar_seed,
        avatar_palette=avatar_palette,
    )
    request.app.state.logger.info(
        "Avatar caricato via API per %s (%s, %d byte, sha256=%s...)",
        user["email"],
        mime,
        result["size_bytes"],
        result["avatar_hash"][:12],
    )
    return utf8_json(result)


@router.get("/profile/avatar")
async def get_profile_avatar(request: Request) -> Response:
    """Scarica l'immagine profilo con caching ETag / If-None-Match -> 304 Not Modified."""
    user = _resolve_avatar_user(request)
    avatar = request.app.state.db.get_user_avatar(user["id"])
    if not avatar:
        raise ApiError(404, "AVATAR_NOT_FOUND", "Nessuna immagine profilo presente sul server.")

    etag_value = f'"{avatar["hash"]}"'
    headers = {
        "ETag": etag_value,
        "X-Avatar-Updated-At": str(avatar["updated_at"]),
        "Cache-Control": "private, max-age=0, must-revalidate",
    }

    inm = request.headers.get("If-None-Match", "").strip()
    if inm:
        # Supporta sia "<hash>" sia W/"<hash>" sia liste separate da virgola
        candidates = [
            c.strip().removeprefix("W/").strip().strip('"').strip("'")
            for c in inm.split(",")
        ]
        if avatar["hash"] in candidates or "*" in candidates:
            return Response(status_code=304, headers=headers)

    return Response(
        content=avatar["image"],
        media_type=avatar["mime"],
        headers=headers,
    )


# ------------------------------------------------------------------
# 4.3 Sincronizzazione Inventario Stock & Conflitti di Revisione
# ------------------------------------------------------------------
@router.get("/sync/status")
async def sync_status(
    request: Request,
    auth: tuple[dict[str, Any], dict[str, Any]] = Depends(get_current_auth),
) -> JSONResponse:
    user, _claims = auth
    db = request.app.state.db
    return utf8_json(db.get_sync_status(user["id"]))


@router.get("/stock")
async def get_stock(
    request: Request,
    auth: tuple[dict[str, Any], dict[str, Any]] = Depends(get_current_auth),
) -> JSONResponse:
    user, _claims = auth
    db = request.app.state.db
    return utf8_json(db.get_stock(user["id"]))


@router.put("/stock")
async def put_stock(
    request: Request,
    auth: tuple[dict[str, Any], dict[str, Any]] = Depends(get_current_auth),
) -> JSONResponse:
    user, _claims = auth
    body = await _parse_json_body(request)
    items = body.get("items")
    if not isinstance(items, list):
        raise ApiError(400, "VALIDATION_ERROR", "Il campo 'items' deve essere una lista JSON.")

    base_revision = body.get("base_revision")
    if base_revision is not None:
        try:
            base_revision = int(base_revision)
        except (TypeError, ValueError) as exc:
            raise ApiError(400, "VALIDATION_ERROR", "'base_revision' deve essere un intero.") from exc

    db = request.app.state.db
    try:
        new_rev = db.replace_stock(user["id"], items, base_revision=base_revision)
    except RevisionConflictError as exc:
        raise ApiError(
            409,
            "REVISION_CONFLICT",
            "Lo stock sul server è stato modificato da un altro dispositivo.",
            extra={"current_revision": exc.current_revision},
        ) from exc

    return utf8_json({"revision": new_rev})


@router.patch("/stock/diff")
async def patch_stock_diff(
    request: Request,
    auth: tuple[dict[str, Any], dict[str, Any]] = Depends(get_current_auth),
) -> JSONResponse:
    user, _claims = auth
    body = await _parse_json_body(request)

    upsert_items = body.get("upsert", [])
    delete_items = body.get("delete", [])
    if not isinstance(upsert_items, list) or not isinstance(delete_items, list):
        raise ApiError(
            400,
            "VALIDATION_ERROR",
            "I campi 'upsert' e 'delete' devono essere liste JSON.",
        )

    base_revision = body.get("base_revision")
    if base_revision is not None:
        try:
            base_revision = int(base_revision)
        except (TypeError, ValueError) as exc:
            raise ApiError(400, "VALIDATION_ERROR", "'base_revision' deve essere un intero.") from exc

    db = request.app.state.db
    try:
        new_rev = db.apply_stock_diff(
            user["id"],
            upsert_items=upsert_items,
            delete_items=delete_items,
            base_revision=base_revision,
        )
    except RevisionConflictError as exc:
        raise ApiError(
            409,
            "REVISION_CONFLICT",
            "Lo stock sul server è stato modificato da un altro dispositivo.",
            extra={"current_revision": exc.current_revision},
        ) from exc

    return utf8_json({"revision": new_rev})


# ------------------------------------------------------------------
# 4.4 Snapshot Storici
# ------------------------------------------------------------------
@router.get("/snapshots")
async def list_snapshots(
    request: Request,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    auth: tuple[dict[str, Any], dict[str, Any]] = Depends(get_current_auth),
) -> JSONResponse:
    user, _claims = auth
    db = request.app.state.db
    snapshots, total = db.list_snapshots(user["id"], limit=limit, offset=offset)
    return utf8_json(
        {
            "snapshots": snapshots,
            "total": total,
            "limit": limit,
            "offset": offset,
        }
    )


@router.post("/snapshots")
async def create_snapshot(
    request: Request,
    auth: tuple[dict[str, Any], dict[str, Any]] = Depends(get_current_auth),
) -> JSONResponse:
    user, _claims = auth
    body = await _parse_json_body(request)
    db = request.app.state.db
    created = db.create_snapshot(user["id"], body)
    return utf8_json(created, status_code=201)


@router.get("/snapshots/{snap_uuid}")
async def get_snapshot(
    snap_uuid: str,
    request: Request,
    auth: tuple[dict[str, Any], dict[str, Any]] = Depends(get_current_auth),
) -> JSONResponse:
    user, _claims = auth
    db = request.app.state.db
    snap = db.get_snapshot(user["id"], snap_uuid)
    if not snap:
        raise ApiError(404, "NOT_FOUND", "Snapshot non trovato.")
    return utf8_json(snap)


@router.delete("/snapshots/{snap_uuid}")
async def delete_snapshot(
    snap_uuid: str,
    request: Request,
    auth: tuple[dict[str, Any], dict[str, Any]] = Depends(get_current_auth),
) -> JSONResponse:
    user, _claims = auth
    db = request.app.state.db
    deleted = db.delete_snapshot(user["id"], snap_uuid)
    if not deleted:
        raise ApiError(404, "NOT_FOUND", "Snapshot non trovato.")
    return utf8_json({"ok": True})


# ------------------------------------------------------------------
# Aggiornamenti Headless (protetti da [updates].update_token in config.toml)
# Utile quando admin.enabled = false oppure per automazioni / cron / webhook
# ------------------------------------------------------------------
def _require_update_token(request: Request) -> None:
    cfg = request.app.state.cfg
    if not cfg.updates.enabled:
        raise ApiError(403, "UPDATES_DISABLED", "Aggiornamenti disabilitati in config.toml.")
    expected = (cfg.updates.update_token or "").strip()
    if not expected:
        raise ApiError(
            403,
            "UPDATE_TOKEN_NOT_CONFIGURED",
            "Imposta [updates].update_token in config.toml per usare l'endpoint di aggiornamento headless.",
        )
    auth_header = request.headers.get("Authorization", "")
    provided = auth_header[7:].strip() if auth_header.startswith("Bearer ") else ""
    if not provided or not hmac.compare_digest(provided, expected):
        raise ApiError(401, "INVALID_TOKEN", "Update token non valido.")


@router.get("/system/update/check")
async def system_update_check(request: Request) -> JSONResponse:
    _require_update_token(request)
    return utf8_json(check_github_release(request.app.state.cfg))


@router.post("/system/update/apply")
async def system_update_apply(request: Request) -> JSONResponse:
    _require_update_token(request)
    result = apply_git_update(request.app.state.cfg, request.app.state.logger)
    return utf8_json(result, status_code=200 if result.get("ok") else 400)
