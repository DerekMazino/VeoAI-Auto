"""Parser de archivos `.txt` del Agente de Flow y traductor desde `.md`."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional, Tuple

from veoai_auto.parsers.keyframes import SceneKeyframeSpec
from veoai_auto.parsers.sheets import ReferenceSheet

_ITEM_HEADER_RE = re.compile(r"^\s*\d+\.\s*([A-Za-z0-9_\-]+)\s*:\s*(.*)$")
_MENTION_RE = re.compile(r"@([A-Za-z0-9_\-]+)")
_SCENE_ID_RE = re.compile(r"((?:S|L)_\d+)", re.IGNORECASE)

MAX_AGENT_PROMPTS_PER_BATCH = 24


@dataclass(frozen=True)
class AgentPromptItem:
    """Ítem individual de generación para el Agente de Google Flow."""

    name: str
    prompt: str
    kind: str  # "character" | "object" | "location" | "keyframe" | "video"
    mentions: List[str] = field(default_factory=list)
    scene_id: Optional[str] = None


def extract_mentions(text: str) -> List[str]:
    """Extrae menciones `@ASSET` en orden sin duplicados."""
    seen: set[str] = set()
    result: List[str] = []
    for match in _MENTION_RE.finditer(text or ""):
        token = match.group(1)
        if token not in seen:
            seen.add(token)
            result.append(token)
    return result


def infer_reference_kind(asset_name: str, default_kind: str = "object") -> str:
    """Clasifica el tipo de referencia a partir del prefijo del ID."""
    upper = asset_name.upper()
    if upper.startswith("CHAR"):
        return "character"
    if upper.startswith("PROP") or upper.startswith("OBJ"):
        return "object"
    if upper.startswith("LOC"):
        return "location"
    return default_kind


def extract_scene_id(asset_name: str) -> Optional[str]:
    """Extrae el identificador de escena (`S_01`, `L_05`) desde un nombre de asset."""
    m = _SCENE_ID_RE.search(asset_name or "")
    return m.group(1).upper() if m else None


def parse_agent_prompt_file(
    path: Path, default_kind: str = "keyframe"
) -> Tuple[str, List[AgentPromptItem]]:
    """Parsea un archivo `.txt` numerado (`1. NAME:\\nprompt...`) para el Agente de Flow."""
    if not path.exists():
        return "", []

    text = path.read_text(encoding="utf-8")
    header_lines: List[str] = []
    items: List[AgentPromptItem] = []

    current_name: Optional[str] = None
    current_lines: List[str] = []

    def _flush() -> None:
        nonlocal current_name, current_lines
        if current_name is None:
            return
        cleaned_lines = [line.strip() for line in current_lines if line.strip()]
        if default_kind == "video" or any(
            re.match(r"^\[\d{2}:\d{2}\s*-\s*\d{2}:\d{2}\]", ln) for ln in cleaned_lines
        ):
            body = "\n".join(cleaned_lines).strip()
        else:
            body = " ".join(cleaned_lines).strip()
        if body:
            kind = (
                infer_reference_kind(current_name, default_kind="object")
                if default_kind == "reference"
                else default_kind
            )
            items.append(
                AgentPromptItem(
                    name=current_name,
                    prompt=body,
                    kind=kind,
                    mentions=extract_mentions(body),
                    scene_id=extract_scene_id(current_name),
                )
            )
        current_name = None
        current_lines = []

    for raw_line in text.splitlines():
        m = _ITEM_HEADER_RE.match(raw_line)
        if m:
            _flush()
            current_name = m.group(1).strip()
            inline_prompt = m.group(2).strip()
            current_lines = [inline_prompt] if inline_prompt else []
        elif current_name is not None:
            current_lines.append(raw_line)
        else:
            header_lines.append(raw_line)

    _flush()
    header = "\n".join(header_lines).strip()
    return header, items


def group_reference_items(
    items: List[AgentPromptItem],
) -> List[Tuple[str, List[AgentPromptItem]]]:
    """Agrupa referencias en orden estricto: personajes -> objetos -> localizaciones."""
    order = ("character", "object", "location")
    grouped: List[Tuple[str, List[AgentPromptItem]]] = []
    for kind in order:
        subset = [it for it in items if it.kind == kind]
        if subset:
            grouped.append((kind, subset))
    others = [it for it in items if it.kind not in order]
    if others:
        grouped.append(("other", others))
    return grouped


def chunk_agent_items(
    items: List[AgentPromptItem], max_per_batch: int = MAX_AGENT_PROMPTS_PER_BATCH
) -> List[List[AgentPromptItem]]:
    """Divide una lista de prompts en bloques de máximo `max_per_batch` (24 por defecto)."""
    if max_per_batch < 1:
        max_per_batch = MAX_AGENT_PROMPTS_PER_BATCH
    return [items[i : i + max_per_batch] for i in range(0, len(items), max_per_batch)]


def sheets_to_agent_items(sheets: List[ReferenceSheet]) -> List[AgentPromptItem]:
    """Traduce hojas `.md` (`character_sheets.md`, etc.) al formato `AgentPromptItem`."""
    return [
        AgentPromptItem(
            name=sheet.sheet_id,
            prompt=sheet.prompt,
            kind=sheet.kind,
            mentions=extract_mentions(sheet.prompt),
            scene_id=None,
        )
        for sheet in sheets
        if sheet.prompt.strip()
    ]


def keyframes_to_agent_items(scenes: List[SceneKeyframeSpec]) -> List[AgentPromptItem]:
    """Traduce escenas de `scene_keyframes_*.md` al formato del Agente con `@referencias`."""
    items: List[AgentPromptItem] = []
    for scene in scenes:
        ref_mentions = [f"@{r}" for r in scene.refs]
        ref_prefix = ""
        if len(ref_mentions) == 1:
            ref_prefix = f"Use {ref_mentions[0]} as visual reference. "
        elif len(ref_mentions) > 1:
            joined = ", ".join(ref_mentions[:-1]) + f" and {ref_mentions[-1]}"
            ref_prefix = f"Use {joined} as visual references. "

        if scene.start_prompt:
            start_name = f"{scene.scene_id}_start"
            prompt = scene.start_prompt
            if ref_prefix and not extract_mentions(prompt):
                prompt = f"{ref_prefix}{prompt}"
            items.append(
                AgentPromptItem(
                    name=start_name,
                    prompt=prompt,
                    kind="keyframe",
                    mentions=extract_mentions(prompt),
                    scene_id=scene.scene_id,
                )
            )

        if scene.flow_mode == "Start-to-End" and scene.end_prompt:
            end_name = f"{scene.scene_id}_end"
            prompt = scene.end_prompt
            if ref_prefix and not extract_mentions(prompt):
                prompt = f"{ref_prefix}{prompt}"
            items.append(
                AgentPromptItem(
                    name=end_name,
                    prompt=prompt,
                    kind="keyframe",
                    mentions=extract_mentions(prompt),
                    scene_id=scene.scene_id,
                )
            )
    return items


def animations_to_agent_items(scenes: List[SceneKeyframeSpec]) -> List[AgentPromptItem]:
    """Traduce prompts de animación de `scene_keyframes_*.md` (solo `HERO_VEO`) al formato del Agente."""
    items: List[AgentPromptItem] = []
    for scene in scenes:
        if scene.visual_tier == "STATIC_25D" or not scene.motion_prompt:
            continue
        if scene.flow_mode == "Start-to-End" and scene.end_prompt:
            name = f"{scene.scene_id}_end_video"
            prefix = f"Animate from @{scene.scene_id}_start to @{scene.scene_id}_end: "
        else:
            name = f"{scene.scene_id}_start_video"
            prefix = f"Animate @{scene.scene_id}_start: "

        prompt = scene.motion_prompt
        if not extract_mentions(prompt):
            prompt = f"{prefix}{prompt}"
        items.append(
            AgentPromptItem(
                name=name,
                prompt=prompt,
                kind="video",
                mentions=extract_mentions(prompt),
                scene_id=scene.scene_id,
            )
        )
    return items


_BOT_HEADER_RE = re.compile(
    r"(?im)^\s*PROMPT\s+FOR\s+FLOW\s+AGENT\s*:?\s*",
)


def sanitize_agent_prompt_text(text: str) -> str:
    """Elimina encabezados robóticos como 'PROMPT FOR FLOW AGENT:' del texto enviado a Flow."""
    cleaned = _BOT_HEADER_RE.sub("", text or "")
    return cleaned.strip()


def build_agent_batch_prompt(
    items: List[AgentPromptItem],
    media_kind: str,
    aspect_ratio: str,
    model_name: Optional[str] = None,
    category_label: Optional[str] = None,
) -> str:
    """Construye el mensaje estructurado por lote para el Agente de Google Flow."""
    if media_kind == "video":
        resolved_model = model_name or "Veo 3.1 - Lite"
        header = (
            f"Generate ONLY 1 single video output (1 variation / x1, never 2) for each 8-second "
            f"animation listed below in {aspect_ratio} aspect ratio using exclusively the "
            f"{resolved_model} model. Use the @keyframe reference(s) indicated inside each prompt "
            "and assign the exact asset name specified in each item (without file extension) "
            "to the generated video."
        )
    elif category_label:
        resolved_model = model_name or "Nano Banana 3"
        header = (
            f"Generate ONLY 1 single image output (1 variation / x1, never 2) for each "
            f"{category_label} reference listed below in {aspect_ratio} aspect ratio using "
            f"{resolved_model} and assign the exact name specified in each item "
            "(without file extension) to the generated asset so it can be referenced later with @."
        )
    else:
        resolved_model = model_name or "Nano Banana 3"
        header = (
            f"Generate ONLY 1 single image output (1 variation / x1, never 2) for each keyframe "
            f"listed below in {aspect_ratio} aspect ratio using {resolved_model}. Use every "
            "@reference mentioned inside each prompt and assign the exact scene name specified "
            "in each item (without file extension) to the generated asset so it can be "
            "referenced later for animation."
        )

    lines = [header, ""]
    for idx, item in enumerate(items, start=1):
        lines.append(f"{idx}. {item.name}:")
        lines.append(sanitize_agent_prompt_text(item.prompt))
        lines.append("")
    return sanitize_agent_prompt_text("\n".join(lines).strip())
