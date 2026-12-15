"""Selectores semánticos y patrones de detección para la UI de Google Flow."""

from __future__ import annotations

import re

FLOW_HOME_URL = "https://flow.google.com/"
FLOW_MUSIC_URL = "https://www.flowmusic.app/"

MUSIC_PROMPT_SELECTORS = (
    "[aria-label='Chat message']",
    "textarea[placeholder*='canción' i]",
    "textarea[placeholder*='song' i]",
    "textarea",
)

MUSIC_SUBMIT_SELECTORS = (
    "button[aria-label='Send message']",
    "button[aria-label*='send' i]",
    "button[aria-label*='enviar' i]",
    "button:has-text('arrow_forward')",
    "button:has-text('arrow_upward')",
    "button[type='submit']",
)

# Patrones de URL o texto que indican redirección a login de Google
AUTH_URL_PATTERNS = (
    "accounts.google.com",
    "signin",
    "ServiceLogin",
)

NEW_PROJECT_BUTTON_SELECTORS = (
    "button:has-text('Nuevo proyecto')",
    "button:has-text('New project')",
    "[role='button']:has-text('Nuevo proyecto')",
    "[role='button']:has-text('New project')",
    "a:has-text('Nuevo proyecto')",
    "a:has-text('New project')",
    "div:has-text('Nuevo proyecto')",
    "div:has-text('New project')",
)

SETTINGS_PILL_SELECTORS = (
    "button:has-text('crop_')",
    "button:has-text('Nano Banana')",
    "button:has-text('Veo')",
)

UPLOAD_MEDIA_SELECTORS = (
    "button:has-text('Subir archivo multimedia')",
    "button:has-text('Upload media')",
    "button:has-text('upload')",
)

# Selectores semánticos ordenados por prioridad de fallback
PROMPT_INPUT_SELECTORS = (
    "div[role='textbox'][contenteditable='true']",
    "textarea[placeholder*='prompt' i]",
    "textarea[aria-label*='prompt' i]",
)

GENERATE_BUTTON_SELECTORS = (
    "button:has-text('arrow_forward')",
    "button[aria-label*='generate' i]",
    "button[aria-label*='create' i]",
    "button:has-text('Generate')",
    "button:has-text('Create')",
    "button:has-text('Generar')",
)

FILE_INPUT_SELECTOR = "input[type='file']"

DOWNLOAD_BUTTON_SELECTORS = (
    "button[aria-label*='download' i]",
    "button[aria-label*='descargar' i]",
    "button:has-text('download')",
    "a[download]",
    "button:has-text('Download')",
    "button:has-text('Descargar')",
)

AVATAR_BUTTON_SELECTORS = (
    ".header-user-button",
    "div[role='button'][aria-label*='cuenta' i]",
    "div[role='button'][aria-label*='account' i]",
)

OVERLAY_CLOSE_SELECTORS = (
    ".cdk-overlay-container button:has-text('close')",
    ".cdk-overlay-container button[aria-label*='close' i]",
    ".cdk-overlay-container button[aria-label*='cerrar' i]",
)

# Patrones de texto en UI para lectura de créditos y errores de cuota
CREDITS_REGEX = re.compile(
    r"(\d[\d.,]*)\s*(?:puntos(?:\s+de\s+google\s+flow)?|(?:google\s+flow\s+)?(?:credits?|créditos?))",
    re.IGNORECASE,
)
PROMPT_COST_REGEX = re.compile(r"\b(\d+)\b")
QUOTA_EXHAUSTED_PATTERNS = (
    "out of credits",
    "insufficient credits",
    "no credits remaining",
    "daily limit reached",
    "sin créditos",
    "créditos insuficientes",
)
RATE_LIMIT_PATTERNS = (
    "too many requests",
    "rate limit",
    "try again later",
    "429",
    "actividad inusual",
    "unusual activity",
)

