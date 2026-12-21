"""Pruebas para parsers Markdown de hojas de referencia y keyframes."""

from __future__ import annotations

from pathlib import Path

from veoai_auto.parsers.keyframes import parse_scene_keyframes
from veoai_auto.parsers.sheets import parse_reference_sheets


def test_parse_reference_sheets(tmp_path: Path) -> None:
    md = tmp_path / "character_sheets.md"
    md.write_text(
        """# Hojas de Personajes

## 1. Astronauta
- **ID:** `CHAR_01`
### Prompt de Generación
```text
Astronauta en traje blanco --ar 16:9
```

## 2. Dron
- **ID:** `CHAR_02`
### Prompt de Generación
`Dron metálico flotando --ar 16:9`
""",
        encoding="utf-8",
    )

    sheets = parse_reference_sheets(md, kind="character")
    assert len(sheets) == 2
    assert sheets[0].sheet_id == "CHAR_01"
    assert sheets[0].prompt == "Astronauta en traje blanco"
    assert sheets[1].sheet_id == "CHAR_02"
    assert sheets[1].prompt == "Dron metálico flotando"


def test_parse_scene_keyframes(tmp_path: Path) -> None:
    md = tmp_path / "scene_keyframes_9x16.md"
    md.write_text(
        """# Escenas

### Escena S_01
- **Modo Flow:** 1 Keyframe (Start-Only)
- **Referencias:** CHAR_01, PROP_01

#### Keyframe Inicial Prompt (9:16)
```text
Plano medio del astronauta --ar 9:16
```

#### Motion Prompt (Veo)
```text
Cámara avanza lentamente hacia el casco.
```

### Escena S_02
- **Modo Flow:** 2 Keyframes (Start-to-End)
- **Referencias:** CHAR_01

#### Keyframe Inicial Prompt (9:16)
```text
Astronauta abre la escotilla --ar 9:16
```

#### Keyframe Final Prompt (9:16)
```text
Astronauta sale al espacio --ar 9:16
```

#### Motion Prompt (Veo)
```text
Transición suave saliendo de la nave.
```
""",
        encoding="utf-8",
    )

    scenes = parse_scene_keyframes(md)
    assert len(scenes) == 2
    assert scenes[0].scene_id == "S_01"
    assert scenes[0].flow_mode == "Start-Only"
    assert scenes[0].refs == ["CHAR_01", "PROP_01"]
    assert scenes[0].start_prompt == "Plano medio del astronauta"
    assert scenes[0].end_prompt is None
    assert scenes[0].motion_prompt == "Cámara avanza lentamente hacia el casco."

    assert scenes[1].scene_id == "S_02"
    assert scenes[1].flow_mode == "Start-to-End"
    assert scenes[1].end_prompt == "Astronauta sale al espacio"


def test_parse_scene_keyframes_stops_motion_before_extend_prompt(tmp_path: Path) -> None:
    md = tmp_path / "scene_keyframes_9x16.md"
    md.write_text(
        """### Escena S_01 (00:00 - 00:11)
- **Modo Flow:** 1 Keyframe (Start-Only)
- **Objetos vinculados (0 a n):** [PROP_01]
- **Keyframe Inicial Prompt (9:16):**
`Vertical 9:16 framing of reactor face --ar 9:16`
- **Motion Prompt (Veo):**
Single continuous unbroken shot, no cuts.
[00:00-00:04] Slow push-in begins.
[00:04-00:08] Camera eases to a hold.
- **Extend Prompt (Vibes 5-10s):**
`Gently settling into a steady atmospheric hold without reversing camera motion.`
""",
        encoding="utf-8",
    )

    scenes = parse_scene_keyframes(md)
    assert len(scenes) == 1
    assert scenes[0].motion_prompt is not None
    assert "Extend Prompt" not in scenes[0].motion_prompt
    assert "Gently settling" not in scenes[0].motion_prompt
    assert "[00:00-00:04]" in scenes[0].motion_prompt
    assert "[00:04-00:08]" in scenes[0].motion_prompt

