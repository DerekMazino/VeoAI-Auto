# Diseño Técnico — Arquitectura General y Workspace Agnóstico

- **Versión:** 1.0.0
- **Basado en:** [constitution.md](../constitution.md), [SPEC-01](../specs/01-cli-and-workspace.md)

---

## 1. Stack Tecnológico

- **Lenguaje:** Python `>=3.9` (verificado en `3.9.6`)
- **CLI:** `typer` + `rich` (tablas de cuentas, barras de progreso por compuerta, salida `--json` limpia).
- **Modelado y Validación:** `pydantic` v2 (esquemas de configuración, pool de cuentas, artefactos y reportes).
- **Automatización Google Flow / Flow Music:** `playwright` (Python sync API) con perfiles persistentes usando Google Chrome real (`channel="chrome"`).
- **Audio y Montaje:** `flowmusic.app` (música instrumental vía Playwright), `httpx` (ElevenLabs TTS/SFX), `edge-tts`, `faster-whisper`, `ffmpeg` / `ffprobe` (descubiertos en `PATH` o rutas estándar `/usr/local/bin` y `/opt/homebrew/bin`).
- **Concurrencia / Bloqueos:** `filelock` para proteger la lectura/escritura atómica de `accounts_pool.json`.

---

## 2. Estructura del Proyecto

```text
VeoAI_Auto/
├── pyproject.toml
├── SDD/                          # Constitución, Specs y Diseño Técnico
└── src/
    └── veoai_auto/
        ├── __init__.py
        ├── main.py               # Entrypoint Typer (`veoai`)
        ├── cli/
        │   ├── run.py            # Comandos `run` / `pipeline` (--gate 1..5)
        │   ├── media.py          # Comandos unitarios `image`, `video`, `one-shot`
        │   ├── accounts.py       # Comandos `accounts add|list|sync|enable|disable|remove`
        │   └── doctor.py         # Validación offline de entorno y dependencias
        ├── core/
        │   ├── config.py         # Settings globales (~/.veoai/) y env vars
        │   ├── workspace.py      # Resolución agnóstica de rutas (WorkspacePaths)
        │   ├── models.py         # Modelos Pydantic (Scene, Character, Prop, GateResult)
        │   └── errors.py         # Excepciones tipadas -> códigos de salida 0..4
        ├── parsers/
        │   ├── sheets.py         # Parser de character_sheets.md y object_sheets.md
        │   ├── keyframes.py      # Parser de scene_keyframes_9x16.md
        │   └── sound_script.py   # Parser de sound_script.md
        ├── accounts/
        │   ├── pool.py           # AccountPoolManager (reset 00:00 UTC, drain_first, failover)
        │   ├── store.py          # Persistencia atómica con filelock en accounts_pool.json
        │   └── failover.py       # FlowFailoverExecutor (rotación transparente ante cuota/429/auth)
        ├── flow/
        │   ├── adapter.py        # Interfaz FlowAdapter
        │   ├── playwright_flow.py# Implementación Playwright sobre flow.google.com
        │   └── selectors.py      # Selectores centralizados de UI
        ├── gates/
        │   ├── base.py           # Contrato Gate + caché (size > 0) + dry-run
        │   ├── gate1_refs.py     # Compuerta 1: Hojas de referencia
        │   ├── gate2_keyframes.py# Compuerta 2: Keyframes start/end
        │   ├── gate3_video.py    # Compuerta 3: Animación en Google Flow
        │   ├── gate4_audio.py    # Compuerta 4: Lyria + ElevenLabs/edge-tts + SFX
        │   ├── gate5_montage.py  # Compuerta 5: faster-whisper (.ass) + ffmpeg
        │   └── orchestrator.py   # PipelineOrchestrator y resolve_gate_range
        └── media/
            ├── audio_engines.py  # Lyria, ElevenLabs pool, edge-tts, ffprobe
            └── ffmpeg_ops.py     # Subtítulos ASS, Ken Burns, sidechain ducking, render
```

---

## 3. Diagrama de Componentes

```mermaid
flowchart TD
    CLI["CLI Typer (veoai)"] --> WS["WorkspacePaths (Rutas Agnósticas)"]
    CLI --> ORQ["PipelineOrchestrator (Compuertas 1..5)"]
    ORQ --> G1["Compuerta 1: Referencias"]
    ORQ --> G2["Compuerta 2: Keyframes"]
    ORQ --> G3["Compuerta 3: Video"]
    ORQ --> G4["Compuerta 4: Audio"]
    ORQ --> G5["Compuerta 5: Montaje"]

    G1 & G2 & G3 --> POOL["AccountPoolManager (50/día 00:00 UTC + Failover)"]
    POOL --> FLOW["FlowAdapter (Playwright + Perfiles Persistentes)"]
    G4 --> AUD["Lyria / ElevenLabs / edge-tts"]
    G5 --> FFM["faster-whisper + ffmpeg"]
```

---

## 4. Resolución Agnóstica de Directorios (`WorkspacePaths`)

Ningún módulo recibe rutas hardcodeadas. `WorkspacePaths.resolve(work_dir, input_dir, output_dir, config_path)` resuelve:

1. Si se pasa `--config <ruta>`, carga el mapeo explícito de subcarpetas/archivos desde ese archivo.
2. Si se pasa `--work-dir <ruta>`, asume por defecto:
   - Entradas de prompts: `<input_dir o work_dir>/prompts/` (`character_sheets.md`, `object_sheets.md`, `scene_keyframes_9x16.md`).
   - Entrada de audio: `<input_dir o work_dir>/audio/sound_script.md`.
   - Salidas: `<output_dir o work_dir>/` (`characters/`, `props/`, `video/keyframes/`, `video/`, `audio/`, `output/`).
3. `--input-dir` y `--output-dir` pueden apuntar a directorios completamente distintos (ej. leer prompts desde `/proyectos/campana_A/guiones` y escribir artefactos en `/renders/campana_A/`).
4. Los datos globales de cuentas y perfiles Playwright viven fuera del proyecto multimedia: `~/.veoai/` (sobrescribible con `VEOAI_HOME`).

---

## 5. Mapeo de Errores y Códigos de Salida

| Excepción Interna | Código de Salida | Comportamiento |
| :--- | :---: | :--- |
| Éxito (incluyendo `--dry-run`) | `0` | Imprime resumen o JSON estructurado |
| `ValidationError`, `FileNotFoundError`, formato inválido | `1` | Aborta antes de consumir créditos |
| `AllAccountsExhaustedError` | `2` | Guarda progreso en caché, reporta créditos faltantes |
| `AllAccountsNeedAuthError` | `3` | Indica qué alias requieren `veoai accounts add/auth` |
| `FlowExecutionError`, `ExternalToolError` (`ffmpeg`) | `4` | Registra detalle del fallo por escena/etapa |

