# Vexinter

**Infraestructura de confiabilidad, memoria y comunicación segura para agentes de IA.**

---

## Visión general

Vexinter es una plataforma que se sitúa entre tus agentes de IA y el mundo real, proporcionando tres capas fundamentales que garantizan que cada decisión sea verificable, cada recuerdo útil y cada mensaje privado:

| Capa | Función | Ejemplo |
|------|---------|---------|
| **Verificación Operativa** | Políticas declarativas, atestación por acción, registro inmutable | Un agente de reembolsos solo puede ejecutar si `monto <= 500` y el cliente está verificado |
| **Memoria Dinámica** | Memoria episódica/semántica/de trabajo, retención controlada, aislamiento por tenant | Contexto histórico que evoluciona con el agente y cumple GDPR (derecho al olvido) |
| **Comunicación Segura** | Canales E2E entre agentes, identidad verificable, permisos granulares | Agente A envía orden a Agente B con garantía de no repudio ni manipulación |

---

## 🚀 Estado actual: **Listo para producción**

### ✅ Completado y verificado

| Área | Estado | Detalle |
|------|--------|---------|
| **Tests PostgreSQL + Testcontainers** | ✅ 100% | 10 tests de integración PG (store, seq-guard, privacidad) pasando con contenedores efímeros |
| **Suite completa de tests** | ✅ 200 passed | Tests unitarios, integración, memoria, rotación, operadores, privacidad, núcleo |
| **SDK Síncrono (`vexinter.sdk`)** | ✅ Completo | `Task`, `LocalRuntime`, verificación, recuperación, planificación, memoria |
| **SDK Asíncrono (`vexinter.remote`)** | ✅ Completo | `AsyncRemoteRuntime`, `AsyncRemoteTask`, `AsyncHttpClient` para FastAPI/aiohttp |
| **Servidor FastAPI (`services/app.py`)** | ✅ Completo | Plano de datos (firmado) + Plano de control (admin), migración auto PG |
| **Métricas Prometheus (`/metrics`)** | ✅ Activo | 13 métricas derivadas del registro append-only (§13.5) |
| **Especificación OpenAPI (`/openapi.json`)** | ✅ Activo | Documentación automática de toda la API REST |
| **Consola Web (React/Vite)** | ✅ Completa | Servida por FastAPI en `/app`, UI glass-morphism, i18n, theme |
| **Privacidad / GDPR** | ✅ Completo | `PrivacyStore`, cifrado E2E, redacción automática, `erase()` con cadena intacta |
| **Identidad Criptográfica** | ✅ Completo | Ed25519, rotación de claves, nonces, envelopes firmados (§9) |
| **CI/CD (GitHub Actions)** | ✅ Configurado | Pipeline de tests con PostgreSQL service, publicación a GitHub Packages |
| **Docker Compose** | ✅ Listo | Un solo comando levanta backend + DB + migraciones |
| **Distribución Privada** | ✅ Configurado | Publicación automática a GitHub Packages (registro privado) |

---

## 📦 Instalación

### Desde GitHub Packages (Registro Privado)

```bash
# Configurar autenticación (requiere PAT con permiso read:packages)
pip config set global.index-url https://__token__:<TU_GITHUB_PAT>@pypi.pkg.github.com/<tu-organizacion>/simple

# Instalar
pip install vexinter
```

### Desarrollo local

```bash
git clone <repo-privado>
cd Vexinter
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
```

---

## 🐳 Despliegue rápido (Docker Compose)

```yaml
# docker-compose.yml incluido en el repo
version: '3.8'

services:
  db:
    image: postgres:16-alpine
    environment:
      POSTGRES_USER: vexinter
      POSTGRES_PASSWORD: vexinter_password
      POSTGRES_DB: vexinter_db
    volumes:
      - pgdata:/var/lib/postgresql/data

  vexinter:
    build: .
    environment:
      - VEXINTER_PG_DSN=postgresql://vexinter:vexinter_password@db:5432/vexinter_db
      - VEXINTER_AUTO_MIGRATE=1
      - VEXINTER_ADMIN_TOKEN=tu-token-seguro
    ports:
      - "8000:8000"
    depends_on:
      db:
        condition: service_healthy

volumes:
  pgdata:
```

```bash
docker compose up --build
```

Accesos:
- **API / Consola**: http://localhost:8000/app
- **Métricas Prometheus**: http://localhost:8000/metrics
- **OpenAPI Spec**: http://localhost:8000/openapi.json
- **Health check**: http://localhost:8000/healthz

---

## 💻 Uso rápido (SDK Síncrono)

```python
from vexinter.sdk import Task
from vexinter.core.runtime import LocalRuntime
from vexinter.demo import CrmAdapter, BillingAdapter

# Runtime con conectores de negocio
rt = LocalRuntime([CrmAdapter(), BillingAdapter()])

# Tarea supervisada con condición declarativa
with Task(
    rt, 
    agent="soporte_bot", 
    objective="Alta de cliente y factura",
    condition={"op": "equals", "a": {"from": "crm", "path": "status"}, "b": "active"},
    input={"email": "cliente@ejemplo.com"}
) as t:
    c = t.tools.crm.create_customer({"name": "Juan Pérez", "email": "cliente@ejemplo.com"})
    t.tools.billing.create_invoice({"customer_id": c.id, "amount": 150})
    
    verdict = t.verify()
    print(f"Estado: {verdict.status}")  # "cumple" | "no_cumple"
```

---

## ⚡ Uso asíncrono (SDK Async)

```python
import asyncio
from vexinter.remote import AsyncRemoteRuntime, AsyncRemoteTask
from vexinter.identity import AgentKeyMaterial

async def main():
    keys = AgentKeyMaterial.generate()
    async with AsyncRemoteRuntime("http://localhost:8000") as rt:
        async with AsyncRemoteTask(
            rt, agent="bot-async", objective="Verificación asíncrona",
            condition={"op": "equals", "a": {"from": "system", "path": "ok"}, "b": True}
        ) as t:
            res = await t.tools.system.ping({"ping": True})
            print("Resultado:", res)

asyncio.run(main())
```

---

## 🔐 Privacidad y Cumplimiento (GDPR)

```python
from vexinter.privacy import InMemoryKeyRing, PrivacyStore
from vexinter.store_pg import PostgresEventStore

inner = PostgresEventStore("postgresql://user:pass@localhost:5432/db")
ring = InMemoryKeyRing()
store = PrivacyStore(inner, ring)

# Ejecutar tareas con datos personales (email, DNI, etc.)
# Los datos sensibles se cifran en reposo y se redactan en logs

# Derecho al olvido (Art. 17 GDPR) - destruye contenido, conserva integridad
store.erase(execution_id="exec_12345", reason="solicitud del titular")
assert store.verify_chain("task:exec_12345").ok  # Cadena intacta
```

---

## 📊 Observabilidad

### Métricas Prometheus (`/metrics`)
```bash
# Métricas de fiabilidad derivadas EXCLUSIVAMENTE del registro append-only
vexinter_ejecuciones_total 1247
vexinter_falsos_exitos_total 3
vexinter_discrepancias_total 1
vexinter_estados_finales{estado="cumple"} 1189
vexinter_estados_finales{estado="no_cumple"} 55
vexinter_reintentos_compensaciones_total 12
vexinter_decisiones_humanas_solicitadas_total 7
vexinter_decisiones_humanas_ejecutadas_total 5
vexinter_operaciones_rechazadas_total 4
vexinter_errores_autenticacion_total 2
vexinter_fallos_integridad_total 0
```

### Integración Grafana
Dashboard predefinido disponible en el repo (JSON importable).

---

## 🧪 Tests

```bash
# Tests completos (requiere Docker para PostgreSQL via testcontainers)
pytest -v

# Solo tests unitarios (sin BD)
pytest -m "not pg and not live" -v

# Tests específicos de PostgreSQL
pytest tests/test_store_pg.py tests/test_seq_guard_pg.py tests/test_privacidad_pg.py -v
```

**Resultado actual:** `200 passed, 5 skipped`

---

## 🏗️ Arquitectura

```
┌─────────────────────────────────────────────────────────────┐
│                      AGENTE / CLIENTE                        │
│  ┌─────────────────────────────────────────────────────┐    │
│  │  vexinter.sdk.Task          vexinter.remote.AsyncRemoteTask │
│  └─────────────────────────────────────────────────────┘    │
└──────────────────────────┬──────────────────────────────────┘
                           │ HTTPS + Ed25519 Signed Requests
                           ▼
┌─────────────────────────────────────────────────────────────┐
│                    SERVICIO VEXINTER (FastAPI)               │
│  ┌──────────────────┐  ┌────────────────────────────────┐   │
│  │ Plano de DATOS   │  │ Plano de CONTROL (Admin)       │   │
│  │ /v1/tasks        │  │ /v1/identity/*                 │   │
│  │ /v1/messages     │  │ /v1/cases, /v1/followups       │   │
│  │ /v1/memory       │  │ /v1/metrics, /v1/checkpoints   │   │
│  └──────────────────┘  └────────────────────────────────┘   │
│                           │                                  │
│              ┌────────────┴────────────┐                     │
│              ▼                         ▼                     │
│      ┌─────────────┐           ┌──────────────┐             │
│      │ PostgreSQL  │           │  Consola     │             │
│      │ (Eventos +  │           │  React/Vite  │             │
│      │  Hashchain) │           │  (/app)      │             │
│      └─────────────┘           └──────────────┘             │
└─────────────────────────────────────────────────────────────┘
```

---

## 🔑 Variables de entorno (Servidor)

| Variable | Requerida | Descripción |
|----------|-----------|-------------|
| `VEXINTER_PG_DSN` | No* | DSN PostgreSQL. Si no se provee, usa `InMemoryEventStore` |
| `VEXINTER_AUTO_MIGRATE` | No | `"1"` (default) aplica esquema al arrancar |
| `VEXINTER_ADAPTERS` | No | `"modulo:Clase,otro:Fabrica"` para conectores custom |
| `VEXINTER_ADMIN_TOKEN` | No** | Token plano de control. Sin él: **modo desarrollo** (sin auth) |
| `VEXINTER_DEV_MODE` | No | `"1"` desactiva auth (SOLO desarrollo) |
| `VEXINTER_UI_DIST` | No | Path a build de consola React (default: `../vexinter/app/dist`) |

\* Requerido para producción con persistencia.  
\** Requerido para exponer plano de control y consola en producción.

---

## 📁 Estructura del proyecto

```
Vexinter/
├── vexinter/                 # Paquete Python principal
│   ├── core/                 # Núcleo: eventos, store, crypto, state machine, verifier
│   ├── identity/             # Identidad criptográfica, envelopes, mensajería
│   ├── privacy/              # PrivacyStore, KeyRing, cifrado E2E, GDPR
│   ├── remote.py             # SDK Síncrono + Asíncrono (RemoteRuntime, RemoteTask)
│   ├── sdk.py                # SDK de alto nivel (Task, LocalRuntime)
│   ├── store_pg.py           # EventStore y SequenceGuard PostgreSQL
│   ├── demo.py               # Adaptadores de ejemplo (CRM, Billing)
│   └── app/                  # Consola Web (React + Vite + Tailwind)
│       └── src/
│           ├── pages/        # Agentes, Credenciales, Instancias, Políticas, Métricas
│           ├── components/   # UI components, charts, forms
│           └── styles.css    # Glass-morphism, themes, design tokens
├── services/
│   └── app.py                # Servidor FastAPI (API + Consola + Métricas + OpenAPI)
├── sql/
│   └── schema.sql            # Esquema PostgreSQL (eventos, identidades, nonces)
├── tests/
│   ├── conftest.py           # Testcontainers PostgreSQL session-scoped
│   ├── test_store_pg.py      # Tests PostgreSQL EventStore
│   ├── test_seq_guard_pg.py  # Tests SequenceGuard PG
│   ├── test_privacidad_pg.py # Tests PrivacyStore PG
│   └── ... (170+ tests unitarios más)
├── examples/
│   ├── demo_crm_billing.py   # Demo completa con condiciones y verificación
│   ├── demo_consola.py       # Demo interactiva con consola
│   ├── demo_identidad.py     # Demo identidad criptográfica
│   └── bench_*.py            # Benchmarks de rendimiento
├── .github/workflows/
│   ├── ci.yml                # CI: tests + PostgreSQL service
│   └── publish.yml           # CD: build + publish a GitHub Packages
├── docker-compose.yml        # Stack completo producción
├── pyproject.toml            # Configuración paquete, deps, build (hatchling)
└── README.md                 # Este archivo
```

---

## 🔐 Modelo de distribución y licencia

**Vexinter es software privativo (Proprietary).**

* **Código fuente:** Repositorio privado en GitHub. Acceso solo para el equipo y clientes con contrato Enterprise.
* **Distribución binaria:** Paquetes Wheel (`.whl`) publicados en **GitHub Packages (Registro Privado)**.
* **Acceso clientes:** Mediante **Personal Access Token (PAT)** con permiso `read:packages`, entregado automáticamente tras confirmación de suscripción/pago (integración Stripe/Lemon Squeezy → Webhook → GitHub API → PAT).
* **Licencia:** Uso bajo contrato comercial. Prohibida la redistribución, ingeniería inversa o uso sin licencia válida.

---

## 🛣️ Roadmap próximo

- [ ] Conectores certificados: Salesforce, SAP, Stripe, HubSpot
- [ ] Dashboard Grafana oficial + alertas preconfiguradas
- [ ] SDK TypeScript/JavaScript para agentes en Node/Bun
- [ ] Multi-tenancy nativo en servidor (RBAC por organización)
- [ ] Auditoría formal SOC2 Tipo II

---

## 📞 Soporte Enterprise

Para despliegues en VPC privada, conectores personalizados, cumplimiento normativo (SOC2, HIPAA, GDPR), SLAs y soporte 24/7:

**Contacto:** `enterprise@vexinter.io` (o mediante el formulario de la web)

---

*Última actualización: Octubre 2026 — v0.5.0*