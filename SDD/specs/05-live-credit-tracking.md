# Spec 05 — Lectura Exacta y Actualización de Créditos por Solicitud

- **ID:** `SPEC-05`
- **Relación:** Extiende [SPEC-03 (Cuentas y Créditos)](./03-accounts-and-credits.md)
- **Estado:** Aprobada

---

## 1. Objetivo

Conocer el **saldo exacto y real de créditos** de cada cuenta directamente desde **Google Flow** (`flow.google.com`) y actualizar ese saldo automáticamente **en cada solicitud** (`image`, `video`, `one-shot`, cada escena de `run` y `accounts sync --live`), eliminando la incertidumbre de los cálculos puramente estimados.

---

## 2. Requerimientos Funcionales (`RF-CRED`)

### [RF-CRED-01] Lectura Exacta del Saldo Real en Google Flow
- Al abrir una sesión sobre una cuenta en `flow.google.com`, el adaptador debe obtener el saldo numérico exacto de créditos directamente desde la plataforma (vía respuesta de red/API interna de Flow y/o selector del menú de cuenta/perfil en la UI).
- Si la lectura es exitosa, debe actualizar de inmediato `credits_remaining` y `last_synced_at` en `accounts_pool.json` (y en `daily_allowance` si la cuenta tiene un plan con tope distinto a 50).

### [RF-CRED-02] Actualización Automática por Cada Solicitud
- Para cada operación individual que consuma créditos (cada imagen en Compuerta 1/2, cada video en Compuerta 3, o comandos `image`/`video`/`one-shot`):
  1. **Antes de generar:** Registrar `credits_before` (saldo real actual).
  2. **Después de completar la descarga:** Esperar/consultar el nuevo saldo real `credits_after` en Google Flow.
  3. **Cálculo real:** Determinar `credits_spent = max(0, credits_before - credits_after)`.
  4. **Persistencia inmediata:** Guardar `credits_remaining = credits_after` y `last_synced_at` en `accounts_pool.json` antes de pasar a la siguiente escena o cuenta.

### [RF-CRED-03] Visibilidad en CLI y Auditoría
- La salida del CLI (tanto en consola como en `--json`) debe reportar por cada solicitud y por resumen de compuerta:
  - `account_id` utilizado
  - `credits_before`
  - `credits_after`
  - `credits_spent`
- El comando `veoai accounts list` debe mostrar el saldo exacto más reciente junto con la fecha/hora de `last_synced_at`.

### [RF-CRED-04] Resiliencia ante Latencia o Ausencia del Indicador
- Si Google Flow no expone o no actualiza el contador inmediatamente tras la generación, el sistema debe aplicar una estrategia definida (reintento breve de lectura vs fallback) sin dejar `credits_after` inconsistente ni perder el seguimiento de la cuenta.

---

## 3. Decisiones Técnicas Confirmadas (`SPEC-05`)

- **Ubicación del Saldo Real y Tipos de Cuenta:** El saldo exacto se lee abriendo el **menú del avatar** del usuario en `flow.google.com` (y cerrándolo con `Escape`). El pool soporta cuentas de distintos planes (`free`, `plus`, `pro`, `ultra`) mediante el campo `plan` en `AccountRecord`, respetando su saldo real sincronizado y su tope configurado.
- **Costo Previo y Actualización por Solicitud:** Antes de pulsar el botón de generar, el adaptador lee el **costo en créditos indicado por Google Flow** para ese prompt/modelo (`expected_cost`). Al completar la descarga, vuelve a consultar el saldo en el avatar; si Flow aún no refrescó el contador visualmente, aplica `credits_before - expected_cost` de forma determinista y lo reconcilia en la siguiente lectura.
- **Historial Persistente de Consumo:** Cada solicitud exitosa registra una línea JSON en `~/.veoai/credits_history.jsonl` (`timestamp`, `account_id`, `plan`, `operation`, `model`, `project`, `output_path`, `credits_before`, `credits_after`, `credits_spent`, `is_regeneration`), expuesto mediante `veoai accounts report` para consultar promedios y totales.

