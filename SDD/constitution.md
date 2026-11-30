# Constitución del Proyecto — VeoAI_Auto (Google Flow CLI)

- **Versión:** 1.0.0
- **Fecha:** 2026-11-24
- **Estado:** Aprobada

---

## 1. Visión y Propósito

**VeoAI_Auto** es una aplicación de línea de comandos (**CLI**) diseñada para automatizar flujos de producción multimedia (generación de imágenes, animación de videos y ejecución por compuertas de calidad/etapas) utilizando **Google Flow** como motor principal de generación visual, reemplazando las integraciones previas con Vertex AI y Meta Vibes.

La herramienta es **completamente agnóstica al proyecto multimedia**: no asume una estructura fija de carpetas ni un formato único de producción (como Shorts), permitiendo cargar insumos y guardar artefactos en cualquier directorio especificado por el usuario.

---

## 2. Principios Rectores (Invariantes)

### P1. Google Flow como Motor Visual Único
- Toda generación, edición y animación de imágenes y videos debe ejecutarse contra **Google Flow** (reemplazando Vertex AI Imagen/Veo y Meta Vibes v2).
- Cualquier capacidad presente en especificaciones anteriores (`Spec_1.md` / `Spec_2.md`) que no exista nativamente en Google Flow debe adaptarse, degradarse con gracia o declararse explícitamente fuera de alcance.

### P2. Agnosticismo de Proyecto y Portabilidad de Rutas
- El CLI nunca debe acoplar su lógica a rutas codificadas como `./assets/<ID>/...` ni a nombres de proyectos específicos (ej. *Último Horizonte*).
- Todo comando debe aceptar rutas explícitas de entrada, salida y/o trabajo (`--work-dir`, `--input-dir`, `--output-dir`, o archivo de manifiesto), operando de forma autocontenida sobre el directorio indicado.

### P3. Interfaz CLI-First y Automatizable
- La interfaz primaria y obligatoria es una **CLI** determinista, apta tanto para ejecución interactiva como para scripts/pipelines desatendidos (códigos de salida estándar, logs estructurados, modo `--json` o silencioso cuando aplique).
- No se requiere interfaz gráfica (GUI) ni servidor web para operar el núcleo de la aplicación.

### P4. Ejecución Modular por Compuertas (1 a 5)
- El flujo de trabajo debe poder ejecutarse de forma **completa** o **por compuerta individual / rango de compuertas** (Compuertas 1 a 5), permitiendo reanudar, auditar y validar cada etapa antes de consumir créditos en la siguiente.
- Cada compuerta debe ser **idempotente mediante caché**: si el artefacto de salida ya existe y es válido (tamaño > 0 bytes y sin marca de error), debe omitirse su regeneración salvo que se indique `--force`.

### P5. Continuidad Operativa Multi-Cuenta y Gestión Diaria de Créditos
- El sistema debe soportar **1 o N cuentas de Google Flow** configuradas en un pool persistente.
- Debe llevar control del saldo de créditos de cada cuenta considerando la **recarga diaria de 50 créditos por cuenta**.
- Si una cuenta agota sus créditos durante una ejecución (o no tiene saldo suficiente para la operación solicitada), el sistema debe **rotar automáticamente** a la siguiente cuenta disponible sin abortar el trabajo mientras existan créditos en el pool.

### P6. Validación Temprana y Resiliencia
- Antes de iniciar operaciones remotas o consumir créditos, el CLI debe validar localmente: existencia de archivos de entrada, formatos soportados, relaciones de aspecto permitidas, disponibilidad de cuentas con saldo suficiente y dependencias externas requeridas.
- Ante errores transitorios (HTTP 429, timeouts de red, bloqueos temporales de sesión), debe aplicar reintentos con retroceso exponencial y/o failover de cuenta.

---

## 3. Restricciones Arquitectónicas y Técnicas

1. **Separación de capas:**
   - **Capa CLI / Orquestador:** Parseo de argumentos, resolución de rutas agnósticas y ejecución de compuertas 1–5.
   - **Capa de Pool de Cuentas y Créditos:** Persistencia de cuentas, estado de créditos diarios (50/día), locks/cooldowns y política de selección/rotación.
   - **Capa Adaptador Google Flow:** Encapsula la interacción con Google Flow (automatización de navegador o cliente de sesión/API interna, según se defina) detrás de una interfaz uniforme.
   - **Capa de Procesamiento Local (opcional según alcance):** Parseo de guiones/prompts, FFmpeg, Whisper/TTS si las compuertas 3–5 incluyen audio y montaje.
2. **Seguridad de Credenciales:**
   - Las sesiones, cookies o perfiles de cuentas de Google Flow deben almacenarse fuera de los directorios de proyectos multimedia (ej. en `~/.veoai/` o ruta configurada por variable de entorno), nunca dentro de carpetas compartidas de assets.
   - Prohibido registrar tokens, cookies o contraseñas en logs o salidas estándar.
3. **Tolerancia a Fallos y Trazabilidad:**
   - Cada operación remota debe registrar qué cuenta se usó, cuántos créditos se consumieron (estimados/reales) y qué artefacto se generó, para permitir auditoría diaria.

---

## 4. Criterios de Calidad y No-Objetivos

### Criterios de Aceptación Globales
- Un usuario puede ejecutar cualquier compuerta (1 a 5) apuntando a un directorio arbitrario sin modificar código.
- Si una cuenta se queda con 0 créditos a mitad de un lote de escenas, la ejecución continúa transparente con la siguiente cuenta disponible.
- Al cambiar de día (tras el reset diario de 50 créditos), las cuentas vuelven a estar habilitadas automáticamente sin intervención manual.

### Fuera de Alcance (Non-Goals iniciales)
- Generación de **imágenes, video o música** vía Vertex AI o Meta Vibes v2 (todo el pipeline visual y musical opera sobre Google Flow / Flow Music).
- Interfaz web/desktop (GUI) para edición manual de video.
- Evasión de CAPTCHAs o mecanismos anti-bot mediante técnicas prohibidas; si una cuenta requiere reautenticación humana o 2FA, debe marcarse como `NEEDS_AUTH` y notificarse al usuario mientras se rota a otra cuenta válida.

