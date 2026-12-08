# Spec 01 — Interfaz CLI, Workspace Agnóstico y Orquestación de Compuertas

- **ID:** `SPEC-01`
- **Origen:** Consolidación de `Spec_1.md` (`RF-MGT`) y `Spec_2.md` (`RF-V01`, `RF-A01`, `RF-M01`)
- **Estado:** Aprobada

---

## 1. Objetivo

Definir la interfaz de línea de comandos (CLI), el modelo de directorios agnóstico al proyecto multimedia y la estructura de ejecución por compuertas (1 a 5).

---

## 2. Requerimientos Funcionales

### [RF-CLI-01] Estructura General de Comandos
El CLI debe exponer subcomandos claros agrupados por dominio:
- `run` / `pipeline`: Ejecuta el flujo por compuertas (`--gate 1..5`, `--from-gate`, `--to-gate`, o `all`).
- `image`: Operaciones unitarias de imagen (generar t2i, variar i2i, subir referencia, descargar).
- `video`: Operaciones unitarias de video (t2v, i2v start/end, extender, animar).
- `one-shot`: Ejecución rápida de un prompt único a video/imagen descargado en `--output-dir` (heredado de `RF-MGT-03` de `Spec_1.md`).
- `accounts`: Gestión del pool de cuentas de Google Flow y visualización/reseteo de créditos diarios.
- `doctor` / `validate`: Validación temprana offline de entorno, dependencias, credenciales y directorios.

### [RF-CLI-02] Manejo Agnóstico de Directorios (Sin Rutas Hardcodeadas)
- Ningún comando puede asumir rutas fijas como `./assets/<ID>/...`.
- El CLI debe soportar:
  - `--work-dir <ruta>`: Directorio raíz del proyecto multimedia actual.
  - `--input-dir <ruta>` y `--output-dir <ruta>`: Sobrescriben rutas de entrada y salida de forma independiente.
  - `--config <ruta>` (opcional): Archivo de manifiesto/configuración del proyecto (ej. `project.yaml` o `project.json`) para mapear subcarpetas personalizadas si el usuario no usa la convención estándar.
- Si el usuario solo provee `--work-dir`, el CLI puede resolver una estructura convencional relativa a ese directorio (ej. `prompts/`, `characters/`, `props/`, `keyframes/`, `videos/`, `audio/`, `output/`), manteniendo total configurabilidad.

### [RF-CLI-03] Ejecución Selectiva de Compuertas (1 a 5)
- El CLI debe permitir ejecutar:
  - Una compuerta específica: `--gate 1` (o `--gates 1,2`).
  - Un rango de compuertas: `--from-gate 1 --to-gate 3`.
  - El flujo completo: `--gate all`.
- Debe soportar `--dry-run` para simular la ejecución: listar artefactos pendientes vs cacheados, estimar el consumo total de créditos y verificar si el pool de cuentas actual alcanza para completar las compuertas solicitadas.
- Debe soportar `--force` para ignorar la caché local y regenerar artefactos existentes.
- Debe soportar `--scene` / `--scenes` (lista separada por comas, ej. `--scene S_02,S_03`) en Compuertas 2 y 3 para regenerar selectivamente solo las escenas indicadas (forzando su caché sin afectar el resto).

### [RF-CLI-04] Caché e Idempotencia por Artefacto
- Antes de invocar a Google Flow para generar una imagen o video, el CLI debe verificar si el archivo de salida esperado ya existe y tiene tamaño `> 0` bytes.
- Si existe y no se especificó `--force`, debe omitir la generación y reportar el artefacto como `CACHED`.

### [RF-CLI-05] Validación Temprana Offline y Cruce con `state.json`
- Antes de emitir peticiones remotas:
  - Verificar que `--input-dir` / archivos de entrada existan y sean legibles.
  - Si existe `state.json` en el directorio del proyecto/episodio, cruzar automáticamente los IDs parseados de `character_sheets.md` (excluyendo personajes `NOT_APPLICABLE_VOICE_ONLY` / `CHAR_01`), `object_sheets.md`, `scene_keyframes_9x16.md` (o `scene_keyframes_16x9.md` en Long-Form, donde las escenas `STATIC_25D` no requieren `Motion Prompt`) y `sound_script.md` (o `sound_script_long.md` con tope `<= 8,500` chars) contra `state.json`, etiquetando cualquier discrepancia con `[AGENTE 4]` o `[AGENTE 5]`.
  - Validar extensiones y tipos MIME de imágenes de entrada (PNG, JPEG, WebP).
  - Validar relaciones de aspecto permitidas (`1:1`, `9:16`, `16:9` según soporte del motor).
  - Verificar que exista al menos una cuenta activa en el pool (o informar claramente qué falta).

### [RF-CLI-06] Salida, Logs y Códigos de Retorno
- Salida legible en consola (progreso por compuerta/escena, cuenta activa, créditos restantes).
- Opción `--json` para emitir resultados estructurados integrables en otros scripts.
- Códigos de salida diferenciados:
  - `0`: Éxito total.
  - `1`: Error de validación / argumentos / archivo no encontrado.
  - `2`: Créditos agotados en todas las cuentas del pool.
  - `3`: Error de autenticación en cuentas (`NEEDS_AUTH`).
  - `4`: Error de ejecución en Google Flow o dependencias locales (ej. `ffmpeg`).

---

## 3. Decisiones Técnicas Confirmadas (`SPEC-01`)

- **Lenguaje / Runtime del CLI:** Python utilizando **Typer** (o Click).
- **Formatos de Entrada Agnósticos:** Se soportan los archivos de texto estructurado para el Agente de Flow (`Referencias*.txt`, `Lista_Prompts_Keyframes*.txt`, `Lista_Prompts_Animaciones*.txt`) con prioridad cuando existan en `prompts/`, manteniendo retrocompatibilidad total con los archivos Markdown actuales (`character_sheets.md`, `object_sheets.md`, `location_sheets.md`, `scene_keyframes_9x16.md` / `scene_keyframes_16x9.md`, `sound_script.md` / `sound_script_long.md`), los cuales se traducen automáticamente al formato del Agente de Flow cuando no existan los `.txt`.

