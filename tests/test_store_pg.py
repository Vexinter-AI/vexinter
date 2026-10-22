import os
from concurrent.futures import ThreadPoolExecutor

import pytest

from vexinter.core.events import EventDraft, EventType
from vexinter.core.store import InMemoryEventStore  # noqa: F401 (paridad)


@pytest.mark.skipif(not os.environ.get("VEXINTER_TEST_PG_DSN"),
                    reason="requiere VEXINTER_TEST_PG_DSN")
def test_anexos_concurrentes_producen_una_cadena_valida():
    """§3.3 + §15: 8 hilos × 20 anexos al MISMO flujo → 160 acontecimientos,
    seqs únicos (constraint) y cadena verificable."""
    from vexinter.store_pg import PostgresEventStore, init_schema
    store = PostgresEventStore(os.environ["VEXINTER_TEST_PG_DSN"])
    init_schema(store)
    with store._pool.connection() as conn:
        conn.execute("TRUNCATE vex_event, vex_stream_head, "
                     "vex_checkpoint, vex_api_seq")

    def worker(i):
        for n in range(20):
            store.append(EventDraft(type=EventType.TOOL_INVOKED,
                                    payload={"worker": i, "n": n}),
                          stream="task:conc")

    with ThreadPoolExecutor(max_workers=8) as ex:
        list(ex.map(worker, range(8)))

    audit = store.verify_chain("task:conc")
    assert audit.ok
    assert audit.events_checked == 160
    assert store.head("task:conc") == (160, audit and
                                       store.head("task:conc")[1])
    store.close()