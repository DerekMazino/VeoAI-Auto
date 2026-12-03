"""Operaciones de subtítulos dinámicos ASS (Whisper) y montaje maestro FFmpeg."""

from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from veoai_auto.core.errors import ExternalToolError, ValidationError
from veoai_auto.core.workspace import WorkspacePaths
from veoai_auto.media.audio_engines import probe_duration_seconds, require_ffmpeg_tools

_SCENE_ID_RE = re.compile(r"((?:S|L)_\d+)", re.IGNORECASE)

ASS_HEADER = """[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: ShortsDefault,Montserrat Black,72,&H00FFFFFF,&H0000FFFF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,4,2,2,40,40,660,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""

ASS_HEADER_16X9 = """[Script Info]
ScriptType: v4.00+
PlayResX: 1920
PlayResY: 1080
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: ShortsDefault,Montserrat Black,54,&H00FFFFFF,&H0000FFFF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,3,2,2,80,80,72,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""


@dataclass(frozen=True)
class WordTiming:
    word: str
    start: float
    end: float


@dataclass(frozen=True)
class VisualAsset:
    scene_id: str
    path: Path
    is_video: bool


def format_ass_time(seconds: float) -> str:
    """Convierte segundos a formato de tiempo ASS (`H:MM:SS.cs`)."""
    cs_total = max(0, int(round(seconds * 100)))
    hours, rem = divmod(cs_total, 360000)
    minutes, rem = divmod(rem, 6000)
    secs, cs = divmod(rem, 100)
    return f"{hours}:{minutes:02d}:{secs:02d}.{cs:02d}"


def build_ass_subtitles(
    words: List[WordTiming],
    output_ass: Path,
    chunk_size: int = 3,
    landscape: bool = False,
) -> Path:
    """Genera archivo `.ass` con bloques de 3 palabras en mayúsculas y destaque amarillo."""
    lines: List[str] = [ASS_HEADER_16X9 if landscape else ASS_HEADER]
    for i in range(0, len(words), chunk_size):
        chunk = words[i : i + chunk_size]
        for active_idx, active_word in enumerate(chunk):
            start_str = format_ass_time(active_word.start)
            end_time = (
                chunk[active_idx + 1].start
                if active_idx + 1 < len(chunk)
                else active_word.end
            )
            end_str = format_ass_time(max(end_time, active_word.start + 0.05))

            parts: List[str] = []
            for j, w in enumerate(chunk):
                upper = w.word.strip().upper()
                if j == active_idx:
                    parts.append(r"{\c&H0000FFFF&\fscx108\fscy108}" + upper + r"{\r}")
                else:
                    parts.append(r"{\c&H00FFFFFF&\fscx100\fscy100}" + upper)
            dialogue_text = " ".join(parts)
            lines.append(
                f"Dialogue: 0,{start_str},{end_str},ShortsDefault,,0,0,0,,{dialogue_text}"
            )

    output_ass.parent.mkdir(parents=True, exist_ok=True)
    output_ass.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return output_ass


def transcribe_to_ass(
    voiceover_mp3: Path,
    output_ass: Path,
    landscape: bool = False,
) -> Path:
    """Transcribe `voiceover_master.mp3` con `faster-whisper` y genera `subtitles.ass`."""
    try:
        from faster_whisper import WhisperModel
    except ImportError as exc:
        raise ExternalToolError(
            "faster-whisper no está instalado. Ejecuta: pip install '.[media]'"
        ) from exc

    model = WhisperModel("small", device="cpu", compute_type="int8")
    segments, _ = model.transcribe(
        str(voiceover_mp3), language="es", word_timestamps=True
    )
    words: List[WordTiming] = []
    for seg in segments:
        for w in getattr(seg, "words", []) or []:
            if w.word and w.word.strip():
                words.append(
                    WordTiming(word=w.word.strip(), start=float(w.start), end=float(w.end))
                )
    return build_ass_subtitles(words, output_ass, landscape=landscape)


def resolve_visual_assets(paths: WorkspacePaths) -> List[VisualAsset]:
    """Asocia activos por `S_XX`, excluyendo `*_end.png` y priorizando `.mp4`."""
    by_scene: Dict[str, VisualAsset] = {}

    for directory in (paths.keyframes_dir, paths.video_dir):
        if not directory.exists():
            continue
        for item in sorted(directory.iterdir()):
            if not item.is_file() or item.stat().st_size == 0:
                continue
            name_lower = item.name.lower()
            if name_lower.endswith("_end.png"):
                continue
            m = _SCENE_ID_RE.search(item.stem)
            if not m:
                continue
            scene_id = m.group(1).upper()
            ext = item.suffix.lower()
            if ext == ".mp4":
                by_scene[scene_id] = VisualAsset(scene_id=scene_id, path=item, is_video=True)
            elif ext == ".png" and scene_id not in by_scene:
                by_scene[scene_id] = VisualAsset(scene_id=scene_id, path=item, is_video=False)

    return [by_scene[k] for k in sorted(by_scene.keys())]


def load_scene_durations(
    paths: WorkspacePaths,
    assets: List[VisualAsset],
    total_voice_duration: float,
) -> Dict[str, float]:
    """Lee `scene_durations.json` o reparte equitativamente la duración total."""
    dur_file = paths.audio_dir / "scene_durations.json"
    if dur_file.exists():
        raw = json.loads(dur_file.read_text(encoding="utf-8"))
        return {k.upper(): float(v) for k, v in raw.items()}

    if not assets:
        return {}
    per_scene = total_voice_duration / len(assets)
    return {a.scene_id: per_scene for a in assets}


def build_montage_command(
    ffmpeg_bin: str,
    assets: List[VisualAsset],
    durations: Dict[str, float],
    voiceover_mp3: Path,
    subtitles_ass: Path,
    output_master: Path,
    total_voice_duration: float,
    music_mp3: Optional[Path] = None,
    sfx_files: Optional[Dict[str, Path]] = None,
    clip_durations: Optional[Dict[str, float]] = None,
    landscape: bool = False,
    music_tracks: Optional[List[Path]] = None,
) -> List[str]:
    """Construye el comando `ffmpeg` completo con Ken Burns, subtítulos y ducking."""
    cmd: List[str] = [ffmpeg_bin, "-y"]
    filter_parts: List[str] = []
    v_labels: List[str] = []
    sfx_map = sfx_files or {}
    clip_durs = clip_durations or {}
    out_w, out_h = (1920, 1080) if landscape else (1080, 1920)
    kb_w, kb_h = (3840, 2160) if landscape else (2160, 3840)

    input_idx = 0
    scene_start_times: Dict[str, float] = {}
    acc_time = 0.0

    for idx, asset in enumerate(assets):
        target_dur = durations.get(
            asset.scene_id, total_voice_duration / max(1, len(assets))
        )
        scene_start_times[asset.scene_id] = acc_time
        acc_time += target_dur

        if asset.is_video:
            cmd.extend(["-i", str(asset.path)])
            src_dur = clip_durs.get(asset.scene_id) or target_dur
            pts_factor = max(0.25, target_dur / max(0.1, src_dur))
            filter_parts.append(
                f"[{input_idx}:v]scale={out_w}:{out_h}:force_original_aspect_ratio=increase,"
                f"crop={out_w}:{out_h},setpts={pts_factor:.4f}*PTS,fps=30,"
                f"trim=duration={target_dur:.3f},setpts=PTS-STARTPTS[v{idx}]"
            )
        else:
            cmd.extend(["-loop", "1", "-t", f"{target_dur:.3f}", "-i", str(asset.path)])
            frames = max(1, int(round(target_dur * 30)))
            if idx % 2 == 0:
                zoom_expr = "min(zoom+0.0008,1.15)"
            else:
                zoom_expr = "if(lte(on,1),1.15,max(1.0,zoom-0.0008))"
            filter_parts.append(
                f"[{input_idx}:v]scale={kb_w}:{kb_h}:force_original_aspect_ratio=increase,"
                f"crop={kb_w}:{kb_h},zoompan=z='{zoom_expr}':d={frames}:s={out_w}x{out_h}:fps=30,"
                f"setpts=PTS-STARTPTS[v{idx}]"
            )
        v_labels.append(f"[v{idx}]")
        input_idx += 1

    # Concatenar video y quemar subtítulos ASS
    ass_escaped = str(subtitles_ass.resolve()).replace("\\", "/").replace(":", "\\:")
    filter_parts.append(f"{''.join(v_labels)}concat=n={len(v_labels)}:v=1:a=0[vbase]")
    filter_parts.append(f"[vbase]ass='{ass_escaped}'[vsubs]")

    # Audio principal (voz)
    voice_idx = input_idx
    cmd.extend(["-i", str(voiceover_mp3)])
    input_idx += 1

    audio_mix_inputs: List[str] = [f"[{voice_idx}:a]"]

    # Música con sidechain ducking (1 pista Short o N pistas por acto Long-Form)
    valid_tracks = [
        p for p in (music_tracks or []) if p.exists() and p.stat().st_size > 0
    ]
    if not valid_tracks and music_mp3 and music_mp3.exists() and music_mp3.stat().st_size > 0:
        valid_tracks = [music_mp3]

    if len(valid_tracks) == 1:
        music_idx = input_idx
        cmd.extend(["-i", str(valid_tracks[0])])
        input_idx += 1
        filter_parts.append(
            f"[{music_idx}:a]volume=0.42,aloop=loop=-1:size=2e+09,"
            f"atrim=duration={total_voice_duration:.3f},asetpts=PTS-STARTPTS[mus_loop]"
        )
        filter_parts.append(
            f"[mus_loop][{voice_idx}:a]sidechaincompress="
            "threshold=0.25:ratio=3:attack=150:release=350[mus_duck]"
        )
        audio_mix_inputs.append("[mus_duck]")
    elif len(valid_tracks) > 1:
        mus_labels: List[str] = []
        for m_i, track_p in enumerate(valid_tracks):
            m_idx = input_idx
            cmd.extend(["-i", str(track_p)])
            input_idx += 1
            filter_parts.append(f"[{m_idx}:a]volume=0.42,asetpts=PTS-STARTPTS[ma{m_i}]")
            mus_labels.append(f"[ma{m_i}]")
        filter_parts.append(
            f"{''.join(mus_labels)}concat=n={len(mus_labels)}:v=0:a=1,"
            f"aloop=loop=-1:size=2e+09,atrim=duration={total_voice_duration:.3f},"
            "asetpts=PTS-STARTPTS[mus_loop]"
        )
        filter_parts.append(
            f"[mus_loop][{voice_idx}:a]sidechaincompress="
            "threshold=0.25:ratio=3:attack=150:release=350[mus_duck]"
        )
        audio_mix_inputs.append("[mus_duck]")

    # SFX puntuales con adelay
    for sfx_i, (scene_id, sfx_path) in enumerate(sorted(sfx_map.items())):
        if not sfx_path.exists() or sfx_path.stat().st_size == 0:
            continue
        sfx_idx = input_idx
        cmd.extend(["-i", str(sfx_path)])
        input_idx += 1
        delay_ms = int(round(scene_start_times.get(scene_id, 0.0) * 1000))
        filter_parts.append(
            f"[{sfx_idx}:a]volume=0.32,atrim=duration=4.5,"
            f"adelay={delay_ms}|{delay_ms}[sfx{sfx_i}]"
        )
        audio_mix_inputs.append(f"[sfx{sfx_i}]")

    if len(audio_mix_inputs) > 1:
        filter_parts.append(
            f"{''.join(audio_mix_inputs)}amix=inputs={len(audio_mix_inputs)}"
            ":duration=first:normalize=0[aout]"
        )
        audio_map = "[aout]"
    else:
        audio_map = f"{voice_idx}:a"

    cmd.extend(["-filter_complex", ";".join(filter_parts)])
    cmd.extend(["-map", "[vsubs]", "-map", audio_map])
    cmd.extend(
        [
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "18",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "320k",
            "-ar",
            "48000",
            "-ac",
            "2",
            "-t",
            f"{total_voice_duration:.3f}",
            str(output_master),
        ]
    )
    return cmd


def _parse_loudnorm_stats(stderr_text: str) -> Optional[Dict[str, str]]:
    """Extrae el bloque JSON de estadísticas emitido por `loudnorm` en pasada 1."""
    match = re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", stderr_text, re.DOTALL)
    if not match:
        return None
    try:
        data = json.loads(match.group(0))
    except json.JSONDecodeError:
        return None
    required = ("input_i", "input_tp", "input_lra", "input_thresh", "target_offset")
    if not all(k in data for k in required):
        return None
    return {k: str(data[k]) for k in required}


def normalize_audio_loudness(
    ffmpeg_bin: str,
    input_mp4: Path,
    output_mp4: Path,
    target_i: float = -14.0,
    target_tp: float = -1.5,
    target_lra: float = 11.0,
) -> Path:
    """Normaliza el audio del master en 2 pasadas EBU R128 (`-c:v copy`) a -14 LUFS / -1.5 dBTP."""
    pass1_cmd = [
        ffmpeg_bin,
        "-y",
        "-i",
        str(input_mp4),
        "-vn",
        "-af",
        f"loudnorm=I={target_i}:TP={target_tp}:LRA={target_lra}:print_format=json",
        "-f",
        "null",
        "-",
    ]
    pass1 = subprocess.run(pass1_cmd, capture_output=True, text=True, check=True)
    stats = _parse_loudnorm_stats(pass1.stderr or "")
    if stats:
        loudnorm_filter = (
            f"loudnorm=I={target_i}:TP={target_tp}:LRA={target_lra}"
            f":measured_I={stats['input_i']}"
            f":measured_TP={stats['input_tp']}"
            f":measured_LRA={stats['input_lra']}"
            f":measured_thresh={stats['input_thresh']}"
            f":offset={stats['target_offset']}"
            ":linear=true:print_format=summary"
        )
    else:
        loudnorm_filter = f"loudnorm=I={target_i}:TP={target_tp}:LRA={target_lra}"

    pass2_cmd = [
        ffmpeg_bin,
        "-y",
        "-i",
        str(input_mp4),
        "-c:v",
        "copy",
        "-af",
        loudnorm_filter,
        "-c:a",
        "aac",
        "-b:a",
        "320k",
        "-ar",
        "48000",
        "-ac",
        "2",
        str(output_mp4),
    ]
    subprocess.run(pass2_cmd, capture_output=True, check=True)
    return output_mp4


def render_master_video(
    paths: WorkspacePaths,
    output_master: Path,
    subtitles_ass: Path,
    landscape: bool = False,
) -> Path:
    """Ejecuta el montaje completo de Compuerta 5 con `ffmpeg` y normalización a -14 LUFS."""
    ffmpeg, _ = require_ffmpeg_tools()
    voiceover = paths.audio_dir / "voiceover_master.mp3"
    if not voiceover.exists() or voiceover.stat().st_size == 0:
        raise ValidationError(f"Falta locución maestra: {voiceover}")

    assets = resolve_visual_assets(paths)
    if not assets:
        raise ValidationError(
            f"No hay activos visuales (.mp4 o .png) en {paths.video_dir}"
        )

    total_voice_dur = probe_duration_seconds(voiceover)
    durations = load_scene_durations(paths, assets, total_voice_dur)
    clip_durations = {
        a.scene_id: probe_duration_seconds(a.path) for a in assets if a.is_video
    }

    act_tracks = sorted(paths.audio_dir.glob("music_act_*.mp3"))
    music_path = paths.audio_dir / "music_lyria.mp3"
    sfx_files: Dict[str, Path] = {}
    if paths.sfx_dir.exists():
        for sfx in sorted(paths.sfx_dir.glob("*_sfx.mp3")):
            m = _SCENE_ID_RE.search(sfx.stem)
            if m:
                sfx_files[m.group(1).upper()] = sfx

    output_master.parent.mkdir(parents=True, exist_ok=True)
    raw_master = output_master.with_name(f"{output_master.stem}_raw{output_master.suffix}")
    cmd = build_montage_command(
        ffmpeg_bin=ffmpeg,
        assets=assets,
        durations=durations,
        voiceover_mp3=voiceover,
        subtitles_ass=subtitles_ass,
        output_master=raw_master,
        total_voice_duration=total_voice_dur,
        music_mp3=music_path if music_path.exists() else None,
        sfx_files=sfx_files,
        clip_durations=clip_durations,
        landscape=landscape,
        music_tracks=act_tracks,
    )
    try:
        subprocess.run(cmd, capture_output=True, check=True)
        normalize_audio_loudness(ffmpeg, raw_master, output_master)
    finally:
        raw_master.unlink(missing_ok=True)
    return output_master

