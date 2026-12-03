# Spec 03 — Gestión Multi-Cuenta y Pool Diario de Créditos (Google Flow)

- **ID:** `SPEC-03`
- **Origen:** Requerimientos del usuario (puntos 5 y 6) + `Spec_1.md` (`RF-SEC`) + patrón de pool de `Spec_2.md` (`RF-A04`)
- **Estado:** Aprobada

---

## 1. Objetivo

Garantizar la continuidad operativa de la generación de imágenes y videos administrando **1 o múltiples cuentas de Google Flow**, controlando su saldo de créditos con **recarga diaria de 50 créditos por cuenta**, y ejecutando **rotación automática (failover)** cuando una cuenta se queda sin saldo o presenta límites de tasa.

---

## 2. Modelo de Datos del Pool de Cuentas

El CLI debe mantener un registro persistente local (ej. `~/.veoai/accounts_pool.json` o ruta configurada vía `VEOAI_ACCOUNTS_PATH`) con la siguiente información por cuenta:
- `account_id`: Alias único legible (ej. `flow_main`, `flow_alt_1`).
- `email`: Correo asociado a la cuenta de Google.
- `plan`: `free` | `plus` | `pro` | `ultra`.
- `reserved_for_long_form`: Booleano que protege la cuenta principal (ej. Pro de 1,000 créditos mensuales) para videos largos (8–10 min), bloqueando su uso en Shorts salvo aprobación explícita.
- `auth_state`: Referencia segura a credenciales/perfil (ej. ruta de perfil de navegador).
- `daily_allowance`: `50` (créditos gratis diarios en cualquier plan).
- `monthly_allowance` / `monthly_reset_day`: Cupo mensual (ej. `1000`) y día del mes de recarga para cuentas de pago (ej. día `27` en Pro, día `9` en Plus).
- `credits_remaining`: Saldo actual conocido.
- `first_used_in_cycle_at`: Timestamp de la primera generación del ciclo diario (inicia el conteo de **24h** para la recarga gratuita).
- `last_monthly_reset_at`: Timestamp de la última recarga mensual aplicada.
- `last_synced_at`: Timestamp ISO-8601 de la última lectura real de saldo desde Google Flow.
- `status`: `ACTIVE` | `EXHAUSTED` | `COOLDOWN` | `NEEDS_AUTH` | `DISABLED`.
- `cooldown_until`: Timestamp hasta el cual la cuenta está en pausa (ej. tras HTTP 429).
- `priority`: Entero para ordenar preferencia de uso (opcional).

---

## 3. Requerimientos Funcionales (`RF-ACC`)

### [RF-ACC-01] Administración CRUD de Cuentas desde CLI
El subcomando `accounts` debe permitir:
- `accounts add`: Registrar una nueva cuenta (asociando alias, email y sesión/perfil).
- `accounts list`: Mostrar tabla con alias, estado, créditos restantes, último reset y último uso.
- `accounts remove` / `accounts disable` / `accounts enable`: Gestionar disponibilidad de cuentas.
- `accounts sync`: Consultar el saldo real en Google Flow para una o todas las cuentas activas y actualizar `credits_remaining`.

### [RF-ACC-02] Ciclos de Recarga (24h Móvil y Mensual por Día de Facturación)
- **Créditos diarios gratuitos (50/día en cualquier plan):** Se recargan **24 horas después de la primera generación del día** (`first_used_in_cycle_at + 24h`), nunca reduciendo un saldo mensual superior en cuentas de pago.
- **Créditos mensuales de pago (`plus`, `pro`, `ultra`):** Se recargan el día configurado del mes (`monthly_reset_day`, ej. día `27` para Pro, día `9` para Plus) restaurando `monthly_allowance` (ej. `1000`).
- Adicionalmente, cuando se consulte la sesión real en Google Flow (avatar), el saldo leído de la plataforma prevalece como fuente de verdad sobre la estimación local.

### [RF-ACC-03] Selección Inteligente, Protección de Cuenta Principal y Reserva
- Antes de ejecutar una operación de imagen o video con costo estimado $C$:
  - Filtrar cuentas con `status == ACTIVE` y `credits_remaining >= C`.
  - **Protección y prioridad de cuenta principal (`reserved_for_long_form`):**
    - En **Shorts** (por defecto), solo se seleccionan cuentas alternativas (`reserved_for_long_form == False`). Solo si **todas** las cuentas alternativas están agotadas y se cuenta con **aprobación explícita** (confirmación interactiva en consola o flag `--allow-primary`), se habilita el uso de la cuenta reservada.
    - En **Videos Largos** (`--project-type long` o formato `long_form` en configuración del proyecto), se priorizan directamente las cuentas reservadas (`reserved_for_long_form == True`, ej. `flow_main`) antes de recurrir a las cuentas alternativas como respaldo.
  - Seleccionar la cuenta siguiendo la política configurada (`drain_first` por defecto).

### [RF-ACC-04] Rotación Automática por Agotamiento de Créditos (Failover)
- Si durante un lote (ej. 10 escenas) la cuenta activa:
  1. Alcanza `credits_remaining < C` antes de la siguiente operación, **o**
  2. Google Flow responde con error de créditos insuficientes / cuota agotada durante la ejecución,
- El sistema debe:
  1. Marcar la cuenta actual como `EXHAUSTED` (`credits_remaining = 0`).
  2. Seleccionar automáticamente la siguiente cuenta `ACTIVE` con saldo suficiente.
  3. Reintentar la operación pendiente con la nueva cuenta **sin interrumpir el pipeline**, subiendo nuevamente desde el disco local las referencias necesarias (`characters/`, `props/`, `video/keyframes/`) para mantener consistencia visual entre cuentas.
- Solo si **ninguna** cuenta del pool tiene créditos suficientes, el CLI debe guardar el progreso (los artefactos ya generados quedan en caché), informar el resumen de créditos faltantes y terminar con código de salida `2`.

### [RF-ACC-05] Manejo de Límites de Tasa (429) y Expiración de Sesión (401 / Login)
- Ante un límite de tasa temporal (`429` o throttling de Flow):
  - Poner la cuenta en `COOLDOWN` temporal (respetando `Retry-After` o backoff exponencial).
  - Si existe otra cuenta `ACTIVE`, rotar temporalmente a ella para no frenar el pipeline; si no, esperar el cooldown y reintentar.
- Ante expiración de sesión (`401` / redirección a login de Google):
  - Intentar refresco automático de sesión si el método de autenticación lo permite.
  - Si requiere intervención humana (ej. 2FA o re-login), marcar la cuenta como `NEEDS_AUTH`, notificar al usuario qué cuenta requiere atención y rotar automáticamente a otra cuenta `ACTIVE` si existe.

### [RF-ACC-06] Auditoría de Consumo Diario
- Registrar un historial ligero de consumo por día y por cuenta (operación, proyecto/directorio destino, créditos consumidos, resultado) para consultar cuántos créditos se han usado hoy en todo el pool.

---

## 4. Decisiones Técnicas Confirmadas (`SPEC-03`)

- **Ventana de Recarga:** Créditos gratuitos diarios (50) se recargan **24 horas después de la primera generación del ciclo**; cuentas `plus`/`pro`/`ultra` recargan además su cupo mensual en su `monthly_reset_day` (ej. día `27` Pro, día `9` Plus).
- **Reserva y Prioridad de Cuenta Principal:** La cuenta principal (`reserved_for_long_form=True`, ej. Pro 1,000 créditos/mes) se reserva y **se prioriza primero** para videos largos (`--project-type long` / `long_form`, usando cuentas alternativas solo como respaldo); en Shorts solo se usa si las cuentas alternativas se agotan y el usuario lo aprueba (prompt interactivo o `--allow-primary`).
- **Control de Saldo y Costos:** Enfoque **híbrido en tiempo real** (detallado en [SPEC-05](./05-live-credit-tracking.md)): lectura del saldo real desde el menú del avatar en `flow.google.com` (`puntos de Google Flow` / `credits`), lectura del costo por prompt antes de generar, soporte multi-plan (`free`, `plus`, `pro`, `ultra`) y registro persistente en `credits_history.jsonl` consultable con `veoai accounts report`.
- **Estrategia de Selección:** **`drain_first`** por defecto (consumir una cuenta hasta agotar sus créditos antes de rotar a la siguiente).
- **Autenticación de Cuentas:** Perfiles persistentes de navegador mediante Playwright (`accounts add` abre el navegador para inicio de sesión manual único y guarda el perfil aislado por cuenta).

