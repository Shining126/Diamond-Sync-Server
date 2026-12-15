"""Portale Utente Web: registrazione pubblica (/register) e Dashboard Utente completa (/portal)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from app import APP_VERSION
from app.avatar import (
    OFFICIAL_AVATAR_PRESETS,
    derive_palette_from_rgb,
    hex_to_rgb,
    normalize_hex,
    normalize_web_upload_to_png,
    parse_rgb,
    render_mesh_avatar_png,
    rgb_to_hex,
)
from app.backup_zip import export_backup_zip, import_backup_zip
from app.config import persist_admin_password_in_toml
from app.database import EmailAlreadyExistsError, RevisionConflictError
from app.errors import ApiError


USER_COOKIE = "diamond_user_session"
ADMIN_COOKIE = "diamond_admin_session"

router = APIRouter(tags=["User Portal"])


def _get_portal_user(request: Request) -> dict[str, Any] | None:
    """Risolve la sessione utente dal cookie portale o, in fallback, dal cookie admin."""
    security = request.app.state.security
    db = request.app.state.db
    for cookie_name in (USER_COOKIE, ADMIN_COOKIE):
        cookie = request.cookies.get(cookie_name)
        payload = security.verify_web_session(cookie)
        if not payload or not payload.get("user_id"):
            continue
        user = db.get_user_by_id(int(payload["user_id"]))
        if user and not user["disabled"]:
            return user
    return None


def require_portal_api(request: Request) -> dict[str, Any]:
    user = _get_portal_user(request)
    if not user:
        raise ApiError(401, "PORTAL_UNAUTHORIZED", "Sessione utente non valida o scaduta.")
    return user


def _set_user_cookie(resp: Response, request: Request, user: dict[str, Any]) -> None:
    cfg = request.app.state.cfg
    cookie_val = request.app.state.security.create_web_session(
        {"user_id": user["id"], "email": user["email"]},
        ttl_hours=24,
    )
    resp.set_cookie(
        key=USER_COOKIE,
        value=cookie_val,
        httponly=True,
        samesite="lax",
        secure=cfg.server.ssl_enabled,
        max_age=24 * 3600,
    )


@router.get("/", response_class=HTMLResponse)
async def home_redirect():
    return RedirectResponse(url="/portal", status_code=302)


# ------------------------------------------------------------------
# Registrazione Pubblica (/register — aperta dal link nell'app Android)
# ------------------------------------------------------------------
@router.get("/register", response_class=HTMLResponse)
async def register_page(request: Request):
    cfg = request.app.state.cfg
    return request.app.state.templates.TemplateResponse(
        request=request,
        name="register.html",
        context={
            "cfg": cfg,
            "version": APP_VERSION,
            "error": None,
            "success": None,
            "form": {},
        },
    )


@router.post("/register", response_class=HTMLResponse)
async def register_submit(
    request: Request,
    email: str = Form(...),
    password: str = Form(...),
    password_confirm: str = Form(...),
    first_name: str = Form(""),
    last_name: str = Form(""),
):
    cfg = request.app.state.cfg
    db = request.app.state.db
    form_data = {"email": email, "first_name": first_name, "last_name": last_name}

    def _render_err(msg: str, status: int = 400):
        return request.app.state.templates.TemplateResponse(
            request=request,
            name="register.html",
            context={
                "cfg": cfg,
                "version": APP_VERSION,
                "error": msg,
                "success": None,
                "form": form_data,
            },
            status_code=status,
        )

    if not cfg.server.allow_public_registration:
        return _render_err(
            "La registrazione pubblica è attualmente disabilitata dall'amministratore.", 403
        )

    norm_email = email.strip().lower()
    if "@" not in norm_email or "." not in norm_email.split("@")[-1]:
        return _render_err("Inserisci un indirizzo e-mail valido.")

    min_len = cfg.security.min_password_length
    if len(password) < min_len:
        return _render_err(f"La password deve essere lunga almeno {min_len} caratteri.")

    if password != password_confirm:
        return _render_err("Le due password non coincidono.")

    try:
        user = db.create_user(
            email=norm_email,
            password=password,
            first_name=first_name,
            last_name=last_name,
            is_admin=False,
            disabled=False,
        )
    except EmailAlreadyExistsError:
        return _render_err("Esiste già un account registrato con questa e-mail.", 409)

    request.app.state.logger.info(
        "Nuovo utente registrato da /register: %s (id=%s)", user["email"], user["id"]
    )
    return request.app.state.templates.TemplateResponse(
        request=request,
        name="register.html",
        context={
            "cfg": cfg,
            "version": APP_VERSION,
            "error": None,
            "success": (
                f"Account creato con successo per {user['email']}! "
                "Ora puoi tornare sull'app NamaStefano (Diamond Stock IA) oppure accedere qui al Portale."
            ),
            "form": {},
        },
        status_code=201,
    )


# ------------------------------------------------------------------
# Dashboard Utente (/portal)
# ------------------------------------------------------------------
@router.get("/portal", response_class=HTMLResponse)
async def portal_page(request: Request, msg: str | None = None, err: str | None = None):
    cfg = request.app.state.cfg
    db = request.app.state.db
    user = _get_portal_user(request)

    context: dict[str, Any] = {
        "cfg": cfg,
        "version": APP_VERSION,
        "user": user,
        "message": msg,
        "error": err,
    }
    if not user:
        return request.app.state.templates.TemplateResponse(
            request=request,
            name="portal_login.html",
            context=context,
        )

    profile = db.build_profile_dict(user)
    stock = db.get_stock(user["id"])
    stock_items = stock["items"]
    snapshots, snap_total = db.list_snapshots(user["id"], limit=50, offset=0)
    context.update(
        {
            "profile": profile,
            "stock": stock,
            "stock_items": stock_items,
            "snapshots": snapshots,
            "snapshots_total": snap_total,
            "total_pieces": sum(int(i.get("quantita", 0)) for i in stock_items),
            "avatar_presets": OFFICIAL_AVATAR_PRESETS,
        }
    )

    return request.app.state.templates.TemplateResponse(
        request=request,
        name="portal.html",
        context=context,
    )


@router.post("/portal/login")
async def portal_login(
    request: Request,
    email: str = Form(...),
    password: str = Form(...),
):
    """Login unificato per utenti normali e amministratori (accetta e-mail oppure username admin)."""
    cfg = request.app.state.cfg
    db = request.app.state.db
    security = request.app.state.security
    logger = request.app.state.logger

    ident = email.strip().lower()
    if cfg.admin.enabled and ident == cfg.admin.username.strip().lower():
        user = db.get_user_by_email(cfg.admin.email)
    else:
        user = db.get_user_by_email(ident)

    if not user or not security.verify_password(password, user["password_hash"]):
        logger.warning("Accesso web fallito per identifier=%s", ident)
        return RedirectResponse(url="/portal?err=Credenziali+non+valide.", status_code=303)
    if user["disabled"]:
        return RedirectResponse(
            url="/portal?err=Account+disabilitato+dall%27amministratore.", status_code=303
        )

    db.touch_last_login(user["id"])

    # Se e un amministratore (e la dashboard admin e attiva), apre entrambe le sessioni e porta a /admin
    if user["is_admin"] and cfg.admin.enabled:
        admin_cookie = security.create_web_session(
            {"user_id": user["id"], "email": user["email"], "is_admin": True},
            ttl_hours=cfg.admin.session_expire_hours,
        )
        logger.info("Accesso Admin unificato riuscito: %s", user["email"])
        resp = RedirectResponse(url="/admin", status_code=303)
        resp.set_cookie(
            key=ADMIN_COOKIE,
            value=admin_cookie,
            httponly=True,
            samesite="lax",
            secure=cfg.server.ssl_enabled,
            max_age=cfg.admin.session_expire_hours * 3600,
        )
        _set_user_cookie(resp, request, user)
        return resp

    resp = RedirectResponse(url="/portal", status_code=303)
    resp.delete_cookie(ADMIN_COOKIE)
    _set_user_cookie(resp, request, user)
    return resp


@router.post("/portal/logout")
@router.get("/portal/logout")
async def portal_logout():
    resp = RedirectResponse(url="/portal", status_code=303)
    resp.delete_cookie(USER_COOKIE)
    resp.delete_cookie(ADMIN_COOKIE)
    return resp


# ------------------------------------------------------------------
# API JSON della Dashboard Utente (/portal/api/*)
# ------------------------------------------------------------------
@router.get("/portal/api/summary")
async def portal_live_summary(
    request: Request,
    user: dict[str, Any] = Depends(require_portal_api),
) -> JSONResponse:
    """Restituisce profilo, stock e snapshot aggiornati in tempo reale per la Dashboard Utente."""
    db = request.app.state.db
    profile = db.build_profile_dict(user)
    has_gemini_key = bool(profile.get("gemini_api_key"))
    # Non invia la chiave in chiaro ad ogni polling (l'utente puo impostarla/rimuoverla dalla scheda Profilo)
    safe_profile = dict(profile)
    safe_profile["gemini_api_key"] = ""
    safe_profile["has_gemini_key"] = has_gemini_key

    stock = db.get_stock(user["id"])
    stock_items = stock["items"]
    snapshots, snap_total = db.list_snapshots(user["id"], limit=50, offset=0)

    return JSONResponse(
        {
            "first_name": profile.get("first_name") or user["email"],
            "active_brand": profile.get("active_brand") or "Google",
            "app_theme": profile.get("app_theme") or "auto",
            "sync_gemini_api_key": bool(profile.get("sync_gemini_api_key")),
            "profile": safe_profile,
            "revision": stock["revision"],
            "stock_items": stock_items,
            "total_pieces": sum(int(i.get("quantita", 0)) for i in stock_items),
            "snapshots": snapshots,
            "snapshots_total": snap_total,
            "is_admin": bool(user.get("is_admin")),
        }
    )


@router.put("/portal/api/profile")
async def portal_update_profile(
    request: Request,
    user: dict[str, Any] = Depends(require_portal_api),
) -> JSONResponse:
    """Aggiorna nome, cognome, e-mail, avatar, brand, tema app e opt-in Gemini API Key."""
    body = await request.json()
    if not isinstance(body, dict):
        raise ApiError(400, "VALIDATION_ERROR", "Payload JSON non valido.")

    if "email" in body:
        new_email = str(body.get("email") or "").strip().lower()
        if "@" not in new_email or "." not in new_email.split("@")[-1]:
            raise ApiError(400, "VALIDATION_ERROR", "Inserisci un indirizzo e-mail valido.")
        body["email"] = new_email

    # Se l'utente non ha scritto una nuova Gemini API Key e tiene sync attivo, preserva quella esistente
    if body.get("sync_gemini_api_key") is True and not str(body.get("gemini_api_key") or "").strip():
        body.pop("gemini_api_key", None)

    db = request.app.state.db
    prev_color = normalize_hex(str(user.get("avatar_color") or "#2563EB"))

    try:
        updated_profile = db.update_user_profile(user["id"], body)
    except EmailAlreadyExistsError as exc:
        raise ApiError(
            409,
            "EMAIL_ALREADY_EXISTS",
            "Questo indirizzo e-mail è già utilizzato da un altro account.",
        ) from exc

    # Se l'utente ha cambiato avatar_color dal form profilo, genera automaticamente il nuovo PNG 256x256
    new_color = normalize_hex(str(updated_profile.get("avatar_color") or prev_color))
    if "avatar_color" in body and new_color != prev_color:
        rgb = hex_to_rgb(new_color)
        palette = derive_palette_from_rgb(rgb)
        png_bytes = render_mesh_avatar_png(palette)
        db.save_user_avatar(
            user["id"],
            png_bytes,
            "image/png",
            avatar_palette=palette,
            avatar_rgb=rgb,
            avatar_color=new_color,
        )
        refreshed_for_prof = db.get_user_by_id(user["id"])
        assert refreshed_for_prof is not None
        updated_profile = db.build_profile_dict(refreshed_for_prof)

    refreshed_user = db.get_user_by_id(user["id"])
    assert refreshed_user is not None

    safe_profile = dict(updated_profile)
    safe_profile["has_gemini_key"] = bool(updated_profile.get("gemini_api_key"))
    safe_profile["gemini_api_key"] = ""

    request.app.state.logger.info(
        "Utente id=%s ha aggiornato il profilo dal Portale (%s)",
        refreshed_user["id"],
        refreshed_user["email"],
    )
    resp = JSONResponse({"ok": True, "profile": safe_profile})
    # Aggiorna i cookie di sessione (utile soprattutto se ha cambiato e-mail o e anche admin)
    _set_user_cookie(resp, request, refreshed_user)
    cfg = request.app.state.cfg
    if refreshed_user["is_admin"] and cfg.admin.enabled:
        admin_cookie = request.app.state.security.create_web_session(
            {"user_id": refreshed_user["id"], "email": refreshed_user["email"], "is_admin": True},
            ttl_hours=cfg.admin.session_expire_hours,
        )
        resp.set_cookie(
            key=ADMIN_COOKIE,
            value=admin_cookie,
            httponly=True,
            samesite="lax",
            secure=cfg.server.ssl_enabled,
            max_age=cfg.admin.session_expire_hours * 3600,
        )
    return resp


@router.post("/portal/api/password")
async def portal_change_password(
    request: Request,
    user: dict[str, Any] = Depends(require_portal_api),
) -> JSONResponse:
    """Permette all'utente autenticato di cambiare la propria password."""
    body = await request.json()
    current_pw = str(body.get("current_password") or "")
    new_pw = str(body.get("new_password") or "")
    confirm_pw = str(body.get("confirm_password") or "")

    security = request.app.state.security
    if not security.verify_password(current_pw, user["password_hash"]):
        raise ApiError(400, "INVALID_PASSWORD", "La password attuale non è corretta.")

    min_len = request.app.state.cfg.security.min_password_length
    if len(new_pw) < min_len:
        raise ApiError(
            400,
            "VALIDATION_ERROR",
            f"La nuova password deve contenere almeno {min_len} caratteri.",
        )
    if new_pw != confirm_pw:
        raise ApiError(400, "VALIDATION_ERROR", "Le due nuove password non coincidono.")

    db = request.app.state.db
    db.admin_update_user(user["id"], password=new_pw, revoke_sessions=True)
    cfg = request.app.state.cfg
    if user["is_admin"] and user["email"].strip().lower() == cfg.admin.email.strip().lower():
        persist_admin_password_in_toml(cfg, new_pw)
    request.app.state.logger.info("Utente %s ha cambiato la password dal Portale", user["email"])
    return JSONResponse({"ok": True})


@router.post("/portal/api/account/delete")
async def portal_delete_own_account(
    request: Request,
    user: dict[str, Any] = Depends(require_portal_api),
) -> JSONResponse:
    """Consente a un utente normale (non admin) di eliminare definitivamente il proprio account."""
    if user["is_admin"]:
        raise ApiError(
            403,
            "ADMIN_CANNOT_SELF_DELETE",
            "Gli account amministratore non possono essere eliminati dal portale utente.",
        )

    body = await request.json()
    password = str(body.get("password") or "")
    if not password or not request.app.state.security.verify_password(password, user["password_hash"]):
        raise ApiError(400, "INVALID_PASSWORD", "Password errata. Inserisci la tua password per confermare.")

    email = user["email"]
    request.app.state.db.delete_user(user["id"])
    request.app.state.logger.warning(
        "Utente %s (id=%s) ha eliminato definitivamente il proprio account dal Portale",
        email,
        user["id"],
    )
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(USER_COOKIE)
    return resp


@router.post("/portal/api/avatar/preset")
async def portal_avatar_preset(
    request: Request,
    user: dict[str, Any] = Depends(require_portal_api),
) -> JSONResponse:
    """Applica uno degli 11 stili mesh-gradient ufficiali, genera il PNG 256x256 e aggiorna SHA-256."""
    body = await request.json()
    try:
        preset_id = int(body.get("preset_id"))
    except (TypeError, ValueError) as exc:
        raise ApiError(400, "VALIDATION_ERROR", "preset_id non valido.") from exc

    preset = next((p for p in OFFICIAL_AVATAR_PRESETS if p["id"] == preset_id), None)
    if not preset:
        raise ApiError(404, "NOT_FOUND", "Preset avatar non trovato.")

    palette = list(preset["palette"])
    mid_hex = palette[1]
    mid_rgb = hex_to_rgb(mid_hex)
    png_bytes = render_mesh_avatar_png(palette)

    res = request.app.state.db.save_user_avatar(
        user["id"],
        png_bytes,
        "image/png",
        avatar_palette=palette,
        avatar_rgb=mid_rgb,
        avatar_color=mid_hex,
    )
    res.update({"avatar_color": mid_hex, "avatar_rgb": mid_rgb, "avatar_palette": palette})
    return JSONResponse(res)


@router.post("/portal/api/avatar/rgb")
async def portal_avatar_rgb(
    request: Request,
    user: dict[str, Any] = Depends(require_portal_api),
) -> JSONResponse:
    """Genera un nuovo PNG 256x256 mesh-gradient a 3 toni dal colore RGB/HEX scelto sul Portale."""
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
        user["id"],
        png_bytes,
        "image/png",
        avatar_palette=palette,
        avatar_rgb=rgb,
        avatar_color=hex_color,
    )
    res.update({"avatar_color": hex_color, "avatar_rgb": rgb, "avatar_palette": palette})
    return JSONResponse(res)


@router.post("/portal/api/avatar/upload")
async def portal_avatar_upload(
    request: Request,
    file: UploadFile = File(...),
    user: dict[str, Any] = Depends(require_portal_api),
) -> JSONResponse:
    """Carica un'immagine personalizzata dal Portale Web (PNG/JPEG/WebP <= 2 MB -> PNG 256x256 full-bleed)."""
    raw = await file.read()
    try:
        png_bytes, avg_rgb, palette = normalize_web_upload_to_png(raw)
    except ValueError as exc:
        raise ApiError(400, "INVALID_IMAGE", str(exc)) from exc

    hex_color = rgb_to_hex(avg_rgb)
    res = request.app.state.db.save_user_avatar(
        user["id"],
        png_bytes,
        "image/png",
        avatar_palette=palette,
        avatar_rgb=avg_rgb,
        avatar_color=hex_color,
    )
    res.update({"avatar_color": hex_color, "avatar_rgb": avg_rgb, "avatar_palette": palette})
    return JSONResponse(res)


@router.post("/portal/api/stock/upsert")
async def portal_stock_upsert(
    request: Request,
    user: dict[str, Any] = Depends(require_portal_api),
) -> JSONResponse:
    """Aggiunge o aggiorna un singolo articolo in stock incrementando atomicamente stock_revision."""
    body = await request.json()
    codice = str(body.get("codice_prodotto") or "").strip()
    if not codice:
        raise ApiError(400, "VALIDATION_ERROR", "Il codice prodotto è obbligatorio.")
    try:
        qty = max(0, int(body.get("quantita", 0)))
    except (TypeError, ValueError) as exc:
        raise ApiError(400, "VALIDATION_ERROR", "La quantità deve essere un numero intero.") from exc

    item = {
        "codice_prodotto": codice,
        "nome_telefono": str(body.get("nome_telefono") or "").strip(),
        "memoria": str(body.get("memoria") or "").strip(),
        "colore": str(body.get("colore") or "").strip(),
        "quantita": qty,
    }
    db = request.app.state.db
    try:
        new_rev = db.apply_stock_diff(user["id"], upsert_items=[item], delete_items=[], base_revision=None)
    except RevisionConflictError as exc:
        raise ApiError(409, "REVISION_CONFLICT", "Conflitto di revisione.", {"current_revision": exc.current_revision}) from exc
    return JSONResponse({"ok": True, "revision": new_rev})


@router.post("/portal/api/stock/delete")
async def portal_stock_delete(
    request: Request,
    user: dict[str, Any] = Depends(require_portal_api),
) -> JSONResponse:
    """Rimuove un articolo dallo stock incrementando atomicamente stock_revision."""
    body = await request.json()
    codice = str(body.get("codice_prodotto") or "").strip()
    if not codice:
        raise ApiError(400, "VALIDATION_ERROR", "Codice prodotto mancante.")
    delete_item = {
        "codice_prodotto": codice,
        "memoria": str(body.get("memoria") or "").strip(),
        "colore": str(body.get("colore") or "").strip(),
    }
    db = request.app.state.db
    new_rev = db.apply_stock_diff(user["id"], upsert_items=[], delete_items=[delete_item], base_revision=None)
    return JSONResponse({"ok": True, "revision": new_rev})


@router.get("/portal/api/snapshots/{snap_uuid}")
async def portal_snapshot_detail(
    snap_uuid: str,
    request: Request,
    user: dict[str, Any] = Depends(require_portal_api),
) -> JSONResponse:
    snap = request.app.state.db.get_snapshot(user["id"], snap_uuid)
    if not snap:
        raise ApiError(404, "NOT_FOUND", "Snapshot non trovato.")
    return JSONResponse(snap)


@router.delete("/portal/api/snapshots/{snap_uuid}")
async def portal_snapshot_delete(
    snap_uuid: str,
    request: Request,
    user: dict[str, Any] = Depends(require_portal_api),
) -> JSONResponse:
    deleted = request.app.state.db.delete_snapshot(user["id"], snap_uuid)
    if not deleted:
        raise ApiError(404, "NOT_FOUND", "Snapshot non trovato.")
    return JSONResponse({"ok": True})


# ------------------------------------------------------------------
# Export / Import Backup .zip
# ------------------------------------------------------------------
@router.get("/portal/backup.zip")
async def portal_export_zip(request: Request) -> Response:
    user = _get_portal_user(request)
    if not user:
        return RedirectResponse(url="/portal", status_code=303)
    db = request.app.state.db
    profile = db.build_profile_dict(user)
    stock = db.get_stock(user["id"])
    zip_bytes, filename = export_backup_zip(profile, stock["items"])
    return Response(
        content=zip_bytes,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post("/portal/backup/import")
async def portal_import_zip(request: Request, file: UploadFile = File(...)):
    user = _get_portal_user(request)
    if not user:
        return RedirectResponse(url="/portal", status_code=303)

    cfg = request.app.state.cfg
    max_bytes = cfg.server.max_upload_mb * 1024 * 1024
    raw = await file.read()
    if len(raw) > max_bytes:
        return RedirectResponse(
            url=f"/portal?err=File+troppo+grande+(max+{cfg.server.max_upload_mb}+MB).#backup",
            status_code=303,
        )

    try:
        profile_patch, items = import_backup_zip(raw)
    except Exception:
        return RedirectResponse(
            url="/portal?err=Archivio+.zip+non+valido+o+corrotto.#backup", status_code=303
        )

    db = request.app.state.db
    if profile_patch:
        profile_patch.pop("email", None)
        db.update_user_profile(user["id"], profile_patch)
    if items is not None:
        db.replace_stock(user["id"], items, base_revision=None)

    request.app.state.logger.info(
        "Utente %s ha importato un backup .zip dal portale (articoli=%s)",
        user["email"],
        len(items) if items is not None else "invariati",
    )
    return RedirectResponse(
        url="/portal?msg=Backup+.zip+importato+e+sincronizzato+con+successo!#backup",
        status_code=303,
    )
