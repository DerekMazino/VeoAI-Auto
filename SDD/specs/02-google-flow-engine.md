# Spec 02 — Motor de Generación Visual sobre Google Flow

- **ID:** `SPEC-02`
- **Origen:** Adaptación de `Spec_1.md` (`RF-IMG`, `RF-VID`, `RF-CTL`) y `Spec_2.md` (`RF-V05`..`RF-V08`) hacia **Google Flow**
- **Estado:** Aprobada

---

## 1. Objetivo

Definir las capacidades de generación y manipulación de imágenes y videos que el CLI debe automatizar utilizando **Google Flow** (en lugar de Vertex AI y Meta Vibes v2).

---

## 2. Arquitectura del Adaptador Google Flow

El sistema debe abstraer la comunicación con Google Flow mediante un adaptador (`FlowAdapter`) con contratos bien definidos para:
- Crear o seleccionar un proyecto/escena dentro de Google Flow.
- Subir imágenes de referencia (personajes, objetos, start frame, end frame).
- Disparar generación de imágenes (Text-to-Image / con referencias).
- Disparar generación de video (Text-to-Video, Image-to-Video Start-Only, Start-to-End, Extend).
- Monitorear la finalización de tareas asíncronas y descargar el resultado (PNG/JPEG/MP4) al directorio destino indicado por el usuario.
- Consultar los créditos disponibles de la cuenta activa en Google Flow.

> **Decisión confirmada:** El adaptador `FlowAdapter` se implementará mediante **automatización de navegador con Playwright (Python)** utilizando perfiles persistentes por cuenta.

---

## 3. Requerimientos Funcionales de Imagen (`RF-FLOW-IMG`)

### [RF-FLOW-IMG-01] Generación Text-to-Image (t2i) y con Referencias
- Generar imágenes a partir de un `prompt` textual y una lista opcional de imágenes de referencia (`--ref`, ej. hojas `CHAR_XX` / `PROP_XX`).
- Limpiar automáticamente flags heredados de prompts (como `--ar X:Y`) antes de enviarlos a Google Flow, traduciéndolos al selector nativo de relación de aspecto de Flow.

### [RF-FLOW-IMG-02] Relaciones de Aspecto
- Soportar y validar las relaciones de aspecto admitidas por el flujo: `1:1`, `9:16` y `16:9`.
- Rechazar en cliente cualquier valor no soportado antes de consumir créditos.

### [RF-FLOW-IMG-03] Subida e Ingesta de Imágenes Locales (Consistencia Multi-Cuenta)
- Subir archivos locales (`PNG`, `JPEG`, `WebP`) directamente desde el directorio del proyecto en disco hacia Google Flow para usarlos como:
  - Referencias de consistencia visual (`character_sheets`, `object_sheets`).
  - Fotograma inicial (`Start Frame`) o final (`End Frame`).
- **Invariante Multi-Cuenta:** Ninguna compuerta debe depender de la biblioteca en la nube de una cuenta específica de Google Flow. Cada referencia requerida se resuelve y sube desde la ruta local del proyecto en el equipo, garantizando consistencia visual total al rotar entre cuentas.

### [RF-FLOW-IMG-04] Variación / Edición de Imagen (i2i)
- Permitir generar una nueva imagen tomando una imagen base previa + un prompt de modificación (útil para generar `End Frame` manteniendo consistencia anti-morphing con el `Start Frame`).

### [RF-FLOW-IMG-05] Descarga Local
- Descargar las imágenes generadas en Google Flow directamente a la ruta de salida configurada por el usuario (sin depender de URLs efímeras).

---

## 4. Requerimientos Funcionales de Video (`RF-FLOW-VID`)

### [RF-FLOW-VID-01] Generación Text-to-Video (t2v)
- Generar clips de video a partir de `prompt`, `aspect_ratio` (`16:9`, `9:16`, `1:1`) y variante de modelo/calidad disponible en Google Flow (ej. *Veo Fast* vs *Veo Quality/Standard*).

### [RF-FLOW-VID-02] Anclaje de Fotograma Inicial (Start Frame / Image-to-Video)
- Inyectar una imagen local (ej. `<S_ID>_start.png`) como fotograma inicial obligatorio del video junto con el `motion_prompt`.

### [RF-FLOW-VID-03] Interpolación Start-to-End (Start Frame + End Frame)
- Cuando la escena esté configurada en modo `2 Keyframes` / `Start-to-End`, inyectar tanto el fotograma inicial como el fotograma final en Google Flow para que interpole el movimiento entre ambos.

### [RF-FLOW-VID-04] Extensión de Video (Extend)
- Permitir extender un clip generado previamente en Google Flow (continuación automática o con nuevo prompt directivo).

### [RF-FLOW-VID-05] Selección de Modelo / Modo de Video y Variaciones
- Soportar `--video-mode`:
  - `fast`: Prioriza menor costo de créditos / menor tiempo (ej. Veo Fast).
  - `standard` / `quality`: Prioriza máxima calidad visual.
  - `mixed`: Usa calidad estándar/alta para escenas `Start-to-End` y modo rápido para escenas `Start-Only` (heredado de `Spec_2.md` `RF-V08`).
- Soportar selección de número de variaciones por generación (1 a 4, sujeto a disponibilidad en Google Flow y presupuesto de créditos).

### [RF-FLOW-VID-06] Seguimiento Asíncrono y Descarga
- Hacer polling del estado de generación en Google Flow con intervalos configurables hasta detectar `COMPLETED` o `FAILED`, y descargar el `.mp4` resultante al directorio de salida.
- Si la generación falla tras los reintentos, registrar el error por escena sin abortar el resto del lote (permitiendo fallback en montaje si aplica).

---

## 5. Decisiones Técnicas Confirmadas (`SPEC-02`)

- **Mecanismo de Integración:** Playwright (Python) con perfiles de navegador persistentes por cuenta sobre `https://flow.google.com/`, utilizando **Google Chrome real** (`channel="chrome"` cuando está instalado, configurable vía `VEOAI_BROWSER_CHANNEL`) con `--disable-blink-features=AutomationControlled` e `ignore_default_args=["--enable-automation"]` para compatibilidad con Google Sign-In. Por defecto se ejecuta en segundo plano (`headless=True`) con banderas de bajo consumo (`--mute-audio`, `--no-first-run`, `--disable-background-networking`, `--disable-sync`, `--disable-extensions`), reservando `--headed` para depuración visual o inicio de sesión.
- **Flujo de UI Verificado (`flow.google.com` — Modo Agente de Flow):**
  - **Un solo proyecto por episodio/cuenta (reutilización en C1, C2 y C3):** Compuertas 1, 2 y 3 verifican primero en la portada de Flow si el proyecto `<PROYECTO>` ya existe para abrirlo y trabajar sobre él (evitando duplicados en reintentos de C1 o entre compuertas); solo se crea y renombra `<PROYECTO>` si aún no existe.
  - **Configuración directa desde "Configuración del agente" y aprobación automática:** Con el **Agente de Flow** activo (sin apagarlo), se abre el panel **Configuración del agente** (`settings_2`), se fija **Confirmar antes de generar → `Nunca`** y, dentro de **Valores predeterminados de imagen / vídeo**, se configuran el modelo (`Nano Banana 3` / `Veo 3.1 - Lite`), la relación de aspecto (`9:16` / `16:9`) y `x1` resultado (manteniendo **"Aprobar siempre en el proyecto"** / Opción B como respaldo si aparece confirmación en el chat).
  - **Envío por lotes (máx. 24 prompts por mensaje, `x1`):** Se fija `x1` y se envían bloques estructurados en lenguaje natural (sin encabezados robóticos como `PROMPT FOR FLOW AGENT:`) con instrucciones de relación de aspecto, modelo (`Nano Banana 3` para imágenes, `Veo 3.1 - Lite` para videos) y asignación exacta de nombre (sin extensión) para cada asset. Nunca se recarga la página (`page.reload`) tras configurar el Agente. En videos largos con más de 24 prompts, el lote se divide automáticamente en bloques de hasta 24 elementos.
  - **Orden en Compuerta 1:** Se envían primero personajes (`CHAR_*`), luego objetos (`PROP_*`) y finalmente localizaciones (`LOC_*`), indicando el nombre exacto de cada referencia.
  - **Descarga estricta en alta resolución y emparejamiento exacto (sin miniaturas ni cruces):** El descargador localiza únicamente el `<flow-grid-tile-container>` cuyo `aria-label` exacto coincide con el asset (aceptando `S_0X_start_video` / `S_0X_start` solo en tarjetas de video y guardando siempre como `video/S_0X.mp4`), **nunca** empareja por orden arbitrario, excluye los keyframes subidos mediante `baseline_srcs` y **nunca** guarda miniaturas de vista previa. Descarga imágenes en `2K` (fallback `1K`) y videos en `1080p` en cuentas `pro`/`ultra` (o directo en `720p` en cuentas alternas); si falla la descarga de alta resolución, marca el ítem como `FAILED` indicando exactamente la **cuenta y el proyecto** donde se generó para búsqueda manual.
  - **Rescate de videos ya generados en Flow:** Al abrir un proyecto existente en Compuerta 3 (cuando no es regeneración forzada), antes de enviar prompts al Agente se revisa la grilla del proyecto y se descargan directamente los videos de escenas pendientes que ya existan generados en Flow (evitando regenerar y gastar créditos doble).
  - **Regeneración selectiva limpia en Compuerta 3 (`--scene` / `--force`):** Cuando se regenera un video sobre un proyecto existente en Flow, primero se eliminan en Flow tanto los keyframes antiguos (`S_0X_start`, `S_0X_end`) como el video antiguo (`S_0X_start_video` / `S_0X_start`) de la(s) escena(s) a regenerar, y luego se suben nuevamente los keyframes actualizados desde el disco local antes de animar.
  - **Failover parcial en Compuerta 3:** Si la cuenta actual se queda sin créditos durante la animación, al rotar a una cuenta alterna se abre/crea el proyecto en esa cuenta, se suben **únicamente** los keyframes locales de las escenas faltantes y, cuando aparecen en biblioteca con extensión (`.png`/`.jpg`) sin entidad `@` nativa, se adjuntan automáticamente al compositor mediante el selector multimedia (`+`) indicando su orden exacto en el prompt para que el Agente de Flow ejecute el subconjunto pendiente con **Veo 3.1 - Lite**.
  - **Mecanismos de resiliencia conservados:** Aceptación automática de modales únicos de derechos/bienvenida (`Acepto` / `I agree` / `Entendido`) con reintento de subida si descarta el primer archivo, cierre de backdrops Angular CDK, detección de errores transitorios del Agente (*"Se ha producido un error. Inténtalo de nuevo."*) con recarga automática del navegador (`page.reload()`) + reenvío una vez y failover de cuenta si persiste, además de detección inmediata de errores/actividad inusual (`RATE_LIMIT_PATTERNS`) y reintento automático con cooldown de 120s.
- **Resiliencia de Perfiles Persistentes:** Limpieza automática de `SingletonLock` / `SingletonSocket` / `SingletonCookie` huérfanos en `~/.veoai/profiles/<alias>/` cuando no hay ningún proceso de Chrome activo sobre ese perfil, y cierre ordenado de sesiones ante `SIGINT`/`SIGTERM` o salida del proceso.
- **Alcance de Capacidades:** Centrado en lo soportado nativamente por Google Flow: Text-to-Image, Referencias/i2i, Text-to-Video, Start/End Frame y Extend. Capacidades de `Spec_1.md` no nativas como **Lip-Sync (`RF-CTL-08`)** y **Edición Video-a-Video (`RF-CTL-06`)** quedan fuera de alcance.
- **Configuración por Defecto:** `1` variación (`x1`) por prompt, **Agente de Flow** activo para Compuertas 1–3 con aprobación **"Aprobar siempre en el proyecto"**, **0 créditos estimados** para imágenes (usando una sola cuenta por episodio), **`Nano Banana 3`** para imagen (`2K`, con cambio automático a **`Nano Banana 2.1`** si el Agente reporta límite diario de `Nano Banana 3`) y **exclusivamente `Veo 3.1 - Lite`** para animaciones en Compuerta 3 (`1080p` o mínimo `720p`).

