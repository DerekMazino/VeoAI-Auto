"""Operaciones de subtítulos dinámicos ASS (Whisper) y montaje maestro FFmpeg."""

from __future__ import annotations

import json
import re
import subprocess
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from veoai_auto.core.errors import ExternalToolError, ValidationError
from veoai_auto.core.workspace import WorkspacePaths
from veoai_auto.media.audio_engines import (
    has_audio_stream,
    probe_duration_seconds,
    require_ffmpeg_tools,
)

_SCENE_ID_RE = re.compile(r"((?:S|L)_\d+)", re.IGNORECASE)
HAIRLINE_TRIM_PX = 4

GENERIC_SPELLING_FIXES: Dict[str, str] = {
    "horisonte": "horizonte",
    "horisontes": "horizontes",
    "ultimo": "último",
    "cronicas": "crónicas",
}

GENERIC_PHRASE_FIXES: List[Tuple[str, str]] = [
    (r"\bsobresellado\b", "sobre sellado"),
    (r"\bantepicos\b", "ante picos"),
    (r"\bsu gestión psicológica\b", "su sugestión psicológica"),
]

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
Style: DocDefault,Montserrat Bold,52,&H00FFFFFF,&H0000FFFF,&H00000000,&H90000000,-1,0,0,0,100,100,0.5,0,1,4,2,2,140,140,68,1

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


def _strip_accents(text: str) -> str:
    nfkd = unicodedata.normalize("NFD", text)
    return "".join(ch for ch in nfkd if unicodedata.category(ch) != "Mn")


def _spanish_phonetic_key(word: str) -> str:
    """Clave fonética determinista para español (seseo, yeísmo, b/v, h muda, tildes)."""
    w = _strip_accents(word.lower())
    w = re.sub(r"[^a-zñ]", "", w)
    if not w:
        return ""
    w = w.replace("ch", "C")
    w = w.replace("qu", "k")
    w = w.replace("x", "ks")
    w = re.sub(r"c([ei])", r"s\1", w)
    w = w.replace("c", "k")
    w = w.replace("z", "s")
    w = w.replace("v", "b")
    w = w.replace("ll", "y")
    w = re.sub(r"y(?![aeiou])", "i", w)
    w = re.sub(r"g([ei])", r"j\1", w)
    w = w.replace("h", "")
    return w


def apply_phrase_fixes(text: str) -> str:
    """Corrige errores frecuentes de segmentación de frases en Whisper español."""
    def _repl(match: re.Match, replacement: str) -> str:
        return (
            replacement[0].upper() + replacement[1:]
            if match.group(0)[:1].isupper()
            else replacement
        )

    for pattern, replacement in GENERIC_PHRASE_FIXES:
        text = re.sub(
            pattern,
            lambda m, r=replacement: _repl(m, r),
            text,
            flags=re.IGNORECASE,
        )
    return text


def build_spelling_context(paths: Optional[WorkspacePaths] = None) -> Dict[str, Any]:
    """Extrae vocabulario canónico, claves fonéticas y nombres propios desde el guion y `state.json`."""
    raw_texts: List[str] = []
    if paths is not None:
        if paths.sound_script.exists():
            content = paths.sound_script.read_text(encoding="utf-8")
            quoted_lines = [
                line.lstrip(">").strip()
                for line in content.splitlines()
                if line.strip().startswith(">")
            ]
            spoken = [ln for ln in quoted_lines if ln[:1] in ('"', "“", "«")]
            if spoken:
                raw_texts.extend(re.sub(r"<[^>]+>", " ", ln).strip() for ln in spoken)
            elif quoted_lines:
                raw_texts.extend(quoted_lines)
            else:
                raw_texts.append(content)

        state_file = paths.input_root / "state.json"
        if state_file.exists():
            try:
                st = json.loads(state_file.read_text(encoding="utf-8"))
                meta = st.get("short_metadata") or st.get("episode_metadata") or {}
                for key in ("working_title", "title", "core_hook", "final_payoff", "closing_question"):
                    if meta.get(key):
                        raw_texts.append(str(meta[key]))
            except Exception:
                pass

    full_reference = " ".join(raw_texts)
    tokens = re.findall(r"[A-Za-zÁÉÍÓÚÜÑáéíóúüñ]+", full_reference)

    canonical_vocab: Dict[str, str] = {}
    phonetic_buckets: Dict[str, Set[str]] = {}
    for tok in tokens:
        low = tok.lower()
        if low not in canonical_vocab:
            canonical_vocab[low] = low
        pkey = _spanish_phonetic_key(tok)
        if len(pkey) >= 4:
            phonetic_buckets.setdefault(pkey, set()).add(low)

    lowercase_seen = {tok.lower() for tok in tokens if tok == tok.lower()}
    proper_names: Set[str] = set()
    for ref in raw_texts:
        clean = re.sub(r"\s+", " ", ref).strip()
        if not clean:
            continue
        for m in re.finditer(r"[A-Za-zÁÉÍÓÚÜÑáéíóúüñ]+", clean):
            word = m.group(0)
            if not word[0].isupper():
                continue
            low_word = word.lower()
            if low_word in lowercase_seen or low_word in GENERIC_SPELLING_FIXES:
                continue
            prev = clean[: m.start()].rstrip()
            if not prev or prev[-1] in '.:;!?…"\'«¡¿':
                continue
            proper_names.add(low_word)
    proper_names.update(_strip_accents(name) for name in list(proper_names))

    phonetic_unique: Dict[str, str] = {}
    for pkey, forms in phonetic_buckets.items():
        if len(forms) == 1:
            only_low = next(iter(forms))
            phonetic_unique[pkey] = canonical_vocab[only_low]

    return {
        "canonical_vocab": canonical_vocab,
        "phonetic_unique": phonetic_unique,
        "proper_names": proper_names,
    }


def apply_spelling_correction(raw_word: str, spelling_ctx: Dict[str, Any]) -> str:
    """Corrige ortografía y tildes de un token de Whisper preservando puntuación."""
    m = re.match(
        r"^([^A-Za-zÁÉÍÓÚÜÑáéíóúüñ]*)([A-Za-zÁÉÍÓÚÜÑáéíóúüñ]+)([^A-Za-zÁÉÍÓÚÜÑáéíóúüñ]*)$",
        raw_word.strip(),
    )
    if not m:
        return raw_word.strip()

    prefix, core, suffix = m.groups()
    low = core.lower()
    canonical_vocab = spelling_ctx.get("canonical_vocab", {})
    phonetic_unique = spelling_ctx.get("phonetic_unique", {})
    proper_names = spelling_ctx.get("proper_names", set())

    corrected = core
    if low in GENERIC_SPELLING_FIXES:
        corrected = GENERIC_SPELLING_FIXES[low]
    elif low in canonical_vocab:
        corrected = canonical_vocab[low]
    else:
        pkey = _spanish_phonetic_key(core)
        if pkey in phonetic_unique:
            corrected = phonetic_unique[pkey]

    if corrected:
        corr_low = corrected.lower()
        if core.isupper() and len(core) > 1:
            corrected = corrected.upper()
        elif (
            low in proper_names
            or corr_low in proper_names
            or _strip_accents(corr_low) in proper_names
            or core[0].isupper()
        ):
            corrected = corrected[0].upper() + corrected[1:]
        else:
            corrected = corrected[0].lower() + corrected[1:]

    return f"{prefix}{corrected}{suffix}"


def _synthesize_word_timings(text: str, start: float, end: float) -> List[WordTiming]:
    """Reconstruye tiempos por palabra cuando Whisper omite `word_timestamps` en el primer segmento."""
    words = [w for w in (text or "").split() if w.strip()]
    if not words:
        return []
    span = max(0.05, float(end) - float(start))
    weights = [max(1, len(re.sub(r"[^A-Za-zÁÉÍÓÚÜÑáéíóúüñ]", "", w))) for w in words]
    total_weight = sum(weights)
    timed: List[WordTiming] = []
    cursor = float(start)
    for idx, (w, weight) in enumerate(zip(words, weights)):
        dur = span * (weight / total_weight)
        w_start = cursor
        w_end = float(end) if idx == len(words) - 1 else min(cursor + dur, float(end))
        timed.append(WordTiming(word=w, start=w_start, end=w_end))
        cursor = w_end
    return timed


def format_ass_time(seconds: float) -> str:
    """Convierte segundos a formato de tiempo ASS (`H:MM:SS.cs`)."""
    cs_total = max(0, int(round(seconds * 100)))
    hours, rem = divmod(cs_total, 360000)
    minutes, rem = divmod(rem, 6000)
    secs, cs = divmod(rem, 100)
    return f"{hours}:{minutes:02d}:{secs:02d}.{cs:02d}"


def format_srt_time(seconds: float) -> str:
    """Convierte segundos a formato de tiempo SRT (`HH:MM:SS,mmm`)."""
    ms_total = max(0, int(round(seconds * 1000)))
    hours, rem = divmod(ms_total, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    secs, millis = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"


def build_srt_subtitles(
    words: List[WordTiming],
    output_srt: Path,
    chunk_size: int = 6,
) -> Path:
    """Genera archivo `.srt` con frases limpias listas para YouTube Studio."""
    blocks: List[str] = []
    idx = 1
    for i in range(0, len(words), chunk_size):
        chunk = words[i : i + chunk_size]
        if not chunk:
            continue
        start_str = format_srt_time(chunk[0].start)
        end_str = format_srt_time(max(chunk[-1].end, chunk[0].start + 0.05))
        phrase = apply_phrase_fixes(" ".join(w.word.strip() for w in chunk))
        blocks.append(f"{idx}\n{start_str} --> {end_str}\n{phrase}\n")
        idx += 1
    output_srt.parent.mkdir(parents=True, exist_ok=True)
    output_srt.write_text("\n".join(blocks), encoding="utf-8")
    return output_srt


def build_ass_subtitles(
    words: List[WordTiming],
    output_ass: Path,
    chunk_size: Optional[int] = None,
    landscape: bool = False,
) -> Path:
    """Genera `.ass` (frases limpias `DocDefault` en 16:9; 3 palabras con destaque amarillo en 9:16)."""
    eff_chunk = chunk_size if chunk_size is not None else (6 if landscape else 3)
    lines: List[str] = [ASS_HEADER_16X9 if landscape else ASS_HEADER]

    for i in range(0, len(words), eff_chunk):
        chunk = words[i : i + eff_chunk]
        if not chunk:
            continue
        if landscape:
            start_str = format_ass_time(chunk[0].start)
            end_str = format_ass_time(max(chunk[-1].end, chunk[0].start + 0.05))
            phrase = apply_phrase_fixes(" ".join(w.word.strip() for w in chunk))
            lines.append(f"Dialogue: 0,{start_str},{end_str},DocDefault,,0,0,0,,{phrase}")
        else:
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
    output_srt: Optional[Path] = None,
    paths: Optional[WorkspacePaths] = None,
    whisper_model: str = "small",
) -> Path:
    """Transcribe `voiceover_master.mp3` con `faster-whisper`, blindaje ortográfico y `.srt` opcional."""
    try:
        from faster_whisper import WhisperModel
    except ImportError as exc:
        raise ExternalToolError(
            "faster-whisper no está instalado. Ejecuta: pip install '.[media]'"
        ) from exc

    spelling_ctx = build_spelling_context(paths)
    model = WhisperModel(whisper_model, device="cpu", compute_type="int8")
    segments, _ = model.transcribe(
        str(voiceover_mp3), language="es", word_timestamps=True
    )
    words: List[WordTiming] = []
    for seg in segments:
        raw_words = [w for w in (getattr(seg, "words", None) or []) if w.word and w.word.strip()]
        if not raw_words and (getattr(seg, "text", "") or "").strip():
            timed_tokens = _synthesize_word_timings(seg.text, float(seg.start), float(seg.end))
        else:
            timed_tokens = [
                WordTiming(word=w.word.strip(), start=float(w.start), end=float(w.end))
                for w in raw_words
            ]
        for wt in timed_tokens:
            fixed = apply_spelling_correction(wt.word, spelling_ctx)
            words.append(WordTiming(word=fixed, start=wt.start, end=wt.end))

    if output_srt is not None:
        build_srt_subtitles(words, output_srt, chunk_size=6 if landscape else 3)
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


def build_long_ken_burns(idx: int, frames: int, out_w: int, out_h: int) -> str:
    """Alterna 4 movimientos 2.5D en 16:9 interpolados exactamente sobre toda la duración."""
    denom = max(1, frames - 1)
    variant = idx % 4
    if variant == 0:
        return (
            f"zoompan=z='1.0+0.12*min(on/{denom},1)':d={frames}:"
            f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s={out_w}x{out_h}:fps=30"
        )
    if variant == 1:
        return (
            f"zoompan=z='1.12-0.12*min(on/{denom},1)':d={frames}:"
            f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s={out_w}x{out_h}:fps=30"
        )
    if variant == 2:
        return (
            f"zoompan=z='1.08':d={frames}:"
            f"x='(iw-iw/zoom)*min(on/{denom},1)':y='ih/2-(ih/zoom/2)':s={out_w}x{out_h}:fps=30"
        )
    return (
        f"zoompan=z='1.08':d={frames}:"
        f"x='(iw-iw/zoom)*(1-min(on/{denom},1))':y='ih/2-(ih/zoom/2)':s={out_w}x{out_h}:fps=30"
    )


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
    burn_subs: Optional[bool] = None,
    clip_audio_scenes: Optional[Set[str]] = None,
    keep_clip_audio: bool = True,
) -> List[str]:
    """Construye el comando `ffmpeg` completo con Ken Burns, subtítulos opcionales, audio nativo y ducking."""
    effective_burn = (not landscape) if burn_subs is None else burn_subs
    cmd: List[str] = [ffmpeg_bin, "-y"]
    filter_parts: List[str] = []
    v_labels: List[str] = []
    clip_audio_labels: List[str] = []
    clip_audio_set = clip_audio_scenes or set()
    sfx_map = sfx_files or {}
    clip_durs = clip_durations or {}
    out_w, out_h = (1920, 1080) if landscape else (1080, 1920)
    kb_w, kb_h = (3840, 2160) if landscape else (2160, 3840)

    input_idx = 0
    scene_start_times: Dict[str, float] = {}
    acc_time = 0.0

    trim = HAIRLINE_TRIM_PX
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
                f"[{input_idx}:v]crop=iw-{2 * trim}:ih-{2 * trim}:{trim}:{trim},"
                f"scale={out_w}:{out_h}:force_original_aspect_ratio=increase,"
                f"crop={out_w}:{out_h},setpts={pts_factor:.4f}*PTS,fps=30,"
                f"trim=duration={target_dur:.3f},setpts=PTS-STARTPTS[v{idx}]"
            )
            if keep_clip_audio and asset.scene_id in clip_audio_set:
                fade_d = min(0.3, target_dur / 4.0)
                fade_out_st = max(0.0, target_dur - fade_d)
                delay_ms = int(round(scene_start_times[asset.scene_id] * 1000))
                filter_parts.append(
                    f"[{input_idx}:a]aformat=channel_layouts=stereo,volume=0.30,"
                    f"atrim=duration={target_dur:.4f},asetpts=PTS-STARTPTS,"
                    f"afade=t=in:st=0:d={fade_d:.3f},"
                    f"afade=t=out:st={fade_out_st:.3f}:d={fade_d:.3f},"
                    f"adelay={delay_ms}|{delay_ms}[clipa{idx}]"
                )
                clip_audio_labels.append(f"[clipa{idx}]")
        else:
            cmd.extend(["-loop", "1", "-t", f"{target_dur:.3f}", "-i", str(asset.path)])
            frames = max(1, int(round(target_dur * 30)))
            if landscape:
                kb_filter = build_long_ken_burns(idx, frames, out_w, out_h)
            else:
                denom = max(1, frames - 1)
                zoom_expr = (
                    f"1.0+0.15*min(on/{denom},1)"
                    if idx % 2 == 0
                    else f"1.15-0.15*min(on/{denom},1)"
                )
                kb_filter = (
                    f"zoompan=z='{zoom_expr}':d={frames}:"
                    f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s={out_w}x{out_h}:fps=30"
                )
            filter_parts.append(
                f"[{input_idx}:v]scale={kb_w}:{kb_h}:force_original_aspect_ratio=increase,"
                f"crop={kb_w}:{kb_h},{kb_filter},"
                f"trim=duration={target_dur:.4f},setpts=PTS-STARTPTS[v{idx}]"
            )
        v_labels.append(f"[v{idx}]")
        input_idx += 1

    # Concatenar video y quemar subtítulos ASS solo si `effective_burn` está activo
    filter_parts.append(f"{''.join(v_labels)}concat=n={len(v_labels)}:v=1:a=0[vbase]")
    if effective_burn:
        ass_escaped = str(subtitles_ass.resolve()).replace("\\", "/").replace(":", "\\:")
        filter_parts.append(f"[vbase]ass='{ass_escaped}'[vsubs]")
        video_map = "[vsubs]"
    else:
        video_map = "[vbase]"

    # Audio principal (voz)
    voice_idx = input_idx
    cmd.extend(["-i", str(voiceover_mp3)])
    input_idx += 1

    audio_mix_inputs: List[str] = [f"[{voice_idx}:a]"] + clip_audio_labels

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
    cmd.extend(["-map", video_map, "-map", audio_map])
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
    burn_subs: Optional[bool] = None,
    keep_clip_audio: bool = True,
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
    clip_audio_scenes = (
        {a.scene_id for a in assets if a.is_video and has_audio_stream(a.path)}
        if keep_clip_audio
        else set()
    )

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
        burn_subs=burn_subs,
        clip_audio_scenes=clip_audio_scenes,
        keep_clip_audio=keep_clip_audio,
    )
    try:
        subprocess.run(cmd, capture_output=True, check=True)
        normalize_audio_loudness(ffmpeg, raw_master, output_master)
    finally:
        raw_master.unlink(missing_ok=True)
    return output_master

