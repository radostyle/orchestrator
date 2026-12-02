import json
from pathlib import Path

from orch.agents import FakeAgent, StageContext, StageResult
from orch.checks import run_check
from orch.db import IntegrityError
from orch.graph import APPROVAL_PURPOSE, KINDS, NODES
from orch.repository import Repository
from orch.tasks import TaskError, task_order, task_waves
from orch.output import docs_ready, missing_outputs
from orch.workspace import WorkspaceError, apply, is_file_in, materialize, seed

TERMINAL = ("succeeded", "failed", "stopped", "rolled_back")
MAX_STEPS = 40
SPEC_FIELDS = ("intent", "acceptance", "assumptions", "open_questions")
SUMMARY_FIELDS = ("risks", "validation", "assumptions", "limitations")


class OrchestratorError(Exception):
    pass


class Engine:
    def __init__(self, conn, agent=None, workspace_root="workspaces"):
        self.repo = Repository(conn)
        self.agent = agent or FakeAgent()
        self.workspace_root = workspace_root

    def start(self, scenario: str, payload: dict, approvals=None) -> int:
        extra = self._normalize_approvals(approvals)
        run_id = self.repo.insert_run(scenario, payload)
        self.repo.insert_graph(run_id)
        self._event(run_id, None, "run_started", "engine", {"scenario": scenario, "approvals": extra})
        if scenario == "brownfield":
            try:
                seed(self.workspace_root, run_id, payload.get("base"))
            except WorkspaceError as exc:
                self.repo.rollback()
                raise OrchestratorError(str(exc)) from exc
        self.repo.commit()
        return run_id

    def drive(self, run_id: int) -> str:
        for _ in range(MAX_STEPS):
            run = self._run(run_id)
            if run["status"] in TERMINAL:
                return run["status"]
            if run["status"] == "blocked" or run["safe_stop"]:
                if run["safe_stop"] and run["status"] == "running":
                    self._finish(run_id, "stopped")
                    self.repo.commit()
                return self._run(run_id)["status"]
            ready = self.repo.ready_ids(run_id)
            if not ready:
                return self._settle(run_id)
            for node_id in ready:
                self._step(node_id)
                run = self._run(run_id)
                if run["status"] != "running" or run["safe_stop"]:
                    if run["safe_stop"] and run["status"] == "running":
                        self._finish(run_id, "stopped")
                        self.repo.commit()
                    return self._run(run_id)["status"]
        raise OrchestratorError("step limit")

    def resume(self, run_id: int) -> str:
        run = self._run(run_id)
        if run["status"] in TERMINAL:
            return run["status"]
        if run["status"] == "blocked":
            self._requeue_approved_failures(run_id)
            self.repo.resume_blocked(run_id)
            self.repo.commit()
        return self.drive(run_id)

    def approve(self, run_id: int, purpose: str, decided_by: str, reject=False, comment=None) -> None:
        status = "rejected" if reject else "approved"
        try:
            cur = self.repo.decide_approval(run_id, purpose, status, decided_by, comment)
        except IntegrityError:
            self.repo.rollback()
            raise
        if cur.rowcount != 1:
            self.repo.rollback()
            raise OrchestratorError("no pending approval")
        self._event(
            run_id,
            None,
            "approval_decided",
            "human",
            {"purpose": purpose, "status": status},
        )
        if reject and purpose == "release":
            self._event(run_id, None, "rollback", "human", {})
            self._finish(run_id, "rolled_back")
        elif reject:
            self._finish(run_id, "failed")
        self.repo.commit()

    def safe_stop(self, run_id: int) -> str:
        self._safe_stop(run_id)
        self.repo.commit()
        return self._run(run_id)["status"]

    def revise(self, run_id: int, node_key: str, body: dict, by: str = "human") -> int:
        run = self._run(run_id)
        if run["safe_stop"] or run["status"] in ("stopped", "rolled_back", "failed", "succeeded"):
            raise OrchestratorError("run cannot be revised")
        if not isinstance(body, dict):
            raise OrchestratorError("body must be an object")
        node = self._node(run_id, node_key)
        previous = self.repo.head(node["id"])
        if previous is None:
            raise OrchestratorError("no artifact to revise")
        for gate_key in self.repo.gate_keys(node["id"], "exit"):
            ok, reason = self._exit_ok(node, gate_key, body)
            if not ok:
                raise OrchestratorError(reason)
        artifact_id = self.repo.insert_artifact(
            run_id,
            node["id"],
            body,
            "human",
            previous["kind"],
            self.repo.parent_ids(previous["artifact_id"]),
        )
        self._event(run_id, node["id"], "artifact_written", "human", {"artifact_id": artifact_id, "by": by})
        self._invalidate_from(node["id"])
        if self._run(run_id)["status"] == "blocked":
            self.repo.resume_blocked(run_id)
        self.repo.commit()
        return artifact_id

    def status(self, run_id: int) -> dict:
        return {
            "run": dict(self._run(run_id)),
            "nodes": [dict(row) for row in self.repo.nodes(run_id)],
            "approvals": self.repo.approval_rows(run_id),
        }

    def _step(self, node_id: int) -> None:
        try:
            self._step_inner(node_id)
            self.repo.commit()
        except Exception:
            self.repo.rollback()
            raise

    def _step_inner(self, node_id: int) -> None:
        node = self._node_by_id(node_id)
        if node["status"] != "pending":
            return
        run = self._run(node["run_id"])
        if run["safe_stop"] or run["status"] != "running":
            return
        attempt = self._reserve_attempt(node)
        if not self._pass_entry(node, attempt):
            self.repo.mark_failed(node["id"])
            self._event(node["run_id"], node["id"], "node_failed", "engine", {"reason": "entry"}, attempt)
            self._finish(node["run_id"], "failed")
            return
        self.repo.mark_running(node["id"])
        self._event(node["run_id"], node["id"], "node_started", "engine", {}, attempt)
        if node["node_key"] in ("lint", "test"):
            allowed = self._spec_text(node["run_id"]) if node["node_key"] == "lint" else ""
            result = run_check(node["node_key"], Path(self.workspace_root) / str(node["run_id"]), allowed)
            if node["node_key"] == "test":
                missing = missing_outputs(Path(self.workspace_root) / str(node["run_id"]))
                if missing:
                    result.body["passed"] = False
                    result.body["failures"] = list(result.body.get("failures") or []) + missing
            artifact_id = self._write_output(node, result, "engine")
        else:
            result = self._run_agent(node, attempt)
            artifact_id = self._write_output(node, result)
        if self._pass_exit(node, attempt, result.body):
            payload = {"artifact_id": artifact_id}
            if node["node_key"] == "fix" and self._check_failure(node["run_id"]) and not self._changed_paths(
                self._workspace_files(node["run_id"]), result.body.get("files")
            ):
                self.repo.mark_failed(node["id"])
                self._event(node["run_id"], node["id"], "node_failed", "engine", {"reason": "unchanged"}, attempt)
                self._retry_fix_or_stop(node["run_id"], unchanged=True)
                return
            if node["node_key"] in ("implement", "fix", "docs"):
                try:
                    written = materialize(
                        self.workspace_root,
                        node["run_id"],
                        result.body.get("files"),
                        overlay=node["node_key"] == "docs" or self._run(node["run_id"])["scenario"] == "brownfield",
                    )
                except WorkspaceError as exc:
                    self.repo.mark_failed(node["id"])
                    self._event(node["run_id"], node["id"], "node_failed", "engine", {"reason": str(exc)}, attempt)
                    self._finish(node["run_id"], "failed")
                    return
                payload["workspace"] = str(written)
            if node["node_key"] == "test" and self._run(node["run_id"])["scenario"] == "brownfield":
                try:
                    base = apply(
                        json.loads(self._run(node["run_id"])["input_json"]).get("base"),
                        self._changed_files(node["run_id"]),
                    )
                except WorkspaceError as exc:
                    self.repo.mark_failed(node["id"])
                    self._event(node["run_id"], node["id"], "node_failed", "engine", {"reason": str(exc)}, attempt)
                    self._finish(node["run_id"], "failed")
                    return
                payload["base"] = str(base)
            self.repo.mark_succeeded(node["id"])
            self._event(node["run_id"], node["id"], "node_succeeded", "engine", payload, attempt)
            self._maybe_accept(node)
            return
        self.repo.mark_failed(node["id"])
        self._event(node["run_id"], node["id"], "node_failed", "engine", {}, attempt)
        self._handle_exit_failure(node["id"], result.body)

    def _settle(self, run_id: int) -> str:
        run = self._run(run_id)
        if run["safe_stop"]:
            self._finish(run_id, "stopped")
            self.repo.commit()
            return "stopped"
        if self.repo.ready_ids(run_id):
            return "running"
        if self.repo.has_pending(run_id) or self._needs_approval(run_id):
            self._request_ready_approvals(run_id)
            self.repo.set_status(run_id, "blocked")
            self.repo.commit()
            return "blocked"
        nodes = self.repo.nodes(run_id)
        if nodes and all(row["status"] == "succeeded" for row in nodes):
            self._finish(run_id, "succeeded")
            self.repo.commit()
            return "succeeded"
        if any(row["status"] == "failed" for row in nodes):
            self._finish(run_id, "failed")
            self.repo.commit()
            return "failed"
        return run["status"]

    def _handle_exit_failure(self, node_id: int, body: dict) -> None:
        node = self._node_by_id(node_id)
        questions = body.get("open_questions")
        if node["node_key"] == "requirement" and isinstance(questions, list) and questions:
            self._request_approval(node, "resolve_ambiguity")
            self.repo.set_status(node["run_id"], "blocked")
            return
        if node["node_key"] in ("lint", "test"):
            self._retry_fix_or_stop(node["run_id"])
            return
        if node["node_key"] == "docs" and self._can_retry(node):
            self._requeue(node["id"])
            return
        self._finish(node["run_id"], "failed")

    def _retry_fix_or_stop(self, run_id: int, unchanged=False) -> None:
        fix = self._node(run_id, "fix")
        lint = self._node(run_id, "lint")
        test = self._node(run_id, "test")
        if not all(self._can_retry(node) for node in (fix, lint, test)):
            self._safe_stop(run_id)
            return
        for node in (fix, lint, test):
            if node["status"] in ("succeeded", "failed"):
                self._requeue(node["id"])
        self._event(run_id, fix["id"], "retry", "engine", {"unchanged": True} if unchanged else {}, fix["attempt"] + 1)

    def _requeue_approved_failures(self, run_id: int) -> None:
        for node_id in self.repo.failed_with_approval(run_id):
            node = self._node_by_id(node_id)
            if not self._can_retry(node):
                self._safe_stop(run_id)
                return
            self._requeue(node["id"])

    def _invalidate_from(self, source_id: int) -> None:
        stack = self.repo.lineage_children(source_id)
        seen = set()
        while stack:
            node_id = stack.pop()
            if node_id in seen or node_id == source_id:
                continue
            seen.add(node_id)
            self._mark_stale(node_id)
            stack.extend(self.repo.dependents(node_id))

    def _mark_stale(self, node_id: int) -> None:
        node = self._node_by_id(node_id)
        if node["status"] not in ("succeeded", "failed"):
            return
        if node["status"] == "succeeded":
            self.repo.mark_stale(node_id)
        allowance = dict((key, limit) for key, limit, _approval, _exhaust in NODES)[node["node_key"]]
        self.repo.grant_attempts(node_id, node["attempt"] + allowance)
        self.repo.requeue(node_id, node["attempt"])
        self._event(node["run_id"], node_id, "invalidated", "engine", {"reason": "upstream artifact changed"})
        self._event(node["run_id"], node_id, "replanned", "engine", {})

    def _reserve_attempt(self, node) -> int:
        attempt = node["attempt"]
        if attempt == 0 or self.repo.has_eval(node["id"], attempt):
            attempt += 1
            if attempt > node["max_attempts"]:
                raise OrchestratorError("attempt budget exceeded")
            self.repo.set_attempt(node["id"], attempt)
        return attempt

    def _pass_entry(self, node, attempt: int) -> bool:
        passed = True
        for gate_key in self.repo.gate_keys(node["id"], "entry"):
            ok, reason = self._entry_ok(node, gate_key)
            self._eval_gate(node, "entry", gate_key, attempt, "pass" if ok else "deny", reason)
            passed = passed and ok
        return passed

    def _pass_exit(self, node, attempt: int, body: dict) -> bool:
        passed = True
        for gate_key in self.repo.gate_keys(node["id"], "exit"):
            ok, reason = self._exit_ok(node, gate_key, body)
            self._eval_gate(node, "exit", gate_key, attempt, "pass" if ok else "fail", reason)
            passed = passed and ok
        return passed

    def _entry_ok(self, node, gate_key: str):
        if gate_key == "human_approval":
            if not self.repo.has_approved(node["id"]):
                return False, "human approval required"
            return True, "human approved"
        return False, "unknown entry gate"

    def _exit_ok(self, node, gate_key: str, body: dict):
        if gate_key == "spec_schema":
            missing = [field for field in SPEC_FIELDS if field not in body]
            if missing:
                return False, "missing " + ", ".join(missing)
            if body.get("open_questions"):
                return False, "ambiguous"
            return True, "spec shape ok"
        if gate_key == "design_contract":
            if "api" not in body or "decisions" not in body:
                return False, "missing api or decisions"
            if self._run(node["run_id"])["scenario"] == "brownfield":
                impacted = body.get("impacted")
                root = Path(self.workspace_root) / str(node["run_id"])
                if not isinstance(impacted, list) or not any(is_file_in(root, path) for path in impacted):
                    return False, "impacted path missing"
            return True, "contract present"
        if gate_key == "tasks_present":
            try:
                task_order(body.get("tasks"))
            except TaskError as exc:
                return False, str(exc)
            return True, "tasks present"
        if gate_key == "diff_present":
            if not body.get("files"):
                return False, "missing files"
            return True, "diff present"
        if gate_key == "policy_clean":
            violations = body.get("policy") or []
            if violations:
                return False, violations[0]
            return True, "policy clean"
        if gate_key == "compliance_clean":
            violations = body.get("compliance") or []
            if violations:
                return False, violations[0]
            return True, "compliance clean"
        if gate_key in ("lint_clean", "tests_pass"):
            if body.get("passed") is True:
                return True, gate_key.replace("_", " ")
            return False, gate_key.replace("_", " ") + " failed"
        if gate_key == "docs_present":
            if not body.get("documents"):
                return False, "missing documents"
            if not docs_ready(body):
                return False, "missing documentation file"
            return True, "docs present"
        if gate_key == "summary_present":
            missing = [field for field in SUMMARY_FIELDS if field not in body]
            if missing:
                return False, "missing " + ", ".join(missing)
            return True, "summary present"
        return False, "unknown exit gate"

    def _write_output(self, node, result, actor="agent") -> int:
        run = self._run(node["run_id"])
        artifact_id = self.repo.insert_artifact(
            node["run_id"],
            node["id"],
            result.body,
            actor,
            self._kind(run, node["node_key"]),
            self.repo.upstream_heads(node["id"]),
        )
        decision_id = self.repo.insert_decision(
            node["run_id"],
            node["id"],
            artifact_id,
            result.summary,
            result.rationale,
        )
        for parent_id in self.repo.upstream_decisions(node["id"]):
            self.repo.link_decision(decision_id, parent_id)
        self._event(node["run_id"], node["id"], "artifact_written", actor, {"artifact_id": artifact_id})
        return artifact_id

    def _run_agent(self, node, attempt: int):
        if node["node_key"] == "fix":
            return self._fix(node, attempt)
        if node["node_key"] == "docs":
            return self.agent.run(self._context(node, attempt, failure=self._docs_failure(node["id"])))
        if node["node_key"] != "implement":
            return self.agent.run(self._context(node, attempt))
        base = self._context(node, attempt)
        tasks = (base.parents.get("tasks") or {}).get("tasks") or []
        if not tasks:
            return self.agent.run(base)
        try:
            ordered = task_order(tasks)
            waves = task_waves(tasks)
        except TaskError as exc:
            return StageResult({"files": []}, "task graph rejected", str(exc))
        merged = {}
        order = []
        produced = {}
        summaries = []
        rationales = []
        for wave in waves:
            for task_id in wave:
                task = next(item for item in ordered if item["id"] == task_id)
                files = self._dep_files(task, produced)
                if self._run(node["run_id"])["scenario"] == "brownfield":
                    files = self._with_tree(node["run_id"], files)
                result = self.agent.run(self._context(node, attempt, task, files=files))
                produced[task_id] = result.body.get("files") or []
                for item in produced[task_id]:
                    path = item.get("path")
                    if path not in merged:
                        order.append(path)
                    merged[path] = item
                summaries.append(result.summary)
                rationales.append(result.rationale)
        return StageResult(
            {
                "files": [merged[path] for path in order],
                "tasks": [task["id"] for task in ordered],
                "waves": waves,
            },
            "; ".join(summaries),
            "; ".join(rationales),
        )

    def _dep_files(self, task, produced):
        merged = {}
        order = []
        for dep in task.get("depends_on") or []:
            for item in produced.get(dep, []):
                path = item.get("path")
                if path not in merged:
                    order.append(path)
                merged[path] = item
        return tuple(merged[path] for path in order)

    def _fix(self, node, attempt: int):
        failure = self._check_failure(node["run_id"])
        files = self._workspace_files(node["run_id"])
        if not files:
            files = (self._context(node, attempt).parents.get("implement") or {}).get("files") or []
        note = self._unchanged_note(node["run_id"])
        if note:
            failure = note + "\n" + failure
        if not failure:
            return StageResult({"files": files}, "copied the merged diff", "no check has failed yet")
        return self.agent.run(self._context(node, attempt, failure=failure, files=tuple(files)))

    def _spec_text(self, run_id: int) -> str:
        run = self._run(run_id)
        parts = [json.loads(run["input_json"]).get("goal") or ""]
        row = self.repo.conn.execute(
            """
            SELECT a.body
            FROM artifacts a
            JOIN nodes n ON n.id = a.node_id
            WHERE a.run_id = ? AND n.node_key = 'requirement'
            ORDER BY a.id DESC LIMIT 1
            """,
            (run_id,),
        ).fetchone()
        if row is not None:
            parts.append(row["body"])
        return "\n".join(parts)

    def _docs_failure(self, node_id: int) -> str:
        row = self.repo.conn.execute(
            """
            SELECT ge.reason
            FROM gate_evaluations ge
            JOIN gates g ON g.id = ge.gate_id
            WHERE g.node_id = ? AND g.gate_key = 'docs_present' AND ge.verdict = 'fail'
            ORDER BY ge.id DESC
            LIMIT 1
            """,
            (node_id,),
        ).fetchone()
        return row["reason"] if row else ""

    def _check_failure(self, run_id: int) -> str:
        rows = self.repo.conn.execute(
            """
            SELECT n.node_key, a.body
            FROM artifacts a
            JOIN nodes n ON n.id = a.node_id
            WHERE a.run_id = ? AND n.node_key IN ('lint', 'test')
            ORDER BY a.id DESC
            """,
            (run_id,),
        ).fetchall()
        for row in rows:
            body = json.loads(row["body"])
            if body.get("passed") is not False:
                continue
            fails = ", ".join(body.get("failures") or [])
            tails = [
                f"\n{cmd.get('name')} exited {cmd.get('code')}\n{cmd.get('output') or ''}"
                for cmd in body.get("commands") or []
                if cmd.get("code") not in (0, None)
            ]
            return f"{row['node_key']} failed: {fails}{''.join(tails)}"
        return ""

    def _unchanged_note(self, run_id: int) -> str:
        row = self.repo.conn.execute(
            """
            SELECT payload FROM events
            WHERE run_id = ? AND event_type = 'retry'
            ORDER BY id DESC LIMIT 1
            """,
            (run_id,),
        ).fetchone()
        if row is None or not json.loads(row["payload"]).get("unchanged"):
            return ""
        return "The previous repair returned unchanged file content. Describing the change is not enough."

    def _changed_paths(self, current, returned):
        by_path = {item.get("path"): item.get("content") for item in current or []}
        changed = []
        for item in returned or []:
            path = item.get("path")
            if not path:
                continue
            if item.get("deleted") is True:
                if path in by_path:
                    changed.append(path)
                continue
            if by_path.get(path) != item.get("content"):
                changed.append(path)
        return changed

    def _workspace_files(self, run_id: int):
        root = Path(self.workspace_root) / str(run_id)
        if not root.is_dir():
            return []
        skip = {"node_modules", ".venv", "__pycache__", ".git", "target"}
        files = []
        for path in sorted(root.rglob("*")):
            if not path.is_file() or any(part in skip for part in path.relative_to(root).parts):
                continue
            text = path.read_text(errors="replace")
            if len(text) > 8000:
                text = text[:8000] + "\n...[truncated]"
            files.append({"path": str(path.relative_to(root)), "content": text})
        return files

    def _changed_files(self, run_id: int):
        rows = self.repo.conn.execute(
            """
            SELECT a.body
            FROM artifacts a
            JOIN nodes n ON n.id = a.node_id
            WHERE a.run_id = ? AND n.node_key IN ('implement', 'fix')
            ORDER BY a.id
            """,
            (run_id,),
        ).fetchall()
        merged = {}
        order = []
        for row in rows:
            for item in json.loads(row["body"]).get("files") or []:
                path = item.get("path")
                if not path:
                    continue
                if path not in merged:
                    order.append(path)
                merged[path] = item
        return [merged[path] for path in order]

    def _with_tree(self, run_id, extra):
        merged = {item["path"]: item for item in self._workspace_files(run_id)}
        for item in extra:
            path = item.get("path")
            if path:
                merged[path] = item
        return tuple(merged[path] for path in merged)

    def _context(self, node, attempt: int, task=None, failure="", files=()) -> StageContext:
        run = self._run(node["run_id"])
        if (
            not files
            and run["scenario"] == "brownfield"
            and node["node_key"] in ("requirement", "design", "tasks", "implement", "fix")
        ):
            files = tuple(self._workspace_files(node["run_id"]))
        return StageContext(
            run_id=node["run_id"],
            node_key=node["node_key"],
            attempt=attempt,
            scenario=run["scenario"],
            input=json.loads(run["input_json"]),
            parents=self.repo.parent_bodies(node["id"]),
            approvals=tuple(self.repo.approval_rows(node["run_id"])),
            task=task,
            failure=failure,
            files=files,
        )

    def _normalize_approvals(self, approvals):
        if not approvals:
            return []
        if not isinstance(approvals, list) or not all(isinstance(item, str) for item in approvals):
            raise OrchestratorError("approvals must be a list of stage names")
        known = {key for key, *_rest in NODES}
        unknown = [item for item in approvals if item not in known]
        if unknown:
            raise OrchestratorError("unknown approval stage " + ", ".join(unknown))
        return [item for item in approvals if item != "release"]

    def _accept_stages(self, run_id: int):
        row = self.repo.conn.execute(
            """
            SELECT payload FROM events
            WHERE run_id = ? AND event_type = 'run_started'
            ORDER BY id
            LIMIT 1
            """,
            (run_id,),
        ).fetchone()
        if row is None:
            return set()
        payload = json.loads(row["payload"])
        return set(payload.get("approvals") or [])

    def _maybe_accept(self, node) -> None:
        if node["node_key"] not in self._accept_stages(node["run_id"]):
            return
        self._request_approval(node, "accept_" + node["node_key"])

    def _request_ready_approvals(self, run_id: int) -> None:
        for node in self.repo.nodes(run_id):
            if not node["approval_required"] or node["status"] != "pending":
                continue
            if not self.repo.deps_succeeded(node["id"]):
                continue
            purpose = APPROVAL_PURPOSE.get(node["node_key"], "release")
            self._request_approval(node, purpose)

    def _request_approval(self, node, purpose: str) -> None:
        if self.repo.has_pending_purpose(node["id"], purpose):
            return
        self.repo.insert_approval(node["run_id"], node["id"], purpose)
        self._event(node["run_id"], node["id"], "approval_requested", "engine", {"purpose": purpose})

    def _needs_approval(self, run_id: int) -> bool:
        for node in self.repo.nodes(run_id):
            if not node["approval_required"] or node["status"] != "pending":
                continue
            if not self.repo.deps_succeeded(node["id"]):
                continue
            if not self.repo.has_approved(node["id"]):
                return True
        return False

    def _eval_gate(self, node, phase, gate_key, attempt, verdict, reason) -> None:
        gate = self.repo.gate_id(node["id"], phase, gate_key)
        if gate is None:
            raise OrchestratorError("missing gate " + gate_key)
        self.repo.insert_evaluation(gate["id"], attempt, verdict, reason)
        self._event(
            node["run_id"],
            node["id"],
            "gate_evaluated",
            "engine",
            {"phase": phase, "gate": gate_key, "verdict": verdict},
            attempt,
        )

    def _kind(self, run, node_key: str) -> str:
        if run["scenario"] == "brownfield" and node_key == "design":
            return "impact_analysis"
        return KINDS[node_key]

    def _can_retry(self, node) -> bool:
        return node["attempt"] + 1 < node["max_attempts"]

    def _requeue(self, node_id: int) -> None:
        node = self._node_by_id(node_id)
        if node["status"] == "succeeded":
            self.repo.fail_succeeded(node_id)
        self.repo.requeue(node_id, node["attempt"] + 1)

    def _safe_stop(self, run_id: int) -> None:
        run = self._run(run_id)
        if run["safe_stop"]:
            return
        self.repo.mark_safe_stop(run_id)
        self._event(run_id, None, "safe_stop", "engine", {})
        self._finish(run_id, "stopped")

    def _finish(self, run_id: int, status: str) -> None:
        self.repo.finish(run_id, status)

    def _event(self, run_id, node_id, event_type, actor, payload, attempt=None) -> None:
        self.repo.insert_event(run_id, node_id, event_type, actor, payload, attempt)

    def _run(self, run_id: int):
        row = self.repo.get_run(run_id)
        if row is None:
            raise OrchestratorError("unknown run")
        return row

    def _node(self, run_id: int, node_key: str):
        row = self.repo.node(run_id, node_key)
        if row is None:
            raise OrchestratorError("unknown node")
        return row

    def _node_by_id(self, node_id: int):
        row = self.repo.node_by_id(node_id)
        if row is None:
            raise OrchestratorError("unknown node")
        return row
