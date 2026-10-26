import os
import pytest
from concurrent.futures import ThreadPoolExecutor

from vexinter.core.events import EventDraft, EventType
from vexinter.store_pg import PostgresEventStore, init_schema


def _store():
    dsn = os.environ.get("VEXINTER_TEST_PG_DSN")
    if not dsn:
        pytest.skip("requiere VEXINTER_TEST_PG_DSN (testcontainers)")
    store = PostgresEventStore(dsn)
    init_schema(store)
    with store._pool.connection() as conn:
        conn.execute("TRUNCATE vex_event, vex_stream_head, "
                     "vex_checkpoint, vex_api_seq, vex_api_nonce")
    return store


def test_anexos_concurrentes_producen_una_cadena_valida():
    store = _store()
    try:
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
        assert store.head("task:conc")[0] == 160
    finally:
        store.close()


def test_append_y_query_filtran_correctamente():
    store = _store()
    try:
        task_id = "task_test_1"
        exec_id = "exec_test_1"
        agent_id = "agent_test_1"
        
        store.append(EventDraft(
            type=EventType.TASK_CREATED, task_id=task_id,
            execution_id=exec_id, agent_id=agent_id,
            payload={"foo": "bar"}), stream=f"task:{task_id}")
        store.append(EventDraft(
            type=EventType.TOOL_INVOKED, task_id=task_id,
            execution_id=exec_id, agent_id=agent_id,
            payload={"tool": "test"}), stream=f"task:{task_id}")
        
        from vexinter.core.store import EventQuery
        evs = store.query(EventQuery(task_id=task_id, limit=100))
        assert len(evs) == 2
    finally:
        store.close()


def test_verify_chain_detecta_alteracion():
    store = _store()
    try:
        store.append(EventDraft(type=EventType.TASK_CREATED, task_id="t1",
                                execution_id="e1", agent_id="a1"),
                      stream="task:t1")
        
        # Corromper this_hash directamente en BD
        with store._pool.connection() as conn:
            conn.execute("UPDATE vex_event SET this_hash = 'badhash'")
        
        audit = store.verify_chain("task:t1")
        assert not audit.ok
        assert len(audit.problems) > 0
    finally:
        store.close()


def test_checkpoint_y_verificacion():
    store = _store()
    try:
        store.append(EventDraft(type=EventType.TASK_CREATED, task_id="t1",
                                execution_id="e1", agent_id="a1"),
                      stream="task:t1")
        cp = store.take_checkpoint()
        assert "id" in cp
        assert "heads" in cp
    finally:
        store.close()