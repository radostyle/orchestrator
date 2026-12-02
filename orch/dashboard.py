import html
import json
import re
import socket
import threading
import time
import webbrowser
from pathlib import Path

import uvicorn
from fastapi import BackgroundTasks, FastAPI
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel

from orch.agents import FakeAgent, select_agent
from orch.db import IntegrityError, connect
from orch.env import load_dotenv
from orch.engine import Engine, OrchestratorError
from orch.graph import NODES
from orch.repository import Repository

PAGE = Path(__file__).with_name("dashboard.html")
SCENARIOS = Path(__file__).resolve().parents[1] / "scenarios"
RUN_PATH = re.compile(r"^/api/runs/(\d+)$")
AUDIT_API = re.compile(r"^/api/runs/(\d+)/audit$")
AUDIT_PAGE = re.compile(r"^/audit/(\d+)$")
ACTION_PATH = re.compile(r"^/api/runs/(\d+)/(approve|resume|stop|revise)$")
JSON_ROUTES = (
    ("get", "/api/runs"),
    ("post", "/api/runs"),
    ("get", "/api/runs/{run_id}"),
    ("get", "/api/runs/{run_id}/audit"),
    ("post", "/api/runs/{run_id}/approve"),
    ("post", "/api/runs/{run_id}/revise"),
    ("post", "/api/runs/{run_id}/resume"),
    ("post", "/api/runs/{run_id}/stop"),
)


def is_json_route(method: str, path: str) -> bool:
    method = method.upper()
    if path == "/api/runs":
        return method in ("GET", "POST")
    concrete = path.replace("{id}", "1").replace("{run_id}", "1")
    if method == "GET" and (AUDIT_API.fullmatch(concrete) or RUN_PATH.fullmatch(concrete)):
        return True
    return bool(ACTION_PATH.fullmatch(concrete) and method == "POST")


def snapshot(conn, run_id):
    repo = Repository(conn)
    run_row = repo.get_run(run_id)
    if run_row is None:
        return None
    run = dict(run_row)
    run["input"] = json.loads(run["input_json"])
    nodes = [dict(row) for row in repo.nodes(run_id)]
    approvals = [dict(row) for row in repo.approvals(run_id)]
    events = repo.events(run_id)
    gates = [dict(row) for row in repo.gate_results(run_id)]
    artifacts = repo.artifacts(run_id)
    decisions = [dict(row) for row in repo.decisions(run_id)]
    deps = [dict(row) for row in repo.deps(run_id)]
    metrics = repo.metrics(run_id)
    by_node = {node["id"]: node for node in nodes}
    for node in nodes:
        node["gates"] = [gate for gate in gates if gate["node_id"] == node["id"] and gate["verdict"]]
        node["artifacts"] = [item for item in artifacts if item["node_id"] == node["id"]]
        node["decisions"] = [item for item in decisions if item["node_id"] == node["id"]]
        node["waiting_on"] = [
            {"node_key": dep["depends_on"], "status": dep["depends_status"]}
            for dep in deps
            if dep["node_id"] == node["id"] and dep["depends_status"] != "succeeded"
        ]
    explain = explain_run(run, nodes, approvals, events)
    return {
        "run": run,
        "nodes": nodes,
        "approvals": approvals,
        "events": events,
        "metrics": dict(metrics) if metrics else None,
        "explain": explain,
        "nodes_by_id": {str(key): value["node_key"] for key, value in by_node.items()},
    }


def reliability(conn) -> dict:
    rows = conn.execute("SELECT id, status FROM runs").fetchall()
    finished = [row for row in rows if row["status"] != "running"]
    succeeded = sum(1 for row in finished if _reached_release(conn, row))
    rate = None if not finished else succeeded / len(finished)
    return {"finished": len(finished), "succeeded": succeeded, "success_rate": rate}


def _reached_release(conn, row) -> bool:
    if row["status"] == "succeeded":
        return True
    if row["status"] != "blocked":
        return False
    return conn.execute(
        """
        SELECT 1 FROM approvals
        WHERE run_id = ? AND purpose = 'release' AND status = 'pending'
        """,
        (row["id"],),
    ).fetchone() is not None


def list_runs(conn):
    repo = Repository(conn)
    listed = []
    for run_id in repo.run_ids():
        snap = snapshot(conn, run_id)
        listed.append({
            "id": snap["run"]["id"],
            "scenario": snap["run"]["scenario"],
            "status": snap["run"]["status"],
            "goal": snap["run"]["input"].get("goal", ""),
            "headline": snap["explain"]["headline"],
            "here": snap["explain"]["here"],
        })
    return listed


def explain_run(run, nodes, approvals, events):
    by_key = {node["node_key"]: node for node in nodes}
    pending = [item for item in approvals if item["status"] == "pending"]
    retries = sum(1 for event in events if event["event_type"] == "retry")
    status = run["status"]
    accepted = next((item for item in pending if str(item["purpose"]).startswith("accept_")), None)
    if status == "blocked" and accepted:
        stage = accepted["purpose"].replace("accept_", "", 1)
        return {
            "here": stage,
            "headline": "Waiting on you.",
            "detail": f"Review the {stage} artifact before the next stage starts.",
        }
    if status == "blocked" and any(item["purpose"] == "resolve_ambiguity" for item in pending):
        return {
            "here": "requirement",
            "headline": "Waiting on you.",
            "detail": "The request is ambiguous, so requirement failed its exit gate. The engine will not guess. Approve an interpretation, then it continues. Design has not started.",
        }
    if status == "blocked" and any(item["purpose"] == "release" for item in pending):
        return {
            "here": "release",
            "headline": "Waiting on you.",
            "detail": "Tasks were split, implemented, checked, and repaired if needed. Release cannot start until you approve. Reject rolls the diff back and stops the run.",
        }
    if status == "stopped" and by_key.get("requirement", {}).get("status") == "pending":
        return {
            "here": "requirement",
            "headline": "Safe-stop.",
            "detail": "The run was stopped before any stage started.",
        }
    if status == "stopped":
        failed = next(
            (key for key in ("test", "lint", "fix", "implement", "tasks", "docs") if by_key.get(key, {}).get("status") == "failed"),
            None,
        )
        if failed:
            detail = f"{failed.title()} failed. Implement was sent back {retries} time(s), then the budget was spent. The engine halted. It did not restart requirement."
        else:
            failed = "implement"
            detail = "A revision invalidated a stage that had no attempts left. The engine halted. It did not restart requirement."
        return {
            "here": failed,
            "headline": "Safe-stop.",
            "detail": detail,
        }
    if status == "rolled_back":
        return {
            "here": "release",
            "headline": "Rolled back.",
            "detail": "You rejected release. Nothing shipped. The earlier artifacts are still in the log.",
        }
    if status == "succeeded":
        return {
            "here": "release",
            "headline": "Done.",
            "detail": "Every stage exited, and you approved release.",
        }
    if status == "failed":
        failed = next((node for node in nodes if node["status"] == "failed"), None)
        key = failed["node_key"] if failed else "requirement"
        return {
            "here": key,
            "headline": "Stopped on a failed gate.",
            "detail": "This failure is not a retry. Open the red stage to see which gate rejected it.",
        }
    running = next((node for node in nodes if node["status"] == "running"), None)
    pending_node = next((node for node in nodes if node["status"] == "pending"), None)
    here = (running or pending_node or {"node_key": "requirement"})["node_key"]
    return {
        "here": here,
        "headline": "In progress.",
        "detail": "The scheduler is on a stage whose dependencies have already succeeded.",
    }


def audit_trail(conn, run_id: int):
    repo = Repository(conn)
    run = repo.get_run(run_id)
    if run is None:
        return None
    nodes = {row["node_key"]: dict(row) for row in repo.nodes(run_id)}
    events = repo.events(run_id)
    gates = [dict(row) for row in repo.gate_results(run_id)]
    artifacts = repo.artifacts(run_id)
    decisions = [dict(row) for row in repo.decisions(run_id)]
    parents = _decision_parents(conn, [item["id"] for item in decisions])
    approvals = [dict(row) for row in repo.approvals(run_id)]
    metrics = dict(repo.metrics(run_id) or {})
    metrics["mttr_ms"] = _mttr(conn, run_id)
    by_node_events = {}
    for event in events:
        by_node_events.setdefault(event["node_key"], []).append(event)
    stages = []
    for node_key, _max, _approval, _exhaust in NODES:
        node = nodes.get(node_key)
        if node is None:
            continue
        node_artifacts = [item for item in artifacts if item["node_id"] == node["id"]]
        latest = node_artifacts[-1] if node_artifacts else None
        stages.append({
            "node_key": node_key,
            "status": node["status"],
            "attempt": node["attempt"],
            "decisions": [
                {
                    "id": item["id"],
                    "summary": item["summary"],
                    "rationale": item["rationale"],
                    "parents": parents.get(item["id"], []),
                    "created_at": item["created_at"],
                }
                for item in decisions
                if item["node_id"] == node["id"]
            ],
            "gates": [
                {
                    "phase": gate["phase"],
                    "gate_key": gate["gate_key"],
                    "verdict": gate["verdict"],
                    "reason": gate["reason"],
                    "attempt": gate["attempt"],
                }
                for gate in gates
                if gate["node_id"] == node["id"] and gate["verdict"]
            ],
            "artifact": None if latest is None else {
                "id": latest["id"],
                "kind": latest["kind"],
                "created_by": latest["created_by"],
                "created_at": latest["created_at"],
                "summary": _artifact_line(latest["body"]),
            },
            "events": [
                {
                    "event_type": event["event_type"],
                    "actor": event["actor"],
                    "attempt": event["attempt"],
                    "occurred_at": event["occurred_at"],
                    "by": (event.get("payload") or {}).get("by"),
                }
                for event in by_node_events.get(node_key, [])
            ],
        })
    payload = json.loads(run["input_json"])
    return {
        "run": {
            "id": run["id"],
            "scenario": run["scenario"],
            "status": run["status"],
            "goal": payload.get("goal", ""),
            "started_at": run["started_at"],
            "finished_at": run["finished_at"],
        },
        "metrics": metrics,
        "approvals": approvals,
        "stages": stages,
        "events": [
            {
                "event_type": event["event_type"],
                "node_key": event["node_key"],
                "actor": event["actor"],
                "attempt": event["attempt"],
                "occurred_at": event["occurred_at"],
            }
            for event in events
        ],
    }


def _decision_parents(conn, ids):
    if not ids:
        return {}
    marks = ",".join("?" for _ in ids)
    rows = conn.execute(
        f"SELECT decision_id, parent_decision_id FROM decision_parents WHERE decision_id IN ({marks})",
        ids,
    ).fetchall()
    found = {item: [] for item in ids}
    for row in rows:
        found[row["decision_id"]].append(row["parent_decision_id"])
    return found


def _mttr(conn, run_id: int):
    row = conn.execute("SELECT mttr_ms FROM mttr WHERE run_id = ?", (run_id,)).fetchone()
    if row is None:
        return None
    return row["mttr_ms"]


def _artifact_line(body) -> str:
    if not isinstance(body, dict):
        return ""
    if "intent" in body:
        return str(body.get("intent") or "")
    if "tasks" in body:
        ids = [item.get("id") for item in body["tasks"] if isinstance(item, dict) and item.get("id")]
        return "tasks " + ", ".join(ids)
    if "files" in body:
        paths = [item.get("path") for item in body["files"] if isinstance(item, dict) and item.get("path")]
        return "files " + ", ".join(paths)
    if "impacted" in body:
        names = []
        for item in body["impacted"]:
            names.append(item.get("path") if isinstance(item, dict) else str(item))
        return "impacted " + ", ".join(names)
    if "passed" in body:
        if body.get("passed"):
            return "passed"
        return "failed: " + ", ".join(body.get("failures") or [])
    if "documents" in body:
        return "docs " + ", ".join(str(item) for item in body["documents"])
    if "risks" in body:
        return "risks " + "; ".join(str(item) for item in body["risks"])
    if "api" in body:
        return "api and decisions"
    return ""


def render_audit(trail, runs) -> bytes:
    title = "Audit"
    if trail is None:
        body = "<p>Unknown run.</p>"
    else:
        body = _audit_body(trail)
    links = "".join(
        f'<a href="/audit/{item["id"]}">#{item["id"]} {html.escape(item["scenario"])} {html.escape(item["status"])}</a>'
        for item in runs
    )
    page = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>{title}</title>
  <style>
    body {{ margin: 0; color: #1c1915; background: #f3efe6; font: 16px/1.45 "Avenir Next", "Segoe UI", sans-serif; }}
    header, main {{ padding: 20px 24px; }}
    header {{ background: #fffdf8; border-bottom: 1px solid #ddd4c6; }}
    a {{ color: #1f4e46; }}
    h1 {{ margin: 4px 0 8px; }}
    .runs, .stage {{ display: grid; gap: 8px; }}
    .runs {{ margin: 12px 0 24px; }}
    .stage, .metric {{ border: 1px solid #ddd4c6; background: #fffdf8; border-radius: 8px; padding: 12px; margin-bottom: 12px; }}
    .meta {{ color: #6f675e; font-size: 13px; }}
    h2 {{ margin: 0 0 8px; font-size: 18px; }}
  </style>
</head>
<body>
  <header>
    <p class="meta"><a href="/">Orchestrator</a></p>
    <h1>Audit</h1>
    <div class="runs">{links}</div>
  </header>
  <main>{body}</main>
</body>
</html>
"""
    return page.encode()


def _rate_line(item) -> str:
    if not item or not item.get("finished"):
        return "Success rate none"
    rate = item["success_rate"]
    percent = "none" if rate is None else f"{round(rate * 100)}%"
    return f"Success rate {percent} ({item['succeeded']}/{item['finished']} reached release)"


def _audit_body(trail) -> str:
    run = trail["run"]
    metrics = trail["metrics"]
    lines = [
        "<section class='metric'>",
        f"<h2>Run {run['id']} {html.escape(run['scenario'])} {html.escape(run['status'])}</h2>",
        f"<p>{html.escape(run['goal'])}</p>",
        "<p class='meta'>{rate}</p>".format(rate=html.escape(_rate_line(trail.get("reliability")))),
        "<p class='meta'>started {started} finished {finished} retries {retries} rollbacks {rollbacks} latency {latency} mttr {mttr}</p>".format(
            started=html.escape(str(run["started_at"] or "")),
            finished=html.escape(str(run["finished_at"] or "open")),
            retries=metrics.get("retries"),
            rollbacks=metrics.get("rollbacks"),
            latency=metrics.get("e2e_latency_ms"),
            mttr=metrics.get("mttr_ms") if metrics.get("mttr_ms") is not None else "none",
        ),
        "</section>",
    ]
    if trail["approvals"]:
        lines.append("<section class='stage'><h2>Approvals</h2>")
        for item in trail["approvals"]:
            who = item.get("decided_by") or "pending"
            lines.append(
                f"<p>{html.escape(item['purpose'])} {html.escape(item['status'])} by {html.escape(str(who))}</p>"
            )
        lines.append("</section>")
    for stage in trail["stages"]:
        lines.append("<section class='stage'>")
        lines.append(
            f"<h2>{html.escape(stage['node_key'])}</h2>"
            f"<p class='meta'>{html.escape(stage['status'])} attempt {stage['attempt']}</p>"
        )
        artifact = stage["artifact"]
        for event in stage["events"]:
            if event["event_type"] == "artifact_written" and event["actor"] == "human":
                who = event.get("by") or "a human"
                lines.append(
                    f"<p>revised by {html.escape(str(who))} at {html.escape(event['occurred_at'] or '')}</p>"
                )
        if artifact:
            lines.append(
                f"<p>{html.escape(artifact['kind'])} by {html.escape(artifact['created_by'])}: "
                f"{html.escape(artifact['summary'])}</p>"
            )
        for decision in stage["decisions"]:
            parents = ", ".join(str(item) for item in decision["parents"]) or "none"
            lines.append(
                f"<p>decision {decision['id']} follows {html.escape(parents)}. "
                f"{html.escape(decision['summary'])} {html.escape(decision['rationale'])}</p>"
            )
        for gate in stage["gates"]:
            lines.append(
                f"<p class='meta'>{html.escape(gate['phase'])} {html.escape(gate['gate_key'])} "
                f"{html.escape(gate['verdict'])} — {html.escape(gate['reason'] or '')}</p>"
            )
        lines.append("</section>")
    return "\n".join(lines)


def start_scenario(engine, name):
    path = SCENARIOS / f"{name}.json"
    data = json.loads(path.read_text())
    run_id = engine.start(data["scenario"], data["input"], approvals=data.get("approvals"))
    engine.drive(run_id)
    return run_id


class APIError(Exception):
    def __init__(self, status: int, message: str):
        self.status = status
        self.message = message


class StartBody(BaseModel):
    scenario: str


class ApproveBody(BaseModel):
    purpose: str
    by: str = "you"
    comment: str | None = None
    reject: bool = False
    resume: bool = False


class ReviseBody(BaseModel):
    node: str
    body: dict
    by: str = "you"


class _Server:
    def __init__(self, config):
        self._server = uvicorn.Server(config)
        self._thread = threading.Thread(target=self._server.run, daemon=True)
        self.server_address = ("127.0.0.1", config.port)
        self._thread.start()
        deadline = time.time() + 5
        while not self._server.started and time.time() < deadline:
            time.sleep(0.01)
        if not self._server.started:
            raise RuntimeError("server did not start")

    def serve_forever(self):
        self._thread.join()

    def shutdown(self):
        self._server.should_exit = True

    def server_close(self):
        self.shutdown()


def create_app(db_path, workspace_root="workspaces", agent="auto") -> FastAPI:
    app = FastAPI(title="Orchestrator", version="0.1.0")

    def chosen():
        return agent if hasattr(agent, "run") else select_agent(agent)

    def engine_call(fn):
        conn = connect(db_path)
        try:
            return fn(Engine(conn, chosen(), workspace_root))
        finally:
            conn.close()

    def with_conn(fn):
        conn = connect(db_path)
        try:
            return fn(conn)
        finally:
            conn.close()

    def call(fn):
        try:
            return fn()
        except (OrchestratorError, KeyError, FileNotFoundError, json.JSONDecodeError, IntegrityError) as exc:
            raise APIError(400, str(exc)) from exc
        except Exception as exc:
            raise APIError(400, str(exc)) from exc

    @app.exception_handler(APIError)
    def api_error(request, exc: APIError):
        return JSONResponse({"error": exc.message}, status_code=exc.status)

    @app.get("/", response_class=HTMLResponse)
    def home():
        return PAGE.read_text()

    @app.get("/audit", response_class=HTMLResponse)
    def audit_index():
        runs = with_conn(list_runs)
        trail = with_conn(lambda conn: audit_trail(conn, runs[0]["id"])) if runs else None
        if trail is not None:
            trail["reliability"] = with_conn(reliability)
        return render_audit(trail, runs).decode()

    @app.get("/audit/{run_id}", response_class=HTMLResponse)
    def audit_run(run_id: int):
        trail = with_conn(lambda conn: audit_trail(conn, run_id))
        runs = with_conn(list_runs)
        if trail is not None:
            trail["reliability"] = with_conn(reliability)
        status = 200 if trail else 404
        return HTMLResponse(render_audit(trail, runs).decode(), status_code=status)

    @app.get("/api/runs")
    def list_api_runs():
        return with_conn(lambda conn: {"runs": list_runs(conn), "reliability": reliability(conn)})

    @app.post("/api/runs")
    def start_run(body: StartBody):
        run_id = call(lambda: engine_call(lambda engine: start_scenario(engine, body.scenario)))
        return _snap(with_conn, run_id)

    @app.get("/api/runs/{run_id}")
    def get_run(run_id: int):
        return _snap(with_conn, run_id)

    @app.get("/api/runs/{run_id}/audit")
    def get_audit(run_id: int):
        trail = with_conn(lambda conn: audit_trail(conn, run_id))
        if trail is None:
            raise APIError(404, "unknown run")
        return trail

    @app.post("/api/runs/{run_id}/approve")
    def approve_run(run_id: int, body: ApproveBody, background: BackgroundTasks):
        def act(engine):
            engine.approve(
                run_id,
                body.purpose,
                body.by,
                reject=body.reject,
                comment=body.comment,
            )
        call(lambda: engine_call(act))
        if body.resume and not body.reject:
            background.add_task(engine_call, lambda engine: engine.resume(run_id))
        return _snap(with_conn, run_id)

    @app.post("/api/runs/{run_id}/revise")
    def revise_run(run_id: int, body: ReviseBody, background: BackgroundTasks):
        call(lambda: engine_call(lambda engine: engine.revise(run_id, body.node, body.body, by=body.by)))
        background.add_task(engine_call, lambda engine: engine.drive(run_id))
        return _snap(with_conn, run_id)

    @app.post("/api/runs/{run_id}/resume")
    def resume_run(run_id: int):
        call(lambda: engine_call(lambda engine: engine.resume(run_id)))
        return _snap(with_conn, run_id)

    @app.post("/api/runs/{run_id}/stop")
    def stop_run(run_id: int):
        call(lambda: engine_call(lambda engine: engine.safe_stop(run_id)))
        return _snap(with_conn, run_id)

    return app


def _snap(with_conn, run_id: int):
    snap = with_conn(lambda conn: snapshot(conn, run_id))
    if snap is None:
        raise APIError(404, "unknown run")
    return snap


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def make_server(db_path, port=0, workspace_root="workspaces", agent="auto"):
    if not port:
        port = _free_port()
    app = create_app(db_path, workspace_root, agent)
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    return _Server(config)


def seed_examples(db_path, workspace_root="workspaces") -> None:
    conn = connect(db_path)
    try:
        count = Repository(conn).count_runs()
        if count:
            return
        stopped = Engine(conn, FakeAgent(test_fails=10), workspace_root)
        run_id = stopped.start("greenfield", {"goal": "Show the retry cap, then safe-stop."})
        stopped.drive(run_id)
        engine = Engine(conn, workspace_root=workspace_root)
        for name in ("ambiguous", "greenfield"):
            start_scenario(engine, name)
        example = Path(workspace_root) / "_example"
        example.mkdir(parents=True, exist_ok=True)
        (example / "app.py").write_text("VALUE = 1\n\nif __name__ == '__main__':\n    print(VALUE)\n")
        (example / "keep.py").write_text("KEEP = 1\n")
        (example / "test_app.py").write_text("def test_ok():\n    assert True\n")
        run_id = engine.start(
            "brownfield",
            {"goal": "Add link expiry and reject expired redirects.", "base": str(example)},
        )
        engine.drive(run_id)
    finally:
        conn.close()


def serve(db_path, port=8765, open_browser=True, workspace_root="workspaces", agent="auto") -> None:
    load_dotenv()
    seed_examples(db_path, workspace_root)
    server = make_server(db_path, port, workspace_root, agent)
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    print(url)
    if open_browser:
        threading.Timer(0.2, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
