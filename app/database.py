"""Layer SQLite per Diamond Sync Server v2.0.0 (WAL mode, transazioni atomiche, cifratura a riposo e statistiche)."""

from __future__ import annotations

import json
import logging
import sqlite3
import uuid
from contextlib import contextmanager
from typing import Any, Iterator

from app.avatar import (
    derive_palette_from_rgb,
    hex_to_rgb,
    normalize_hex,
    parse_rgb,
    rgb_to_hex,
    sha256_hex,
)
from app.config import AppConfig
from app.logging_setup import redact_text
from app.security import SecurityManager, now_ms, random_avatar_seed


VALID_THEMES = {
    "auto",
    "dark",
    "light",
    "purple",
    "orange",
    "celestial",
    "dark_custom",
    "light_custom",
}


class RevisionConflictError(Exception):
    def __init__(self, current_revision: int) -> None:
        super().__init__("Revision conflict")
        self.current_revision = current_revision


class EmailAlreadyExistsError(Exception):
    pass


class Database:
    def __init__(self, cfg: AppConfig, security: SecurityManager, logger: logging.Logger) -> None:
        self.cfg = cfg
        self.security = security
        self.logger = logger
        self.db_path = cfg.db_file
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        cfg.backup_path.mkdir(parents=True, exist_ok=True)
        self._init_schema()
        self.ensure_fixed_admin()

    def _connect(self, trace_sql: bool = True) -> sqlite3.Connection:
        conn = sqlite3.connect(
            str(self.db_path),
            timeout=15.0,
            isolation_level=None,  # gestione esplicita delle transazioni
            check_same_thread=False,
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA synchronous = NORMAL;")
        conn.execute("PRAGMA busy_timeout = 5000;")

        if (
            trace_sql
            and self.cfg.server.is_debug
            and self.cfg.logging.enabled
            and self.cfg.logging.log_sql_queries_in_debug
        ):
            conn.set_trace_callback(
                lambda sql: self.logger.debug("SQL | %s", redact_text(sql.strip(), max_len=500))
            )
        return conn

    @contextmanager
    def connection(self, trace_sql: bool = True) -> Iterator[sqlite3.Connection]:
        conn = self._connect(trace_sql=trace_sql)
        try:
            yield conn
        finally:
            conn.close()

    @contextmanager
    def transaction(self, immediate: bool = False) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE;" if immediate else "BEGIN;")
            yield conn
            if conn.in_transaction:
                conn.execute("COMMIT;")
        except Exception:
            try:
                if conn.in_transaction:
                    conn.execute("ROLLBACK;")
            except sqlite3.Error:
                pass
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self.connection() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    email TEXT NOT NULL UNIQUE,
                    password_hash TEXT NOT NULL,
                    is_admin INTEGER NOT NULL DEFAULT 0,
                    disabled INTEGER NOT NULL DEFAULT 0,
                    token_version INTEGER NOT NULL DEFAULT 1,
                    first_name TEXT NOT NULL DEFAULT '',
                    last_name TEXT NOT NULL DEFAULT '',
                    avatar_seed INTEGER NOT NULL,
                    avatar_color TEXT NOT NULL DEFAULT '#2563EB',
                    avatar_rgb TEXT NOT NULL DEFAULT '',
                    avatar_palette TEXT NOT NULL DEFAULT '',
                    avatar_image BLOB,
                    avatar_mime TEXT NOT NULL DEFAULT 'image/png',
                    avatar_hash TEXT NOT NULL DEFAULT '',
                    avatar_updated_at INTEGER NOT NULL DEFAULT 0,
                    sync_gemini_api_key INTEGER NOT NULL DEFAULT 0,
                    gemini_api_key_enc TEXT,
                    config_json TEXT NOT NULL DEFAULT '{}',
                    conf_snapshot TEXT NOT NULL DEFAULT '',
                    stock_revision INTEGER NOT NULL DEFAULT 0,
                    stock_updated_at INTEGER NOT NULL DEFAULT 0,
                    created_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL,
                    last_login_at INTEGER
                );

                CREATE INDEX IF NOT EXISTS idx_users_email ON users(email);

                CREATE TABLE IF NOT EXISTS stock_items (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    codice_prodotto TEXT NOT NULL,
                    nome_telefono TEXT NOT NULL DEFAULT '',
                    memoria TEXT NOT NULL DEFAULT '',
                    colore TEXT NOT NULL DEFAULT '',
                    quantita INTEGER NOT NULL DEFAULT 0 CHECK(quantita >= 0),
                    codice_norm TEXT NOT NULL,
                    memoria_norm TEXT NOT NULL,
                    colore_norm TEXT NOT NULL,
                    UNIQUE(user_id, codice_norm, memoria_norm, colore_norm)
                );

                CREATE INDEX IF NOT EXISTS idx_stock_user ON stock_items(user_id);

                CREATE TABLE IF NOT EXISTS snapshots (
                    uuid TEXT PRIMARY KEY,
                    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    created_at INTEGER NOT NULL,
                    label TEXT NOT NULL DEFAULT '',
                    brand TEXT NOT NULL DEFAULT '',
                    source_file TEXT NOT NULL DEFAULT '',
                    item_count INTEGER NOT NULL DEFAULT 0,
                    total_pieces INTEGER NOT NULL DEFAULT 0,
                    items_json TEXT NOT NULL DEFAULT '[]',
                    size_bytes INTEGER NOT NULL DEFAULT 0
                );

                CREATE INDEX IF NOT EXISTS idx_snapshots_user_created
                    ON snapshots(user_id, created_at DESC);

                CREATE TABLE IF NOT EXISTS revoked_tokens (
                    jti TEXT PRIMARY KEY,
                    user_id INTEGER,
                    revoked_at INTEGER NOT NULL,
                    expires_at INTEGER NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_revoked_expires ON revoked_tokens(expires_at);
                """
            )
            self._migrate_schema(conn)
        self.logger.info("Database SQLite pronto: %s", self.db_path)

    @staticmethod
    def _migrate_schema(conn: sqlite3.Connection) -> None:
        """Migrazione automatica sicura per database esistenti (aggiunge colonne avatar v2)."""
        existing_cols = {
            row["name"] for row in conn.execute("PRAGMA table_info(users)").fetchall()
        }
        migrations = [
            ("avatar_rgb", "TEXT NOT NULL DEFAULT ''"),
            ("avatar_palette", "TEXT NOT NULL DEFAULT ''"),
            ("avatar_image", "BLOB"),
            ("avatar_mime", "TEXT NOT NULL DEFAULT 'image/png'"),
            ("avatar_hash", "TEXT NOT NULL DEFAULT ''"),
            ("avatar_updated_at", "INTEGER NOT NULL DEFAULT 0"),
        ]
        for col_name, col_def in migrations:
            if col_name not in existing_cols:
                conn.execute(f"ALTER TABLE users ADD COLUMN {col_name} {col_def};")

    def _default_config_json(self) -> dict[str, Any]:
        d = self.cfg.defaults
        return {
            "active_brand": d.active_brand,
            "custom_brands": [],
            "app_theme": d.app_theme,
            "custom_accent_color": d.custom_accent_color,
            "auto_check_update": d.auto_check_update,
            "logging_enabled": d.logging_enabled,
            "cheat_pdf_enabled": d.cheat_pdf_enabled,
            "privacy_consent_accepted": d.privacy_consent_accepted,
            "update_server_url": d.update_server_url,
        }

    def ensure_fixed_admin(self) -> None:
        """Garantisce che l'utente admin con password fissa da config.toml esista nel DB."""
        if not self.cfg.admin.enabled:
            return
        admin_email = self.cfg.admin.email.strip().lower()
        existing = self.get_user_by_email(admin_email)
        ts = now_ms()

        if existing is None:
            self.create_user(
                email=admin_email,
                password=self.cfg.admin.password,
                first_name="Admin",
                last_name="System",
                is_admin=True,
                disabled=False,
            )
            self.logger.info("Creato utente admin predefinito (%s)", admin_email)
        elif self.cfg.admin.sync_fixed_password_on_startup:
            needs_pw = not self.security.verify_password(
                self.cfg.admin.password, existing["password_hash"]
            )
            with self.transaction(immediate=True) as conn:
                if needs_pw:
                    conn.execute(
                        "UPDATE users SET password_hash = ?, is_admin = 1, disabled = 0, updated_at = ? WHERE id = ?",
                        (self.security.hash_password(self.cfg.admin.password), ts, existing["id"]),
                    )
                    self.logger.info("Sincronizzata password fissa admin (%s)", admin_email)
                elif not existing["is_admin"] or existing["disabled"]:
                    conn.execute(
                        "UPDATE users SET is_admin = 1, disabled = 0, updated_at = ? WHERE id = ?",
                        (ts, existing["id"]),
                    )

    # ------------------------------------------------------------------
    # Utenti & Profilo
    # ------------------------------------------------------------------
    def create_user(
        self,
        email: str,
        password: str,
        first_name: str = "",
        last_name: str = "",
        is_admin: bool = False,
        disabled: bool = False,
    ) -> dict[str, Any]:
        norm_email = email.strip().lower()
        ts = now_ms()
        pw_hash = self.security.hash_password(password)
        default_cfg = self._default_config_json()
        avatar_seed = random_avatar_seed()

        try:
            with self.transaction(immediate=True) as conn:
                cur = conn.execute(
                    """
                    INSERT INTO users (
                        email, password_hash, is_admin, disabled,
                        first_name, last_name, avatar_seed, avatar_color,
                        sync_gemini_api_key, gemini_api_key_enc,
                        config_json, conf_snapshot, stock_revision, stock_updated_at,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, NULL, ?, '', 0, 0, ?, ?)
                    """,
                    (
                        norm_email,
                        pw_hash,
                        1 if is_admin else 0,
                        1 if disabled else 0,
                        first_name.strip(),
                        last_name.strip(),
                        avatar_seed,
                        self.cfg.defaults.avatar_color,
                        json.dumps(default_cfg, ensure_ascii=False),
                        ts,
                        ts,
                    ),
                )
                user_id = cur.lastrowid
        except sqlite3.IntegrityError as exc:
            raise EmailAlreadyExistsError(norm_email) from exc

        user = self.get_user_by_id(int(user_id))
        assert user is not None
        return user

    def get_user_by_id(self, user_id: int) -> dict[str, Any] | None:
        with self.connection() as conn:
            row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
            return dict(row) if row else None

    def get_user_by_email(self, email: str) -> dict[str, Any] | None:
        norm = email.strip().lower()
        with self.connection() as conn:
            row = conn.execute("SELECT * FROM users WHERE email = ?", (norm,)).fetchone()
            return dict(row) if row else None

    def touch_last_login(self, user_id: int) -> None:
        with self.transaction(immediate=True) as conn:
            conn.execute("UPDATE users SET last_login_at = ? WHERE id = ?", (now_ms(), user_id))

    def build_profile_dict(self, user: dict[str, Any]) -> dict[str, Any]:
        """Costruisce il payload profilo esatto atteso da GET /api/v1/profile e login.user."""
        defaults = self._default_config_json()
        try:
            stored_cfg = json.loads(user.get("config_json") or "{}")
            if not isinstance(stored_cfg, dict):
                stored_cfg = {}
        except json.JSONDecodeError:
            stored_cfg = {}

        merged = {**defaults, **stored_cfg}
        sync_key = bool(user.get("sync_gemini_api_key", 0))
        gemini_key = (
            self.security.decrypt_api_key(user.get("gemini_api_key_enc")) if sync_key else ""
        )

        custom_brands = merged.get("custom_brands", [])
        if isinstance(custom_brands, str):
            custom_brands = [b.strip() for b in custom_brands.split(",") if b.strip()]
        elif not isinstance(custom_brands, list):
            custom_brands = []
        else:
            custom_brands = [str(b).strip() for b in custom_brands if str(b).strip()]

        avatar_color = normalize_hex(
            str(user.get("avatar_color") or self.cfg.defaults.avatar_color),
            fallback=self.cfg.defaults.avatar_color,
        )
        avatar_rgb: list[int] | None = None
        if user.get("avatar_rgb"):
            try:
                avatar_rgb = parse_rgb(json.loads(user["avatar_rgb"]))
            except Exception:
                avatar_rgb = None
        if avatar_rgb is None:
            avatar_rgb = hex_to_rgb(avatar_color)

        avatar_palette: list[str] = []
        if user.get("avatar_palette"):
            try:
                parsed_pal = json.loads(user["avatar_palette"])
                if isinstance(parsed_pal, list) and len(parsed_pal) >= 3:
                    avatar_palette = [normalize_hex(str(c), avatar_color) for c in parsed_pal[:3]]
            except Exception:
                avatar_palette = []
        if not avatar_palette:
            avatar_palette = derive_palette_from_rgb(avatar_rgb)

        return {
            "first_name": str(user.get("first_name") or ""),
            "last_name": str(user.get("last_name") or ""),
            "email": str(user.get("email") or ""),
            "avatar_seed": int(user.get("avatar_seed") or 0),
            "avatar_color": avatar_color,
            "avatar_rgb": avatar_rgb,
            "avatar_palette": avatar_palette,
            "avatar_hash": str(user.get("avatar_hash") or ""),
            "avatar_updated_at": int(user.get("avatar_updated_at") or 0),
            "active_brand": str(merged.get("active_brand") or self.cfg.defaults.active_brand),
            "custom_brands": custom_brands,
            "app_theme": str(merged.get("app_theme") or "auto"),
            "custom_accent_color": str(
                merged.get("custom_accent_color") or self.cfg.defaults.custom_accent_color
            ),
            "auto_check_update": bool(merged.get("auto_check_update", True)),
            "logging_enabled": bool(merged.get("logging_enabled", True)),
            "cheat_pdf_enabled": bool(merged.get("cheat_pdf_enabled", False)),
            "privacy_consent_accepted": bool(merged.get("privacy_consent_accepted", False)),
            "update_server_url": str(
                merged.get("update_server_url") or self.cfg.defaults.update_server_url
            ),
            "sync_gemini_api_key": sync_key,
            "gemini_api_key": gemini_key,
            "conf_snapshot": str(user.get("conf_snapshot") or ""),
        }

    def update_user_profile(self, user_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        """Aggiorna il profilo completo da PUT /api/v1/profile rispettando la gestione opt-in della Gemini API Key."""
        user = self.get_user_by_id(user_id)
        if not user:
            raise KeyError("User not found")

        current_profile = self.build_profile_dict(user)
        new_email = str(payload.get("email", user["email"])).strip().lower() or user["email"]
        first_name = str(payload.get("first_name", user["first_name"])).strip()
        last_name = str(payload.get("last_name", user["last_name"])).strip()

        avatar_seed = user["avatar_seed"]
        if "avatar_seed" in payload and payload["avatar_seed"] is not None:
            try:
                avatar_seed = int(payload["avatar_seed"])
            except (TypeError, ValueError):
                pass

        avatar_color = normalize_hex(
            str(payload.get("avatar_color", user["avatar_color"])),
            fallback=current_profile["avatar_color"],
        )

        # Gestione avatar_rgb e avatar_palette (coerenti con avatar_color)
        parsed_rgb = parse_rgb(payload.get("avatar_rgb")) if "avatar_rgb" in payload else None
        if parsed_rgb is not None:
            avatar_rgb = parsed_rgb
            if "avatar_color" not in payload:
                avatar_color = rgb_to_hex(parsed_rgb)
        elif "avatar_color" in payload:
            avatar_rgb = hex_to_rgb(avatar_color)
        else:
            avatar_rgb = current_profile["avatar_rgb"]

        avatar_palette = current_profile["avatar_palette"]
        if "avatar_palette" in payload and isinstance(payload["avatar_palette"], list):
            cleaned_pal = [normalize_hex(str(c), avatar_color) for c in payload["avatar_palette"][:3]]
            if len(cleaned_pal) == 3:
                avatar_palette = cleaned_pal
        elif "avatar_color" in payload or "avatar_rgb" in payload:
            avatar_palette = derive_palette_from_rgb(avatar_rgb)

        # Preferenze JSON
        cfg_data = {
            "active_brand": str(
                payload.get("active_brand", current_profile["active_brand"])
            ).strip()
            or "Google",
            "custom_brands": current_profile["custom_brands"],
            "app_theme": str(payload.get("app_theme", current_profile["app_theme"])).strip()
            or "auto",
            "custom_accent_color": str(
                payload.get("custom_accent_color", current_profile["custom_accent_color"])
            ).strip()
            or "#2563EB",
            "auto_check_update": bool(
                payload.get("auto_check_update", current_profile["auto_check_update"])
            ),
            "logging_enabled": bool(
                payload.get("logging_enabled", current_profile["logging_enabled"])
            ),
            "cheat_pdf_enabled": bool(
                payload.get("cheat_pdf_enabled", current_profile["cheat_pdf_enabled"])
            ),
            "privacy_consent_accepted": bool(
                payload.get(
                    "privacy_consent_accepted", current_profile["privacy_consent_accepted"]
                )
            ),
            "update_server_url": str(
                payload.get("update_server_url", current_profile["update_server_url"])
            ).strip()
            or self.cfg.defaults.update_server_url,
        }

        if cfg_data["app_theme"] not in VALID_THEMES:
            cfg_data["app_theme"] = "auto"

        if "custom_brands" in payload:
            raw_brands = payload["custom_brands"]
            if isinstance(raw_brands, list):
                cfg_data["custom_brands"] = [str(b).strip() for b in raw_brands if str(b).strip()]
            elif isinstance(raw_brands, str):
                cfg_data["custom_brands"] = [
                    b.strip() for b in raw_brands.split(",") if b.strip()
                ]

        # Gestione sicura opt-in della gemini_api_key
        sync_key = bool(payload.get("sync_gemini_api_key", bool(user["sync_gemini_api_key"])))
        gemini_api_key_enc = user["gemini_api_key_enc"]

        if not sync_key:
            # Disattivata: rimuovere SEMPRE l'eventuale chiave salvata
            gemini_api_key_enc = None
        elif "gemini_api_key" in payload:
            raw_key = str(payload.get("gemini_api_key") or "").strip()
            gemini_api_key_enc = self.security.encrypt_api_key(raw_key) if raw_key else None

        conf_snapshot = str(payload.get("conf_snapshot", user["conf_snapshot"]) or "")
        if not sync_key and conf_snapshot:
            # Ulteriore salvaguardia: rimuove eventuale riga gemini_api_key se opt-in disattivato
            cleaned_lines = [
                line
                for line in conf_snapshot.splitlines()
                if not line.strip().lower().startswith("gemini_api_key=")
            ]
            conf_snapshot = "\n".join(cleaned_lines)

        try:
            with self.transaction(immediate=True) as conn:
                conn.execute(
                    """
                    UPDATE users
                    SET email = ?,
                        first_name = ?,
                        last_name = ?,
                        avatar_seed = ?,
                        avatar_color = ?,
                        avatar_rgb = ?,
                        avatar_palette = ?,
                        sync_gemini_api_key = ?,
                        gemini_api_key_enc = ?,
                        config_json = ?,
                        conf_snapshot = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        new_email,
                        first_name,
                        last_name,
                        avatar_seed,
                        avatar_color,
                        json.dumps(avatar_rgb),
                        json.dumps(avatar_palette),
                        1 if sync_key else 0,
                        gemini_api_key_enc,
                        json.dumps(cfg_data, ensure_ascii=False),
                        conf_snapshot,
                        now_ms(),
                        user_id,
                    ),
                )
        except sqlite3.IntegrityError as exc:
            raise EmailAlreadyExistsError(new_email) from exc

        updated = self.get_user_by_id(user_id)
        assert updated is not None
        return self.build_profile_dict(updated)

    def admin_update_user(
        self,
        user_id: int,
        *,
        email: str | None = None,
        first_name: str | None = None,
        last_name: str | None = None,
        password: str | None = None,
        disabled: bool | None = None,
        is_admin: bool | None = None,
        revoke_sessions: bool = False,
    ) -> dict[str, Any] | None:
        """Aggiornamento amministrativo CRUD di un utente."""
        user = self.get_user_by_id(user_id)
        if not user:
            return None

        updates: list[str] = ["updated_at = ?"]
        params: list[Any] = [now_ms()]

        if email is not None:
            updates.append("email = ?")
            params.append(email.strip().lower())
        if first_name is not None:
            updates.append("first_name = ?")
            params.append(first_name.strip())
        if last_name is not None:
            updates.append("last_name = ?")
            params.append(last_name.strip())
        if password:
            updates.append("password_hash = ?")
            params.append(self.security.hash_password(password))
            revoke_sessions = True
        if disabled is not None:
            updates.append("disabled = ?")
            params.append(1 if disabled else 0)
            if disabled:
                revoke_sessions = True
        if is_admin is not None:
            updates.append("is_admin = ?")
            params.append(1 if is_admin else 0)
        if revoke_sessions:
            updates.append("token_version = token_version + 1")

        params.append(user_id)
        try:
            with self.transaction(immediate=True) as conn:
                conn.execute(f"UPDATE users SET {', '.join(updates)} WHERE id = ?", params)
        except sqlite3.IntegrityError as exc:
            raise EmailAlreadyExistsError(email or "") from exc

        return self.get_user_by_id(user_id)

    def delete_user(self, user_id: int) -> bool:
        with self.transaction(immediate=True) as conn:
            cur = conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
            conn.execute("DELETE FROM revoked_tokens WHERE user_id = ?", (user_id,))
            return cur.rowcount > 0

    # ------------------------------------------------------------------
    # Avatar Profilo Binario (PNG/JPEG/WebP + SHA-256 + RGB)
    # ------------------------------------------------------------------
    def save_user_avatar(
        self,
        user_id: int,
        img_bytes: bytes,
        mime: str = "image/png",
        *,
        avatar_seed: int | None = None,
        avatar_palette: list[str] | None = None,
        avatar_rgb: list[int] | None = None,
        avatar_color: str | None = None,
    ) -> dict[str, Any]:
        """Salva i byte esatti dell'avatar, calcola SHA-256 e aggiorna i metadati RGB/palette."""
        digest = sha256_hex(img_bytes)
        ts = now_ms()

        updates = [
            "avatar_image = ?",
            "avatar_mime = ?",
            "avatar_hash = ?",
            "avatar_updated_at = ?",
            "updated_at = ?",
        ]
        params: list[Any] = [sqlite3.Binary(img_bytes), mime, digest, ts, ts]

        if avatar_seed is not None:
            updates.append("avatar_seed = ?")
            params.append(int(avatar_seed))

        if avatar_palette and len(avatar_palette) >= 3:
            norm_pal = [normalize_hex(c) for c in avatar_palette[:3]]
            updates.append("avatar_palette = ?")
            params.append(json.dumps(norm_pal))
            if avatar_color is None:
                avatar_color = norm_pal[1]
            if avatar_rgb is None:
                avatar_rgb = hex_to_rgb(norm_pal[1])

        if avatar_rgb is not None:
            norm_rgb = parse_rgb(avatar_rgb)
            if norm_rgb is not None:
                updates.append("avatar_rgb = ?")
                params.append(json.dumps(norm_rgb))
                if avatar_color is None:
                    avatar_color = rgb_to_hex(norm_rgb)

        if avatar_color is not None:
            norm_hex = normalize_hex(avatar_color)
            updates.append("avatar_color = ?")
            params.append(norm_hex)

        params.append(user_id)
        with self.transaction(immediate=True) as conn:
            conn.execute(f"UPDATE users SET {', '.join(updates)} WHERE id = ?", params)

        return {
            "ok": True,
            "avatar_hash": digest,
            "avatar_updated_at": ts,
            "size_bytes": len(img_bytes),
        }

    def get_user_avatar(self, user_id: int) -> dict[str, Any] | None:
        with self.connection(trace_sql=False) as conn:
            row = conn.execute(
                """
                SELECT avatar_image, avatar_mime, avatar_hash, avatar_updated_at
                FROM users
                WHERE id = ?
                """,
                (user_id,),
            ).fetchone()
            if not row or not row["avatar_image"]:
                return None
            img_bytes = bytes(row["avatar_image"])
            digest = row["avatar_hash"] or sha256_hex(img_bytes)
            return {
                "image": img_bytes,
                "mime": row["avatar_mime"] or "image/png",
                "hash": digest,
                "updated_at": int(row["avatar_updated_at"] or 0),
            }

    def delete_user_avatar(self, user_id: int) -> None:
        with self.transaction(immediate=True) as conn:
            conn.execute(
                """
                UPDATE users
                SET avatar_image = NULL, avatar_hash = '', avatar_updated_at = 0, updated_at = ?
                WHERE id = ?
                """,
                (now_ms(), user_id),
            )

    # ------------------------------------------------------------------
    # Revoca Token JWT
    # ------------------------------------------------------------------
    def revoke_token(self, jti: str, user_id: int | None, expires_at_ms: int) -> None:
        ts = now_ms()
        with self.transaction(immediate=True) as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO revoked_tokens (jti, user_id, revoked_at, expires_at)
                VALUES (?, ?, ?, ?)
                """,
                (jti, user_id, ts, expires_at_ms),
            )
            # Pulizia automatica token scaduti da tempo
            conn.execute("DELETE FROM revoked_tokens WHERE expires_at < ?", (ts - 86_400_000,))

    def is_token_revoked(self, jti: str) -> bool:
        with self.connection() as conn:
            row = conn.execute("SELECT 1 FROM revoked_tokens WHERE jti = ?", (jti,)).fetchone()
            return row is not None

    # ------------------------------------------------------------------
    # Stock & Versioning Atomico
    # ------------------------------------------------------------------
    @staticmethod
    def _normalize_stock_item(item: dict[str, Any]) -> tuple[str, str, str, str, int, str, str, str]:
        codice = str(item.get("codice_prodotto") or "").strip()
        nome = str(item.get("nome_telefono") or "").strip()
        memoria = str(item.get("memoria") or "").strip()
        colore = str(item.get("colore") or "").strip()
        try:
            quantita = int(item.get("quantita", 0))
        except (TypeError, ValueError):
            quantita = 0
        if quantita < 0:
            quantita = 0
        return (
            codice,
            nome,
            memoria,
            colore,
            quantita,
            codice.lower(),
            memoria.lower(),
            colore.lower(),
        )

    def get_sync_status(self, user_id: int) -> dict[str, Any]:
        with self.connection() as conn:
            user = conn.execute(
                "SELECT stock_revision, stock_updated_at FROM users WHERE id = ?", (user_id,)
            ).fetchone()
            count_row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM stock_items WHERE user_id = ?", (user_id,)
            ).fetchone()
            return {
                "revision": int(user["stock_revision"]) if user else 0,
                "item_count": int(count_row["cnt"]) if count_row else 0,
                "updated_at": int(user["stock_updated_at"]) if user else 0,
            }

    def get_stock(self, user_id: int) -> dict[str, Any]:
        with self.connection() as conn:
            user = conn.execute(
                "SELECT stock_revision FROM users WHERE id = ?", (user_id,)
            ).fetchone()
            rows = conn.execute(
                """
                SELECT codice_prodotto, nome_telefono, memoria, colore, quantita
                FROM stock_items
                WHERE user_id = ?
                ORDER BY codice_norm ASC, memoria_norm ASC, colore_norm ASC
                """,
                (user_id,),
            ).fetchall()
            return {
                "revision": int(user["stock_revision"]) if user else 0,
                "items": [dict(r) for r in rows],
            }

    def replace_stock(
        self,
        user_id: int,
        items: list[dict[str, Any]],
        base_revision: int | None = None,
    ) -> int:
        """Sostituzione atomica completa dell'inventario con controllo ottimistico della revision."""
        with self.transaction(immediate=True) as conn:
            row = conn.execute(
                "SELECT stock_revision FROM users WHERE id = ?", (user_id,)
            ).fetchone()
            if not row:
                raise KeyError("User not found")
            current_rev = int(row["stock_revision"])

            if base_revision is not None and int(base_revision) != current_rev:
                raise RevisionConflictError(current_rev)

            # Deduplicazione secondo chiave logica univoca:
            # (LOWER(TRIM(codice_prodotto)), LOWER(TRIM(memoria)), LOWER(TRIM(colore)))
            deduped: dict[tuple[str, str, str], tuple[str, str, str, str, int, str, str, str]] = {}
            for raw in items:
                norm_tuple = self._normalize_stock_item(raw)
                key = (norm_tuple[5], norm_tuple[6], norm_tuple[7])
                if not key[0]:
                    continue
                deduped[key] = norm_tuple

            conn.execute("DELETE FROM stock_items WHERE user_id = ?", (user_id,))
            if deduped:
                conn.executemany(
                    """
                    INSERT INTO stock_items (
                        user_id, codice_prodotto, nome_telefono, memoria, colore, quantita,
                        codice_norm, memoria_norm, colore_norm
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [(user_id, *vals) for vals in deduped.values()],
                )

            new_rev = current_rev + 1
            conn.execute(
                "UPDATE users SET stock_revision = ?, stock_updated_at = ?, updated_at = ? WHERE id = ?",
                (new_rev, now_ms(), now_ms(), user_id),
            )
            return new_rev

    def apply_stock_diff(
        self,
        user_id: int,
        upsert_items: list[dict[str, Any]],
        delete_items: list[dict[str, Any]],
        base_revision: int | None = None,
    ) -> int:
        """Applica diff incrementale atomico (delete + upsert) incrementando stock_revision."""
        with self.transaction(immediate=True) as conn:
            row = conn.execute(
                "SELECT stock_revision FROM users WHERE id = ?", (user_id,)
            ).fetchone()
            if not row:
                raise KeyError("User not found")
            current_rev = int(row["stock_revision"])

            if base_revision is not None and int(base_revision) != current_rev:
                raise RevisionConflictError(current_rev)

            for item in delete_items:
                c_norm = str(item.get("codice_prodotto") or "").strip().lower()
                m_norm = str(item.get("memoria") or "").strip().lower()
                col_norm = str(item.get("colore") or "").strip().lower()
                if not c_norm:
                    continue
                conn.execute(
                    """
                    DELETE FROM stock_items
                    WHERE user_id = ? AND codice_norm = ? AND memoria_norm = ? AND colore_norm = ?
                    """,
                    (user_id, c_norm, m_norm, col_norm),
                )

            for raw in upsert_items:
                codice, nome, memoria, colore, quantita, c_norm, m_norm, col_norm = (
                    self._normalize_stock_item(raw)
                )
                if not c_norm:
                    continue
                conn.execute(
                    """
                    INSERT INTO stock_items (
                        user_id, codice_prodotto, nome_telefono, memoria, colore, quantita,
                        codice_norm, memoria_norm, colore_norm
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(user_id, codice_norm, memoria_norm, colore_norm)
                    DO UPDATE SET
                        codice_prodotto = excluded.codice_prodotto,
                        nome_telefono = excluded.nome_telefono,
                        memoria = excluded.memoria,
                        colore = excluded.colore,
                        quantita = excluded.quantita
                    """,
                    (user_id, codice, nome, memoria, colore, quantita, c_norm, m_norm, col_norm),
                )

            new_rev = current_rev + 1
            conn.execute(
                "UPDATE users SET stock_revision = ?, stock_updated_at = ?, updated_at = ? WHERE id = ?",
                (new_rev, now_ms(), now_ms(), user_id),
            )
            return new_rev

    # ------------------------------------------------------------------
    # Snapshot Storici
    # ------------------------------------------------------------------
    def list_snapshots(
        self, user_id: int, limit: int = 50, offset: int = 0
    ) -> tuple[list[dict[str, Any]], int]:
        limit = max(1, min(int(limit), 200))
        offset = max(0, int(offset))
        with self.connection() as conn:
            total_row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM snapshots WHERE user_id = ?", (user_id,)
            ).fetchone()
            rows = conn.execute(
                """
                SELECT uuid, created_at, label, brand, source_file,
                       item_count, total_pieces, size_bytes
                FROM snapshots
                WHERE user_id = ?
                ORDER BY created_at DESC
                LIMIT ? OFFSET ?
                """,
                (user_id, limit, offset),
            ).fetchall()
            return [dict(r) for r in rows], int(total_row["cnt"])

    def create_snapshot(self, user_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        raw_uuid = str(payload.get("uuid") or "").strip()
        snap_uuid = raw_uuid if raw_uuid else str(uuid.uuid4())
        try:
            created_at = int(payload.get("created_at") or now_ms())
        except (TypeError, ValueError):
            created_at = now_ms()
        label = str(payload.get("label") or "").strip()
        brand = str(payload.get("brand") or "").strip()
        source_file = str(payload.get("source_file") or "").strip()

        # Accetta sia "items_json" (stringa JSON o lista) sia l'alias "items"
        raw_items = payload.get("items_json")
        if raw_items is None:
            raw_items = payload.get("items", "[]")
        if isinstance(raw_items, list):
            items_list = raw_items
            items_json = json.dumps(raw_items, ensure_ascii=False)
        else:
            items_json = str(raw_items or "[]")
            try:
                parsed = json.loads(items_json)
                items_list = parsed if isinstance(parsed, list) else []
            except json.JSONDecodeError:
                items_list = []

        computed_count = len(items_list)
        computed_pieces = 0
        for it in items_list:
            if isinstance(it, dict):
                try:
                    computed_pieces += max(0, int(it.get("quantita", 0)))
                except (TypeError, ValueError):
                    pass

        try:
            item_count = int(payload.get("item_count", computed_count))
        except (TypeError, ValueError):
            item_count = computed_count
        try:
            total_pieces = int(payload.get("total_pieces", computed_pieces))
        except (TypeError, ValueError):
            total_pieces = computed_pieces
        try:
            size_bytes = int(payload.get("size_bytes") or len(items_json.encode("utf-8")))
        except (TypeError, ValueError):
            size_bytes = len(items_json.encode("utf-8"))

        with self.transaction(immediate=True) as conn:
            conn.execute(
                """
                INSERT INTO snapshots (
                    uuid, user_id, created_at, label, brand, source_file,
                    item_count, total_pieces, items_json, size_bytes
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(uuid) DO UPDATE SET
                    created_at = excluded.created_at,
                    label = excluded.label,
                    brand = excluded.brand,
                    source_file = excluded.source_file,
                    item_count = excluded.item_count,
                    total_pieces = excluded.total_pieces,
                    items_json = excluded.items_json,
                    size_bytes = excluded.size_bytes
                WHERE snapshots.user_id = excluded.user_id
                """,
                (
                    snap_uuid,
                    user_id,
                    created_at,
                    label,
                    brand,
                    source_file,
                    item_count,
                    total_pieces,
                    items_json,
                    size_bytes,
                ),
            )

        return {
            "uuid": snap_uuid,
            "created_at": created_at,
            "label": label,
            "brand": brand,
            "source_file": source_file,
            "item_count": item_count,
            "total_pieces": total_pieces,
            "size_bytes": size_bytes,
        }

    def get_snapshot(self, user_id: int, snap_uuid: str) -> dict[str, Any] | None:
        with self.connection() as conn:
            row = conn.execute(
                """
                SELECT uuid, created_at, label, brand, source_file,
                       item_count, total_pieces, items_json, size_bytes
                FROM snapshots
                WHERE uuid = ? AND user_id = ?
                """,
                (snap_uuid, user_id),
            ).fetchone()
            return dict(row) if row else None

    def delete_snapshot(self, user_id: int, snap_uuid: str) -> bool:
        with self.transaction(immediate=True) as conn:
            cur = conn.execute(
                "DELETE FROM snapshots WHERE uuid = ? AND user_id = ?",
                (snap_uuid, user_id),
            )
            return cur.rowcount > 0

    # ------------------------------------------------------------------
    # Statistiche e Query per Dashboard Admin
    # ------------------------------------------------------------------
    def list_users_with_stats(self, search: str = "") -> list[dict[str, Any]]:
        """Restituisce tutti gli utenti con conteggi stock, snapshot e spazio stimato occupato."""
        like = f"%{search.strip().lower()}%"
        with self.connection() as conn:
            rows = conn.execute(
                """
                SELECT
                    u.id,
                    u.email,
                    u.is_admin,
                    u.disabled,
                    u.first_name,
                    u.last_name,
                    u.avatar_seed,
                    u.avatar_color,
                    u.avatar_hash,
                    u.avatar_updated_at,
                    u.sync_gemini_api_key,
                    CASE WHEN u.gemini_api_key_enc IS NOT NULL AND u.gemini_api_key_enc != '' THEN 1 ELSE 0 END AS has_gemini_key,
                    u.stock_revision,
                    u.stock_updated_at,
                    u.created_at,
                    u.updated_at,
                    u.last_login_at,
                    (
                        LENGTH(CAST(u.email AS BLOB))
                        + LENGTH(CAST(u.first_name AS BLOB))
                        + LENGTH(CAST(u.last_name AS BLOB))
                        + LENGTH(CAST(u.config_json AS BLOB))
                        + LENGTH(CAST(u.conf_snapshot AS BLOB))
                        + COALESCE(LENGTH(CAST(u.gemini_api_key_enc AS BLOB)), 0)
                        + COALESCE(LENGTH(u.avatar_image), 0)
                    ) AS profile_bytes,
                    COALESCE(st.item_count, 0) AS stock_count,
                    COALESCE(st.total_pieces, 0) AS stock_pieces,
                    COALESCE(st.stock_bytes, 0) AS stock_bytes,
                    COALESCE(sn.snap_count, 0) AS snapshot_count,
                    COALESCE(sn.snap_bytes, 0) AS snapshot_bytes
                FROM users u
                LEFT JOIN (
                    SELECT
                        user_id,
                        COUNT(*) AS item_count,
                        COALESCE(SUM(quantita), 0) AS total_pieces,
                        COALESCE(SUM(
                            LENGTH(CAST(codice_prodotto AS BLOB))
                            + LENGTH(CAST(nome_telefono AS BLOB))
                            + LENGTH(CAST(memoria AS BLOB))
                            + LENGTH(CAST(colore AS BLOB))
                            + 24
                        ), 0) AS stock_bytes
                    FROM stock_items
                    GROUP BY user_id
                ) st ON st.user_id = u.id
                LEFT JOIN (
                    SELECT
                        user_id,
                        COUNT(*) AS snap_count,
                        COALESCE(SUM(
                            LENGTH(CAST(items_json AS BLOB))
                            + LENGTH(CAST(label AS BLOB))
                            + LENGTH(CAST(brand AS BLOB))
                            + LENGTH(CAST(source_file AS BLOB))
                            + 64
                        ), 0) AS snap_bytes
                    FROM snapshots
                    GROUP BY user_id
                ) sn ON sn.user_id = u.id
                WHERE (? = '%%'
                    OR LOWER(u.email) LIKE ?
                    OR LOWER(u.first_name) LIKE ?
                    OR LOWER(u.last_name) LIKE ?)
                ORDER BY u.is_admin DESC, u.created_at DESC
                """,
                (like, like, like, like),
            ).fetchall()

            result: list[dict[str, Any]] = []
            for r in rows:
                d = dict(r)
                d["is_admin"] = bool(d["is_admin"])
                d["disabled"] = bool(d["disabled"])
                d["sync_gemini_api_key"] = bool(d["sync_gemini_api_key"])
                d["has_gemini_key"] = bool(d["has_gemini_key"])
                d["total_bytes"] = (
                    int(d["profile_bytes"]) + int(d["stock_bytes"]) + int(d["snapshot_bytes"])
                )
                result.append(d)
            return result

    def get_overview_stats(self) -> dict[str, Any]:
        """Conteggi aggregati di utenti, stock, snapshot e dati logici nel DB."""
        cutoff_24h = now_ms() - 86_400_000
        with self.connection(trace_sql=False) as conn:
            u = conn.execute(
                """
                SELECT
                    COUNT(*) AS total_users,
                    COALESCE(SUM(CASE WHEN disabled = 0 THEN 1 ELSE 0 END), 0) AS active_users,
                    COALESCE(SUM(CASE WHEN disabled = 1 THEN 1 ELSE 0 END), 0) AS disabled_users,
                    COALESCE(SUM(CASE WHEN is_admin = 1 THEN 1 ELSE 0 END), 0) AS admin_users,
                    COALESCE(SUM(CASE WHEN last_login_at IS NOT NULL AND last_login_at >= ? THEN 1 ELSE 0 END), 0) AS active_last_24h,
                    COALESCE(SUM(
                        LENGTH(CAST(email AS BLOB))
                        + LENGTH(CAST(config_json AS BLOB))
                        + LENGTH(CAST(conf_snapshot AS BLOB))
                        + COALESCE(LENGTH(CAST(gemini_api_key_enc AS BLOB)), 0)
                        + COALESCE(LENGTH(avatar_image), 0)
                    ), 0) AS profiles_bytes
                FROM users
                """,
                (cutoff_24h,),
            ).fetchone()

            st = conn.execute(
                """
                SELECT
                    COUNT(*) AS total_stock_items,
                    COALESCE(SUM(quantita), 0) AS total_stock_pieces,
                    COALESCE(SUM(
                        LENGTH(CAST(codice_prodotto AS BLOB))
                        + LENGTH(CAST(nome_telefono AS BLOB))
                        + LENGTH(CAST(memoria AS BLOB))
                        + LENGTH(CAST(colore AS BLOB))
                        + 24
                    ), 0) AS stock_bytes
                FROM stock_items
                """
            ).fetchone()

            sn = conn.execute(
                """
                SELECT
                    COUNT(*) AS total_snapshots,
                    COALESCE(SUM(
                        LENGTH(CAST(items_json AS BLOB))
                        + LENGTH(CAST(label AS BLOB))
                        + 64
                    ), 0) AS snapshots_bytes
                FROM snapshots
                """
            ).fetchone()

            rev = conn.execute("SELECT COUNT(*) AS cnt FROM revoked_tokens").fetchone()

            return {
                "total_users": int(u["total_users"]),
                "active_users": int(u["active_users"]),
                "disabled_users": int(u["disabled_users"]),
                "admin_users": int(u["admin_users"]),
                "active_last_24h": int(u["active_last_24h"]),
                "total_stock_items": int(st["total_stock_items"]),
                "total_stock_pieces": int(st["total_stock_pieces"]),
                "total_snapshots": int(sn["total_snapshots"]),
                "revoked_tokens": int(rev["cnt"]),
                "logical_data_bytes": int(u["profiles_bytes"])
                + int(st["stock_bytes"])
                + int(sn["snapshots_bytes"]),
            }
