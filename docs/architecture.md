# Architecture overview
My goal with this prototype was to implement each feature with enough detail that it is functional, and can be used and iterated upon. It is much easier to reason about a concrete feature once it is implemented and an attempt to use it has been made. Questions or improvements often arise naturally at that point.


## Components

The process has six parts. The engine decides. Everything else records, checks, or displays.

- **Graph** (`orch/graph.py`). The stage list, dependencies, exit gates, artifact kinds, and attempt budgets. This is data, not a model.
- **Engine** (`orch/engine.py`). Walks ready stages, calls an agent or a check, evaluates the exit gate, and writes the result. It also handles approve, revise, resume, and safe-stop.
- **Repository and schema** (`orch/repository.py`, `design/orchestrator.sql`, `design/postgres.sql`). Runs, nodes, artifacts, decisions, events, gate evaluations, and approvals. Triggers enforce the rules the engine must not bypass: append-only history, sticky safe-stop, human-only approvals, and dependency order.
- **Agents** (`orch/agents.py`, `orch/openai_agent.py`). One stage call returns a JSON artifact. Implement is the exception: one call per task. `fake` is the default for local runs. `openai` is the live model.
- **Checks and policy** (`orch/checks.py`, `orch/policy.py`). Lint and test are not model opinions. They run the workspace: Maven, pytest, or npm, then a smoke start. Policy and compliance are deterministic file scans attached to the lint exit.
- **Workspace** (`orch/workspace.py`). One directory per run. Greenfield replaces the tree. Brownfield seeds from an existing base and overlays only the files the agent returns. A passing brownfield test writes those files back. The engine does not commit or push.
- **Dashboard** (`orch/dashboard.py`). The human surface: start a scenario, read a stage, approve, revise, and open the audit trail. SQLite is the local database. Postgres is the same schema behind `DATABASE_URL`.

## Orchestration model

A run is a fixed graph, not a free-form chat.

```text
requirement → design → tasks → implement → fix → lint → test → release
                         └──────── docs ────────────────────────┘
```

Release waits on both test and docs, and it cannot start until a human approves. Docs can run beside the implement path once design has succeeded.

Each stage has an attempt budget. Fix, lint, and test get a larger budget because a failed check goes back to fix. That is a repair of the same plan. It is not a new requirement.

Implement splits the task artifact into dependency waves. Each task is a separate agent call. The engine merges the files. Independent tasks must not write the same path.

Three scenarios share this graph. Greenfield starts from an empty workspace. Brownfield starts from a copied tree and may only name files that already exist. Ambiguous stops at requirement until a human resolves the open questions. The engine does not guess.

## Control flow

`drive` loops while the run is running. Each pass takes the ready nodes: pending, dependencies succeeded, no pending approval, and attempts left. A step reserves an attempt, runs the agent or the check, and evaluates the exit gate.

A passed gate marks the stage succeeded and stores the artifact. A failed lint or test sends the run back through fix, up to the budget, then safe-stops. A failed authoring gate, such as a missing diff or an ambiguous spec, finishes the run as failed. That failure is not a retry.

The run blocks when the next stage needs a human. Approve records the decision. Rejecting release rolls the diff back and stops the run. Resume continues only an open, blocked run.

Revise is a different path. A human replaces one stage artifact. The exit gate must pass or nothing is written. Dependents are marked stale and given a new attempt budget. Old artifacts, events, and decisions stay. The requirement is not restarted. A stopped, failed, rolled-back, or succeeded run cannot be revised. Safe-stop is sticky.

## Dashboard

The dashboard is the human surface. A run stops with the stage marked Here. Approve, reject, and safe-stop are on the page. The log is the event trail for that run.

![A greenfield run waiting for release approval](images/dashboard.png)

An ambiguous requirement fails its exit gate. Design stays pending until a person approves an interpretation.

![An ambiguous run stopped before design](images/dashboard-ambiguous.png)

Audit is a separate page. It lists the runs, the success rate, each approval, and the decisions and gates for every stage.

![Audit trail for a run waiting at release](images/audit.png)

## Key decisions

- **The graph is closed.** Stages, gates, artifact kinds, and event types are checked by the schema. A model cannot invent a stage or approve its own release.
- **History is append-only.** Artifacts, events, and gate evaluations are inserted, not updated. A replan writes another version. It does not erase the previous one.
- **Checks are outside the model.** The model may describe a fix. The gate passes only if the command exits clean. An unchanged repair counts as one retry.
- **Policy is deterministic.** Secret and credential scans, and collection of data the requirement did not ask for, fail lint without a model call.
- **Humans own the open decisions.** Ambiguity blocks. Release blocks. A revise is a named human write. The engine will not clear a safe-stop to keep going.
- **SQLite for the laptop, Postgres for a shared run.** The repository SQL is the same. The schema files are not, because triggers and timestamp functions differ. Tests stay on SQLite unless `--postgres` is set.
- **Brownfield does not own the git repo.** It copies a base, writes back after tests pass, and leaves the commit to the human.
