"""Dashboard Web Amministrativa (/admin): login, metriche server, spazio occupato, CRUD utenti e log viewer."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, File, Form, Query, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response

from app import APP_VERSION
from app.avatar import (
    OFFICIAL_AVATAR_PRESETS,
    derive_palette_from_rgb,
    hex_to_rgb,
    normalize_web_upload_to_png,
    parse_rgb,
    render_mesh_avatar_png,
    rgb_to_hex,
)
from app.backup_zip import export_backup_zip
from app.config import persist_admin_password_in_toml
from app.database import EmailAlreadyExistsError
from app.errors import ApiError
from app.logging_setup import read_recent_logs
from app.metrics import format_bytes
from app.updater import apply_git_update, check_github_release


ADMIN_COOKIE = "diamond_admin_session"
USER_COOKIE = "diamond_user_session"

router = APIRouter(prefix="/admin", tags=["Admin Dashboard"])


def _get_admin_session(request: Request) -> dict[str, Any] | None:
    """Risolve la sessione admin dal cookie admin o, se promosso ad admin, dal cookie utente."""
    security = request.app.state.security
    db = request.app.state.db
    for cookie_name in (ADMIN_COOKIE, USER_COOKIE):
        cookie = request.cookies.get(cookie_name)
        payload = security.verify_web_session(cookie)
        if not payload or not payload.get("user_id"):
            continue
        user = db.get_user_by_id(int(payload["user_id"]))
        if user and user["is_admin"] and not user["disabled"]:
            return user
    return None


def require_admin_api(request: Request) -> dict[str, Any]:
    if not request.app.state.cfg.admin.enabled:
        raise ApiError(403, "ADMIN_DISABLED", "La dashboard admin è disabilitata in config.toml.")
    admin = _get_admin_session(request)
    if not admin:
        raise ApiError(401, "ADMIN_UNAUTHORIZED", "Sessione amministratore non valida o scaduta.")
    return admin


# ------------------------------------------------------------------
# Pagine HTML Admin (login unificato su /portal)
# ------------------------------------------------------------------
@router.get("/login")
async def admin_login_page(request: Request):
    if _get_admin_session(request):
        return RedirectResponse(url="/admin", status_code=303)
    return RedirectResponse(url="/portal", status_code=303)


@router.post("/login")
async def admin_login_submit(
    request: Request,
    identifier: str = Form(...),
    password: str = Form(...),
):
    """Compatibilita retroattiva POST /admin/login: delega allo stesso controllo del login unificato."""
    cfg = request.app.state.cfg
    db = request.app.state.db
    security = request.app.state.security
    logger = request.app.state.logger

    if not cfg.admin.enabled:
        return RedirectResponse(url="/portal?err=Dashboard+Admin+disabilitata.", status_code=303)

    ident = identifier.strip().lower()
    if ident == cfg.admin.username.strip().lower():
        user = db.get_user_by_email(cfg.admin.email)
    else:
        user = db.get_user_by_email(ident)

    if (
        not user
        or not user["is_admin"]
        or user["disabled"]
        or not security.verify_password(password, user["password_hash"])
    ):
        logger.warning("Accesso fallito per identifier=%s", ident)
        return RedirectResponse(url="/portal?err=Credenziali+non+valide.", status_code=303)

    db.touch_last_login(user["id"])
    admin_cookie = security.create_web_session(
        {"user_id": user["id"], "email": user["email"], "is_admin": True},
        ttl_hours=cfg.admin.session_expire_hours,
    )
    user_cookie = security.create_web_session(
        {"user_id": user["id"], "email": user["email"]},
        ttl_hours=24,
    )
    logger.info("Accesso Admin riuscito: %s", user["email"])

    resp = RedirectResponse(url="/admin", status_code=303)
    resp.set_cookie(
        key=ADMIN_COOKIE,
        value=admin_cookie,
        httponly=True,
        samesite="lax",
        secure=cfg.server.ssl_enabled,
        max_age=cfg.admin.session_expire_hours * 3600,
    )
    resp.set_cookie(
        key=USER_COOKIE,
        value=user_cookie,
        httponly=True,
        samesite="lax",
        secure=cfg.server.ssl_enabled,
        max_age=24 * 3600,
    )
    return resp


@router.post("/logout")
@router.get("/logout")
async def admin_logout():
    resp = RedirectResponse(url="/portal", status_code=303)
    resp.delete_cookie(ADMIN_COOKIE)
    resp.delete_cookie(USER_COOKIE)
    return resp


@router.get("", response_class=HTMLResponse)
@router.get("/", response_class=HTMLResponse)
async def admin_dashboard(request: Request):
    cfg = request.app.state.cfg
    if not cfg.admin.enabled:
        return HTMLResponse("<h1>Dashboard Admin disabilitata in config.toml</h1>", status_code=403)
    admin = _get_admin_session(request)
    if not admin:
        return RedirectResponse(url="/portal", status_code=303)

    admin_profile = request.app.state.db.build_profile_dict(admin)
    return request.app.state.templates.TemplateResponse(
        request=request,
        name="admin_dashboard.html",
        context={
            "cfg": cfg,
            "version": APP_VERSION,
            "admin": admin,
            "admin_profile": admin_profile,
            "avatar_presets": OFFICIAL_AVATAR_PRESETS,
        },
    )


# ------------------------------------------------------------------
# API JSON protette per la Dashboard Admin
# ------------------------------------------------------------------
@router.get("/api/metrics")
async def admin_metrics(
    request: Request,
    _admin: dict[str, Any] = Depends(require_admin_api),
) -> JSONResponse:
    db_stats = request.app.state.db.get_overview_stats()
    data = request.app.state.metrics.snapshot(db_stats)
    return JSONResponse(data)


@router.get("/api/users")
async def admin_list_users(
    request: Request,
    search: str = Query(default=""),
    _admin: dict[str, Any] = Depends(require_admin_api),
) -> JSONResponse:
    users = request.app.state.db.list_users_with_stats(search=search)
    for u in users:
        u["total_human"] = format_bytes(u["total_bytes"])
        u["stock_human"] = format_bytes(u["stock_bytes"])
        u["snapshot_human"] = format_bytes(u["snapshot_bytes"])
    return JSONResponse({"users": users, "count": len(users)})


@router.post("/api/users")
async def admin_create_user(
    request: Request,
    admin: dict[str, Any] = Depends(require_admin_api),
) -> JSONResponse:
    body = await request.json()
    email = str(body.get("email") or "").strip().lower()
    password = str(body.get("password") or "")
    first_name = str(body.get("first_name") or "").strip()
    last_name = str(body.get("last_name") or "").strip()
    is_admin = bool(body.get("is_admin", False))
    disabled = bool(body.get("disabled", False))

    min_len = request.app.state.cfg.security.min_password_length
    if "@" not in email or "." not in email.split("@")[-1]:
        raise ApiError(400, "VALIDATION_ERROR", "Inserisci un indirizzo e-mail valido.")
    if len(password) < min_len:
        raise ApiError(
            400,
            "VALIDATION_ERROR",
            f"La password deve contenere almeno {min_len} caratteri.",
        )

    db = request.app.state.db
    try:
        user = db.create_user(
            email=email,
            password=password,
            first_name=first_name,
            last_name=last_name,
            is_admin=is_admin,
            disabled=disabled,
        )
    except EmailAlreadyExistsError as exc:
        raise ApiError(409, "EMAIL_ALREADY_EXISTS", "Esiste già un account con questa e-mail.") from exc

    request.app.state.logger.info(
        "Admin %s ha creato l'utente %s (id=%s, is_admin=%s)",
        admin["email"],
        user["email"],
        user["id"],
        is_admin,
    )
    return JSONResponse({"ok": True, "id": user["id"], "email": user["email"]}, status_code=201)


@router.get("/api/users/{user_id}")
async def admin_user_detail(
    user_id: int,
    request: Request,
    _admin: dict[str, Any] = Depends(require_admin_api),
) -> JSONResponse:
    db = request.app.state.db
    user = db.get_user_by_id(user_id)
    if not user:
        raise ApiError(404, "NOT_FOUND", "Utente non trovato.")

    profile = db.build_profile_dict(user)
    # Non espone mai in chiaro la Gemini API Key dell'utente nella dashboard admin
    has_key = bool(profile.get("gemini_api_key"))
    profile["gemini_api_key"] = "******** (cifrata sul server)" if has_key else ""

    stock = db.get_stock(user_id)
    snapshots, snap_total = db.list_snapshots(user_id, limit=50, offset=0)

    return JSONResponse(
        {
            "id": user["id"],
            "is_admin": bool(user["is_admin"]),
            "disabled": bool(user["disabled"]),
            "created_at": user["created_at"],
            "updated_at": user["updated_at"],
            "last_login_at": user["last_login_at"],
            "profile": profile,
            "stock": stock,
            "snapshots": snapshots,
            "snapshots_total": snap_total,
        }
    )


@router.put("/api/users/{user_id}")
async def admin_update_user(
    user_id: int,
    request: Request,
    admin: dict[str, Any] = Depends(require_admin_api),
) -> JSONResponse:
    body = await request.json()
    db = request.app.state.db
    target = db.get_user_by_id(user_id)
    if not target:
        raise ApiError(404, "NOT_FOUND", "Utente non trovato.")

    # Evita che l'admin corrente si auto-disabiliti o si tolga i permessi admin
    if user_id == admin["id"]:
        if body.get("disabled") is True:
            raise ApiError(400, "SELF_LOCKOUT", "Non puoi disabilitare il tuo stesso account admin.")
        if body.get("is_admin") is False:
            raise ApiError(400, "SELF_LOCKOUT", "Non puoi rimuovere il ruolo admin da te stesso.")

    password = body.get("password")
    if password is not None and str(password) != "":
        min_len = request.app.state.cfg.security.min_password_length
        if len(str(password)) < min_len:
            raise ApiError(
                400,
                "VALIDATION_ERROR",
                f"La nuova password deve avere almeno {min_len} caratteri.",
            )
    else:
        password = None

    email = body.get("email")
    if email is not None:
        email = str(email).strip().lower()
        if "@" not in email:
            raise ApiError(400, "VALIDATION_ERROR", "Indirizzo e-mail non valido.")

    try:
        updated = db.admin_update_user(
            user_id,
            email=email,
            first_name=body.get("first_name"),
            last_name=body.get("last_name"),
            password=password,
            disabled=body.get("disabled") if "disabled" in body else None,
            is_admin=body.get("is_admin") if "is_admin" in body else None,
            revoke_sessions=bool(body.get("revoke_sessions", False)),
        )
    except EmailAlreadyExistsError as exc:
        raise ApiError(409, "EMAIL_ALREADY_EXISTS", "Indirizzo e-mail già in uso.") from exc

    request.app.state.logger.info(
        "Admin %s ha aggiornato l'utente id=%s (%s)",
        admin["email"],
        user_id,
        updated["email"] if updated else "",
    )
    return JSONResponse({"ok": True, "id": user_id})


@router.delete("/api/users/{user_id}")
async def admin_delete_user(
    user_id: int,
    request: Request,
    admin: dict[str, Any] = Depends(require_admin_api),
) -> JSONResponse:
    if user_id == admin["id"]:
        raise ApiError(400, "SELF_DELETE", "Non puoi eliminare l'account admin con cui sei autenticato.")
    db = request.app.state.db
    target = db.get_user_by_id(user_id)
    if not target:
        raise ApiError(404, "NOT_FOUND", "Utente non trovato.")
    db.delete_user(user_id)
    request.app.state.logger.warning(
        "Admin %s ha eliminato l'utente %s (id=%s)", admin["email"], target["email"], user_id
    )
    return JSONResponse({"ok": True})


@router.get("/api/users/{user_id}/backup.zip")
async def admin_export_user_backup(
    user_id: int,
    request: Request,
    _admin: dict[str, Any] = Depends(require_admin_api),
) -> Response:
    db = request.app.state.db
    user = db.get_user_by_id(user_id)
    if not user:
        raise ApiError(404, "NOT_FOUND", "Utente non trovato.")

    profile = db.build_profile_dict(user)
    profile["gemini_api_key"] = ""  # sicurezza: non esporta chiave utente da admin
    stock = db.get_stock(user_id)
    zip_bytes, filename = export_backup_zip(profile, stock["items"])
    return Response(
        content=zip_bytes,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/api/users/{user_id}/avatar")
async def admin_user_avatar(
    user_id: int,
    request: Request,
    _admin: dict[str, Any] = Depends(require_admin_api),
) -> Response:
    """Serve l'immagine profilo sincronizzata di un utente nella Dashboard Admin."""
    avatar = request.app.state.db.get_user_avatar(user_id)
    if not avatar:
        raise ApiError(404, "AVATAR_NOT_FOUND", "Nessun avatar salvato per questo utente.")
    etag_value = f'"{avatar["hash"]}"'
    headers = {
        "ETag": etag_value,
        "X-Avatar-Updated-At": str(avatar["updated_at"]),
        "Cache-Control": "private, max-age=0, must-revalidate",
    }
    inm = request.headers.get("If-None-Match", "").strip().removeprefix("W/").strip().strip('"')
    if inm == avatar["hash"]:
        return Response(status_code=304, headers=headers)
    return Response(content=avatar["image"], media_type=avatar["mime"], headers=headers)


@router.get("/api/logs")
async def admin_get_logs(
    request: Request,
    lines: int = Query(default=250, ge=10, le=2000),
    level: str = Query(default="ALL"),
    _admin: dict[str, Any] = Depends(require_admin_api),
) -> JSONResponse:
    cfg = request.app.state.cfg
    log_path = cfg.log_file_path
    entries = read_recent_logs(log_path, lines=lines, level_filter=level)
    size_bytes = log_path.stat().st_size if log_path.exists() else 0
    return JSONResponse(
        {
            "enabled": cfg.logging.enabled,
            "log_to_file": cfg.logging.log_to_file,
            "mode": cfg.server.mode,
            "active_level": cfg.active_log_level,
            "file": str(log_path),
            "size_human": format_bytes(size_bytes),
            "lines": entries,
        }
    )


@router.get("/api/logs/download")
async def admin_download_logs(
    request: Request,
    _admin: dict[str, Any] = Depends(require_admin_api),
):
    log_path = request.app.state.cfg.log_file_path
    if not log_path.exists():
        raise ApiError(404, "NOT_FOUND", "File di log non ancora presente.")
    return FileResponse(
        path=str(log_path),
        media_type="text/plain; charset=utf-8",
        filename=log_path.name,
    )


@router.get("/api/config")
async def admin_get_config(
    request: Request,
    _admin: dict[str, Any] = Depends(require_admin_api),
) -> JSONResponse:
    return JSONResponse(request.app.state.cfg.to_safe_dict())


@router.post("/api/password")
async def admin_change_password(
    request: Request,
    admin: dict[str, Any] = Depends(require_admin_api),
) -> JSONResponse:
    """Permette all'amministratore autenticato di cambiare la propria password."""
    body = await request.json()
    current_pw = str(body.get("current_password") or "")
    new_pw = str(body.get("new_password") or "")
    confirm_pw = str(body.get("confirm_password") or "")

    cfg = request.app.state.cfg
    security = request.app.state.security
    if not security.verify_password(current_pw, admin["password_hash"]):
        raise ApiError(400, "INVALID_PASSWORD", "La password attuale non è corretta.")

    min_len = cfg.security.min_password_length
    if len(new_pw) < min_len:
        raise ApiError(
            400,
            "VALIDATION_ERROR",
            f"La nuova password deve contenere almeno {min_len} caratteri.",
        )
    if new_pw != confirm_pw:
        raise ApiError(400, "VALIDATION_ERROR", "Le due nuove password non coincidono.")

    request.app.state.db.admin_update_user(admin["id"], password=new_pw, revoke_sessions=True)

    # Se e l'account admin fisso definito in config.toml, aggiorna anche config.toml cosi resta persistente al riavvio
    persisted_toml = False
    if admin["email"].strip().lower() == cfg.admin.email.strip().lower():
        persisted_toml = persist_admin_password_in_toml(cfg, new_pw)

    request.app.state.logger.info(
        "Admin %s ha aggiornato la propria password (config.toml aggiornato=%s)",
        admin["email"],
        persisted_toml,
    )
    return JSONResponse({"ok": True, "persisted_in_config": persisted_toml})


@router.post("/api/avatar/preset")
async def admin_avatar_preset(
    request: Request,
    admin: dict[str, Any] = Depends(require_admin_api),
) -> JSONResponse:
    """Applica uno degli 11 stili mesh-gradient ufficiali al profilo Admin e salva il PNG 256x256."""
    body = await request.json()
    try:
        preset_id = int(body.get("preset_id"))
    except (TypeError, ValueError) as exc:
        raise ApiError(400, "VALIDATION_ERROR", "preset_id non valido.") from exc

    preset = next((p for p in OFFICIAL_AVATAR_PRESETS if p["id"] == preset_id), None)
    if not preset:
        raise ApiError(404, "NOT_FOUND", "Stile profilo non trovato.")

    palette = list(preset["palette"])
    mid_hex = palette[1]
    mid_rgb = hex_to_rgb(mid_hex)
    png_bytes = render_mesh_avatar_png(palette)

    res = request.app.state.db.save_user_avatar(
        admin["id"],
        png_bytes,
        "image/png",
        avatar_palette=palette,
        avatar_rgb=mid_rgb,
        avatar_color=mid_hex,
    )
    res.update({"avatar_color": mid_hex, "avatar_rgb": mid_rgb, "avatar_palette": palette})
    request.app.state.logger.info("Admin %s ha applicato il preset avatar #%s", admin["email"], preset_id)
    return JSONResponse(res)


@router.post("/api/avatar/rgb")
async def admin_avatar_rgb(
    request: Request,
    admin: dict[str, Any] = Depends(require_admin_api),
) -> JSONResponse:
    """Genera un PNG 256x256 mesh-gradient a 3 toni dal colore RGB/HEX scelto dall'Admin."""
    body = await request.json()
    rgb = parse_rgb(body.get("rgb"))
    if rgb is None and body.get("color"):
        rgb = hex_to_rgb(str(body["color"]))
    if rgb is None:
        raise ApiError(400, "VALIDATION_ERROR", "Specifica un colore RGB [R, G, B] o HEX #RRGGBB valido.")

    hex_color = rgb_to_hex(rgb)
    palette = derive_palette_from_rgb(rgb)
    png_bytes = render_mesh_avatar_png(palette)

    res = request.app.state.db.save_user_avatar(
        admin["id"],
        png_bytes,
        "image/png",
        avatar_palette=palette,
        avatar_rgb=rgb,
        avatar_color=hex_color,
    )
    res.update({"avatar_color": hex_color, "avatar_rgb": rgb, "avatar_palette": palette})
    request.app.state.logger.info("Admin %s ha aggiornato il colore avatar (%s)", admin["email"], hex_color)
    return JSONResponse(res)


@router.post("/api/avatar/upload")
async def admin_avatar_upload(
    request: Request,
    file: UploadFile = File(...),
    admin: dict[str, Any] = Depends(require_admin_api),
) -> JSONResponse:
    """Carica un'immagine profilo personalizzata per l'Admin (PNG/JPEG/WebP <= 2 MB -> PNG 256x256)."""
    raw = await file.read()
    try:
        png_bytes, avg_rgb, palette = normalize_web_upload_to_png(raw)
    except ValueError as exc:
        raise ApiError(400, "INVALID_IMAGE", str(exc)) from exc

    hex_color = rgb_to_hex(avg_rgb)
    res = request.app.state.db.save_user_avatar(
        admin["id"],
        png_bytes,
        "image/png",
        avatar_palette=palette,
        avatar_rgb=avg_rgb,
        avatar_color=hex_color,
    )
    res.update({"avatar_color": hex_color, "avatar_rgb": avg_rgb, "avatar_palette": palette})
    request.app.state.logger.info("Admin %s ha caricato una foto profilo personalizzata", admin["email"])
    return JSONResponse(res)


@router.get("/api/updates/check")
async def admin_check_updates(
    request: Request,
    _admin: dict[str, Any] = Depends(require_admin_api),
) -> JSONResponse:
    cfg = request.app.state.cfg
    if not cfg.updates.enabled:
        raise ApiError(403, "UPDATES_DISABLED", "Il controllo aggiornamenti è disabilitato in config.toml.")
    return JSONResponse(check_github_release(cfg))


@router.post("/api/updates/apply")
async def admin_apply_update(
    request: Request,
    admin: dict[str, Any] = Depends(require_admin_api),
) -> JSONResponse:
    cfg = request.app.state.cfg
    if not cfg.updates.enabled:
        raise ApiError(403, "UPDATES_DISABLED", "Gli aggiornamenti sono disabilitati in config.toml.")
    request.app.state.logger.info("Admin %s ha avviato l'aggiornamento del server", admin["email"])
    result = apply_git_update(cfg, request.app.state.logger)
    return JSONResponse(result, status_code=200 if result.get("ok") else 400)
