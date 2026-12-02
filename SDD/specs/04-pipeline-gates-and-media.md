# Spec 04 — Pipeline por Compuertas (1 a 5) y Procesamiento Multimedia

- **ID:** `SPEC-04`
- **Origen:** Adaptación de `Spec_2.md` (`RF-V03`..`RF-V08`, `RF-A01`..`RF-A07`, `RF-M01`..`RF-M06`)
- **Estado:** Aprobada

---

## 1. Objetivo

Especificar el comportamiento de cada una de las **Compuertas 1 a 5** del pipeline multimedia, garantizando que todas operen sobre el directorio agnóstico configurado (`--work-dir` / `--input-dir` / `--output-dir`) y utilizando Google Flow para la generación visual.

---

## 2. Mapeo Confirmado de Compuertas (1 a 5)

Consolidación aprobada del flujo completo:

| Compuerta | Nombre | Descripción | Motor / Herramienta |
| :--- | :--- | :--- | :--- |
| **Compuerta 1** | Hojas de Referencia | Generación opcional (0 a N) de hojas de personajes, objetos y localizaciones (`16:9`) desde `character_sheets.md`, `object_sheets.md` y `location_sheets.md` | Google Flow (Imagen) |
| **Compuerta 2** | Keyframes de Escena | Generación de keyframes iniciales (`_start.png`) y finales (`_end.png`) en `9:16` (o aspecto configurado) con referencias (0 a N) de Compuerta 1 (`CHAR_XX`, `PROP_XX`, `LOC_XX`) | Google Flow (Imagen + Referencias) |
| **Compuerta 3** | Animación de Video | Generación de clips `.mp4` por escena (`Start-Only` o `Start-to-End`) usando los keyframes de Compuerta 2 | Google Flow (Video / Veo) |
| **Compuerta 4** | Pipeline Sonoro | Música instrumental (Google Flow Music), SFX (con librería reutilizable) y locuciones por escena + medición de duraciones (`scene_durations.json`) | Flow Music / ElevenLabs / edge-tts |
| **Compuerta 5** | Subtítulos y Montaje | Transcripción palabra por palabra (`faster-whisper` -> `.ass`), sincronización de clips/Ken Burns, ducking de audio y render final `_Master.mp4` | `faster-whisper` + `ffmpeg` |

---

## 3. Especificación Detallada por Compuerta

### Compuerta 1 — Hojas de Referencia (`characters`, `props` y `locations`, 0 a N)
- **Entradas:** Archivos opcionales en el directorio de entrada: `character_sheets.md`, `object_sheets.md` y `location_sheets.md` (cualquiera puede tener de 0 a N elementos o no existir).
- **Proceso:**
  - Parsear IDs (`CHAR_XX`, `PROP_XX`, `LOC_XX`) y prompts de generación (limpiando flags `--ar`).
  - Generar imagen en Google Flow (por defecto `16:9`, configurable). Si no hay hojas (0 elementos), la compuerta finaliza sin error.
  - Omitir si el archivo destino ya existe y pesa `> 0` bytes.
- **Salidas:** `<output-dir>/characters/<CHAR_ID>.png`, `<output-dir>/props/<PROP_ID>.png` y `<output-dir>/locations/<LOC_ID>.png`, más índice de rutas para Compuerta 2.

### Compuerta 2 — Keyframes de Escena (`start` y `end`)
- **Entradas:** Definición de escenas (`scene_keyframes_9x16.md` para Shorts o `scene_keyframes_16x9.md` para Long-Form) + imágenes de referencia de Compuerta 1 (0 a N).
- **Proceso:**
  - Por cada escena (`S_XX` o `L_XX`), extraer modo (`1 Keyframe` o `2 Keyframes / Start-to-End`), tier visual (`HERO_VEO` vs `STATIC_25D`), referencias vinculadas (`CHAR_XX`, `PROP_XX`, `LOC_XX`), prompt inicial y prompt final (si aplica).
  - En proyectos Long-Form (`--project-type long` o detección automática), usar `16:9` (`AspectRatio.LANDSCAPE`) automáticamente.
  - Subir/adjuntar referencias existentes en disco a Google Flow y generar `<ID>_start.png`.
  - Crear copia de compatibilidad `<ID>.png` si se requiere fallback Ken Burns 2.5D.
  - Si es `Start-to-End` con `end_prompt`, generar `<ID>_end.png` adjuntando `<ID>_start.png` y las referencias para preservar continuidad visual anti-morphing.
- **Salidas:** `<output-dir>/video/keyframes/<ID>_start.png`, `<ID>_end.png` (cuando aplique) y `<output-dir>/video/<ID>.png`.

### Compuerta 3 — Animación de Escenas (Video)
- **Entradas:** Keyframes de Compuerta 2 + `motion_prompt` por escena.
- **Proceso:**
  - Procesar solo escenas `HERO_VEO` con `motion_prompt` (omitiendo escenas `STATIC_25D` para que Compuerta 5 las anime con Ken Burns 2.5D) y omitir si `<ID>.mp4` ya existe (`> 0` bytes).
  - Localizar `<ID>_start.png` (o fallback `<ID>.png`).
  - Seleccionar modo en Google Flow según `--video-mode` (`fast`, `standard`, `mixed`) y relación `9:16` (Shorts) o `16:9` (Long-Form).
  - Enviar start frame (y end frame si es `Start-to-End`) + `motion_prompt` a Google Flow.
  - Hacer polling hasta completar y descargar `<ID>.mp4`. Si falla, registrar advertencia para que el montaje use Ken Burns 2.5D.
- **Salidas:** `<output-dir>/video/<ID>.mp4`.

### Compuerta 4 — Audio
- **Entradas:** Guion sonoro (`sound_script.md` con tope `<= 1,100` chars en Shorts, o `sound_script_long.md` con tope `<= 8,500` chars y 4 actos musicales en Long-Form).
- **Proceso (heredado de `Spec_2.md`):**
  - Normalización de texto hablado y control de presupuesto de caracteres (`MAX_CREDITS_PER_SHORT` configurable).
  - Locución por escena con pool de keys ElevenLabs / fallback `edge-tts` (con sanitización de etiquetas SSML `<break .../>`), midiendo duración exacta con `ffprobe` -> `scene_durations.json` y concatenando `voiceover_master.mp3`.
  - SFX con caché local, librería compartida configurable (`--sfx-library-dir`) y cascada sobre todas las API keys disponibles de ElevenLabs.
  - Música instrumental generada mediante **Google Flow Music (`https://www.flowmusic.app/`)** con Playwright (eliminando por completo la dependencia de Vertex AI), convertida a MP3 320 kbps (`libmp3lame`) para uniformidad de formato (`music_lyria.mp3` por compatibilidad de montaje).
- **Salidas:** `voiceover_master.mp3`, `scene_durations.json`, `sfx/<S_ID>_sfx.mp3`, `music_lyria.mp3`.

### Compuerta 5 — Subtítulos y Montaje Final
- **Entradas:** Clips `.mp4` / keyframes `.png` de Compuertas 2–3 + pistas de audio y `scene_durations.json` de Compuerta 4.
- **Proceso (heredado de `Spec_2.md`):**
  - Validar `ffmpeg` y `ffprobe`.
  - Generar subtítulos dinámicos `.ass` palabra por palabra con `faster-whisper` (estilo configurable).
  - Sincronizar duración de cada escena (`setpts` para `.mp4`, Ken Burns `zoompan` para `.png` fallback).
  - Mezclar voz + música (con sidechain ducking) + SFX con `adelay`.
  - Renderizar `<ID>_Master.mp4` (`libx264` + `aac`).
- **Salidas:** `<output-dir>/output/<PROYECTO>_Master.mp4` y `subtitles.ass`.

---

## 4. Decisiones Técnicas Confirmadas (`SPEC-04`)

- **Mapeo de Compuertas 1 a 5:** 1 = Hojas de Referencia, 2 = Keyframes, 3 = Video (Google Flow), 4 = Audio (Flow Music / ElevenLabs / edge-tts), 5 = Subtítulos y Montaje (faster-whisper / FFmpeg).
- **Alcance Integral:** El CLI unificado ejecuta tanto las compuertas visuales (1–3) como las de audio y montaje (4–5).
- **Motor Musical:** Toda la música instrumental de la Compuerta 4 se genera mediante **Google Flow Music (`flowmusic.app`)** usando el mismo pool de cuentas y perfiles persistentes, sin dependencias de Vertex AI.
- **Compatibilidad Multi-Proyecto y Trazabilidad:** Los parsers soportan encabezados en viñeta con negrita (`- **Keyframe Inicial Prompt (9:16):**`, `- **Keyframe Final / End Frame Prompt (9:16):**`, `- **Motion Prompt (Veo):**`), bloques citados `> "..."` en `sound_script.md`, diccionario bilingüe completo de `MODULATION_KEYWORDS`, descubrimiento automático de `../sfx_library` y `../../api_keys_pool.json` cuando `--work-dir` apunta a un subdirectorio `assets/<ID>`, progreso en vivo por `stderr` en Compuertas 3 y 5, y registro de `operation_name`, `model_name` y `project_name` en `credits_history.jsonl`.

