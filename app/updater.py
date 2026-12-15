"""Controllo aggiornamenti tramite version.json (version + build) e auto-aggiornamento sicuro del server."""

from __future__ import annotations

import json
import logging
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app import APP_BUILD, APP_VERSION
from app.config import BASE_DIR, AppConfig


def parse_semver(version: str) -> tuple[int, ...]:
    """Converte una stringa versione (es. 'v1.2.3' o '1.2.3') in tupla confrontabile."""
    cleaned = str(version or "").strip().lstrip("vV")
    nums = re.findall(r"\d+", cleaned)
    if not nums:
        return (0, 0, 0)
    parts = [int(n) for n in nums[:4]]
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts)


def is_newer_version(
    latest_version: str,
    current_version: str = APP_VERSION,
    latest_build: int | None = None,
    current_build: int = APP_BUILD,
) -> bool:
    """Ritorna True se il numero di build remoto è maggiore oppure la versione semver è superiore."""
    if latest_build is not None and int(latest_build) > int(current_build):
        return True
    return parse_semver(latest_version) > parse_semver(current_version)


def is_git_install() -> bool:
    return (not getattr(sys, "frozen", False)) and (BASE_DIR / ".git").exists()


def _http_get_json(url: str, timeout: int) -> dict[str, Any]:
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/json",
            "User-Agent": f"DiamondSyncServer/{APP_VERSION}",
            "Cache-Control": "no-cache",
        },
    )
    with urllib.request.urlopen(req, timeout=max(3, timeout)) as resp:
        return json.loads(resp.read().decode("utf-8"))


def check_github_release(cfg: AppConfig) -> dict[str, Any]:
    """Controlla l'ultima versione leggendo esclusivamente il file remoto version.json."""
    repo = cfg.updates.github_repo.strip().strip("/")
    repo_url = f"https://github.com/{repo}"
    version_url = (cfg.updates.version_url or "").strip()
    timeout = max(3, int(cfg.updates.check_timeout_seconds))
    install_mode = (
        "git"
        if is_git_install()
        else ("frozen" if getattr(sys, "frozen", False) else "source")
    )

    if not version_url:
        return {
            "ok": False,
            "source": "version.json",
            "current_version": APP_VERSION,
            "current_build": APP_BUILD,
            "install_mode": install_mode,
            "can_self_update": install_mode == "git",
            "message": "Imposta [updates].version_url in config.toml.",
        }

    try:
        data = _http_get_json(version_url, timeout)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return {
                "ok": False,
                "source": "version.json",
                "version_url": version_url,
                "current_version": APP_VERSION,
                "current_build": APP_BUILD,
                "install_mode": install_mode,
                "can_self_update": install_mode == "git",
                "repo_url": repo_url,
                "message": "File version.json non ancora presente sul repository remoto (fai push del file su GitHub).",
            }
        return {
            "ok": False,
            "source": "version.json",
            "version_url": version_url,
            "current_version": APP_VERSION,
            "current_build": APP_BUILD,
            "install_mode": install_mode,
            "can_self_update": install_mode == "git",
            "repo_url": repo_url,
            "message": f"Impossibile leggere version.json (HTTP {exc.code}).",
        }
    except Exception as exc:
        return {
            "ok": False,
            "source": "version.json",
            "version_url": version_url,
            "current_version": APP_VERSION,
            "current_build": APP_BUILD,
            "install_mode": install_mode,
            "can_self_update": install_mode == "git",
            "repo_url": repo_url,
            "message": f"Errore di connessione verso version.json: {exc}",
        }

    remote_ver = str(data.get("version") or APP_VERSION).strip().lstrip("vV")
    try:
        remote_build = int(data.get("build") or 0)
    except (TypeError, ValueError):
        remote_build = 0

    downloads = data.get("downloads") or {}
    assets = []
    if isinstance(downloads, dict):
        labels = {
            "windows_msi": "Windows Installer (.msi)",
            "windows_portable": "Windows Portable (.zip)",
            "linux_deb": "Linux Debian/Ubuntu (.deb)",
            "linux_script": "Linux Installer (install.sh)",
        }
        for key, url in downloads.items():
            if url:
                assets.append({"name": labels.get(key, key), "download_url": str(url)})

    return {
        "ok": True,
        "source": "version.json",
        "version_url": version_url,
        "current_version": APP_VERSION,
        "current_build": APP_BUILD,
        "latest_version": remote_ver,
        "latest_build": remote_build,
        "update_available": is_newer_version(
            remote_ver, APP_VERSION, latest_build=remote_build, current_build=APP_BUILD
        ),
        "published_at": str(data.get("released_at") or ""),
        "release_notes": str(data.get("changelog") or ""),
        "release_url": str(data.get("release_url") or f"{repo_url}/releases"),
        "repo_url": repo_url,
        "assets": assets,
        "install_mode": install_mode,
        "can_self_update": install_mode == "git",
    }


def backup_database_before_update(cfg: AppConfig) -> Path | None:
    """Crea una copia di sicurezza timestampata del database SQLite prima dell'aggiornamento."""
    db_file = cfg.db_file
    if not db_file.exists():
        return None
    cfg.backup_path.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    dest = cfg.backup_path / f"pre_update_v{APP_VERSION}_b{APP_BUILD}_{stamp}.db"
    shutil.copy2(db_file, dest)
    return dest


def apply_git_update(cfg: AppConfig, logger: logging.Logger) -> dict[str, Any]:
    """
    Aggiorna un'installazione Git eseguendo:
    1) Backup automatico del DB SQLite
    2) git fetch --tags && git pull --ff-only
    3) Aggiornamento dipendenze pip nel virtualenv attivo
    """
    if not is_git_install():
        return {
            "ok": False,
            "message": (
                "Auto-aggiornamento automatico disponibile solo per installazioni Git/sorgente. "
                "Per installer .msi (Windows) o pacchetto .deb (Linux), scarica la nuova release dai link qui sopra."
            ),
        }

    backup_file: Path | None = None
    if cfg.updates.auto_backup_before_update:
        backup_file = backup_database_before_update(cfg)
        if backup_file:
            logger.info("Backup DB pre-aggiornamento creato: %s", backup_file)

    steps_log: list[str] = []

    def _run(cmd: list[str]) -> tuple[int, str]:
        proc = subprocess.run(
            cmd,
            cwd=str(BASE_DIR),
            capture_output=True,
            text=True,
            timeout=120,
        )
        out = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
        return proc.returncode, out

    code, out = _run(["git", "fetch", "--tags"])
    steps_log.append(f"$ git fetch --tags (exit={code})\n{out}")
    if code != 0:
        logger.error("Aggiornamento fallito in git fetch: %s", out)
        return {"ok": False, "message": "Errore durante git fetch.", "log": "\n\n".join(steps_log)}

    code, out = _run(["git", "pull", "--ff-only"])
    steps_log.append(f"$ git pull --ff-only (exit={code})\n{out}")
    if code != 0:
        logger.error("Aggiornamento fallito in git pull: %s", out)
        return {
            "ok": False,
            "message": "Impossibile aggiornare automaticamente (verifica modifiche locali o branch).",
            "log": "\n\n".join(steps_log),
        }

    req_file = BASE_DIR / "requirements.txt"
    if req_file.exists():
        code, out = _run([sys.executable, "-m", "pip", "install", "-r", str(req_file)])
        steps_log.append(f"$ pip install -r requirements.txt (exit={code})\n{out[-800:]}")
        if code != 0:
            logger.error("Aggiornamento dipendenze pip fallito: %s", out)
            return {
                "ok": False,
                "message": "Codice aggiornato ma errore nell'installazione dipendenze pip.",
                "log": "\n\n".join(steps_log),
            }

    logger.info("Aggiornamento Git completato con successo.")
    return {
        "ok": True,
        "restart_required": True,
        "backup_file": str(backup_file) if backup_file else None,
        "message": "Aggiornamento completato! Riavvia il server per attivare la nuova versione.",
        "log": "\n\n".join(steps_log),
    }
