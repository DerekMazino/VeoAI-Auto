"""Parser de `sound_script.md` para Compuerta 4 (voces, Lyria y SFX)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Dict, List, Optional

from pydantic import BaseModel, Field

from veoai_auto.core.errors import ValidationError

DEFAULT_MAX_CREDITS_PER_SHORT = 1100
DEFAULT_MAX_CREDITS_PER_LONG = 8500

_VOICE_SCENE_RE = re.compile(
    r"^####\s*\[([^\]]+)\]\s*ESCENA\s+((?:S|L)_\w+)",
    re.MULTILINE | re.IGNORECASE,
)
_TONE_RE = re.compile(r"\*\*Tono\s*/\s*Modulaci[oó]n:\*\*\s*(.+)", re.IGNORECASE)
_TEXT_BLOCK_RE = re.compile(
    r"-\s*\*\*Texto\s+con\s+Puntuaci[oó]n\s+R[ií]tmica:\*\*\s*(.*?)(?=\n(?:\s*####|\s*---|\s*##\s*\d+)|\Z)",
    re.IGNORECASE | re.DOTALL,
)
_SECTION2_RE = re.compile(r"^##\s*2\b.*?(?=^##\s*3\b|\Z)", re.MULTILINE | re.DOTALL)
_SECTION3_RE = re.compile(r"^##\s*3\b.*?(?=^##\s*\d+|\Z)", re.MULTILINE | re.DOTALL)
_CODE_BLOCK_RE = re.compile(r"```(?:\w+)?\n(.*?)```", re.DOTALL)
_MUSIC_SUBSECTION_RE = re.compile(
    r"^###\s+[^\n]*?(?:`?(music_act_\d+)\.mp3`?|Acto\s+(?:I{1,3}|IV|\d+))[^\n]*\n+(.*?)(?=^###\s+|\Z)",
    re.MULTILINE | re.DOTALL | re.IGNORECASE,
)
_PROMPT_LINE_RE = re.compile(r"-\s*\*\*Prompt:\*\*\s*(.+)", re.IGNORECASE)
_SFX_LINE_RE = re.compile(
    r"-\s*\*\*((?:S|L)_\w+)(?:\s*\(([^)]+)\))?:\*\*\s*`?\[?SFX:\s*([^\]]+)\]?`?",
    re.IGNORECASE,
)


class VoiceSceneSpec(BaseModel):
    scene_id: str
    timecode: str
    tone: str = ""
    raw_text: str
    clean_text: str


class SfxCueSpec(BaseModel):
    scene_id: str
    timecode: str
    prompt: str


class SoundScriptSpec(BaseModel):
    scenes: List[VoiceSceneSpec] = Field(default_factory=list)
    lyria_prompt: Optional[str] = None
    music_tracks: Dict[str, str] = Field(default_factory=dict)
    sfx_cues: List[SfxCueSpec] = Field(default_factory=list)
    total_characters: int = 0


def normalize_spoken_text(text: str) -> str:
    """Limpia texto hablado: elimina `--`, colapsa `...` a `..` y normaliza espacios."""
    cleaned = text.strip().strip('"').strip("'")
    cleaned = cleaned.replace("--", " ")
    cleaned = re.sub(r"\.{3,}", "..", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def parse_sound_script(
    path: Path,
    max_credits: Optional[int] = None,
) -> SoundScriptSpec:
    """Parsea `sound_script.md` o `sound_script_long.md` y valida el presupuesto vocal."""
    if not path.exists():
        raise ValidationError(f"Guion de audio no encontrado: {path}")

    content = path.read_text(encoding="utf-8")
    if max_credits is None:
        is_long = (
            path.name == "sound_script_long.md"
            or "long-form" in content[:400].lower()
            or "8500" in content
        )
        max_credits = (
            DEFAULT_MAX_CREDITS_PER_LONG if is_long else DEFAULT_MAX_CREDITS_PER_SHORT
        )

    # 1) Escenas de locución
    scenes: List[VoiceSceneSpec] = []
    headers = list(_VOICE_SCENE_RE.finditer(content))
    for idx, match in enumerate(headers):
        start = match.start()
        end = headers[idx + 1].start() if idx + 1 < len(headers) else len(content)
        block = content[start:end]

        timecode = match.group(1).strip()
        scene_id = match.group(2).strip()
        tone_m = _TONE_RE.search(block)
        text_m = _TEXT_BLOCK_RE.search(block)
        if not text_m:
            continue

        lines = [
            ln.lstrip(">").strip().strip('"').strip("'")
            for ln in text_m.group(1).splitlines()
            if ln.strip() and not ln.strip().startswith("- **")
        ]
        raw_text = " ".join(lines).strip()
        if not raw_text:
            continue
        clean_text = normalize_spoken_text(raw_text)
        scenes.append(
            VoiceSceneSpec(
                scene_id=scene_id,
                timecode=timecode,
                tone=tone_m.group(1).strip() if tone_m else "",
                raw_text=raw_text,
                clean_text=clean_text,
            )
        )

    total_chars = sum(len(s.clean_text) for s in scenes)
    if total_chars > max_credits:
        raise ValidationError(
            f"Presupuesto vocal excedido: {total_chars} caracteres > límite {max_credits}."
        )

    # 2) Prompt(s) instrumental(es) de Lyria / Flow Music bajo sección ## 2
    lyria_prompt: Optional[str] = None
    music_tracks: Dict[str, str] = {}
    sec2 = _SECTION2_RE.search(content)
    if sec2:
        sec2_text = sec2.group(0)
        sub_matches = list(_MUSIC_SUBSECTION_RE.finditer(sec2_text))
        for idx_m, sub_m in enumerate(sub_matches, start=1):
            track_name = (sub_m.group(1) or f"music_act_{idx_m}").strip()
            code_sub = _CODE_BLOCK_RE.search(sub_m.group(2))
            if code_sub:
                prompt_val = code_sub.group(1).strip()
                if prompt_val:
                    music_tracks[track_name] = prompt_val
        if len(music_tracks) == 1 and "music_act_1" not in sec2_text.lower():
            # Guion Short estándar con un único subtítulo ### 2.1 Master Prompt
            lyria_prompt = next(iter(music_tracks.values()))
            music_tracks = {}
        elif music_tracks:
            lyria_prompt = next(iter(music_tracks.values()))
        else:
            code_m = _CODE_BLOCK_RE.search(sec2_text)
            if code_m:
                lyria_prompt = code_m.group(1).strip()
            else:
                p_m = _PROMPT_LINE_RE.search(sec2_text)
                if p_m:
                    lyria_prompt = p_m.group(1).strip()

    # 3) Mapa de efectos de sonido bajo sección ## 3
    sfx_cues: List[SfxCueSpec] = []
    sec3 = _SECTION3_RE.search(content)
    if sec3:
        for m in _SFX_LINE_RE.finditer(sec3.group(0)):
            sfx_cues.append(
                SfxCueSpec(
                    scene_id=m.group(1).strip(),
                    timecode=(m.group(2) or "00:00").strip(),
                    prompt=m.group(3).strip(),
                )
            )

    return SoundScriptSpec(
        scenes=scenes,
        lyria_prompt=lyria_prompt,
        music_tracks=music_tracks,
        sfx_cues=sfx_cues,
        total_characters=total_chars,
    )

