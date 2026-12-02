import json
import subprocess
import sys
from pathlib import Path

import pytest

from orch.agents import FakeAgent, StageContext, StageResult
from orch.db import IntegrityError, connect
from orch.engine import Engine
from orch.openai_agent import OpenAIAgent

ROOT = Path(__file__).resolve().parents[1]


def statuses(engine, run_id):
    return {node["node_key"]: node["status"] for node in engine.status(run_id)["nodes"]}


def new_engine(tmp_path, agent=None):
    return Engine(connect(), agent, workspace_root=tmp_path)


def test_release_waits_for_both_branches(tmp_path):
    agent = FakeAgent()
    engine = new_engine(tmp_path, agent)
    run_id = engine.start("greenfield", {"goal": "shorten"})
    assert engine.drive(run_id) == "blocked"
    assert "release" not in agent.calls
    assert "tasks" in agent.calls
    assert agent.seen == ["service", "tests"]
    assert "fix" not in agent.calls
    assert "lint" not in agent.calls
    assert "test" not in agent.calls
    state = statuses(engine, run_id)
    assert state["fix"] == "succeeded"
    assert state["lint"] == "succeeded"
    assert state["docs"] == "succeeded"
    assert state["test"] == "succeeded"
    assert state["release"] == "pending"
    approvals = engine.status(run_id)["approvals"]
    assert approvals == [{"purpose": "release", "status": "pending", "comment": None, "decided_by": None}]


def test_tasks_run_in_dependency_order_and_pass_files(tmp_path):
    class Reversed(FakeAgent):
        def __init__(self):
            super().__init__()
            self.files = {}

        def run(self, ctx):
            if ctx.node_key == "tasks":
                return StageResult(
                    {
                        "tasks": [
                            {
                                "id": "tests",
                                "title": "Tests",
                                "brief": "Write test_shortener.py.",
                                "depends_on": ["service"],
                            },
                            {
                                "id": "service",
                                "title": "Service",
                                "brief": "Write shortener.py with shorten and a __main__.",
                                "depends_on": [],
                            },
                        ]
                    },
                    "tests listed first",
                    "service still has to run first",
                )
            if ctx.node_key == "implement":
                self.files[ctx.task["id"]] = [item["path"] for item in ctx.files]
            return super().run(ctx)

    agent = Reversed()
    engine = new_engine(tmp_path, agent)
    run_id = engine.start("greenfield", {"goal": "shorten"})
    assert engine.drive(run_id) == "blocked"
    assert agent.seen == ["service", "tests"]
    assert agent.files["service"] == []
    assert agent.files["tests"] == ["shortener.py"]
    body = engine.repo.conn.execute(
        """
        SELECT a.body FROM artifacts a
        JOIN nodes n ON n.id = a.node_id
        WHERE n.run_id = ? AND n.node_key = 'implement'
        ORDER BY a.id DESC LIMIT 1
        """,
        (run_id,),
    ).fetchone()["body"]
    assert json.loads(body)["waves"] == [["service"], ["tests"]]


def test_task_cycle_fails_the_gate(tmp_path):
    class Cycle(FakeAgent):
        def run(self, ctx):
            if ctx.node_key == "tasks":
                return StageResult(
                    {
                        "tasks": [
                            {"id": "a", "brief": "one", "depends_on": ["b"]},
                            {"id": "b", "brief": "two", "depends_on": ["a"]},
                        ]
                    },
                    "cycle",
                    "cannot sequence",
                )
            return super().run(ctx)

    engine = new_engine(tmp_path, Cycle())
    run_id = engine.start("greenfield", {"goal": "shorten"})
    assert engine.drive(run_id) == "failed"
    assert statuses(engine, run_id)["tasks"] == "failed"
    assert statuses(engine, run_id)["implement"] == "pending"


def test_empty_task_list_fails_the_gate(tmp_path):
    class EmptyTasks(FakeAgent):
        def run(self, ctx):
            if ctx.node_key == "tasks":
                return StageResult({"tasks": []}, "no split", "nothing to hand off")
            return super().run(ctx)

    engine = new_engine(tmp_path, EmptyTasks())
    run_id = engine.start("greenfield", {"goal": "shorten"})
    assert engine.drive(run_id) == "failed"
    assert statuses(engine, run_id)["tasks"] == "failed"
    assert statuses(engine, run_id)["implement"] == "pending"


def test_fix_repairs_a_failed_check_and_sees_the_failure(tmp_path):
    class RepairsOnce(FakeAgent):
        def __init__(self):
            super().__init__(test_fails=1)
            self.failures = []

        def run(self, ctx):
            if ctx.node_key == "fix":
                self.failures.append(ctx.failure)
                self.test_fails = 0
            return super().run(ctx)

    agent = RepairsOnce()
    engine = new_engine(tmp_path, agent)
    run_id = engine.start("greenfield", {"goal": "shorten"})
    assert engine.drive(run_id) == "blocked"
    assert agent.failures
    assert "pytest failed" in agent.failures[0]
    assert agent.calls.count("implement") == 2
    assert agent.calls.count("fix") == 1
    assert (tmp_path / str(run_id) / "test_shortener.py").read_text().startswith("from shortener")


def test_missing_outputs_are_repaired(tmp_path):
    class OmitsThenAdds(FakeAgent):
        def run(self, ctx):
            if ctx.node_key == "implement":
                return StageResult(
                    {
                        "files": [
                            {
                                "path": "server.py",
                                "content": "VALUE = 1\n\nif __name__ == '__main__':\n    print(1)\n",
                            },
                            {"path": "test_server.py", "content": "def test_ok():\n    assert True\n"},
                        ]
                    },
                    "wrote the app",
                    "left the schema out",
                )
            if ctx.node_key == "fix":
                assert "missing api schema" in ctx.failure
                assert "missing integration test" in ctx.failure
                return StageResult(
                    {
                        "files": [
                            {
                                "path": "server.py",
                                "content": "VALUE = 1\n\nif __name__ == '__main__':\n    print(1)\n",
                            },
                            {"path": "test_server.py", "content": "def test_ok():\n    assert True\n"},
                            {
                                "path": "test_integration_server.py",
                                "content": "def test_integration_ok():\n    assert True\n",
                            },
                            {"path": "schema.sql", "content": "CREATE TABLE links (code TEXT PRIMARY KEY);\n"},
                        ]
                    },
                    "added the missing files",
                    "the test gate named them",
                )
            return super().run(ctx)

    engine = new_engine(tmp_path, OmitsThenAdds())
    run_id = engine.start("greenfield", {"goal": "shorten"})
    assert engine.drive(run_id) == "blocked"
    root = tmp_path / str(run_id)
    assert (root / "schema.sql").is_file()
    assert (root / "test_integration_server.py").is_file()


def test_policy_failure_is_repaired(tmp_path):
    class LeaksThenFixes(FakeAgent):
        def run(self, ctx):
            if ctx.node_key == "implement":
                return StageResult(
                    {
                            "files": [
                                {
                                    "path": "server.py",
                                    "content": "KEY = 'sk-live'\n\nif __name__ == '__main__':\n    print(1)\n",
                                },
                                {"path": "test_server.py", "content": "def test_ok():\n    assert True\n"},
                                {"path": "test_integration_server.py", "content": "def test_integration_ok():\n    assert True\n"},
                                {"path": "schema.sql", "content": "CREATE TABLE links (code TEXT PRIMARY KEY);\n"},
                            ]
                    },
                    "wrote a secret",
                    "should not ship",
                )
            if ctx.node_key == "fix" and ctx.failure:
                return StageResult(
                    {
                            "files": [
                                {
                                    "path": "server.py",
                                    "content": "VALUE = 1\n\nif __name__ == '__main__':\n    print(1)\n",
                                },
                                {"path": "test_server.py", "content": "def test_ok():\n    assert True\n"},
                                {"path": "test_integration_server.py", "content": "def test_integration_ok():\n    assert True\n"},
                                {"path": "schema.sql", "content": "CREATE TABLE links (code TEXT PRIMARY KEY);\n"},
                            ]
                    },
                    "removed the secret",
                    "policy rejected the key",
                )
            return super().run(ctx)

    engine = new_engine(tmp_path, LeaksThenFixes())
    run_id = engine.start("greenfield", {"goal": "shorten"})
    assert engine.drive(run_id) == "blocked"
    verdicts = [
        row["verdict"]
        for row in engine.repo.gate_results(run_id)
        if row["gate_key"] == "policy_clean" and row["verdict"]
    ]
    assert "fail" in verdicts
    assert "pass" in verdicts
    assert "sk-live" not in (tmp_path / str(run_id) / "server.py").read_text()


def test_compliance_failure_stops_the_lint_gate(tmp_path):
    class CollectsEmail(FakeAgent):
        def run(self, ctx):
            if ctx.node_key in ("implement", "fix"):
                return StageResult(
                    {
                        "files": [
                            {
                                "path": "server.py",
                                "content": "email = 'a@b.c'\n\nif __name__ == '__main__':\n    print(1)\n",
                            },
                            {"path": "test_server.py", "content": "def test_ok():\n    assert True\n"},
                        ]
                    },
                    "stored an email",
                    "the requirement did not ask for it",
                )
            return super().run(ctx)

    engine = new_engine(tmp_path, CollectsEmail())
    run_id = engine.start("greenfield", {"goal": "shorten"})
    assert engine.drive(run_id) == "stopped"
    verdicts = [
        row["verdict"]
        for row in engine.repo.gate_results(run_id)
        if row["gate_key"] == "compliance_clean" and row["verdict"]
    ]
    assert "fail" in verdicts
    assert "pass" not in verdicts


def test_unchanged_repair_is_sent_back(tmp_path):
    class NoopThenFix(FakeAgent):
        def __init__(self):
            super().__init__(test_fails=1)
            self.notes = []

        def run(self, ctx):
            if ctx.node_key == "fix" and ctx.failure:
                self.notes.append(ctx.failure)
                if len(self.notes) == 1:
                    return StageResult(
                        {"files": list(ctx.files)},
                        "added @Autowired",
                        "annotated the constructor",
                    )
                self.test_fails = 0
            return super().run(ctx)

    agent = NoopThenFix()
    engine = new_engine(tmp_path, agent)
    run_id = engine.start("greenfield", {"goal": "shorten"})
    assert engine.drive(run_id) == "blocked"
    assert len(agent.notes) == 2
    assert "unchanged file content" in agent.notes[1]
    assert (tmp_path / str(run_id) / "test_shortener.py").read_text().startswith("from shortener")


def test_fix_prompt_includes_the_failed_test_not_the_smoke(tmp_path, monkeypatch):
    seen = {"n": 0}

    def fake_check(kind, workspace, allowed_text=""):
        if kind == "lint":
            return StageResult({"passed": True, "failures": [], "commands": []}, "lint passed", "clean")
        seen["n"] += 1
        if seen["n"] == 1:
            return StageResult(
                {
                    "passed": False,
                    "failures": ["npm test failed"],
                    "commands": [
                        {"name": "npm install", "code": 0, "output": ""},
                        {"name": "npm test", "code": 124, "output": "listen EADDRINUSE port 3000"},
                        {"name": "npm start", "code": 0, "output": "accepted a request"},
                    ],
                },
                "test failed",
                "npm test failed",
            )
        return StageResult({"passed": True, "failures": [], "commands": []}, "test passed", "clean")

    monkeypatch.setattr("orch.engine.run_check", fake_check)
    failure = {}

    class Capture(FakeAgent):
        def run(self, ctx):
            if ctx.node_key == "fix" and ctx.failure:
                failure["text"] = ctx.failure
                self.test_fails = 0
                result = super().run(ctx)
                result.body["files"][0]["content"] += "\n# repaired\n"
                return result
            return super().run(ctx)

    engine = new_engine(tmp_path, Capture())
    run_id = engine.start("greenfield", {"goal": "shorten"})
    assert engine.drive(run_id) == "blocked"
    posted = {}

    def post(url, headers, payload):
        posted["content"] = payload["messages"][1]["content"]
        body = {"files": [{"path": "server.js", "content": "ok"}]}
        return {"choices": [{"message": {"content": json.dumps({"body": body, "summary": "fixed", "rationale": "closed the port"})}}]}

    OpenAIAgent(api_key="sk-test", post=post).run(
        StageContext(run_id, "fix", 2, "greenfield", {"goal": "shorten"}, {}, (), failure=failure["text"])
    )
    assert "npm test exited 124" in posted["content"]
    assert "EADDRINUSE" in posted["content"]
    assert "accepted a request" not in posted["content"]
    assert "Do not listen at import" in posted["content"]


def test_greenfield_completes_after_approval(tmp_path):
    engine = new_engine(tmp_path)
    run_id = engine.start("greenfield", {"goal": "shorten"})
    assert engine.drive(run_id) == "blocked"
    engine.approve(run_id, "release", "reviewer")
    assert engine.resume(run_id) == "succeeded"
    assert statuses(engine, run_id)["release"] == "succeeded"


def test_ambiguous_stops_until_interpretation(tmp_path):
    engine = new_engine(tmp_path)
    run_id = engine.start("ambiguous", {"goal": "make links safer", "ambiguous": True})
    assert engine.drive(run_id) == "blocked"
    assert engine.status(run_id)["approvals"][0]["purpose"] == "resolve_ambiguity"
    assert engine.resume(run_id) == "blocked"
    engine.approve(run_id, "resolve_ambiguity", "reviewer", comment="reject non-http")
    assert engine.resume(run_id) == "blocked"
    purposes = [item["purpose"] for item in engine.status(run_id)["approvals"]]
    assert purposes == ["resolve_ambiguity", "release"]
    assert statuses(engine, run_id)["requirement"] == "succeeded"


def test_retry_cap_safe_stops_without_restarting_requirement(tmp_path):
    agent = FakeAgent(test_fails=10)
    engine = new_engine(tmp_path, agent)
    run_id = engine.start("greenfield", {"goal": "shorten"})
    assert engine.drive(run_id) == "stopped"
    counts = dict(
        engine.repo.conn.execute(
            """
            SELECT n.node_key, COUNT(a.id) AS n
            FROM nodes n
            LEFT JOIN artifacts a ON a.node_id = n.id
            WHERE n.run_id = ?
            GROUP BY n.node_key
            """,
            (run_id,),
        )
    )
    assert counts["implement"] == 1
    assert counts["fix"] == 4
    assert counts["requirement"] == 1
    assert agent.calls.count("tasks") == 1
    assert agent.calls.count("implement") == 2
    assert agent.calls.count("fix") == 3
    retries = engine.repo.conn.execute(
        "SELECT COUNT(*) AS n FROM events WHERE run_id = ? AND event_type = 'retry'",
        (run_id,),
    ).fetchone()["n"]
    assert retries == 3


def test_agent_cannot_approve(tmp_path):
    engine = new_engine(tmp_path)
    run_id = engine.start("greenfield", {"goal": "shorten"})
    engine.drive(run_id)
    with pytest.raises(IntegrityError, match="agent cannot decide"):
        engine.approve(run_id, "release", "agent")
    assert engine.status(run_id)["approvals"][0]["status"] == "pending"


def test_safe_stop_prevents_start(tmp_path):
    engine = new_engine(tmp_path)
    run_id = engine.start("greenfield", {"goal": "shorten"})
    assert engine.safe_stop(run_id) == "stopped"
    assert engine.drive(run_id) == "stopped"
    assert statuses(engine, run_id)["requirement"] == "pending"


def test_release_rejection_rolls_back(tmp_path):
    engine = new_engine(tmp_path)
    run_id = engine.start("greenfield", {"goal": "shorten"})
    engine.drive(run_id)
    engine.approve(run_id, "release", "reviewer", reject=True)
    assert engine.status(run_id)["run"]["status"] == "rolled_back"
    rollbacks = engine.repo.conn.execute(
        "SELECT COUNT(*) AS n FROM events WHERE run_id = ? AND event_type = 'rollback'",
        (run_id,),
    ).fetchone()["n"]
    assert rollbacks == 1
    assert statuses(engine, run_id)["release"] == "pending"


def test_partial_replan_keeps_upstream(tmp_path):
    engine = new_engine(tmp_path)
    run_id = engine.start("greenfield", {"goal": "shorten"})
    assert engine.drive(run_id) == "blocked"
    engine.revise(
        run_id,
        "design",
        {"api": ["POST /v1/links"], "decisions": ["add expiry"], "impacted": ["links"]},
    )
    state = statuses(engine, run_id)
    assert state["requirement"] == "succeeded"
    assert state["design"] == "succeeded"
    assert state["implement"] == "pending"
    assert state["docs"] == "pending"
    assert state["test"] == "pending"
    invalidated = {
        row["node_key"]
        for row in engine.repo.conn.execute(
            """
            SELECT n.node_key
            FROM events e
            JOIN nodes n ON n.id = e.node_id
            WHERE e.run_id = ? AND e.event_type = 'invalidated'
            """,
            (run_id,),
        )
    }
    assert "requirement" not in invalidated
    assert "design" not in invalidated
    assert "implement" in invalidated
    assert "docs" in invalidated
    payload = engine.repo.conn.execute(
        """
        SELECT e.payload
        FROM events e
        JOIN nodes n ON n.id = e.node_id
        WHERE e.run_id = ? AND n.node_key = 'design' AND e.event_type = 'artifact_written'
        ORDER BY e.id DESC LIMIT 1
        """,
        (run_id,),
    ).fetchone()["payload"]
    assert json.loads(payload)["by"] == "human"


def test_revise_resets_dependent_attempts(tmp_path):
    engine = new_engine(tmp_path)
    run_id = engine.start("greenfield", {"goal": "shorten"})
    assert engine.drive(run_id) == "blocked"
    before = engine.repo.conn.execute(
        "SELECT attempt, max_attempts FROM nodes WHERE run_id = ? AND node_key = 'implement'",
        (run_id,),
    ).fetchone()
    engine.repo.conn.execute(
        "UPDATE nodes SET attempt = max_attempts WHERE run_id = ? AND node_key = 'implement'",
        (run_id,),
    )
    engine.repo.conn.commit()
    engine.revise(
        run_id,
        "design",
        {"api": ["POST /v1/links"], "decisions": ["add expiry"]},
    )
    assert engine.status(run_id)["run"]["status"] != "stopped"
    attempt = engine.repo.conn.execute(
        "SELECT attempt, status, max_attempts FROM nodes WHERE run_id = ? AND node_key = 'implement'",
        (run_id,),
    ).fetchone()
    assert attempt["status"] == "pending"
    assert attempt["attempt"] == before["max_attempts"]
    assert attempt["max_attempts"] == before["max_attempts"] + before["max_attempts"]
    kept = engine.repo.conn.execute(
        "SELECT COUNT(*) AS n FROM artifacts WHERE run_id = ?",
        (run_id,),
    ).fetchone()["n"]
    assert kept >= 2


def test_revise_rejects_a_body_that_fails_the_gate(tmp_path):
    engine = new_engine(tmp_path)
    run_id = engine.start("greenfield", {"goal": "shorten"})
    assert engine.drive(run_id) == "blocked"
    with pytest.raises(Exception, match="missing api or decisions"):
        engine.revise(run_id, "design", {"decisions": ["add expiry"]})
    assert statuses(engine, run_id)["implement"] == "succeeded"
    invalidated = engine.repo.conn.execute(
        "SELECT COUNT(*) AS n FROM events WHERE run_id = ? AND event_type = 'invalidated'",
        (run_id,),
    ).fetchone()["n"]
    assert invalidated == 0


def _python_base(tmp_path):
    base = tmp_path / "base"
    base.mkdir()
    (base / "app.py").write_text("VALUE = 1\n\nif __name__ == '__main__':\n    print(VALUE)\n")
    (base / "keep.py").write_text("KEEP = 1\n")
    (base / "test_app.py").write_text("def test_ok():\n    assert True\n")
    (base / "test_integration_app.py").write_text("def test_integration_ok():\n    assert True\n")
    (base / "schema.sql").write_text("CREATE TABLE links (code TEXT PRIMARY KEY);\n")
    return base


def test_brownfield_overlays_a_change_and_keeps_the_rest(tmp_path):
    engine = new_engine(tmp_path)
    run_id = engine.start("brownfield", {"goal": "add expiry", "base": str(_python_base(tmp_path))})
    assert engine.drive(run_id) == "blocked"
    root = tmp_path / str(run_id)
    assert (root / "keep.py").read_text() == "KEEP = 1\n"
    assert "# expiry" in (root / "app.py").read_text()
    base = tmp_path / "base"
    assert (base / "keep.py").read_text() == "KEEP = 1\n"
    assert "# expiry" in (base / "app.py").read_text()
    kind = engine.repo.conn.execute(
        """
        SELECT a.kind, a.body
        FROM artifacts a
        JOIN nodes n ON n.id = a.node_id
        WHERE n.run_id = ? AND n.node_key = 'design'
        """,
        (run_id,),
    ).fetchone()
    assert kind["kind"] == "impact_analysis"
    assert "app.py" in json.loads(kind["body"])["impacted"]


def test_brownfield_rejects_an_impacted_path_that_is_not_in_the_tree(tmp_path):
    class Miss(FakeAgent):
        def run(self, ctx):
            if ctx.node_key == "design":
                return StageResult(
                    {"api": ["GET /x"], "decisions": ["x"], "impacted": ["missing.py"]},
                    "named a file that is not there",
                    "did not read the tree",
                )
            return super().run(ctx)

    engine = new_engine(tmp_path, Miss())
    base = _python_base(tmp_path)
    before = (base / "app.py").read_text()
    run_id = engine.start("brownfield", {"goal": "add expiry", "base": str(base)})
    assert engine.drive(run_id) == "failed"
    assert (base / "app.py").read_text() == before
    assert (base / "keep.py").read_text() == "KEEP = 1\n"


def test_docs_rejection_is_sent_back_with_the_reason(tmp_path):
    class NamesOnly(FakeAgent):
        def run(self, ctx):
            if ctx.node_key == "docs" and "missing documentation" not in (ctx.failure or ""):
                return StageResult({"documents": ["setup.md"]}, "named a file", "no content")
            return super().run(ctx)

    engine = new_engine(tmp_path, NamesOnly())
    run_id = engine.start("greenfield", {"goal": "shorten"})
    assert engine.drive(run_id) == "blocked"
    assert (tmp_path / str(run_id) / "setup.md").read_text().startswith("# Setup")


def test_brownfield_requires_a_base(tmp_path):
    engine = new_engine(tmp_path)
    with pytest.raises(Exception, match="base is missing"):
        engine.start("brownfield", {"goal": "add expiry"})


def test_events_are_append_only(tmp_path):
    engine = new_engine(tmp_path)
    run_id = engine.start("greenfield", {"goal": "shorten"})
    with pytest.raises(IntegrityError, match="append-only"):
        engine.repo.conn.execute("UPDATE events SET actor = 'human' WHERE run_id = ?", (run_id,))
    engine.repo.conn.rollback()


def test_implement_writes_the_workspace(tmp_path):
    engine = new_engine(tmp_path)
    run_id = engine.start("greenfield", {"goal": "shorten"})
    assert engine.drive(run_id) == "blocked"
    assert (tmp_path / str(run_id) / "shortener.py").read_text().startswith("def shorten")
    payload = engine.repo.conn.execute(
        """
        SELECT e.payload
        FROM events e
        JOIN nodes n ON n.id = e.node_id
        WHERE e.run_id = ? AND n.node_key = 'implement' AND e.event_type = 'node_succeeded'
        """,
        (run_id,),
    ).fetchone()["payload"]
    assert str(tmp_path / str(run_id)) in payload


def test_scenario_can_require_acceptance_after_requirement(tmp_path):
    engine = new_engine(tmp_path)
    run_id = engine.start("greenfield", {"goal": "shorten"}, approvals=["requirement"])
    assert engine.drive(run_id) == "blocked"
    state = statuses(engine, run_id)
    assert state["requirement"] == "succeeded"
    assert state["design"] == "pending"
    assert engine.status(run_id)["approvals"][0]["purpose"] == "accept_requirement"
    engine.approve(run_id, "accept_requirement", "reviewer")
    assert engine.resume(run_id) == "blocked"
    assert statuses(engine, run_id)["design"] == "succeeded"
    assert engine.status(run_id)["approvals"][-1]["purpose"] == "release"


def test_cli_greenfield(tmp_path):
    db = tmp_path / "orch.sqlite"
    base = [sys.executable, "-m", "orch", "--db", str(db), "--agent", "fake", "--workspace", str(tmp_path / "ws")]
    started = subprocess.run(
        base + ["run", "scenarios/greenfield.json"],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
    )
    assert started.returncode == 0, started.stderr
    assert started.stdout.splitlines()[0].endswith(" blocked")
    run_id = started.stdout.splitlines()[0].split()[0]
    accepted = subprocess.run(
        base + ["approve", run_id, "accept_requirement", "--by", "reviewer"],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
    )
    assert accepted.returncode == 0, accepted.stderr
    continued = subprocess.run(
        base + ["resume", run_id],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
    )
    assert continued.returncode == 0, continued.stderr
    assert continued.stdout.splitlines()[0].endswith(" blocked")
    approved = subprocess.run(
        base + ["approve", run_id, "release", "--by", "reviewer"],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
    )
    assert approved.returncode == 0, approved.stderr
    resumed = subprocess.run(
        base + ["resume", run_id],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
    )
    assert resumed.returncode == 0, resumed.stderr
    assert resumed.stdout.splitlines()[0].endswith(" succeeded")
