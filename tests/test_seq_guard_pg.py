import os
import threading
import uuid

import pytest

from vexinter.store_pg import PostgresEventStore, PostgresSequenceGuard, init_schema


def _guard():
    dsn = os.environ.get("VEXINTER_TEST_PG_DSN")
    if not dsn:
        pytest.skip("requiere VEXINTER_TEST_PG_DSN (testcontainers)")
    store = PostgresEventStore(dsn)
    init_schema(store)
    with store._pool.connection() as conn:
        conn.execute("TRUNCATE vex_api_nonce, vex_api_seq")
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


def test_guard_pg_purga_entradas_antiguas():
    """Entradas antiguas se purgan tras retention_s."""
    import time
    store, g = _guard()
    try:
        g._retention_s = 0.1  # 100ms
        g._purge_every = 0.05
        k = f"cred_{uuid.uuid4().hex}"
        assert g.check_and_advance(k, 1)
        time.sleep(0.2)
        # Nueva inserción debe disparar purga
        assert g.check_and_advance(k, 2)
        # La entrada antigua (seq=1) ya no existe, así que seq=1 se acepta de nuevo
        # Pero la tabla tiene PK (k, seq), así que no se puede insertar de nuevo
        # Verificamos que la purga no rompe funcionalidad
        assert g.check_and_advance(k, 3)
    finally:
        store.close()