"""Contratos, validación temprana y utilidades del adaptador Google Flow."""

from __future__ import annotations

import re
from enum import Enum
from pathlib import Path
from typing import Dict, List, Optional, Protocol

from pydantic import BaseModel, Field, field_validator

from veoai_auto.core.errors import FlowExecutionError, ValidationError
from veoai_auto.core.models import AccountRecord

SUPPORTED_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp"}
ACTIVE_IMAGE_MODELS = ("Nano Banana 3", "Nano Banana 2.1", "Nano Banana 2 Lite", "Nano Banana Pro")
ACTIVE_VIDEO_MODELS = ("Veo 3.1 - Lite", "Omni 1.2 Flash")
_AR_FLAG_RE = re.compile(r"\s*--ar\s+\d+:\d+\s*", re.IGNORECASE)


class AspectRatio(str, Enum):
    SQUARE = "1:1"
    PORTRAIT = "9:16"
    LANDSCAPE = "16:9"


class VideoMode(str, Enum):
    FAST = "fast"
    STANDARD = "standard"
    MIXED = "mixed"


class VideoResolution(str, Enum):
    RES_720P = "720p"
    RES_1080P = "1080p"
    RES_4K = "4k"


class FlowAuthRequiredError(FlowExecutionError):
    """La sesión de Google Flow expiró o requiere inicio de sesión manual."""


class FlowQuotaExhaustedError(FlowExecutionError):
    """La cuenta activa agotó sus créditos disponibles en Google Flow."""


class FlowRateLimitError(FlowExecutionError):
    """Google Flow respondió con límite de tasa temporal (HTTP 429 / throttling)."""

    def __init__(self, message: str, retry_after_seconds: int = 60) -> None:
        super().__init__(message)
        self.retry_after_seconds = retry_after_seconds


def strip_ar_flags(prompt: str) -> str:
    """Elimina flags `--ar X:Y` heredados antes de enviar el prompt a Google Flow."""
    cleaned = _AR_FLAG_RE.sub(" ", prompt).strip()
    return re.sub(r"\s{2,}", " ", cleaned)


def validate_image_file(path: Path) -> Path:
    """Valida tempranamente que una imagen local exista y tenga extensión soportada."""
    resolved = path.expanduser().resolve()
    if not resolved.exists() or not resolved.is_file():
        raise ValidationError(f"Imagen de entrada no encontrada: {resolved}")
    if resolved.suffix.lower() not in SUPPORTED_IMAGE_EXTENSIONS:
        raise ValidationError(
            f"Formato de imagen no soportado '{resolved.suffix}' en {resolved}. "
            f"Permitidos: {sorted(SUPPORTED_IMAGE_EXTENSIONS)}"
        )
    if resolved.stat().st_size == 0:
        raise ValidationError(f"La imagen de entrada está vacía (0 bytes): {resolved}")
    return resolved


class ImageRequest(BaseModel):
    """Solicitud de generación o variación de imagen en Google Flow."""

    prompt: str
    output_path: Path
    aspect_ratio: AspectRatio = AspectRatio.PORTRAIT
    model_name: Optional[str] = None
    reference_images: List[Path] = Field(default_factory=list)
    source_image: Optional[Path] = None
    variations: int = Field(default=1, ge=1, le=4)
    flow_project_name: Optional[str] = None
    collection_name: Optional[str] = None

    @field_validator("model_name")
    @classmethod
    def _validate_image_model(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        if value not in ACTIVE_IMAGE_MODELS:
            raise ValueError(
                f"Modelo de imagen no vigente o no soportado: '{value}'. "
                f"Vigentes: {list(ACTIVE_IMAGE_MODELS)}"
            )
        return value

    @field_validator("prompt")
    @classmethod
    def _clean_prompt(cls, value: str) -> str:
        cleaned = strip_ar_flags(value)
        if not cleaned:
            raise ValueError("El prompt no puede estar vacío.")
        return cleaned

    def validate_files(self) -> None:
        for ref in self.reference_images:
            validate_image_file(ref)
        if self.source_image is not None:
            validate_image_file(self.source_image)


class VideoRequest(BaseModel):
    """Solicitud de generación o extensión de video en Google Flow."""

    prompt: str
    output_path: Path
    aspect_ratio: AspectRatio = AspectRatio.PORTRAIT
    video_mode: VideoMode = VideoMode.FAST
    resolution: VideoResolution = VideoResolution.RES_1080P
    model_name: Optional[str] = None
    start_frame: Optional[Path] = None
    end_frame: Optional[Path] = None
    extend_from_video: Optional[Path] = None
    variations: int = Field(default=1, ge=1, le=4)
    flow_project_name: Optional[str] = None
    collection_name: Optional[str] = None

    @field_validator("model_name")
    @classmethod
    def _validate_video_model(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        if value not in ACTIVE_VIDEO_MODELS:
            raise ValueError(
                f"Modelo de video no vigente o no soportado: '{value}'. "
                f"Vigentes: {list(ACTIVE_VIDEO_MODELS)}"
            )
        return value

    @field_validator("prompt")
    @classmethod
    def _clean_prompt(cls, value: str) -> str:
        cleaned = strip_ar_flags(value)
        if not cleaned:
            raise ValueError("El prompt de movimiento no puede estar vacío.")
        return cleaned

    def validate_files(self) -> None:
        if self.start_frame is not None:
            validate_image_file(self.start_frame)
        if self.end_frame is not None:
            validate_image_file(self.end_frame)
        if self.extend_from_video is not None:
            resolved = self.extend_from_video.expanduser().resolve()
            if not resolved.exists() or resolved.stat().st_size == 0:
                raise ValidationError(f"Video base para extender no válido: {resolved}")

    def effective_mode(self) -> VideoMode:
        """Resuelve el modo efectivo (`fast` o `standard`) cuando se solicita `mixed`."""
        if self.video_mode != VideoMode.MIXED:
            return self.video_mode
        if self.start_frame is not None and self.end_frame is not None:
            return VideoMode.STANDARD
        return VideoMode.FAST

    def resolved_model_name(self) -> str:
        """Retorna el modelo vigente a usar en Google Flow (por defecto Veo 3.1 - Lite)."""
        if self.model_name:
            return self.model_name
        return "Veo 3.1 - Lite"


class MusicRequest(BaseModel):
    """Solicitud de generación musical en Google Flow Music (flowmusic.app)."""

    prompt: str
    output_path: Path
    instrumental: bool = True

    @field_validator("prompt")
    @classmethod
    def _clean_prompt(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("El prompt musical no puede estar vacío.")
        return cleaned


class FlowResult(BaseModel):
    """Resultado de una generación completada en Google Flow."""

    output_path: Path
    account_id: str
    credits_before: Optional[int] = None
    credits_after: Optional[int] = None
    credits_spent: Optional[int] = None
    variations_saved: List[Path] = Field(default_factory=list)


class AgentBatchRequest(BaseModel):
    """Solicitud de generación por lote mediante el Agente de Google Flow."""

    prompt: str
    expected_outputs: Dict[str, Path]
    media_kind: str = "image"  # "image" | "video"
    aspect_ratio: AspectRatio = AspectRatio.PORTRAIT
    model_name: Optional[str] = None
    upload_assets: List[Path] = Field(default_factory=list)
    flow_project_name: Optional[str] = None
    create_new_project: bool = False
    replace_existing_assets: bool = False
    video_resolution: VideoResolution = VideoResolution.RES_1080P


class AgentBatchResult(BaseModel):
    """Resultado de un lote ejecutado mediante el Agente de Google Flow."""

    saved: Dict[str, Path] = Field(default_factory=dict)
    failed: Dict[str, str] = Field(default_factory=dict)
    account_id: str
    credits_before: Optional[int] = None
    credits_after: Optional[int] = None
    credits_spent: Optional[int] = None


class FlowSession(Protocol):
    """Sesión activa sobre una cuenta específica de Google Flow."""

    account: AccountRecord

    def sync_credits(self) -> Optional[int]: ...
    def generate_image(self, request: ImageRequest) -> FlowResult: ...
    def generate_video(self, request: VideoRequest) -> FlowResult: ...
    def generate_music(self, request: MusicRequest) -> FlowResult: ...
    def run_agent_batch(self, request: AgentBatchRequest) -> AgentBatchResult: ...
    def close(self) -> None: ...


class FlowAdapter(Protocol):
    """Fábrica/gestor de sesiones para Google Flow."""

    def open_session(self, account: AccountRecord, headless: bool = True) -> FlowSession: ...
    def interactive_login(
        self, account: AccountRecord, target_url: Optional[str] = None
    ) -> None: ...
    def close_all(self) -> None: ...

