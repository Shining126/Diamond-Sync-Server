"""Suite di test automatici per Diamond Sync Server v2.0.0."""

from __future__ import annotations

import io
import json
import sqlite3
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import load_config
from app.main import create_app


def _make_cfg(
    tmp_path: Path,
    *,
    mode: str = "debug",
    logging_enabled: bool = True,
    rate_limit_enabled: bool = False,
    login_rate_limit: int = 15,
):
    cfg = load_config(config_path=tmp_path / "nonexistent_test_config.toml")
    cfg.server.mode = mode
    cfg.database.path = str(tmp_path / "test_diamond.db")
    cfg.database.backup_dir = str(tmp_path / "backups")
    cfg.logging.enabled = logging_enabled
    cfg.logging.log_to_console = False
    cfg.logging.log_to_file = True
    cfg.logging.log_file = str(tmp_path / "logs" / "server.log")
    cfg.security.rate_limit_enabled = rate_limit_enabled
    cfg.security.login_rate_limit_requests = login_rate_limit
    cfg.admin.password = "FixedTestAdmin#999!"
    return cfg


def test_health_and_debug_vs_production_modes(tmp_path: Path):
    # Modalita DEBUG: /docs attivo, env=debug, log DEBUG scritto
    cfg_dbg = _make_cfg(tmp_path / "dbg", mode="debug", logging_enabled=True)
    app_dbg = create_app(cfg_dbg)
    with TestClient(app_dbg) as client:
        r = client.get("/api/v1/health")
        assert r.status_code == 200
        assert r.json() == {"status": "ok", "version": "1.0.2", "env": "debug"}
        assert "charset=utf-8" in r.headers["content-type"].lower()
        assert client.get("/docs").status_code == 200

    log_file = cfg_dbg.log_file_path
    assert log_file.exists()
    assert "Logging inizializzato | mode=debug | level=DEBUG" in log_file.read_text(encoding="utf-8")

    # Modalita PRODUCTION: /docs disabilitato (404), env=production
    cfg_prod = _make_cfg(tmp_path / "prod", mode="production", logging_enabled=False)
    app_prod = create_app(cfg_prod)
    with TestClient(app_prod) as client:
        r = client.get("/api/v1/health")
        assert r.status_code == 200
        assert r.json() == {"status": "ok", "version": "1.0.2", "env": "production"}
        assert client.get("/docs").status_code == 404
    assert not cfg_prod.log_file_path.exists()


def test_full_android_sync_flow_and_encryption(tmp_path: Path):
    cfg = _make_cfg(tmp_path, mode="debug", logging_enabled=True)
    app = create_app(cfg)

    with TestClient(app) as client:
        # 1. Registrazione pubblica da /register
        reg = client.post(
            "/register",
            data={
                "first_name": "Mario",
                "last_name": "Rossi",
                "email": "Mario@Esempio.IT",
                "password": "PasswordSicura123!",
                "password_confirm": "PasswordSicura123!",
            },
        )
        assert reg.status_code == 201

        # 2. Login errato -> 401 INVALID_CREDENTIALS
        bad = client.post(
            "/api/v1/auth/login",
            json={"email": "mario@esempio.it", "password": "wrong"},
        )
        assert bad.status_code == 401
        assert bad.json()["error"]["code"] == "INVALID_CREDENTIALS"

        # 3. Login valido (email case-insensitive)
        login = client.post(
            "/api/v1/auth/login",
            json={"email": "MARIO@esempio.it", "password": "PasswordSicura123!"},
        )
        assert login.status_code == 200
        data = login.json()
        token = data["token"]
        assert isinstance(data["expires_at"], int)
        assert data["expires_at"] > 1_700_000_000_000  # millisecondi UTC!
        assert data["user"]["email"] == "mario@esempio.it"
        assert data["user"]["first_name"] == "Mario"
        assert data["user"]["sync_gemini_api_key"] is False
        assert data["user"]["gemini_api_key"] == ""

        headers = {"Authorization": f"Bearer {token}"}

        # 4. PUT /api/v1/profile con opt-in Gemini API Key -> cifrata a riposo nel DB
        secret_key = "AIzaSySuperSecretGeminiKey98765"
        put_prof = client.put(
            "/api/v1/profile",
            headers=headers,
            json={
                "first_name": "Mario",
                "last_name": "Bianchi",
                "email": "mario@esempio.it",
                "active_brand": "Samsung",
                "custom_brands": ["Apple", "Nothing"],
                "app_theme": "dark_custom",
                "custom_accent_color": "#10B981",
                "sync_gemini_api_key": True,
                "gemini_api_key": secret_key,
                "conf_snapshot": f"app_theme=dark_custom\ngemini_api_key={secret_key}\n",
            },
        )
        assert put_prof.status_code == 200
        assert put_prof.json()["gemini_api_key"] == secret_key
        assert put_prof.json()["custom_brands"] == ["Apple", "Nothing"]

        # Verifica che la chiave NON sia in chiaro nel DB e NON sia in chiaro nei log debug!
        conn = sqlite3.connect(cfg.db_file)
        enc_val = conn.execute(
            "SELECT gemini_api_key_enc FROM users WHERE email = 'mario@esempio.it'"
        ).fetchone()[0]
        conn.close()
        assert enc_val is not None and secret_key not in enc_val
        assert secret_key not in cfg.log_file_path.read_text(encoding="utf-8")

        # 5. Disattivazione opt-in Gemini API Key -> server azzera la chiave salvata
        wipe = client.put(
            "/api/v1/profile",
            headers=headers,
            json={
                "sync_gemini_api_key": False,
                "gemini_api_key": "",
            },
        )
        assert wipe.status_code == 200
        assert wipe.json()["sync_gemini_api_key"] is False
        assert wipe.json()["gemini_api_key"] == ""

        conn = sqlite3.connect(cfg.db_file)
        enc_after = conn.execute(
            "SELECT gemini_api_key_enc FROM users WHERE email = 'mario@esempio.it'"
        ).fetchone()[0]
        conn.close()
        assert enc_after is None

        # 6. Stock Sync: stato iniziale rev 0 -> PUT -> 409 conflict -> POST + X-HTTP-Method-Override: PATCH
        st0 = client.get("/api/v1/sync/status", headers=headers)
        assert st0.status_code == 200
        assert st0.json()["revision"] == 0
        assert st0.json()["item_count"] == 0

        put_st = client.put(
            "/api/v1/stock",
            headers=headers,
            json={
                "items": [
                    {
                        "codice_prodotto": "GGOPIXEL10PRO256",
                        "nome_telefono": "Google Pixel 10 Pro",
                        "memoria": "256GB",
                        "colore": "Obsidian",
                        "quantita": 4,
                    },
                    {
                        # duplicato logico (case/spazi) -> deduplicato!
                        "codice_prodotto": " ggopixel10pro256 ",
                        "nome_telefono": "Google Pixel 10 Pro",
                        "memoria": "256gb",
                        "colore": "obsidian",
                        "quantita": 6,
                    },
                ]
            },
        )
        assert put_st.status_code == 200
        assert put_st.json() == {"revision": 1}

        got_stock = client.get("/api/v1/stock", headers=headers).json()
        assert got_stock["revision"] == 1
        assert len(got_stock["items"]) == 1
        assert got_stock["items"][0]["quantita"] == 6

        # Conflitto ottimistico su PUT con base_revision errata
        conflict = client.put(
            "/api/v1/stock",
            headers=headers,
            json={"base_revision": 0, "items": []},
        )
        assert conflict.status_code == 409
        err = conflict.json()["error"]
        assert err["code"] == "REVISION_CONFLICT"
        assert err["current_revision"] == 1

        # Diff via POST + X-HTTP-Method-Override: PATCH (come Android HttpURLConnection)
        diff = client.post(
            "/api/v1/stock/diff",
            headers={**headers, "X-HTTP-Method-Override": "PATCH"},
            json={
                "base_revision": 1,
                "upsert": [
                    {
                        "codice_prodotto": "SAMS26U512",
                        "nome_telefono": "Galaxy S26 Ultra",
                        "memoria": "512GB",
                        "colore": "Titanium",
                        "quantita": 3,
                    }
                ],
                "delete": [
                    {
                        "codice_prodotto": "ggopixel10pro256",
                        "memoria": "256GB",
                        "colore": "OBSIDIAN",
                    }
                ],
            },
        )
        assert diff.status_code == 200
        assert diff.json() == {"revision": 2}

        got_after_diff = client.get("/api/v1/stock", headers=headers).json()
        assert got_after_diff["revision"] == 2
        assert len(got_after_diff["items"]) == 1
        assert got_after_diff["items"][0]["codice_prodotto"] == "SAMS26U512"

        # 7. Snapshot storici CRUD
        snap_items = json.dumps(got_after_diff["items"])
        snap_create = client.post(
            "/api/v1/snapshots",
            headers=headers,
            json={
                "created_at": 1797330000000,
                "label": "Pre-analisi AI",
                "brand": "Samsung",
                "source_file": "foto.jpg",
                "items_json": snap_items,
            },
        )
        assert snap_create.status_code == 201
        snap_uuid = snap_create.json()["uuid"]
        assert snap_create.json()["item_count"] == 1
        assert snap_create.json()["total_pieces"] == 3

        snap_list = client.get("/api/v1/snapshots?limit=50&offset=0", headers=headers)
        assert snap_list.status_code == 200
        assert snap_list.json()["total"] == 1

        snap_detail = client.get(f"/api/v1/snapshots/{snap_uuid}", headers=headers)
        assert snap_detail.status_code == 200
        assert snap_detail.json()["items_json"] == snap_items

        snap_del = client.delete(f"/api/v1/snapshots/{snap_uuid}", headers=headers)
        assert snap_del.status_code == 200
        assert client.get(f"/api/v1/snapshots/{snap_uuid}", headers=headers).status_code == 404

        # 8. Refresh + Logout + Revoca Token
        ref = client.post("/api/v1/auth/refresh", headers=headers, json={})
        assert ref.status_code == 200
        assert ref.json()["expires_at"] > 1_700_000_000_000

        out = client.post("/api/v1/auth/logout", headers=headers, json={})
        assert out.status_code == 200
        assert out.json() == {"ok": True}

        after_logout = client.get("/api/v1/profile", headers=headers)
        assert after_logout.status_code == 401
        assert after_logout.json()["error"]["code"] == "TOKEN_REVOKED"


def test_admin_crud_metrics_disable_and_backup_zip(tmp_path: Path):
    cfg = _make_cfg(tmp_path, mode="debug", logging_enabled=True)
    app = create_app(cfg)

    with TestClient(app) as client:
        # Verifica asset icona SVG, selettore temi e assenza pulsante pubblico "Admin"
        login_html = client.get("/portal")
        assert login_html.status_code == 200
        assert "/static/app-icon.svg" in login_html.text
        assert "inferno-snow" in login_html.text
        assert "woodland-pulse" in login_html.text
        assert 'href="/admin"' not in login_html.text
        assert 'href="/admin"' not in client.get("/register").text
        assert client.get("/static/app-icon.svg").status_code == 200
        # /admin/login reindirizza al login unificato /portal
        assert client.get("/admin/login", follow_redirects=False).status_code == 303
        assert client.get("/admin/login", follow_redirects=False).headers["location"] == "/portal"

        # Accesso non autenticato -> 401
        assert client.get("/admin/api/metrics").status_code == 401

        # Login unificato da /portal/login con username fisso admin -> reindirizza a /admin
        adm_login = client.post(
            "/portal/login",
            data={"email": "admin", "password": "FixedTestAdmin#999!"},
            follow_redirects=False,
        )
        assert adm_login.status_code == 303
        assert adm_login.headers["location"] == "/admin"

        # Metriche carico server e dati occupati
        metrics = client.get("/admin/api/metrics")
        assert metrics.status_code == 200
        m = metrics.json()
        assert m["users"]["total_users"] == 1  # admin predefinito
        assert m["load"]["cpu_cores"] >= 1
        assert m["storage"]["db_bytes"] > 0
        assert m["storage"]["disk_total_bytes"] > 0

        # CREATE utente via Admin CRUD
        created = client.post(
            "/admin/api/users",
            json={
                "email": "luigi@esempio.it",
                "password": "Password123!",
                "first_name": "Luigi",
                "last_name": "Verdi",
                "is_admin": False,
                "disabled": False,
            },
        )
        assert created.status_code == 201
        uid = created.json()["id"]

        # Login API di Luigi e upload stock
        l_login = client.post(
            "/api/v1/auth/login",
            json={"email": "luigi@esempio.it", "password": "Password123!"},
        )
        assert l_login.status_code == 200
        l_headers = {"Authorization": f"Bearer {l_login.json()['token']}"}
        client.put(
            "/api/v1/stock",
            headers=l_headers,
            json={
                "items": [
                    {
                        "codice_prodotto": "MOTEDGE60",
                        "nome_telefono": "Motorola Edge 60",
                        "memoria": "256GB",
                        "colore": "Blu",
                        "quantita": 5,
                    }
                ]
            },
        )

        # READ lista utenti con statistiche spazio + dettaglio + export .zip
        users_res = client.get("/admin/api/users?search=luigi")
        assert users_res.status_code == 200
        u_row = users_res.json()["users"][0]
        assert u_row["stock_count"] == 1
        assert u_row["total_bytes"] > 0

        zip_res = client.get(f"/admin/api/users/{uid}/backup.zip")
        assert zip_res.status_code == 200
        with zipfile.ZipFile(io.BytesIO(zip_res.content), "r") as zf:
            assert set(zf.namelist()) == {"config.conf", "stock.xlsx"}

        # UPDATE: Disabilita utente -> API restituisce subito 403 ACCOUNT_DISABLED (o 401/403)
        upd = client.put(f"/admin/api/users/{uid}", json={"disabled": True})
        assert upd.status_code == 200

        login_disabled = client.post(
            "/api/v1/auth/login",
            json={"email": "luigi@esempio.it", "password": "Password123!"},
        )
        assert login_disabled.status_code == 403
        assert login_disabled.json()["error"]["code"] == "ACCOUNT_DISABLED"

        # Logs e Config endpoint admin
        assert client.get("/admin/api/logs").status_code == 200
        assert client.get("/admin/api/config").status_code == 200

        # DELETE utente via Admin CRUD
        deleted = client.delete(f"/admin/api/users/{uid}")
        assert deleted.status_code == 200
        assert client.get(f"/admin/api/users/{uid}").status_code == 404


def test_rate_limiting_returns_429(tmp_path: Path):
    cfg = _make_cfg(tmp_path, mode="production", logging_enabled=False, rate_limit_enabled=True, login_rate_limit=3)
    app = create_app(cfg)

    with TestClient(app) as client:
        for _ in range(3):
            r = client.post("/api/v1/auth/login", json={"email": "x@y.it", "password": "bad"})
            assert r.status_code == 401
        r4 = client.post("/api/v1/auth/login", json={"email": "x@y.it", "password": "bad"})
        assert r4.status_code == 429
        assert r4.json()["error"]["code"] == "RATE_LIMITED"


def test_user_portal_register_login_and_zip_roundtrip(tmp_path: Path):
    cfg = _make_cfg(tmp_path, mode="debug", logging_enabled=False)
    app = create_app(cfg)

    with TestClient(app) as client:
        # GET /portal da sloggato deve mostrare la schermata di login senza errori 500
        logged_out = client.get("/portal")
        assert logged_out.status_code == 200
        assert "Accedi al Portale" in logged_out.text

        reg = client.post(
            "/register",
            data={
                "first_name": "Giulia",
                "last_name": "Neri",
                "email": "giulia@esempio.it",
                "password": "Password123!",
                "password_confirm": "Password123!",
            },
        )
        assert reg.status_code == 201

        login = client.post(
            "/portal/login",
            data={"email": "giulia@esempio.it", "password": "Password123!"},
            follow_redirects=True,
        )
        assert login.status_code == 200
        assert 'id="user-sidebar"' in login.text
        assert 'id="stock-search"' in login.text
        assert 'id="u-profile-form"' in login.text
        assert '<span id="p-first-name">Giulia</span>' in login.text
        assert "no-store" in login.headers.get("cache-control", "")

        # Endpoint live /portal/api/summary + favicon
        summary = client.get("/portal/api/summary")
        assert summary.status_code == 200
        assert summary.json()["revision"] == 0
        assert summary.json()["stock_items"] == []
        assert client.get("/favicon.ico", follow_redirects=False).status_code == 302

        # Modifica nome, cognome ed e-mail dalla Dashboard Utente
        upd_prof = client.put(
            "/portal/api/profile",
            json={
                "first_name": "Giulia Elena",
                "last_name": "Bianchi",
                "email": "giulia.bianchi@esempio.it",
                "active_brand": "Samsung",
                "avatar_color": "#10B981",
            },
        )
        assert upd_prof.status_code == 200
        assert upd_prof.json()["profile"]["email"] == "giulia.bianchi@esempio.it"
        assert upd_prof.json()["profile"]["first_name"] == "Giulia Elena"

        # Aggiungi + elimina articolo dallo stock della Dashboard Utente
        add_st = client.post(
            "/portal/api/stock/upsert",
            json={
                "codice_prodotto": "PIX10A",
                "nome_telefono": "Google Pixel 10A",
                "memoria": "128GB",
                "colore": "Obsidian",
                "quantita": 4,
            },
        )
        assert add_st.status_code == 200
        assert add_st.json()["revision"] == 1
        assert len(client.get("/portal/api/summary").json()["stock_items"]) == 1

        del_st = client.post(
            "/portal/api/stock/delete",
            json={"codice_prodotto": "PIX10A", "memoria": "128GB", "colore": "Obsidian"},
        )
        assert del_st.status_code == 200
        assert del_st.json()["revision"] == 2
        assert client.get("/portal/api/summary").json()["stock_items"] == []

        # Cambio password dalla Dashboard Utente
        bad_pw = client.post(
            "/portal/api/password",
            json={
                "current_password": "wrong",
                "new_password": "NuovaPassword456!",
                "confirm_password": "NuovaPassword456!",
            },
        )
        assert bad_pw.status_code == 400
        ok_pw = client.post(
            "/portal/api/password",
            json={
                "current_password": "Password123!",
                "new_password": "NuovaPassword456!",
                "confirm_password": "NuovaPassword456!",
            },
        )
        assert ok_pw.status_code == 200

        # Verifica login API con nuova e-mail e nuova password
        api_login = client.post(
            "/api/v1/auth/login",
            json={"email": "giulia.bianchi@esempio.it", "password": "NuovaPassword456!"},
        )
        assert api_login.status_code == 200

        # Export .zip e re-import sul portale
        z = client.get("/portal/backup.zip")
        assert z.status_code == 200
        imp = client.post(
            "/portal/backup/import",
            files={"file": ("backup.zip", z.content, "application/zip")},
            follow_redirects=True,
        )
        assert imp.status_code == 200
        assert "Backup .zip importato" in imp.text

        # Eliminazione account lato utente: password errata -> 400, corretta -> 200 + account rimosso
        bad_del = client.post("/portal/api/account/delete", json={"password": "wrong"})
        assert bad_del.status_code == 400
        ok_del = client.post("/portal/api/account/delete", json={"password": "NuovaPassword456!"})
        assert ok_del.status_code == 200
        assert (
            client.post(
                "/api/v1/auth/login",
                json={"email": "giulia.bianchi@esempio.it", "password": "NuovaPassword456!"},
            ).status_code
            == 401
        )

        # Logout dal portale -> torna pulito alla schermata login (200)
        lo = client.post("/portal/logout", follow_redirects=True)
        assert lo.status_code == 200
        assert "Accedi al Portale" in lo.text

        # Un admin non puo eliminarsi dal portale utente (403)
        client.post(
            "/portal/login",
            data={"email": cfg.admin.email, "password": "FixedTestAdmin#999!"},
        )
        adm_self_del = client.post(
            "/portal/api/account/delete",
            json={"password": "FixedTestAdmin#999!"},
        )
        assert adm_self_del.status_code == 403
        assert adm_self_del.json()["error"]["code"] == "ADMIN_CANNOT_SELF_DELETE"


def test_admin_sidebar_and_snapshot_items_alias(tmp_path: Path):
    cfg = _make_cfg(tmp_path, mode="debug", logging_enabled=True)
    app = create_app(cfg)

    with TestClient(app) as client:
        # Login admin via login unificato e controllo sidebar + viste dedicate + cambio password admin
        client.post(
            "/portal/login",
            data={"email": "admin", "password": "FixedTestAdmin#999!"},
        )
        dash = client.get("/admin")
        assert dash.status_code == 200
        assert 'id="admin-sidebar"' in dash.text
        assert 'id="view-overview"' in dash.text
        assert 'id="view-users"' in dash.text
        assert 'id="view-logs"' in dash.text
        assert 'id="view-config"' in dash.text
        assert 'id="view-account"' in dash.text

        # Cambio password admin
        bad_apw = client.post(
            "/admin/api/password",
            json={
                "current_password": "wrong",
                "new_password": "NewAdminPass#2026!",
                "confirm_password": "NewAdminPass#2026!",
            },
        )
        assert bad_apw.status_code == 400
        ok_apw = client.post(
            "/admin/api/password",
            json={
                "current_password": "FixedTestAdmin#999!",
                "new_password": "NewAdminPass#2026!",
                "confirm_password": "NewAdminPass#2026!",
            },
        )
        assert ok_apw.status_code == 200

        # Snapshot con alias "items" e uuid idempotente (login con nuova password admin!)
        tok = client.post(
            "/api/v1/auth/login",
            json={"email": cfg.admin.email, "password": "NewAdminPass#2026!"},
        ).json()["token"]
        headers = {"Authorization": f"Bearer {tok}"}

        s1 = client.post(
            "/api/v1/snapshots",
            headers=headers,
            json={
                "uuid": "snap-fixed-001",
                "label": "Test Alias",
                "items": [{"codice_prodotto": "P1", "quantita": 2}],
            },
        )
        assert s1.status_code == 201
        assert s1.json()["uuid"] == "snap-fixed-001"
        assert s1.json()["total_pieces"] == 2

        # Re-invio stesso uuid -> aggiorna senza errori
        s2 = client.post(
            "/api/v1/snapshots",
            headers=headers,
            json={
                "uuid": "snap-fixed-001",
                "label": "Test Alias Aggiornato",
                "items": [{"codice_prodotto": "P1", "quantita": 5}],
            },
        )
        assert s2.status_code == 201
        assert s2.json()["total_pieces"] == 5


def test_api_v1_auth_register_endpoint(tmp_path: Path):
    cfg = _make_cfg(tmp_path, mode="debug", logging_enabled=False)
    app = create_app(cfg)

    with TestClient(app) as client:
        # Password troppo corta -> 400
        short_pw = client.post(
            "/api/v1/auth/register",
            json={
                "email": "nuovo@live.it",
                "password": "123",
                "first_name": "Mario",
                "last_name": "Rossi",
            },
        )
        assert short_pw.status_code == 400
        assert short_pw.json()["error"]["code"] == "VALIDATION_ERROR"

        # Registrazione valida -> 201 con token JWT, expires_at in ms e user
        ok = client.post(
            "/api/v1/auth/register",
            json={
                "email": "Mario@Live.IT",
                "password": "PasswordSicura123!",
                "first_name": "Mario",
                "last_name": "Rossi",
            },
        )
        assert ok.status_code == 201
        body = ok.json()
        assert body["ok"] is True
        assert body["token"]
        assert body["expires_at"] > 1_700_000_000_000
        assert body["user"]["email"] == "mario@live.it"
        assert body["user"]["first_name"] == "Mario"

        # Il token restituito funziona subito su GET /api/v1/profile
        prof = client.get(
            "/api/v1/profile",
            headers={"Authorization": f"Bearer {body['token']}"},
        )
        assert prof.status_code == 200
        assert prof.json()["email"] == "mario@live.it"

        # Email duplicata -> 409 EMAIL_ALREADY_EXISTS
        dup = client.post(
            "/api/v1/auth/register",
            json={
                "email": "mario@live.it",
                "password": "PasswordSicura123!",
            },
        )
        assert dup.status_code == 409
        assert dup.json()["error"]["code"] == "EMAIL_ALREADY_EXISTS"


def test_avatar_sync_upload_etag_304_presets_and_rgb(tmp_path: Path):
    import hashlib
    from PIL import Image
    from app.avatar import render_mesh_avatar_png

    cfg = _make_cfg(tmp_path, mode="debug", logging_enabled=True)
    app = create_app(cfg)

    with TestClient(app) as client:
        # 1. Registra utente via API
        reg = client.post(
            "/api/v1/auth/register",
            json={
                "email": "avatar@esempio.it",
                "password": "PasswordSicura123!",
                "first_name": "Elena",
                "last_name": "Rossi",
            },
        )
        assert reg.status_code == 201
        token = reg.json()["token"]
        headers = {"Authorization": f"Bearer {token}"}

        # 2. Caso 4: nessun avatar -> 404 AVATAR_NOT_FOUND
        r404 = client.get("/api/v1/profile/avatar", headers=headers)
        assert r404.status_code == 404
        assert r404.json()["error"]["code"] == "AVATAR_NOT_FOUND"

        # 3. Upload invalido (magic bytes errati) -> 400 INVALID_IMAGE
        rbad = client.put(
            "/api/v1/profile/avatar",
            headers={**headers, "Content-Type": "image/png"},
            content=b"not-a-real-image",
        )
        assert rbad.status_code == 400
        assert rbad.json()["error"]["code"] == "INVALID_IMAGE"

        # 4. Upload PNG valido + X-Avatar-Seed + X-Avatar-Colors
        png_bytes = render_mesh_avatar_png(["#2E0854", "#800080", "#DA70D6"])
        expected_sha = hashlib.sha256(png_bytes).hexdigest()

        up = client.put(
            "/api/v1/profile/avatar",
            headers={
                **headers,
                "Content-Type": "image/png",
                "X-Avatar-Seed": "-482910384712938412",
                "X-Avatar-Colors": "#2E0854,#800080,#DA70D6",
            },
            content=png_bytes,
        )
        assert up.status_code == 200
        up_json = up.json()
        assert up_json["ok"] is True
        assert up_json["avatar_hash"] == expected_sha
        assert up_json["size_bytes"] == len(png_bytes)
        assert up_json["avatar_updated_at"] > 1_700_000_000_000

        # 5. GET /api/v1/profile espone tutti i metadati avatar
        prof = client.get("/api/v1/profile", headers=headers).json()
        assert prof["avatar_seed"] == -482910384712938412
        assert prof["avatar_color"] == "#800080"
        assert prof["avatar_rgb"] == [128, 0, 128]
        assert prof["avatar_palette"] == ["#2E0854", "#800080", "#DA70D6"]
        assert prof["avatar_hash"] == expected_sha
        assert prof["avatar_updated_at"] == up_json["avatar_updated_at"]

        # 6. GET /api/v1/profile/avatar restituisce byte esatti + ETag + X-Avatar-Updated-At
        dl = client.get("/api/v1/profile/avatar", headers=headers)
        assert dl.status_code == 200
        assert dl.content == png_bytes
        assert dl.headers["etag"] == f'"{expected_sha}"'
        assert dl.headers["x-avatar-updated-at"] == str(up_json["avatar_updated_at"])

        # 7. Caching: If-None-Match -> 304 Not Modified (0 byte)
        r304 = client.get(
            "/api/v1/profile/avatar",
            headers={**headers, "If-None-Match": f'"{expected_sha}"'},
        )
        assert r304.status_code == 304
        assert r304.content == b""

        # 8. Portale Web: preset ufficiale #1 (Neon Lime Pulse) + RGB custom + upload immagine
        client.post(
            "/portal/login",
            data={"email": "avatar@esempio.it", "password": "PasswordSicura123!"},
        )
        preset_res = client.post("/portal/api/avatar/preset", json={"preset_id": 1})
        assert preset_res.status_code == 200
        pj = preset_res.json()
        assert pj["avatar_rgb"] == [0, 128, 0]
        assert pj["avatar_palette"] == ["#002200", "#008000", "#39FF14"]
        assert pj["avatar_hash"] != expected_sha

        # Accesso <img> dal browser tramite cookie di sessione Portale
        web_img = client.get(f"/api/v1/profile/avatar?v={pj['avatar_hash']}")
        assert web_img.status_code == 200
        with Image.open(io.BytesIO(web_img.content)) as im:
            assert im.size == (256, 256)

        rgb_res = client.post("/portal/api/avatar/rgb", json={"rgb": [226, 114, 91]})
        assert rgb_res.status_code == 200
        assert rgb_res.json()["avatar_color"] == "#E2725B"
        assert rgb_res.json()["avatar_rgb"] == [226, 114, 91]

        upload_res = client.post(
            "/portal/api/avatar/upload",
            files={"file": ("custom.png", png_bytes, "image/png")},
        )
        assert upload_res.status_code == 200
        assert upload_res.json()["ok"] is True

        # 9. Admin Dashboard puo servire l'avatar dell'utente
        client.post(
            "/portal/login",
            data={"email": "admin", "password": "FixedTestAdmin#999!"},
        )
        users_list = client.get("/admin/api/users?search=avatar").json()["users"]
        uid = users_list[0]["id"]
        assert users_list[0]["avatar_hash"]
        adm_av = client.get(f"/admin/api/users/{uid}/avatar")
        assert adm_av.status_code == 200
        assert adm_av.headers["content-type"] == "image/png"


def test_updater_semver_and_headless_update_token(tmp_path: Path, monkeypatch):
    from app import updater

    assert updater.is_newer_version("v1.0.1", "1.0.0") is True
    assert updater.is_newer_version("1.0.0", "1.0.0") is False
    assert updater.is_newer_version("v0.9.9", "1.0.0") is False
    assert updater.is_newer_version("v1.10.0", "1.2.0") is True
    assert updater.is_newer_version("1.0.0", "1.0.0", latest_build=2, current_build=1) is True
    assert updater.is_newer_version("1.0.0", "1.0.0", latest_build=1, current_build=1) is False

    # Mock della chiamata GitHub per evitare dipendenza dalla rete nei test
    fake_release = {
        "ok": True,
        "current_version": "1.0.0",
        "latest_version": "1.1.0",
        "update_available": True,
        "install_mode": "git",
        "can_self_update": True,
        "assets": [],
    }
    monkeypatch.setattr("app.routers.api_v1.check_github_release", lambda _cfg: fake_release)
    monkeypatch.setattr("app.routers.admin_web.check_github_release", lambda _cfg: fake_release)

    cfg = _make_cfg(tmp_path, mode="production", logging_enabled=False)
    cfg.admin.enabled = False
    cfg.updates.update_token = "super-secret-update-token-42"
    app = create_app(cfg)

    with TestClient(app) as client:
        # Senza token -> 401
        assert client.get("/api/v1/system/update/check").status_code == 401
        # Token errato -> 401
        assert (
            client.get(
                "/api/v1/system/update/check",
                headers={"Authorization": "Bearer wrong"},
            ).status_code
            == 401
        )
        # Token corretto (anche con admin.enabled = false!) -> 200
        ok = client.get(
            "/api/v1/system/update/check",
            headers={"Authorization": "Bearer super-secret-update-token-42"},
        )
        assert ok.status_code == 200
        assert ok.json()["update_available"] is True
        assert ok.json()["latest_version"] == "1.1.0"


def test_production_mode_metrics_logs_and_portal_summary(tmp_path: Path):
    """Regressione: in mode='production' con logging attivo, /admin/api/metrics, /logs e /portal/api/summary devono rispondere 200."""
    cfg = _make_cfg(tmp_path, mode="production", logging_enabled=True)
    app = create_app(cfg)

    with TestClient(app) as client:
        r_login = client.post(
            "/portal/login",
            data={"email": "admin", "password": "FixedTestAdmin#999!"},
            follow_redirects=False,
        )
        assert r_login.status_code == 303
        assert r_login.headers["location"] == "/admin"

        m = client.get("/admin/api/metrics")
        assert m.status_code == 200
        assert m.json()["server"]["mode"] == "production"
        assert m.json()["users"]["total_users"] == 1

        lg = client.get("/admin/api/logs")
        assert lg.status_code == 200
        assert "lines" in lg.json()

        ps = client.get("/portal/api/summary")
        assert ps.status_code == 200
        assert ps.json()["revision"] == 0


def test_admin_profile_avatar_studio(tmp_path: Path):
    """Verifica personalizzazione immagine profilo Admin (preset, RGB, upload, sync API v1)."""
    from PIL import Image

    cfg = _make_cfg(tmp_path, mode="debug", logging_enabled=False)
    app = create_app(cfg)

    with TestClient(app) as client:
        # Senza login admin -> 401
        assert client.post("/admin/api/avatar/preset", json={"preset_id": 0}).status_code == 401

        # Login unificato come Admin
        r_login = client.post(
            "/portal/login",
            data={"email": "admin", "password": "FixedTestAdmin#999!"},
            follow_redirects=False,
        )
        assert r_login.status_code == 303
        assert r_login.headers["location"] == "/admin"

        # Verifica che la dashboard renderizzi lo studio avatar admin e l'avatar nella sidebar
        dash = client.get("/admin")
        assert dash.status_code == 200
        assert 'id="admin-sb-avatar"' in dash.text
        assert 'id="a-studio-avatar"' in dash.text

        # 1. Applica preset ufficiale
        pr = client.post("/admin/api/avatar/preset", json={"preset_id": 3})
        assert pr.status_code == 200
        pr_data = pr.json()
        assert pr_data["ok"] is True
        assert len(pr_data["avatar_hash"]) == 64

        # 2. Applica colore RGB personalizzato
        rgb_res = client.post("/admin/api/avatar/rgb", json={"rgb": [220, 38, 38]})
        assert rgb_res.status_code == 200
        rgb_data = rgb_res.json()
        assert rgb_data["avatar_color"] == "#DC2626"
        assert rgb_data["avatar_rgb"] == [220, 38, 38]
        assert rgb_data["avatar_hash"] != pr_data["avatar_hash"]

        # 3. Upload file non valido -> 400 INVALID_IMAGE
        bad_up = client.post(
            "/admin/api/avatar/upload",
            files={"file": ("not-an-image.txt", b"hello world", "text/plain")},
        )
        assert bad_up.status_code == 400
        assert bad_up.json()["error"]["code"] == "INVALID_IMAGE"

        # 4. Upload foto valida (JPG -> convertita in PNG 256x256)
        buf = io.BytesIO()
        Image.new("RGB", (320, 200), (16, 185, 129)).save(buf, format="JPEG")
        up = client.post(
            "/admin/api/avatar/upload",
            files={"file": ("admin_photo.jpg", buf.getvalue(), "image/jpeg")},
        )
        assert up.status_code == 200
        up_data = up.json()
        assert up_data["ok"] is True
        assert len(up_data["avatar_hash"]) == 64

        # 5. Servito sia su /admin/api/users/{id}/avatar che su /api/v1/profile/avatar
        users = client.get("/admin/api/users").json()["users"]
        admin_row = next(u for u in users if u["email"] == cfg.admin.email)
        assert admin_row["avatar_hash"] == up_data["avatar_hash"]

        adm_img = client.get(f"/admin/api/users/{admin_row['id']}/avatar")
        assert adm_img.status_code == 200
        assert adm_img.headers["content-type"] == "image/png"
        with Image.open(io.BytesIO(adm_img.content)) as im:
            assert im.size == (256, 256)

        tok = client.post(
            "/api/v1/auth/login",
            json={"email": cfg.admin.email, "password": "FixedTestAdmin#999!"},
        ).json()["token"]
        api_img = client.get("/api/v1/profile/avatar", headers={"Authorization": f"Bearer {tok}"})
        assert api_img.status_code == 200
        assert api_img.content == adm_img.content


def test_promoted_admin_can_access_both_portal_and_admin(tmp_path: Path):
    """Un utente promosso ad Admin deve poter usare sia tutte le impostazioni utente (/portal) sia /admin."""
    cfg = _make_cfg(tmp_path, mode="production", logging_enabled=False)
    app = create_app(cfg)

    with TestClient(app) as client:
        # 1. Registra un utente normale e accedi al portale (ha solo USER_COOKIE)
        reg = client.post(
            "/api/v1/auth/register",
            json={
                "email": "stefano.promoted@esempio.it",
                "password": "PasswordPromossa123!",
                "first_name": "Stefano",
                "last_name": "Test",
            },
        )
        assert reg.status_code == 201
        user_id = app.state.db.get_user_by_email("stefano.promoted@esempio.it")["id"]

        r_login = client.post(
            "/portal/login",
            data={"email": "stefano.promoted@esempio.it", "password": "PasswordPromossa123!"},
            follow_redirects=False,
        )
        assert r_login.status_code == 303
        assert r_login.headers["location"] == "/portal"

        # Prima della promozione NON accede ad /admin
        assert client.get("/admin", follow_redirects=False).status_code == 303
        assert client.get("/admin/api/metrics").status_code == 401

        # 2. Promuovi l'utente ad Admin nel DB
        app.state.db.admin_update_user(user_id, is_admin=True)

        # Anche senza rifare il login, ora accede subito ad /admin E vede entrambi i menu nella sidebar!
        adm_page = client.get("/admin", follow_redirects=False)
        assert adm_page.status_code == 200
        assert 'href="/portal#profile"' in adm_page.text
        assert 'href="/portal#stock"' in adm_page.text
        assert client.get("/admin/api/metrics").status_code == 200

        # E continua ad accedere normalmente a /portal con il menu Amministrazione completo nella sidebar!
        portal_page = client.get("/portal", follow_redirects=False)
        assert portal_page.status_code == 200
        assert 'href="/admin#overview"' in portal_page.text
        assert 'href="/admin#users"' in portal_page.text
        assert 'id="u-profile-form"' in portal_page.text

        # Puo salvare le proprie impostazioni utente (nome, brand, tema) dal Portale
        upd = client.put(
            "/portal/api/profile",
            json={
                "first_name": "Stefano",
                "last_name": "Admin",
                "email": "stefano.promoted@esempio.it",
                "active_brand": "Samsung",
                "app_theme": "celestial",
            },
        )
        assert upd.status_code == 200
        assert upd.json()["profile"]["active_brand"] == "Samsung"

        # 3. Anche dopo logout + nuovo login (redirect verso /admin), /portal e /portal/api/* restano accessibili
        client.post("/portal/logout")
        relogin = client.post(
            "/portal/login",
            data={"email": "stefano.promoted@esempio.it", "password": "PasswordPromossa123!"},
            follow_redirects=False,
        )
        assert relogin.status_code == 303
        assert relogin.headers["location"] == "/admin"
        assert client.get("/portal").status_code == 200
        assert client.get("/portal/api/summary").json()["active_brand"] == "Samsung"








