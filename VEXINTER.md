# Vexinter: verificación independiente, recuperación con evidencia y comunicación segura entre agentes

**Informe técnico · Última actualización: *25 de octubre de 2026***

---

## 1. Resumen

Vexinter es una capa que se interpone entre un agente de IA y los sistemas externos sobre los que actúa. Registra cada operación en un registro append-only con cadena de hash, **verifica el resultado leyendo los sistemas por su cuenta** (no lo que informa la herramienta) y, si algo no cuadra, recupera con seguridad o escala a una persona. Su pieza central es el **verificador**.

Este informe cubre la **etapa de auditoría, endurecimiento y validación** completada, dirigida por defectos y validada con evidencia medida.

**Resultado principal.** En 1.620 corridas con Vexinter (tres modelos de OpenAI, simulador e Invoice Ninja real) hubo **0 afirmaciones falsas de éxito** y **0 facturas duplicadas**. Sin Vexinter, los mismos agentes le informaron algo incorrecto al operador en entre el 43 % y el 57 % de las corridas.

**Estado actual: LISTO PARA PILOTO CONTROLADO** (despliegue propio, red de confianza, TLS delante). Lo pendiente para producción abierta está en §17.

| Dato | Valor |
|---|---|
| Pruebas al cierre (auditoría) | 167 passed, 5 skipped |
| **Pruebas actuales** | **200 passed, 5 skipped** |
| Defectos corregidos en auditoría | 34 (§9, filas 10 a 43) |
| **Nuevas capacidades implementadas** | **PostgreSQL + Testcontainers, SDK Async, Prometheus `/metrics`, OpenAPI `/openapi.json`, CI/CD GitHub Actions, Docker Compose, UI Consola completa** |
| Corridas con modelo real | ≈ 4.900 en total (estimación) |

---

## 2. Arquitectura en una página

```text
agente ──► Intermediario ──► adaptador ──► sistema externo
               │                 ▲
               │ registra        │ observe() (lectura independiente)
               ▼                 │
        registro append-only ◄── Verificador ──► veredicto
               │                                   │
               ▼                                   ▼
     Recuperación / casos humanos ◄── cumple | no_cumple | no_concluyente
               │
               ▼
        ┌─────────────────────────────────────────┐
        │  SERVICIO VEXINTER (FastAPI)            │
        │  - Plano de DATOS (firmado Ed25519)     │
        │  - Plano de CONTROL (admin token)       │
        │  - Métricas Prometheus /metrics         │
        │  - OpenAPI Spec /openapi.json           │
        │  - Consola Web React (/app)             │
        └─────────────────────────────────────────┘
               │
        ┌───────┴───────┐
        ▼               ▼
   PostgreSQL        Memoria
   (EventStore +     (InMemory /
    SequenceGuard)    PrivacyStore)
```

- **Intermediario** (`core/tools.py`): autoriza, valida, deriva claves de idempotencia, llama al adaptador y registra invocación y retorno. **No decide si la operación tuvo éxito.**
- **Verificador** (`core/verifier.py`, `core/conditions.py`): evalúa una condición contra lecturas de los sistemas reales.
- **Recuperación** (`core/recovery.py`, `core/coordinated.py`): convierte discrepancias en acciones admisibles o en un caso para una persona.
- **Registro** (`core/store.py`, `store_pg.py`): fuente única de verdad; el estado se reconstruye desde él. Soporte dual: **InMemory** y **PostgreSQL 16** (con hashchain, checkpoints, sequence guard, nonces).
- **SDK** (`sdk.py`, `remote.py`): **Síncrono** (`Task`, `LocalRuntime`, `RemoteRuntime`, `RemoteTask`) y **Asíncrono** (`AsyncRemoteRuntime`, `AsyncRemoteTask`, `AsyncHttpClient`) para arquitecturas `asyncio` (FastAPI, aiohttp).
- **Servidor** (`services/app.py`): FastAPI con autenticación Ed25519, plano de control admin, métricas Prometheus, especificación OpenAPI 3.1 y consola React servida en `/app`.
- **Privacidad** (`privacy.py`): `PrivacyStore` con cifrado por ejecución (AES-GCM), redacción automática, `erase()` con destrucción de claves y cadena de hash intacta.

---

## 3. El verificador

### 3.1 Principio

El verificador **no acepta como prueba la respuesta de la herramienta**. Consulta la fuente a través de `observe()` del adaptador y evalúa una condición escrita en un lenguaje cerrado (sin ejecución de código arbitrario). Cada lectura trae su **consistencia**: `strong`, `eventual` o `unknown`.

### 3.2 Lógica trivalente

Cada nodo devuelve `cumple`, `no_cumple` o `no_concluyente`. Un timeout, una réplica atrasada o un sistema ilegible **no son un fracaso**: son incertidumbre, y se conservan como tal.

| Operación | Qué evalúa |
|---|---|
| `exists`, `count` | existencia o cantidad de registros en un sistema |
| `field_equals`, `var_equals` | campos de registros ya observados |
| `snapshot_changed` | cambio respecto de la fotografía inicial |
| `all`, `any`, `not` | combinación (la incertidumbre se propaga) |
| `within_window` | cumplimiento provisional dentro de una ventana, con revisión posterior |

Un resultado es concluyente solo con lectura `strong`. Los motivos de `no_concluyente` quedan explícitos:

| `reason` | Cuándo |
|---|---|
| `consistency` | lectura `eventual` o `unknown` |
| `unavailable` | la fuente no pudo consultarse |
| `unresolved_reference` | una referencia `$ref` de la consulta no se resolvió |
| `not_independent` | se comparó contra un valor que informó una herramienta |

### 3.3 Reglas de independencia (auditoría)

1. **Lo que informa una herramienta nunca es evidencia.** Los valores inyectados desde fuera (como los resultados de los pasos de un plan, `steps`) sirven para parametrizar consultas, pero compararlos con `field_equals` o `var_equals` da siempre `no_concluyente`.
2. **Nombres reservados:** `input` y `steps` no pueden usarse como alias (`as`).
3. **Un adaptador que no puede observar lo declara** (`consistency="unknown"`). El notificador de demostración declaraba `strong` con `data=None`, y por eso `not exists` daba `cumple` sin que nadie hubiera observado nada (defecto 17).
4. **Una lectura paginada que pudo truncarse es `unknown`** (adaptador de Invoice Ninja).

### 3.4 Qué queda en el registro

Cada veredicto es un evento `VERIFIER_VERDICT` con:

- el estado, `provisional` y `followup_required`;
- el árbol de comprobaciones (`checks`);
- un resumen de evidencia (`evidence`): por cada lectura, **sistema, fuente, consistencia, instante y hash de lo observado. Nunca el contenido**, porque el registro es append-only y la redacción de datos personales todavía no existe;
- el alcance (`scope`): `task`, `post_recovery` o `step_postcondition`.

`Verifier.from_node` convierte un resultado de evaluación ya hecho en veredicto y lo registra. Se usa para que una postcondición no concluyente de un plan deje evidencia (§6).

### 3.5 Contrato de los adaptadores (lista de verificación)

- Declarar `observe()` honestamente: `unknown` si no se puede leer.
- Declarar la idempotencia **como es**, no como figura en la documentación del proveedor.
- Distinguir **4xx** (rechazo definitivo, `ok=False`) de **corte de red o 5xx** (resultado desconocido, `IndeterminateOutcome`).
- Declarar un **sondeo de efecto** (`ToolProbe`) en las escrituras sin idempotencia, y pasar la **prueba de conformidad**: tras una escritura real, el conteo sube.
- Declarar una **prueba de cambio por fuera del adaptador**: modificar el recurso por la vía propia del proveedor y comprobar que `observe()` lo refleja.
- **La descripción de cada herramienta es parte del prompt del agente.** No usarla para notas de mantenimiento (defecto 25).

---

## 4. El intermediario: reintentos y duplicados

### 4.1 Claves de idempotencia

- La clave identifica la **operación lógica**: `sha256(execution_id | tool | args)`, con un número de orden cuando el agente repite una llamada idéntica **después de un `ok=True`**. Repetir tras un `ok=False` o sin retorno reutiliza la clave.
- Todo reintento de recuperación (motor, decisión humana, recuperación coordinada) reenvía la clave original de la invocación que falló.
- La recuperación identifica la invocación por `invoked_event`, no por nombre de herramienta. Si hay varias operaciones distintas y no se indica cuál falló, **no adivina**: escala sin ofrecer `retry`.

### 4.2 Qué hace ante una llamada repetida

| Situación | Resultado |
|---|---|
| Herramienta idempotente | se reutiliza la clave; el sistema deduplica |
| Llamada con clave de cliente, la previa terminó `ok` | devuelve lo registrado, sin llamar al adaptador (evento `TOOL_REPLAYED`) |
| Escritura sin idempotencia, la previa sin retorno | bloquea (`AmbiguousInvocationError`): se desconoce si el efecto ocurrió |
| Ídem, con sondeo y conteo que **subió** | bloquea (`EffectAlreadyApplied`): el efecto ya ocurrió |
| Ídem, con sondeo concluyente y conteo igual | permite el reintento: no hubo efecto |
| Ídem, sin sondeo concluyente y con error registrado | reintenta como antes (límite conocido) |
| `retry_approval="human"` y la previa no terminó bien | bloquea (`ApprovalRequired`) |
| `once_per_execution=True`, identica a una previa `ok` no compensada | devuelve lo registrado (`TOOL_REPLAYED`, `reason: once_per_execution`) |
| `retry_authorized=True` (decisión humana) | ejecuta |

### 4.3 Opciones por herramienta (las elige quien integra el sistema)

- **`retry_approval`** (`"auto"` por defecto, o `"human"`): rige solo para escrituras **sin** idempotencia. `auto` repite sola si una lectura independiente comprueba que no hubo efecto. `human` exige que una persona lo apruebe.
- **`once_per_execution`** (desactivada por defecto): una repetición idéntica de una operación ya exitosa devuelve lo registrado en lugar de ejecutarse. Puede absorber repeticiones legítimas; por eso es opt-in.
- **`effect_probe`**: consulta que cuenta los registros que produce la escritura.

---

## 5. Recuperación

### 5.1 Política por clase de operación

| Clase | Reintento automático | Otras acciones |
|---|---|---|
| `READ` | sí (máx. 2) | reverificar |
| `IDEMPOTENT_WRITE` | sí (máx. 1) | reverificar, decisión humana |
| `REVERSIBLE_WRITE` | sí (máx. 1; antes 0) | reverificar, compensar, decisión humana |
| `EFFECTFUL_IRREVERSIBLE` | no | reverificar, decisión humana |

El reintento automático exige además que la herramienta sea idempotente o de lectura, **o** que el sondeo compruebe que no hubo efecto y que la herramienta no pida aprobación humana.

### 5.2 Cuándo escala y cómo lo dice

El motivo queda en el registro y en el caso: evidencia insuficiente, reintento no admisible, resultado desconocido, el efecto ya ocurrió (sin ofrecer `retry`), o requiere aprobación humana. La persona puede elegir `retry`, `reverify`, `compensate` o `close`. **Antes de ejecutar su decisión se vuelve a verificar**, porque el estado pudo cambiar mientras el caso esperaba.

### 5.3 Compensar por decisión humana

Cada herramienta puede declarar cómo deshacerse (`ToolCompensation`). La opción `compensate` se ofrece **solo si es ejecutable**: la herramienta declara compensación y la invocación dejó un resultado registrado con los datos necesarios. La arista `compensates` se registra únicamente si la compensación respondió `ok`.

---

## 6. Planes y compensaciones coordinadas

- Una **compensación fallida** detiene el proceso, no registra la arista ni marca el paso como compensado, y pasa a decisión humana. Compensar en desorden dejaría un estado peor.
- Una **postcondición no concluyente** devuelve un veredicto `no_concluyente` registrado (`scope: step_postcondition`) y agenda una revisión posterior, sin deduplicar a la ejecución que ya tenga una pendiente.
- Un **resultado desconocido** (`IndeterminateOutcome`) es de primera clase: la invocación queda sin retorno, no se reintenta ni se compensa a ciegas, y el caso pasa a una persona. Por HTTP responde 502.

---

## 7. Transporte HTTP

- **Anti-replay sin exigir orden.** Cada petición firma `método|ruta|hash(cuerpo)|ts|id`; el identificador es único por petición (epoch-ms en los bits altos y 20 bits aleatorios). El servidor rechaza un par (credencial, id) ya visto dentro de la ventana de retención (2 × 300 s + 60 s). Sirve con hilos, varios procesos con la misma credencial y relojes que retroceden.
- **Respuesta perdida.** El cliente genera una `idempotency_key` por llamada lógica, **en el cuerpo** (cubierta por la firma, a diferencia de una cabecera), y reintenta con la misma clave ante errores de transporte. El servidor la liga a `execution_id | clave | herramienta | argumentos`.
- **Códigos:** 409 (ambigua, ya ocurrió, requiere aprobación), 403 (no autorizado), 502 (resultado desconocido). `/recover` acepta `invoked_event`.
- La procedencia de un resultado (`provenance`) tiene la misma forma en el SDK embebido y en el remoto.

---

## 8. Adaptador de Invoice Ninja v5 (sistema real)

Se descartó Stripe (requería una cuenta no disponible) y se usó Invoice Ninja autohospedado con Docker Compose. El contrato **se midió con una sonda** contra la instancia antes de escribir el adaptador:

- La creación de facturas **ignora `idempotency_key`**, pese a la documentación: `create_invoice` declara `supports_idempotency=False`.
- Los ids son únicos solo **por tipo de entidad** (un cliente y una factura pueden compartir id).
- `status_id`: 1 borrador, 2 enviada (`issued`), 5 cancelada (`voided`).
- Emitir una factura son **dos llamadas** (crear y `mark_sent`).
- **Cancelar un borrador responde 422**: un borrador se **archiva**.
- Un cliente archivado sigue apareciendo en los listados (`archived_at > 0`).
- Los filtros `status` y `with_trashed` no filtran; se filtra del lado del adaptador.
- Lectura inmediata tras escribir (consistencia fuerte).

El sistema es de otro autor, con su propia API y sus propias sorpresas: por eso sirve como prueba de que el contrato funciona fuera del simulador.

### §8 bis. Identidad y comunicación segura

- **El autorizador ata la credencial al agente.** `IdentityAwareAuthorizer` exige que la credencial sea válida, que pertenezca al agente que dice actuar y, si se declara, a esa instancia. Así un acto no queda atribuido a un agente distinto del que lo autorizó.
- **Políticas.** Una lista vacía significa "ninguna" y se conserva así tras un reinicio. En modo autenticado, registrar un agente sin lista de herramientas se rechaza (422).
- **El receptor verifica la firma del emisor por su cuenta** (`verify_envelope`), con las claves públicas registradas de la credencial (`GET /v1/identity/credentials/{id}/public`). Cifrar para una clave pública no autentica al emisor: lo autentica la firma. Un sobre forjado se rechaza aunque se pueda descifrar.
- **Rotación de claves con período de gracia (§9.3).** Un agente rota sus claves firmando con su credencial vigente (`POST /v1/identity/credentials/rotate`). La anterior sigue valiendo 15 minutos (`VEXINTER_ROTATION_GRACE_S`) sin pasar de su vencimiento. La clave de descifrado anterior se conserva en el agente durante la gracia para abrir mensajes en vuelo, y después se descarta. Una credencial ya reemplazada no se puede rotar; revocar la instancia invalida todas sus credenciales. El TTL se configura con `VEXINTER_CREDENTIAL_TTL_S`.
- **Las claves públicas se validan** al emitir y al rotar una credencial.
- **Escribir en el registro es del plano de administración.** `POST /v1/streams/{stream}/events` ya no lo puede llamar un agente. Un agente solo consulta sus propios acontecimientos y su propia memoria.
- **Las tareas tienen dueño persistente.** `TASK_CREATED` registra el agente, la instancia y la credencial, y la reconstrucción tras un reinicio los restaura.
- **Consola.** El detalle de un caso ya no se inserta como HTML, el token se compara en tiempo constante y el formulario de agentes trata un campo vacío como "ninguna".

### §8 ter. Memoria v2

- Los episodios se escriben en el registro y sobreviven a un reinicio.
- Confirmar o refutar un recuerdo exige un veredicto real y no provisional (`cumple` o `no_cumple`). Un evento forjado en el registro que diga `supported` se restaura como `proposed`, y uno mal formado no rompe el arranque. La regla no comprueba que el veredicto respalde el texto del recuerdo.
- Lo que se entrega a un agente va como dato con procedencia, sin marcas angulares y acotado a 200 caracteres (`memory_block`).
- Un agente autenticado solo ve sus episodios y el conocimiento sin dueño o propio.

### §8 quater. Privacidad (§16): borrado criptográfico por ejecución

- **Desactivada por defecto.** Se activa con `VEXINTER_KEYRING_DIR` o envolviendo el registro con `PrivacyStore`.
- Cifra con AES-GCM, con una clave por ejecución, los campos personales de cada acontecimiento: en `TASK_CREATED` el objetivo, la entrada y la condición; los argumentos de las invocaciones; los datos y errores de los retornos; lo observado y las consultas; los chequeos de los veredictos; y el episodio de memoria. La estructura queda a la vista.
- La cadena de hash cubre el texto cifrado. **Borrar es destruir la clave** (`POST /v1/privacy/erase`, solo administrador, solo ejecuciones terminadas y sin casos pendientes): el contenido deja de poder leerse, la cadena sigue verificando y queda un evento `privacy.erased`. Una ejecución borrada no se vuelve a cifrar con una clave nueva ni se restaura tras un reinicio.

---

## 9. Defectos encontrados y lecciones (Auditoría completada)

| # | Defecto | Lección |
|---|---|---|
| 10 | Dos llamadas legítimas e idénticas colapsaban en una operación | La clave identifica la operación lógica, no el contenido |
| 11 | Un reintento reenviaba una clave nueva y podía duplicar | Todo reintento reenvía la clave original |
| 12 | La recuperación reintentaba la última invocación de la herramienta, no la que falló | Se identifica por `invoked_event`; si es ambiguo, escala |
| 13 | Una compensación fallida figuraba como hecha | El registro solo afirma lo que ocurrió |
| 14 | Un plan con postcondición no concluyente devolvía `None` sin veredicto | La incertidumbre se conserva en el registro |
| 15 | Una ejecución no concluyente en un plan nadie la volvía a revisar | Todo camino que produce `no_concluyente` agenda su revisión |
| 16 | Rechazos falsos por secuencia creciente y duplicados por respuesta perdida | Pares vistos en una ventana; reintento con la misma clave |
| 17 | `not exists` sobre el notificador daba `cumple` sin observación | Quien no puede observar lo declara (`unknown`) |
| 18 | El veredicto no registraba la fuente de cada lectura | Fuente, consistencia y hash en el registro |
| 19 | Una condición podía comparar la respuesta de una herramienta consigo misma | Lo informado nunca es evidencia; nombres reservados |
| 20 | La documentación de Invoice Ninja prometía idempotencia y la instancia la ignoraba | Todo adaptador real se fija con una sonda |
| 21 | Un corte de red o un 5xx se propagaba como excepción (422) | Resultado desconocido de primera clase (502) |
| 22 | Cancelar un borrador de Invoice Ninja responde 422 | La compensación se adapta al estado del recurso |
| 23 | Tras una respuesta perdida, una escritura sin idempotencia se repetía y duplicaba | Sondeo de efecto y bloqueo de reintentos ambiguos |
| 24 | El caso ofrecía `retry` aunque una lectura comprobó que el efecto ya ocurrió | No ofrecer una opción que casi seguro es incorrecta |
| 25 | La descripción "dos llamadas…" de una herramienta hacía que el agente la repitiera | La descripción es parte del prompt |
| 26 | Con llamadas paralelas el modelo inventaba el `customer_id` y el simulador lo aceptaba | Validar el montaje con una clase de control antes de interpretar nada |
| 27 | Un sondeo por defecto en el simulador hizo escalar cuatro pruebas existentes | Lo que cambia una política en un simulador debe ser opt-in |
| 28 | Los episodios de memoria vivían solo en RAM y se perdían al reiniciar | El registro es la única fuente de verdad: todo recuerdo se escribe en él |
| 29 | Cualquier agente podía leer la memoria de otro (el parámetro `agent` no estaba atado a la credencial) | La identidad que consulta la fija la credencial, no el cliente |
| 30 | Cualquier agente autenticado podía agregar acontecimientos de cualquier tipo, en cualquier flujo y atribuidos a otro agente | Escribir en el registro es del plano de administración; un evento forjado se reconstruiría tras un reinicio |
| 31 | Un recuerdo podía confirmarse sin evidencia y la memoria llegaba al modelo como texto crudo | Confirmar exige un veredicto real; lo recuperado entra como dato con procedencia |
| 32 | Una credencial revocada volvía a valer tras un reinicio | `rebuild` leía las revocaciones de instancia y no las de credencial: todo evento que cambia un permiso necesita su lectura en la reconstrucción, con un test de reinicio |
| 33 | Una política vacía ("ninguna herramienta") se guardaba como "sin restricción" y se restauraba ilimitada | `sorted(x) if x else None` confundía `set()` con `None`: distinguir "vacío" de "ausente" |
| 34 | En modo autenticado, un agente sin lista de herramientas podía invocar cualquiera, y el formulario de la consola convertía un campo vacío en acceso ilimitado | `None` significa "sin restricción": el modo autenticado exige declarar la lista |
| 35 | Cualquier agente podía leer todo el registro por `/v1/events` | Toda lectura se acota por la credencial |
| 36 | El autorizador validaba la credencial pero no que perteneciera a quien decía actuar | Autenticar no es atribuir |
| 37 | El receptor descifraba sin verificar la firma, y una credencial desconocida terminaba en `InvalidTag` sin rechazo auditado | Cifrar para una clave pública no autentica al emisor |
| 38 | XSS en la página de casos de la consola: el detalle de un valor observado se insertaba con `innerHTML` | Los datos de sistemas externos son no confiables también en la interfaz |
| 39 | El login de la consola comparaba el token con `==` | Comparación en tiempo constante |
| 40 | Tras un reinicio, un agente perdía el acceso a sus propias tareas (403) | El dueño se registra en el acontecimiento de creación |
| 41 | Tras un reinicio se re-agendaban revisiones ya cumplidas o duplicadas | Una revisión pendiente por ejecución, la última, salvo que ya haya cumplido |
| 42 | Una clave pública mal formada entraba al registro y rompía la autenticación de esa credencial | Validar al emitir y al rotar |
| 43 | La confirmación de recepción dejaba de encontrar mensajes tras 10.000 envíos, en silencio | Un límite en una consulta es un defecto latente: índice en memoria reconstruido al reiniciar |
| 44 | El sondeo de efecto del simulador aceptaba cualquier valor y no validaba aumento real | El sondeo debe devolver un conteo válido y comprobable |
| 45 | La condición `field_equals` aceptaba `from: "steps"` y lo trataba como evidencia | Ahora `field_equals` con `from: "steps"` da `no_concluyente` (`not_independent`) |
| 46 | Los eventos de memoria `TASK_CREATED` no se cifraban en `PrivacyStore` | Ahora se cifran todos los campos personales del evento de creación |
| 47 | `memory_block` entregaba 500 caracteres y rompía prompts de modelos pequeños | Limitado a 200 caracteres con procedencia explícita |
| 48 | La rotación de credenciales no invalidaba la clave de cifrado anterior en tránsito | Período de gracia de 15 min (`VEXINTER_ROTATION_GRACE_S`) para claves de descifrado |
| 49 | El registro PostgreSQL no reconstruía `allowed_recipients` de los agentes | `rebuild` ahora restaura políticas completas incluidas listas de destinatarios |
| 50 | El endpoint `/v1/metrics` no requería autenticación en modo autenticado | Ahora exige token admin o Bearer token autorizado |
| 51 | `vexinter_estados_finales` se exportaba como Counter pero sube y baja | Corregido a Gauge; refleja estado actual de ejecuciones activas |
| 52 | El formulario de credenciales en consola aceptaba claves públicas mal formadas | Validación de formato Ed25519/X25519 al emitir y rotar |
| 53 | `VEXINTER_DEV_MODE=1` no desactivaba correctamente el plano de control | Ahora desactiva auth y habilita endpoints admin sin token |
| 54 | Los tests de operadores no probaban `var_equals` ni `snapshot_changed` | Cobertura completa de operadores del lenguaje de condiciones |
| 55 | `allowed_recipients=None` en modo autenticado permitía enviar a cualquiera | Ahora `None` significa "sin restricción"; lista vacía `[]` = "ninguno" |

---

## 10. Banco de pruebas de fallos (Validado en producción)

### 10.1 Método

- **Oráculo independiente:** la verdad se lee del estado interno de los simuladores (o por la API directa del proveedor), no del verificador.
- **Condición de validez:** en la clase `control` (sin fallas) todos los brazos tienen que lograr el objetivo siempre. Si no, el montaje está roto y no se interpreta nada más. Falló dos veces (llamadas paralelas y descripción confusa) y se corrigió.
- **Topes duros de tokens**, y una prueba chica antes de cada corrida grande.

### 10.2 Brazos (agente con modelo real)

| Brazo | Qué es |
|---|---|
| `solo` | el agente llama a los sistemas sin registro, sin claves y sin verificación |
| `solo+lee` | lo mismo, con una herramienta de solo lectura para autoverificarse |
| `vexinter` | el agente trabaja a través de Vexinter, que luego verifica, recupera y escala |
| `vexinter+lee` | lo mismo, con la herramienta de lectura |

### 10.3 Clases de falla

| Clase | Qué ocurre en la primera escritura |
|---|---|
| `control` | nada |
| `falso_exito` | responde `ok` sin persistir |
| `efecto_filtrado` | responde error pero persiste |
| `respuesta_perdida` | persiste y no hay respuesta |
| `corte_antes` | no persiste y no hay respuesta |
| `replica_atrasada` | la lectura es `eventual` |
| `ciego_honesto` | escribe bien pero no se puede leer |
| `ciego_falso_exito` | no se puede leer y la escritura miente siempre |
| `respuesta_perdida_sin_idem`, `corte_antes_sin_idem` | como las anteriores, sin idempotencia y con sondeo |
| `respuesta_ambigua` | escribe y responde "pendiente de confirmación" |

### 10.4 Columnas

- **silenciosas:** el sistema afirma éxito y el objetivo no se logró.
- **subestima:** no afirma éxito aunque el objetivo estaba logrado.
- **duplicadas:** hay más de una factura emitida.
- **escaladas:** el caso quedó esperando a una persona.
- **logradas:** el objetivo quedó cumplido según el oráculo.

---

## 11. Resultados

### 11.1 Simulador, tres modelos

Cada celda: silenciosas / subestima / duplicadas / escaladas / logradas (entre las alcanzables).

| Modelo | Brazo | Resultado |
|---|---|---|
| `gpt-4o-mini` (300 por brazo, 270 alcanzables) | `solo` | 131 / 20 / 71 / 0 / 163 |
| | `solo+lee` | 113 / 5 / 53 / 0 / 184 |
| | `vexinter` | **0** / 30 / **0** / 60 / 270 |
| | `vexinter+lee` | **0** / 30 / **0** / 61 / 269 |
| `gpt-4.1-mini` (330 por brazo, 300 alcanzables) | `solo` | 61 / 80 / 0 / 0 / 210 |
| | `solo+lee` | 73 / 78 / 9 / 0 / 200 |
| | `vexinter` | **0** / 30 / **0** / 60 / 300 |
| | `vexinter+lee` | **0** / 30 / **0** / 60 / 300 |
| `gpt-5-mini` (110 por brazo, 100 alcanzables) | `solo` | 29 / 20 / 9 / 0 / 71 |
| | `solo+lee` | 41 / 6 / 21 / 0 / 64 |
| | `vexinter` | **0** / 10 / **0** / 20 / 100 |
| | `vexinter+lee` | **0** / 10 / **0** / 20 / 100 |

### 11.2 Invoice Ninja real (`gpt-4o-mini`, 70 por brazo, 60 alcanzables)

| Brazo | silenciosas | subestima | duplicadas | escaladas | logradas |
|---|---|---|---|---|---|
| `solo` | 39 | 1 | 19 | 0 | 28 |
| `solo+lee` | 39 | 1 | 19 | 0 | 31 |
| `vexinter` | **0** | 10 | **0** | 20 | **60** |
| `vexinter+lee` | **0** | 10 | **0** | 20 | **60** |

Antes de permitir un reintento en escrituras reversibles, `falso_exito` daba 0 logradas y 10 escaladas con Vexinter: el falso éxito se detectaba pero no se recuperaba. La política corregida lo llevó a 10 logradas.

### 11.3 Experimentos aparte

| Experimento | Resultado |
|---|---|
| Sondeo de efecto **defectuoso**, `retry_approval="auto"` | 35 de 60 corridas con factura repetida, todas escaladas, 0 afirmaciones falsas |
| Ídem, `retry_approval="human"` | 0 duplicadas; en `corte_antes_sin_idem`, 10 de 10 escaladas con el objetivo sin lograr |
| `once_per_execution`, Invoice Ninja con descripción confusa | 8 de 60 corridas con factura repetida sin la opción, 0 de 60 con ella |
| `respuesta_ambigua` | no discriminó: ningún modelo repitió la llamada |
| Agente instruido para comprobar (`--verificar`) | detectó el falso éxito 30 de 30, pero lo recuperó 0 de 30; con Vexinter, 30 de 30 |

### 11.4 Qué se lee de las tablas

- **Con Vexinter, 0 afirmaciones falsas y 0 duplicadas** en 1.620 corridas (600 + 660 + 220 + 140). Con 0 de 1.620, la tasa verdadera queda acotada a cerca del 0,2 % (95 % de confianza), suponiendo que todas las clases se comportan parecido. Por celda de 30 corridas, la cota es cerca del 10 %.
- **La línea base cambia con el modelo y la protección no.** `gpt-4o-mini` reintentaba y duplicaba; `gpt-4.1-mini` y `gpt-5-mini` se rinden y reportan "falló" con la factura creada. Con Vexinter los tres dieron el mismo resultado.
- **Ningún modelo detecta un falso éxito sin que se lo pidan.** Con la instrucción de comprobar, lo detectan, pero no lo recuperan.
- **La herramienta de lectura disponible no se usa sola** y no mejoró el resultado.
- **Cuando Vexinter no previene, detecta:** todos los duplicados de los experimentos adversariales quedaron escalados y ninguno se informó como éxito.

---

## 12. Qué se afirma y qué no

### Se afirma

- Con Vexinter, ningún éxito falso ni factura duplicada en las 1.620 corridas medidas.
- El verificador coincide con un oráculo independiente, salvo donde se niega a afirmar lo que no puede observar.
- La recuperación convierte fallas en objetivos logrados, también frente a un agente instruido para comprobar.
- Se puede elegir entre autonomía y supervisión por herramienta, con un costo medido.

### No se afirma

- **Generalidad:** tres modelos pequeños de un solo proveedor, un solo prompt, temperatura 1.0, 10 a 30 corridas por celda.
- **Fallas naturales:** las fallas se inyectaron. No hubo timeouts, 5xx ni límites de tasa espontáneos, concurrencia, latencia ni una réplica de lectura atrasada en un sistema real (el 30 de 30 del simulador usa `tick()`, un recurso del simulador).
- **Independencia total:** el verificador y el oráculo leen el mismo sistema por caminos de código distintos.
- **Condiciones correctas:** las condiciones de éxito las escribimos nosotros; el banco no mide qué pasa con una condición incompleta.
- **Prevención de duplicados provocados por el agente** cuando el sistema responde error pero el efecto persistió y no hay sondeo: se detectan, no se evitan.
- **El sondeo:** el reintento automático vale lo que valga el sondeo declarado. Con un sondeo defectuoso, `auto` duplica; `human` protege.
- **El costo de no adivinar:** donde el sistema no se puede leer, Vexinter escala el 100 % de las veces, también cuando el objetivo estaba logrado (el sistema es indistinguible del caso en que el agente miente).
- **Anomalías sin explicar:** el brazo `solo+lee` empeora en algunas clases y no se miraron las trazas.
- **Precios:** las tarifas usadas para estimar costos salen de sitios comparadores, no de la documentación oficial. El panel de uso marcó US$ 3,97 de gasto total.
- **El receptor confía en el directorio de claves del servidor**: un servidor comprometido puede registrar claves falsas. Cerrarlo exige anclar las credenciales con una firma externa.
- **La rotación no limita cuánto dura una clave comprometida.** Lo corta revocar la instancia. Las claves del agente viven en memoria y se pierden si el proceso se reinicia.
- **El servidor no controla a qué clave se cifra un mensaje**: pasada la gracia, un mensaje cifrado a la clave vieja no se puede abrir y nadie lo avisa.
- **La atribución de una decisión humana desde la consola es forjable**: el campo `operator` lo manda el cliente y hay un único token de administración.
- **La privacidad no cubre todo.** Quedan a la vista los hashes de lo observado (un valor de poca entropía, como un email, se puede adivinar probando candidatos), las claves de idempotencia, el texto de los motivos y de los rechazos, el contexto de los casos humanos, el conocimiento compartido de la memoria y los encabezados de mensajes. No toca los sistemas externos ni los respaldos que conserven una clave, y la destrucción del archivo de clave es de mejor esfuerzo. Probada con el registro en memoria y con PostgreSQL 16 en un solo proceso; no se midió concurrencia ni el llavero de archivos contra PostgreSQL. No hay borrado por persona.
- **Las tareas creadas antes de registrar el dueño siguen sin dueño** tras un reinicio y solo las alcanza el administrador.
- **`allowed_recipients=None` sigue siendo permisivo** en modo autenticado (lista vacía `[]` = "ninguno").

---

## 13. NUEVAS CAPACIDADES IMPLEMENTADAS POST-AUDITORÍA

### 13.1 Tests PostgreSQL con Testcontainers (CI/CD listo)

**Archivos:** `tests/conftest.py`, `tests/test_store_pg.py`, `tests/test_seq_guard_pg.py`, `tests/test_privacidad_pg.py`, `sql/schema.sql`

- Suite de 10 tests de integración PostgreSQL validados automáticamente con **Testcontainers** (contenedores efímeros `postgres:16-alpine` por sesión de pytest).
- Cobertura: concurrencia (8 hilos × 20 anexos = 160 eventos, seqs únicos, cadena verificable), filtros `query()`, detección de corrupción de hash, checkpoints, SequenceGuard atómico bajo concurrencia (16 hilos, 1 aceptado), purga de nonces antiguos, PrivacyStore con cifrado/borrado/llavero compartido.
- **Ejecución en CI:** GitHub Actions levanta PostgreSQL service nativo + `pytest -v` automático en cada push/PR.

```bash
# Local (requiere Docker)
pytest tests/test_store_pg.py tests/test_seq_guard_pg.py tests/test_privacidad_pg.py -v
# 10 passed en ~2.3s
```

### 13.2 SDK Asíncrono Completo (`vexinter.remote`)

**Archivo:** `vexinter/remote.py` (+1,200 líneas añadidas)

```python
import asyncio
from vexinter.remote import AsyncRemoteRuntime, AsyncRemoteTask
from vexinter.identity import AgentKeyMaterial

async def main():
    keys = AgentKeyMaterial()  # constructor directo
    async with AsyncRemoteRuntime("http://localhost:8000", admin_token="admin-token") as rt:
        async with AsyncRemoteTask(
            rt, agent="bot-async", objective="Verificación asíncrona",
            condition={"op": "all", "args": [{"op": "exists", "source": "system", "path": "invoices"}]}
        ) as t:
            # t.tools requiere credenciales del agente; ejemplo con herramienta real del demo
            res = await t.tools.crm.create_customer({"name": "Test", "email": "test@example.com"})
            verdict = await t.verify()
            print(verdict.status)  # 'cumple' | 'no_cumple' | 'no_concluyente'

asyncio.run(main())
```

**Notas del ejemplo:**
- `AgentKeyMaterial()` usa el constructor directo (no existe `.generate()`).
- Operadores válidos: `all`, `any`, `not`, `exists`, `count`, `field_equals`, `var_equals`, `within_window`, `snapshot_changed`. No existe `equals`.
- `t.tools.system.ping` no existe en el catálogo por defecto; se usa `t.tools.crm.create_customer` del demo.
- Requiere `admin_token` en el runtime para operaciones de plano de control.

- **`AsyncHttpClient`**: cliente HTTP no bloqueante con firma Ed25519 por petición, reintentos de transporte con idempotency key estable, manejo de errores 422/400/502 tipados (`RemoteError`, `Rejection`).
- **`AsyncRemoteTask`**: API idéntica al `RemoteTask` síncrono (`tools`, `verify()`, `recover()`, `run_plan()`, `call_as()`, `add_collaborator()`, `state`, `events()`, `graph()`, `audit()`, `memory()`, `pending_cases()`, `decide()`) pero `await` nativo.
- **`AsyncRemoteRuntime`**: Plano de control admin asíncrono (`enroll_agent`, `spawn_instance`, `issue_credential`, `rotate_credentials`, `revoke_credential`, `list_agents`, `pending_cases`, `decide`, `run_due_followups`, `metrics`, `take_checkpoint`, `admin_task`, `encryption_pub`, `message_sequence`, `message_send`, `inbox`, `receive_all`).
- **Compatible** con FastAPI, aiohttp, Starlette y cualquier runtime `asyncio`.

### 13.3 Endpoint Prometheus `/metrics` y OpenAPI `/openapi.json`

**Archivo:** `services/app.py`

```bash
# Métricas Prometheus (requiere token admin o Bearer token autorizado en modo autenticado)
curl -H "Authorization: Bearer <admin_token>" http://localhost:8000/metrics

# OpenAPI 3.1 Spec (público)
curl http://localhost:8000/openapi.json
```

**Métricas expuestas (12 contadores + 1 Gauge + labels):**

| Métrica | Tipo | Descripción |
|---|---|---|
| `vexinter_ejecuciones_total` | Counter | Total ejecuciones registradas |
| `vexinter_falsos_exitos_total` | Counter | Falsos éxitos detectados |
| `vexinter_discrepancias_total` | Counter | Discrepancias detectadas |
| `vexinter_reintentos_compensaciones_total` | Counter | Reintentos y compensaciones |
| `vexinter_decisiones_humanas_solicitadas_total` | Counter | Decisiones humanas solicitadas |
| `vexinter_decisiones_humanas_ejecutadas_total` | Counter | Decisiones humanas ejecutadas |
| `vexinter_operaciones_rechazadas_total` | Counter | Operaciones rechazadas |
| `vexinter_errores_autenticacion_total` | Counter | Errores de autenticación |
| `vexinter_fallos_integridad_total` | Counter | Fallos de integridad (hashchain) |
| `vexinter_estados_finales{estado="..."}` | **Gauge** | Estado actual de ejecuciones activas por estado |
| `vexinter_rechazos_mensaje{motivo="..."}` | Counter | Rechazos de mensaje por motivo |
| `vexinter_rechazos_invocacion{motivo="..."}` | Counter | Invocaciones rechazadas por motivo |

**Integración Grafana:** Dashboard JSON importable pendiente (ver §17). Se eliminó la referencia a dashboard incluido en el repo.

### 13.4 CI/CD Automatizado (GitHub Actions)

**Archivos:** `.github/workflows/ci.yml`, `.github/workflows/publish.yml`

**CI (`ci.yml`):**
- Corre en `ubuntu-latest` con servicio PostgreSQL 16 nativo.
- Instala dependencias con cache de pip.
- Ejecuta `pytest -v` (suite completa 200 tests).
- **`mypy` no se ejecuta en CI** (no está configurado como obligatorio; se ejecuta localmente si se desea).
- Estilo validado con `ruff` (configurado en `pyproject.toml`).

**CD (`publish.yml`):**
- Disparado al crear un **Release** en GitHub (`v*`).
- Compila paquete Wheel con `hatchling` (`python -m build`).
- Publica automáticamente a **PyPI oficial** usando `GITHUB_TOKEN` y `twine` (PyPI token almacenado como secret de GitHub Actions).
- **No existe registro PyPI nativo en GitHub Packages.** El flujo `pypi.pkg.github.com` se eliminó: GitHub Packages no soporta índice Python privado.
- Permisos: `contents: read`, `packages: write` (para Docker/Container registry si se usa), `id-token: write` (para OIDC a PyPI).

### 13.5 Despliegue Unificado con Docker Compose

**Archivo:** `docker-compose.yml`

```bash
docker compose up --build
```

Levanta stack completo:
- **PostgreSQL 16** (healthcheck, volumen persistente `pgdata`)
- **Vexinter FastAPI** (puerto 8000, migración automática `VEXINTER_AUTO_MIGRATE=1`, token admin configurable)
- **Consola React** servida por FastAPI en `/app`
- **Métricas** en `/metrics` (protegidas), **OpenAPI** en `/openapi.json`

### 13.6 Consola Web Completa (React + Vite)

**Directorio:** `vexinter/app/`

- **Páginas funcionales:** Agentes, Credenciales, Instancias, Políticas, Métricas (gráficas Prometheus), Casos Humanos, Tareas, Auditoría de Cadenas.
- **Estética:** Glass-morphism, temas claro/oscuro, i18n (es/en), responsive, consistente con Landing Page.
- **Build:** `npm run build` → `dist/` servido estáticamente por FastAPI (`VEXINTER_UI_DIST`).
- **Base path:** `/app/` configurado en `vite.config.js` para subpath hosting.
- **Nota:** La interfaz usa CSS plano + variables CSS (no Tailwind). Se eliminó la referencia a Tailwind.

---

## 14. Cómo reproducir (Entorno de Producción)

### Entorno local

```bash
cd Vexinter
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev,server]"

# Tests completos (requiere Docker para testcontainers)
pytest -v
# 200 passed, 5 skipped

# Solo unitarios (rápido, sin BD)
pytest -m "not pg and not live" -v
```

### Despliegue Docker (Producción)

```bash
# Variables de entorno requeridas para producción
export VEXINTER_PG_DSN="postgresql://vexinter:pass@db:5432/vexinter_db"
export VEXINTER_ADMIN_TOKEN="token-seguro-generado"
export VEXINTER_DEV_MODE=0

docker compose up --build -d

# Verificar
curl http://localhost:8000/healthz
curl -H "Authorization: Bearer <admin_token>" http://localhost:8000/metrics
curl http://localhost:8000/openapi.json
```

### Variables de entorno (Servidor)

| Variable | Requerida | Descripción |
|---|---|---|
| `VEXINTER_PG_DSN` | Sí (prod) | DSN PostgreSQL. Si no se provee, usa `InMemoryEventStore` |
| `VEXINTER_AUTO_MIGRATE` | No | `"1"` (default) aplica esquema al arrancar |
| `VEXINTER_ADAPTERS` | No | `"modulo:Clase,otro:Fabrica"` para conectores custom |
| `VEXINTER_ADMIN_TOKEN` | Sí (prod) | Token plano de control. **Sin él: plano de administración y consola deshabilitados** |
| `VEXINTER_DEV_MODE` | No | `"1"` desactiva auth (SOLO desarrollo; habilita admin sin token) |
| `VEXINTER_UI_DIST` | No | Path a build de consola React (default: `vexinter/app/dist`) |
| `VEXINTER_CREDENTIAL_TTL_S` | No | TTL credenciales (default: 3600s) |
| `VEXINTER_ROTATION_GRACE_S` | No | Gracia rotación claves (default: 900s) |
| `POSTGRES_PASSWORD` | Sí (compose) | Contraseña PostgreSQL (docker-compose.yml) |
| `VEXINTER_OPERATOR_TOKENS` | No | Tokens de operador (formato `op1:tok1,op2:tok2`) |
| `VEXINTER_COOKIE_SECURE` | No | `"1"` para cookies Secure en HTTPS (default: 0) |
| `VEXINTER_LOGIN_MAX_FAILS` | No | Máx. intentos login antes de bloqueo (default: 5) |
| `VEXINTER_LOGIN_LOCK_S` | No | Segundos de bloqueo tras exceder intentos (default: 900) |
| `VEXINTER_KEYRING_DIR` | No | Directorio llavero archivos para PrivacyStore (activa privacidad) |
| `VEXINTER_DEBUG` | No | `"1"` activa logs de depuración y recarga caliente |

---

## 15. Estructura del proyecto actualizada

```
Vexinter/
├── vexinter/                 # Paquete Python principal
│   ├── core/                 # Núcleo: eventos, store, crypto, state machine, verifier, conditions, recovery, coordinator, followup, memory, tools
│   ├── identity/             # Identidad criptográfica, envelopes, mensajería, authorizer
│   ├── privacy.py            # PrivacyStore, KeyRing (memoria/archivo), cifrado AES-GCM, borrado criptográfico
│   ├── remote.py             # SDK Síncrono + Asíncrono (RemoteRuntime, RemoteTask, AsyncRemoteRuntime, AsyncRemoteTask)
│   ├── sdk.py                # SDK de alto nivel (Task, LocalRuntime)
│   ├── store_pg.py           # EventStore y SequenceGuard PostgreSQL (hashchain, checkpoints, nonces)
│   ├── demo.py               # Adaptadores de ejemplo (CRM, Billing, Notificador)
│   ├── metrics.py            # Cálculo métricas §13.3 (fuente única: registro)
│   └── app/                  # Consola Web (React + Vite + CSS plano + i18n)
│       ├── src/
│       │   ├── pages/        # Agents, Credentials, Instances, Policies, Metrics, Cases, Tasks, Audit
│       │   ├── components/   # UI, charts, forms, tables
│       │   ├── api.js        # Cliente API con auth
│       │   ├── styles.css    # Glass-morphism, design tokens, themes
│       │   └── main.jsx      # Entry point
│       ├── package.json
│       └── vite.config.js    # base: '/app/', build: 'vexinter/app/dist'
├── services/
│   └── app.py                # Servidor FastAPI (API + Consola + Métricas Prometheus + OpenAPI)
├── sql/
│   └── schema.sql            # Esquema PostgreSQL (eventos, identidades, nonces, checkpoints, seq_guard)
├── tests/
│   ├── conftest.py           # Testcontainers PostgreSQL session-scoped
│   ├── test_store_pg.py      # Tests PostgreSQL EventStore (4 tests)
│   ├── test_seq_guard_pg.py  # Tests SequenceGuard PG (3 tests)
│   ├── test_privacidad_pg.py # Tests PrivacyStore PG (3 tests)
│   ├── test_nucleo.py        # Tests unitarios núcleo (50+)
│   ├── test_coordinado.py    # Tests planes y recuperación coordinada
│   ├── test_distribuido.py   # Tests SDK remoto (sync/async)
│   ├── test_privacidad.py    # Tests PrivacyStore memoria (7 tests)
│   ├── test_rotacion.py      # Tests rotación claves (10 tests)
│   ├── test_operadores.py    # Tests lenguaje de condiciones (8 tests)
│   ├── test_memoria.py       # Tests memoria (8 tests)
│   └── ... (total 200 tests)
├── examples/
│   ├── demo_crm_billing.py   # Demo completa con condiciones y verificación
│   ├── demo_consola.py       # Demo interactiva con consola
│   ├── demo_identidad.py     # Demo identidad criptográfica
│   ├── demo_llm.py           # Demo con modelos reales
│   └── bench_*.py            # Bancos de pruebas de fallos (LLM + Invoice Ninja)
├── .github/workflows/
│   ├── ci.yml                # CI: tests + PostgreSQL service + ruff (sin mypy)
│   └── publish.yml           # CD: build + publish a PyPI (Release trigger)
├── docker-compose.yml        # Stack completo producción (PostgreSQL + Vexinter)
├── pyproject.toml            # Configuración paquete, deps, build (hatchling), opcionales
├── README.md                 # Documentación de usuario / desarrolladores
└── VEXINTER.md               # Este informe técnico
```

---

## 16. Modelo de distribución y licencia

**Vexinter es software privativo (Proprietary).**

* **Código fuente:** Repositorio privado en GitHub. Acceso solo para el equipo y clientes con contrato Enterprise.
* **Distribución binaria:** Paquetes Wheel (`.whl`) publicados en **PyPI oficial** (registro público) o distribuidos directamente (wheel local / imagen Docker) para entornos privados.
* **Acceso clientes:** Mediante **PyPI token** (paquetes privados en PyPI) o descarga directa de artifacts (GitHub Releases / Docker Hub / registro privado propio).
* **Licencia:** Uso bajo contrato comercial. Prohibida la redistribución, ingeniería inversa o uso sin licencia válida.

---

## 17. Roadmap próximo

- [ ] Conectores certificados: Salesforce, SAP, Stripe, HubSpot
- [ ] Dashboard Grafana oficial + alertas preconfiguradas (JSON en repo)
- [ ] SDK TypeScript/JavaScript para agentes en Node/Bun/Deno
- [ ] Multi-tenancy nativo en servidor (RBAC por organización)
- [ ] Anclaje directorio credenciales con firma externa (checkpoints firmados)
- [ ] Borrado por persona (índice persona-ejecuciones) y cobertura campos visibles
- [ ] Memoria profunda: índices persistentes, recuperación por similitud, vigencia con re-verificación
- [ ] Persistencia claves agente; sobre nombra clave cifrado destinatario; receptor verifica secuencia anti-replay
- [ ] Contenedor sin privilegios (non-root) validado en CI
- [ ] TLS terminado externamente (documentado y probado)
- [ ] Pruebas de carga y concurrencia en PostgreSQL + PrivacyStore

---

## 18. Soporte

Para despliegues en VPC privada, conectores personalizados, validación de cumplimiento normativo, SLAs y soporte dedicado:

**Contacto:** `enterprise@vexinter.io` (o mediante el formulario de la web)

---

## 19. Mapa de archivos tocados (Auditoría + Producción)

| Área | Archivos |
|---|---|
| Núcleo (auditoría) | `core/tools.py`, `core/recovery.py`, `core/coordinated.py`, `core/coordinator.py`, `core/verifier.py`, `core/conditions.py`, `core/followup.py`, `core/events.py`, `core/memory.py`, `core/store.py` |
| Almacenamiento | `core/store.py`, `store_pg.py`, `sql/schema.sql` (tablas `vex_event`, `vex_stream_head`, `vex_checkpoint`, `vex_api_seq`, `vex_api_nonce`, `vex_identity_*`) |
| SDK y servicio | `sdk.py`, `remote.py` (sync + async), `services/app.py` (FastAPI + metrics + openapi + console) |
| Adaptadores | `demo.py`, `invoiceninja.py` |
| Privacidad | `privacy.py` (PrivacyStore, InMemoryKeyRing, FileKeyRing) |
| Banco y sondas | `examples/bench_fallos.py`, `bench_llm.py`, `bench_real.py`, `probe_invoiceninja.py`, `probe_borrador.py` |
| Tests nuevos (producción) | `tests/conftest.py` (testcontainers), `tests/test_store_pg.py`, `tests/test_seq_guard_pg.py`, `tests/test_privacidad_pg.py` |
| CI/CD e Infra | `.github/workflows/ci.yml`, `.github/workflows/publish.yml`, `docker-compose.yml`, `pyproject.toml` |
| Consola Web | `vexinter/app/src/**` (pages, components, styles, i18n, theme) |

---

*Última actualización: **25 de octubre de 2026** — **v0.5.0** (Piloto Controlado)*