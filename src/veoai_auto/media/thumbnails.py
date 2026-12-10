"""Generador agnóstico de portadas/miniaturas 16:9 (Largos) y 9:16 (Shorts).

Soporta:
- Motor principal HTML/CSS -> PNG (Playwright Chromium) con fallback automático a Pillow (PIL).
- Dos orígenes de imagen base:
  1) `keyframes`: reutiliza los mejores keyframes locales del proyecto a costo $0.
  2) `flow`: genera imágenes base dedicadas en Google Flow (0 créditos de imagen) desde
     `prompts/thumbnail_16x9.md` o `--bg-prompt` manual, con caché local en `thumbnails/bg_*.png`.
- Variantes automáticas:
  - Episodios largos (`16:9`, 1280x720): 3 variantes A/B/C (`thumb_A_16x9.png`..`thumb_C_16x9.png`).
  - Shorts (`9:16`, 1080x1920): 1 portada (`cover_9x16.png`).
- Identidad visual agnóstica y configurable vía CLI o `thumbnail_config.json`.
"""

from __future__ import annotations

import base64
import html
import json
import mimetypes
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from veoai_auto.accounts.failover import FlowFailoverExecutor
from veoai_auto.core.workspace import WorkspacePaths
from veoai_auto.flow.adapter import AspectRatio, ImageRequest

DEFAULT_PALETTE: Dict[str, str] = {
    "white": "#FFFFFF",
    "amber": "#F5B800",
    "cyan": "#00E5FF",
    "red": "#E11D48",
    "dark_bg": "#070B12",
    "plate_dark": "#0F172A",
}

DIMENSIONS: Dict[str, Tuple[int, int]] = {
    "16:9": (1280, 720),
    "9:16": (1080, 1920),
}


@dataclass
class ThumbnailBrandConfig:
    """Identidad visual configurable por canal/proyecto (agnóstica por defecto)."""

    tag: str = ""
    default_accent: str = "amber"
    badge_style: str = "red"
    logo_path: Optional[Path] = None
    palette: Dict[str, str] = field(default_factory=lambda: dict(DEFAULT_PALETTE))


@dataclass
class ThumbnailSpec:
    """Especificación individual de una portada a renderizar."""

    image_path: Path
    output_path: Path
    fmt: str = "16:9"
    line1: str = ""
    line2: str = ""
    accent: str = "amber"
    badge: str = ""
    badge_style: str = "red"
    tag: str = ""
    logo_path: Optional[Path] = None
    arrow: str = "none"
    focus_x: int = 68
    focus_y: int = 48
    vignette_strength: float = 0.90
    palette: Dict[str, str] = field(default_factory=lambda: dict(DEFAULT_PALETTE))


@dataclass
class ThumbnailVariantPlan:
    """Plan de una variante automática de portada para un episodio o short."""

    variant_id: str
    fmt: str
    output_path: Path
    line1: str
    line2: str
    accent: str = "amber"
    badge: str = ""
    arrow: str = "none"
    suggested_scene: Optional[str] = None
    bg_prompt: Optional[str] = None


@dataclass
class ThumbnailResult:
    """Resultado de generación de una portada."""

    variant_id: str
    output_path: Path
    image_source: Path
    source_mode: str  # "keyframes" | "flow" | "manual"
    engine: str       # "playwright" | "pillow" | "cached"
    cached: bool = False


def load_brand_config(
    work_dir: Optional[Path] = None,
    config_path: Optional[Path] = None,
) -> ThumbnailBrandConfig:
    """Carga configuración visual desde `thumbnail_config.json` o infiere defaults agnósticos."""
    candidates: List[Path] = []
    if config_path is not None:
        candidates.append(config_path.expanduser().resolve())
    if work_dir is not None:
        root = work_dir.expanduser().resolve()
        candidates.extend(
            [
                root / "thumbnail_config.json",
                root.parent / "thumbnail_config.json",
                root.parent.parent / "thumbnail_config.json",
            ]
        )

    for cand in candidates:
        if cand.exists() and cand.is_file():
            try:
                raw = json.loads(cand.read_text(encoding="utf-8"))
                palette = dict(DEFAULT_PALETTE)
                if isinstance(raw.get("palette"), dict):
                    palette.update({str(k): str(v) for k, v in raw["palette"].items()})
                logo_raw = raw.get("logo_path") or raw.get("logo")
                logo_path: Optional[Path] = None
                if logo_raw:
                    lp = Path(str(logo_raw)).expanduser()
                    if not lp.is_absolute():
                        lp = (cand.parent / lp).resolve()
                    if lp.exists() and lp.is_file():
                        logo_path = lp
                return ThumbnailBrandConfig(
                    tag=str(raw.get("tag", "")),
                    default_accent=str(raw.get("default_accent", "amber")),
                    badge_style=str(raw.get("badge_style", "red")),
                    logo_path=logo_path,
                    palette=palette,
                )
            except Exception:
                continue

    # Inferencia agnóstica ligera cuando work_dir está dentro de `<CANAL>/assets/<EP>`
    inferred_tag = ""
    if work_dir is not None:
        root = work_dir.expanduser().resolve()
        if root.parent.name.lower() == "assets" and root.parent.parent.name:
            inferred_tag = root.parent.parent.name.upper()
    return ThumbnailBrandConfig(tag=inferred_tag)


def split_headline_lines(text: str) -> Tuple[str, str]:
    """Divide un titular corto en 2 líneas balanceadas (Línea 1 blanca + Línea 2 acento)."""
    cleaned = re.sub(r"\s+", " ", (text or "").strip()).strip("\"'`«» ")
    if not cleaned:
        return "", ""
    words = cleaned.upper().split()
    if len(words) == 1:
        return words[0], ""
    if len(words) <= 3:
        return words[0], " ".join(words[1:])
    mid = len(words) // 2
    return " ".join(words[:mid]), " ".join(words[mid:])


def image_to_data_uri(image_path: Path) -> str:
    """Convierte una imagen local a Data URI base64 para renderizado seguro en Playwright."""
    if not image_path.exists():
        raise FileNotFoundError(f"No se encontró la imagen base: {image_path}")
    mime_type, _ = mimetypes.guess_type(str(image_path))
    if not mime_type:
        mime_type = "image/png"
    raw = image_path.read_bytes()
    b64 = base64.b64encode(raw).decode("ascii")
    return f"data:{mime_type};base64,{b64}"


def compute_font_sizes(line1: str, line2: str, fmt: str) -> Tuple[int, int]:
    """Calcula tamaños de fuente dinámicos para evitar desbordes horizontales."""
    max_len = max(len(line1.strip()), len(line2.strip()), 1)
    if fmt == "16:9":
        if max_len <= 11:
            base = 114
        elif max_len <= 15:
            base = 96
        elif max_len <= 20:
            base = 80
        else:
            base = 66
        return int(base * 0.94), int(base * 1.04)
    if max_len <= 12:
        base = 132
    elif max_len <= 17:
        base = 110
    elif max_len <= 22:
        base = 92
    else:
        base = 76
    return int(base * 0.92), int(base * 1.05)


def build_arrow_svg(arrow_mode: str, fmt: str) -> str:
    """Genera una flecha curva estilo documental con resplandor sutil."""
    if not arrow_mode or arrow_mode == "none":
        return ""

    if fmt == "16:9":
        if arrow_mode in ("right", "up-right"):
            return """
            <svg class="focal-arrow arrow-16x9" viewBox="0 0 260 150" fill="none" xmlns="http://www.w3.org/2000/svg">
              <defs>
                <filter id="arrowGlow" x="-20%" y="-20%" width="140%" height="140%">
                  <feDropShadow dx="0" dy="4" stdDeviation="6" flood-color="#000000" flood-opacity="0.85"/>
                  <feDropShadow dx="0" dy="0" stdDeviation="8" flood-color="#E11D48" flood-opacity="0.65"/>
                </filter>
              </defs>
              <path d="M16 122 C 95 130, 165 98, 226 34"
                    stroke="#FF2A55" stroke-width="11" stroke-linecap="round" filter="url(#arrowGlow)"/>
              <path d="M188 30 L 232 28 L 226 72"
                    stroke="#FF2A55" stroke-width="11" stroke-linecap="round" stroke-linejoin="round" filter="url(#arrowGlow)"/>
            </svg>
            """
        return """
        <svg class="focal-arrow arrow-16x9" viewBox="0 0 260 150" fill="none" xmlns="http://www.w3.org/2000/svg">
          <defs>
            <filter id="arrowGlow" x="-20%" y="-20%" width="140%" height="140%">
              <feDropShadow dx="0" dy="4" stdDeviation="6" flood-color="#000000" flood-opacity="0.85"/>
              <feDropShadow dx="0" dy="0" stdDeviation="8" flood-color="#E11D48" flood-opacity="0.65"/>
            </filter>
          </defs>
          <path d="M16 32 C 98 28, 168 62, 226 118"
                stroke="#FF2A55" stroke-width="11" stroke-linecap="round" filter="url(#arrowGlow)"/>
          <path d="M186 122 L 231 123 L 226 79"
                stroke="#FF2A55" stroke-width="11" stroke-linecap="round" stroke-linejoin="round" filter="url(#arrowGlow)"/>
        </svg>
        """

    return """
    <svg class="focal-arrow arrow-9x16" viewBox="0 0 180 220" fill="none" xmlns="http://www.w3.org/2000/svg">
      <defs>
        <filter id="arrowGlow9" x="-20%" y="-20%" width="140%" height="140%">
          <feDropShadow dx="0" dy="5" stdDeviation="7" flood-color="#000000" flood-opacity="0.9"/>
          <feDropShadow dx="0" dy="0" stdDeviation="9" flood-color="#E11D48" flood-opacity="0.65"/>
        </filter>
      </defs>
      <path d="M42 18 C 34 95, 62 152, 126 196"
            stroke="#FF2A55" stroke-width="12" stroke-linecap="round" filter="url(#arrowGlow9)"/>
      <path d="M84 198 L 131 200 L 126 154"
            stroke="#FF2A55" stroke-width="12" stroke-linecap="round" stroke-linejoin="round" filter="url(#arrowGlow9)"/>
    </svg>
    """


def build_html_template(
    spec: ThumbnailSpec,
    data_uri: str,
    logo_data_uri: Optional[str] = None,
) -> str:
    """Construye el documento HTML/CSS de portada para renderizado con Playwright."""
    width, height = DIMENSIONS[spec.fmt]
    pal = {**DEFAULT_PALETTE, **(spec.palette or {})}
    accent_hex = pal.get(spec.accent, pal["amber"])
    size1, size2 = compute_font_sizes(spec.line1, spec.line2, spec.fmt)

    safe_tag = html.escape(spec.tag.strip().upper())
    safe_l1 = html.escape(spec.line1.strip().upper())
    safe_l2 = html.escape(spec.line2.strip().upper())
    safe_badge = html.escape(spec.badge.strip().upper())

    badge_bg = pal["red"] if spec.badge_style == "red" else pal["plate_dark"]
    badge_border = "rgba(255,255,255,0.22)" if spec.badge_style == "red" else pal["cyan"]

    arrow_svg = build_arrow_svg(spec.arrow, spec.fmt)
    v_alpha = max(0.0, min(1.0, spec.vignette_strength))

    if spec.fmt == "16:9":
        layout_css = f"""
        .bg-image {{
            object-position: {spec.focus_x}% {spec.focus_y}%;
        }}
        .vignette {{
            background:
                linear-gradient(90deg,
                    rgba(5, 8, 14, {v_alpha:.2f}) 0%,
                    rgba(5, 8, 14, {v_alpha * 0.88:.2f}) 36%,
                    rgba(5, 8, 14, {v_alpha * 0.35:.2f}) 58%,
                    rgba(5, 8, 14, 0.12) 100%),
                radial-gradient(circle at 75% 48%, transparent 32%, rgba(3, 6, 12, 0.68) 100%);
        }}
        .content-box {{
            position: absolute;
            top: 44px;
            left: 54px;
            width: 650px;
            bottom: 44px;
            display: flex;
            flex-direction: column;
            justify-content: space-between;
            align-items: flex-start;
            z-index: 10;
        }}
        .archive-tag {{
            display: inline-flex;
            align-items: center;
            gap: 10px;
            font-family: 'Montserrat', 'Arial Narrow', sans-serif;
            font-weight: 800;
            font-size: 16px;
            letter-spacing: 2.2px;
            color: #E2E8F0;
            background: rgba(10, 15, 26, 0.82);
            border: 1.5px solid rgba(255, 255, 255, 0.32);
            padding: 7px 14px;
            border-radius: 4px;
            transform: rotate(-1.5deg);
            box-shadow: 0 6px 18px rgba(0,0,0,0.65);
        }}
        .tag-logo {{
            width: 28px;
            height: 28px;
            border-radius: 50%;
            object-fit: cover;
            border: 1px solid rgba(255,255,255,0.45);
        }}
        .headline-group {{
            display: flex;
            flex-direction: column;
            gap: 6px;
            margin-top: 8px;
        }}
        .line-1 {{
            font-size: {size1}px;
            color: {pal["white"]};
        }}
        .line-2 {{
            font-size: {size2}px;
            color: {accent_hex};
        }}
        .badge-plate {{
            display: inline-block;
            margin-top: 14px;
            background: {badge_bg};
            border: 1.5px solid {badge_border};
            color: #FFFFFF;
            font-family: 'Montserrat', 'Arial', sans-serif;
            font-weight: 900;
            font-size: 27px;
            letter-spacing: 1.5px;
            padding: 10px 22px;
            border-radius: 4px;
            transform: rotate(-2deg);
            box-shadow: 0 10px 26px rgba(0, 0, 0, 0.85);
            text-shadow: 0 2px 6px rgba(0,0,0,0.65);
        }}
        .arrow-16x9 {{
            position: absolute;
            left: 445px;
            bottom: 72px;
            width: 245px;
            height: 140px;
            z-index: 12;
            pointer-events: none;
        }}
        """
    else:
        layout_css = f"""
        .bg-image {{
            object-position: {spec.focus_x}% {spec.focus_y}%;
        }}
        .vignette {{
            background:
                linear-gradient(180deg,
                    rgba(5, 8, 14, {v_alpha:.2f}) 0%,
                    rgba(5, 8, 14, {v_alpha * 0.90:.2f}) 28%,
                    rgba(5, 8, 14, 0.25) 48%,
                    rgba(5, 8, 14, 0.15) 75%,
                    rgba(5, 8, 14, 0.85) 100%);
        }}
        .content-box {{
            position: absolute;
            top: 145px;
            left: 64px;
            right: 64px;
            display: flex;
            flex-direction: column;
            align-items: center;
            text-align: center;
            z-index: 10;
        }}
        .archive-tag {{
            display: inline-flex;
            align-items: center;
            gap: 12px;
            font-family: 'Montserrat', 'Arial Narrow', sans-serif;
            font-weight: 800;
            font-size: 20px;
            letter-spacing: 2.6px;
            color: #E2E8F0;
            background: rgba(10, 15, 26, 0.86);
            border: 1.5px solid rgba(0, 229, 255, 0.45);
            padding: 8px 18px;
            border-radius: 4px;
            margin-bottom: 22px;
            box-shadow: 0 6px 20px rgba(0,0,0,0.75);
        }}
        .tag-logo {{
            width: 34px;
            height: 34px;
            border-radius: 50%;
            object-fit: cover;
            border: 1.5px solid rgba(0, 229, 255, 0.6);
        }}
        .headline-group {{
            display: flex;
            flex-direction: column;
            align-items: center;
            gap: 8px;
        }}
        .line-1 {{
            font-size: {size1}px;
            color: {pal["white"]};
        }}
        .line-2 {{
            font-size: {size2}px;
            color: {accent_hex};
        }}
        .badge-plate {{
            display: inline-block;
            margin-top: 24px;
            background: {badge_bg};
            border: 2px solid {badge_border};
            color: #FFFFFF;
            font-family: 'Montserrat', 'Arial', sans-serif;
            font-weight: 900;
            font-size: 32px;
            letter-spacing: 1.8px;
            padding: 12px 26px;
            border-radius: 5px;
            transform: rotate(-1.8deg);
            box-shadow: 0 12px 28px rgba(0, 0, 0, 0.88);
            text-shadow: 0 2px 6px rgba(0,0,0,0.7);
        }}
        .arrow-9x16 {{
            position: absolute;
            left: 190px;
            top: 670px;
            width: 170px;
            height: 210px;
            z-index: 12;
            pointer-events: none;
        }}
        """

    logo_img = f'<img class="tag-logo" src="{logo_data_uri}" alt="Logo" />' if logo_data_uri else ""
    if safe_tag or logo_img:
        tag_html = f'<div class="archive-tag">{logo_img}<span>{safe_tag}</span></div>'
    else:
        tag_html = ""
    l1_html = f'<div class="headline-line line-1">{safe_l1}</div>' if safe_l1 else ""
    l2_html = f'<div class="headline-line line-2">{safe_l2}</div>' if safe_l2 else ""
    badge_html = f'<div class="badge-plate">{safe_badge}</div>' if safe_badge else ""

    return f"""<!DOCTYPE html>
<html lang="es">
<head>
  <meta charset="UTF-8" />
  <link rel="preconnect" href="https://fonts.googleapis.com">
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
  <link href="https://fonts.googleapis.com/css2?family=Anton&family=Montserrat:wght@800;900&display=swap" rel="stylesheet">
  <style>
    * {{
      box-sizing: border-box;
      margin: 0;
      padding: 0;
    }}
    html, body {{
      width: {width}px;
      height: {height}px;
      overflow: hidden;
      background: {pal["dark_bg"]};
    }}
    .canvas {{
      position: relative;
      width: {width}px;
      height: {height}px;
      overflow: hidden;
    }}
    .bg-image {{
      position: absolute;
      inset: 0;
      width: 100%;
      height: 100%;
      object-fit: cover;
      filter: contrast(1.09) saturate(1.06) brightness(0.96);
    }}
    .vignette {{
      position: absolute;
      inset: 0;
      z-index: 2;
    }}
    .scanlines {{
      position: absolute;
      inset: 0;
      z-index: 3;
      background: repeating-linear-gradient(
        0deg,
        rgba(255, 255, 255, 0.015) 0px,
        rgba(255, 255, 255, 0.015) 1px,
        transparent 1px,
        transparent 4px
      );
      pointer-events: none;
    }}
    .headline-line {{
      font-family: 'Anton', 'Impact', 'Arial Narrow Bold', sans-serif;
      line-height: 0.96;
      letter-spacing: 1px;
      text-transform: uppercase;
      -webkit-text-stroke: 2px rgba(5, 8, 14, 0.85);
      paint-order: stroke fill;
      text-shadow:
        0 4px 0 rgba(0, 0, 0, 0.92),
        0 10px 24px rgba(0, 0, 0, 0.95);
    }}
    {layout_css}
  </style>
</head>
<body>
  <div class="canvas">
    <img class="bg-image" src="{data_uri}" alt="Keyframe" />
    <div class="vignette"></div>
    <div class="scanlines"></div>
    <div class="content-box">
      {tag_html}
      <div class="headline-group">
        {l1_html}
        {l2_html}
      </div>
      {badge_html}
    </div>
    {arrow_svg}
  </div>
</body>
</html>
"""


def render_with_playwright(spec: ThumbnailSpec) -> bool:
    """Renderiza el HTML/CSS a PNG usando Playwright Chromium."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return False

    width, height = DIMENSIONS[spec.fmt]
    data_uri = image_to_data_uri(spec.image_path)
    logo_uri = (
        image_to_data_uri(spec.logo_path)
        if spec.logo_path and spec.logo_path.exists()
        else None
    )
    html_doc = build_html_template(spec, data_uri, logo_data_uri=logo_uri)
    spec.output_path.parent.mkdir(parents=True, exist_ok=True)

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            page = browser.new_page(
                viewport={"width": width, "height": height},
                device_scale_factor=1,
            )
            page.set_content(html_doc, wait_until="networkidle", timeout=15_000)
            page.wait_for_timeout(250)
            page.screenshot(path=str(spec.output_path), type="png")
        finally:
            browser.close()
    return True


def _find_condensed_font(size: int):
    """Busca fuentes condensadas/pesadas disponibles en macOS o Linux."""
    from PIL import ImageFont

    candidates = [
        "/System/Library/Fonts/Supplemental/Impact.ttf",
        "/System/Library/Fonts/Supplemental/Arial Narrow Bold.ttf",
        "/Library/Fonts/Anton-Regular.ttf",
        "/Library/Fonts/BebasNeue-Regular.ttf",
        "/System/Library/Fonts/HelveticaNeue.ttc",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    ]
    for font_path in candidates:
        p = Path(font_path)
        if p.exists():
            try:
                return ImageFont.truetype(str(p), size=size)
            except Exception:
                continue
    return ImageFont.load_default()


def render_with_pillow(spec: ThumbnailSpec) -> None:
    """Fallback 100% nativo con Pillow si Playwright no está disponible."""
    from PIL import Image, ImageDraw, ImageEnhance

    width, height = DIMENSIONS[spec.fmt]
    pal = {**DEFAULT_PALETTE, **(spec.palette or {})}
    img = Image.open(spec.image_path).convert("RGBA")

    src_w, src_h = img.size
    target_ratio = width / height
    src_ratio = src_w / src_h

    if src_ratio > target_ratio:
        new_w = int(src_h * target_ratio)
        max_x = max(0, src_w - new_w)
        left = int(max_x * (spec.focus_x / 100.0))
        img = img.crop((left, 0, left + new_w, src_h))
    else:
        new_h = int(src_w / target_ratio)
        max_y = max(0, src_h - new_h)
        top = int(max_y * (spec.focus_y / 100.0))
        img = img.crop((0, top, src_w, top + new_h))

    img = img.resize((width, height), Image.Resampling.LANCZOS)
    img = ImageEnhance.Contrast(img).enhance(1.08)

    overlay = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw_ov = ImageDraw.Draw(overlay)
    max_alpha = int(235 * max(0.0, min(1.0, spec.vignette_strength)))

    if spec.fmt == "16:9":
        grad_end = int(width * 0.64)
        for x in range(grad_end):
            ratio = 1.0 - (x / grad_end)
            alpha = int(max_alpha * (ratio ** 1.35))
            draw_ov.line([(x, 0), (x, height)], fill=(5, 8, 14, alpha))
    else:
        grad_end = int(height * 0.52)
        for y in range(grad_end):
            ratio = 1.0 - (y / grad_end)
            alpha = int(max_alpha * (ratio ** 1.25))
            draw_ov.line([(0, y), (width, y)], fill=(5, 8, 14, alpha))

    img = Image.alpha_composite(img, overlay)
    draw = ImageDraw.Draw(img)

    size1, size2 = compute_font_sizes(spec.line1, spec.line2, spec.fmt)
    font1 = _find_condensed_font(size1)
    font2 = _find_condensed_font(size2)
    font_tag = _find_condensed_font(20 if spec.fmt == "16:9" else 24)
    font_badge = _find_condensed_font(30 if spec.fmt == "16:9" else 36)

    accent_hex = pal.get(spec.accent, pal["amber"])
    l1 = spec.line1.strip().upper()
    l2 = spec.line2.strip().upper()
    badge = spec.badge.strip().upper()
    tag = spec.tag.strip().upper()

    if spec.fmt == "16:9":
        x = 56
        y = 46
        if tag:
            bbox = draw.textbbox((0, 0), tag, font=font_tag)
            tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
            draw.rectangle(
                [x, y, x + tw + 24, y + th + 14],
                fill=(10, 15, 26, 220),
                outline=(255, 255, 255, 110),
                width=2,
            )
            draw.text((x + 12, y + 6), tag, font=font_tag, fill="#E2E8F0")
            y += th + 48

        if l1:
            draw.text(
                (x, y),
                l1,
                font=font1,
                fill=pal["white"],
                stroke_width=4,
                stroke_fill=(5, 8, 14),
            )
            bbox1 = draw.textbbox((x, y), l1, font=font1)
            y = bbox1[3] + 12

        if l2:
            draw.text(
                (x, y),
                l2,
                font=font2,
                fill=accent_hex,
                stroke_width=4,
                stroke_fill=(5, 8, 14),
            )
            bbox2 = draw.textbbox((x, y), l2, font=font2)
            y = bbox2[3] + 28

        if badge:
            bbox_b = draw.textbbox((0, 0), badge, font=font_badge)
            bw, bh = bbox_b[2] - bbox_b[0], bbox_b[3] - bbox_b[1]
            bg_col = (225, 29, 72, 245) if spec.badge_style == "red" else (15, 23, 42, 245)
            draw.rectangle([x, y, x + bw + 36, y + bh + 20], fill=bg_col)
            draw.text((x + 18, y + 8), badge, font=font_badge, fill="#FFFFFF")
    else:
        y = 150
        if tag:
            bbox = draw.textbbox((0, 0), tag, font=font_tag)
            tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
            tx = (width - tw) // 2
            draw.rectangle(
                [tx - 16, y, tx + tw + 16, y + th + 16],
                fill=(10, 15, 26, 225),
                outline=(0, 229, 255, 140),
                width=2,
            )
            draw.text((tx, y + 7), tag, font=font_tag, fill="#E2E8F0")
            y += th + 36

        if l1:
            bbox1 = draw.textbbox((0, 0), l1, font=font1)
            w1 = bbox1[2] - bbox1[0]
            draw.text(
                ((width - w1) // 2, y),
                l1,
                font=font1,
                fill=pal["white"],
                stroke_width=5,
                stroke_fill=(5, 8, 14),
            )
            y += (bbox1[3] - bbox1[1]) + 16

        if l2:
            bbox2 = draw.textbbox((0, 0), l2, font=font2)
            w2 = bbox2[2] - bbox2[0]
            draw.text(
                ((width - w2) // 2, y),
                l2,
                font=font2,
                fill=accent_hex,
                stroke_width=5,
                stroke_fill=(5, 8, 14),
            )
            y += (bbox2[3] - bbox2[1]) + 32

        if badge:
            bbox_b = draw.textbbox((0, 0), badge, font=font_badge)
            bw, bh = bbox_b[2] - bbox_b[0], bbox_b[3] - bbox_b[1]
            bx = (width - bw) // 2
            bg_col = (225, 29, 72, 245) if spec.badge_style == "red" else (15, 23, 42, 245)
            draw.rectangle([bx - 22, y, bx + bw + 22, y + bh + 22], fill=bg_col)
            draw.text((bx, y + 9), badge, font=font_badge, fill="#FFFFFF")

    spec.output_path.parent.mkdir(parents=True, exist_ok=True)
    img.convert("RGB").save(str(spec.output_path), format="PNG", optimize=True)


def generate_thumbnail(spec: ThumbnailSpec, engine: str = "auto") -> str:
    """Genera una portada usando el motor indicado ('auto', 'playwright' o 'pillow')."""
    if engine == "playwright":
        ok = render_with_playwright(spec)
        if not ok:
            raise RuntimeError(
                "Playwright no está instalado. Instala con: pip install playwright && playwright install chromium"
            )
        return "playwright"

    if engine == "auto":
        try:
            if render_with_playwright(spec):
                return "playwright"
        except Exception as exc:
            print(
                f"[AVISO] Playwright no disponible para portadas ({exc}). Usando fallback Pillow...",
                file=sys.stderr,
            )

    render_with_pillow(spec)
    return "pillow"


# ==============================================================================
# PARSERS DE VARIANTES AUTOMÁTICAS (LARGOS 16:9 Y SHORTS 9:16)
# ==============================================================================


def _read_state_title(paths: WorkspacePaths) -> str:
    state_file = paths.input_root / "state.json"
    if not state_file.exists():
        return ""
    try:
        data = json.loads(state_file.read_text(encoding="utf-8"))
        for key in ("title", "topic", "episode_title", "short_title"):
            val = data.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
    except Exception:
        pass
    return ""


def parse_long_thumbnail_variants(paths: WorkspacePaths) -> List[ThumbnailVariantPlan]:
    """Extrae las 3 variantes A/B/C (16:9) desde `prompts/thumbnail_16x9.md` o fallbacks agnósticos."""
    thumb_dir = paths.thumbnails_dir or (paths.output_root / "thumbnails")
    thumb_md = paths.thumbnail_prompts or (paths.prompts_dir / "thumbnail_16x9.md")
    accents = ["amber", "cyan", "amber"]
    arrows = ["right", "none", "down-right"]
    ids = ["A", "B", "C"]

    if thumb_md.exists():
        text = thumb_md.read_text(encoding="utf-8")
        sections = re.split(r"(?m)^##\s+Concepto\s+([A-C])\b[^\n]*$", text)
        parsed_variants: List[ThumbnailVariantPlan] = []
        if len(sections) >= 3:
            for idx in range(1, len(sections), 2):
                var_id = sections[idx].strip().upper()
                body = sections[idx + 1] if idx + 1 < len(sections) else ""
                slot = ids.index(var_id) if var_id in ids else len(parsed_variants) % 3
                overlay_match = re.search(
                    r"(?:Texto\s+Sugerido(?:\s+de\s+Portada)?|Portada|Overlay)[^:\n]*:\*{0,2}\s*[`\"«]([^`\"»\n]+)[`\"»]",
                    body,
                    flags=re.IGNORECASE,
                )
                overlay_text = overlay_match.group(1).strip() if overlay_match else paths.project_name
                l1, l2 = split_headline_lines(overlay_text)

                prompt_match = re.search(
                    r"```(?:text)?\s*\n(.*?)```",
                    body,
                    flags=re.DOTALL | re.IGNORECASE,
                )
                bg_prompt = prompt_match.group(1).strip() if prompt_match else None

                parsed_variants.append(
                    ThumbnailVariantPlan(
                        variant_id=var_id,
                        fmt="16:9",
                        output_path=thumb_dir / f"thumb_{var_id}_16x9.png",
                        line1=l1,
                        line2=l2,
                        accent=accents[slot],
                        badge=f"EXPEDIENTE {paths.project_name}",
                        arrow=arrows[slot],
                        bg_prompt=bg_prompt,
                    )
                )
        if parsed_variants:
            return parsed_variants[:3]

    # Fallback agnóstico: intenta leer títulos de publishing_long.md o state.json
    pub_long = paths.input_root / "publishing_long.md"
    fallback_titles: List[str] = []
    if pub_long.exists():
        pub_text = pub_long.read_text(encoding="utf-8")
        for m in re.finditer(r"(?:Opción|Título)\s*\d*[^:\n]*:\s*(.+)", pub_text, flags=re.IGNORECASE):
            cand = re.sub(r"[*_`#]", "", m.group(1)).strip()
            if cand and len(cand) >= 4:
                fallback_titles.append(cand)
    state_title = _read_state_title(paths)
    if state_title:
        fallback_titles.append(state_title)
    if not fallback_titles:
        fallback_titles = [paths.project_name]

    plans: List[ThumbnailVariantPlan] = []
    for idx, var_id in enumerate(ids):
        raw_t = fallback_titles[idx % len(fallback_titles)]
        words = raw_t.split()[:5]
        l1, l2 = split_headline_lines(" ".join(words))
        plans.append(
            ThumbnailVariantPlan(
                variant_id=var_id,
                fmt="16:9",
                output_path=thumb_dir / f"thumb_{var_id}_16x9.png",
                line1=l1,
                line2=l2,
                accent=accents[idx],
                badge=f"EXPEDIENTE {paths.project_name}",
                arrow=arrows[idx],
            )
        )
    return plans


def parse_short_thumbnail_variant(paths: WorkspacePaths) -> ThumbnailVariantPlan:
    """Extrae la portada única 9:16 para un Short desde `publishing/metadata.md` o `state.json`."""
    thumb_dir = paths.thumbnails_dir or (paths.output_root / "thumbnails")
    meta_file = paths.publishing_metadata or (paths.input_root / "publishing" / "metadata.md")

    overlay_text = ""
    suggested_scene: Optional[str] = None
    badge_text = paths.project_name

    if meta_file.exists():
        text = meta_file.read_text(encoding="utf-8")
        # Sección 6: Portada / Frame Recomendado
        overlay_m = re.search(
            r"(?:Texto\s+visual(?:\s*\(Overlay\))?|Overlay|Texto\s+de\s+portada)[^:\n]*:\*{0,2}\s*[\"`«]([^\"`»\n]+)[\"`»]",
            text,
            flags=re.IGNORECASE,
        )
        if overlay_m:
            overlay_text = overlay_m.group(1).strip()

        scene_m = re.search(
            r"Escena\s+sugerida[^:\n]*:\s*(.+)",
            text,
            flags=re.IGNORECASE,
        )
        if scene_m:
            scene_line = scene_m.group(1)
            sid_m = re.search(r"\b(S_\d+|L_\d+)\b", scene_line, flags=re.IGNORECASE)
            if sid_m:
                sid = sid_m.group(1).upper()
                if re.search(r"final|end", scene_line, flags=re.IGNORECASE):
                    suggested_scene = f"{sid}_end"
                else:
                    suggested_scene = f"{sid}_start"

        if not overlay_text:
            title_m = re.search(r"Opción\s*1[^:\n]*:\s*(.+)", text, flags=re.IGNORECASE)
            if title_m:
                clean = re.sub(r"#\w+|\(\d+\)", "", title_m.group(1)).strip()
                overlay_text = " ".join(clean.split()[:4])

    if not overlay_text:
        state_title = _read_state_title(paths)
        overlay_text = " ".join(state_title.split()[:4]) if state_title else paths.project_name

    l1, l2 = split_headline_lines(overlay_text)
    return ThumbnailVariantPlan(
        variant_id="cover",
        fmt="9:16",
        output_path=thumb_dir / "cover_9x16.png",
        line1=l1,
        line2=l2,
        accent="amber",
        badge=badge_text,
        arrow="down",
        suggested_scene=suggested_scene,
    )


def pick_keyframes_for_project(
    paths: WorkspacePaths,
    *,
    is_long_form: bool,
    count: int = 3,
    suggested_scene: Optional[str] = None,
) -> List[Path]:
    """Selecciona los mejores keyframes locales existentes para usar como fondo ($0)."""
    kf_dirs = [paths.keyframes_dir, paths.input_root / "video" / "keyframes"]
    vid_dirs = [paths.video_dir, paths.input_root / "video"]
    selected: List[Path] = []

    def _add_if_exists(p: Path) -> None:
        if p.exists() and p.is_file() and p.stat().st_size > 0 and p.resolve() not in selected:
            selected.append(p.resolve())

    if suggested_scene:
        base_id = suggested_scene.replace("_start", "").replace("_end", "")
        for d in kf_dirs:
            _add_if_exists(d / f"{suggested_scene}.png")
            _add_if_exists(d / f"{base_id}_start.png")
            _add_if_exists(d / f"{base_id}_end.png")
        for d in vid_dirs:
            _add_if_exists(d / f"{base_id}.png")

    preferred = (
        ["L_20_start.png", "L_01_start.png", "L_18_start.png", "L_14_start.png", "L_03_start.png"]
        if is_long_form
        else ["S_01_start.png", "S_04_end.png", "S_04_start.png", "S_02_start.png"]
    )
    for name in preferred:
        for d in kf_dirs:
            _add_if_exists(d / name)

    for d in kf_dirs:
        if d.exists():
            for extra in sorted(d.glob("*.png")):
                _add_if_exists(extra)
                if len(selected) >= count:
                    break
    if len(selected) < count:
        for d in vid_dirs:
            if d.exists():
                for extra in sorted(d.glob("*.png")):
                    _add_if_exists(extra)
                    if len(selected) >= count:
                        break

    if not selected:
        raise FileNotFoundError(
            f"No se encontraron keyframes en {paths.keyframes_dir}. "
            "Ejecuta la Compuerta 2 o indica --image / --source flow."
        )
    while len(selected) < count:
        selected.append(selected[-1])
    return selected[:count]


def generate_flow_background(
    prompt: str,
    output_path: Path,
    fmt: str,
    project_name: str,
    executor: FlowFailoverExecutor,
    force: bool = False,
) -> Path:
    """Genera una imagen base de portada en Google Flow (0 créditos de imagen) con caché."""
    if not force and output_path.exists() and output_path.stat().st_size > 0:
        return output_path
    output_path.parent.mkdir(parents=True, exist_ok=True)
    ar = AspectRatio.LANDSCAPE if fmt == "16:9" else AspectRatio.PORTRAIT
    req = ImageRequest(
        prompt=prompt,
        output_path=output_path,
        aspect_ratio=ar,
        variations=1,
        flow_project_name=project_name,
    )
    executor.execute(
        lambda session, _acc: session.generate_image(req),
        estimated_credits=0,
        operation_name="thumbnail_bg",
        model_name="Nano Banana 3",
        project_name=project_name,
    )
    return output_path


def generate_project_thumbnails(
    paths: WorkspacePaths,
    *,
    is_long_form: bool = False,
    source: str = "keyframes",
    engine: str = "auto",
    force: bool = False,
    brand: Optional[ThumbnailBrandConfig] = None,
    executor: Optional[FlowFailoverExecutor] = None,
    on_progress: Optional[Callable[[str], None]] = None,
) -> List[ThumbnailResult]:
    """Genera las portadas automáticas de un episodio largo (A/B/C 16:9) o Short (cover 9:16)."""
    effective_brand = brand or load_brand_config(work_dir=paths.input_root)
    thumb_dir = paths.thumbnails_dir or (paths.output_root / "thumbnails")
    thumb_dir.mkdir(parents=True, exist_ok=True)

    plans = (
        parse_long_thumbnail_variants(paths)
        if is_long_form
        else [parse_short_thumbnail_variant(paths)]
    )

    keyframes_pool: Optional[List[Path]] = None
    results: List[ThumbnailResult] = []

    for idx, plan in enumerate(plans):
        if not force and plan.output_path.exists() and plan.output_path.stat().st_size > 0:
            results.append(
                ThumbnailResult(
                    variant_id=plan.variant_id,
                    output_path=plan.output_path,
                    image_source=plan.output_path,
                    source_mode=source,
                    engine="cached",
                    cached=True,
                )
            )
            continue

        used_source_mode = "keyframes"
        bg_image: Optional[Path] = None

        if source == "flow" and plan.bg_prompt and executor is not None:
            bg_path = thumb_dir / f"bg_{plan.variant_id}_{plan.fmt.replace(':', 'x')}.png"
            if on_progress:
                on_progress(f"Generando fondo en Google Flow para variante {plan.variant_id}...")
            bg_image = generate_flow_background(
                prompt=plan.bg_prompt,
                output_path=bg_path,
                fmt=plan.fmt,
                project_name=paths.project_name,
                executor=executor,
                force=force,
            )
            used_source_mode = "flow"
        else:
            if keyframes_pool is None:
                keyframes_pool = pick_keyframes_for_project(
                    paths,
                    is_long_form=is_long_form,
                    count=len(plans),
                    suggested_scene=plan.suggested_scene,
                )
            bg_image = keyframes_pool[idx % len(keyframes_pool)]

        if on_progress:
            on_progress(
                f"Renderizando portada {plan.variant_id} ({plan.fmt}) desde {bg_image.name}..."
            )
        spec = ThumbnailSpec(
            image_path=bg_image,
            output_path=plan.output_path,
            fmt=plan.fmt,
            line1=plan.line1,
            line2=plan.line2,
            accent=plan.accent or effective_brand.default_accent,
            badge=plan.badge,
            badge_style=effective_brand.badge_style,
            tag=effective_brand.tag,
            logo_path=effective_brand.logo_path,
            arrow=plan.arrow,
            palette=effective_brand.palette,
        )
        used_engine = generate_thumbnail(spec, engine=engine)
        results.append(
            ThumbnailResult(
                variant_id=plan.variant_id,
                output_path=plan.output_path,
                image_source=bg_image,
                source_mode=used_source_mode,
                engine=used_engine,
                cached=False,
            )
        )

    return results
