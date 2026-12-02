import json
import hashlib
from datetime import datetime, timezone

from orch.graph import DEPS, GATES, NODES


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def dumps(body) -> str:
    return json.dumps(body, sort_keys=True, separators=(",", ":"))


def digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


class Repository:
    def __init__(self, conn):
        self.conn = conn

    def commit(self) -> None:
        self.conn.commit()

    def rollback(self) -> None:
        self.conn.rollback()

    def insert_run(self, scenario: str, payload: dict) -> int:
        row = self.conn.execute(
            "INSERT INTO runs (scenario, input_json, started_at) VALUES (?, ?, ?) RETURNING id",
            (scenario, dumps(payload), utc_now()),
        ).fetchone()
        return row["id"]

    def get_run(self, run_id: int):
        return self.conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()

    def latest_run_id(self):
        return self.conn.execute("SELECT MAX(id) AS id FROM runs").fetchone()["id"]

    def count_runs(self) -> int:
        return self.conn.execute("SELECT COUNT(*) AS n FROM runs").fetchone()["n"]

    def run_ids(self):
        rows = self.conn.execute("SELECT id FROM runs ORDER BY id DESC").fetchall()
        return [row["id"] for row in rows]

    def set_status(self, run_id: int, status: str) -> None:
        self.conn.execute(
            """
            UPDATE runs SET status = ?
            WHERE id = ? AND status IN ('running', 'blocked')
            """,
            (status, run_id),
        )

    def resume_blocked(self, run_id: int) -> None:
        self.conn.execute(
            "UPDATE runs SET status = 'running' WHERE id = ? AND status = 'blocked'",
            (run_id,),
        )

    def finish(self, run_id: int, status: str) -> None:
        self.conn.execute(
            """
            UPDATE runs
            SET status = ?, finished_at = ?
            WHERE id = ? AND status IN ('running', 'blocked')
            """,
            (status, utc_now(), run_id),
        )

    def mark_safe_stop(self, run_id: int) -> None:
        self.conn.execute("UPDATE runs SET safe_stop = 1 WHERE id = ?", (run_id,))

    def metrics(self, run_id: int):
        return self.conn.execute(
            "SELECT retries, rollbacks, e2e_latency_ms FROM run_metrics WHERE run_id = ?",
            (run_id,),
        ).fetchone()

    def insert_graph(self, run_id: int) -> None:
        ids = {}
        for node_key, max_attempts, approval_required, on_exhaust in NODES:
            row = self.conn.execute(
                """
                INSERT INTO nodes (run_id, node_key, max_attempts, approval_required, on_exhaust)
                VALUES (?, ?, ?, ?, ?)
                RETURNING id
                """,
                (run_id, node_key, max_attempts, approval_required, on_exhaust),
            ).fetchone()
            ids[node_key] = row["id"]
        for node_key, depends_on in DEPS:
            self.conn.execute(
                "INSERT INTO node_deps (node_id, depends_on_id) VALUES (?, ?)",
                (ids[node_key], ids[depends_on]),
            )
        for node_key, phase, gate_key in GATES:
            self.conn.execute(
                "INSERT INTO gates (node_id, phase, gate_key) VALUES (?, ?, ?)",
                (ids[node_key], phase, gate_key),
            )

    def nodes(self, run_id: int):
        return self.conn.execute(
            "SELECT * FROM nodes WHERE run_id = ? ORDER BY id",
            (run_id,),
        ).fetchall()

    def node(self, run_id: int, node_key: str):
        return self.conn.execute(
            "SELECT * FROM nodes WHERE run_id = ? AND node_key = ?",
            (run_id, node_key),
        ).fetchone()

    def node_by_id(self, node_id: int):
        return self.conn.execute("SELECT * FROM nodes WHERE id = ?", (node_id,)).fetchone()

    def ready_ids(self, run_id: int):
        rows = self.conn.execute(
            "SELECT id FROM ready_nodes WHERE run_id = ? ORDER BY id",
            (run_id,),
        ).fetchall()
        return [row["id"] for row in rows]

    def set_attempt(self, node_id: int, attempt: int) -> None:
        self.conn.execute(
            "UPDATE nodes SET attempt = ? WHERE id = ? AND status = 'pending'",
            (attempt, node_id),
        )

    def mark_running(self, node_id: int) -> None:
        self.conn.execute(
            """
            UPDATE nodes
            SET status = 'running',
                started_at = COALESCE(started_at, ?)
            WHERE id = ?
            """,
            (utc_now(), node_id),
        )

    def mark_succeeded(self, node_id: int) -> None:
        self.conn.execute(
            """
            UPDATE nodes
            SET status = 'succeeded',
                finished_at = ?
            WHERE id = ?
            """,
            (utc_now(), node_id),
        )

    def mark_failed(self, node_id: int) -> None:
        self.conn.execute(
            """
            UPDATE nodes
            SET status = 'failed',
                finished_at = ?
            WHERE id = ?
            """,
            (utc_now(), node_id),
        )

    def mark_stale(self, node_id: int) -> None:
        self.conn.execute("UPDATE nodes SET status = 'stale' WHERE id = ?", (node_id,))

    def fail_succeeded(self, node_id: int) -> None:
        self.conn.execute(
            """
            UPDATE nodes
            SET status = 'failed',
                finished_at = ?
            WHERE id = ? AND status = 'succeeded'
            """,
            (utc_now(), node_id),
        )

    def grant_attempts(self, node_id: int, new_max: int) -> None:
        self.conn.execute(
            """
            UPDATE nodes
            SET max_attempts = ?
            WHERE id = ? AND max_attempts < ?
            """,
            (new_max, node_id, new_max),
        )

    def requeue(self, node_id: int, attempt: int) -> None:
        self.conn.execute(
            """
            UPDATE nodes
            SET status = 'pending', attempt = ?, finished_at = NULL
            WHERE id = ? AND status IN ('stale', 'failed')
            """,
            (attempt, node_id),
        )

    def failed_with_approval(self, run_id: int):
        rows = self.conn.execute(
            """
            SELECT n.id
            FROM nodes n
            WHERE n.run_id = ? AND n.status = 'failed'
              AND EXISTS (
                SELECT 1 FROM approvals a
                WHERE a.node_id = n.id AND a.status = 'approved'
              )
            """,
            (run_id,),
        ).fetchall()
        return [row["id"] for row in rows]

    def dependents(self, node_id: int):
        rows = self.conn.execute(
            "SELECT node_id FROM node_deps WHERE depends_on_id = ?",
            (node_id,),
        ).fetchall()
        return [row["node_id"] for row in rows]

    def lineage_children(self, node_id: int):
        rows = self.conn.execute(
            "SELECT DISTINCT node_id FROM stale_lineage WHERE parent_node_id = ?",
            (node_id,),
        ).fetchall()
        return [row["node_id"] for row in rows]

    def deps_succeeded(self, node_id: int) -> bool:
        row = self.conn.execute(
            """
            SELECT 1
            FROM node_deps d
            JOIN nodes dep ON dep.id = d.depends_on_id
            WHERE d.node_id = ? AND dep.status != 'succeeded'
            """,
            (node_id,),
        ).fetchone()
        return row is None

    def deps(self, run_id: int):
        return self.conn.execute(
            """
            SELECT d.node_id, dep.node_key AS depends_on, dep.status AS depends_status
            FROM node_deps d
            JOIN nodes dep ON dep.id = d.depends_on_id
            JOIN nodes n ON n.id = d.node_id
            WHERE n.run_id = ?
            """,
            (run_id,),
        ).fetchall()

    def gate_keys(self, node_id: int, phase: str):
        rows = self.conn.execute(
            "SELECT gate_key FROM gates WHERE node_id = ? AND phase = ?",
            (node_id, phase),
        ).fetchall()
        return [row["gate_key"] for row in rows]

    def gate_id(self, node_id: int, phase: str, gate_key: str):
        return self.conn.execute(
            "SELECT id FROM gates WHERE node_id = ? AND phase = ? AND gate_key = ?",
            (node_id, phase, gate_key),
        ).fetchone()

    def has_eval(self, node_id: int, attempt: int) -> bool:
        if attempt == 0:
            return False
        row = self.conn.execute(
            """
            SELECT 1
            FROM gate_evaluations ge
            JOIN gates g ON g.id = ge.gate_id
            WHERE g.node_id = ? AND ge.attempt = ?
            """,
            (node_id, attempt),
        ).fetchone()
        return row is not None

    def insert_evaluation(self, gate_id: int, attempt: int, verdict: str, reason: str) -> None:
        self.conn.execute(
            """
            INSERT INTO gate_evaluations (gate_id, attempt, verdict, retryable, actor, reason)
            VALUES (?, ?, ?, 0, 'engine', ?)
            """,
            (gate_id, attempt, verdict, reason),
        )

    def gate_results(self, run_id: int):
        return self.conn.execute(
            """
            SELECT g.node_id, g.phase, g.gate_key, ge.attempt, ge.verdict, ge.reason, ge.actor
            FROM gates g
            JOIN nodes n ON n.id = g.node_id
            LEFT JOIN gate_evaluations ge ON ge.gate_id = g.id
            WHERE n.run_id = ?
            ORDER BY g.id, ge.id
            """,
            (run_id,),
        ).fetchall()

    def has_approved(self, node_id: int) -> bool:
        row = self.conn.execute(
            "SELECT 1 FROM approvals WHERE node_id = ? AND status = 'approved'",
            (node_id,),
        ).fetchone()
        return row is not None

    def has_pending(self, run_id: int) -> bool:
        row = self.conn.execute(
            "SELECT 1 FROM approvals WHERE run_id = ? AND status = 'pending'",
            (run_id,),
        ).fetchone()
        return row is not None

    def has_pending_purpose(self, node_id: int, purpose: str) -> bool:
        row = self.conn.execute(
            """
            SELECT 1 FROM approvals
            WHERE node_id = ? AND purpose = ? AND status = 'pending'
            """,
            (node_id, purpose),
        ).fetchone()
        return row is not None

    def insert_approval(self, run_id: int, node_id: int, purpose: str) -> None:
        self.conn.execute(
            "INSERT INTO approvals (run_id, node_id, purpose, requested_at) VALUES (?, ?, ?, ?)",
            (run_id, node_id, purpose, utc_now()),
        )

    def decide_approval(self, run_id: int, purpose: str, status: str, decided_by: str, comment):
        return self.conn.execute(
            """
            UPDATE approvals
            SET status = ?,
                decided_at = ?,
                decided_by = ?,
                comment = ?
            WHERE id = (
                SELECT id FROM approvals
                WHERE run_id = ? AND purpose = ? AND status = 'pending'
                ORDER BY id LIMIT 1
            )
            """,
            (status, utc_now(), decided_by, comment, run_id, purpose),
        )

    def approval_rows(self, run_id: int):
        rows = self.conn.execute(
            """
            SELECT purpose, status, comment, decided_by
            FROM approvals WHERE run_id = ? ORDER BY id
            """,
            (run_id,),
        ).fetchall()
        return [dict(row) for row in rows]

    def approvals(self, run_id: int):
        return self.conn.execute(
            """
            SELECT id, node_id, purpose, status, requested_at, decided_at, decided_by, comment
            FROM approvals WHERE run_id = ? ORDER BY id
            """,
            (run_id,),
        ).fetchall()

    def insert_artifact(self, run_id: int, node_id: int, body: dict, created_by: str, kind: str, parent_ids) -> int:
        text = dumps(body)
        version = self.conn.execute(
            "SELECT COALESCE(MAX(version), 0) + 1 AS version FROM artifacts WHERE node_id = ?",
            (node_id,),
        ).fetchone()["version"]
        row = self.conn.execute(
            """
            INSERT INTO artifacts (
                run_id, node_id, version, kind, body, content_hash, created_by
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            RETURNING id
            """,
            (run_id, node_id, version, kind, text, digest(text), created_by),
        ).fetchone()
        artifact_id = row["id"]
        for parent_id in parent_ids:
            self.conn.execute(
                "INSERT INTO artifact_parents (artifact_id, parent_artifact_id) VALUES (?, ?)",
                (artifact_id, parent_id),
            )
        return artifact_id

    def head(self, node_id: int):
        return self.conn.execute(
            "SELECT * FROM node_head WHERE node_id = ?",
            (node_id,),
        ).fetchone()

    def parent_ids(self, artifact_id: int):
        rows = self.conn.execute(
            "SELECT parent_artifact_id FROM artifact_parents WHERE artifact_id = ?",
            (artifact_id,),
        ).fetchall()
        return [row["parent_artifact_id"] for row in rows]

    def upstream_heads(self, node_id: int):
        rows = self.conn.execute(
            """
            SELECT h.artifact_id
            FROM node_deps d
            JOIN node_head h ON h.node_id = d.depends_on_id
            WHERE d.node_id = ?
            """,
            (node_id,),
        ).fetchall()
        return [row["artifact_id"] for row in rows]

    def parent_bodies(self, node_id: int) -> dict:
        rows = self.conn.execute(
            """
            SELECT dep.node_key, a.body
            FROM node_deps d
            JOIN nodes dep ON dep.id = d.depends_on_id
            JOIN node_head h ON h.node_id = dep.id
            JOIN artifacts a ON a.id = h.artifact_id
            WHERE d.node_id = ?
            """,
            (node_id,),
        ).fetchall()
        return {row["node_key"]: json.loads(row["body"]) for row in rows}

    def artifacts(self, run_id: int):
        rows = self.conn.execute(
            """
            SELECT id, node_id, version, kind, body, created_by, created_at
            FROM artifacts
            WHERE run_id = ?
            ORDER BY id
            """,
            (run_id,),
        ).fetchall()
        items = []
        for row in rows:
            item = dict(row)
            item["body"] = json.loads(item["body"])
            items.append(item)
        return items

    def insert_decision(self, run_id: int, node_id: int, artifact_id: int, summary: str, rationale: str) -> int:
        row = self.conn.execute(
            """
            INSERT INTO decisions (run_id, node_id, artifact_id, summary, rationale)
            VALUES (?, ?, ?, ?, ?)
            RETURNING id
            """,
            (run_id, node_id, artifact_id, summary, rationale),
        ).fetchone()
        return row["id"]

    def link_decision(self, decision_id: int, parent_id: int) -> None:
        self.conn.execute(
            "INSERT INTO decision_parents (decision_id, parent_decision_id) VALUES (?, ?)",
            (decision_id, parent_id),
        )

    def upstream_decisions(self, node_id: int):
        rows = self.conn.execute(
            """
            SELECT d.id
            FROM node_deps nd
            JOIN decisions d ON d.node_id = nd.depends_on_id
            WHERE nd.node_id = ?
              AND d.id = (
                SELECT MAX(d2.id) FROM decisions d2 WHERE d2.node_id = nd.depends_on_id
              )
            """,
            (node_id,),
        ).fetchall()
        return [row["id"] for row in rows]

    def decisions(self, run_id: int):
        return self.conn.execute(
            """
            SELECT id, node_id, summary, rationale, created_at
            FROM decisions WHERE run_id = ? ORDER BY id
            """,
            (run_id,),
        ).fetchall()

    def insert_event(self, run_id, node_id, event_type, actor, payload, attempt=None) -> None:
        self.conn.execute(
            """
            INSERT INTO events (run_id, node_id, event_type, attempt, actor, payload)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (run_id, node_id, event_type, attempt, actor, dumps(payload)),
        )

    def events(self, run_id: int):
        rows = self.conn.execute(
            """
            SELECT e.id, e.node_id, n.node_key, e.event_type, e.attempt, e.actor, e.payload, e.occurred_at
            FROM events e
            LEFT JOIN nodes n ON n.id = e.node_id
            WHERE e.run_id = ?
            ORDER BY e.id
            """,
            (run_id,),
        ).fetchall()
        items = []
        for row in rows:
            item = dict(row)
            item["payload"] = json.loads(item["payload"])
            items.append(item)
        return items
