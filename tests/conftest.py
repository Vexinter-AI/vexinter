import os
import pytest
from testcontainers.postgres import PostgresContainer

# Contenedor PostgreSQL compartido para toda la sesión de tests
_postgres_container = None

def pytest_sessionstart(session):
    """Iniciar PostgreSQL testcontainer al inicio de la sesión."""
    global _postgres_container
    try:
        from testcontainers.community.postgres import PostgresCommunityContainer
        _postgres_container = PostgresCommunityContainer("postgres:16-alpine")
    except ImportError:
        _postgres_container = PostgresContainer("postgres:16-alpine")
    
    try:
        _postgres_container.start()
        dsn = _postgres_container.get_connection_url()
        if dsn.startswith("postgresql+psycopg2://"):
            dsn = dsn.replace("postgresql+psycopg2://", "postgresql://", 1)
        elif dsn.startswith("postgres://"):
            dsn = dsn.replace("postgres://", "postgresql://", 1)
        os.environ["VEXINTER_TEST_PG_DSN"] = dsn
        print(f"\n✓ Testcontainers PostgreSQL iniciado: {dsn}")
    except Exception as e:
        print(f"\n⚠ No se pudo iniciar testcontainers: {e}")
        print("  Los tests PG se saltarán. Instala Docker para habilitarlos.")

def pytest_sessionfinish(session, exitstatus):
    """Detener contenedor al final."""
    global _postgres_container
    if _postgres_container:
        try:
            _postgres_container.stop()
            print("\n✓ Testcontainers PostgreSQL detenido")
        except Exception:
            pass
