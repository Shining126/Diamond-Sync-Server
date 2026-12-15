"""Gestione centralizzata della configurazione da config.toml e variabili d'ambiente."""

from __future__ import annotations

import os
import re
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


def get_base_dir() -> Path:
    """Cartella dati/configurazione scrivibile (accanto all'exe se frozen, oppure root repo)."""
    env_home = os.getenv("DIAMOND_HOME")
    if env_home:
        return Path(env_home).resolve()
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def get_bundle_dir() -> Path:
    """Cartella risorse impacchettate (templates/static in PyInstaller _MEIPASS o app/)."""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(getattr(sys, "_MEIPASS")) / "app"
    return Path(__file__).resolve().parent


BASE_DIR = get_base_dir()


@dataclass
class ServerConfig:
    mode: str = "debug"  # "debug" | "production"
    host: str = "0.0.0.0"
    port: int = 8000
    public_url: str = ""
    default_web_theme: str = "diamond-dark"
    allow_public_registration: bool = True
    enable_api_docs_in_debug: bool = True
    max_upload_mb: int = 10
    cors_origins: list[str] = field(default_factory=lambda: ["*"])
    ssl_enabled: bool = False
    ssl_certfile: str = ""
    ssl_keyfile: str = ""

    @property
    def is_debug(self) -> bool:
        return self.mode.lower() == "debug"

    @property
    def is_production(self) -> bool:
        return not self.is_debug


@dataclass
class LoggingConfig:
    enabled: bool = True
    log_to_console: bool = True
    log_to_file: bool = True
    log_file: str = "logs/server.log"
    max_bytes: int = 5 * 1024 * 1024
    backup_count: int = 5
    production_level: str = "INFO"
    debug_level: str = "DEBUG"
    log_http_requests: bool = True
    log_http_bodies_in_debug: bool = True
    log_sql_queries_in_debug: bool = True


@dataclass
class AdminConfig:
    enabled: bool = True
    username: str = "admin"
    email: str = "admin@namastefano.local"
    password: str = "DmdSync-Adm1n#8492!xK"
    sync_fixed_password_on_startup: bool = True
    session_expire_hours: int = 24


@dataclass
class SecurityConfig:
    jwt_secret: str = "change-me-jwt-secret-minimum-32-bytes-for-hs256"
    jwt_expire_hours: int = 168
    encryption_key: str = "change-me-encryption-key-minimum-32-bytes"
    session_secret: str = "change-me-session-secret-minimum-32-bytes"
    min_password_length: int = 8
    rate_limit_enabled: bool = True
    rate_limit_requests: int = 120
    rate_limit_window_seconds: int = 60
    login_rate_limit_requests: int = 15
    login_rate_limit_window_seconds: int = 60


@dataclass
class DatabaseConfig:
    path: str = "data/diamond_sync.db"
    backup_dir: str = "data/backups"


@dataclass
class DefaultsConfig:
    active_brand: str = "Google"
    app_theme: str = "auto"
    avatar_color: str = "#2563EB"
    custom_accent_color: str = "#2563EB"
    update_server_url: str = (
        "https://raw.githubusercontent.com/Shining126/NamaStefano/refs/heads/main/version.json"
    )
    auto_check_update: bool = True
    logging_enabled: bool = True
    cheat_pdf_enabled: bool = False
    privacy_consent_accepted: bool = False


@dataclass
class UpdatesConfig:
    enabled: bool = True
    github_repo: str = "Shining126/Diamond-Sync-Server"
    version_url: str = (
        "https://raw.githubusercontent.com/Shining126/Diamond-Sync-Server/refs/heads/main/version.json"
    )
    check_timeout_seconds: int = 8
    auto_backup_before_update: bool = True
    # Token opzionale per aggiornamenti headless (es. quando admin.enabled = false o via script/CI)
    update_token: str = ""


@dataclass
class AppConfig:
    config_path: Path
    server: ServerConfig = field(default_factory=ServerConfig)
    logging: LoggingConfig = field(default_factory=LoggingConfig)
    admin: AdminConfig = field(default_factory=AdminConfig)
    security: SecurityConfig = field(default_factory=SecurityConfig)
    database: DatabaseConfig = field(default_factory=DatabaseConfig)
    defaults: DefaultsConfig = field(default_factory=DefaultsConfig)
    updates: UpdatesConfig = field(default_factory=UpdatesConfig)

    def resolve_path(self, raw_path: str) -> Path:
        p = Path(raw_path)
        if p.is_absolute():
            return p
        return (BASE_DIR / p).resolve()

    @property
    def db_file(self) -> Path:
        return self.resolve_path(self.database.path)

    @property
    def backup_path(self) -> Path:
        return self.resolve_path(self.database.backup_dir)

    @property
    def log_file_path(self) -> Path:
        return self.resolve_path(self.logging.log_file)

    @property
    def active_log_level(self) -> str:
        if self.server.is_debug:
            return self.logging.debug_level.upper()
        return self.logging.production_level.upper()

    def to_safe_dict(self) -> dict[str, Any]:
        """Restituisce la configurazione con i segreti mascherati per la dashboard admin."""
        return {
            "config_file": str(self.config_path),
            "server": {
                "mode": self.server.mode,
                "host": self.server.host,
                "port": self.server.port,
                "public_url": self.server.public_url,
                "default_web_theme": self.server.default_web_theme,
                "allow_public_registration": self.server.allow_public_registration,
                "enable_api_docs_in_debug": self.server.enable_api_docs_in_debug,
                "max_upload_mb": self.server.max_upload_mb,
                "cors_origins": self.server.cors_origins,
                "ssl_enabled": self.server.ssl_enabled,
            },
            "logging": {
                "enabled": self.logging.enabled,
                "active_level": self.active_log_level,
                "log_to_console": self.logging.log_to_console,
                "log_to_file": self.logging.log_to_file,
                "log_file": str(self.log_file_path),
                "max_bytes": self.logging.max_bytes,
                "backup_count": self.logging.backup_count,
                "production_level": self.logging.production_level,
                "debug_level": self.logging.debug_level,
                "log_http_requests": self.logging.log_http_requests,
                "log_http_bodies_in_debug": self.logging.log_http_bodies_in_debug,
                "log_sql_queries_in_debug": self.logging.log_sql_queries_in_debug,
            },
            "admin": {
                "enabled": self.admin.enabled,
                "username": self.admin.username,
                "email": self.admin.email,
                "password": "******** (configurata in config.toml)",
                "sync_fixed_password_on_startup": self.admin.sync_fixed_password_on_startup,
                "session_expire_hours": self.admin.session_expire_hours,
            },
            "security": {
                "jwt_secret": "******** (impostata)",
                "jwt_expire_hours": self.security.jwt_expire_hours,
                "encryption_key": "******** (impostata)",
                "min_password_length": self.security.min_password_length,
                "rate_limit_enabled": self.security.rate_limit_enabled,
                "rate_limit_requests": self.security.rate_limit_requests,
                "rate_limit_window_seconds": self.security.rate_limit_window_seconds,
                "login_rate_limit_requests": self.security.login_rate_limit_requests,
                "login_rate_limit_window_seconds": self.security.login_rate_limit_window_seconds,
            },
            "database": {
                "path": str(self.db_file),
                "backup_dir": str(self.backup_path),
            },
            "defaults": {
                "active_brand": self.defaults.active_brand,
                "app_theme": self.defaults.app_theme,
                "avatar_color": self.defaults.avatar_color,
                "custom_accent_color": self.defaults.custom_accent_color,
                "update_server_url": self.defaults.update_server_url,
            },
            "updates": {
                "enabled": self.updates.enabled,
                "github_repo": self.updates.github_repo,
                "version_url": self.updates.version_url,
                "auto_backup_before_update": self.updates.auto_backup_before_update,
                "update_token_configured": bool(self.updates.update_token),
            },
        }


def _build_section(cls, raw: dict[str, Any] | None):
    if not raw:
        return cls()
    valid_fields = {f.name for f in cls.__dataclass_fields__.values()}
    filtered = {k: v for k, v in raw.items() if k in valid_fields}
    return cls(**filtered)


def load_config(
    config_path: str | Path | None = None,
    mode_override: str | None = None,
    port_override: int | None = None,
    host_override: str | None = None,
) -> AppConfig:
    """Carica config.toml e applica eventuali override da CLI o variabili d'ambiente."""
    env_path = os.getenv("DIAMOND_CONFIG")
    resolved_path = Path(config_path or env_path or (BASE_DIR / "config.toml"))
    if not resolved_path.is_absolute():
        resolved_path = (BASE_DIR / resolved_path).resolve()

    data: dict[str, Any] = {}
    if resolved_path.exists():
        with resolved_path.open("rb") as f:
            data = tomllib.load(f)

    cfg = AppConfig(
        config_path=resolved_path,
        server=_build_section(ServerConfig, data.get("server")),
        logging=_build_section(LoggingConfig, data.get("logging")),
        admin=_build_section(AdminConfig, data.get("admin")),
        security=_build_section(SecurityConfig, data.get("security")),
        database=_build_section(DatabaseConfig, data.get("database")),
        defaults=_build_section(DefaultsConfig, data.get("defaults")),
        updates=_build_section(UpdatesConfig, data.get("updates")),
    )

    # Override da variabili d'ambiente
    env_mode = os.getenv("DIAMOND_MODE")
    if env_mode:
        cfg.server.mode = env_mode.strip().lower()
    env_log = os.getenv("DIAMOND_LOGGING_ENABLED")
    if env_log is not None:
        cfg.logging.enabled = env_log.strip().lower() in {"1", "true", "yes", "on"}
    env_db = os.getenv("DIAMOND_DB_PATH")
    if env_db:
        cfg.database.path = env_db

    # Override da CLI
    if mode_override:
        cfg.server.mode = mode_override.strip().lower()
    if port_override is not None:
        cfg.server.port = int(port_override)
    if host_override:
        cfg.server.host = host_override.strip()

    # Normalizza mode
    if cfg.server.mode not in {"debug", "production"}:
        cfg.server.mode = "production"

    # Normalizza email admin
    cfg.admin.email = cfg.admin.email.strip().lower()

    return cfg


def persist_admin_password_in_toml(cfg: AppConfig, new_password: str) -> bool:
    """Aggiorna solo la riga password nella sezione [admin] di config.toml preservando commenti e struttura."""
    path = cfg.config_path
    if not path.exists():
        return False
    try:
        lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    except OSError:
        return False

    escaped = new_password.replace("\\", "\\\\").replace('"', '\\"')
    in_admin = False
    replaced = False
    out: list[str] = []
    section_re = re.compile(r"^\s*\[([^\]]+)\]\s*$")
    pw_re = re.compile(r'^(\s*password\s*=\s*).*?(\r?\n?)$')

    for line in lines:
        m_sec = section_re.match(line)
        if m_sec:
            in_admin = m_sec.group(1).strip().lower() == "admin"
            out.append(line)
            continue
        if in_admin and not replaced:
            m_pw = pw_re.match(line)
            if m_pw:
                out.append(f'{m_pw.group(1)}"{escaped}"{m_pw.group(2)}')
                replaced = True
                continue
        out.append(line)

    if not replaced:
        return False
    try:
        path.write_text("".join(out), encoding="utf-8")
        cfg.admin.password = new_password
        return True
    except OSError:
        return False
