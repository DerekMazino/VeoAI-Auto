"""Parser de hojas de referencia (`character_sheets.md` y `object_sheets.md`)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import List

from pydantic import BaseModel

from veoai_auto.flow.adapter import strip_ar_flags

_SECTION_SPLIT_RE = re.compile(r"^##\s+\d+\..*$", re.MULTILINE)
_ID_RE = re.compile(r"-\s*\*\*ID:\*\*\s*`([^`]+)`")
_PROMPT_SECTION_RE = re.compile(
    r"###\s*Prompt\s+de\s+Generaci[oó]n\s*(.*?)(?=\n###|\n##|\Z)",
    re.IGNORECASE | re.DOTALL,
)
_CODE_BLOCK_RE = re.compile(r"```(?:\w+)?\n(.*?)```", re.DOTALL)
_INLINE_BACKTICK_RE = re.compile(r"`([^`]+)`", re.DOTALL)


class ReferenceSheet(BaseModel):
    """Hoja de referencia de personaje u objeto extraída de Markdown."""

    sheet_id: str
    kind: str  # "character" | "prop"
    prompt: str


def _extract_prompt_text(raw_block: str) -> str:
    code_match = _CODE_BLOCK_RE.search(raw_block)
    if code_match:
        return strip_ar_flags(code_match.group(1).strip())
    inline_match = _INLINE_BACKTICK_RE.search(raw_block)
    if inline_match:
        return strip_ar_flags(inline_match.group(1).strip())
    lines = [ln.strip() for ln in raw_block.strip().splitlines() if ln.strip()]
    return strip_ar_flags(" ".join(lines))


def parse_reference_sheets(path: Path, kind: str) -> List[ReferenceSheet]:
    """Parsea un archivo Markdown de hojas de referencia si existe."""
    if not path.exists():
        return []

    content = path.read_text(encoding="utf-8")
    matches = list(_SECTION_SPLIT_RE.finditer(content))
    if not matches:
        return []

    sheets: List[ReferenceSheet] = []
    for idx, match in enumerate(matches):
        start = match.start()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(content)
        block = content[start:end]

        id_match = _ID_RE.search(block)
        prompt_match = _PROMPT_SECTION_RE.search(block)
        if not id_match or not prompt_match:
            continue
        if "NOT_APPLICABLE_VOICE_ONLY" in block:
            continue

        prompt_text = _extract_prompt_text(prompt_match.group(1))
        if not prompt_text:
            continue

        sheets.append(
            ReferenceSheet(
                sheet_id=id_match.group(1).strip(),
                kind=kind,
                prompt=prompt_text,
            )
        )
    return sheets

