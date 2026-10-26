"""Persistencia tras reiniciar el servicio (§15).

    python examples/demo_distribuido.py          # anota el task_id
    docker compose restart server
    python examples/demo_reinicio.py <task_id>
"""
import sys

from vexinter import Vexinter

ENDPOINT = "http://localhost:8000"
import os

ADMIN = os.environ.get("VEXINTER_ADMIN_TOKEN", "demo-admin-token")


def main(task_id: str):
    adm = Vexinter(endpoint=ENDPOINT, admin_token=ADMIN)

    print("agentes reconstruidos desde el registro:",
        [a["agent_id"] for a in adm.remote.list_agents()])
    cases = adm.remote.pending_cases()
    print("casos humanos pendientes tras el reinicio:", len(cases))

    # la tarea completa sobrevive en PostgreSQL y la cadena sigue íntegra
    v = adm.remote.admin_task(task_id)
    print(f"tarea {task_id}: estado={v['state']}, "
        f"acontecimientos={v['events']}, "
        f"cadena_ok={v['audit']['ok']}")

    # y el servicio sigue operando: nueva tarea, nuevo veredicto
    print("métricas:", adm.remote.metrics()["estados_finales"])


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else
        sys.exit("uso: demo_reinicio.py <task_id>"))
