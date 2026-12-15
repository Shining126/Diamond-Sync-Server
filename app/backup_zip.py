"""Import/Export pacchetti backup NamaStefano_Backup_YYYYMMDD_HHmm.zip (config.conf + stock.xlsx)."""

from __future__ import annotations

import io
import zipfile
from datetime import datetime, timezone
from typing import Any

from openpyxl import Workbook, load_workbook


STOCK_HEADERS = ["Codice Prodotto", "Nome Telefono", "Memoria", "Colore", "Quantita"]


def build_conf_string(profile: dict[str, Any]) -> str:
    """Genera il contenuto UTF-8 chiave=valore compatibile con PrefsManager.exportConfString()."""
    if profile.get("conf_snapshot"):
        return str(profile["conf_snapshot"])

    custom_brands_csv = ",".join(profile.get("custom_brands") or [])
    lines = [
        f"user_first_name={profile.get('first_name', '')}",
        f"user_last_name={profile.get('last_name', '')}",
        f"user_email={profile.get('email', '')}",
        f"user_avatar_seed={profile.get('avatar_seed', 0)}",
        f"user_avatar_color={profile.get('avatar_color', '#2563EB')}",
        f"active_brand={profile.get('active_brand', 'Google')}",
        f"custom_brands={custom_brands_csv}",
        f"app_theme={profile.get('app_theme', 'auto')}",
        f"custom_accent_color={profile.get('custom_accent_color', '#2563EB')}",
        f"auto_check_update={'true' if profile.get('auto_check_update', True) else 'false'}",
        f"update_server_url={profile.get('update_server_url', '')}",
        f"logging_enabled={'true' if profile.get('logging_enabled', True) else 'false'}",
        f"cheat_pdf_enabled={'true' if profile.get('cheat_pdf_enabled', False) else 'false'}",
        f"privacy_consent_accepted={'true' if profile.get('privacy_consent_accepted', False) else 'false'}",
        f"sync_gemini_api_key={'true' if profile.get('sync_gemini_api_key', False) else 'false'}",
    ]
    if profile.get("sync_gemini_api_key") and profile.get("gemini_api_key"):
        lines.append(f"gemini_api_key={profile['gemini_api_key']}")
    return "\n".join(lines) + "\n"


def parse_conf_string(conf_text: str) -> dict[str, Any]:
    """Converte config.conf (chiave=valore) nel dizionario profilo per update_user_profile."""
    raw: dict[str, str] = {}
    for line in conf_text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        k, v = stripped.split("=", 1)
        raw[k.strip()] = v.strip()

    def _bool(key: str, default: bool = False) -> bool:
        val = raw.get(key)
        if val is None:
            return default
        return val.lower() in {"true", "1", "yes", "on"}

    payload: dict[str, Any] = {"conf_snapshot": conf_text}
    if "user_first_name" in raw:
        payload["first_name"] = raw["user_first_name"]
    if "user_last_name" in raw:
        payload["last_name"] = raw["user_last_name"]
    if "user_avatar_seed" in raw:
        try:
            payload["avatar_seed"] = int(raw["user_avatar_seed"])
        except ValueError:
            pass
    if "user_avatar_color" in raw:
        payload["avatar_color"] = raw["user_avatar_color"]
    if "active_brand" in raw:
        payload["active_brand"] = raw["active_brand"]
    if "custom_brands" in raw:
        payload["custom_brands"] = [b.strip() for b in raw["custom_brands"].split(",") if b.strip()]
    if "app_theme" in raw:
        payload["app_theme"] = raw["app_theme"]
    if "custom_accent_color" in raw:
        payload["custom_accent_color"] = raw["custom_accent_color"]
    if "auto_check_update" in raw:
        payload["auto_check_update"] = _bool("auto_check_update", True)
    if "update_server_url" in raw:
        payload["update_server_url"] = raw["update_server_url"]
    if "logging_enabled" in raw:
        payload["logging_enabled"] = _bool("logging_enabled", True)
    if "cheat_pdf_enabled" in raw:
        payload["cheat_pdf_enabled"] = _bool("cheat_pdf_enabled", False)
    if "privacy_consent_accepted" in raw:
        payload["privacy_consent_accepted"] = _bool("privacy_consent_accepted", False)
    if "sync_gemini_api_key" in raw:
        payload["sync_gemini_api_key"] = _bool("sync_gemini_api_key", False)
        if payload["sync_gemini_api_key"] and "gemini_api_key" in raw:
            payload["gemini_api_key"] = raw["gemini_api_key"]
        elif not payload["sync_gemini_api_key"]:
            payload["gemini_api_key"] = ""
    return payload


def export_backup_zip(profile: dict[str, Any], stock_items: list[dict[str, Any]]) -> tuple[bytes, str]:
    """Crea il pacchetto NamaStefano_Backup_YYYYMMDD_HHmm.zip con config.conf e stock.xlsx."""
    wb = Workbook()
    ws = wb.active
    ws.title = "Stock"
    ws.append(STOCK_HEADERS)

    for item in stock_items:
        ws.append(
            [
                str(item.get("codice_prodotto") or ""),
                str(item.get("nome_telefono") or ""),
                str(item.get("memoria") or ""),
                str(item.get("colore") or ""),
                int(item.get("quantita") or 0),
            ]
        )

    xlsx_buf = io.BytesIO()
    wb.save(xlsx_buf)
    xlsx_bytes = xlsx_buf.getvalue()

    conf_bytes = build_conf_string(profile).encode("utf-8")

    zip_buf = io.BytesIO()
    with zipfile.ZipFile(zip_buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("config.conf", conf_bytes)
        zf.writestr("stock.xlsx", xlsx_bytes)

    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M")
    filename = f"NamaStefano_Backup_{stamp}.zip"
    return zip_buf.getvalue(), filename


def import_backup_zip(zip_bytes: bytes) -> tuple[dict[str, Any] | None, list[dict[str, Any]] | None]:
    """Estrae config.conf e/o stock.xlsx da un archivio .zip NamaStefano."""
    profile_patch: dict[str, Any] | None = None
    items: list[dict[str, Any]] | None = None

    with zipfile.ZipFile(io.BytesIO(zip_bytes), mode="r") as zf:
        names = {n.lower(): n for n in zf.namelist()}

        if "config.conf" in names:
            conf_text = zf.read(names["config.conf"]).decode("utf-8", errors="replace")
            profile_patch = parse_conf_string(conf_text)

        if "stock.xlsx" in names:
            xlsx_raw = zf.read(names["stock.xlsx"])
            wb = load_workbook(io.BytesIO(xlsx_raw), read_only=True, data_only=True)
            ws = wb["Stock"] if "Stock" in wb.sheetnames else wb.active
            rows = list(ws.iter_rows(values_only=True))
            items = []
            for row in rows[1:]:  # salta riga 1 intestazioni
                if not row or not row[0]:
                    continue
                codice = str(row[0]).strip()
                nome = str(row[1]).strip() if len(row) > 1 and row[1] is not None else ""
                memoria = str(row[2]).strip() if len(row) > 2 and row[2] is not None else ""
                colore = str(row[3]).strip() if len(row) > 3 and row[3] is not None else ""
                try:
                    qty = max(0, int(row[4])) if len(row) > 4 and row[4] is not None else 0
                except (TypeError, ValueError):
                    qty = 0
                items.append(
                    {
                        "codice_prodotto": codice,
                        "nome_telefono": nome,
                        "memoria": memoria,
                        "colore": colore,
                        "quantita": qty,
                    }
                )
            wb.close()

    return profile_patch, items
