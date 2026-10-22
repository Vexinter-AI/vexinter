import os
import threading
import uuid

import pytest

DSN = os.environ.get("VEXINTER_TEST_PG_DSN")
pytestmark = pytest.mark.skipif(not DSN, reason="requiere VEXINTER_TEST_PG_DSN")


def _guard():
    from vexinter.store_pg import (PostgresEventStore, PostgresSequenceGuard,
                                   init_schema)
    store = PostgresEventStore(DSN)
    init_schema(store)
    return store, PostgresSequenceGuard(store)


def test_guard_pg_acepta_desorden_y_rechaza_repeticion():
    store, g = _guard()
    try:
        k = f"cred_{uuid.uuid4().hex}"
        assert g.check_and_advance(k, 200)
        assert g.check_and_advance(k, 100)
        assert not g.check_and_advance(k, 200)
        assert not g.check_and_advance(k, 100)
    finally:
        store.close()


def test_guard_pg_es_atomico_ante_concurrencia():
    """16 hilos presentan el MISMO par: exactamente uno lo acepta."""
    store, g = _guard()
    try:
        k = f"cred_{uuid.uuid4().hex}"
        resultados = []
        hilos = [threading.Thread(
            target=lambda: resultados.append(g.check_and_advance(k, 777)))
            for _ in range(16)]
        for h in hilos:
            h.start()
        for h in hilos:
            h.join()
        assert resultados.count(True) == 1
    finally:
        store.close()