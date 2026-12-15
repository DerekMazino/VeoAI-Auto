"""Implementación del adaptador Google Flow usando Playwright y perfiles persistentes."""

from __future__ import annotations

import atexit
import os
import re
import signal
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from veoai_auto.core.errors import FlowExecutionError
from veoai_auto.core.models import AccountRecord
from veoai_auto.parsers.flow_agent import sanitize_agent_prompt_text
from veoai_auto.flow.adapter import (
    AgentBatchRequest,
    AgentBatchResult,
    FlowAuthRequiredError,
    FlowQuotaExhaustedError,
    FlowRateLimitError,
    FlowResult,
    ImageRequest,
    MusicRequest,
    VideoRequest,
)
from veoai_auto.flow.selectors import (
    AUTH_URL_PATTERNS,
    AVATAR_BUTTON_SELECTORS,
    CREDITS_REGEX,
    DOWNLOAD_BUTTON_SELECTORS,
    FILE_INPUT_SELECTOR,
    FLOW_HOME_URL,
    FLOW_MUSIC_URL,
    GENERATE_BUTTON_SELECTORS,
    MUSIC_PROMPT_SELECTORS,
    MUSIC_SUBMIT_SELECTORS,
    NEW_PROJECT_BUTTON_SELECTORS,
    OVERLAY_CLOSE_SELECTORS,
    PROMPT_COST_REGEX,
    PROMPT_INPUT_SELECTORS,
    QUOTA_EXHAUSTED_PATTERNS,
    RATE_LIMIT_PATTERNS,
    SETTINGS_PILL_SELECTORS,
    UPLOAD_MEDIA_SELECTORS,
)


def _import_playwright() -> Any:
    try:
        from playwright.sync_api import sync_playwright

        return sync_playwright
    except ImportError as exc:
        raise FlowExecutionError(
            "Playwright no está instalado. Ejecuta: pip install '.[flow]' && playwright install chromium"
        ) from exc


def rewrite_prompt_mentions_for_labels(
    prompt: str, mention_to_label: Dict[str, str]
) -> str:
    """Reescribe menciones `@stem` al `aria-label` real en Flow (ej. `@S_01_start` -> `@S_01_start.png`)."""
    updated = prompt
    for stem, actual_label in mention_to_label.items():
        if not stem or not actual_label or actual_label.lower() == stem.lower():
            continue
        pattern = re.compile(rf"@({re.escape(stem)})(?![A-Za-z0-9_.])")
        updated = pattern.sub(f"@{actual_label}", updated)
    return updated


class PlaywrightFlowSession:
    """Sesión persistente de navegador para una cuenta de Google Flow."""

    def __init__(
        self,
        account: AccountRecord,
        playwright_ctx: Any,
        browser_ctx: Any,
        poll_interval: float = 5.0,
        video_timeout: float = 300.0,
        image_timeout: float = 90.0,
        keep_projects: bool = False,
    ) -> None:
        self.account = account
        self._pw = playwright_ctx
        self._context = browser_ctx
        self._poll_interval = poll_interval
        self._video_timeout = video_timeout
        self._image_timeout = image_timeout
        self._keep_projects = keep_projects
        self._current_project_key: Optional[str] = None
        self._current_project_root_url: Optional[str] = None
        self._known_project_assets: set[str] = set()
        self._page = browser_ctx.pages[0] if browser_ctx.pages else browser_ctx.new_page()

    def _rename_current_project(self, title: str) -> None:
        """Asigna un nombre asociativo al proyecto actual en Google Flow (best-effort)."""
        if not title or "/project/" not in self._page.url:
            return
        try:
            self._accept_upload_rights_modal()
            self._dismiss_overlays()
            self._page.wait_for_timeout(500)

            title_input_selectors = (
                "input[aria-label*='Texto editable' i]",
                "input[aria-label*='Editable text' i]",
                "input[aria-label*='Nombre del proyecto' i]",
                "input[aria-label*='Project name' i]",
                "input[aria-label*='Project title' i]",
                "header input[type='text']",
                "nav input[type='text']",
                "input[type='text']:focus",
            )

            def _fill_title_input() -> bool:
                inp = self._find_first_locator(title_input_selectors, timeout_ms=2_500)
                if inp is None:
                    return False
                inp.click(timeout=2_000)
                inp.fill(title)
                self._page.keyboard.press("Enter")
                self._page.wait_for_timeout(600)
                return True

            # Intento 1: menú de opciones del proyecto ("Más opciones del proyecto" / "More project options")
            more_btn = self._find_first_locator(
                (
                    "button[aria-label*='Más opciones del proyecto' i]",
                    "button[aria-label*='More project options' i]",
                    "button[aria-label*='Project options' i]",
                    "button[aria-label*='Opciones del proyecto' i]",
                ),
                timeout_ms=3_000,
            )
            if more_btn is not None:
                more_btn.click(timeout=3_000)
                self._page.wait_for_timeout(400)
                ren_item = self._find_first_locator(
                    (
                        ".cdk-overlay-container [role='menuitem']:has-text('Cambiar nombre')",
                        ".cdk-overlay-container [role='menuitem']:has-text('Rename')",
                        ".cdk-overlay-container button:has-text('Cambiar nombre')",
                        ".cdk-overlay-container button:has-text('Rename')",
                    ),
                    timeout_ms=2_500,
                )
                if ren_item is not None:
                    ren_item.click(timeout=3_000)
                    self._page.wait_for_timeout(400)
                    if _fill_title_input():
                        return
                self._dismiss_overlays()

            # Intento 2: clic directo en botón/título editable del header en la UI actual de Flow
            direct_title = self._find_first_locator(
                (
                    "button[aria-label*='Cambiar nombre' i]",
                    "button[aria-label*='Rename' i]",
                    "button[aria-label*='Edit project' i]",
                    "button[aria-label*='Editar proyecto' i]",
                    "header [contenteditable='true']",
                    "header button:has-text('Untitled')",
                    "header button:has-text('Sin título')",
                    "header span:has-text('Untitled')",
                    "header span:has-text('Sin título')",
                ),
                timeout_ms=2_000,
            )
            if direct_title is not None:
                direct_title.click(timeout=2_500)
                self._page.wait_for_timeout(400)
                if _fill_title_input():
                    return
                # Si el propio elemento es contenteditable
                try:
                    self._page.keyboard.press("Meta+A")
                    self._page.keyboard.type(title)
                    self._page.keyboard.press("Enter")
                    self._page.wait_for_timeout(500)
                    return
                except Exception:
                    pass
        except Exception:
            self._dismiss_overlays()

    def _ensure_projects_tab_visible(self) -> None:
        """En la nueva portada de Flow, baja a la sección de proyectos y activa la pestaña 'Proyectos'."""
        try:
            self._dismiss_overlays()
            tab = self._find_first_locator(
                (
                    "button[role='tab']:has-text('Proyectos')",
                    "button[role='tab']:has-text('Projects')",
                    "button:has-text('Proyectos')",
                    "button:has-text('Projects')",
                ),
                timeout_ms=3_000,
            )
            if tab is not None:
                try:
                    tab.scroll_into_view_if_needed(timeout=3_000)
                except Exception:
                    pass
                if tab.get_attribute("aria-selected") != "true":
                    tab.click(timeout=3_000)
                    self._page.wait_for_timeout(1_200)
            self._page.evaluate("window.scrollBy(0, 500)")
            self._page.wait_for_timeout(800)
        except Exception:
            pass

    def _open_existing_project_by_name(self, project_name: str) -> bool:
        """Busca en la portada de Flow un proyecto existente con nombre `project_name` y lo abre."""
        if not project_name:
            return False
        try:
            self._ensure_projects_tab_visible()
            # Esperar brevemente a que cargue la grilla/lista de proyectos
            try:
                self._page.locator("a[href*='/project/']").first.wait_for(
                    state="visible", timeout=4_000
                )
            except Exception:
                self._page.wait_for_timeout(1_500)

            clicked = self._page.evaluate(
                """(targetName) => {
                    const target = targetName.trim().toLowerCase();
                    const candidates = Array.from(
                        document.querySelectorAll("a[href*='/project/'], [role='link'], [role='listitem'], div, li, article")
                    );
                    for (const el of candidates) {
                        if (el.closest('.cdk-overlay-container')) continue;
                        const text = (el.innerText || '').trim();
                        if (!text || text.length > 250) continue;
                        const lines = text.split(/\\r?\\n/).map(l => l.trim().toLowerCase()).filter(Boolean);
                        if (lines.includes(target)) {
                            const link = el.matches("a[href*='/project/']")
                                ? el
                                : (el.querySelector("a[href*='/project/']") || el);
                            link.scrollIntoView({ block: 'center' });
                            link.click();
                            return true;
                        }
                    }
                    return false;
                }""",
                project_name,
            )
            if not clicked:
                return False
            self._page.wait_for_url("**/project/**", timeout=20_000)
            self._page.wait_for_timeout(2_500)
            return "/project/" in self._page.url
        except Exception:
            return False

    def _ensure_flow_ready(
        self, force_new: bool = False, project_name: Optional[str] = None
    ) -> Optional[str]:
        if (
            not force_new
            and project_name
            and self._current_project_key == project_name
            and self._current_project_root_url
        ):
            if "/project/" not in self._page.url:
                self._page.goto(
                    self._current_project_root_url,
                    wait_until="domcontentloaded",
                    timeout=30_000,
                )
                self._page.wait_for_timeout(2_000)
            self._check_page_errors()
            return self._page.url if "/project/" in self._page.url else None

        need_new_for_gate = bool(
            project_name
            and "/project/" in self._page.url
            and self._current_project_key != project_name
        )
        should_create = force_new or need_new_for_gate or "/project/" not in self._page.url

        if should_create and "/project/" in self._page.url:
            self._page.goto(FLOW_HOME_URL, wait_until="domcontentloaded", timeout=45_000)
            self._page.wait_for_timeout(2_500)
        elif "flow.google.com" not in self._page.url and "labs.google" not in self._page.url:
            self._page.goto(FLOW_HOME_URL, wait_until="domcontentloaded", timeout=45_000)
            self._page.wait_for_timeout(3_000)
        self._check_page_errors()

        if should_create or "/project/" not in self._page.url:
            if not force_new and project_name and self._open_existing_project_by_name(project_name):
                self._check_page_errors()
                self._current_project_key = project_name
                self._current_project_root_url = self._page.url.split("/collection/")[0]
                self._known_project_assets.clear()
                return self._page.url

            self._ensure_projects_tab_visible()
            self._dismiss_overlays()
            new_btn = self._find_first_locator(NEW_PROJECT_BUTTON_SELECTORS, timeout_ms=5_000)
            if new_btn is not None:
                try:
                    new_btn.scroll_into_view_if_needed(timeout=3_000)
                except Exception:
                    pass
                new_btn.click()
                self._page.wait_for_url("**/project/**", timeout=30_000)
                self._page.wait_for_timeout(2_500)
            self._check_page_errors()
            if project_name:
                self._rename_current_project(project_name)
                self._current_project_key = project_name
            self._current_project_root_url = self._page.url.split("/collection/")[0]
            self._known_project_assets.clear()
        elif project_name and self._current_project_key is None:
            self._rename_current_project(project_name)
            self._current_project_key = project_name
            self._current_project_root_url = self._page.url.split("/collection/")[0]
        elif self._current_project_root_url is None and "/project/" in self._page.url:
            self._current_project_root_url = self._page.url.split("/collection/")[0]
        return self._page.url if "/project/" in self._page.url else None

    def _enter_new_collection(self, collection_name: Optional[str]) -> None:
        """Crea y entra a una colección aislada por escena dentro del proyecto actual."""
        if not collection_name or "/project/" not in self._page.url:
            return
        try:
            # Si venimos de otra colección, regresar a la raíz del proyecto
            if "/collection/" in self._page.url:
                back_btn = self._page.locator("button:has-text('arrow_back')").first
                if back_btn.is_visible(timeout=2_000):
                    back_btn.click()
                    self._page.wait_for_timeout(1_500)
                if "/collection/" in self._page.url and self._current_project_root_url:
                    self._page.goto(
                        self._current_project_root_url,
                        wait_until="domcontentloaded",
                        timeout=30_000,
                    )
                    self._page.wait_for_timeout(2_500)

            self._dismiss_overlays()
            add_menu = self._find_first_locator(
                (
                    "button[aria-label*='Menú para añadir' i]",
                    "button[aria-label*='Add media' i]",
                ),
                timeout_ms=3_000,
            )
            if add_menu is None:
                return
            add_menu.click(timeout=3_000)
            self._page.wait_for_timeout(500)
            new_col = self._find_first_locator(
                (
                    ".cdk-overlay-container [role='menuitem']:has-text('Nueva colección')",
                    ".cdk-overlay-container [role='menuitem']:has-text('New collection')",
                    ".cdk-overlay-container button:has-text('Nueva colección')",
                    ".cdk-overlay-container button:has-text('New collection')",
                ),
                timeout_ms=2_500,
            )
            if new_col is None:
                self._dismiss_overlays()
                return
            new_col.click(timeout=3_000)
            self._page.wait_for_timeout(1_200)

            untitled = self._find_first_locator(
                (
                    "span.title-text:has-text('Colección sin título')",
                    "span.title-text:has-text('Untitled collection')",
                ),
                timeout_ms=3_000,
            )
            if untitled is not None:
                untitled.click(force=True)
                try:
                    self._page.wait_for_url("**/collection/**", timeout=12_000)
                except Exception:
                    pass
                self._page.wait_for_timeout(1_500)
                if "/collection/" in self._page.url:
                    self._rename_current_project(collection_name)
        except Exception:
            self._dismiss_overlays()

    def _delete_current_project(self, project_url: Optional[str] = None) -> None:
        """Elimina de forma best-effort el proyecto temporal en Flow tras descargar el resultado."""
        if self._keep_projects:
            return
        target_url = project_url or self._page.url
        if "/project/" not in target_url:
            return
        try:
            self._dismiss_overlays()
            if self._page.url != target_url and "/project/" not in self._page.url:
                self._page.goto(target_url, wait_until="domcontentloaded", timeout=30_000)
                self._page.wait_for_timeout(1_500)
            more_btn = self._find_first_locator(
                (
                    "button[aria-label*='Más opciones del proyecto' i]",
                    "button[aria-label*='More project options' i]",
                ),
                timeout_ms=3_000,
            )
            if more_btn is None:
                return
            more_btn.click(timeout=3_000)
            self._page.wait_for_timeout(500)
            del_item = self._find_first_locator(
                (
                    ".cdk-overlay-container [role='menuitem']:has-text('Eliminar')",
                    ".cdk-overlay-container [role='menuitem']:has-text('Delete')",
                    ".cdk-overlay-container button:has-text('Eliminar')",
                    ".cdk-overlay-container button:has-text('Delete')",
                ),
                timeout_ms=2_500,
            )
            if del_item is None:
                self._dismiss_overlays()
                return
            del_item.click(timeout=3_000)
            self._page.wait_for_timeout(600)
            confirm_btn = self._find_first_locator(
                (
                    ".cdk-overlay-container button:has-text('Eliminar')",
                    ".cdk-overlay-container button:has-text('Delete')",
                    ".cdk-overlay-container button:has-text('Confirmar')",
                    ".cdk-overlay-container button:has-text('Confirm')",
                ),
                timeout_ms=2_000,
            )
            if confirm_btn is not None:
                confirm_btn.click(timeout=3_000)
                self._page.wait_for_timeout(1_000)
        except Exception:
            pass

    def _check_page_errors(self) -> None:
        current_url = self._page.url
        if any(pat in current_url for pat in AUTH_URL_PATTERNS):
            raise FlowAuthRequiredError(
                f"La cuenta '{self.account.account_id}' requiere inicio de sesión en Google."
            )

        body_text = (self._page.inner_text("body") or "").lower()
        if any(pat in body_text for pat in QUOTA_EXHAUSTED_PATTERNS):
            raise FlowQuotaExhaustedError(
                f"La cuenta '{self.account.account_id}' agotó sus créditos en Google Flow."
            )
        if any(pat in body_text for pat in RATE_LIMIT_PATTERNS):
            raise FlowRateLimitError(
                f"Límite de tasa detectado en Google Flow para '{self.account.account_id}'.",
                retry_after_seconds=60,
            )

    @staticmethod
    def _parse_credits_text(text: str) -> Optional[int]:
        match = CREDITS_REGEX.search(text or "")
        if not match:
            return None
        digits = match.group(1).replace(".", "").replace(",", "")
        return int(digits) if digits.isdigit() else None

    def _close_overlay(self) -> None:
        close_btn = self._find_first_locator(OVERLAY_CLOSE_SELECTORS, timeout_ms=2_000)
        if close_btn is not None:
            close_btn.click()
            self._page.wait_for_timeout(400)
            return
        try:
            backdrop = self._page.locator(".cdk-overlay-backdrop-showing").first
            if backdrop.is_visible(timeout=500):
                backdrop.click(position={"x": 5, "y": 5})
                self._page.wait_for_timeout(400)
        except Exception:
            pass

    def _accept_upload_rights_modal(self) -> bool:
        """Acepta modales únicos de derechos o bienvenida ('Acepto', 'I agree', 'Entendido') si aparecen."""
        consent_selectors = (
            ".cdk-overlay-container button:has-text('Acepto')",
            ".cdk-overlay-container button:has-text('I agree')",
            ".cdk-overlay-container button:has-text('Agree')",
            ".cdk-overlay-container button:has-text('Accept')",
            ".cdk-overlay-container button:has-text('Entendido')",
            ".cdk-overlay-container button:has-text('Got it')",
            ".cdk-overlay-container button:has-text('Continuar')",
            ".cdk-overlay-container button:has-text('Empezar')",
            ".cdk-overlay-container button:has-text('Get started')",
        )
        btn = self._find_first_locator(consent_selectors, timeout_ms=1_000)
        if btn is not None:
            btn.click()
            self._page.wait_for_timeout(1_000)
            return True
        return False

    def _ensure_flow_agent_off(self) -> None:
        """Desactiva el interruptor 'Agente de Flow' / 'Flow Agent' si está activo."""
        agent_on_selectors = (
            "button[aria-label*='Agente de Flow' i][aria-pressed='true']",
            "button[aria-label*='Flow Agent' i][aria-pressed='true']",
        )
        btn = self._find_first_locator(agent_on_selectors, timeout_ms=800)
        if btn is not None:
            btn.click()
            self._page.wait_for_timeout(500)

    def _ensure_flow_agent_on(self) -> None:
        """Activa el interruptor 'Agente de Flow' / 'Flow Agent' si está desactivado."""
        agent_off_selectors = (
            "button[aria-label*='Agente de Flow' i][aria-pressed='false']",
            "button[aria-label*='Flow Agent' i][aria-pressed='false']",
            "button:has-text('Agente de Flow')[aria-pressed='false']",
            "button:has-text('Flow Agent')[aria-pressed='false']",
        )
        btn = self._find_first_locator(agent_off_selectors, timeout_ms=2_000)
        if btn is not None:
            btn.click()
            self._page.wait_for_timeout(800)

    def _dismiss_overlays(self) -> None:
        """Cierra cualquier modal, menú o backdrop Angular CDK que bloquee el compositor."""
        for _ in range(3):
            try:
                backdrop = self._page.locator(".cdk-overlay-backdrop-showing").first
                if not backdrop.is_visible(timeout=300):
                    return
            except Exception:
                return
            if self._accept_upload_rights_modal():
                continue
            self._page.keyboard.press("Escape")
            self._page.wait_for_timeout(300)
            try:
                if self._page.locator(".cdk-overlay-backdrop-showing").first.is_visible(timeout=200):
                    self._close_overlay()
            except Exception:
                pass

    def sync_credits(self) -> Optional[int]:
        """Lee el saldo real de créditos desde el menú del avatar en Google Flow."""
        if "flow.google.com" not in self._page.url and "labs.google" not in self._page.url:
            self._page.goto(FLOW_HOME_URL, wait_until="domcontentloaded", timeout=45_000)
            self._page.wait_for_timeout(3_000)
        self._check_page_errors()

        body_text = self._page.inner_text("body") or ""
        direct = self._parse_credits_text(body_text)
        if direct is not None:
            return direct

        self._dismiss_overlays()
        avatar = self._find_first_locator(AVATAR_BUTTON_SELECTORS, timeout_ms=4_000)
        if avatar is None:
            return None

        try:
            avatar.click(timeout=5_000)
            self._page.wait_for_timeout(1_200)
            overlay_text = self._page.locator(".cdk-overlay-container").inner_text() or ""
            return self._parse_credits_text(overlay_text)
        except Exception:
            return None
        finally:
            self._dismiss_overlays()

    def _read_prompt_cost(self, gen_btn: Any) -> Optional[int]:
        """Lee el costo en créditos mostrado por Flow antes de ejecutar el prompt."""
        try:
            btn_text = (gen_btn.inner_text() or "").strip()
            m = PROMPT_COST_REGEX.search(btn_text)
            if m:
                return int(m.group(1))
            parent_text = (gen_btn.locator("..").inner_text() or "").strip()
            cost_match = CREDITS_REGEX.search(parent_text)
            if cost_match:
                return int(cost_match.group(1).replace(".", "").replace(",", ""))
        except Exception:
            pass
        return None

    def _find_first_locator(self, selectors: tuple[str, ...], timeout_ms: int = 10_000) -> Any:
        for sel in selectors:
            loc = self._page.locator(sel).first
            try:
                if loc.is_visible(timeout=timeout_ms):
                    return loc
            except Exception:
                continue
        return None

    def _clear_prompt_attachments(self) -> None:
        """Limpia chips/frames adjuntos en el compositor y verifica que quede en 0 adjuntos."""
        try:
            prompt_box = self._find_first_locator(PROMPT_INPUT_SELECTORS, timeout_ms=2_000)
            if prompt_box is None:
                return
            composer = prompt_box.locator(
                "xpath=ancestor::div[contains(@class,'prompt') or .//button[contains(.,'arrow_forward')]]"
            ).first
            close_chips = composer.locator(
                "button:has-text('close'), button:has-text('cancel'), "
                "button[aria-label*='remove' i], button[aria-label*='eliminar' i], "
                "button[aria-label*='quitar' i], button[aria-label*='delete' i]"
            )
            count = close_chips.count()
            for _ in range(min(count, 10)):
                btn = close_chips.first
                if btn.is_visible(timeout=500):
                    btn.click()
                    self._page.wait_for_timeout(250)
        except Exception:
            pass

    def _search_or_upload_in_modal(self, file_path: Path) -> None:
        """Busca `file_path.name` en el modal abierto; si no existe, lo sube y lo selecciona."""
        search_selectors = (
            ".cdk-overlay-container input[aria-label*='Buscar' i]",
            ".cdk-overlay-container input[placeholder*='Buscar' i]",
            ".cdk-overlay-container input[aria-label*='Search' i]",
            ".cdk-overlay-container input[placeholder*='Search' i]",
        )
        file_name = file_path.name
        file_stem = file_path.stem

        def _search_and_find() -> Any:
            sbox = self._find_first_locator(search_selectors, timeout_ms=2_000)
            if sbox is not None:
                sbox.fill(file_stem)
                self._page.wait_for_timeout(600)
            for query in (file_name, file_stem):
                for sel in (
                    f".cdk-overlay-container button:has-text('{query}')",
                    f".cdk-overlay-container [aria-label*='{query}' i]",
                    f".cdk-overlay-container flow-grid-tile-container[aria-label*='{query}' i]",
                ):
                    cand = self._page.locator(sel).first
                    try:
                        if cand.is_visible(timeout=900):
                            return cand
                    except Exception:
                        continue
            return None

        match_btn = _search_and_find()
        if match_btn is None:
            modal_upload_selectors = (
                ".cdk-overlay-container button:has-text('Subir archivo multimedia')",
                ".cdk-overlay-container button:has-text('Subir imagen')",
                ".cdk-overlay-container button:has-text('Upload media')",
                ".cdk-overlay-container button:has-text('Upload image')",
                ".cdk-overlay-container button:has-text('upload')",
            ) + UPLOAD_MEDIA_SELECTORS
            upload_btn = self._find_first_locator(modal_upload_selectors, timeout_ms=4_000)
            if upload_btn is None:
                raise FlowExecutionError(
                    f"No se encontró '{file_name}' ni el botón de subida en el modal de Flow."
                )
            try:
                with self._page.expect_file_chooser(timeout=15_000) as fc_info:
                    upload_btn.click(timeout=5_000)
                fc_info.value.set_files([str(file_path.expanduser().resolve())])
            except Exception:
                file_inp = self._page.locator("input[type='file']").first
                if file_inp.count() > 0:
                    file_inp.set_input_files(str(file_path.expanduser().resolve()))
            self._page.wait_for_timeout(800)
            self._accept_upload_rights_modal()
            for _ in range(40):
                overlay_text = (
                    self._page.locator(".cdk-overlay-container").inner_text() or ""
                ).lower()
                if "subiendo" not in overlay_text and "uploading" not in overlay_text:
                    break
                self._page.wait_for_timeout(500)
            match_btn = _search_and_find()

        if match_btn is not None:
            match_btn.click(timeout=3_000)
            self._page.wait_for_timeout(500)

        add_to_prompt = self._find_first_locator(
            (
                ".cdk-overlay-container button:has-text('Añadir a petición')",
                ".cdk-overlay-container button:has-text('Add to prompt')",
            ),
            timeout_ms=2_500,
        )
        if add_to_prompt is not None:
            add_to_prompt.click(timeout=3_000)
            self._page.wait_for_timeout(800)
        self._dismiss_overlays()

    def _upload_files(self, files: List[Path]) -> None:
        self._clear_prompt_attachments()
        if not files:
            return
        for file_path in files:
            self._dismiss_overlays()
            self._page.wait_for_timeout(400)
            add_btn = self._find_first_locator(
                (
                    "button.add-menu-trigger",
                    "button[aria-label*='ingredientes' i]",
                    "button[aria-label*='ingredients' i]",
                ),
                timeout_ms=3_000,
            )
            if add_btn is None:
                add_btns = [
                    b for b in self._page.locator("button:has-text('add')").all() if b.is_visible()
                ]
                if not add_btns:
                    raise FlowExecutionError(
                        "No se encontró el botón '+' para adjuntar imágenes en Flow."
                    )
                add_btn = add_btns[-1]
            add_btn.click()
            self._page.wait_for_timeout(600)
            self._search_or_upload_in_modal(file_path)

    def _configure_settings(
        self,
        media_kind: str,
        ratio_value: str,
        variations: int = 1,
        model_name: Optional[str] = None,
    ) -> None:
        self._dismiss_overlays()
        self._ensure_flow_agent_off()
        pill = self._find_first_locator(SETTINGS_PILL_SELECTORS, timeout_ms=4_000)
        if pill is None:
            return
        pill.click(timeout=4_000)
        self._page.wait_for_timeout(600)

        kind_selectors = (
            (".cdk-overlay-container button:has-text('Imagen')", ".cdk-overlay-container button:has-text('Image')", "button:has-text('Imagen')", "button:has-text('Image')")
            if media_kind == "image"
            else (".cdk-overlay-container button:has-text('Vídeo')", ".cdk-overlay-container button:has-text('Video')", "button:has-text('Vídeo')", "button:has-text('Video')")
        )
        kind_btn = self._find_first_locator(kind_selectors, timeout_ms=2_000)
        if kind_btn is not None:
            try:
                kind_btn.click(timeout=3_000)
                self._page.wait_for_timeout(400)
            except Exception:
                pass

        if media_kind == "video":
            frames_btn = self._find_first_locator(
                (
                    ".cdk-overlay-container button:has-text('Fotogramas')",
                    ".cdk-overlay-container button:has-text('Frames')",
                ),
                timeout_ms=2_000,
            )
            if frames_btn is not None:
                try:
                    frames_btn.click(timeout=3_000)
                    self._page.wait_for_timeout(400)
                except Exception:
                    pass

        if model_name:
            model_dd = self._page.locator(
                ".cdk-overlay-container button:has-text('Omni'), "
                ".cdk-overlay-container button:has-text('Veo 3'), "
                ".cdk-overlay-container button:has-text('Nano Banana')"
            ).last
            try:
                if model_dd.is_visible(timeout=2_000):
                    current_label = (model_dd.inner_text() or "").strip()
                    if model_name.lower() not in current_label.lower():
                        model_dd.click(timeout=3_000)
                        self._page.wait_for_timeout(500)
                        opt = self._page.locator(
                            f".cdk-overlay-container [role='menuitem']:has-text('{model_name}'), "
                            f".cdk-overlay-container [role='option']:has-text('{model_name}'), "
                            f".cdk-overlay-container button:has-text('{model_name}')"
                        ).last
                        if opt.is_visible(timeout=2_000):
                            opt.click(timeout=3_000)
                            self._page.wait_for_timeout(400)
            except Exception:
                pass

        ar_btn = self._page.locator(
            f".cdk-overlay-container button:has-text('{ratio_value}')"
        ).first
        try:
            if ar_btn.is_visible(timeout=2_000):
                ar_btn.click(timeout=3_000)
        except Exception:
            pass

        var_btn = self._page.locator(
            f".cdk-overlay-container button:has-text('x{variations}')"
        ).first
        try:
            if var_btn.is_visible(timeout=2_000):
                var_btn.click(timeout=3_000)
        except Exception:
            pass

        self._dismiss_overlays()

    def _open_card_more_menu(self, media_loc: Any, card: Any) -> Any:
        """Hace hover sobre la tarjeta y el medio y abre el menú `more_vert`."""
        for target in (card, media_loc):
            try:
                target.hover(force=True, timeout=2_000)
            except Exception:
                pass
        self._page.wait_for_timeout(400)
        more_btn = card.locator(
            "button:has-text('more_vert'), "
            "button[aria-label*='Más opciones' i], "
            "button[aria-label*='More options' i]"
        ).first
        if more_btn.count() == 0:
            return None
        try:
            more_btn.click(timeout=2_500)
        except Exception:
            try:
                more_btn.click(force=True, timeout=2_500)
            except Exception:
                return None
        self._page.wait_for_timeout(500)
        return more_btn

    def _try_download_image_card(self, media_url: str, output_path: Path) -> bool:
        """Descarga la imagen en resolución completa desde el menú de la tarjeta específica."""
        try:
            img_loc = self._page.locator(f"img[src='{media_url}']").first
            if img_loc.count() == 0:
                return False
            img_loc.scroll_into_view_if_needed()
            try:
                img_loc.hover(force=True, timeout=2_000)
            except Exception:
                pass
            self._page.wait_for_timeout(400)

            card = img_loc.locator(
                "xpath=ancestor::flow-grid-tile-container[1] | ancestor::*[.//button[contains(.,'more_vert') or contains(@aria-label,'opciones') or contains(@aria-label,'options')]][1]"
            ).first
            if card.count() > 0:
                more_btn = self._open_card_more_menu(img_loc, card)
                if more_btn is not None:
                    dl_item = self._find_first_locator(
                        (
                            ".cdk-overlay-container button:has-text('Descargar')",
                            ".cdk-overlay-container button:has-text('Download')",
                            ".cdk-overlay-container [role='menuitem']:has-text('Descargar')",
                            ".cdk-overlay-container [role='menuitem']:has-text('Download')",
                        ),
                        timeout_ms=2_000,
                    )
                    if dl_item is not None:
                        for tier_selectors, tier_timeout in (
                            (
                                (
                                    ".cdk-overlay-container [role='menuitem']:has-text('2K')",
                                    ".cdk-overlay-container button:has-text('2K')",
                                ),
                                35_000,
                            ),
                            (
                                (
                                    ".cdk-overlay-container [role='menuitem']:has-text('1K')",
                                    ".cdk-overlay-container button:has-text('1K')",
                                    ".cdk-overlay-container [role='menuitem']:has-text('Tamaño original')",
                                    ".cdk-overlay-container [role='menuitem']:has-text('Original size')",
                                ),
                                25_000,
                            ),
                        ):
                            try:
                                if not dl_item.is_visible(timeout=1_000):
                                    self._close_overlay()
                                    card.hover()
                                    self._page.wait_for_timeout(300)
                                    more_btn.click()
                                    self._page.wait_for_timeout(500)
                                    dl_item = self._find_first_locator(
                                        (
                                            ".cdk-overlay-container button:has-text('Descargar')",
                                            ".cdk-overlay-container button:has-text('Download')",
                                            ".cdk-overlay-container [role='menuitem']:has-text('Descargar')",
                                            ".cdk-overlay-container [role='menuitem']:has-text('Download')",
                                        ),
                                        timeout_ms=2_000,
                                    )
                                    if dl_item is None:
                                        break
                                dl_item.hover()
                                self._page.wait_for_timeout(500)
                                res_opt = self._find_first_locator(tier_selectors, timeout_ms=1_500)
                                if res_opt is None:
                                    dl_item.click()
                                    self._page.wait_for_timeout(600)
                                    res_opt = self._find_first_locator(tier_selectors, timeout_ms=1_500)
                                if res_opt is None:
                                    continue
                                with self._page.expect_download(timeout=tier_timeout) as dl_info:
                                    res_opt.click()
                                dl_info.value.save_as(str(output_path))
                                self._close_overlay()
                                if output_path.exists() and output_path.stat().st_size > 0:
                                    return True
                            except Exception:
                                self._close_overlay()
                                continue
                    self._close_overlay()

            # Respaldo: abrir vista detalle de la imagen específica y pulsar download
            img_loc.click()
            self._page.wait_for_timeout(1_000)
            detail_dl = self._find_first_locator(
                (
                    "button:has-text('download')",
                    "button[aria-label*='download' i]",
                    "button[aria-label*='descargar' i]",
                ),
                timeout_ms=2_500,
            )
            if detail_dl is not None:
                with self._page.expect_download(timeout=60_000) as dl_info:
                    detail_dl.click()
                dl_info.value.save_as(str(output_path))
                back_btn = self._page.locator("button:has-text('arrow_back')").first
                if back_btn.is_visible(timeout=1_500):
                    back_btn.click()
                    self._page.wait_for_timeout(500)
                return output_path.exists() and output_path.stat().st_size > 0
        except Exception:
            self._dismiss_overlays()
            try:
                back_btn = self._page.locator("button:has-text('arrow_back')").first
                if back_btn.is_visible(timeout=1_000):
                    back_btn.click()
                    self._page.wait_for_timeout(400)
            except Exception:
                pass
        return False

    def _try_download_video_card(
        self, video_url: str, output_path: Path, resolution: str
    ) -> bool:
        """Descarga el video en 1080p/4K (Pro/Ultra) o 720p directo en cuentas alternas."""
        effective_res = resolution
        if self.account.plan.value not in ("pro", "ultra"):
            effective_res = "720p"
        if effective_res == "720p":
            tiers = (
                (
                    (
                        ".cdk-overlay-container [role='menuitem']:has-text('720p')",
                        ".cdk-overlay-container button:has-text('720p')",
                        ".cdk-overlay-container [role='menuitem']:has-text('Tamaño original')",
                        ".cdk-overlay-container [role='menuitem']:has-text('Original size')",
                    ),
                    45_000,
                ),
            )
        else:
            target_label = "4K" if resolution.lower() == "4k" else "1080p"
            tiers = (
                (
                    (
                        f".cdk-overlay-container [role='menuitem']:has-text('{target_label}')",
                        f".cdk-overlay-container button:has-text('{target_label}')",
                    ),
                    90_000,
                ),
                (
                    (
                        ".cdk-overlay-container [role='menuitem']:has-text('720p')",
                        ".cdk-overlay-container button:has-text('720p')",
                        ".cdk-overlay-container [role='menuitem']:has-text('Tamaño original')",
                        ".cdk-overlay-container [role='menuitem']:has-text('Original size')",
                    ),
                    45_000,
                ),
            )
        try:
            vid_loc = self._page.locator(
                f"video[src='{video_url}'], video:has(source[src='{video_url}'])"
            ).first
            if vid_loc.count() == 0:
                vid_loc = self._page.locator(f"img[src='{video_url}']").first
            if vid_loc.count() == 0:
                return False
            vid_loc.scroll_into_view_if_needed()
            try:
                vid_loc.hover(force=True, timeout=2_000)
            except Exception:
                pass
            self._page.wait_for_timeout(400)
            card = vid_loc.locator(
                "xpath=ancestor::flow-grid-tile-container[1] | ancestor::*[.//button[contains(.,'more_vert') or contains(@aria-label,'opciones') or contains(@aria-label,'options')]][1]"
            ).first
            if card.count() == 0:
                return False
            for tier_selectors, tier_timeout in tiers:
                try:
                    more_btn = self._open_card_more_menu(vid_loc, card)
                    if more_btn is None:
                        continue
                    dl_item = self._find_first_locator(
                        (
                            ".cdk-overlay-container button:has-text('Descargar')",
                            ".cdk-overlay-container button:has-text('Download')",
                            ".cdk-overlay-container [role='menuitem']:has-text('Descargar')",
                            ".cdk-overlay-container [role='menuitem']:has-text('Download')",
                        ),
                        timeout_ms=2_000,
                    )
                    if dl_item is None:
                        self._close_overlay()
                        continue
                    dl_item.hover()
                    self._page.wait_for_timeout(500)
                    res_opt = self._find_first_locator(tier_selectors, timeout_ms=1_500)
                    if res_opt is None:
                        dl_item.click()
                        self._page.wait_for_timeout(600)
                        res_opt = self._find_first_locator(tier_selectors, timeout_ms=1_500)
                    if res_opt is None:
                        self._close_overlay()
                        continue
                    with self._page.expect_download(timeout=tier_timeout) as dl_info:
                        res_opt.click()
                    dl_info.value.save_as(str(output_path))
                    self._close_overlay()
                    if output_path.exists() and output_path.stat().st_size > 0:
                        return True
                except Exception:
                    self._close_overlay()
                    continue
            return False
        except Exception:
            self._close_overlay()
            return False

    def _trigger_generation_and_download(
        self,
        prompt: str,
        output_path: Path,
        timeout_seconds: float,
        media_kind: str = "image",
        video_resolution: str = "1080p",
    ) -> FlowResult:
        prompt_box = self._find_first_locator(PROMPT_INPUT_SELECTORS)
        if prompt_box is None:
            raise FlowExecutionError(
                "No se encontró el campo de prompt en la interfaz de Google Flow."
            )

        media_selector = (
            "video[src], video source[src]"
            if media_kind == "video"
            else "img[src]"
        )

        def _collect_gallery_srcs() -> List[str]:
            if media_kind == "video":
                return (
                    self._page.eval_on_selector_all(
                        media_selector,
                        """els => els
                            .filter(e => !e.closest('.cdk-overlay-container'))
                            .map(e => e.getAttribute('src'))
                            .filter(Boolean)""",
                    )
                    or []
                )
            return (
                self._page.eval_on_selector_all(
                    media_selector,
                    """els => els
                        .filter(e =>
                            !e.closest('.cdk-overlay-container') &&
                            !e.closest('button') &&
                            !e.closest('[contenteditable]') &&
                            e.complete &&
                            e.naturalWidth >= 256
                        )
                        .map(e => e.getAttribute('src'))
                        .filter(Boolean)""",
                )
                or []
            )

        existing_media_srcs = set(_collect_gallery_srcs())
        existing_play_imgs = set(
            self._page.eval_on_selector_all(
                "img[src]",
                """els => els
                    .filter(e => {
                        const card = e.closest('div, li, article');
                        return card && card.innerText && card.innerText.includes('play_circle');
                    })
                    .map(e => e.getAttribute('src'))
                    .filter(Boolean)""",
            )
            or []
        )

        self._dismiss_overlays()
        prompt_box.click()
        prompt_box.fill(prompt)
        self._page.wait_for_timeout(300)

        gen_btn = self._find_first_locator(GENERATE_BUTTON_SELECTORS)
        if gen_btn is None:
            raise FlowExecutionError(
                "No se encontró el botón de generar en Google Flow."
            )
        existing_retry_count = self._page.locator(
            "button:has-text('Reintentar'), button:has-text('Retry')"
        ).count()
        credits_before = self.sync_credits()
        expected_cost = self._read_prompt_cost(gen_btn)
        gen_btn.click()
        self._page.wait_for_timeout(2_500)

        deadline = time.monotonic() + timeout_seconds
        new_media_url: Optional[str] = None
        flow_error_retries = 0

        while time.monotonic() < deadline:
            self._check_page_errors()

            retry_loc = self._page.locator(
                "button:has-text('Reintentar'), button:has-text('Retry')"
            )
            current_retry_count = retry_loc.count()
            if current_retry_count > existing_retry_count:
                if flow_error_retries < 2:
                    flow_error_retries += 1
                    try:
                        retry_loc.last.click()
                    except Exception:
                        pass
                    self._page.wait_for_timeout(2_500)
                    continue
                raise FlowExecutionError(
                    "Google Flow devolvió un error transitorio de generación tras 2 reintentos."
                )

            if media_kind == "video":
                # En Flow, las tarjetas de video terminadas muestran `play_circle` y montan `<video>` al hacer hover
                play_cards = self._page.locator("button:has-text('play_circle')").all()
                for play_btn in play_cards:
                    try:
                        card = play_btn.locator("xpath=ancestor::*[.//img][1]")
                        card_img = card.locator("img[src]").first
                        img_src = card_img.get_attribute("src") if card_img.count() > 0 else None
                        if img_src and img_src not in existing_play_imgs:
                            card.hover()
                            self._page.wait_for_timeout(800)
                            break
                    except Exception:
                        continue

            for src in _collect_gallery_srcs():
                if src not in existing_media_srcs and (
                    src.startswith("http") or src.startswith("blob:") or src.startswith("data:")
                ):
                    if media_kind == "image" and (
                        "avatar" in src
                        or "icon" in src
                        or "lh3.googleusercontent.com/a/" in src
                        or "googleusercontent.com/ogw/" in src
                    ):
                        continue
                    new_media_url = src
                    break
            if new_media_url is not None:
                break
            time.sleep(self._poll_interval)

        output_path.parent.mkdir(parents=True, exist_ok=True)
        if new_media_url is None:
            raise FlowExecutionError(
                f"Tiempo de espera agotado ({timeout_seconds}s) esperando descarga en Google Flow."
            )

        if media_kind == "image" and self._try_download_image_card(new_media_url, output_path):
            pass
        elif media_kind == "video" and self._try_download_video_card(
            new_media_url, output_path, video_resolution
        ):
            pass
        else:
            resp = self._context.request.get(new_media_url, timeout=60_000)
            if not resp.ok:
                raise FlowExecutionError(
                    f"No se pudo descargar el archivo generado ({resp.status})."
                )
            output_path.write_bytes(resp.body())

        credits_after = self.sync_credits()
        credits_spent: Optional[int] = None
        if credits_before is not None and credits_after is not None and credits_after < credits_before:
            credits_spent = credits_before - credits_after
        elif expected_cost is not None:
            credits_spent = expected_cost
            if credits_before is not None and credits_after == credits_before:
                credits_after = max(0, credits_before - expected_cost)

        return FlowResult(
            output_path=output_path,
            account_id=self.account.account_id,
            credits_before=credits_before,
            credits_after=credits_after,
            credits_spent=credits_spent,
            variations_saved=[output_path],
        )

    def generate_image(self, request: ImageRequest) -> FlowResult:
        """Genera una imagen en Google Flow y la descarga a `request.output_path`."""
        request.validate_files()
        self._ensure_flow_ready(project_name=request.flow_project_name)
        self._enter_new_collection(request.collection_name)
        self._configure_settings(
            media_kind="image",
            ratio_value=request.aspect_ratio.value,
            variations=request.variations,
            model_name=request.model_name or "Nano Banana 3",
        )

        self._clear_prompt_attachments()
        uploads: List[Path] = list(request.reference_images)
        if request.source_image is not None:
            uploads.append(request.source_image)
        self._upload_files(uploads)

        return self._trigger_generation_and_download(
            prompt=request.prompt,
            output_path=request.output_path,
            timeout_seconds=self._image_timeout,
            media_kind="image",
        )

    def _attach_video_frame(self, slot: str, frame_path: Path) -> None:
        """Adjunta `frame_path` al slot `Inicio`/`Fin` usando el modal y su buscador por nombre."""
        self._dismiss_overlays()
        slot_selectors = (
            ("button:has-text('Inicio')", "button:has-text('Start')")
            if slot == "start"
            else ("button:has-text('Fin')", "button:has-text('End')")
        )
        slot_btn = self._page.locator(", ".join(slot_selectors)).last
        if not slot_btn.is_visible(timeout=3_000):
            raise FlowExecutionError(
                f"No se encontró el botón '{slot}' en modo Fotogramas de Google Flow."
            )
        slot_btn.click(timeout=3_000)
        self._page.wait_for_timeout(800)
        self._search_or_upload_in_modal(frame_path)

    def generate_video(self, request: VideoRequest) -> FlowResult:
        """Genera o extiende un video en Google Flow y lo descarga a `request.output_path`."""
        request.validate_files()
        self._ensure_flow_ready(project_name=request.flow_project_name)
        self._enter_new_collection(request.collection_name)
        self._configure_settings(
            media_kind="video",
            ratio_value=request.aspect_ratio.value,
            variations=request.variations,
            model_name=request.resolved_model_name(),
        )

        self._clear_prompt_attachments()
        if request.start_frame is not None:
            self._attach_video_frame("start", request.start_frame)
        if request.end_frame is not None:
            self._attach_video_frame("end", request.end_frame)
        if request.extend_from_video is not None:
            self._upload_files([request.extend_from_video])

        return self._trigger_generation_and_download(
            prompt=request.prompt,
            output_path=request.output_path,
            timeout_seconds=self._video_timeout,
            media_kind="video",
            video_resolution=request.resolution.value,
        )

    def _ensure_asset_in_project(self, file_path: Path) -> bool:
        """Garantiza que `file_path` exista en el proyecto y retorna True si tiene etiqueta nombrada."""
        asset_stem = file_path.stem
        if asset_stem in self._known_project_assets:
            return True
        if self._find_media_url_by_asset_name(asset_stem, "image", set()) is not None:
            self._known_project_assets.add(asset_stem)
            return True

        for attempt in range(2):
            self._dismiss_overlays()
            add_btn = self._find_first_locator(
                (
                    "button.add-menu-trigger",
                    "button[aria-label*='ingredientes' i]",
                    "button[aria-label*='ingredients' i]",
                ),
                timeout_ms=5_000,
            )
            if add_btn is None:
                add_btns = [
                    b for b in self._page.locator("button:has-text('add')").all() if b.is_visible()
                ]
                if add_btns:
                    add_btn = add_btns[-1]
        if add_btn is None:
            return False
        add_btn.click(timeout=10_000, no_wait_after=True)
        self._page.wait_for_timeout(600)

        search_selectors = (
            ".cdk-overlay-container input[aria-label*='Buscar' i]",
            ".cdk-overlay-container input[placeholder*='Buscar' i]",
            ".cdk-overlay-container input[aria-label*='Search' i]",
            ".cdk-overlay-container input[placeholder*='Search' i]",
        )
        found_existing = False
        sbox = self._find_first_locator(search_selectors, timeout_ms=2_000)
        if sbox is not None:
            sbox.fill(asset_stem)
            self._page.wait_for_timeout(600)
            cand = self._page.locator(
                f".cdk-overlay-container button:has-text('{asset_stem}')"
            ).first
            try:
                if cand.is_visible(timeout=1_200):
                    found_existing = True
            except Exception:
                pass

        if found_existing:
            self._known_project_assets.add(asset_stem)
            self._dismiss_overlays()
            return True

        for attempt in range(2):
            if attempt > 0:
                self._dismiss_overlays()
                add_btn.click(timeout=10_000, no_wait_after=True)
                self._page.wait_for_timeout(600)

            modal_upload_selectors = (
                ".cdk-overlay-container button:has-text('Subir archivo multimedia')",
                ".cdk-overlay-container button:has-text('Upload media')",
                ".cdk-overlay-container button:has-text('upload')",
            ) + UPLOAD_MEDIA_SELECTORS
            upload_btn = self._find_first_locator(modal_upload_selectors, timeout_ms=4_000)
            accepted_rights = False
            if upload_btn is not None:
                try:
                    with self._page.expect_file_chooser(timeout=15_000) as fc_info:
                        upload_btn.click(timeout=5_000)
                    fc_info.value.set_files([str(file_path.expanduser().resolve())])
                except Exception:
                    file_inp = self._page.locator("input[type='file']").first
                    if file_inp.count() > 0:
                        file_inp.set_input_files(str(file_path.expanduser().resolve()))
                self._page.wait_for_timeout(1_000)
                accepted_rights = self._accept_upload_rights_modal()
                for _ in range(40):
                    overlay_text = (
                        self._page.locator(".cdk-overlay-container").inner_text() or ""
                    ).lower()
                    if "subiendo" not in overlay_text and "uploading" not in overlay_text:
                        break
                    self._page.wait_for_timeout(500)

            self._dismiss_overlays()
            # Verificar si Flow le asignó etiqueta nombrada en la grilla
            for _ in range(6):
                if self._find_media_url_by_asset_name(asset_stem, "image", set()) is not None:
                    self._known_project_assets.add(asset_stem)
                    return True
                self._page.wait_for_timeout(500)

            if attempt == 0 and accepted_rights:
                continue

        self._dismiss_overlays()
        return False

    def _click_agent_confirm_button(self, timeout_seconds: float = 60.0) -> bool:
        """Espera el plan del Agente, cambia a Nano Banana 2.1 si hay límite y pulsa Opción B."""
        switch_selectors = (
            "button:has-text('Switch to'):has-text('Nano Banana 2.1')",
            "button:has-text('Cambiar a'):has-text('Nano Banana 2.1')",
            "button:has-text('Nano Banana 2.1')",
        )
        confirm_selectors = (
            "button:has-text('Aprobar siempre en el proyecto')",
            "button:has-text('Always approve in project')",
            "button:has-text('Always approve in this project')",
            "button:has-text('Aprobar siempre')",
            "button:has-text('Always approve')",
            "button:has-text('Aprobar')",
            "button:has-text('Approve')",
            "button:has-text('Iniciar')",
            "button:has-text('Ejecutar')",
            "button:has-text('Comenzar')",
            "button:has-text('Continuar')",
            "button:has-text('Start')",
            "button:has-text('Run')",
            "button:has-text('Proceed')",
            "button:has-text('Continue')",
            "button:has-text('Confirm')",
        )
        switched_model = False
        deadline = time.monotonic() + timeout_seconds
        while time.monotonic() < deadline:
            self._check_page_errors()
            if not switched_model:
                for sel in switch_selectors:
                    sw = self._page.locator(sel).last
                    try:
                        if sw.is_visible(timeout=300) and sw.is_enabled():
                            sw.click(timeout=3_000)
                            switched_model = True
                            self._page.wait_for_timeout(1_500)
                            deadline = min(deadline, time.monotonic() + 8.0)
                            break
                    except Exception:
                        continue
            for sel in confirm_selectors:
                loc = self._page.locator(sel).last
                try:
                    if loc.is_visible(timeout=400) and loc.is_enabled():
                        loc.click(timeout=3_000)
                        self._page.wait_for_timeout(1_200)
                        return True
                except Exception:
                    continue
            self._page.wait_for_timeout(1_500)
        return switched_model

    @staticmethod
    def _candidate_asset_names(asset_name: str, media_kind: str) -> List[str]:
        """Genera nombres válidos visibles en Flow (sin extensión) para `asset_name`."""
        names = [asset_name]
        if media_kind == "video" and asset_name.lower().endswith("_video"):
            base = asset_name[:-6]
            if base and base not in names:
                names.append(base)
            if base.lower().endswith("_end"):
                start_alias = base[:-4] + "_start"
                if start_alias not in names:
                    names.append(start_alias)
        return names

    def _delete_asset_card_in_project(
        self, asset_name: str, media_kind: str = "image"
    ) -> bool:
        """Elimina en Flow las tarjetas que coincidan con `asset_name` y `media_kind`."""
        candidate_names = self._candidate_asset_names(asset_name, media_kind)
        deleted_any = False
        for _ in range(3):
            try:
                self._dismiss_overlays()
                opened = self._page.evaluate(
                    """({names, kind}) => {
                        const targets = (names || []).map(n => n.trim().toLowerCase()).filter(Boolean);
                        const stripExt = s => s.trim().toLowerCase().replace(/\\.(png|jpg|jpeg|webp|mp4)$/i, '');
                        const tiles = Array.from(document.querySelectorAll('flow-grid-tile-container[aria-label]'));
                        for (const target of targets) {
                            for (const tile of tiles) {
                                const label = stripExt(tile.getAttribute('aria-label') || '');
                                if (label !== target) continue;
                                const tc = (tile.textContent || '').toLowerCase();
                                const isVid = !!tile.querySelector('flow-video-tile, video') || tc.includes('play_circle') || tc.includes('videocam');
                                if (kind === 'video' && !isVid) continue;
                                if (kind !== 'video' && isVid) continue;
                                tile.scrollIntoView({ block: 'center' });
                                tile.dispatchEvent(new MouseEvent('mouseenter', { bubbles: true }));
                                tile.dispatchEvent(new MouseEvent('mouseover', { bubbles: true }));
                                const btns = Array.from(tile.querySelectorAll('button'));
                                const more = btns.find(b => {
                                    const txt = (b.innerText || b.textContent || '').toLowerCase();
                                    const aria = (b.getAttribute('aria-label') || '').toLowerCase();
                                    return txt.includes('more_vert') || aria.includes('more') || aria.includes('más') || aria.includes('opciones') || aria.includes('options');
                                });
                                if (more) {
                                    more.click();
                                    return true;
                                }
                            }
                        }
                        return false;
                    }""",
                    {"names": candidate_names, "kind": media_kind},
                )
                if not opened:
                    break
                self._page.wait_for_timeout(500)
                del_item = self._find_first_locator(
                    (
                        ".cdk-overlay-container [role='menuitem']:has-text('Eliminar')",
                        ".cdk-overlay-container [role='menuitem']:has-text('Delete')",
                        ".cdk-overlay-container button:has-text('Eliminar')",
                        ".cdk-overlay-container button:has-text('Delete')",
                    ),
                    timeout_ms=2_500,
                )
                if del_item is None:
                    self._dismiss_overlays()
                    break
                del_item.click(timeout=3_000)
                self._page.wait_for_timeout(600)
                # Confirmar diálogo si aparece
                confirm_btn = self._find_first_locator(
                    (
                        ".cdk-overlay-container button:has-text('Eliminar')",
                        ".cdk-overlay-container button:has-text('Delete')",
                        ".cdk-overlay-container button:has-text('Confirmar')",
                        ".cdk-overlay-container button:has-text('Confirm')",
                    ),
                    timeout_ms=1_500,
                )
                if confirm_btn is not None:
                    confirm_btn.click(timeout=3_000)
                    self._page.wait_for_timeout(800)
                deleted_any = True
                self._dismiss_overlays()
            except Exception:
                self._dismiss_overlays()
                break
        if deleted_any:
            self._known_project_assets.discard(asset_name)
        return deleted_any

    def _get_tile_exact_label(
        self, asset_name: str, media_kind: str = "image"
    ) -> Optional[str]:
        """Retorna el `aria-label` real de la tarjeta en Flow (ej. `S_01_start.png` o `S_01_start`)."""
        candidate_names = self._candidate_asset_names(asset_name, media_kind)
        try:
            label = self._page.evaluate(
                """({names, kind}) => {
                    const targets = (names || []).map(n => n.trim().toLowerCase()).filter(Boolean);
                    const stripExt = s => s.trim().toLowerCase().replace(/\\.(png|jpg|jpeg|webp|mp4)$/i, '');
                    const tiles = Array.from(document.querySelectorAll('flow-grid-tile-container[aria-label]'));
                    for (const target of targets) {
                        for (const tile of tiles) {
                            const raw = (tile.getAttribute('aria-label') || '').trim();
                            if (stripExt(raw) !== target) continue;
                            const tc = (tile.textContent || '').toLowerCase();
                            const isVid = !!tile.querySelector('flow-video-tile, video') || tc.includes('play_circle') || tc.includes('videocam');
                            if (kind === 'video' && !isVid) continue;
                            if (kind !== 'video' && isVid) continue;
                            return raw;
                        }
                    }
                    return null;
                }""",
                {"names": candidate_names, "kind": media_kind},
            )
            return str(label).strip() if label else None
        except Exception:
            return None

    def _find_media_url_by_asset_name(
        self, asset_name: str, media_kind: str, already_seen: set[str]
    ) -> Optional[str]:
        """Busca la tarjeta individual más específica cuyo título exacto coincide con `asset_name`."""
        candidate_names = self._candidate_asset_names(asset_name, media_kind)
        try:
            url = self._page.evaluate(
                """({names, kind, seen}) => {
                    const targets = (names || []).map(n => n.trim().toLowerCase()).filter(Boolean);
                    const seenSet = new Set(seen || []);
                    const stripExt = s => s.trim().toLowerCase().replace(/\\.(png|jpg|jpeg|webp|mp4)$/i, '');

                    // 1. Prioridad máxima: <flow-grid-tile-container aria-label="NAME">
                    const tiles = Array.from(document.querySelectorAll('flow-grid-tile-container[aria-label]'));
                    for (let p = 0; p < targets.length; p++) {
                        const target = targets[p];
                        for (const tile of tiles) {
                            const label = stripExt(tile.getAttribute('aria-label') || '');
                            if (label !== target) continue;
                            const tc = (tile.textContent || '').toLowerCase();
                            const isVidTile = !!tile.querySelector('flow-video-tile, video') || tc.includes('play_circle') || tc.includes('videocam');
                            if (kind === 'video') {
                                if (!isVidTile) continue;
                                const vid = tile.querySelector('video[src], video source[src]');
                                const vsrc = vid ? vid.getAttribute('src') : null;
                                if (vsrc && !seenSet.has(vsrc)) return vsrc;
                                const img = tile.querySelector('img[src]');
                                const isrc = img ? img.getAttribute('src') : null;
                                if (isrc && !seenSet.has(isrc)) return isrc;
                            } else {
                                if (isVidTile) continue;
                                const img = tile.querySelector('img[src]');
                                if (img && img.getAttribute('src') && img.complete && img.naturalWidth >= 256 && !seenSet.has(img.getAttribute('src'))) {
                                    return img.getAttribute('src');
                                }
                            }
                        }
                    }
                    if (tiles.length > 0) return null;

                    // 2. Respaldo genérico solo si no hay flow-grid-tile-container
                    const nodes = Array.from(document.querySelectorAll('div, li, article'));
                    const matches = [];
                    for (const el of nodes) {
                        if (el.closest('.cdk-overlay-container')) continue;
                        const rawText = (el.innerText || el.textContent || '').trim();
                        if (!rawText || rawText.length > 600) continue;
                        const lines = rawText
                            .split(/\\r?\\n/)
                            .map(l => l.trim().toLowerCase().replace(/\\.(png|jpg|jpeg|webp|mp4)$/i, ''))
                            .filter(Boolean);
                        const matchedIdx = targets.findIndex(t => {
                            if (lines.includes(t)) return true;
                            const esc = t.replace(/[.*+?^${}()|[\\]\\\\]/g, '\\\\$&');
                            const re = new RegExp('(^|[^a-z0-9_])' + esc + '([^a-z0-9_]|$)', 'i');
                            return lines.some(l => re.test(l));
                        });
                        if (matchedIdx === -1) continue;

                        if (kind === 'video') {
                            const vids = Array.from(el.querySelectorAll('video[src], video source[src]'))
                                .map(v => v.getAttribute('src'))
                                .filter(Boolean);
                            const uniqueVids = Array.from(new Set(vids));
                            if (uniqueVids.length === 1 && !seenSet.has(uniqueVids[0])) {
                                matches.push({ priority: matchedIdx, len: rawText.length, url: uniqueVids[0] });
                                continue;
                            }
                            if (rawText.toLowerCase().includes('play_circle')) {
                                const imgs = Array.from(el.querySelectorAll('img[src]'))
                                    .filter(img => !img.closest('button'))
                                    .map(img => img.getAttribute('src'))
                                    .filter(Boolean);
                                const uniqueImgs = Array.from(new Set(imgs));
                                if (uniqueImgs.length === 1 && !seenSet.has(uniqueImgs[0])) {
                                    matches.push({ priority: matchedIdx, len: rawText.length, url: uniqueImgs[0] });
                                }
                            }
                        } else {
                            if (rawText.toLowerCase().includes('play_circle')) continue;
                            const imgs = Array.from(el.querySelectorAll('img[src]'))
                                .filter(img =>
                                    img.complete &&
                                    img.naturalWidth >= 256 &&
                                    !img.closest('button') &&
                                    !img.closest('[contenteditable]')
                                )
                                .map(img => img.getAttribute('src'))
                                .filter(Boolean);
                            const uniqueImgs = Array.from(new Set(imgs));
                            if (uniqueImgs.length === 1 && !seenSet.has(uniqueImgs[0])) {
                                matches.push({ priority: matchedIdx, len: rawText.length, url: uniqueImgs[0] });
                            }
                        }
                    }
                    if (!matches.length) return null;
                    matches.sort((a, b) => (a.priority - b.priority) || (a.len - b.len));
                    return matches[0].url;
                }""",
                {"names": candidate_names, "kind": media_kind, "seen": list(already_seen)},
            )
            return str(url) if url else None
        except Exception:
            return None

    def _collect_agent_gallery_srcs(self, media_kind: str) -> List[str]:
        """Retorna todas las URLs visibles de imágenes o videos en la galería actual."""
        if media_kind == "video":
            vid_srcs = (
                self._page.eval_on_selector_all(
                    "video[src], video source[src]",
                    """els => els
                        .filter(e => !e.closest('.cdk-overlay-container'))
                        .map(e => e.getAttribute('src'))
                        .filter(Boolean)""",
                )
                or []
            )
            play_srcs = (
                self._page.eval_on_selector_all(
                    "img[src]",
                    """els => els
                        .filter(e => {
                            if (e.closest('.cdk-overlay-container')) return false;
                            const card = e.closest('div, li, article');
                            return card && card.innerText && card.innerText.includes('play_circle');
                        })
                        .map(e => e.getAttribute('src'))
                        .filter(Boolean)""",
                )
                or []
            )
            return list(dict.fromkeys(vid_srcs + play_srcs))
        return (
            self._page.eval_on_selector_all(
                "img[src]",
                """els => els
                    .filter(e =>
                        !e.closest('.cdk-overlay-container') &&
                        !e.closest('button') &&
                        !e.closest('[contenteditable]') &&
                        e.complete &&
                        e.naturalWidth >= 256
                    )
                    .map(e => e.getAttribute('src'))
                    .filter(Boolean)""",
            )
            or []
        )

    def _download_agent_media(
        self,
        media_url: str,
        output_path: Path,
        media_kind: str,
        video_resolution: str,
    ) -> bool:
        """Descarga en alta resolución (2K/1K imagen; 1080p/720p video), sin guardar miniaturas."""
        output_path.parent.mkdir(parents=True, exist_ok=True)
        if media_kind == "image":
            return self._try_download_image_card(media_url, output_path)
        if media_kind == "video":
            return self._try_download_video_card(media_url, output_path, video_resolution)
        return False

    def _click_agent_followup_if_present(self) -> None:
        """Responde preguntas intermedias del Agente (ej. usar imagen subida como @ref o cambiar a Nano Banana 2.1)."""
        followup_selectors = (
            "button:has-text('Switch to'):has-text('Nano Banana 2.1')",
            "button:has-text('Cambiar a'):has-text('Nano Banana 2.1')",
            "button:has-text('Aprobar siempre en el proyecto')",
            "button:has-text('Always approve in project')",
            "button:has-text('Yes, use')",
            "button:has-text('Sí, usar')",
            "button:has-text('Use uploaded')",
            "button:has-text('Usar imagen subida')",
            "button:has-text('Use it as')",
            "button:has-text('Usarla como')",
            "button:has-text('Generate '):has-text('without')",
            "button:has-text('Generar '):has-text('sin')",
        )
        for sel in followup_selectors:
            loc = self._page.locator(sel).last
            try:
                if loc.is_visible(timeout=200) and loc.is_enabled():
                    loc.click(timeout=3_000)
                    self._page.wait_for_timeout(800)
                    return
            except Exception:
                continue

    def _has_agent_transient_error(self) -> bool:
        """Detecta si aparece el aviso transitorio 'Se ha producido un error. Inténtalo de nuevo.'."""
        try:
            body_text = (self._page.inner_text("body") or "").lower()
        except Exception:
            return False

        transient_markers = (
            "se ha producido un error",
            "inténtalo de nuevo",
            "intentalo de nuevo",
            "something went wrong",
            "please try again",
        )
        return any(m in body_text for m in transient_markers)

    def _configure_agent_settings(
        self,
        media_kind: str,
        ratio_value: str,
        variations: int = 1,
        model_name: Optional[str] = None,
    ) -> bool:
        """Configura el Agente desde el panel 'Configuración del agente' (sin apagar el agente)."""
        self._dismiss_overlays()
        self._ensure_flow_agent_on()
        gear = self._find_first_locator(
            (
                "button[aria-label*='Configuración del agente' i]",
                "button[aria-label*='Agent settings' i]",
            ),
            timeout_ms=3_000,
        )
        if gear is None:
            return False

        try:
            gear.click(timeout=4_000)
            self._page.wait_for_timeout(1_000)

            # 1) Confirmar antes de generar -> Nunca / Never
            never_radio = self._find_first_locator(
                (
                    "button[role='radio']:has-text('Nunca')",
                    "button[role='radio']:has-text('Never')",
                ),
                timeout_ms=2_000,
            )
            if never_radio is not None:
                try:
                    if never_radio.get_attribute("aria-checked") != "true":
                        never_radio.click(timeout=3_000)
                        self._page.wait_for_timeout(400)
                except Exception:
                    pass

            # 2) Abrir subpanel de Valores predeterminados (imagen o vídeo)
            row_selectors = (
                (
                    "button:has-text('Valores predeterminados de imagen')",
                    "button:has-text('Image defaults')",
                )
                if media_kind == "image"
                else (
                    "button:has-text('Valores predeterminados de vídeo')",
                    "button:has-text('Valores predeterminados de video')",
                    "button:has-text('Video defaults')",
                )
            )
            defaults_row = self._find_first_locator(row_selectors, timeout_ms=2_500)
            if defaults_row is not None:
                defaults_row.click(timeout=3_000)
                self._page.wait_for_timeout(900)

                # 2a) Modelo (radio directo en Valores predeterminados de vídeo o combobox en imagen)
                if model_name:
                    radio_model = self._find_first_locator(
                        (
                            f"mat-radio-button:has-text('{model_name}')",
                            f"[role='radio']:has-text('{model_name}')",
                            f"label:has-text('{model_name}')",
                            f"div:has-text('{model_name}')",
                        ),
                        timeout_ms=1_500,
                    )
                    if radio_model is not None:
                        try:
                            radio_model.click(timeout=3_000)
                            self._page.wait_for_timeout(400)
                        except Exception:
                            pass
                    else:
                        model_sel = self._find_first_locator(
                            (
                                "mat-select",
                                "[role='combobox']",
                                "button[aria-haspopup='listbox']",
                            ),
                            timeout_ms=1_500,
                        )
                        if model_sel is not None:
                            try:
                                cur = (model_sel.inner_text() or "").strip()
                                if model_name.lower() not in cur.lower():
                                    model_sel.click(timeout=3_000)
                                    self._page.wait_for_timeout(500)
                                    opt = self._find_first_locator(
                                        (
                                            f".cdk-overlay-container [role='option']:has-text('{model_name}')",
                                            f".cdk-overlay-container [role='menuitem']:has-text('{model_name}')",
                                            f".cdk-overlay-container button:has-text('{model_name}')",
                                            f".cdk-overlay-container mat-option:has-text('{model_name}')",
                                        ),
                                        timeout_ms=2_000,
                                    )
                                    if opt is not None:
                                        opt.click(timeout=3_000)
                                        self._page.wait_for_timeout(500)
                                    else:
                                        self._dismiss_overlays()
                            except Exception:
                                self._dismiss_overlays()

                # 2b) Relación de aspecto
                if media_kind == "video":
                    ratio_radio = self._find_first_locator(
                        (f"button[role='radio']:has-text('{ratio_value}')",),
                        timeout_ms=2_000,
                    )
                    if ratio_radio is not None:
                        try:
                            if ratio_radio.get_attribute("aria-checked") != "true":
                                ratio_radio.click(timeout=3_000)
                                self._page.wait_for_timeout(400)
                        except Exception:
                            pass
                else:
                    ar_btn = self._find_first_locator(
                        (
                            "button[aria-label*='Relación de aspecto' i]",
                            "button[aria-label*='Aspect ratio' i]",
                        ),
                        timeout_ms=2_000,
                    )
                    if ar_btn is not None:
                        try:
                            cur_ar = (ar_btn.inner_text() or "").strip()
                            if ratio_value not in cur_ar:
                                ar_btn.click(timeout=3_000)
                                self._page.wait_for_timeout(400)
                                ar_opt = self._find_first_locator(
                                    (
                                        f".cdk-overlay-container [role='option']:has-text('{ratio_value}')",
                                        f".cdk-overlay-container [role='menuitem']:has-text('{ratio_value}')",
                                        f".cdk-overlay-container button:has-text('{ratio_value}')",
                                    ),
                                    timeout_ms=2_000,
                                )
                                if ar_opt is not None:
                                    ar_opt.click(timeout=3_000)
                                    self._page.wait_for_timeout(400)
                        except Exception:
                            self._dismiss_overlays()

                # 2c) Variaciones (x1)
                var_radio = self._find_first_locator(
                    (f"button[role='radio']:has-text('x{variations}')",),
                    timeout_ms=2_000,
                )
                if var_radio is not None:
                    try:
                        if var_radio.get_attribute("aria-checked") != "true":
                            var_radio.click(timeout=3_000)
                            self._page.wait_for_timeout(400)
                    except Exception:
                        pass

                # Salir del subpanel hacia 'Configuración del agente' y luego cerrar al chat
            for _ in range(3):
                still_in_settings = False
                for heading in (
                    "Valores predeterminados de vídeo",
                    "Valores predeterminados de video",
                    "Valores predeterminados de imagen",
                    "Video defaults",
                    "Image defaults",
                    "Configuración del agente",
                    "Agent settings",
                ):
                    try:
                        if self._page.get_by_text(heading, exact=True).first.is_visible(timeout=350):
                            still_in_settings = True
                            break
                    except Exception:
                        continue
                if not still_in_settings:
                    break
                back_btn = self._page.locator(
                    "button[aria-label='Atrás'], button[aria-label='Back'], button:has-text('arrow_back')"
                ).last
                try:
                    if back_btn.is_visible(timeout=1_500):
                        back_btn.click(timeout=3_000)
                        self._page.wait_for_timeout(700)
                    else:
                        break
                except Exception:
                    break
            return True
        except Exception:
            self._dismiss_overlays()
            return False

    def run_agent_batch(self, request: AgentBatchRequest) -> AgentBatchResult:
        """Ejecuta un lote de generación (hasta 24 prompts) usando el Agente de Flow."""
        self._ensure_flow_ready(
            force_new=request.create_new_project,
            project_name=request.flow_project_name,
        )

        # 1) Regeneración selectiva/forzada de video: eliminar keyframes y videos viejos en Flow
        if request.replace_existing_assets and request.media_kind == "video":
            for asset_path in request.upload_assets:
                self._delete_asset_card_in_project(asset_path.stem, "image")
                self._known_project_assets.discard(asset_path.stem)
            for out_name in request.expected_outputs:
                self._delete_asset_card_in_project(out_name, "video")
                self._known_project_assets.discard(out_name)

        # 2) Rescate de videos ya generados en el proyecto (sin --scene/--force) antes de gastar créditos
        if not request.replace_existing_assets and request.media_kind == "video":
            rescued: Dict[str, Path] = {}
            rescued_urls: set[str] = set()
            for asset_name, out_path in request.expected_outputs.items():
                existing_url = self._find_media_url_by_asset_name(
                    asset_name, "video", rescued_urls
                )
                if existing_url is None:
                    continue
                if self._download_agent_media(
                    existing_url,
                    out_path,
                    "video",
                    request.video_resolution.value,
                ):
                    rescued_urls.add(existing_url)
                    rescued[asset_name] = out_path
                    self._known_project_assets.add(asset_name)
            if rescued:
                # Retornamos lo rescatado (0 créditos) para que Gate3 recalcule solo lo faltante
                return AgentBatchResult(
                    saved=rescued,
                    failed={},
                    account_id=self.account.account_id,
                    credits_spent=0,
                )

        assets_to_attach: List[Path] = []
        for asset_path in request.upload_assets:
            if asset_path.exists() and asset_path.stat().st_size > 0:
                in_grid = self._ensure_asset_in_project(asset_path)
                exact_label = self._get_tile_exact_label(asset_path.stem, "image")
                # Si la imagen fue subida desde disco (con extensión .png/.jpg en su aria-label)
                # o no aparece como entidad nombrada sin extensión, Flow Agent exige adjuntarla
                # directamente desde el media picker (+).
                is_uploaded_with_ext = bool(
                    exact_label
                    and exact_label.lower().endswith((".png", ".jpg", ".jpeg", ".webp"))
                )
                if not in_grid or exact_label is None or is_uploaded_with_ext:
                    assets_to_attach.append(asset_path)

        self._dismiss_overlays()
        # Configurar el Agente directamente desde el panel 'Configuración del agente' (sin apagarlo)
        configured_via_agent = self._configure_agent_settings(
            media_kind=request.media_kind,
            ratio_value=request.aspect_ratio.value,
            variations=1,
            model_name=request.model_name,
        )
        if not configured_via_agent:
            self._configure_settings(
                media_kind=request.media_kind,
                ratio_value=request.aspect_ratio.value,
                variations=1,
                model_name=request.model_name,
            )
            self._dismiss_overlays()
            self._ensure_flow_agent_on()

        prompt_text = sanitize_agent_prompt_text(request.prompt)
        if assets_to_attach:
            ordered = ", ".join(
                f"{idx}) {p.stem}" for idx, p in enumerate(assets_to_attach, start=1)
            )
            prompt_text = (
                f"{prompt_text}\n\n"
                f"Use the attached images in exact order for the corresponding @references: {ordered}."
            )

        baseline_srcs = set(self._collect_agent_gallery_srcs("image")) | set(
            self._collect_agent_gallery_srcs("video")
        )
        credits_before = self.sync_credits()

        def _submit_prompt_to_agent() -> None:
            self._dismiss_overlays()
            self._ensure_flow_agent_on()
            if assets_to_attach:
                self._upload_files(assets_to_attach)
            prompt_box = self._find_first_locator(PROMPT_INPUT_SELECTORS)
            if prompt_box is None:
                raise FlowExecutionError(
                    "No se encontró el campo de prompt del Agente en Google Flow."
                )
            self._dismiss_overlays()
            prompt_box.click()
            prompt_box.fill(prompt_text)
            self._page.wait_for_timeout(400)

            gen_btn = self._find_first_locator(GENERATE_BUTTON_SELECTORS)
            if gen_btn is None:
                raise FlowExecutionError(
                    "No se encontró el botón de enviar al Agente en Google Flow."
                )
            gen_btn.click()
            self._page.wait_for_timeout(2_500)
            # Esperar el plan/cálculo de créditos del Agente y pulsar 'Aprobar siempre en el proyecto'
            self._click_agent_confirm_button(timeout_seconds=60.0)

        _submit_prompt_to_agent()

        pending: Dict[str, Path] = dict(request.expected_outputs)
        saved: Dict[str, Path] = {}
        failed: Dict[str, str] = {}
        claimed_urls: set[str] = set(baseline_srcs)

        per_item_timeout = 95.0 if request.media_kind == "video" else 45.0
        total_timeout = max(180.0, len(pending) * per_item_timeout)
        deadline = time.monotonic() + total_timeout
        transient_reloaded = False

        def _harvest_ready() -> None:
            for asset_name in list(pending.keys()):
                out_path = pending[asset_name]
                media_url = self._find_media_url_by_asset_name(
                    asset_name, request.media_kind, claimed_urls
                )
                if media_url is None:
                    continue
                if self._download_agent_media(
                    media_url,
                    out_path,
                    request.media_kind,
                    request.video_resolution.value,
                ):
                    claimed_urls.add(media_url)
                    saved[asset_name] = out_path
                    self._known_project_assets.add(asset_name)
                    del pending[asset_name]

        while pending and time.monotonic() < deadline:
            try:
                self._check_page_errors()
                if self._has_agent_transient_error():
                    _harvest_ready()
                    if not pending:
                        break
                    if not transient_reloaded:
                        transient_reloaded = True
                        self._page.reload(wait_until="domcontentloaded", timeout=30_000)
                        self._page.wait_for_timeout(3_000)
                        self._dismiss_overlays()
                        _harvest_ready()
                        if not pending:
                            break
                        if saved:
                            # Ya se rescataron algunos: salir para que la compuerta reenvíe solo los faltantes
                            break
                        _submit_prompt_to_agent()
                        continue
                    raise FlowRateLimitError(
                        f"Error transitorio persistente tras recargar en Google Flow para '{self.account.account_id}'.",
                        retry_after_seconds=30,
                    )
            except (FlowQuotaExhaustedError, FlowRateLimitError):
                # Guardar cualquier asset ya completado (doble pasada) antes de rotar de cuenta
                _harvest_ready()
                if pending:
                    self._page.wait_for_timeout(2_000)
                    _harvest_ready()
                if not pending:
                    break
                raise

            _harvest_ready()
            if not pending:
                break
            self._click_agent_followup_if_present()
            self._page.wait_for_timeout(int(self._poll_interval * 1_000))

        # Nunca emparejar por posición arbitraria (evita cruzar S_01_start con S_02_start).
        # Si algún insumo no pudo descargarse en alta resolución, reportar cuenta y proyecto para búsqueda manual.
        for asset_name in pending:
            failed[asset_name] = (
                f"No se pudo descargar '{asset_name}' en alta resolución "
                f"(cuenta: '{self.account.account_id}', proyecto: '{request.flow_project_name or ''}'). "
                "Verifica o descárgalo manualmente desde esa cuenta."
            )

        credits_after = self.sync_credits()
        credits_spent: Optional[int] = None
        if credits_before is not None and credits_after is not None and credits_after <= credits_before:
            credits_spent = credits_before - credits_after

        return AgentBatchResult(
            saved=saved,
            failed=failed,
            account_id=self.account.account_id,
            credits_before=credits_before,
            credits_after=credits_after,
            credits_spent=credits_spent,
        )

    def generate_music(self, request: MusicRequest) -> FlowResult:
        """Genera música instrumental en Google Flow Music (flowmusic.app) y la descarga."""
        self._page.goto(FLOW_MUSIC_URL, wait_until="domcontentloaded", timeout=45_000)
        self._page.wait_for_timeout(3_500)

        login_btn = self._find_first_locator(
            ("button:has-text('Iniciar sesión')", "button:has-text('Sign in')"),
            timeout_ms=2_500,
        )
        if login_btn is not None:
            raise FlowAuthRequiredError(
                f"La cuenta '{self.account.account_id}' requiere iniciar sesión en Flow Music "
                f"(ejecuta: veoai accounts auth {self.account.account_id} --music)."
            )

        prompt_box = self._find_first_locator(MUSIC_PROMPT_SELECTORS, timeout_ms=8_000)
        if prompt_box is None:
            raise FlowExecutionError(
                "No se encontró el campo de prompt en Google Flow Music."
            )

        # Esperar a que hidrate la lista inicial de canciones (/song/<uuid>) para no confundir pistas previas
        try:
            self._page.locator("a[href*='/song/']").first.wait_for(
                state="attached", timeout=6_000
            )
            self._page.wait_for_timeout(1_500)
        except Exception:
            pass

        baseline_song_hrefs = set(
            self._page.eval_on_selector_all(
                "a[href*='/song/']",
                "els => els.map(e => e.getAttribute('href')).filter(Boolean)",
            )
            or []
        )
        baseline_uuids = {
            href.rstrip("/").split("/")[-1]
            for href in baseline_song_hrefs
            if "/song/" in href
        }
        existing_audio_srcs = set(
            self._page.eval_on_selector_all(
                "audio[src], audio source[src]",
                "els => els.map(e => e.getAttribute('src')).filter(Boolean)",
            )
            or []
        )

        captured_net_audio: List[str] = []

        def _on_music_response(resp: Any) -> None:
            try:
                url = resp.url or ""
                ct = (resp.headers.get("content-type") or "").lower()
                if not (
                    "audio/" in ct
                    or ".m4a" in url
                    or ".mp3" in url
                    or ".wav" in url
                ):
                    return
                if resp.status not in (200, 206):
                    return
                if any(uid in url for uid in baseline_uuids):
                    return
                if url not in captured_net_audio:
                    captured_net_audio.append(url)
            except Exception:
                pass

        self._page.on("response", _on_music_response)
        try:
            final_prompt = request.prompt
            if request.instrumental and "instrumental" not in final_prompt.lower():
                final_prompt = f"{final_prompt}, instrumental only, no vocals"

            self._dismiss_overlays()
            prompt_box.click()
            prompt_box.fill(final_prompt)
            self._page.wait_for_timeout(400)

            submit_btn = self._find_first_locator(MUSIC_SUBMIT_SELECTORS, timeout_ms=2_500)
            if submit_btn is not None:
                submit_btn.click()
            else:
                self._page.keyboard.press("Enter")

            deadline = time.monotonic() + 180.0
            new_audio_url: Optional[str] = None
            download_btn = None

            while time.monotonic() < deadline:
                if captured_net_audio:
                    new_audio_url = captured_net_audio[-1]
                    break

                # Revisar si apareció un nuevo enlace /song/<uuid> en la UI de Flow Music
                current_hrefs = (
                    self._page.eval_on_selector_all(
                        "a[href*='/song/']",
                        "els => els.map(e => e.getAttribute('href')).filter(Boolean)",
                    )
                    or []
                )
                for href in current_hrefs:
                    if href not in baseline_song_hrefs:
                        song_uuid = href.rstrip("/").split("/")[-1]
                        if song_uuid and song_uuid not in baseline_uuids:
                            cand_clip = f"https://media.flowmusic.app/clips/{song_uuid}.m4a"
                            try:
                                probe = self._context.request.get(cand_clip, timeout=15_000)
                                if probe.ok and len(probe.body()) > 10_000:
                                    new_audio_url = cand_clip
                                    break
                            except Exception:
                                pass
                if new_audio_url is not None:
                    break

                current_srcs = (
                    self._page.eval_on_selector_all(
                        "audio[src], audio source[src]",
                        "els => els.map(e => e.getAttribute('src')).filter(Boolean)",
                    )
                    or []
                )
                for src in current_srcs:
                    if src not in existing_audio_srcs and (
                        src.startswith("http") or src.startswith("blob:")
                    ):
                        new_audio_url = src
                        break
                if new_audio_url is not None:
                    break

                dl_cand = self._find_first_locator(DOWNLOAD_BUTTON_SELECTORS, timeout_ms=800)
                if dl_cand is not None:
                    download_btn = dl_cand
                    break
                time.sleep(self._poll_interval)

            request.output_path.parent.mkdir(parents=True, exist_ok=True)
            if download_btn is not None:
                with self._page.expect_download(timeout=30_000) as dl_info:
                    download_btn.click()
                dl_info.value.save_as(str(request.output_path))
            elif new_audio_url is not None:
                resp = self._context.request.get(new_audio_url, timeout=60_000)
                if not resp.ok:
                    raise FlowExecutionError(
                        f"No se pudo descargar la pista de Flow Music ({resp.status})."
                    )
                request.output_path.write_bytes(resp.body())
            else:
                raise FlowExecutionError(
                    "Tiempo de espera agotado esperando la pista en Google Flow Music."
                )
        finally:
            try:
                self._page.remove_listener("response", _on_music_response)
            except Exception:
                pass

        return FlowResult(
            output_path=request.output_path,
            account_id=self.account.account_id,
            variations_saved=[request.output_path],
        )

    def close(self) -> None:
        try:
            self._context.close()
        finally:
            self._pw.stop()


def _detect_browser_channel() -> Optional[str]:
    """Usa Google Chrome instalado si está disponible para evitar bloqueos de login OAuth."""
    env_channel = os.environ.get("VEOAI_BROWSER_CHANNEL")
    if env_channel is not None:
        return env_channel.strip() or None
    if Path("/Applications/Google Chrome.app").exists():
        return "chrome"
    return None


def _is_profile_in_use(profile_dir: str) -> bool:
    """Verifica si existe un proceso activo usando este directorio de perfil."""
    try:
        res = subprocess.run(
            ["pgrep", "-f", profile_dir],
            capture_output=True,
            text=True,
            check=False,
        )
        return res.returncode == 0 and bool(res.stdout.strip())
    except Exception:
        return False


def cleanup_stale_profile_lock(profile_dir: str) -> None:
    """Elimina locks huérfanos de Chrome si ningún proceso está usando el perfil."""
    prof = Path(profile_dir)
    if not prof.exists():
        return
    if _is_profile_in_use(str(prof)):
        return
    for lock_name in ("SingletonLock", "SingletonSocket", "SingletonCookie"):
        lock_path = prof / lock_name
        if lock_path.exists() or lock_path.is_symlink():
            try:
                lock_path.unlink()
            except OSError:
                pass


def _launch_persistent_browser(pw: Any, profile_dir: str, headless: bool) -> Any:
    """Lanza un contexto persistente compatible con Google Sign-In."""
    cleanup_stale_profile_lock(profile_dir)
    channel = _detect_browser_channel()
    args = [
        "--disable-blink-features=AutomationControlled",
        "--mute-audio",
        "--no-first-run",
        "--disable-background-networking",
        "--disable-sync",
    ]
    if headless:
        args.append("--disable-extensions")
    kwargs: Dict[str, Any] = {
        "user_data_dir": profile_dir,
        "headless": headless,
        "accept_downloads": True,
        "args": args,
        "ignore_default_args": ["--enable-automation"],
    }
    if channel:
        kwargs["channel"] = channel
    return pw.chromium.launch_persistent_context(**kwargs)


class PlaywrightFlowAdapter:
    """Adaptador principal de Playwright con caché de sesión activa para lotes."""

    def __init__(self, headless: bool = True, keep_projects: bool = False) -> None:
        self.headless = headless
        self.keep_projects = keep_projects
        self._sessions: Dict[str, PlaywrightFlowSession] = {}
        atexit.register(self.close_all)
        self._register_signal_handlers()

    def _register_signal_handlers(self) -> None:
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                prev_handler = signal.getsignal(sig)

                def _handler(signum: int, frame: Any, _prev: Any = prev_handler) -> None:
                    self.close_all()
                    if callable(_prev):
                        _prev(signum, frame)
                    elif _prev == signal.SIG_DFL:
                        raise SystemExit(128 + signum)

                signal.signal(sig, _handler)
            except (ValueError, OSError):
                # En hilos secundarios signal.signal no está permitido
                pass

    def open_session(
        self, account: AccountRecord, headless: Optional[bool] = None
    ) -> PlaywrightFlowSession:
        """Abre o reutiliza una sesión persistente de Chromium para `account`."""
        existing = self._sessions.get(account.account_id)
        if existing is not None:
            return existing

        # Cerrar sesiones de otras cuentas para ahorrar memoria al rotar
        self.close_all()

        sync_playwright = _import_playwright()
        pw = sync_playwright().start()
        use_headless = self.headless if headless is None else headless
        ctx = _launch_persistent_browser(pw, account.profile_dir, headless=use_headless)
        session = PlaywrightFlowSession(
            account=account,
            playwright_ctx=pw,
            browser_ctx=ctx,
            keep_projects=self.keep_projects,
        )
        self._sessions[account.account_id] = session
        return session

    def interactive_login(
        self, account: AccountRecord, target_url: Optional[str] = None
    ) -> None:
        """Abre el navegador en modo visible para iniciar sesión manualmente en Google Flow."""
        sync_playwright = _import_playwright()
        pw = sync_playwright().start()
        ctx = _launch_persistent_browser(pw, account.profile_dir, headless=False)
        url = target_url or FLOW_HOME_URL
        try:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.goto(url, wait_until="domcontentloaded", timeout=45_000)
            input(
                f"\nInicia sesión en '{account.account_id}' ({url}) en la ventana "
                "abierta y presiona ENTER aquí para guardar el perfil..."
            )
        finally:
            ctx.close()
            pw.stop()

    def close_all(self) -> None:
        """Cierra todas las sesiones abiertas."""
        for session in list(self._sessions.values()):
            try:
                session.close()
            except Exception:
                pass
        self._sessions.clear()

