"""Motores de audio para Compuerta 4: Vertex AI Lyria, ElevenLabs, edge-tts y SFX."""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from veoai_auto.core.config import get_veoai_home
from veoai_auto.core.errors import ExternalToolError

DEFAULT_PAID_VOICE_ID = "3mmJ2Z5SLZ9OkeZZcv5p"
DEFAULT_FREE_VOICE_ID = "JBFqnCBsd6RMkjVDRZzb"
DEFAULT_EDGE_VOICE = "es-MX-JorgeNeural"

TONE_PRESETS: Dict[str, Tuple[float, float, float]] = {
    "urgent": (0.38, 0.35, 0.85),
    "urgencia": (0.35, 0.30, 0.85),
    "tense": (0.40, 0.30, 0.82),
    "tensión": (0.38, 0.28, 0.85),
    "solemn": (0.65, 0.15, 0.80),
    "solemne": (0.45, 0.25, 0.85),
    "revelatory": (0.48, 0.28, 0.82),
    "revelador": (0.40, 0.26, 0.85),
    "heavy cadence": (0.42, 0.25, 0.85),
    "ominous": (0.58, 0.25, 0.80),
    "ominoso": (0.48, 0.22, 0.85),
    "analytical": (0.62, 0.10, 0.80),
    "analítico": (0.52, 0.16, 0.85),
    "dark": (0.50, 0.20, 0.85),
    "clinical": (0.68, 0.08, 0.80),
    "quirúrgico": (0.55, 0.14, 0.85),
    "mysterious": (0.48, 0.20, 0.80),
    "misterio": (0.48, 0.20, 0.80),
    "steady": (0.52, 0.18, 0.80),
    "skeptical": (0.46, 0.24, 0.82),
    "escéptico": (0.46, 0.24, 0.82),
    "dramatic": (0.40, 0.28, 0.85),
    "whisper": (0.55, 0.22, 0.85),
    "susurro": (0.28, 0.35, 0.85),
    "cold": (0.32, 0.32, 0.85),
    "frío": (0.32, 0.32, 0.85),
    "contemplative": (0.60, 0.16, 0.80),
    "contemplativo": (0.35, 0.30, 0.85),
}


def resolve_voice_settings(tone: str) -> Tuple[float, float, float]:
    """Traduce palabras clave de tono a `(stability, style, similarity_boost)` promedio."""
    lower = tone.lower()
    matched = [vals for key, vals in TONE_PRESETS.items() if key in lower]
    if not matched:
        return (0.50, 0.18, 0.80)
    n = len(matched)
    return (
        round(sum(m[0] for m in matched) / n, 3),
        round(sum(m[1] for m in matched) / n, 3),
        round(sum(m[2] for m in matched) / n, 3),
    )


def slugify_sfx_prompt(prompt: str, max_len: int = 40) -> str:
    """Normaliza un prompt de SFX en un slug de máximo 40 caracteres."""
    slug = re.sub(r"[^a-z0-9]+", "_", prompt.lower()).strip("_")
    return slug[:max_len].strip("_") or "sfx_cue"


def find_binary(name: str) -> Optional[str]:
    """Busca un binario en PATH o en rutas estándar de macOS (/usr/local/bin, /opt/homebrew/bin)."""
    found = shutil.which(name)
    if found:
        return found
    for prefix in ("/usr/local/bin", "/opt/homebrew/bin"):
        candidate = Path(prefix) / name
        if candidate.exists() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def require_ffmpeg_tools() -> Tuple[str, str]:
    """Verifica que `ffmpeg` y `ffprobe` estén disponibles."""
    ffmpeg = find_binary("ffmpeg")
    ffprobe = find_binary("ffprobe")
    if not ffmpeg or not ffprobe:
        raise ExternalToolError(
            "Se requieren 'ffmpeg' y 'ffprobe' en PATH para las Compuertas 4 y 5."
        )
    return ffmpeg, ffprobe


def probe_duration_seconds(audio_path: Path) -> float:
    """Mide la duración exacta de un archivo multimedia usando `ffprobe`."""
    _, ffprobe = require_ffmpeg_tools()
    cmd = [
        ffprobe,
        "-v",
        "error",
        "-show_entries",
        "format=duration",
        "-of",
        "default=noprint_wrappers=1:nokey=1",
        str(audio_path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, check=True)
    return float(res.stdout.strip())


def has_audio_stream(media_path: Path) -> bool:
    """Retorna True si el archivo multimedia (ej. `.mp4` de Flow) contiene pista de audio."""
    if not media_path.exists() or media_path.stat().st_size == 0:
        return False
    try:
        _, ffprobe = require_ffmpeg_tools()
        cmd = [
            ffprobe,
            "-v",
            "error",
            "-select_streams",
            "a",
            "-show_entries",
            "stream=codec_type",
            "-of",
            "csv=p=0",
            str(media_path),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, check=False)
        return res.returncode == 0 and "audio" in (res.stdout or "").lower()
    except Exception:
        return False


def resolve_elevenlabs_pool_path(
    pool_path: Optional[Path] = None,
    search_root: Optional[Path] = None,
) -> Path:
    """Resuelve `api_keys_pool.json` buscando en el proyecto, cwd o `~/.veoai/`."""
    if pool_path is not None:
        return pool_path.expanduser().resolve()
    candidates: List[Path] = [Path.cwd() / "api_keys_pool.json"]
    if search_root is not None:
        candidates.extend(
            [
                search_root / "api_keys_pool.json",
                search_root.parent / "api_keys_pool.json",
                search_root.parent.parent / "api_keys_pool.json",
            ]
        )
    for cand in candidates:
        if cand.exists():
            return cand.resolve()
    return get_veoai_home() / "api_keys_pool.json"


def load_or_create_elevenlabs_pool(
    pool_path: Optional[Path] = None,
    search_root: Optional[Path] = None,
) -> Dict:
    """Carga `api_keys_pool.json` del proyecto o `~/.veoai/api_keys_pool.json`."""
    target = resolve_elevenlabs_pool_path(pool_path, search_root=search_root)
    if not target.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        base = {
            "paid_voice_id": DEFAULT_PAID_VOICE_ID,
            "free_voice_id": DEFAULT_FREE_VOICE_ID,
            "paid_keys": [],
            "free_keys": [],
        }
        target.write_text(json.dumps(base, indent=2), encoding="utf-8")
        return base
    return json.loads(target.read_text(encoding="utf-8"))


def save_elevenlabs_pool(
    data: Dict,
    pool_path: Optional[Path] = None,
    search_root: Optional[Path] = None,
) -> None:
    target = resolve_elevenlabs_pool_path(pool_path, search_root=search_root)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(data, indent=2), encoding="utf-8")


def fetch_elevenlabs_remaining(api_key: str) -> Optional[int]:
    """Consulta el saldo real de caracteres en ElevenLabs."""
    import httpx

    try:
        resp = httpx.get(
            "https://api.elevenlabs.io/v1/user/subscription",
            headers={"xi-api-key": api_key},
            timeout=15.0,
        )
        if resp.status_code != 200:
            return None
        sub = resp.json()
        limit = int(sub.get("character_limit", 0))
        used = int(sub.get("character_count", 0))
        return max(0, limit - used)
    except Exception:
        return None


def iter_elevenlabs_keys(
    pool: Dict,
    required_chars: int,
    prefer_free_first: bool = False,
) -> List[Tuple[str, str]]:
    """Retorna todas las `(api_key, voice_id)` válidas con saldo suficiente en cascada."""
    tiers = (
        [("free_keys", "free_voice_id"), ("paid_keys", "paid_voice_id")]
        if prefer_free_first
        else [("paid_keys", "paid_voice_id"), ("free_keys", "free_voice_id")]
    )
    candidates: List[Tuple[str, str]] = []
    for key_list_name, voice_field in tiers:
        voice_id = pool.get(voice_field, DEFAULT_FREE_VOICE_ID)
        for entry in pool.get(key_list_name, []):
            api_key = entry.get("key") if isinstance(entry, dict) else str(entry)
            if not api_key or api_key.startswith("TU_API_KEY"):
                continue
            remaining = fetch_elevenlabs_remaining(api_key)
            if isinstance(entry, dict) and remaining is not None:
                entry["cached_remaining"] = remaining
            if remaining is not None and remaining >= required_chars:
                candidates.append((api_key, voice_id))
    return candidates


def select_elevenlabs_key(
    pool: Dict,
    required_chars: int,
    prefer_free_first: bool = False,
) -> Optional[Tuple[str, str]]:
    """Selecciona `(api_key, voice_id)` en cascada según saldo real."""
    candidates = iter_elevenlabs_keys(
        pool, required_chars=required_chars, prefer_free_first=prefer_free_first
    )
    return candidates[0] if candidates else None


def generate_lyria_music(
    prompt: str,
    output_mp3: Path,
    gcp_project: Optional[str] = None,
    location: Optional[str] = None,
) -> Path:
    """Genera música instrumental con Vertex AI Lyria (`lyria-002:predict`) y convierte a MP3 320k."""
    import google.auth
    import google.auth.transport.requests
    import httpx

    ffmpeg, _ = require_ffmpeg_tools()
    creds, detected_project = google.auth.default(
        scopes=["https://www.googleapis.com/auth/cloud-platform"]
    )
    project_id = gcp_project or os.environ.get("GOOGLE_CLOUD_PROJECT") or detected_project
    if not project_id:
        raise ExternalToolError(
            "Se requiere GOOGLE_CLOUD_PROJECT o --gcp-project para Vertex AI Lyria."
        )

    loc = location or os.environ.get("GOOGLE_CLOUD_LOCATION", "us-central1")
    creds.refresh(google.auth.transport.requests.Request())
    url = (
        f"https://{loc}-aiplatform.googleapis.com/v1/projects/{project_id}"
        f"/locations/{loc}/publishers/google/models/lyria-002:predict"
    )
    resp = httpx.post(
        url,
        headers={"Authorization": f"Bearer {creds.token}"},
        json={"instances": [{"prompt": prompt}], "parameters": {"sample_count": 1}},
        timeout=120.0,
    )
    if resp.status_code != 200:
        raise ExternalToolError(f"Error Vertex AI Lyria ({resp.status_code}): {resp.text}")

    preds = resp.json().get("predictions", [])
    if not preds or "bytesBase64Encoded" not in preds[0]:
        raise ExternalToolError("Respuesta de Lyria sin audio 'bytesBase64Encoded'.")

    wav_bytes = base64.b64decode(preds[0]["bytesBase64Encoded"])
    output_mp3.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
        tmp.write(wav_bytes)
        tmp_wav = Path(tmp.name)

    try:
        subprocess.run(
            [
                ffmpeg,
                "-y",
                "-i",
                str(tmp_wav),
                "-codec:a",
                "libmp3lame",
                "-b:a",
                "320k",
                str(output_mp3),
            ],
            capture_output=True,
            check=True,
        )
    finally:
        if tmp_wav.exists():
            tmp_wav.unlink()
    return output_mp3


def generate_sfx_elevenlabs(prompt: str, api_key: str, output_mp3: Path) -> Path:
    """Genera un efecto de sonido con ElevenLabs Sound Generation."""
    import httpx

    resp = httpx.post(
        "https://api.elevenlabs.io/v1/sound-generation",
        headers={"xi-api-key": api_key},
        json={"text": prompt, "duration_seconds": 4.0, "prompt_influence": 0.4},
        timeout=60.0,
    )
    if resp.status_code != 200:
        raise ExternalToolError(f"Error ElevenLabs SFX ({resp.status_code}): {resp.text}")
    output_mp3.parent.mkdir(parents=True, exist_ok=True)
    output_mp3.write_bytes(resp.content)
    return output_mp3


def generate_tts_elevenlabs(
    text: str,
    api_key: str,
    voice_id: str,
    tone: str,
    output_mp3: Path,
) -> Path:
    """Genera locución de escena usando ElevenLabs TTS (`eleven_v4`)."""
    import httpx

    stability, style, similarity = resolve_voice_settings(tone)
    resp = httpx.post(
        f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}",
        headers={"xi-api-key": api_key},
        json={
            "text": text,
            "model_id": "eleven_v4",
            "voice_settings": {
                "stability": stability,
                "similarity_boost": similarity,
                "style": style,
                "use_speaker_boost": True,
            },
        },
        timeout=60.0,
    )
    if resp.status_code != 200:
        raise ExternalToolError(f"Error ElevenLabs TTS ({resp.status_code}): {resp.text}")
    output_mp3.parent.mkdir(parents=True, exist_ok=True)
    output_mp3.write_bytes(resp.content)
    return output_mp3


def strip_ssml_tags(text: str) -> str:
    """Elimina etiquetas SSML (ej. `<break time="0.6s" />`) para motores sin soporte SSML."""
    cleaned = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", cleaned).strip()


def ensure_mp3_320k(audio_path: Path) -> Path:
    """Convierte cualquier contenedor de audio (ej. m4a de Flow Music) a MP3 320 kbps."""
    ffmpeg, ffprobe = require_ffmpeg_tools()
    probe = subprocess.run(
        [
            ffprobe,
            "-v",
            "error",
            "-show_entries",
            "format=format_name",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(audio_path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if probe.returncode == 0 and "mp3" in probe.stdout.lower():
        return audio_path

    with tempfile.NamedTemporaryFile(
        dir=str(audio_path.parent), prefix=".conv_", suffix=".mp3", delete=False
    ) as tmp:
        tmp_mp3 = Path(tmp.name)

    try:
        subprocess.run(
            [
                ffmpeg,
                "-y",
                "-i",
                str(audio_path),
                "-codec:a",
                "libmp3lame",
                "-b:a",
                "320k",
                str(tmp_mp3),
            ],
            capture_output=True,
            check=True,
        )
        os.replace(tmp_mp3, audio_path)
    finally:
        if tmp_mp3.exists():
            tmp_mp3.unlink()
    return audio_path


def generate_tts_edge(text: str, output_mp3: Path, voice: str = DEFAULT_EDGE_VOICE) -> Path:
    """Fallback gratuito de locución usando `edge-tts` (sanitizando tags SSML)."""
    import asyncio
    import edge_tts

    output_mp3.parent.mkdir(parents=True, exist_ok=True)
    clean_text = strip_ssml_tags(text)

    async def _run() -> None:
        communicate = edge_tts.Communicate(clean_text, voice=voice, rate="-4%")
        await communicate.save(str(output_mp3))

    asyncio.run(_run())
    return output_mp3


def concatenate_audio_mp3(clips: List[Path], output_mp3: Path) -> Path:
    """Concatena clips MP3 en orden usando `ffmpeg` a 320 kbps."""
    ffmpeg, _ = require_ffmpeg_tools()
    if not clips:
        raise ExternalToolError("No hay clips de voz para concatenar.")
    output_mp3.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as tmp:
        for clip in clips:
            safe_path = str(clip.resolve()).replace("'", "'\\''")
            tmp.write(f"file '{safe_path}'\n")
        list_path = Path(tmp.name)

    try:
        subprocess.run(
            [
                ffmpeg,
                "-y",
                "-f",
                "concat",
                "-safe",
                "0",
                "-i",
                str(list_path),
                "-codec:a",
                "libmp3lame",
                "-b:a",
                "320k",
                str(output_mp3),
            ],
            capture_output=True,
            check=True,
        )
    finally:
        if list_path.exists():
            list_path.unlink()
    return output_mp3

