"""Gestione Avatar Profilo (PNG 256x256, 11 preset mesh-gradient ufficiali, RGB e validazione binaria)."""

from __future__ import annotations

import hashlib
import io
import math
import re
from typing import Any

from PIL import Image, ImageFilter


MAX_AVATAR_BYTES = 2 * 1024 * 1024  # 2 MB come da specifica

# I 11 stili Mesh-Gradient ufficiali di AvatarWaveDrawable.java
# Ordinati come: deepTopRight -> midAura (primario RGB) -> brightBottomLeft
OFFICIAL_AVATAR_PRESETS: list[dict[str, Any]] = [
    {"id": 0, "name": "Orchid Radiance",    "palette": ["#2E0854", "#800080", "#DA70D6"]},
    {"id": 1, "name": "Neon Lime Pulse",    "palette": ["#002200", "#008000", "#39FF14"]},
    {"id": 2, "name": "Onyx Magenta",       "palette": ["#0A0A0A", "#FF00FF", "#FFFF00"]},
    {"id": 3, "name": "Burnt Peach",        "palette": ["#4E2C23", "#E2725B", "#FFDAB9"]},
    {"id": 4, "name": "Lavender Violet",    "palette": ["#240A24", "#9932CC", "#E6E6FA"]},
    {"id": 5, "name": "Blue Slate",         "palette": ["#0A0A0A", "#536878", "#E5E4E2"]},
    {"id": 6, "name": "Inferno Periwinkle", "palette": ["#AA0003", "#BFB4DC", "#FAFBFD"]},
    {"id": 7, "name": "Magenta Flame",      "palette": ["#C71585", "#FFB6C1", "#FFF0F5"]},
    {"id": 8, "name": "Dark Wine Linen",    "palette": ["#6F1D1B", "#ADBDAB", "#F0E5DE"]},
    {"id": 9, "name": "Indigo Velvet",      "palette": ["#0B0B0D", "#4B0082", "#8A2BE2"]},
    {"id": 10, "name": "Crimson Neon",      "palette": ["#240060", "#DB123C", "#ADFF30"]},
]

_HEX_RE = re.compile(r"^#?([0-9a-fA-F]{6})$")


def sha256_hex(data: bytes) -> str:
    """SHA-256 esadecimale minuscolo identico al client Android."""
    return hashlib.sha256(data).hexdigest()


def normalize_hex(value: str, fallback: str = "#2563EB") -> str:
    m = _HEX_RE.match(str(value or "").strip())
    if not m:
        return fallback
    return f"#{m.group(1).upper()}"


def hex_to_rgb(hex_color: str, fallback: tuple[int, int, int] = (37, 99, 235)) -> list[int]:
    m = _HEX_RE.match(str(hex_color or "").strip())
    if not m:
        return [fallback[0], fallback[1], fallback[2]]
    h = m.group(1)
    return [int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)]


def rgb_to_hex(rgb: list[int] | tuple[int, int, int]) -> str:
    r = max(0, min(255, int(rgb[0])))
    g = max(0, min(255, int(rgb[1])))
    b = max(0, min(255, int(rgb[2])))
    return f"#{r:02X}{g:02X}{b:02X}"


def parse_rgb(raw: Any) -> list[int] | None:
    if isinstance(raw, (list, tuple)) and len(raw) == 3:
        try:
            return [max(0, min(255, int(raw[0]))), max(0, min(255, int(raw[1]))), max(0, min(255, int(raw[2])))]
        except (TypeError, ValueError):
            return None
    return None


def derive_palette_from_rgb(rgb: list[int] | tuple[int, int, int]) -> list[str]:
    """Deriva una palette armoniosa a 3 toni [deepTopRight, midAura, brightBottomLeft] da un colore RGB."""
    r, g, b = max(0, min(255, int(rgb[0]))), max(0, min(255, int(rgb[1]))), max(0, min(255, int(rgb[2])))
    deep = [int(r * 0.32), int(g * 0.28), int(b * 0.38)]
    mid = [r, g, b]
    light = [
        min(255, int(r + (255 - r) * 0.62)),
        min(255, int(g + (255 - g) * 0.62)),
        min(255, int(b + (255 - b) * 0.62)),
    ]
    return [rgb_to_hex(deep), rgb_to_hex(mid), rgb_to_hex(light)]


def detect_image_mime(data: bytes) -> str | None:
    """Valida dimensione (<= 2 MB) e magic bytes di PNG, JPEG o WebP."""
    if not data or len(data) > MAX_AVATAR_BYTES:
        return None
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def render_mesh_avatar_png(palette_hex: list[str], size: int = 256) -> bytes:
    """
    Genera un'immagine PNG 256x256 RGBA full-bleed (senza iniziali e senza maschera circolare)
    con mesh-gradient morbido a 3 colori: deepTopRight -> midAura -> brightBottomLeft.
    """
    if len(palette_hex) < 3:
        mid_rgb = hex_to_rgb(palette_hex[0] if palette_hex else "#2563EB")
        palette_hex = derive_palette_from_rgb(mid_rgb)

    c_deep = hex_to_rgb(palette_hex[0])
    c_mid = hex_to_rgb(palette_hex[1])
    c_light = hex_to_rgb(palette_hex[2])

    # Render ad alta velocita su griglia 64x64 con interpolazione morbida multi-aura, poi upscale bicubico a 256x256
    grid = 64
    small = Image.new("RGBA", (grid, grid))
    px = small.load()

    # 3 centri morbidi stile AvatarWaveDrawable: alto-destra (deep), centro-onda (mid), basso-sinistra (light)
    p_deep = (0.86, 0.14)
    p_mid = (0.48, 0.48)
    p_light = (0.14, 0.88)

    for y in range(grid):
        ny = y / (grid - 1)
        for x in range(grid):
            nx = x / (grid - 1)
            # Leggera onda sinusoidale per dare organicita al gradiente mesh
            wave = 0.06 * math.sin((nx + ny) * math.pi * 1.5)

            d_deep = ((nx - p_deep[0]) ** 2 + (ny - p_deep[1]) ** 2) + 0.08
            d_mid = ((nx - p_mid[0] - wave) ** 2 + (ny - p_mid[1] + wave) ** 2) + 0.12
            d_light = ((nx - p_light[0]) ** 2 + (ny - p_light[1]) ** 2) + 0.09

            w1 = 1.0 / (d_deep ** 1.35)
            w2 = 1.15 / (d_mid ** 1.25)
            w3 = 1.05 / (d_light ** 1.35)
            w_sum = w1 + w2 + w3

            r = int(round((c_deep[0] * w1 + c_mid[0] * w2 + c_light[0] * w3) / w_sum))
            g = int(round((c_deep[1] * w1 + c_mid[1] * w2 + c_light[1] * w3) / w_sum))
            b = int(round((c_deep[2] * w1 + c_mid[2] * w2 + c_light[2] * w3) / w_sum))
            px[x, y] = (
                max(0, min(255, r)),
                max(0, min(255, g)),
                max(0, min(255, b)),
                255,
            )

    img = small.resize((size, size), resample=Image.Resampling.BICUBIC)
    img = img.filter(ImageFilter.GaussianBlur(radius=2.0))
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def normalize_web_upload_to_png(raw: bytes, size: int = 256) -> tuple[bytes, list[int], list[str]]:
    """
    Valida un'immagine caricata dal portale web (PNG/JPEG/WebP <= 2 MB),
    la ritaglia al centro in quadrato 256x256 RGBA full-bleed PNG ed estrae il colore medio RGB.
    """
    mime = detect_image_mime(raw)
    if not mime:
        raise ValueError("Formato immagine non valido o file superiore a 2 MB.")

    try:
        with Image.open(io.BytesIO(raw)) as im:
            im = im.convert("RGBA")
            w, h = im.size
            side = min(w, h)
            left = (w - side) // 2
            top = (h - side) // 2
            cropped = im.crop((left, top, left + side, top + side))
            resized = cropped.resize((size, size), resample=Image.Resampling.LANCZOS)

            # Calcola colore medio RGB (utile come fallback avatar_color / avatar_rgb)
            tiny = resized.convert("RGB").resize((1, 1), resample=Image.Resampling.BOX)
            avg_rgb = list(tiny.getpixel((0, 0)))

            buf = io.BytesIO()
            resized.save(buf, format="PNG", optimize=True)
            png_bytes = buf.getvalue()
    except Exception as exc:
        raise ValueError("Impossibile decodificare l'immagine caricata.") from exc

    return png_bytes, avg_rgb, derive_palette_from_rgb(avg_rgb)
