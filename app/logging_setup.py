"""Sistema di logging configurabile (abilitabile/disabilitabile, Debug vs Production, rotazione file e mascheramento segreti)."""

from __future__ import annotations

import logging
import re
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

from app.config import AppConfig


SENSITIVE_KEYS = {
    "password",
    "new_password",
    "old_password",
    "password_hash",
    "token",
    "access_token",
    "authorization",
    "gemini_api_key",
    "gemini_api_key_enc",
    "jwt_secret",
    "encryption_key",
    "session_secret",
}

_SENSITIVE_TEXT_PATTERNS = [
    (
        re.compile(r'("?(?:password|gemini_api_key|token)"?\s*:\s*")([^"]*)(")', re.IGNORECASE),
        r"\1***REDACTED***\3",
    ),
    (
        re.compile(r'(\b(?:password|gemini_api_key|token)\s*=\s*)([^\s&"\'\\]+)', re.IGNORECASE),
        r"\1***REDACTED***",
    ),
    (re.compile(r"(Bearer\s+)([A-Za-z0-9\-_\.=]+)", re.IGNORECASE), r"\1***REDACTED***"),
    (re.compile(r"\bAIza[0-9A-Za-z\-_]{10,}\b"), "***REDACTED_API_KEY***"),
]


def redact_dict(data: Any) -> Any:
    """Oscura ricorsivamente campi sensibili prima di scriverli nei log di debug."""
    if isinstance(data, dict):
        result = {}
        for k, v in data.items():
            if str(k).lower() in SENSITIVE_KEYS:
                result[k] = "***REDACTED***" if v else ""
            else:
                result[k] = redact_dict(v)
        return result
    if isinstance(data, list):
        return [redact_dict(item) for item in data]
    return data


def redact_text(text: str, max_len: int = 1200) -> str:
    """Oscura credenziali o token da stringhe raw (es. body HTTP in modalita debug)."""
    cleaned = text
    for pattern, repl in _SENSITIVE_TEXT_PATTERNS:
        cleaned = pattern.sub(repl, cleaned)
    if len(cleaned) > max_len:
        return cleaned[:max_len] + f"... [troncato, {len(cleaned)} caratteri totali]"
    return cleaned


def setup_logging(cfg: AppConfig) -> logging.Logger:
    """Configura il logger principale del server in base a config.toml."""
    logger = logging.getLogger("diamond_sync")
    # Pulisce eventuali handler precedenti (utile nei test o reload)
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        try:
            handler.close()
        except Exception:
            pass

    logger.propagate = False

    if not cfg.logging.enabled:
        logger.setLevel(logging.CRITICAL + 10)
        logger.addHandler(logging.NullHandler())
        return logger

    level_name = cfg.active_log_level
    level = getattr(logging, level_name, logging.INFO)
    logger.setLevel(level)

    if cfg.server.is_debug:
        fmt = "%(asctime)s | %(levelname)-8s | %(name)s:%(funcName)s:%(lineno)d | %(message)s"
    else:
        fmt = "%(asctime)s | %(levelname)-8s | %(message)s"

    formatter = logging.Formatter(fmt=fmt, datefmt="%Y-%m-%d %H:%M:%S")

    if cfg.logging.log_to_console:
        console_handler = logging.StreamHandler()
        console_handler.setLevel(level)
        console_handler.setFormatter(formatter)
        logger.addHandler(console_handler)

    if cfg.logging.log_to_file:
        log_path = cfg.log_file_path
        log_path.parent.mkdir(parents=True, exist_ok=True)
        file_handler = RotatingFileHandler(
            filename=str(log_path),
            maxBytes=max(65536, int(cfg.logging.max_bytes)),
            backupCount=max(1, int(cfg.logging.backup_count)),
            encoding="utf-8",
        )
        file_handler.setLevel(level)
        file_handler.setFormatter(formatter)
        logger.addHandler(file_handler)

    if not logger.handlers:
        logger.addHandler(logging.NullHandler())

    logger.info(
        "Logging inizializzato | mode=%s | level=%s | file=%s",
        cfg.server.mode,
        level_name,
        str(cfg.log_file_path) if cfg.logging.log_to_file else "disabilitato",
    )
    return logger


def read_recent_logs(log_path: Path, lines: int = 200, level_filter: str = "ALL") -> list[str]:
    """Legge in modo efficiente le ultime N righe dal file di log (max 512 KB dalla coda)."""
    if not log_path.exists():
        return []
    try:
        file_size = log_path.stat().st_size
        max_read = 512 * 1024
        with log_path.open("rb") as f:
            if file_size > max_read:
                f.seek(file_size - max_read)
                # Scarta la prima riga potenzialmente troncata a meta
                f.readline()
            chunk = f.read().decode("utf-8", errors="replace")
        all_lines = chunk.splitlines()
    except OSError:
        return []

    filtered = [line.rstrip("\r\n") for line in all_lines]
    if level_filter and level_filter.upper() != "ALL":
        needle = f"| {level_filter.upper()}"
        filtered = [line for line in filtered if needle in line]

    return filtered[-max(1, min(lines, 2000)):]
