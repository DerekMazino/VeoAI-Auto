"""Parser de keyframes y prompts de movimiento (`scene_keyframes_9x16.md`)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import List, Optional

from pydantic import BaseModel, Field

from veoai_auto.core.errors import ValidationError
from veoai_auto.flow.adapter import strip_ar_flags

_SCENE_HEADER_RE = re.compile(r"^###\s*Escena\s+(S_\w+)", re.MULTILINE | re.IGNORECASE)
_REF_TOKEN_RE = re.compile(r"\b((?:CHAR|PROP|LOC)_[A-Za-z0-9_]+)\b")
_CODE_BLOCK_RE = re.compile(r"```(?:\w+)?\n(.*?)```", re.DOTALL)
_INLINE_BACKTICK_RE = re.compile(r"`([^`]+)`", re.DOTALL)

_START_PROMPT_RE = re.compile(
    r"(?:####|-\s*\*\*|\*\*|-)\s*Keyframe(?:\s+Inicial)?\s+Prompt[^\n]*\n+(.*?)(?=\n(?:\s*####|\s*-\s*\*\*(?:Keyframe|Motion)|\s*\*\*(?:Keyframe|Motion)|###\s*Escena|\s*---)|\Z)",
    re.IGNORECASE | re.DOTALL,
)
_END_PROMPT_RE = re.compile(
    r"(?:####|-\s*\*\*|\*\*|-)\s*Keyframe\s+Final(?:\s*/\s*End\s+Frame)?\s+Prompt[^\n]*\n+(.*?)(?=\n(?:\s*####|\s*-\s*\*\*Motion|\s*\*\*Motion|###\s*Escena|\s*---)|\Z)",
    re.IGNORECASE | re.DOTALL,
)
_MOTION_PROMPT_RE = re.compile(
    r"(?:####|-\s*\*\*|\*\*|-)\s*Motion\s+Prompt[^\n]*\n+(.*?)(?=\n(?:\s*####|###\s*Escena|\s*---)|\Z)",
    re.IGNORECASE | re.DOTALL,
)
_REFS_LINE_RE = re.compile(
    r"-\s*\*\*(?:Referencias|Personajes\s+vinculados|Objetos\s+vinculados|Localizaciones\s+vinculadas|Locaciones\s+vinculadas|Locations)[^:]*:\*\*\s*(.+)",
    re.IGNORECASE,
)


class SceneKeyframeSpec(BaseModel):
    """Especificación parseada de una escena individual."""

    scene_id: str
    flow_mode: str = "Start-Only"  # "Start-Only" | "Start-to-End"
    refs: List[str] = Field(default_factory=list)
    start_prompt: str = ""
    end_prompt: Optional[str] = None
    motion_prompt: Optional[str] = None


def _extract_prompt(raw: str) -> str:
    code_match = _CODE_BLOCK_RE.search(raw)
    if code_match:
        return strip_ar_flags(code_match.group(1).strip())
    inline_match = _INLINE_BACKTICK_RE.search(raw)
    if inline_match:
        return strip_ar_flags(inline_match.group(1).strip())
    lines = [ln.strip() for ln in raw.strip().splitlines() if ln.strip()]
    return strip_ar_flags(" ".join(lines))


def parse_scene_keyframes(path: Path) -> List[SceneKeyframeSpec]:
    """Parsea `scene_keyframes_9x16.md` devolviendo las escenas ordenadas."""
    if not path.exists():
        raise ValidationError(f"Archivo de keyframes no encontrado: {path}")

    content = path.read_text(encoding="utf-8")
    headers = list(_SCENE_HEADER_RE.finditer(content))
    if not headers:
        raise ValidationError(f"No se encontraron bloques '### Escena S_XX' en {path}")

    scenes: List[SceneKeyframeSpec] = []
    for idx, match in enumerate(headers):
        start = match.start()
        end = headers[idx + 1].start() if idx + 1 < len(headers) else len(content)
        block = content[start:end]
        scene_id = match.group(1).strip()

        lower_block = block.lower()
        is_two_kf = "2 keyframe" in lower_block or "start-to-end" in lower_block
        flow_mode = "Start-to-End" if is_two_kf else "Start-Only"

        ref_lines = " ".join(_REFS_LINE_RE.findall(block))
        refs = list(dict.fromkeys(_REF_TOKEN_RE.findall(ref_lines or block)))

        start_match = _START_PROMPT_RE.search(block)
        end_match = _END_PROMPT_RE.search(block)
        motion_match = _MOTION_PROMPT_RE.search(block)

        start_prompt = _extract_prompt(start_match.group(1)) if start_match else ""
        end_prompt = _extract_prompt(end_match.group(1)) if end_match else None
        motion_prompt = _extract_prompt(motion_match.group(1)) if motion_match else None

        scenes.append(
            SceneKeyframeSpec(
                scene_id=scene_id,
                flow_mode=flow_mode,
                refs=refs,
                start_prompt=start_prompt,
                end_prompt=end_prompt or None,
                motion_prompt=motion_prompt or None,
            )
        )

    return scenes

