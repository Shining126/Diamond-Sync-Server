"""Entrypoint principale per avviare Diamond Sync Server v1.0.0."""

from __future__ import annotations

import argparse
import sys

import uvicorn

from app import APP_VERSION
from app.config import load_config
from app.logging_setup import setup_logging
from app.main import create_app
from app.updater import apply_git_update, check_github_release


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=f"Diamond Sync Server v{APP_VERSION} — Backend Python per NamaStefano"
    )
    parser.add_argument(
        "--config",
        default=None,
        help="Percorso al file di configurazione TOML (default: config.toml)",
    )
    parser.add_argument(
        "--mode",
        choices=["debug", "production"],
        default=None,
        help="Sovrascrive server.mode definito in config.toml",
    )
    parser.add_argument(
        "--host",
        default=None,
        help="Sovrascrive server.host definito in config.toml",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help="Sovrascrive server.port definito in config.toml",
    )
    parser.add_argument(
        "--check-update",
        action="store_true",
        help="Verifica l'ultima versione su GitHub Releases ed esce",
    )
    parser.add_argument(
        "--update",
        action="store_true",
        help="Esegue il backup del DB e aggiorna il server da GitHub (modalita headless/CLI)",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    cfg = load_config(
        config_path=args.config,
        mode_override=args.mode,
        port_override=args.port,
        host_override=args.host,
    )

    if args.check_update:
        info = check_github_release(cfg)
        print(f"Versione attuale: {info.get('current_version')}")
        print(f"Ultima release:   {info.get('latest_version', 'n/d')}")
        print(f"Aggiornamento:    {'DISPONIBILE' if info.get('update_available') else 'Aggiornato'}")
        if info.get("message"):
            print(f"Dettagli:         {info['message']}")
        sys.exit(0 if info.get("ok") else 1)

    if args.update:
        logger = setup_logging(cfg)
        res = apply_git_update(cfg, logger)
        print(res.get("message", ""))
        if res.get("log"):
            print(res["log"])
        sys.exit(0 if res.get("ok") else 1)

    application = create_app(cfg)

    scheme = "https" if cfg.server.ssl_enabled else "http"
    display_host = "127.0.0.1" if cfg.server.host in {"0.0.0.0", "::"} else cfg.server.host

    print("=" * 68)
    print(f"  Diamond Sync Server v{APP_VERSION} | Modalita: {cfg.server.mode.upper()}")
    print(f"  Configurazione: {cfg.config_path}")
    print(f"  Logging server: {'ATTIVO (' + cfg.active_log_level + ')' if cfg.logging.enabled else 'DISATTIVATO'}")
    print(f"  Portale Utente: {scheme}://{display_host}:{cfg.server.port}/portal")
    print(f"  Registrazione:  {scheme}://{display_host}:{cfg.server.port}/register")
    if cfg.admin.enabled:
        print(f"  Dashboard Admin:{scheme}://{display_host}:{cfg.server.port}/admin")
    if cfg.server.is_debug and cfg.server.enable_api_docs_in_debug:
        print(f"  API Docs:       {scheme}://{display_host}:{cfg.server.port}/docs")
    print("=" * 68)

    uvicorn_kwargs = {
        "host": cfg.server.host,
        "port": cfg.server.port,
        "log_level": cfg.active_log_level.lower() if cfg.logging.enabled else "critical",
        "access_log": False,  # gestito dal nostro RequestObservabilityMiddleware
    }
    if cfg.server.ssl_enabled:
        if not cfg.server.ssl_certfile or not cfg.server.ssl_keyfile:
            print("ERRORE: ssl_enabled=true richiede ssl_certfile e ssl_keyfile in config.toml", file=sys.stderr)
            sys.exit(1)
        uvicorn_kwargs["ssl_certfile"] = cfg.server.ssl_certfile
        uvicorn_kwargs["ssl_keyfile"] = cfg.server.ssl_keyfile

    uvicorn.run(application, **uvicorn_kwargs)


if __name__ == "__main__":
    main()
