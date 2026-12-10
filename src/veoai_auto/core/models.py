"""Modelos Pydantic para cuentas, créditos y configuración de workspace."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Dict, List, Optional

from pydantic import BaseModel, Field


class AccountStatus(str, Enum):
    ACTIVE = "ACTIVE"
    EXHAUSTED = "EXHAUSTED"
    COOLDOWN = "COOLDOWN"
    NEEDS_AUTH = "NEEDS_AUTH"
    DISABLED = "DISABLED"


class AccountPlan(str, Enum):
    FREE = "free"
    PLUS = "plus"
    PRO = "pro"
    ULTRA = "ultra"


class SelectionStrategy(str, Enum):
    DRAIN_FIRST = "drain_first"
    HIGHEST_BALANCE = "highest_balance"
    ROUND_ROBIN = "round_robin"


class AccountRecord(BaseModel):
    """Estado persistido de una cuenta individual de Google Flow."""

    account_id: str
    email: str = ""
    plan: AccountPlan = AccountPlan.FREE
    reserved_for_long_form: bool = False
    profile_dir: str
    daily_allowance: int = 50
    monthly_allowance: int = 0
    monthly_reset_day: Optional[int] = None
    credits_remaining: int = 50
    first_used_in_cycle_at: Optional[datetime] = None
    last_reset_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc)
    )
    last_monthly_reset_at: Optional[datetime] = None
    last_synced_at: Optional[datetime] = None
    last_used_at: Optional[datetime] = None
    status: AccountStatus = AccountStatus.ACTIVE
    cooldown_until: Optional[datetime] = None
    priority: int = 1


class AccountsPool(BaseModel):
    """Registro raíz del pool multi-cuenta de Google Flow."""

    version: int = 1
    reset_timezone: str = "UTC"
    daily_allowance: int = 50
    strategy: SelectionStrategy = SelectionStrategy.DRAIN_FIRST
    round_robin_index: int = 0
    last_daily_credit_check_date: Optional[str] = None
    last_daily_credit_check_at: Optional[datetime] = None
    accounts: List[AccountRecord] = Field(default_factory=list)


class WorkspaceConfig(BaseModel):
    """Mapeo opcional de rutas relativas para proyectos multimedia personalizados."""

    project_name: Optional[str] = None
    prompts_subdir: str = "prompts"
    character_sheets_file: str = "character_sheets.md"
    object_sheets_file: str = "object_sheets.md"
    location_sheets_file: str = "location_sheets.md"
    scene_keyframes_file: str = "scene_keyframes_9x16.md"
    sound_script_relpath: str = "audio/sound_script.md"
    characters_subdir: str = "characters"
    props_subdir: str = "props"
    locations_subdir: str = "locations"
    keyframes_subdir: str = "video/keyframes"
    video_subdir: str = "video"
    audio_subdir: str = "audio"
    sfx_subdir: str = "audio/sfx"
    scenes_temp_subdir: str = "audio/scenes_temp"
    output_subdir: str = "output"
    thumbnails_subdir: str = "thumbnails"
    sfx_library_dir: Optional[str] = None
    extra_paths: Dict[str, str] = Field(default_factory=dict)


class CreditHistoryEntry(BaseModel):
    """Registro individual de consumo de créditos por solicitud."""

    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    account_id: str
    plan: str = "free"
    operation: str  # "image" | "video"
    model: str = ""
    project: str = ""
    output_path: str = ""
    credits_before: Optional[int] = None
    credits_after: Optional[int] = None
    credits_spent: int = 0
    is_regeneration: bool = False

