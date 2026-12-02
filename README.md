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
- **Cuenta principal reservada (`--reserved`):** reservada para videos largos (`--project-type long` o `format: long_form`). En Shorts solo se usa si las cuentas alternativas se agotan y el usuario lo aprueba (`--allow-primary` o confirmación interactiva).

```bash
# Registrar cuenta principal Pro reservada para videos largos (1000 créditos el día 27)
veoai accounts add flow_main --email tu_correo@gmail.com --plan pro --reserved --monthly-allowance 1000 --monthly-reset-day 27 --priority 10 --login

# Configurar política sobre una cuenta existente
veoai accounts config flow_main --plan pro --reserved --monthly-allowance 1000 --monthly-reset-day 27 --priority 10

# Registrar una cuenta alternativa (prioridad menor = se consume primero)
veoai accounts add flow_alt1 --email respaldo@gmail.com --plan free --priority 2 --login

# Ver estado, plan, créditos y última sincronización
veoai accounts list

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
| **1** | Hojas de Referencia opcionales (`character_sheets.md`, `object_sheets.md`, `location_sheets.md`; 0 a *n*) | Google Flow (Imagen 2K/1K) |
| **2** | Keyframes de Escena (`_start.png` / `_end.png`) usando las referencias locales | Google Flow (Imagen 2K/1K + Referencias) |
| **3** | Animación de Video (`.mp4`, `Start-Only` / `Start-to-End`, descarga `1080p` mejorada por defecto) | Google Flow (`Veo 3.1 - Lite` / `Omni 1.2 Flash`) |
| **4** | Audio (Música Google Flow Music, SFX, Locución ElevenLabs / `edge-tts`) | Google Flow Music / ElevenLabs / `edge-tts` |
| **5** | Subtítulos `.ass` y Montaje Final (`_Master.mp4`) | `faster-whisper` + `ffmpeg` |

```bash
# Simular ejecución y estimar créditos antes de gastar saldo
veoai run --work-dir /ruta/a/mi_proyecto --gate all --dry-run

# Ejecutar Compuertas 1 a 3 en un Short (protege cuenta principal reservada; crea 1 proyecto nombrado por compuerta)
veoai run --work-dir /ruta/a/mi_proyecto --from-gate 1 --to-gate 3 --resolution 1080p

# Regenerar selectivamente solo escenas puntuales en Compuerta 2 o 3
veoai run --work-dir /ruta/a/mi_proyecto --gate 3 --scene S_02,S_03 --resolution 1080p

# Ejecutar un video largo (habilita cuenta principal reservada automáticamente)
veoai run --work-dir /ruta/a/video_largo --gate all --project-type long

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
```

---

## Códigos de Salida

- `0`: Éxito (incluyendo `--dry-run`).
- `1`: Error de validación de argumentos, rutas o insumos.
- `2`: Créditos agotados en todas las cuentas del pool.
- `3`: Todas las cuentas requieren reautenticación (`NEEDS_AUTH`).
- `4`: Error de ejecución en Google Flow o herramienta externa (`ffmpeg`).

