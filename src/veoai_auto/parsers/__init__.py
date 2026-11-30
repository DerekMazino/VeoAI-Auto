"""Parsers de insumos Markdown agnósticos al proyecto."""

from veoai_auto.parsers.keyframes import SceneKeyframeSpec, parse_scene_keyframes
from veoai_auto.parsers.sheets import ReferenceSheet, parse_reference_sheets
from veoai_auto.parsers.sound_script import (
    SfxCueSpec,
    SoundScriptSpec,
    VoiceSceneSpec,
    normalize_spoken_text,
    parse_sound_script,
)

__all__ = [
    "ReferenceSheet",
    "SceneKeyframeSpec",
    "SfxCueSpec",
    "SoundScriptSpec",
    "VoiceSceneSpec",
    "normalize_spoken_text",
    "parse_reference_sheets",
    "parse_scene_keyframes",
    "parse_sound_script",
]

