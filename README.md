# VeoAI_Auto (`veoai`)

CLI agnóstico al proyecto multimedia para automatizar la generación de imágenes, videos y música con **Google Flow**, con gestión multi-cuenta, recarga móvil de **50 créditos gratis/24h** + recarga mensual por plan de pago, protección de cuenta principal reservada para videos largos, failover automático y orquestación por **Compuertas 1 a 5**.

---

## Instalación

```bash
# 1. Crear y activar entorno virtual
python3 -m venv .venv
source .venv/bin/activate

# 2. Instalar CLI + Playwright (Google Flow) + Audio/Montaje
pip install -e ".[flow,media,dev]"

# 3. Instalar navegador Chromium para Playwright
playwright install chromium
```

> Para las **Compuertas 4 y 5** se requiere tener `ffmpeg` y `ffprobe` (detectados automáticamente en `PATH`, `/usr/local/bin` o `/opt/homebrew/bin`).
> Por defecto, la automatización en Google Flow corre en **segundo plano (`headless`)** con banderas de bajo consumo; usa `--headed` solo si deseas ver la ventana del navegador.

---

## Gestión Multi-Cuenta y Créditos

Las cuentas y perfiles persistentes se almacenan fuera de tus proyectos multimedia (por defecto en `~/.veoai/`, configurable con `VEOAI_HOME`).
- **Créditos diarios gratis (50/día):** se recargan **24 horas después de la primera generación del ciclo** en cualquier tipo de cuenta.
- **Planes de pago (`plus`, `pro`, `ultra`):** recargan su cuota mensual (`--monthly-allowance`) el día configurado (`--monthly-reset-day`).
- **Cuenta principal reservada (`--reserved`):** los **videos largos** (`--project-type long` / `long_form`) se ejecutan **siempre** en la cuenta primaria (notificando si no tiene créditos suficientes). Los **Shorts** usan cuentas alternas y notifican al usuario para solicitar autorización (`--allow-primary` o confirmación interactiva) si ninguna alterna tiene saldo.
- **Generación de imágenes (`0` créditos):** Compuertas 1 y 2 usan una sola cuenta y no rotan por saldo.
- **Validación diaria de créditos:** Al iniciar `veoai run` (fuera de `--dry-run`), si hoy (fecha local) aún no se validaron los saldos, `VeoAI_Auto` consulta automáticamente en modo oculto (`headless`) los créditos reales de todas las cuentas no deshabilitadas, actualiza saldos/estados y muestra la tabla resumen (puede omitirse con `--skip-credit-check` o lanzarse en cualquier momento con `veoai accounts check-credits`).

```bash
# Registrar cuenta principal Pro reservada para videos largos (1000 créditos el día 27)
veoai accounts add flow_main --email tu_correo@gmail.com --plan pro --reserved --monthly-allowance 1000 --monthly-reset-day 27 --priority 10 --login

# Configurar política sobre una cuenta existente
veoai accounts config flow_main --plan pro --reserved --monthly-allowance 1000 --monthly-reset-day 27 --priority 10

# Registrar una cuenta alternativa (prioridad menor = se consume primero)
veoai accounts add flow_alt1 --email respaldo@gmail.com --plan free --priority 2 --login

# Ver estado, plan, créditos y última sincronización
veoai accounts list

# Validar créditos reales de todas las cuentas bajo demanda (modo oculto por defecto; --if-needed solo corre si hoy no se ha ejecutado)
veoai accounts check-credits

# Sincronizar saldo real directamente desde el avatar en Google Flow
veoai accounts sync --live

# Ver reporte de consumo real, promedio por solicitud y regeneraciones
veoai accounts report

# Reautenticar una cuenta si expiró sesión (NEEDS_AUTH)
veoai accounts auth flow_main
```

---

## Ejecución por Compuertas (1 a 5)

El CLI no asume rutas fijas: puedes apuntar a cualquier proyecto con `--work-dir` o separar entrada y salida con `--input-dir` y `--output-dir`.

| Compuerta | Etapa | Motor |
| :---: | :--- | :--- |
| **1** | Hojas de Referencia (`Referencias*.txt` o `.md`: personajes → objetos → localizaciones) | Google Flow (**Agente de Flow** — Imagen 2K/1K) |
| **2** | Keyframes de Escena (`Lista_Prompts_Keyframes*.txt` o `.md`, lotes ≤ 24 con `@referencias`) | Google Flow (**Agente de Flow** — Imagen 2K/1K) |
| **3** | Animación de Video (`Lista_Prompts_Animaciones*.txt` o `.md`, failover parcial en cuentas alternas) | Google Flow (**Agente de Flow** — `Veo 3.1 - Lite`) |
| **4** | Audio (Música Google Flow Music, SFX, Locución ElevenLabs / `edge-tts`) | Google Flow Music / ElevenLabs / `edge-tts` |
| **5** | Subtítulos `.ass`/`.srt` con blindaje ortográfico, Montaje Final (`_Master.mp4`, limpio en largos, conserva audio nativo de clips `--clip-audio/--no-clip-audio`), normalización `-14 LUFS` y **Portadas** (`16:9` A/B/C en largos, `9:16` en Shorts) | `faster-whisper` + `ffmpeg` + Playwright/Pillow |

### Modo Agente de Flow y Archivos de Entrada (`prompts/`)
- **Un solo proyecto unificado por episodio (reutilización en C1, C2 y C3):** Compuertas 1, 2 y 3 detectan si `<PROYECTO>` ya existe en Flow y lo abren directamente (creándolo solo si aún no existe) para compartir todas las referencias `@CHAR_XX`, `@PROP_XX`, `@LOC_XX` y `@S_XX_start`/`@S_XX_end`.
- **Modelos, aprobación y descargas estrictas:** `Nano Banana 3` (`2K`, con cambio automático a `Nano Banana 2.1` si se alcanza el límite diario), `Veo 3.1 - Lite` (`1080p` en Pro/Ultra, directo en `720p` en cuentas alternas) para videos, confirmación automática **"Aprobar siempre en el proyecto"** (Opción B) y respuestas automáticas del Agente de Flow, más descarga estricta por `aria-label` exacto (sin miniaturas, sin re-descargar keyframes subidos ni cruces; si falla una descarga se reporta la cuenta y proyecto donde se generó).
- **Entradas `.txt` (prioritarias):** `prompts/Referencias*.txt`, `prompts/Lista_Prompts_Keyframes*.txt` y `prompts/Lista_Prompts_Animaciones*.txt` (ej. `Referencias_SH-080.txt`).
- **Retrocompatibilidad `.md`:** si no existen los `.txt`, `VeoAI_Auto` lee `character_sheets.md`, `object_sheets.md`, `location_sheets.md` y `scene_keyframes_*.md` y los traduce automáticamente al formato del Agente de Flow.
- **Lotes de hasta 24 prompts:** para videos largos con más de 24 prompts, el envío se divide automáticamente en bloques de máximo 24 elementos.
- **Failover parcial en Compuerta 3:** si una cuenta agota sus créditos durante la animación con `Veo 3.1 - Lite`, la cuenta alterna sube únicamente los keyframes de las escenas faltantes y anima solo el subconjunto pendiente.

```bash
# Simular ejecución y estimar créditos antes de gastar saldo
veoai run --work-dir /ruta/a/mi_proyecto --gate all --dry-run

# Ejecutar Compuertas 1 a 3 vía Agente de Flow en un solo proyecto unificado
veoai run --work-dir /ruta/a/mi_proyecto --from-gate 1 --to-gate 3 --resolution 1080p

# Regenerar selectivamente solo escenas puntuales en Compuerta 2 o 3
veoai run --work-dir /ruta/a/mi_proyecto --gate 3 --scene S_02,S_03 --resolution 1080p

# Ejecutar un video largo (usa cuenta primaria, exporta _Master.mp4 limpio + subtitles.srt y permite --whisper-model medium)
veoai run --work-dir /ruta/a/video_largo --gate all --project-type long --whisper-model medium

# Re-renderizar únicamente el video maestro en Compuerta 5 sin regenerar subtítulos
veoai run --work-dir /ruta/a/video_largo --gate 5 --project-type long --montage-step render --force

# Generar únicamente las portadas desde Compuerta 5 (keyframes $0 o --thumbnail-source flow)
veoai run --work-dir /ruta/a/mi_proyecto --gate 5 --montage-step thumbnails

# Autorizar explícitamente la cuenta principal en un Short si las alternativas se agotaron
veoai run --work-dir /ruta/a/mi_short --gate 3 --allow-primary

# Diagnóstico de entorno e insumos (cruza automáticamente contra state.json si existe)
veoai doctor --work-dir /ruta/a/mi_proyecto --gate all
```

> Si ejecutas `veoai` sobre un episodio dentro de un canal (ej. `--work-dir ./assets/SH-032`), el CLI valida automáticamente los `.md` contra `./assets/SH-032/state.json` y detecta `../sfx_library` y `../../api_keys_pool.json`.

---

## Comandos Unitarios y One-Shot

```bash
# Generar video rápido en un solo paso
veoai one-shot --prompt "Toma aérea de ciudad futurista bajo lluvia" --output-dir ./renders --name intro

# Generar imagen con referencias locales
veoai image --prompt "Retrato del protagonista" --ref ./CHAR_01.png --output ./frame.png --ar 9:16

# Generar video con modelo explícito y frame de referencia (ej. Veo 3.1 - Lite)
veoai video --prompt "Transición suave" --start-frame ./s01_start.png --model "Veo 3.1 - Lite" --ar 16:9 --output ./s01.mp4

# Generar portadas automáticamente para un episodio largo (3 variantes A/B/C 16:9) o Short (1 portada 9:16)
veoai thumbnail --work-dir /ruta/a/EP-002 --source keyframes
veoai thumbnail --work-dir /ruta/a/EP-002 --source flow   # genera fondos dedicados en Google Flow desde prompts/thumbnail_16x9.md
veoai thumbnail --work-dir /ruta/a/SH-086                  # genera thumbnails/cover_9x16.png leyendo publishing/metadata.md

# Generar una portada individual personalizada (con sello y logo opcionales)
veoai thumbnail --image ./frame.png --output ./cover.png --format 9:16 --line1 "300" --line2 "ESFERAS" --badge "COSTA RICA" --tag "MI CANAL" --logo ./logo.png
```

---

## Códigos de Salida

- `0`: Éxito (incluyendo `--dry-run`).
- `1`: Error de validación de argumentos, rutas o insumos.
- `2`: Créditos agotados en todas las cuentas del pool.
- `3`: Todas las cuentas requieren reautenticación (`NEEDS_AUTH`).
- `4`: Error de ejecución en Google Flow o herramienta externa (`ffmpeg`).

