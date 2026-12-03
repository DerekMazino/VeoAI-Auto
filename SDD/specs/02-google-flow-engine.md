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
- **Flujo de UI Verificado (`flow.google.com`):** Creación y renombrado automático de **1 proyecto asociativo por compuerta sin borrado** (`<PROYECTO> - C1 Hojas`, `<PROYECTO> - C2 Keyframes`, `<PROYECTO> - C3 Videos` vía `Más opciones del proyecto → Cambiar nombre`); en Compuerta 2 (Imágenes) todas las referencias (`CHAR_XX`, `PROP_XX`, `LOC_XX`, `_start.png`) se buscan por nombre exacto en `Buscar recursos` dentro del modal antes de subirlas (evitando duplicados y asegurando la referencia exacta), mientras en Compuerta 3 (Video) se soporta además colección por escena y selección en `Vídeo → Fotogramas`; desactivación automática del modo **Agente de Flow** (`button[aria-label*='Agente de Flow'][aria-pressed='true']`), aceptación automática de modales únicos de derechos/bienvenida (`Acepto` / `I agree` / `Entendido`) y cierre de backdrops Angular CDK, carga de imágenes/referencias vía `button.add-menu-trigger` → `Subir archivo multimedia` / `Upload media` → espera de subida → `Añadir a petición` / `Add to prompt`, ingreso de prompt en `div[role='textbox'][contenteditable='true']`, configuración acotada a `.cdk-overlay-container` de tipo (`Imagen`/`Vídeo`), selección exclusiva de modelos vigentes (`--model`: imagen `Nano Banana 2.1`, `Nano Banana 2 Lite`, `Nano Banana Pro`; video `Veo 3.1 - Lite`, `Omni 1.2 Flash`; excluyendo modelos con aviso de remoción como `Omni 1.1 Flash`, `Veo 3.1 - Fast` y `Veo 3.1 - Quality`), relación de aspecto y variaciones (`x1`..`x4`), envío con `arrow_forward`, detección inmediata de errores/actividad inusual (`RATE_LIMIT_PATTERNS`) y reintento automático de errores transitorios (`Reintentar` / `Retry`, ignorando tarjetas antiguas del historial) con failover temporal (`cooldown` de 120s) hacia la siguiente cuenta disponible, descarga de imágenes en cascada de alta resolución (`more_vert` → `Descargar` → `2K` con espera de 35s → respaldo automático `1K Tamaño original` de 25s, evitando miniaturas `286×512`) y descarga de videos por *hover* sobre tarjetas `play_circle` (`--resolution 1080p|720p|4k`, usando `1080p Resolución mejorada` por defecto con respaldo automático a `720p Tamaño original`).
- **Resiliencia de Perfiles Persistentes:** Limpieza automática de `SingletonLock` / `SingletonSocket` / `SingletonCookie` huérfanos en `~/.veoai/profiles/<alias>/` cuando no hay ningún proceso de Chrome activo sobre ese perfil, y cierre ordenado de sesiones ante `SIGINT`/`SIGTERM` o salida del proceso.
- **Alcance de Capacidades:** Centrado en lo soportado nativamente por Google Flow: Text-to-Image, Referencias/i2i, Text-to-Video, Start/End Frame y Extend. Capacidades de `Spec_1.md` no nativas como **Lip-Sync (`RF-CTL-08`)** y **Edición Video-a-Video (`RF-CTL-06`)** quedan fuera de alcance.
- **Configuración por Defecto:** `1` variación por prompt (optimizado para el límite de 50 créditos diarios), `Nano Banana 2.1` para imagen, y `Veo 3.1 - Lite` en modo `Vídeo → Fotogramas` (`Inicio` / `Fin` con búsqueda por nombre en el modal de encuadre) para todas las escenas por defecto (`Omni 1.2 Flash` disponible vía `--model`).

