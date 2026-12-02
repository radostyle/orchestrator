import os

import pytest

from orch.db import connect


def pytest_addoption(parser):
    parser.addoption("--postgres", action="store_true")


def pytest_configure(config):
    if config.getoption("--postgres"):
        os.environ["ORCH_TEST_POSTGRES"] = "1"
        os.environ.setdefault(
            "ORCH_TEST_DATABASE_URL",
            "postgresql://orch:orch@127.0.0.1:5432/orch",
        )


@pytest.fixture(autouse=True)
def _postgres_clean(request):
    if os.environ.get("ORCH_TEST_POSTGRES") != "1":
        yield
        return
    try:
        conn = connect()
    except Exception as exc:
        pytest.skip(f"Postgres is not available: {exc}")
    conn.execute(
        """
        SELECT pg_terminate_backend(pid)
        FROM pg_stat_activity
        WHERE datname = current_database() AND pid <> pg_backend_pid()
        """
    )
    conn.execute(
        """
        TRUNCATE TABLE
          events, gate_evaluations, artifact_parents, artifacts,
          decision_parents, decisions, approvals, gates, node_deps, nodes, runs
        RESTART IDENTITY CASCADE
        """
    )
    conn.commit()
    conn.close()
    yield
