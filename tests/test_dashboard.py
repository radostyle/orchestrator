import json
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from orch.agents import FakeAgent
from orch.dashboard import JSON_ROUTES, create_app, explain_run, is_json_route, make_server, reliability
from orch.db import connect
from orch.engine import Engine


def test_openapi_matches_the_json_routes():
    spec = create_app(":memory:").openapi()
    found = set()
    for path, item in spec["paths"].items():
        if not path.startswith("/api/"):
            continue
        for method in item:
            if method not in ("get", "post", "put", "delete", "patch"):
                continue
            assert is_json_route(method, path)
            found.add((method, path))
    assert found == set(JSON_ROUTES)


def test_docs_page_serves_the_spec(tmp_path):
    server = make_server(tmp_path / "dash.sqlite")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/openapi.json") as res:
            spec = json.load(res)
        assert "/api/runs/{run_id}/approve" in spec["paths"]
        assert "/api/runs/{run_id}/revise" in spec["paths"]
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/docs") as page:
            assert b"swagger-ui" in page.read()
    finally:
        server.shutdown()
        server.server_close()


def test_greenfield_explains_the_release_gate(tmp_path):
    conn = connect()
    engine = Engine(conn, workspace_root=tmp_path)
    run_id = engine.start("greenfield", {"goal": "shorten"})
    engine.drive(run_id)
    nodes = [dict(row) for row in conn.execute("SELECT * FROM nodes WHERE run_id = ?", (run_id,))]
    approvals = [dict(row) for row in conn.execute("SELECT * FROM approvals WHERE run_id = ?", (run_id,))]
    explained = explain_run(dict(conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()), nodes, approvals, [])
    assert explained["here"] == "release"
    assert explained["headline"] == "Waiting on you."


def test_dashboard_serves_the_run(tmp_path):
    db = tmp_path / "dash.sqlite"
    conn = connect(db)
    engine = Engine(conn, workspace_root=tmp_path)
    run_id = engine.start("ambiguous", {"goal": "safer", "ambiguous": True})
    engine.drive(run_id)
    conn.close()
    server = make_server(db)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/") as page:
            home = page.read()
        assert b"What happened" in home
        assert b"/audit" in home
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/runs/{run_id}") as res:
            body = json.load(res)
        assert body["explain"]["here"] == "requirement"
        assert "ambiguous" in body["explain"]["detail"]
    finally:
        server.shutdown()
        server.server_close()


def test_release_gate_counts_toward_success_rate(tmp_path):
    db = tmp_path / "dash.sqlite"
    conn = connect(db)
    engine = Engine(conn, workspace_root=tmp_path)
    ready = engine.start("greenfield", {"goal": "shorten"})
    engine.drive(ready)
    ambiguous = engine.start("ambiguous", {"goal": "safer", "ambiguous": True})
    engine.drive(ambiguous)
    rate = reliability(conn)
    conn.close()
    assert rate == {"finished": 2, "succeeded": 1, "success_rate": 0.5}
    server = make_server(db)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/runs") as res:
            body = json.load(res)
        assert body["reliability"]["success_rate"] == 0.5
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/audit/{ready}") as page:
            assert b"Success rate 50% (1/2 reached release)" in page.read()
    finally:
        server.shutdown()
        server.server_close()


def test_dashboard_revise_replans_dependents(tmp_path):
    db = tmp_path / "dash.sqlite"
    conn = connect(db)
    engine = Engine(conn, workspace_root=tmp_path)
    run_id = engine.start("greenfield", {"goal": "shorten"})
    engine.drive(run_id)
    conn.close()
    server = make_server(db, workspace_root=tmp_path, agent="fake")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    try:
        bad = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/runs/{run_id}/revise",
            data=json.dumps({"node": "design", "body": {"decisions": ["no"]}, "by": "reviewer"}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            urllib.request.urlopen(bad)
            raise AssertionError("bad revision was accepted")
        except urllib.error.HTTPError as exc:
            assert exc.code == 400
        good = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/runs/{run_id}/revise",
            data=json.dumps({
                "node": "design",
                "body": {"api": ["POST /v1/links"], "decisions": ["add expiry"]},
                "by": "reviewer",
            }).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(good) as res:
            snap = json.load(res)
        assert snap["run"]["status"] in ("running", "blocked")
        deadline = time.time() + 10
        while snap["run"]["status"] == "running" and time.time() < deadline:
            time.sleep(0.05)
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/runs/{run_id}") as res:
                snap = json.load(res)
        state = {node["node_key"]: node["status"] for node in snap["nodes"]}
        assert state["requirement"] == "succeeded"
        assert snap["run"]["status"] == "blocked"
        assert any(
            event["event_type"] == "invalidated" and event["node_key"] == "implement"
            for event in snap["events"]
        )
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/audit/{run_id}") as page:
            assert b"revised by reviewer" in page.read()
    finally:
        server.shutdown()
        server.server_close()


def test_dashboard_approve_returns_before_release_finishes(tmp_path):
    class SlowRelease(FakeAgent):
        def run(self, ctx):
            if ctx.node_key == "release":
                time.sleep(1.2)
            return super().run(ctx)

    db = tmp_path / "dash.sqlite"
    conn = connect(db)
    engine = Engine(conn, workspace_root=tmp_path)
    run_id = engine.start("greenfield", {"goal": "shorten"})
    engine.drive(run_id)
    conn.close()
    server = make_server(db, workspace_root=tmp_path, agent=SlowRelease())
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    try:
        started = time.time()
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/runs/{run_id}/approve",
            data=json.dumps({"purpose": "release", "by": "reviewer", "resume": True}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(request) as res:
            snap = json.load(res)
        assert time.time() - started < 1
        assert snap["run"]["status"] in ("running", "blocked")
        assert snap["approvals"][0]["status"] == "approved"
        deadline = time.time() + 10
        while snap["run"]["status"] != "succeeded" and time.time() < deadline:
            time.sleep(0.05)
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/runs/{run_id}") as res:
                snap = json.load(res)
        assert snap["run"]["status"] == "succeeded"
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/") as page:
            assert "Approving…" in page.read().decode()
    finally:
        server.shutdown()
        server.server_close()


def test_audit_page_walks_the_run(tmp_path):
    db = tmp_path / "dash.sqlite"
    conn = connect(db)
    engine = Engine(conn, workspace_root=tmp_path)
    run_id = engine.start("greenfield", {"goal": "shorten urls"})
    engine.drive(run_id)
    conn.close()
    server = make_server(db)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/audit/{run_id}") as page:
            html = page.read().decode()
        assert "Audit" in html
        assert "shorten urls" in html
        assert "requirement" in html
        assert "release" in html
        assert "decision" in html
        assert "spec_schema" in html
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/runs/{run_id}/audit") as res:
            trail = json.load(res)
        assert [stage["node_key"] for stage in trail["stages"]][0] == "requirement"
        assert trail["stages"][-1]["node_key"] == "release"
        assert trail["metrics"]["retries"] == 0
        assert any(stage["decisions"] for stage in trail["stages"])
    finally:
        server.shutdown()
        server.server_close()
