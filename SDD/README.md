# SDD — VeoAI_Auto (Google Flow CLI)

Este directorio contiene la documentación de **Spec-Driven Development (SDD)** para el proyecto **VeoAI_Auto**, una herramienta CLI agnóstica al proyecto multimedia orientada a automatizar la generación de imágenes y videos mediante **Google Flow**, con gestión multi-cuenta y control diario de créditos.

## Estructura del directorio

- [constitution.md](./constitution.md) — Constitución del proyecto: principios rectores, restricciones arquitectónicas, alcance, seguridad y gobernanza.
- [specs/01-cli-and-workspace.md](./specs/01-cli-and-workspace.md) — Interfaz CLI, manejo agnóstico de directorios/proyectos y orquestación por compuertas (1 a 5).
- [specs/02-google-flow-engine.md](./specs/02-google-flow-engine.md) — Motor de generación de imágenes, video y control temporal sobre Google Flow.
- [specs/03-accounts-and-credits.md](./specs/03-accounts-and-credits.md) — Gestión de pool de cuentas de Google Flow, recarga diaria de 50 créditos, rotación automática y resiliencia.
- [specs/04-pipeline-gates-and-media.md](./specs/04-pipeline-gates-and-media.md) — Especificación detallada de las Compuertas 1 a 5, parseo de insumos y etapas de audio/montaje.
- [specs/05-live-credit-tracking.md](./specs/05-live-credit-tracking.md) — Especificación de lectura exacta y actualización de créditos por solicitud.
- [design/architecture.md](./design/architecture.md) — Diseño técnico: stack Python, estructura de paquetes, resolución agnóstica de rutas y códigos de salida.
- [design/google-flow-and-accounts.md](./design/google-flow-and-accounts.md) — Diseño técnico del adaptador Playwright para Google Flow y el pool multi-cuenta (`00:00 UTC`, `drain_first`, failover).
- [design/gates-and-dependencies.md](./design/gates-and-dependencies.md) — Diseño técnico de las Compuertas 1 a 5, parsers Markdown y roadmap de implementación.

## Estado de las especificaciones

Las especificaciones y la constitución están **aprobadas** (v1.0.0), consolidando los requerimientos de `Spec_1.md` y `Spec_2.md` junto con todas las decisiones técnicas confirmadas para iniciar la implementación.

