"""Resolución agnóstica de directorios y archivos de proyecto multimedia."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, List, Optional

from veoai_auto.core.errors import ValidationError
from veoai_auto.core.models import WorkspaceConfig


@dataclass(frozen=True)
class WorkspacePaths:
    """Rutas resueltas de entrada y salida independientes del proyecto."""

    project_name: str
    input_root: Path
    output_root: Path
    prompts_dir: Path
    character_sheets: Path
    object_sheets: Path
    location_sheets: Path
    scene_keyframes: Path
    sound_script: Path
    characters_dir: Path
    props_dir: Path
    locations_dir: Path
    keyframes_dir: Path
    video_dir: Path
    audio_dir: Path
    sfx_dir: Path
    scenes_temp_dir: Path
    output_dir: Path
    sfx_library_dir: Path
    referencias_txt: Optional[Path] = None
    keyframes_txt: Optional[Path] = None
    animaciones_txt: Optional[Path] = None
    thumbnails_dir: Optional[Path] = None
    thumbnail_prompts: Optional[Path] = None
    publishing_metadata: Optional[Path] = None

    @staticmethod
    def _find_txt_prompt(prompts_dir: Path, exact_name: str, glob_pattern: str) -> Optional[Path]:
        exact = prompts_dir / exact_name
        if exact.exists() and exact.is_file():
            return exact
        if prompts_dir.exists():
            matches = sorted(p for p in prompts_dir.glob(glob_pattern) if p.is_file())
            if matches:
                return matches[0]
        return None

    @classmethod
    def resolve(
        cls,
        work_dir: Optional[Path] = None,
        input_dir: Optional[Path] = None,
        output_dir: Optional[Path] = None,
        config_path: Optional[Path] = None,
        sfx_library_dir: Optional[Path] = None,
    ) -> "WorkspacePaths":
        """Resuelve rutas combinando --work-dir, --input-dir, --output-dir y --config."""
        cfg = cls._load_config(config_path)

        base_work = work_dir.expanduser().resolve() if work_dir else None
        in_root = (
            input_dir.expanduser().resolve()
            if input_dir
            else (base_work if base_work else Path.cwd().resolve())
        )
        out_root = (
            output_dir.expanduser().resolve()
            if output_dir
            else (base_work if base_work else in_root)
        )

        if not in_root.exists():
            raise ValidationError(f"El directorio de entrada no existe: {in_root}")

        prompts_dir = in_root / cfg.prompts_subdir
        default_sfx_lib = (
            out_root.parent / "sfx_library"
            if (out_root.parent / "sfx_library").exists()
            else out_root / "sfx_library"
        )
        sfx_lib = (
            sfx_library_dir.expanduser().resolve()
            if sfx_library_dir
            else (
                Path(cfg.sfx_library_dir).expanduser().resolve()
                if cfg.sfx_library_dir
                else default_sfx_lib
            )
        )

        project_name = cfg.project_name or out_root.name or "proyecto"

        scene_kf_path = prompts_dir / cfg.scene_keyframes_file
        long_kf_path = prompts_dir / "scene_keyframes_16x9.md"
        if (
            cfg.scene_keyframes_file == "scene_keyframes_9x16.md"
            and not scene_kf_path.exists()
            and long_kf_path.exists()
        ):
            scene_kf_path = long_kf_path

        sound_path = in_root / cfg.sound_script_relpath
        long_sound_path = in_root / "audio" / "sound_script_long.md"
        if (
            cfg.sound_script_relpath == "audio/sound_script.md"
            and not sound_path.exists()
            and long_sound_path.exists()
        ):
            sound_path = long_sound_path

        return cls(
            project_name=project_name,
            input_root=in_root,
            output_root=out_root,
            prompts_dir=prompts_dir,
            character_sheets=prompts_dir / cfg.character_sheets_file,
            object_sheets=prompts_dir / cfg.object_sheets_file,
            location_sheets=prompts_dir / cfg.location_sheets_file,
            scene_keyframes=scene_kf_path,
            sound_script=sound_path,
            characters_dir=out_root / cfg.characters_subdir,
            props_dir=out_root / cfg.props_subdir,
            locations_dir=out_root / cfg.locations_subdir,
            keyframes_dir=out_root / cfg.keyframes_subdir,
            video_dir=out_root / cfg.video_subdir,
            audio_dir=out_root / cfg.audio_subdir,
            sfx_dir=out_root / cfg.sfx_subdir,
            scenes_temp_dir=out_root / cfg.scenes_temp_subdir,
            output_dir=out_root / cfg.output_subdir,
            sfx_library_dir=sfx_lib,
            referencias_txt=cls._find_txt_prompt(
                prompts_dir, "Referencias.txt", "Referencias*.txt"
            ),
            keyframes_txt=cls._find_txt_prompt(
                prompts_dir, "Lista_Prompts_Keyframes.txt", "Lista_Prompts_Keyframes*.txt"
            ),
            animaciones_txt=cls._find_txt_prompt(
                prompts_dir, "Lista_Prompts_Animaciones.txt", "Lista_Prompts_Animaciones*.txt"
            ),
            thumbnails_dir=out_root / cfg.thumbnails_subdir,
            thumbnail_prompts=prompts_dir / "thumbnail_16x9.md",
            publishing_metadata=in_root / "publishing" / "metadata.md",
        )

    @staticmethod
    def _load_config(config_path: Optional[Path]) -> WorkspaceConfig:
        if config_path is None:
            return WorkspaceConfig()
        resolved = config_path.expanduser().resolve()
        if not resolved.exists():
            raise ValidationError(f"Archivo de configuración no encontrado: {resolved}")
        try:
            raw = json.loads(resolved.read_text(encoding="utf-8"))
            return WorkspaceConfig.model_validate(raw)
        except Exception as exc:
            raise ValidationError(
                f"Error leyendo configuración en {resolved}: {exc}"
            ) from exc

    def resolve_local_reference(self, ref_id: str) -> Optional[Path]:
        """Busca la imagen de referencia local (`CHAR_XX`, `PROP_XX`, `LOC_XX`) en output o input."""
        if ref_id.startswith("CHAR_"):
            base_dirs = (self.characters_dir, self.input_root / "characters")
        elif ref_id.startswith("LOC_"):
            base_dirs = (self.locations_dir, self.input_root / "locations")
        else:
            base_dirs = (self.props_dir, self.input_root / "props")
        for directory in base_dirs:
            for ext in (".png", ".jpg", ".jpeg", ".webp"):
                candidate = directory / f"{ref_id}{ext}"
                if candidate.exists() and candidate.is_file() and candidate.stat().st_size > 0:
                    return candidate.resolve()
        return None

    def resolve_local_asset(self, asset_name: str) -> Optional[Path]:
        """Resuelve una referencia o keyframe local (`CHAR_XX`, `PROP_XX`, `LOC_XX`, `S_01_start`)."""
        upper = asset_name.upper()
        if upper.startswith(("CHAR_", "PROP_", "OBJ_", "LOC_")):
            return self.resolve_local_reference(asset_name)
        for directory in (
            self.keyframes_dir,
            self.input_root / "video" / "keyframes",
            self.video_dir,
            self.input_root / "video",
        ):
            for ext in (".png", ".jpg", ".jpeg", ".webp"):
                candidate = directory / f"{asset_name}{ext}"
                if candidate.exists() and candidate.is_file() and candidate.stat().st_size > 0:
                    return candidate.resolve()
        return None

    def is_long_form_project(self) -> bool:
        """Detecta si el proyecto es formato largo (`long_form`, `16x9` o `sound_script_long`)."""
        if self.scene_keyframes.name == "scene_keyframes_16x9.md":
            return True
        if self.sound_script.name == "sound_script_long.md":
            return True
        state_file = self.input_root / "state.json"
        if not state_file.exists():
            return False
        try:
            state = json.loads(state_file.read_text(encoding="utf-8"))
            fmt = str((state.get("project_config") or {}).get("format", "")).lower()
            return fmt in ("long_form", "long", "youtube_long")
        except Exception:
            return False

    def ensure_output_dirs(self) -> None:
        """Crea los directorios de salida necesarios sin tocar las rutas de entrada."""
        for directory in (
            self.characters_dir,
            self.props_dir,
            self.locations_dir,
            self.keyframes_dir,
            self.video_dir,
            self.audio_dir,
            self.sfx_dir,
            self.scenes_temp_dir,
            self.output_dir,
            self.sfx_library_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True)

    def validate_gate_inputs(self, gates: Iterable[int]) -> List[str]:
        """Valida de forma temprana (offline) los insumos requeridos por compuerta."""
        errors: List[str] = []
        gate_set = set(gates)

        # Compuerta 1 acepta 0..N personajes, objetos y localizaciones (todos opcionales).

        if 2 in gate_set:
            has_kf = (self.keyframes_txt is not None and self.keyframes_txt.exists()) or (
                self.scene_keyframes.exists()
            )
            if not has_kf:
                errors.append(
                    f"Compuerta 2: Falta 'Lista_Prompts_Keyframes*.txt' o '{self.scene_keyframes}'."
                )

        if 3 in gate_set:
            has_anim = (
                self.animaciones_txt is not None and self.animaciones_txt.exists()
            ) or self.scene_keyframes.exists()
            if not has_anim:
                errors.append(
                    f"Compuerta 3: Falta 'Lista_Prompts_Animaciones*.txt' o '{self.scene_keyframes}'."
                )

        if 4 in gate_set:
            if not self.sound_script.exists():
                errors.append(
                    f"Compuerta 4: Falta guion de audio '{self.sound_script}'."
                )

        if 5 in gate_set:
            voiceover = self.audio_dir / "voiceover_master.mp3"
            if 4 not in gate_set and not voiceover.exists():
                errors.append(
                    f"Compuerta 5: Falta locución maestra '{voiceover}' "
                    "(ejecuta la Compuerta 4 primero o inclúyela en el rango)."
                )

        state_file = self.input_root / "state.json"
        if not errors and state_file.exists():
            errors.extend(self._validate_against_state_json(state_file, gate_set))

        return errors

    def _validate_against_state_json(
        self, state_file: Path, gate_set: set[int]
    ) -> List[str]:
        """Valida sintaxis de Markdown contra `state.json` (Fase 0 del Agente 6)."""
        from veoai_auto.parsers.keyframes import parse_scene_keyframes
        from veoai_auto.parsers.sheets import parse_reference_sheets
        from veoai_auto.parsers.sound_script import parse_sound_script

        errs: List[str] = []
        try:
            state = json.loads(state_file.read_text(encoding="utf-8"))
        except Exception as exc:
            return [f"Error leyendo {state_file}: {exc}"]

        cast_props = state.get("cast_and_props") or {}
        expected_chars = [
            c["id"]
            for c in cast_props.get("characters", [])
            if c.get("id") and c.get("id") != "CHAR_01"
        ]
        expected_props = [
            p["id"] for p in cast_props.get("props", []) if p.get("id")
        ]
        expected_scenes = [
            s["scene_id"]
            for s in (state.get("short_script") or {}).get("scenes", [])
            if s.get("scene_id")
        ]

        if 1 in gate_set:
            chars = [
                c.sheet_id
                for c in parse_reference_sheets(self.character_sheets, "character")
                if c.sheet_id != "CHAR_01"
            ]
            props = [
                p.sheet_id
                for p in parse_reference_sheets(self.object_sheets, "prop")
            ]
            if expected_chars and chars != expected_chars:
                errs.append(
                    f"[AGENTE 4] character_sheets.md parseó {chars} != esperado {expected_chars}"
                )
            if expected_props and props != expected_props:
                errs.append(
                    f"[AGENTE 4] object_sheets.md parseó {props} != esperado {expected_props}"
                )

        if 2 in gate_set or 3 in gate_set:
            try:
                is_long = self.is_long_form_project()
                scenes = parse_scene_keyframes(self.scene_keyframes)
                scene_ids = [s.scene_id for s in scenes]
                if expected_scenes and scene_ids != expected_scenes:
                    errs.append(
                        f"[AGENTE 4] {self.scene_keyframes.name} parseó {scene_ids} != esperado {expected_scenes}"
                    )
                for s in scenes:
                    if not s.start_prompt:
                        errs.append(
                            f"[AGENTE 4] Escena {s.scene_id} sin start_prompt"
                        )
                    elif s.visual_tier != "STATIC_25D" and not s.motion_prompt and not is_long:
                        errs.append(
                            f"[AGENTE 4] Escena {s.scene_id} sin start_prompt o motion_prompt"
                        )
            except Exception as exc:
                errs.append(f"[AGENTE 4] {exc}")

        if 4 in gate_set:
            try:
                is_long = self.is_long_form_project()
                max_chars = 8500 if is_long else 1100
                sound = parse_sound_script(self.sound_script, max_credits=max_chars)
                if expected_scenes and len(sound.scenes) != len(expected_scenes):
                    errs.append(
                        f"[AGENTE 5] {self.sound_script.name} parseó {len(sound.scenes)} escenas != {len(expected_scenes)}"
                    )
                if not (0 < sound.total_characters <= max_chars):
                    errs.append(
                        f"[AGENTE 5] Total caracteres voz fuera de rango (1..{max_chars}): {sound.total_characters}"
                    )
                if not sound.lyria_prompt and not sound.music_tracks:
                    errs.append(f"[AGENTE 5] {self.sound_script.name} sin prompt musical en ## 2")
                if not is_long and expected_scenes and len(sound.sfx_cues) != len(expected_scenes):
                    errs.append(
                        f"[AGENTE 5] {self.sound_script.name} parseó {len(sound.sfx_cues)} SFX != {len(expected_scenes)}"
                    )
            except Exception as exc:
                errs.append(f"[AGENTE 5] {exc}")

        return errs

