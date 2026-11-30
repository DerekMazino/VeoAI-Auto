"""Pruebas para parser de `sound_script.md`, normalización y presupuesto vocal."""

from __future__ import annotations

from pathlib import Path

import pytest

from veoai_auto.core.errors import ValidationError
from veoai_auto.media.audio_engines import resolve_voice_settings, slugify_sfx_prompt
from veoai_auto.parsers.sound_script import normalize_spoken_text, parse_sound_script


def test_normalize_spoken_text() -> None:
    raw = '"Hola--mundo...   esto es una prueba...."'
    assert normalize_spoken_text(raw) == "Hola mundo.. esto es una prueba.."


def test_parse_sound_script_full(tmp_path: Path) -> None:
    script = tmp_path / "sound_script.md"
    script.write_text(
        """# Guion Sonoro

## 1. Locución
#### [00:00] ESCENA S_01
- **Tono / Modulación:** urgent, tense
- **Texto con Puntuación Rítmica:** El tiempo se agota--escucha bien...

#### [00:05] ESCENA S_02
- **Tono / Modulación:** solemn
- **Texto con Puntuación Rítmica:** La señal ha regresado.

## 2. Música Instrumental (Lyria)
```text
Dark ambient sci-fi pulse, 90 bpm, no vocals
```

## 3. Efectos de Sonido (SFX)
- **S_01 (00:00):** [SFX: Metallic door hydraulic hiss]
- **S_02 (00:05):** [SFX: Deep sub bass impact]
""",
        encoding="utf-8",
    )

    spec = parse_sound_script(script)
    assert len(spec.scenes) == 2
    assert spec.scenes[0].scene_id == "S_01"
    assert spec.scenes[0].clean_text == "El tiempo se agota escucha bien.."
    assert spec.lyria_prompt == "Dark ambient sci-fi pulse, 90 bpm, no vocals"
    assert len(spec.sfx_cues) == 2
    assert spec.sfx_cues[0].prompt == "Metallic door hydraulic hiss"


def test_parse_sound_script_budget_exceeded(tmp_path: Path) -> None:
    script = tmp_path / "sound_script.md"
    long_text = "A" * 1105
    script.write_text(
        f"#### [00:00] ESCENA S_01\n- **Texto con Puntuación Rítmica:** {long_text}\n",
        encoding="utf-8",
    )
    with pytest.raises(ValidationError):
        parse_sound_script(script, max_credits=1100)


def test_tone_presets_and_slugify() -> None:
    stab, style, sim = resolve_voice_settings("urgent, tense")
    assert stab == 0.39
    assert style == 0.325
    assert sim == 0.835
    assert resolve_voice_settings("desconocido") == (0.50, 0.18, 0.80)

    slug = slugify_sfx_prompt("Very Long Cinematic Metallic Door Hydraulic Hiss Impact Sound")
    assert len(slug) <= 40
    assert " " not in slug


def test_strip_ssml_tags_for_edge_tts() -> None:
    from veoai_auto.media.audio_engines import strip_ssml_tags

    raw = 'Desenlace final. <break time="0.6s" /> ¿Y tú qué opinas?'
    assert strip_ssml_tags(raw) == "Desenlace final. ¿Y tú qué opinas?"

