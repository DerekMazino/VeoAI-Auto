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
| **Compuerta 1** | Hojas de Referencia | Generación opcional (0 a N) de hojas de personajes, objetos y localizaciones (`16:9`) vía Agente de Flow desde `Referencias*.txt` (o `.md` traducidos automáticamente) | Google Flow (Agente — Imagen) |
| **Compuerta 2** | Keyframes de Escena | Generación por lotes (máx. 24/mensaje) de keyframes (`_start.png` / `_end.png`) vía Agente de Flow con menciones `@` desde `Lista_Prompts_Keyframes*.txt` (o `.md`) | Google Flow (Agente — Imagen) |
| **Compuerta 3** | Animación de Video | Generación por lotes de clips `.mp4` exclusivamente con **Veo 3.1 - Lite** vía Agente de Flow (`@S_XX_start` / `@S_XX_end`) desde `Lista_Prompts_Animaciones*.txt` (o `.md`), con failover parcial en cuentas alternas | Google Flow (Agente — Veo 3.1 Lite) |
| **Compuerta 4** | Pipeline Sonoro | Música instrumental (Google Flow Music), SFX (con librería reutilizable) y locuciones por escena + medición de duraciones (`scene_durations.json`) | Flow Music / ElevenLabs / edge-tts |
| **Compuerta 5** | Subtítulos y Montaje | Transcripción palabra por palabra (`faster-whisper` -> `.ass`), sincronización de clips/Ken Burns, ducking de audio y render final `_Master.mp4` | `faster-whisper` + `ffmpeg` |

---

## 3. Especificación Detallada por Compuerta

### Compuerta 1 — Hojas de Referencia (`characters`, `props` y `locations`, 0 a N)
- **Entradas:** `prompts/Referencias*.txt` (ej. `Referencias.txt` o `Referencias_SH-080.txt`), o en su defecto los archivos Markdown opcionales `character_sheets.md`, `object_sheets.md` y `location_sheets.md` traducidos al formato del Agente de Flow.
- **Proceso:**
  - Parsear IDs (`CHAR_XX`, `PROP_XX`, `LOC_XX`) y prompts, agrupándolos estrictamente en orden: **1) Personajes (`CHAR_*`) → 2) Objetos (`PROP_*`) → 3) Localizaciones (`LOC_*`)**.
  - Omitir los ítems cuyo archivo destino ya existe (`> 0` bytes) salvo `--force`.
  - Enviar cada grupo pendiente al **Agente de Flow** dentro del proyecto unificado del episodio (costo `0` créditos, una sola cuenta), indicando el nombre exacto de cada asset y confirmando el botón de inicio del Agente.
  - Descargar cada imagen generada localizándola por su nombre en la galería de Flow.
- **Salidas:** `<output-dir>/characters/<CHAR_ID>.png`, `<output-dir>/props/<PROP_ID>.png` y `<output-dir>/locations/<LOC_ID>.png`.

### Compuerta 2 — Keyframes de Escena (`start` y `end`)
- **Entradas:** `prompts/Lista_Prompts_Keyframes*.txt` (o `scene_keyframes_9x16.md` / `scene_keyframes_16x9.md` traducidos al formato del Agente con menciones `@CHAR_XX`, `@PROP_XX`, `@LOC_XX`).
- **Proceso:**
  - Filtrar ítems ya cacheados (salvo `--force` o `--scene`). Si se ejecuta en una cuenta/proyecto donde faltan referencias en Flow, subir primero solo las referencias locales requeridas.
  - Partir automáticamente en bloques de hasta **24 prompts por mensaje** (para videos largos) y enviarlos al **Agente de Flow** dentro del mismo proyecto unificado del episodio, indicando el nombre exacto (`S_01_start`, `S_04_end`, etc.) y las menciones `@` de cada escena.
  - Descargar cada keyframe por su nombre en Flow a `<output-dir>/video/keyframes/<NAME>.png` y crear la copia de compatibilidad `<output-dir>/video/<SCENE_ID>.png` para los `_start.png`.
- **Salidas:** `<output-dir>/video/keyframes/<ID>_start.png`, `<ID>_end.png` (cuando aplique) y `<output-dir>/video/<ID>.png`.

### Compuerta 3 — Animación de Escenas (Video — Veo 3.1 Lite)
- **Entradas:** `prompts/Lista_Prompts_Animaciones*.txt` (o `scene_keyframes_*.md` traducidos al formato del Agente) + keyframes de Compuerta 2.
- **Proceso:**
  - Procesar únicamente escenas pendientes (`HERO_VEO`, omitiendo `STATIC_25D` y clips `.mp4` ya cacheados).
  - Enviar al **Agente de Flow** (en bloques de hasta 24 prompts) el listado de animaciones con referencias `@S_XX_start` / `@S_XX_end`, especificando **exclusivamente el modelo `Veo 3.1 - Lite`** y el nombre exacto de cada video (`S_01_start_video`, `S_04_end_video`, etc.).
  - Descargar cada clip por su nombre y guardarlo como `<output-dir>/video/<SCENE_ID>.mp4`.
  - **Failover parcial por falta de créditos:** Si la cuenta actual agota sus créditos antes de completar todas las escenas, rotar a la siguiente cuenta disponible, crear el proyecto en esa cuenta, subir **únicamente** los keyframes locales de las escenas aún pendientes y enviar al Agente solo el subconjunto de prompts faltantes.
- **Salidas:** `<output-dir>/video/<ID>.mp4`.

### Compuerta 4 — Audio
- **Entradas:** Guion sonoro (`sound_script.md` con tope `<= 1,100` chars en Shorts, o `sound_script_long.md` con tope `<= 8,500` chars y 4 actos musicales en Long-Form).
- **Proceso (heredado de `Spec_2.md`):**
  - Normalización de texto hablado y control de presupuesto de caracteres (`MAX_CREDITS_PER_SHORT` configurable).
  - Locución por escena con pool de keys ElevenLabs / fallback `edge-tts` (con sanitización de etiquetas SSML `<break .../>`), midiendo duración exacta con `ffprobe` -> `scene_durations.json` y concatenando `voiceover_master.mp3`.
  - SFX con caché local, librería compartida configurable (`--sfx-library-dir`) y cascada sobre todas las API keys disponibles de ElevenLabs; si la escena ya cuenta con un `.mp4` de Google Flow que incluye pista de audio nativa (y no se desactivó con `--no-clip-audio`), se omite la generación en ElevenLabs.
  - Música instrumental generada mediante **Google Flow Music (`https://www.flowmusic.app/`)** con Playwright (capturando la línea base de `/song/<UUID>`, interceptando respuestas de red de audio y descargando `https://media.flowmusic.app/clips/<UUID>.m4a`), convertida a MP3 320 kbps (`libmp3lame`) para uniformidad de formato (`music_lyria.mp3` o `music_act_1..4.mp3`).
- **Salidas:** `voiceover_master.mp3`, `scene_durations.json`, `sfx/<S_ID>_sfx.mp3`, `music_lyria.mp3`.

### Compuerta 5 — Subtítulos y Montaje Final
- **Entradas:** Clips `.mp4` / keyframes `.png` de Compuertas 2–3 + pistas de audio y `scene_durations.json` de Compuerta 4.
- **Proceso (heredado de `Spec_2.md` + `montaje_automatico.py`):**
  - Validar `ffmpeg` y `ffprobe`.
  - Transcribir con `faster-whisper` (`--whisper-model small|medium`) aplicando **blindaje ortográfico agnóstico de 3 capas** (alineación fonética determinista contra `sound_script[_long].md` y `state.json`, detección de nombres propios, correcciones genéricas del español y reconstrucción de tiempos si falta el gancho 0–3s).
  - **Política de subtítulos por formato (`--burn-subs` / `--no-burn-subs`):**
    - En **Shorts (`9:16`)**: genera `subtitles.ass` (destaque amarillo palabra por palabra) y los quema en `_Master.mp4` por defecto.
    - En **Videos Largos (`16:9`)**: genera **`subtitles.srt`** (para YouTube Studio) + `subtitles.ass` (`DocDefault`, frases limpias) y exporta `_Master.mp4` **limpio sin subtítulos quemados por defecto**.
  - Sincronizar duración de cada escena: recorte de `4 px` (`HAIRLINE_TRIM_PX = 4`) + `setpts` en clips `.mp4` de Veo, y **4 movimientos Ken Burns 2.5D** (zoom in/out + pan izq/der) con interpolación continua sobre toda la duración (`on/(frames-1)`) y `trim=duration=<target_dur>` tras `zoompan` en escenas `.png`.
  - Soportar `--montage-step all|subtitles|render|thumbnails` para permitir re-renderizar únicamente `_Master.mp4` (`--montage-step render --force`) o generar únicamente las portadas (`--montage-step thumbnails`) sin repetir pasos ya cacheados.
  - Mezclar voz + sonido nativo de clips `.mp4` de Google Flow (`volume=0.30`, `afade` de `0.3s` entrada/salida, `adelay` por escena; activo por defecto, desactivable con `--no-clip-audio`) + música (con sidechain ducking) + SFX externos con `adelay`.
  - Renderizar `<ID>_Master.mp4` (`libx264` + `aac`) y aplicar normalización de sonoridad EBU R128 en 2 pasadas (`-c:v copy`, `-14.00 LUFS / -1.50 dBTP`).
  - **Generación de Portadas / Miniaturas (también disponible como comando independiente `veoai thumbnail`):**
    - Motor principal **HTML/CSS -> PNG vía Playwright** (tipografía condensada `Anton` / `Montserrat`, viñeta direccional, sello superior configurable, placa inclinada y flecha SVG opcional) con **fallback automático a Pillow (PIL)**.
    - **Dos orígenes de imagen base (`--thumbnail-source keyframes|flow`, por defecto `keyframes`):**
      1. `keyframes` (costo \$0): reutiliza los mejores keyframes existentes del episodio (`video/keyframes/`).
      2. `flow` (`0` créditos de imagen): genera imágenes base nuevas en Google Flow a partir de los prompts de `prompts/thumbnail_16x9.md` (o `--bg-prompt` manual), guardándolas en `thumbnails/bg_*.png` con caché antes de componer el texto.
    - **Variantes automáticas por formato:**
      - **Episodios Largos (`16:9`, `1280x720`):** 3 variantes A/B/C (`thumbnails/thumb_A_16x9.png`, `thumb_B_16x9.png`, `thumb_C_16x9.png`) extrayendo textos y prompts desde `prompts/thumbnail_16x9.md` (o `publishing_long.md` / `state.json`).
      - **Shorts (`9:16`, `1080x1920`):** 1 portada (`thumbnails/cover_9x16.png`) leyendo la escena sugerida y el texto overlay desde `publishing/metadata.md` (Sección 6) o `state.json`.
    - **Identidad visual agnóstica:** sello superior (`--tag`), paleta (`--accent`, `--badge-style`), logo opcional (`--logo` o autodetección en carpeta de marca configurada) y defaults configurables vía `thumbnail_config.json` / `veoai_config.json` sin textos ni marca acoplados a un único canal.
- **Salidas:** `<output-dir>/output/<PROYECTO>_Master.mp4`, `subtitles.ass`, `subtitles.srt` (en Videos Largos) y `<output-dir>/thumbnails/` (`cover_9x16.png` o `thumb_{A,B,C}_16x9.png`).

---

## 4. Decisiones Técnicas Confirmadas (`SPEC-04`)

- **Mapeo de Compuertas 1 a 5:** 1 = Hojas de Referencia, 2 = Keyframes, 3 = Video (Google Flow), 4 = Audio (Flow Music / ElevenLabs / edge-tts), 5 = Subtítulos y Montaje (faster-whisper / FFmpeg).
- **Alcance Integral:** El CLI unificado ejecuta tanto las compuertas visuales (1–3) como las de audio y montaje (4–5).
- **Motor Musical:** Toda la música instrumental de la Compuerta 4 se genera mediante **Google Flow Music (`flowmusic.app`)** usando el mismo pool de cuentas y perfiles persistentes, sin dependencias de Vertex AI.
- **Compatibilidad Multi-Proyecto y Trazabilidad:** Los parsers soportan encabezados en viñeta con negrita (`- **Keyframe Inicial Prompt (9:16):**`, `- **Keyframe Final / End Frame Prompt (9:16):**`, `- **Motion Prompt (Veo):**`), bloques citados `> "..."` en `sound_script.md`, diccionario bilingüe completo de `MODULATION_KEYWORDS`, descubrimiento automático de `../sfx_library` y `../../api_keys_pool.json` cuando `--work-dir` apunta a un subdirectorio `assets/<ID>`, progreso en vivo por `stderr` en Compuertas 3 y 5, y registro de `operation_name`, `model_name` y `project_name` en `credits_history.jsonl`.

